from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

ActionType = Literal["DENY", "QUARANTINE", "STRIP_HEADERS", "REQUIRE_RECEIPT"]


@dataclass(frozen=True)
class DefenseRule:
    rule_id: str
    attack_class: str          # e.g. "prompt_injection", "untrusted_domain", "replay"
    fingerprint: str           # sha256 of normalized indicator
    action: ActionType
    match_domain: str = ""
    match_pattern: str = ""
    created_at: int = 0
    last_seen: int = 0
    hits: int = 1
    status: Literal["active", "candidate", "retired"] = "candidate"


class DefenseCatalog:
    """Append-mostly, HMAC-signed defense catalog for AnnonOS."""

    def __init__(self, catalog_path: Path, signing_key: bytes, promote_after_hits: int = 2) -> None:
        self.catalog_path = catalog_path
        self.signing_key = signing_key
        self.promote_after_hits = promote_after_hits
        self.rules: dict[str, DefenseRule] = {}
        self._load_if_exists()

    def _canonical_bytes(self, rules_payload: list[dict]) -> bytes:
        return json.dumps(rules_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def _sign(self, rules_payload: list[dict]) -> str:
        return hmac.new(self.signing_key, self._canonical_bytes(rules_payload), hashlib.sha256).hexdigest()

    def _load_if_exists(self) -> None:
        if not self.catalog_path.exists():
            return
        doc = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        entries = doc.get("rules", [])
        expected_sig = doc.get("signature_hex", "")
        actual_sig = self._sign(entries)
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise ValueError("Defense catalog signature verification failed; refusing to load.")
        for item in entries:
            rule = DefenseRule(**item)
            self.rules[rule.fingerprint] = rule

    def save(self) -> None:
        entries = [asdict(self.rules[k]) for k in sorted(self.rules)]
        doc = {
            "schema_version": 1,
            "updated_at": int(time.time()),
            "rules": entries,
            "signature_hex": self._sign(entries),
        }
        self.catalog_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.catalog_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        tmp.replace(self.catalog_path)

    @staticmethod
    def fingerprint_indicator(attack_class: str, domain: str = "", pattern: str = "") -> str:
        raw = f"{attack_class}|{domain.lower().strip()}|{pattern.strip()}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def record_defense(
        self,
        attack_class: str,
        action: ActionType,
        domain: str = "",
        pattern: str = "",
        now_ts: int | None = None,
    ) -> DefenseRule:
        now = int(time.time()) if now_ts is None else now_ts
        fp = self.fingerprint_indicator(attack_class, domain, pattern)
        existing = self.rules.get(fp)

        if existing is None:
            rule = DefenseRule(
                rule_id=f"def-{fp[:12]}",
                attack_class=attack_class,
                fingerprint=fp,
                action=action,
                match_domain=domain.lower().strip(),
                match_pattern=pattern.strip(),
                created_at=now,
                last_seen=now,
                hits=1,
                status="candidate" if self.promote_after_hits > 1 else "active",
            )
        else:
            hits = existing.hits + 1
            status = "active" if hits >= self.promote_after_hits else existing.status
            rule = DefenseRule(
                rule_id=existing.rule_id,
                attack_class=existing.attack_class,
                fingerprint=existing.fingerprint,
                action=action,
                match_domain=existing.match_domain,
                match_pattern=existing.match_pattern,
                created_at=existing.created_at,
                last_seen=now,
                hits=hits,
                status=status,
            )

        self.rules[fp] = rule
        self.save()
        return rule

    def match_active_defenses(self, domain: str = "", text: str = "") -> list[DefenseRule]:
        domain_norm = domain.lower().strip()
        hits: list[DefenseRule] = []
        for rule in self.rules.values():
            if rule.status != "active":
                continue
            domain_match = bool(rule.match_domain and rule.match_domain == domain_norm)
            pattern_match = bool(rule.match_pattern and rule.match_pattern.lower() in text.lower())
            if domain_match or pattern_match:
                hits.append(rule)
        return hits
