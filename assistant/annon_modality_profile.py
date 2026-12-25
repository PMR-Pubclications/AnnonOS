from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ModalityMode = Literal["responder", "accessibility", "hybrid"]


@dataclass(frozen=True)
class ModalityProfile:
    """Shared I/O contract for AnnonOS across responders and disabled users."""

    mode: ModalityMode = "hybrid"
    auto_speak_all: bool = True
    syllable_pacing: bool = True
    phonetic_codes: bool = True
    haptic_primary: bool = False
    barge_in_enabled: bool = True
    max_spoken_chars: int = 240
    repeat_on_error: bool = True

    @classmethod
    def for_responder(cls) -> ModalityProfile:
        return cls(
            mode="responder",
            auto_speak_all=True,
            syllable_pacing=True,
            phonetic_codes=True,
            haptic_primary=False,
            barge_in_enabled=True,
            max_spoken_chars=180,
            repeat_on_error=True,
        )

    @classmethod
    def for_accessibility(cls) -> ModalityProfile:
        return cls(
            mode="accessibility",
            auto_speak_all=True,
            syllable_pacing=False,
            phonetic_codes=False,
            haptic_primary=True,
            barge_in_enabled=False,
            max_spoken_chars=360,
            repeat_on_error=True,
        )
