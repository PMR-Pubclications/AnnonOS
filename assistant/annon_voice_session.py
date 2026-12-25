from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from annon_voice_listener import AdaptiveVoiceListener, build_haptic_frames


@dataclass
class ConversationTurn:
    role: str  # "user" | "assistant" | "system"
    raw_text: str
    spoken_text: str
    timestamp: int = field(default_factory=lambda: int(time.time()))
    meta: dict[str, Any] = field(default_factory=dict)


def summarize_for_speech(payload: Any, max_chars: int = 240) -> str:
    """Turn dicts, receipts, or errors into a concise sentence suitable for TTS."""
    if isinstance(payload, str):
        text = payload
    elif isinstance(payload, dict):
        if "spoken_summary" in payload and payload["spoken_summary"]:
            text = str(payload["spoken_summary"])
        elif payload.get("ok") is False:
            text = f"Action failed: {payload.get('error', 'unknown error')}."
        elif "action_id" in payload:
            prefix = "Learned and ran" if payload.get("learned_now") else "Ran"
            text = f"{prefix} {payload['action_id']} from {payload.get('repo', 'local')}."
        else:
            text = json.dumps(payload, ensure_ascii=True)
    else:
        text = str(payload)

    text = " ".join(text.split()).strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


class NaturalVoiceSession:
    """Turn-based conversational wrapper that automatically speaks every response."""

    def __init__(
        self,
        listener: AdaptiveVoiceListener,
        max_turns: int = 24,
        auto_readback: bool = True,
        speak_errors: bool = True,
    ) -> None:
        self.listener = listener
        self.max_turns = max_turns
        self.auto_readback = auto_readback
        self.speak_errors = speak_errors
        self.history: list[ConversationTurn] = []

    def _record(self, role: str, raw_text: str, spoken_text: str, **meta: Any) -> None:
        self.history.append(
            ConversationTurn(role=role, raw_text=raw_text, spoken_text=spoken_text, meta=meta)
        )
        if len(self.history) > self.max_turns:
            self.history = self.history[-self.max_turns :]

    def emit_assistant_reply(
        self,
        display_text: str,
        *,
        codes: dict[str, str] | None = None,
        mode: str = "info",
        spoken_override: str | None = None,
    ) -> dict[str, Any]:
        base_speech = spoken_override if spoken_override is not None else summarize_for_speech(display_text)
        spoken = (
            self.listener._verbalize(base_speech, codes=codes)
            if self.auto_readback
            else ""
        )
        frames = build_haptic_frames(spoken or display_text, mode=mode)

        if self.listener.visual_sink is not None:
            self.listener.visual_sink(display_text, frames)
        if self.auto_readback:
            self.listener.haptics.vibrate_frames(frames)
            self.listener.audio.speak(spoken)

        self._record("assistant", display_text, spoken, mode=mode, codes=codes or {})
        return {"display": display_text, "spoken": spoken, "haptic_frames": len(frames)}

    def turn(self, transcript: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        clean = transcript.strip()
        if not clean:
            return self.emit_assistant_reply("Didn't catch that.", mode="prompt")

        self._record("user", clean, clean)

        # Lightweight conversational controls without breaking learned command bindings.
        lowered = clean.lower()
        if lowered in {"repeat", "say again", "repeat that"} and self.history:
            last_assistant = next((t for t in reversed(self.history) if t.role == "assistant"), None)
            if last_assistant:
                return self.emit_assistant_reply(
                    last_assistant.raw_text,
                    spoken_override=last_assistant.spoken_text,
                    mode="info",
                )

        try:
            outcome = self.listener.handle_utterance(clean, context=context)
        except Exception as exc:  # noqa: BLE001 - surface controlled spoken/haptic error
            err_msg = f"{type(exc).__name__}: {exc}"
            if self.speak_errors:
                reply = self.emit_assistant_reply(err_msg, mode="prompt")
            else:
                reply = {"display": err_msg, "spoken": "", "haptic_frames": 0}
            return {"ok": False, "error": err_msg, **reply}

        result_detail = outcome.get("result")
        if isinstance(result_detail, dict) and result_detail.get("spoken_summary"):
            display_text = str(result_detail["spoken_summary"])
        else:
            display_text = summarize_for_speech(outcome)

        codes = {"repo": outcome["repo"]} if outcome.get("repo") else None
        reply = self.emit_assistant_reply(display_text, codes=codes, mode="confirm")
        return {**outcome, **reply}

    def run_loop(self, max_cycles: int | None = None, stop_phrases: tuple[str, ...] = ("stop", "exit", "quit")) -> None:
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            cycles += 1
            heard = self.listener.stt.listen_once()
            if heard.strip().lower() in stop_phrases:
                self.emit_assistant_reply("Session closed.", mode="info")
                break
            self.turn(heard)
