"""YAML Standard Operating Procedure (SOP) engine with SHA-256 hash-chained audit bundles."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from regoggles_copilot.imu_gestures import GestureDetection, ImuGestureClassifier
from regoggles_copilot.protocol import (
    ImuSample,
    SessionManifest,
    TrackEntry,
    monotonic_ns,
    utc_now_iso,
    write_rgimu,
)
from regoggles_copilot.safety_npu import (
    FrameQualityReport,
    ThermalDecision,
    evaluate_frame_quality,
    evaluate_thermal_policy,
)
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.vlm import OfflineRuleVLMVerifier, VisualCheckSpec, VisualVerdict, VLMVerifier

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class SopStep:
    id: str
    title: str
    spoken_prompt: str
    visual_check: VisualCheckSpec
    confirm_mode: str = "nod_or_voice"
    max_tof_distance_m: float | None = None


@dataclass(frozen=True)
class SopSpec:
    id: str
    title: str
    version: str
    environment: str
    safety_notice: str
    steps: list[SopStep]


@dataclass
class StepOutcome:
    step_id: str
    title: str
    status: str  # "passed" | "hazard_blocked" | "rejected_by_operator" | "impact_alert" | "quality_failed"
    frame_id: str
    quality: FrameQualityReport
    visual: VisualVerdict | None
    gesture: GestureDetection | None
    tof_distance_m: float | None
    thermal: ThermalDecision


@dataclass
class SopRunResult:
    session_id: str
    sop_id: str
    sop_title: str
    overall_status: str  # "completed" | "halted_hazard" | "halted_impact" | "incomplete"
    session_dir: Path
    step_outcomes: list[StepOutcome] = field(default_factory=list)
    audit_entries: int = 0


def load_sop(path: Path) -> SopSpec:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    steps: list[SopStep] = []
    for item in raw.get("steps", []):
        vc = item.get("visual_check", {})
        steps.append(
            SopStep(
                id=str(item["id"]),
                title=str(item["title"]),
                spoken_prompt=str(item["spoken_prompt"]),
                visual_check=VisualCheckSpec(
                    target=str(vc["target"]),
                    required_tags=[str(t) for t in vc.get("required_tags", [])],
                    hazard_tags=[str(t) for t in vc.get("hazard_tags", [])],
                    min_confidence=float(vc.get("min_confidence", 0.70)),
                ),
                confirm_mode=str(item.get("confirm_mode", "nod_or_voice")),
                max_tof_distance_m=float(item["max_tof_distance_m"]) if item.get("max_tof_distance_m") else None,
            )
        )
    return SopSpec(
        id=str(raw["id"]),
        title=str(raw["title"]),
        version=str(raw.get("version", "1.0.0")),
        environment=str(raw.get("environment", "")),
        safety_notice=str(raw.get("safety_notice", "Decision-support only.")).strip(),
        steps=steps,
    )


class AuditChainWriter:
    """Append-only SHA-256 hash-chained JSONL audit logger."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.prev_hash = GENESIS_HASH
        self.count = 0

    def append(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        record_body = {
            "seq": self.count,
            "event_type": event_type,
            "monotonic_ns": monotonic_ns(),
            "wall_time_utc": utc_now_iso(),
            "prev_sha256": self.prev_hash,
            "payload": payload,
        }
        canonical = json.dumps(record_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        record = {**record_body, "entry_sha256": digest}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        self.prev_hash = digest
        self.count += 1
        return record


def verify_audit_chain(path: Path) -> tuple[bool, int, str]:
    """Verify an audit_log.jsonl SHA-256 chain offline."""
    if not path.exists():
        return False, 0, f"Audit log not found: {path}"
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    prev = GENESIS_HASH
    for idx, line in enumerate(lines):
        record = json.loads(line)
        expected_prev = record.get("prev_sha256")
        recorded_hash = record.get("entry_sha256")
        if expected_prev != prev:
            return False, idx, f"Broken prev_sha256 at seq {idx}"
        body = {k: v for k, v in record.items() if k != "entry_sha256"}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        computed = hashlib.sha256(canonical).hexdigest()
        if computed != recorded_hash:
            return False, idx, f"Tampered payload hash mismatch at seq {idx}"
        prev = computed
    return True, len(lines), f"Verified {len(lines)} hash-chained entries"


class SopCopilotEngine:
    """Orchestrates hands-free SOP execution on reGoggles A1011 (real or mock)."""

    def __init__(
        self,
        client: ReGogglesClient,
        vlm: VLMVerifier | None = None,
        gesture_classifier: ImuGestureClassifier | None = None,
    ) -> None:
        self.client = client
        self.vlm: VLMVerifier = vlm or OfflineRuleVLMVerifier()
        self.gesture_classifier = gesture_classifier or ImuGestureClassifier()

    def run_sop(
        self,
        sop: SopSpec,
        output_dir: Path,
        scene_overrides: dict[str, str] | None = None,
        gesture_overrides: dict[str, str] | None = None,
    ) -> SopRunResult:
        manifest = self.client.get_manifest()
        session_info = self.client.start_session(label=sop.id)
        session_id = str(session_info["session_id"])
        started_ns = int(session_info["started_monotonic_ns"])
        started_utc = str(session_info["started_utc"])

        session_dir = output_dir / session_id
        frames_dir = session_dir / "frames"
        imu_dir = session_dir / "imu"
        frames_dir.mkdir(parents=True, exist_ok=True)
        imu_dir.mkdir(parents=True, exist_ok=True)

        audit = AuditChainWriter(session_dir / "audit_log.jsonl")
        audit.append(
            "session.started",
            {
                "session_id": session_id,
                "sop_id": sop.id,
                "sop_version": sop.version,
                "device_model": manifest.device_model,
                "simulated": manifest.simulated,
                "expansion_modules": manifest.expansion_modules,
            },
        )

        self.client.play_tone("start")
        self.client.play_tts(f"Starting {sop.title}.", priority="normal")

        all_imu_samples: list[ImuSample] = []
        tof_samples: list[dict[str, Any]] = []
        outcomes: list[StepOutcome] = []
        overall_status = "completed"

        scene_overrides = scene_overrides or {}
        gesture_overrides = gesture_overrides or {}

        for step in sop.steps:
            # 1. Thermal & battery check (respecting sealed temple limits)
            health = self.client.get_health()
            thermal = evaluate_thermal_policy(health)
            if health.stream_profile != thermal.recommended_profile:
                self.client.set_camera_profile(thermal.recommended_profile)
                audit.append(
                    "sysd.thermal_governor",
                    {
                        "temp_c": health.temp_c,
                        "previous_profile": health.stream_profile,
                        "new_profile": thermal.recommended_profile,
                        "thermal_state": thermal.thermal_state,
                    },
                )
            if thermal.should_alert_operator and thermal.spoken_notice:
                self.client.play_tts(thermal.spoken_notice, priority="high")

            # 2. Spoken prompt + peripheral LED cue
            self.client.set_led("amber", "blink")
            self.client.play_tts(step.spoken_prompt)

            # 3. Optional ToF expansion check (auto-adapted from api.manifest)
            tof_m = self.client.read_tof_distance()
            if tof_m is not None:
                tof_samples.append({"step_id": step.id, "distance_m": tof_m, "monotonic_ns": monotonic_ns()})
                if step.max_tof_distance_m is not None and tof_m > step.max_tof_distance_m:
                    self.client.play_tts(f"Move closer. Target is {tof_m:.1f} meters away.")

            # 4. Capture keyframe + Tier-0 NPU quality gate
            scene_hint = scene_overrides.get(step.id, step.visual_check.target)
            frame = self.client.snapshot(scene_hint=scene_hint)
            frame_path = frames_dir / f"{frame.frame_id}.jpg"
            frame_path.write_bytes(base64.b64decode(frame.jpeg_b64))

            quality = evaluate_frame_quality(frame)
            if not quality.ok:
                self.client.set_led("amber", "solid")
                self.client.play_tone("warn")
                self.client.play_tts("Image unclear. Hold steady and add light.")
                outcome = StepOutcome(
                    step_id=step.id,
                    title=step.title,
                    status="quality_failed",
                    frame_id=frame.frame_id,
                    quality=quality,
                    visual=None,
                    gesture=None,
                    tof_distance_m=tof_m,
                    thermal=thermal,
                )
                outcomes.append(outcome)
                audit.append(
                    "sop.step_quality_failed",
                    {"step_id": step.id, "frame_id": frame.frame_id, "reasons": quality.reasons},
                )
                overall_status = "incomplete"
                continue

            # 5. Tier-1 VLM verification
            verdict = self.vlm.verify(frame, step.visual_check, step.title)
            if verdict.hazards_detected:
                self.client.set_led("red", "blink")
                self.client.play_tone("hazard")
                self.client.play_tts(verdict.spoken_summary, priority="high")
                outcome = StepOutcome(
                    step_id=step.id,
                    title=step.title,
                    status="hazard_blocked",
                    frame_id=frame.frame_id,
                    quality=quality,
                    visual=verdict,
                    gesture=None,
                    tof_distance_m=tof_m,
                    thermal=thermal,
                )
                outcomes.append(outcome)
                audit.append(
                    "sop.hazard_blocked",
                    {
                        "step_id": step.id,
                        "frame_id": frame.frame_id,
                        "hazards": verdict.hazards_detected,
                        "confidence": verdict.confidence,
                    },
                )
                overall_status = "halted_hazard"
                break

            # 6. 6-axis IMU hands-free operator confirmation
            gesture_hint = gesture_overrides.get(step.id)
            imu_window = self.client.read_imu_window(gesture_hint=gesture_hint)
            all_imu_samples.extend(imu_window)
            gesture = self.gesture_classifier.classify(imu_window)

            if gesture.gesture == "impact":
                self.client.set_led("red", "blink")
                self.client.play_tone("hazard")
                self.client.play_tts("Impact detected. Are you okay? Halting checklist.", priority="high")
                outcome = StepOutcome(
                    step_id=step.id,
                    title=step.title,
                    status="impact_alert",
                    frame_id=frame.frame_id,
                    quality=quality,
                    visual=verdict,
                    gesture=gesture,
                    tof_distance_m=tof_m,
                    thermal=thermal,
                )
                outcomes.append(outcome)
                audit.append(
                    "safety.impact_alert",
                    {"step_id": step.id, "peak_accel_mps2": gesture.peak_accel_mps2},
                )
                overall_status = "halted_impact"
                break

            if verdict.passed and gesture.gesture == "nod":
                self.client.set_led("green", "solid")
                self.client.play_tone("confirm")
                self.client.play_tts(f"{verdict.spoken_summary} Confirmed.")
                step_status = "passed"
            else:
                self.client.set_led("amber", "solid")
                self.client.play_tone("warn")
                self.client.play_tts("Step not confirmed. Flagged for supervisor review.")
                step_status = "rejected_by_operator"
                overall_status = "incomplete"

            outcome = StepOutcome(
                step_id=step.id,
                title=step.title,
                status=step_status,
                frame_id=frame.frame_id,
                quality=quality,
                visual=verdict,
                gesture=gesture,
                tof_distance_m=tof_m,
                thermal=thermal,
            )
            outcomes.append(outcome)
            audit.append(
                "sop.step_evaluated",
                {
                    "step_id": step.id,
                    "status": step_status,
                    "frame_id": frame.frame_id,
                    "visual_passed": verdict.passed,
                    "visual_confidence": verdict.confidence,
                    "detected_tags": verdict.detected_tags,
                    "gesture": gesture.gesture,
                    "gesture_confidence": gesture.confidence,
                    "tof_distance_m": tof_m,
                },
            )

        stop_info = self.client.stop_session()
        audit.append("session.completed", {"overall_status": overall_status, "steps_recorded": len(outcomes)})

        # Persist synchronized .rgimu, audio log, ToF log, session.json, and Markdown report
        rgimu_path = imu_dir / "track.rgimu"
        write_rgimu(rgimu_path, all_imu_samples)

        audio_entries = self.client.audio_history()
        audio_log_path = session_dir / "audio_log.json"
        audio_log_path.write_text(json.dumps(audio_entries, indent=2), encoding="utf-8")

        tracks = [
            TrackEntry(name="keyframes", kind="video_keyframes", path="frames/", sample_count=len(outcomes)),
            TrackEntry(name="audio_cues", kind="audio_log", path="audio_log.json", sample_count=len(audio_entries)),
            TrackEntry(name="imu_6axis", kind="imu", path="imu/track.rgimu", sample_count=len(all_imu_samples)),
            TrackEntry(name="audit_chain", kind="audit", path="audit_log.jsonl", sample_count=audit.count),
        ]
        if tof_samples:
            tof_path = session_dir / "tof_samples.json"
            tof_path.write_text(json.dumps(tof_samples, indent=2), encoding="utf-8")
            tracks.append(TrackEntry(name="tof_depth", kind="tof", path="tof_samples.json", sample_count=len(tof_samples)))

        session_manifest = SessionManifest(
            session_id=session_id,
            device_model=manifest.device_model,
            simulated=manifest.simulated,
            started_utc=started_utc,
            ended_utc=str(stop_info["ended_utc"]),
            started_monotonic_ns=started_ns,
            ended_monotonic_ns=int(stop_info["ended_monotonic_ns"]),
            tracks=tracks,
            metadata={
                "sop_id": sop.id,
                "sop_title": sop.title,
                "overall_status": overall_status,
                "safety_notice": sop.safety_notice,
            },
        )
        (session_dir / "session.json").write_text(session_manifest.model_dump_json(indent=2), encoding="utf-8")
        (session_dir / "report.md").write_text(
            _render_markdown_report(sop, session_id, overall_status, outcomes, audit.prev_hash),
            encoding="utf-8",
        )

        return SopRunResult(
            session_id=session_id,
            sop_id=sop.id,
            sop_title=sop.title,
            overall_status=overall_status,
            session_dir=session_dir,
            step_outcomes=outcomes,
            audit_entries=audit.count,
        )


def _render_markdown_report(
    sop: SopSpec,
    session_id: str,
    overall_status: str,
    outcomes: list[StepOutcome],
    tail_hash: str,
) -> str:
    lines = [
        f"# Inspection Report: {sop.title}",
        "",
        f"- **Session ID:** `{session_id}`",
        f"- **SOP ID / Version:** `{sop.id}` (`v{sop.version}`)",
        f"- **Overall Status:** `{overall_status}`",
        f"- **Audit Chain Tail SHA-256:** `{tail_hash}`",
        "",
        f"> **Safety Notice:** {sop.safety_notice}",
        "",
        "## Step Results",
        "",
        "| Step | Status | Frame | Visual Check | IMU Gesture | ToF (m) | Thermal |",
        "|---|---|---|---|---|---|---|",
    ]
    for o in outcomes:
        vis = (
            f"PASS ({o.visual.confidence:.2f})"
            if o.visual and o.visual.passed
            else (
                f"HAZARD: {','.join(o.visual.hazards_detected)}"
                if o.visual and o.visual.hazards_detected
                else "FAIL/SKIP"
            )
        )
        gest = f"{o.gesture.gesture} ({o.gesture.confidence:.2f})" if o.gesture else "—"
        tof_s = f"{o.tof_distance_m:.2f}" if o.tof_distance_m is not None else "n/a"
        lines.append(
            f"| {o.title} | `{o.status}` | `{o.frame_id}.jpg` | {vis} | {gest} | {tof_s} | `{o.thermal.thermal_state}` |"
        )
    lines.append("")
    return "\n".join(lines)
