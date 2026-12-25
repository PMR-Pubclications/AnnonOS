from __future__ import annotations

import ast
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from annon_voice_listener import ActionOption, normalize_utterance

DEFAULT_REPOS: tuple[str, ...] = (
    "diagnostic",
    "Trust-Main",
    "Navigator",
    "AnnonOS",
    "MunicipalResources-",
)

SKIP_DIRS: set[str] = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    "quarantine",
    "hanger",
}


@dataclass(frozen=True)
class RepoCapability:
    action_id: str
    label: str
    repo: str
    description: str
    source_file: str
    triggers: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    digest_sha256: str = ""


@dataclass
class CapabilityCatalog:
    """Discovers and indexes capabilities across all ecosystem repositories."""

    workspace_root: Path
    repos: tuple[str, ...] = DEFAULT_REPOS
    capabilities: list[RepoCapability] = field(default_factory=list)
    built_at: int = 0

    def scan_all(self, cache_path: Path | None = None) -> list[RepoCapability]:
        discovered: dict[tuple[str, str], RepoCapability] = {}
        root_resolved = self.workspace_root.resolve()

        for repo_name in self.repos:
            repo_dir = (root_resolved / repo_name).resolve()
            if not repo_dir.is_dir():
                continue

            # 1. Prefer explicit capability manifests if the repo declares them.
            for manifest_file in sorted(repo_dir.rglob("*capability*.json")):
                if manifest_file.is_symlink() or any(p in SKIP_DIRS for p in manifest_file.parts):
                    continue
                for cap in self._parse_manifest(repo_name, repo_dir, manifest_file):
                    discovered[(cap.repo, cap.action_id)] = cap

            # 2. Supplement with AST-scanned functions/classes tagged with @capability or CAPABILITY_META.
            for py_file in sorted(repo_dir.rglob("*.py")):
                if py_file.is_symlink() or any(p in SKIP_DIRS for p in py_file.parts):
                    continue
                for cap in self._parse_python_caps(repo_name, repo_dir, py_file):
                    discovered.setdefault((cap.repo, cap.action_id), cap)

        self.capabilities = sorted(
            discovered.values(),
            key=lambda c: (c.repo.lower(), c.action_id.lower()),
        )
        self.built_at = int(time.time())

        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "built_at": self.built_at,
                "workspace_root": str(root_resolved),
                "repos": list(self.repos),
                "capabilities": [c.__dict__ for c in self.capabilities],
            }
            cache_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

        return self.capabilities

    def _parse_manifest(self, repo_name: str, repo_dir: Path, path: Path) -> list[RepoCapability]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []

        raw_items = data.get("capabilities", data if isinstance(data, list) else [])
        rel = path.relative_to(repo_dir).as_posix()
        out: list[RepoCapability] = []

        for item in raw_items:
            if not isinstance(item, dict) or not item.get("action_id"):
                continue
            action_id = str(item["action_id"]).strip()
            label = str(item.get("label") or action_id.replace("_", " ")).strip()
            desc = str(item.get("description") or label).strip()
            triggers = tuple(str(t).lower() for t in item.get("triggers", []))
            tags = tuple(str(t).lower() for t in item.get("tags", []))
            digest = hashlib.sha256(
                json.dumps({"repo": repo_name, "action_id": action_id, "rel": rel}, sort_keys=True).encode("utf-8")
            ).hexdigest()[:16]
            out.append(
                RepoCapability(
                    action_id=action_id,
                    label=label,
                    repo=repo_name,
                    description=desc,
                    source_file=rel,
                    triggers=triggers,
                    tags=tags,
                    digest_sha256=digest,
                )
            )
        return out

    def _parse_python_caps(self, repo_name: str, repo_dir: Path, path: Path) -> list[RepoCapability]:
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=str(path))
        except (OSError, SyntaxError):
            return []

        rel = path.relative_to(repo_dir).as_posix()
        out: list[RepoCapability] = []

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            decorators = [ast.unparse(d) for d in node.decorator_list] if hasattr(ast, "unparse") else []
            doc = (ast.get_docstring(node) or "").strip()
            is_marked = any("capability" in d.lower() or "command" in d.lower() for d in decorators)
            if not is_marked and "capability:" not in doc.lower():
                continue

            action_id = node.name.lower()
            first_line = doc.splitlines()[0].strip() if doc else action_id.replace("_", " ")
            digest = hashlib.sha256(f"{repo_name}:{rel}:{node.name}".encode("utf-8")).hexdigest()[:16]
            out.append(
                RepoCapability(
                    action_id=action_id,
                    label=first_line[:64],
                    repo=repo_name,
                    description=first_line,
                    source_file=rel,
                    triggers=tuple(normalize_utterance(first_line).split()[:6]),
                    tags=("ast", node.name.lower()),
                    digest_sha256=digest,
                )
            )
        return out

    def rank_options_for_utterance(
        self,
        utterance: str,
        limit: int = 4,
        fallback_options: list[ActionOption] | None = None,
    ) -> list[ActionOption]:
        if not self.capabilities:
            self.scan_all()

        norm = normalize_utterance(utterance)
        tokens = {t for t in re.split(r"\W+", norm) if len(t) > 1}
        scored: list[tuple[int, RepoCapability]] = []

        for cap in self.capabilities:
            haystack = " ".join(
                [cap.action_id, cap.label, cap.repo, cap.description, *cap.triggers, *cap.tags]
            ).lower()
            score = sum(3 for tok in tokens if tok in cap.triggers)
            score += sum(2 for tok in tokens if tok in cap.action_id.lower() or tok in cap.tags)
            score += sum(1 for tok in tokens if tok in haystack)
            if score > 0:
                scored.append((score, cap))

        scored.sort(key=lambda pair: (-pair[0], pair[1].repo.lower(), pair[1].action_id.lower()))
        top = [
            ActionOption(
                action_id=cap.action_id,
                label=f"{cap.label} ({cap.repo})",
                repo=cap.repo,
                description=cap.description,
            )
            for _, cap in scored[:limit]
        ]

        if top:
            return top

        # If nothing matched by keyword, surface one representative capability per repo.
        seen_repos: set[str] = set()
        broad: list[ActionOption] = []
        for cap in self.capabilities:
            if cap.repo in seen_repos:
                continue
            seen_repos.add(cap.repo)
            broad.append(
                ActionOption(
                    action_id=cap.action_id,
                    label=f"{cap.label} ({cap.repo})",
                    repo=cap.repo,
                    description=cap.description,
                )
            )
            if len(broad) >= limit:
                break

        return broad or (fallback_options or [])
