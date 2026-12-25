from __future__ import annotations

import re
from dataclasses import dataclass

from verbal_vs_packet import LangCode, VerbalPolicy

NATO_ALPHABET: dict[str, str] = {
    "A": "Alfa", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo",
    "F": "Foxtrot", "G": "Golf", "H": "Hotel", "I": "India", "J": "Juliet",
    "K": "Kilo", "L": "Lima", "M": "Mike", "N": "November", "O": "Oscar",
    "P": "Papa", "Q": "Quebec", "R": "Romeo", "S": "Sierra", "T": "Tango",
    "U": "Uniform", "V": "Victor", "W": "Whiskey", "X": "X-ray", "Y": "Yankee",
    "Z": "Zulu",
}

DIGIT_WORDS: dict[str, str] = {
    "0": "Zero", "1": "Wun", "2": "Too", "3": "Tree", "4": "Fower",
    "5": "Fife", "6": "Six", "7": "Seven", "8": "Ait", "9": "Niner",
}

_VOWEL_GROUP_RE = re.compile(r"[aeiouy]+", re.IGNORECASE)


def spell_phonetic(code: str, use_radio_digits: bool = True) -> str:
    """Spell callsigns, hashes, plates, or execution IDs using the phonetic alphabet."""
    parts: list[str] = []
    for ch in code.upper():
        if ch in NATO_ALPHABET:
            parts.append(NATO_ALPHABET[ch])
        elif ch.isdigit():
            parts.append(DIGIT_WORDS[ch] if use_radio_digits else ch)
        elif ch in ("-", "_", "/"):
            parts.append("dash")
    return " ".join(parts)


def syllabify_word(word: str) -> str:
    """Lightweight deterministic syllable splitter for loud-environment TTS pacing."""
    if len(word) <= 3 or not word.isalpha():
        return word
    # Split after vowel clusters when followed by consonant + vowel (heuristic pacing aid).
    paced = re.sub(r"([aeiouyAEIOU]+)([bcdfghjklmnpqrstvwxyzBCDFGHJKLMNPQRSTVWXYZ])([aeiouyAEIOU])", r"\1-\2\3", word)
    return paced


@dataclass(frozen=True)
class FirstResponderVoiceProfile:
    """High-noise verbal layer: C->S/article-free base + syllable pacing + phonetic codes."""

    verbal_policy: VerbalPolicy
    syllable_pacing: bool = True
    use_radio_digits: bool = True

    def pace_phrase(self, text: str, lang: LangCode = "en") -> str:
        base = self.verbal_policy.render_verbal(text, lang=lang)
        if not self.syllable_pacing or lang != "en":
            return base
        tokens = base.split()
        return " ".join(syllabify_word(tok) for tok in tokens)

    def build_radio_readback(
        self,
        status_phrase: str,
        critical_codes: dict[str, str] | None = None,
        lang: LangCode = "en",
    ) -> str:
        """Produce a noise-resilient spoken confirmation without altering packet payloads."""
        paced = self.pace_phrase(status_phrase, lang=lang)
        if not critical_codes:
            return paced

        spelled_segments = [
            f"{label}: {spell_phonetic(value, use_radio_digits=self.use_radio_digits)}"
            for label, value in critical_codes.items()
        ]
        return f"{paced} | " + " ; ".join(spelled_segments)
