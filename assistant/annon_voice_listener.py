from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

ActionHandler = Callable[[str, dict[str, Any]], dict[str, Any]]


class AudioSink(Protocol):
    def speak(self, text: str, lang: str = "en") -> None: ...


class HapticSink(Protocol):
    def vibrate_frames(self, frames: list[dict[str, Any]]) -> None: ...


class SttBackend(Protocol):
    def listen_once(self, lang: str = "en") -> str: ...


@dataclass(frozen=True)
class ActionOption:
    action_id: str
    label: str
    repo: str
    description: str


def normalize_utterance(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\s\u0400-\u04FF-]+", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def build_haptic_frames(text: str, mode: str = "prompt", max_chars: int = 32) -> list[dict[str, Any]]:
    prefix_pulse = 180 if mode == "prompt" else 90
    frames: list[dict[str, Any]] = [{"kind": "header", "amplitude": 210, "pulse_ms": prefix_pulse, "pause_ms": 110}]
    for ch in text.lower()[:max_chars]:
        if ch.isspace():
            frames.append({"char": " ", "amplitude": 0, "pulse_ms": 0, "pause_ms": 170})
            continue
        digest = hashlib.sha256(ch.encode("utf-8")).digest()
        frames.append({
            "char": ch,
            "amplitude": 100 + (digest[0] % 156),
            "pulse_ms": 55 + ((digest[1] % 4) * 25),
            "pause_ms": 65,
        })
    return frames


class AdaptiveVoiceListener:
    """Voice-to-text listener with audible/haptic feedback and learned command bindings."""

    DEFAULT_OPTIONS: dict[str, list[ActionOption]] = {
        "directions": [
            ActionOption("maps_directions", "Google Maps turn-by-turn", "Navigator", "Open street navigation"),
            ActionOption("bus_schedule", "Transit & bus schedule", "MunicipalResources-", "Check upcoming bus arrivals"),
            ActionOption("navigator_route", "AnnonOS field route", "Navigator", "Dispatch via internal waypoint table"),
        ],
    }

    def __init__(
        self,
        db_path: Path,
        stt: SttBackend,
        audio: AudioSink,
        haptics: HapticSink,
        handlers: dict[str, ActionHandler],
        vocab_bridge: Any | None = None,
        visual_sink: Callable[[str, list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.db_path = db_path
        self.stt = stt
        self.audio = audio
        self.haptics = haptics
        self.handlers = handlers
        self.vocab_bridge = vocab_bridge
        self.visual_sink = visual_sink
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS learned_bindings (
                    phrase_key TEXT PRIMARY KEY,
                    raw_example TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    repo TEXT NOT NULL,
                    use_count INTEGER NOT NULL DEFAULT 1,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vocab_aliases (
                    alias TEXT PRIMARY KEY,
                    canonical_key TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                """
            )

    def _verbalize(self, phrase: str, codes: dict[str, str] | None = None) -> str:
        if self.vocab_bridge is not None:
            return self.vocab_bridge.verbalize(phrase, codes=codes)
        return phrase

    def _present(self, text: str, mode: str = "info") -> list[dict[str, Any]]:
        frames = build_haptic_frames(text, mode=mode)
        if self.visual_sink is not None:
            self.visual_sink(text, frames)
        self.haptics.vibrate_frames(frames)
        self.audio.speak(text)
        return frames

    def get_binding(self, phrase_key: str) -> sqlite3.Row | None:
        with self._connect() as conn:
            alias_row = conn.execute(
                "SELECT canonical_key FROM vocab_aliases WHERE alias = ?",
                (phrase_key,),
            ).fetchone()
            lookup_key = alias_row["canonical_key"] if alias_row else phrase_key
            return conn.execute(
                "SELECT * FROM learned_bindings WHERE phrase_key = ?",
                (lookup_key,),
            ).fetchone()

    def learn_binding(
        self,
        phrase: str,
        action_id: str,
        repo: str,
        aliases: list[str] | None = None,
    ) -> None:
        key = normalize_utterance(phrase)
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO learned_bindings (phrase_key, raw_example, action_id, repo, use_count, updated_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(phrase_key) DO UPDATE SET
                    action_id = excluded.action_id,
                    repo = excluded.repo,
                    updated_at = excluded.updated_at
                """,
                (key, phrase, action_id, repo, now),
            )
            for alias in aliases or []:
                alias_key = normalize_utterance(alias)
                if alias_key:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO vocab_aliases (alias, canonical_key, created_at)
                        VALUES (?, ?, ?)
                        """,
                        (alias_key, key, now),
                    )

    def _prompt_selection(self, phrase_key: str, options: list[ActionOption]) -> ActionOption:
        menu_text = "Select option: " + ", ".join(
            f"{idx + 1} for {opt.label}" for idx, opt in enumerate(options)
        )
        self._present(self._verbalize(menu_text), mode="prompt")

        # Accept either a spoken index ("1", "two", "bus") or a direct STT reply.
        reply = normalize_utterance(self.stt.listen_once())
        word_to_idx = {"1": 0, "one": 0, "wun": 0, "2": 1, "two": 1, "too": 1, "3": 2, "three": 2, "tree": 2}
        if reply in word_to_idx and word_to_idx[reply] < len(options):
            return options[word_to_idx[reply]]

        for opt in options:
            if any(tok in reply for tok in normalize_utterance(opt.label).split() if len(tok) > 3):
                return opt

        return options[0]

    def handle_utterance(self, transcript: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        ctx = dict(context or {})
        phrase_key = normalize_utterance(transcript)
        binding = self.get_binding(phrase_key)

        if binding is None:
            options = self.DEFAULT_OPTIONS.get(
                phrase_key,
                [
                    ActionOption("maps_directions", "Google Maps turn-by-turn", "Navigator", "Fallback map route"),
                    ActionOption("bus_schedule", "Transit & bus schedule", "MunicipalResources-", "Fallback transit lookup"),
                ],
            )
            chosen = self._prompt_selection(phrase_key, options)
            self.learn_binding(phrase_key, chosen.action_id, chosen.repo, aliases=[transcript])
            action_id, repo = chosen.action_id, chosen.repo
            learned_now = True
            with self._connect() as conn:
                conn.execute(
                    "UPDATE learned_bindings SET use_count = use_count + 1, updated_at = ? WHERE phrase_key = ?",
                    (int(time.time()), phrase_key),
                )
        else:
            action_id = binding["action_id"]
            repo = binding["repo"]
            learned_now = False
            with self._connect() as conn:
                conn.execute(
                    "UPDATE learned_bindings SET use_count = use_count + 1, updated_at = ? WHERE phrase_key = ?",
                    (int(time.time()), binding["phrase_key"]),
                )

        handler = self.handlers.get(action_id)
        if handler is None:
            msg = self._verbalize("Action handler missing", {"action": action_id})
            self._present(msg, mode="prompt")
            return {"ok": False, "phrase_key": phrase_key, "action_id": action_id, "error": "missing_handler"}

        result = handler(transcript, ctx)
        status_phrase = (
            f"Learned and ran {action_id}" if learned_now else f"Running {action_id}"
        )
        readout = self._verbalize(status_phrase, {"repo": repo})
        frames = self._present(readout, mode="confirm")
        return {
            "ok": True,
            "phrase_key": phrase_key,
            "action_id": action_id,
            "repo": repo,
            "learned_now": learned_now,
            "haptic_frames": len(frames),
            "result": result,
        }
