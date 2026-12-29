"""Pluggable Vision-Language Model (VLM) step verifier.

Includes:
- OfflineRuleVLMVerifier: deterministic offline verifier for CI, demos, and bench dry-runs
- OpenAICompatibleVLMVerifier: real HTTP vision client for local Ollama, vLLM, or cloud APIs
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from regoggles_copilot.protocol import FrameCapture


@dataclass(frozen=True)
class VisualCheckSpec:
    target: str
    required_tags: list[str] = field(default_factory=list)
    hazard_tags: list[str] = field(default_factory=list)
    min_confidence: float = 0.70


@dataclass(frozen=True)
class VisualVerdict:
    passed: bool
    confidence: float
    detected_tags: list[str]
    hazards_detected: list[str]
    spoken_summary: str
    provider: str


class VLMVerifier(Protocol):
    def verify(self, frame: FrameCapture, check: VisualCheckSpec, step_title: str) -> VisualVerdict: ...


# Deterministic scene-to-tags map for offline mock demonstrations
_MOCK_SCENE_TAGS: dict[str, tuple[list[str], list[str], float]] = {
    "ppe_and_zone": (["insulated_gloves", "clear_floor"], [], 0.91),
    "disconnect_switch": (["lever_off"], [], 0.93),
    "loto_hasp": (["padlock_closed", "danger_tag_visible"], [], 0.90),
    "voltage_meter": (["meter_zero_volts"], [], 0.94),
    "cnc_guarding": (["guard_intact", "estop_unobstructed"], [], 0.92),
    "coolant_gauge": (["pressure_green_zone", "coolant_level_ok"], [], 0.89),
    "hazard_live_bus": (["insulated_gloves"], ["exposed_live_bus"], 0.95),
    "hazard_lever_on": ([], ["lever_on"], 0.96),
    "hazard_spill": ([], ["standing_water"], 0.93),
    "hazard_pressure_red": ([], ["pressure_red_zone"], 0.94),
}


class OfflineRuleVLMVerifier:
    """Deterministic local verifier requiring zero external API keys or network access."""

    def verify(self, frame: FrameCapture, check: VisualCheckSpec, step_title: str) -> VisualVerdict:
        hint = frame.scene_hint.strip()
        if hint in _MOCK_SCENE_TAGS:
            tags, hazards, conf = _MOCK_SCENE_TAGS[hint]
        elif hint == check.target:
            tags, hazards, conf = list(check.required_tags), [], 0.88
        elif "hazard" in hint or "unsafe" in hint:
            tags, hazards, conf = [], check.hazard_tags[:1] or ["unspecified_hazard"], 0.92
        else:
            tags, hazards, conf = [], [], 0.45

        matched_hazards = [h for h in hazards if not check.hazard_tags or h in check.hazard_tags]
        missing = [req for req in check.required_tags if req not in tags]
        passed = (not matched_hazards) and (not missing) and (conf >= check.min_confidence)

        if matched_hazards:
            summary = f"Hazard detected: {', '.join(matched_hazards)}. Stop and inspect."
        elif missing:
            summary = f"Missing visual check: {', '.join(missing)}. Reposition view."
        else:
            summary = f"{step_title} verified."

        return VisualVerdict(
            passed=passed,
            confidence=conf,
            detected_tags=tags,
            hazards_detected=matched_hazards,
            spoken_summary=summary,
            provider="offline-rule-vlm",
        )


class OpenAICompatibleVLMVerifier:
    """Real VLM verifier targeting Ollama (/v1), vLLM, or OpenAI-compatible vision endpoints."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        self.base_url = (base_url or os.environ.get("REGOGGLES_VLM_URL", "http://127.0.0.1:11434/v1")).rstrip("/")
        self.model = model or os.environ.get("REGOGGLES_VLM_MODEL", "qwen2.5vl:7b")
        self.api_key = api_key or os.environ.get("REGOGGLES_VLM_API_KEY", "local-ollama")
        self.timeout_s = timeout_s

    def verify(self, frame: FrameCapture, check: VisualCheckSpec, step_title: str) -> VisualVerdict:
        prompt = (
            f"You are an industrial safety visual inspection assistant (advisory only). "
            f"Evaluate step '{step_title}'. "
            f"Required tags: {check.required_tags}. Hazard tags: {check.hazard_tags}. "
            f"Reply ONLY as compact JSON with keys: "
            f"detected_tags (list[str]), hazards_detected (list[str]), confidence (0..1 float), "
            f"spoken_summary (string under 12 words)."
        )
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{frame.jpeg_b64}"},
                        },
                    ],
                }
            ],
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        with httpx.Client(timeout=self.timeout_s) as client:
            resp = client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]

        parsed = json.loads(content)
        detected = [str(x) for x in parsed.get("detected_tags", [])]
        hazards = [str(x) for x in parsed.get("hazards_detected", [])]
        conf = float(parsed.get("confidence", 0.0))
        summary = str(parsed.get("spoken_summary", "Visual check complete."))

        missing = [req for req in check.required_tags if req not in detected]
        passed = (not hazards) and (not missing) and (conf >= check.min_confidence)
        return VisualVerdict(
            passed=passed,
            confidence=conf,
            detected_tags=detected,
            hazards_detected=hazards,
            spoken_summary=summary,
            provider=f"openai-compat:{self.model}",
        )
