from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass, field
from typing import Literal

RouteDirection = Literal["outbound", "inbound"]
DataOrigin = Literal["internal_repo", "foreign_web", "peer_bot"]
Verdict = Literal["ALLOW", "QUARANTINE", "DENY"]

ALLOWED_BOTS = {
    "warden",
    "engineer",
    "handyman",
    "thequartermaster",
    "nerd-bot",
    "librarian",
}

ALLOWED_REPOS = {
    "PMR-Pubclications/Trust-Main",
    "PMR-Pubclications/Navigator",
    "PMR-Pubclications/diagnostic",
    "PMR-Pubclications/AnnonOS",
}

# Basic prompt/script-injection and control-character checks for foreign payloads.
SUSPICIOUS_PATTERNS = (
    re.compile(r"<\s*script\b", re.IGNORECASE),
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"\b(curl|wget|invoke-webrequest|powershell)\s+", re.IGNORECASE),
    re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]"),
)


@dataclass(frozen=True)
class LiaisonEnvelope:
    message_id: str
    direction: RouteDirection
    origin: DataOrigin
    source_bot: str
    target_bot: str
    source_repo: str
    target_repo: str
    issued_at: int
    payload_sha256: str
    payload: dict
    signature_hex: str


@dataclass(frozen=True)
class FirewallDecision:
    verdict: Verdict
    message_id: str
    origin: DataOrigin
    reasons: tuple[str, ...]
    verified_digest: str


@dataclass
class AnnonOSAssistant:
    """Communications officer, OS firewall, and secondary verifier for Trust-Main."""

    bus_secret: bytes
    warden_attestation_secret: bytes
    trusted_foreign_domains: set[str] = field(default_factory=set)
    max_skew_s: int = 60
    _seen_ids: dict[str, int] = field(default_factory=dict)

    def _canonical_bytes(self, env: LiaisonEnvelope) -> bytes:
        body = {
            "message_id": env.message_id,
            "direction": env.direction,
            "origin": env.origin,
            "source_bot": env.source_bot,
            "target_bot": env.target_bot,
            "source_repo": env.source_repo,
            "target_repo": env.target_repo,
            "issued_at": env.issued_at,
            "payload_sha256": env.payload_sha256,
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def compute_payload_sha256(payload: dict) -> str:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def sign_envelope(self, env: LiaisonEnvelope) -> str:
        return hmac.new(self.bus_secret, self._canonical_bytes(env), hashlib.sha256).hexdigest()

    def _check_replay(self, message_id: str, now_ts: int) -> bool:
        expired = [k for k, exp in self._seen_ids.items() if exp <= now_ts]
        for k in expired:
            del self._seen_ids[k]
        if message_id in self._seen_ids:
            return False
        self._seen_ids[message_id] = now_ts + 300
        return True

    def _scan_foreign_payload(self, payload: dict) -> list[str]:
        """Secondary inspection for data sourced outside internal repositories."""
        reasons: list[str] = []
        serialized = json.dumps(payload, ensure_ascii=False)

        for pat in SUSPICIOUS_PATTERNS:
            if pat.search(serialized):
                reasons.append(f"foreign_pattern_match:{pat.pattern}")

        source_url = str(payload.get("source_url", "")).strip()
        if payload.get("origin") == "foreign_web" or source_url:
            domain = self._extract_domain(source_url)
            if not domain:
                reasons.append("foreign_missing_source_domain")
            elif self.trusted_foreign_domains and domain not in self.trusted_foreign_domains:
                reasons.append(f"untrusted_foreign_domain:{domain}")

        if not payload.get("primary_verification_hash"):
            reasons.append("missing_primary_verification_hash")

        return reasons

    @staticmethod
    def _extract_domain(url: str) -> str:
        if "://" not in url:
            return ""
        host = url.split("://", 1)[1].split("/", 1)[0].lower()
        return host.split(":", 1)[0]

    def verify_warden_return_receipt(self, payload: dict) -> bool:
        """Optional secondary check that foreign data carries a Warden-signed receipt."""
        sig = str(payload.get("warden_receipt_sig", ""))
        digest = str(payload.get("payload_sha256", ""))
        if not sig or not digest:
            return False
        expected = hmac.new(self.warden_attestation_secret, digest.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig)

    def route_message(self, env: LiaisonEnvelope, now_ts: int | None = None) -> FirewallDecision:
        now = int(time.time()) if now_ts is None else now_ts
        reasons: list[str] = []

        # 1. Firewall boundary checks (bots, repos, freshness, replay, bus HMAC).
        if env.source_bot not in ALLOWED_BOTS or env.target_bot not in ALLOWED_BOTS:
            reasons.append("bot_not_allowlisted")
        if env.source_repo not in ALLOWED_REPOS or env.target_repo not in ALLOWED_REPOS:
            reasons.append("repo_not_allowlisted")
        if abs(now - env.issued_at) > self.max_skew_s:
            reasons.append("stale_or_skewed_envelope")
        if not self._check_replay(env.message_id, now):
            reasons.append("replay_detected")

        expected_sig = self.sign_envelope(env)
        if not hmac.compare_digest(expected_sig, env.signature_hex):
            reasons.append("invalid_bus_signature")

        # 2. Payload digest integrity.
        actual_digest = self.compute_payload_sha256(env.payload)
        if actual_digest != env.payload_sha256:
            reasons.append("payload_digest_mismatch")

        # 3. Secondary verification on foreign data returning toward Trust-Main.
        quarantine_only = False
        if env.origin == "foreign_web" and env.target_bot == "warden":
            foreign_issues = self._scan_foreign_payload(env.payload)
            if foreign_issues:
                reasons.extend(foreign_issues)
                quarantine_only = True
            if not self.verify_warden_return_receipt(env.payload):
                reasons.append("missing_or_invalid_warden_receipt")
                quarantine_only = True

        if reasons and quarantine_only and "invalid_bus_signature" not in reasons and "replay_detected" not in reasons:
            verdict: Verdict = "QUARANTINE"
        elif reasons:
            verdict = "DENY"
        else:
            verdict = "ALLOW"

        return FirewallDecision(
            verdict=verdict,
            message_id=env.message_id,
            origin=env.origin,
            reasons=tuple(reasons),
            verified_digest=actual_digest,
        )
