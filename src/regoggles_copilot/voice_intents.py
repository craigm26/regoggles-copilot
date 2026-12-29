"""Offline deterministic voice intent parser for Seeed Studio reGoggles A1011.

Designed for the Wuqi-Micro WQ7036AX always-on voice wake + local ASR pipeline
on high-noise industrial floors. Requires zero external dependencies or network
calls and prioritizes safety-critical halt/hazard utterances over confirmation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Wake-word prefixes commonly emitted by always-on keyword spotting (WQ7036AX)
_WAKE_PREFIX_RE = re.compile(
    r"^(?:(?:hey|ok|okay|hi)\s+)?(?:re\s*goggles|regoggles|goggles|copilot)\b[\s,:;-]*",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s']+")
_WHITESPACE_RE = re.compile(r"\s+")

SOP_TARGETS: dict[str, dict[str, str]] = {
    "loto": {
        "sop_key": "loto",
        "sop_file": "sops/electrical_panel_loto.yaml",
        "label": "Electrical Panel LOTO",
    },
    "cnc": {
        "sop_key": "cnc",
        "sop_file": "sops/cnc_pre_shift_safety.yaml",
        "label": "CNC Pre-Shift Safety",
    },
    "forklift": {
        "sop_key": "forklift",
        "sop_file": "sops/warehouse_forklift_walkaround.yaml",
        "label": "Warehouse Forklift Walkaround",
    },
}


@dataclass(frozen=True)
class VoiceIntent:
    """Typed result of deterministic frontline voice command parsing."""

    action: str
    confidence: float
    normalized_text: str
    args: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "confidence": round(self.confidence, 3),
            "normalized_text": self.normalized_text,
            "args": dict(self.args),
        }


@dataclass(frozen=True)
class _IntentRule:
    action: str
    exact_phrases: tuple[str, ...]
    patterns: tuple[re.Pattern[str], ...]
    default_args: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    examples: tuple[str, ...] = ()


def _word_patterns(*phrases: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(rf"\b{re.escape(p)}\b") for p in phrases)


# Ordered strictly by operational safety priority:
# 1. Safety halt / hazard stop always wins over confirmation words.
# 2. Explicit SOP launches, capture, thermal, battery, status, repeat.
# 3. Negations / issue flags before affirmative confirmation.
_INTENT_RULES: tuple[_IntentRule, ...] = (
    _IntentRule(
        action="hazard_stop",
        exact_phrases=(
            "stop",
            "halt",
            "abort",
            "hazard",
            "stop hazard",
            "danger",
            "emergency",
            "unsafe",
            "red alert",
            "e stop",
            "estop",
        ),
        patterns=_word_patterns(
            "stop hazard",
            "red alert",
            "emergency",
            "hazard",
            "danger",
            "unsafe",
            "live wire",
            "live bus",
            "arc flash",
            "oil spill",
            "hydraulic leak",
            "fire",
            "smoke",
            "halt",
            "abort",
            "e stop",
            "estop",
            "stop",
        ),
        default_args={"severity": "critical"},
        description="Immediately halt SOP and raise visual/audio hazard alert",
        examples=("stop hazard", "danger", "emergency halt"),
    ),
    _IntentRule(
        action="capture_photo",
        exact_phrases=(
            "take photo",
            "take a photo",
            "take picture",
            "take a picture",
            "capture",
            "capture frame",
            "snapshot",
            "snap",
            "photo",
            "picture",
        ),
        patterns=_word_patterns(
            "take photo",
            "take a photo",
            "take picture",
            "take a picture",
            "capture frame",
            "capture image",
            "save frame",
            "snapshot",
            "capture",
            "snap",
            "photo",
            "picture",
        ),
        default_args={"channel": "camerad.snapshot"},
        description="Capture an egocentric inspection keyframe via camerad",
        examples=("take photo", "capture frame", "snapshot"),
    ),
    _IntentRule(
        action="check_thermal",
        exact_phrases=(
            "how hot",
            "temperature",
            "temp",
            "thermal",
            "thermal status",
            "check temperature",
            "check temp",
            "too hot",
            "overheating",
        ),
        patterns=_word_patterns(
            "how hot",
            "check temperature",
            "check temp",
            "thermal status",
            "temple temp",
            "temperature",
            "overheating",
            "thermal",
            "too hot",
            "temp",
        ),
        default_args={"metric": "temp_c"},
        description="Read sealed-temple thermal telemetry and governor state",
        examples=("how hot", "thermal status", "check temp"),
    ),
    _IntentRule(
        action="check_battery",
        exact_phrases=(
            "battery",
            "battery level",
            "check battery",
            "how much battery",
            "power level",
            "charge",
        ),
        patterns=_word_patterns(
            "battery level",
            "check battery",
            "how much battery",
            "power level",
            "battery",
            "charge left",
            "charge",
        ),
        default_args={"metric": "battery_pct"},
        description="Read remaining reGoggles battery percentage",
        examples=("battery", "battery level", "how much battery"),
    ),
    _IntentRule(
        action="device_status",
        exact_phrases=(
            "status",
            "device status",
            "system status",
            "health",
            "device health",
            "diagnostics",
        ),
        patterns=_word_patterns(
            "device status",
            "system status",
            "device health",
            "system health",
            "diagnostics",
            "status",
            "health",
        ),
        default_args={"channel": "sysd.health"},
        description="Summarize device health (temperature, battery, stream profile, ToF)",
        examples=("status", "device health"),
    ),
    _IntentRule(
        action="repeat",
        exact_phrases=(
            "repeat",
            "repeat that",
            "say again",
            "say that again",
            "what was that",
            "pardon",
            "come again",
            "again",
        ),
        patterns=_word_patterns(
            "repeat that",
            "say that again",
            "say again",
            "what was that",
            "come again",
            "read again",
            "repeat",
            "pardon",
            "again",
        ),
        default_args={},
        description="Replay the active SOP step prompt on open-ear speakers",
        examples=("repeat that", "say again"),
    ),
    _IntentRule(
        action="flag_issue",
        exact_phrases=(
            "flag issue",
            "flag problem",
            "flag",
            "reject",
            "shake",
            "fail",
            "failed",
            "not good",
            "no good",
            "do not confirm",
            "don't confirm",
            "dont confirm",
            "defect",
            "issue",
            "problem",
            "damaged",
            "broken",
            "no",
            "nope",
        ),
        patterns=_word_patterns(
            "flag issue",
            "flag problem",
            "not good",
            "no good",
            "do not confirm",
            "don't confirm",
            "dont confirm",
            "not okay",
            "not ok",
            "needs repair",
            "flag",
            "reject",
            "shake",
            "failed",
            "fail",
            "defect",
            "damaged",
            "broken",
            "issue",
            "problem",
            "nope",
            "no",
        ),
        default_args={"gesture_equivalent": "shake"},
        description="Flag current step as failed / needs supervisor review (shake equivalent)",
        examples=("flag issue", "shake", "not good", "reject"),
    ),
    _IntentRule(
        action="confirm",
        exact_phrases=(
            "confirm",
            "confirmed",
            "looks good",
            "all good",
            "good to go",
            "nod",
            "pass",
            "passed",
            "verified",
            "approve",
            "approved",
            "yes",
            "yep",
            "yeah",
            "ok",
            "okay",
            "next",
            "next step",
            "done",
            "clear",
        ),
        patterns=_word_patterns(
            "looks good",
            "all good",
            "good to go",
            "next step",
            "confirmed",
            "confirm",
            "verified",
            "approved",
            "approve",
            "passed",
            "pass",
            "nod",
            "okay",
            "yeah",
            "yep",
            "yes",
            "ok",
            "next",
            "done",
        ),
        default_args={"gesture_equivalent": "nod"},
        description="Confirm current inspection step hands-free (nod equivalent)",
        examples=("confirm", "looks good", "nod", "next step"),
    ),
    _IntentRule(
        action="help",
        exact_phrases=(
            "help",
            "commands",
            "voice commands",
            "what can i say",
            "menu",
        ),
        patterns=_word_patterns(
            "what can i say",
            "voice commands",
            "commands",
            "help",
            "menu",
        ),
        default_args={},
        description="Speak concise list of supported hands-free voice commands",
        examples=("help", "what can i say"),
    ),
)

_SOP_START_VERB_RE = re.compile(r"\b(?:start|run|begin|launch|open|load|do)\b")
_SOP_SYNONYMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("loto", ("loto", "lockout", "lock out", "tagout", "tag out", "electrical", "panel")),
    ("cnc", ("cnc", "mill", "lathe", "workcell", "machine shop")),
    ("forklift", ("forklift", "fork lift", "walkaround", "walk around", "lift truck", "warehouse")),
)


def normalize_utterance(text: str) -> tuple[str, bool]:
    """Normalize noisy ASR transcript and strip optional WQ7036AX wake-word prefix."""
    cleaned = _NON_ALNUM_RE.sub(" ", text.strip().lower())
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if not cleaned:
        return "", False

    stripped = _WAKE_PREFIX_RE.sub("", cleaned).strip()
    if stripped and stripped != cleaned:
        return stripped, True
    return cleaned, False


def _match_start_sop(normalized: str) -> VoiceIntent | None:
    has_verb = bool(_SOP_START_VERB_RE.search(normalized))
    has_sop_word = bool(re.search(r"\b(?:sop|checklist|inspection|walkaround)\b", normalized))

    for sop_key, keywords in _SOP_SYNONYMS:
        matched_kw = [kw for kw in keywords if re.search(rf"\b{re.escape(kw)}\b", normalized)]
        if matched_kw and (has_verb or has_sop_word or normalized in keywords):
            meta = SOP_TARGETS[sop_key]
            exact_like = normalized in {f"start {sop_key}", f"run {sop_key}", f"begin {sop_key}", sop_key}
            conf = 0.96 if exact_like else (0.91 if has_verb else 0.84)
            return VoiceIntent(
                action="start_sop",
                confidence=conf,
                normalized_text=normalized,
                args={"sop_key": meta["sop_key"], "sop_file": meta["sop_file"]},
            )

    if has_verb and has_sop_word:
        return VoiceIntent(
            action="start_sop",
            confidence=0.80,
            normalized_text=normalized,
            args={"sop_key": "default", "sop_file": SOP_TARGETS["loto"]["sop_file"]},
        )
    return None


class VoiceIntentParser:
    """Deterministic zero-dependency intent parser for frontline voice wake commands."""

    def parse(self, text: str) -> VoiceIntent:
        normalized, wake_stripped = normalize_utterance(text)
        if not normalized:
            return VoiceIntent(
                action="unknown",
                confidence=0.0,
                normalized_text="",
                args={"reason": "empty_utterance"},
            )

        # Safety-critical halt check runs first even if user mentions an SOP name.
        hazard_rule = _INTENT_RULES[0]
        hazard_match = self._match_rule(hazard_rule, normalized, wake_stripped)
        if hazard_match is not None:
            return hazard_match

        # Check explicit SOP start intents before generic rules (so "start forklift" doesn't fall through).
        sop_intent = _match_start_sop(normalized)
        if sop_intent is not None:
            if wake_stripped:
                return VoiceIntent(
                    action=sop_intent.action,
                    confidence=sop_intent.confidence,
                    normalized_text=sop_intent.normalized_text,
                    args={**sop_intent.args, "wake_word_stripped": True},
                )
            return sop_intent

        for rule in _INTENT_RULES[1:]:
            matched = self._match_rule(rule, normalized, wake_stripped)
            if matched is not None:
                return matched

        return VoiceIntent(
            action="unknown",
            confidence=0.0,
            normalized_text=normalized,
            args={
                "suggestion": (
                    "Try: confirm, repeat that, flag issue, stop hazard, "
                    "take photo, how hot, battery, start loto, start cnc, start forklift, or help."
                )
            },
        )

    @staticmethod
    def _match_rule(rule: _IntentRule, normalized: str, wake_stripped: bool) -> VoiceIntent | None:
        args = dict(rule.default_args)
        if wake_stripped:
            args["wake_word_stripped"] = True

        if normalized in rule.exact_phrases:
            return VoiceIntent(
                action=rule.action,
                confidence=0.97,
                normalized_text=normalized,
                args=args,
            )

        hits = [pat for pat in rule.patterns if pat.search(normalized)]
        if not hits:
            return None

        word_count = len(normalized.split())
        if len(hits) >= 2:
            conf = 0.94
        elif word_count <= 3:
            conf = 0.90
        elif word_count <= 6:
            conf = 0.85
        else:
            conf = 0.78

        return VoiceIntent(
            action=rule.action,
            confidence=conf,
            normalized_text=normalized,
            args=args,
        )


_DEFAULT_PARSER = VoiceIntentParser()


def parse_voice_intent(text: str) -> VoiceIntent:
    """Parse a frontline voice transcript into a typed VoiceIntent."""
    return _DEFAULT_PARSER.parse(text)


def supported_voice_commands() -> list[dict[str, Any]]:
    """Return documentation metadata for all supported offline voice intents."""
    items: list[dict[str, Any]] = [
        {
            "action": "start_sop",
            "description": "Start a preloaded industrial SOP checklist (LOTO, CNC, or Forklift)",
            "examples": ["start loto", "start cnc", "start forklift"],
        }
    ]
    for rule in _INTENT_RULES:
        items.append(
            {
                "action": rule.action,
                "description": rule.description,
                "examples": list(rule.examples),
            }
        )
    return items
