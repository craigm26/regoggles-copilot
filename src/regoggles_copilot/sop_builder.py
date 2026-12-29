"""Plain-English YAML SOP Builder with load_sop() round-trip validation.

Lets makers and industrial engineers create valid, schema-checked reGoggles
SOP YAML files from a title + comma-separated steps or a starter preset.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from regoggles_copilot.sop_engine import SopSpec, load_sop

_DEFAULT_SAFETY_NOTICE = (
    "Decision-support checklist only. Does NOT replace certified safety procedures, "
    "calibrated instruments, PPE certification, or physical interlocks/E-stops."
)

_DEFAULT_ENVIRONMENT = "Industrial floor (audio-first + IMU nod/shake confirmation)"

_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class SopPreset:
    key: str
    title: str
    environment: str
    safety_notice: str
    steps: tuple[str, ...]
    max_tof_distance_m: float = 1.5


SOP_PRESETS: dict[str, SopPreset] = {
    "loto": SopPreset(
        key="loto",
        title="Electrical Panel Lockout/Tagout Check",
        environment="High-noise industrial floor (audio-first + IMU nod/shake confirmation)",
        safety_notice=(
            "Decision-support checklist only. Does NOT replace certified LOTO procedures, "
            "voltage-testing instruments, PPE certification, or physical safety controllers."
        ),
        steps=(
            "Confirm insulated gloves and clear arc-flash boundary",
            "Verify main disconnect lever in OFF position",
            "Confirm personal padlock and danger tag applied",
            "Confirm zero-energy meter reading",
        ),
        max_tof_distance_m=1.4,
    ),
    "cnc": SopPreset(
        key="cnc",
        title="CNC Workcell Pre-Shift Safety Check",
        environment="Machine shop floor (audio-first + IMU nod/shake confirmation)",
        safety_notice="Decision-support checklist only. Never bypass physical interlocks or hardwired E-stops.",
        steps=(
            "Inspect enclosure guarding and unobstructed red E-stop button",
            "Inspect coolant sight glass and line pressure gauge",
            "Verify spindle chuck clear and tool holder seated",
        ),
        max_tof_distance_m=1.5,
    ),
    "forklift": SopPreset(
        key="forklift",
        title="Warehouse Forklift Pre-Shift Walkaround",
        environment="Warehouse loading bay (high-ambient noise, audio-first + IMU nod/shake confirmation)",
        safety_notice=(
            "Decision-support checklist only. Does NOT replace OSHA 29 CFR 1910.178 "
            "powered industrial truck inspections or certified operator training."
        ),
        steps=(
            "Inspect forks, load backrest, and mast chains",
            "Verify warning horn, amber beacon, and safety mirrors",
            "Inspect hydraulic hoses, floor leaks, and tires",
        ),
        max_tof_distance_m=1.8,
    ),
    "ppe": SopPreset(
        key="ppe",
        title="Pre-Entry PPE & Workzone Readiness Check",
        environment="General manufacturing zone (audio-first + IMU nod/shake confirmation)",
        safety_notice=_DEFAULT_SAFETY_NOTICE,
        steps=(
            "Verify safety glasses, ear protection, and hard hat",
            "Confirm high-visibility vest and safety-toe boots",
            "Confirm walkways clear of spills and trip hazards",
        ),
        max_tof_distance_m=1.8,
    ),
    "maintenance": SopPreset(
        key="maintenance",
        title="Equipment Preventive Maintenance Closeout",
        environment="Plant maintenance bay (audio-first + IMU nod/shake confirmation)",
        safety_notice=_DEFAULT_SAFETY_NOTICE,
        steps=(
            "Confirm all tools and loose fasteners removed from housing",
            "Verify protective guards reinstalled and latched",
            "Confirm area clear before re-energizing equipment",
        ),
        max_tof_distance_m=1.5,
    ),
}


def list_presets() -> list[dict[str, Any]]:
    """Return metadata for available plain-English SOP starter presets."""
    return [
        {
            "key": p.key,
            "title": p.title,
            "steps": list(p.steps),
            "environment": p.environment,
        }
        for p in SOP_PRESETS.values()
    ]


def slugify(text: str, fallback: str = "item", max_len: int = 40) -> str:
    """Convert plain-English text into a clean lowercase snake_case identifier."""
    slug = _NON_SLUG_RE.sub("_", text.strip().lower()).strip("_")
    if not slug:
        slug = fallback
    if slug[0].isdigit():
        slug = f"{fallback}_{slug}"
    return slug[:max_len].rstrip("_") or fallback


def parse_step_list(steps: Sequence[str] | str | None) -> list[str]:
    """Normalize a comma-separated string or sequence of step titles into clean strings."""
    if steps is None:
        return []
    raw_items = steps.split(",") if isinstance(steps, str) else list(steps)
    cleaned = [item.strip() for item in raw_items if item and item.strip()]
    return cleaned


def build_sop_dict(
    title: str = "",
    steps: Sequence[str] | str | None = None,
    *,
    preset: str | None = None,
    sop_id: str | None = None,
    version: str = "1.0.0",
    environment: str | None = None,
    safety_notice: str | None = None,
    max_tof_distance_m: float | None = None,
    min_confidence: float = 0.72,
) -> dict[str, Any]:
    """Build a schema-compliant SOP dictionary from plain English or a starter preset."""
    preset_obj: SopPreset | None = None
    if preset:
        key = preset.strip().lower()
        if key not in SOP_PRESETS:
            valid = ", ".join(sorted(SOP_PRESETS))
            raise ValueError(f"Unknown preset '{preset}'. Choose from: {valid}")
        preset_obj = SOP_PRESETS[key]

    resolved_title = title.strip() or (preset_obj.title if preset_obj else "")
    if not resolved_title:
        raise ValueError("SOP title is required (pass --title or --preset).")

    resolved_steps = parse_step_list(steps)
    if not resolved_steps and preset_obj is not None:
        resolved_steps = list(preset_obj.steps)
    if not resolved_steps:
        raise ValueError("At least one step is required (pass --steps 'Step 1,Step 2' or --preset).")

    if not (0.0 < min_confidence <= 1.0):
        raise ValueError("min_confidence must be between 0.0 (exclusive) and 1.0 (inclusive).")
    if max_tof_distance_m is not None and max_tof_distance_m <= 0.0:
        raise ValueError("max_tof_distance_m must be positive when specified.")

    resolved_env = (
        environment.strip()
        if environment and environment.strip()
        else (preset_obj.environment if preset_obj else _DEFAULT_ENVIRONMENT)
    )
    resolved_notice = (
        safety_notice.strip()
        if safety_notice and safety_notice.strip()
        else (preset_obj.safety_notice if preset_obj else _DEFAULT_SAFETY_NOTICE)
    )
    resolved_tof = (
        max_tof_distance_m
        if max_tof_distance_m is not None
        else (preset_obj.max_tof_distance_m if preset_obj else 1.5)
    )
    resolved_id = slugify(sop_id or resolved_title, fallback="custom_sop")
    if not resolved_id.endswith("_v1") and sop_id is None:
        resolved_id = f"{resolved_id}_v1"

    built_steps: list[dict[str, Any]] = []
    used_step_ids: set[str] = set()
    used_targets: set[str] = set()

    for idx, step_title in enumerate(resolved_steps, start=1):
        base_slug = slugify(step_title, fallback=f"step_{idx}", max_len=32)
        step_id = f"step_{idx}_{base_slug}"
        suffix = 2
        while step_id in used_step_ids:
            step_id = f"step_{idx}_{base_slug}_{suffix}"
            suffix += 1
        used_step_ids.add(step_id)

        target = f"check_{base_slug}"
        t_suffix = 2
        while target in used_targets:
            target = f"check_{base_slug}_{t_suffix}"
            t_suffix += 1
        used_targets.add(target)

        clean_sentence = step_title.rstrip(".")
        prompt_tail = "Nod to complete." if idx == len(resolved_steps) else "Nod to confirm."
        spoken_prompt = f"Step {idx}. {clean_sentence}. {prompt_tail}"

        step_entry: dict[str, Any] = {
            "id": step_id,
            "title": step_title,
            "spoken_prompt": spoken_prompt,
            "visual_check": {
                "target": target,
                "required_tags": [f"{base_slug}_ok"],
                "hazard_tags": [f"{base_slug}_hazard", "unsafe_condition"],
                "min_confidence": round(float(min_confidence), 2),
            },
            "confirm_mode": "nod_or_voice",
        }
        if resolved_tof is not None:
            step_entry["max_tof_distance_m"] = round(float(resolved_tof), 2)
        built_steps.append(step_entry)

    return {
        "id": resolved_id,
        "title": resolved_title,
        "version": version.strip() or "1.0.0",
        "environment": resolved_env,
        "safety_notice": resolved_notice,
        "steps": built_steps,
    }


def render_sop_yaml(sop_dict: dict[str, Any]) -> str:
    """Serialize an SOP dictionary into clean, human-editable YAML."""
    return yaml.safe_dump(sop_dict, sort_keys=False, allow_unicode=False, width=100)


def validate_sop_yaml(yaml_text: str) -> SopSpec:
    """Round-trip validate YAML text through load_sop() and enforce schema invariants."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        probe_path = Path(tmp_dir) / "probe_sop.yaml"
        probe_path.write_text(yaml_text, encoding="utf-8")
        spec = load_sop(probe_path)

    if not spec.id.strip():
        raise ValueError("SOP 'id' cannot be empty.")
    if not spec.title.strip():
        raise ValueError("SOP 'title' cannot be empty.")
    if not spec.steps:
        raise ValueError("SOP must define at least one step.")

    seen_ids: set[str] = set()
    for step in spec.steps:
        if not step.id.strip():
            raise ValueError("Every SOP step must have a non-empty 'id'.")
        if step.id in seen_ids:
            raise ValueError(f"Duplicate step id detected: '{step.id}'.")
        seen_ids.add(step.id)
        if not step.visual_check.target.strip():
            raise ValueError(f"Step '{step.id}' visual_check.target cannot be empty.")
        if not (0.0 < step.visual_check.min_confidence <= 1.0):
            raise ValueError(f"Step '{step.id}' min_confidence must be in (0, 1].")
    return spec


def create_sop_file(
    output_path: Path,
    title: str = "",
    steps: Sequence[str] | str | None = None,
    *,
    preset: str | None = None,
    sop_id: str | None = None,
    environment: str | None = None,
    safety_notice: str | None = None,
    max_tof_distance_m: float | None = None,
    min_confidence: float = 0.72,
    overwrite: bool = False,
) -> tuple[Path, SopSpec]:
    """Generate, write, and load_sop()-validate a YAML SOP file on disk."""
    dest = Path(output_path)
    if dest.exists() and not overwrite:
        raise FileExistsError(f"Refusing to overwrite existing SOP file: {dest} (pass --force to overwrite)")

    sop_dict = build_sop_dict(
        title=title,
        steps=steps,
        preset=preset,
        sop_id=sop_id,
        environment=environment,
        safety_notice=safety_notice,
        max_tof_distance_m=max_tof_distance_m,
        min_confidence=min_confidence,
    )
    yaml_text = render_sop_yaml(sop_dict)
    validate_sop_yaml(yaml_text)

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(yaml_text, encoding="utf-8")
    validated = load_sop(dest)
    return dest, validated
