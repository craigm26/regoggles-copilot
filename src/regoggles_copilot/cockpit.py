"""Live Web Cockpit backend for Seeed Studio reGoggles Copilot.

Serves a zero-CDN interactive industrial telemetry dashboard at /cockpit connected
directly to the regogglesd gateway (/v1/call + WS /v1/events) for live demos,
60-second Early Builder showcase recordings, interactive step-by-step SOP
walkthroughs, in-browser YAML SOP creation, unified offline voice intent parsing,
tamper-evident audit inspection, and bench debugging.
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from regoggles_copilot.imu_gestures import ImuGestureClassifier
from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.protocol import (
    ImuSample,
    SessionManifest,
    TrackEntry,
    monotonic_ns,
    write_rgimu,
)
from regoggles_copilot.safety_npu import evaluate_frame_quality, evaluate_thermal_policy
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.sop_builder import create_sop_file, list_presets, slugify
from regoggles_copilot.sop_engine import (
    AuditChainWriter,
    SopCopilotEngine,
    SopSpec,
    SopStep,
    StepOutcome,
    _render_markdown_report,
    load_sop,
    verify_audit_chain,
)
from regoggles_copilot.vlm import OfflineRuleVLMVerifier, VisualCheckSpec
from regoggles_copilot.voice_intents import parse_voice_intent, supported_voice_commands

UI_HTML_PATH = Path(__file__).with_name("cockpit_ui.html")


class CaptureRequest(BaseModel):
    scene_hint: str = "ppe_and_zone"
    dark_mode: bool = False
    target: str = ""


class ImuRequest(BaseModel):
    gesture_hint: str = "nod"
    duration_s: float = 1.2
    sample_rate_hz: float = 50.0


class ThermalRequest(BaseModel):
    temp_c: float = Field(..., ge=20.0, le=75.0)


class SpeakRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=160)
    tone: str = ""
    led_color: str = ""


class VoiceIntentRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=240)


class RunSopRequest(BaseModel):
    sop_name: str = "electrical_panel_loto.yaml"
    simulate_hazard: bool = False
    simulate_shake_step: int | None = None
    simulate_impact: bool = False


class SopStartRequest(BaseModel):
    sop_name: str = "electrical_panel_loto.yaml"


class SopStepRequest(BaseModel):
    session_id: str | None = None
    action: str = "nod"  # "nod" | "shake" | "hazard" | "impact" | "dark"
    scene_hint: str | None = None
    dark_mode: bool = False


class SopFinishRequest(BaseModel):
    session_id: str | None = None


class SopCreateRequest(BaseModel):
    title: str = ""
    steps: list[str] | str | None = None
    preset: str | None = None
    environment: str | None = None
    max_tof_distance_m: float | None = None
    filename: str | None = None
    overwrite: bool = False


class VerifyAuditRequest(BaseModel):
    session_dir: str


class TamperDemoRequest(BaseModel):
    session_dir: str | None = None


@dataclass
class InteractiveSopSession:
    session_id: str
    sop_name: str
    sop: SopSpec
    session_dir: Path
    frames_dir: Path
    imu_dir: Path
    started_ns: int
    started_utc: str
    audit: AuditChainWriter
    manifest_device_model: str
    manifest_simulated: bool
    current_index: int = 0
    overall_status: str = "in_progress"
    outcomes: list[StepOutcome] = field(default_factory=list)
    all_imu_samples: list[ImuSample] = field(default_factory=list)
    tof_samples: list[dict[str, Any]] = field(default_factory=list)
    finished: bool = False
    final_result: dict[str, Any] | None = None


def _discover_sops_dir() -> Path:
    cwd_sops = Path("sops")
    if cwd_sops.is_dir():
        return cwd_sops.resolve()
    repo_sops = Path(__file__).resolve().parents[2] / "sops"
    if repo_sops.is_dir():
        return repo_sops
    return cwd_sops


def _serialize_sop_step(step: SopStep, index: int) -> dict[str, Any]:
    return {
        "index": index,
        "step_id": step.id,
        "title": step.title,
        "spoken_prompt": step.spoken_prompt,
        "target": step.visual_check.target,
        "required_tags": list(step.visual_check.required_tags),
        "hazard_tags": list(step.visual_check.hazard_tags),
        "max_tof_distance_m": step.max_tof_distance_m,
    }


def _serialize_outcome(outcome: StepOutcome) -> dict[str, Any]:
    return {
        "step_id": outcome.step_id,
        "title": outcome.title,
        "status": outcome.status,
        "frame_id": outcome.frame_id,
        "gesture": outcome.gesture.gesture if outcome.gesture else None,
        "tof_distance_m": outcome.tof_distance_m,
        "thermal_state": outcome.thermal.thermal_state,
        "hazards": outcome.visual.hazards_detected if outcome.visual else [],
        "confidence": outcome.visual.confidence if outcome.visual else None,
        "spoken_summary": outcome.visual.spoken_summary if outcome.visual else None,
    }


def _parse_builder_steps(steps: list[str] | str | None) -> list[str]:
    if steps is None:
        return []
    if isinstance(steps, str):
        items: list[str] = []
        for line in steps.splitlines():
            for part in line.split(","):
                cleaned = part.strip()
                if cleaned:
                    items.append(cleaned)
        return items
    return [str(s).strip() for s in steps if str(s).strip()]


def _flip_one_byte_in_jsonl(path: Path) -> tuple[int, str, str]:
    """Flip exactly one ASCII byte inside a JSON string value so JSON stays parseable but SHA-256 fails."""
    raw = bytearray(path.read_bytes())
    lines = raw.splitlines(keepends=True)
    if not lines:
        raise ValueError("Audit log is empty")

    target_line_idx = 1 if len(lines) > 1 else 0
    line_start = sum(len(lines[i]) for i in range(target_line_idx))
    line_bytes = lines[target_line_idx]

    marker = b'"event_type": "'
    pos = line_bytes.find(marker)
    if pos == -1:
        marker = b'"event_type":"'
        pos = line_bytes.find(marker)

    if pos != -1:
        flip_offset = line_start + pos + len(marker)
    else:
        flip_offset = line_start
        for i, b in enumerate(line_bytes):
            if ord("a") <= b <= ord("z"):
                flip_offset = line_start + i
                break

    orig_byte = raw[flip_offset]
    orig_char = chr(orig_byte)
    new_byte = orig_byte + 1 if ord("a") <= orig_byte < ord("z") else ord("a")
    if new_byte == orig_byte:
        new_byte = ord("b")
    raw[flip_offset] = new_byte
    path.write_bytes(bytes(raw))
    return flip_offset, orig_char, chr(new_byte)


def attach_cockpit(
    app: FastAPI,
    output_dir: Path | None = None,
    sops_dir: Path | None = None,
) -> APIRouter:
    """Attach the /cockpit UI and /cockpit/api/* endpoints to a reGoggles FastAPI gateway app."""
    sessions_root = (output_dir or Path("./sessions")).resolve()
    sops_root = (sops_dir or _discover_sops_dir()).resolve()
    router = APIRouter()
    vlm = OfflineRuleVLMVerifier()
    classifier = ImuGestureClassifier()
    last_session_ref: dict[str, str | None] = {"session_dir": None}
    interactive_sessions: dict[str, InteractiveSopSession] = {}
    active_interactive_ref: dict[str, str | None] = {"session_id": None}

    def _client() -> ReGogglesClient:
        return ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))

    def _resolve_sop_path(sop_name: str) -> Path:
        sop_path = (sops_root / sop_name).resolve()
        if not sop_path.is_file() or sop_path.parent != sops_root:
            raise HTTPException(status_code=404, detail=f"SOP not found: {sop_name}")
        return sop_path

    def _validate_session_dir_within_root(requested: str) -> Path:
        candidate = Path(requested).resolve()
        try:
            candidate.relative_to(sessions_root)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="session_dir must be inside the configured sessions directory.",
            ) from exc
        return candidate

    def _resolve_latest_session_dir(requested: str | None = None) -> Path | None:
        if requested:
            candidate = _validate_session_dir_within_root(requested)
            return candidate if candidate.exists() else None
        if last_session_ref["session_dir"]:
            candidate = Path(last_session_ref["session_dir"]).resolve()
            if candidate.exists():
                return candidate
        if sessions_root.is_dir():
            candidates = [
                p.parent
                for p in sessions_root.glob("*/audit_log.jsonl")
                if p.is_file()
            ]
            if candidates:
                candidates.sort(key=lambda d: (d / "audit_log.jsonl").stat().st_mtime, reverse=True)
                return candidates[0].resolve()
        return None

    def _list_sop_details() -> tuple[list[str], list[dict[str, Any]]]:
        if not sops_root.exists():
            return [], []
        names: list[str] = []
        details: list[dict[str, Any]] = []
        for path in sorted(sops_root.glob("*.yaml")):
            names.append(path.name)
            try:
                spec = load_sop(path)
                details.append(
                    {
                        "filename": path.name,
                        "id": spec.id,
                        "title": spec.title,
                        "step_count": len(spec.steps),
                    }
                )
            except Exception:
                details.append(
                    {
                        "filename": path.name,
                        "id": path.stem,
                        "title": path.stem.replace("_", " ").title(),
                        "step_count": 0,
                    }
                )
        return names, details

    def _resolve_interactive_session(session_id: str | None) -> InteractiveSopSession:
        sid = session_id or active_interactive_ref["session_id"]
        if not sid or sid not in interactive_sessions:
            raise HTTPException(
                status_code=404,
                detail="No active interactive SOP walkthrough found. Start one via /cockpit/api/sop/start.",
            )
        return interactive_sessions[sid]

    @router.get("/", include_in_schema=False)
    async def root_redirect() -> RedirectResponse:
        return RedirectResponse(url="/cockpit")

    @router.get("/cockpit", response_class=HTMLResponse)
    async def cockpit_page() -> HTMLResponse:
        return HTMLResponse(content=UI_HTML_PATH.read_text(encoding="utf-8"))

    @router.get("/cockpit/api/state")
    def cockpit_state() -> dict[str, Any]:
        c = _client()
        manifest = c.get_manifest()
        health = c.get_health()
        thermal = evaluate_thermal_policy(health)
        led = c.call("iod", "status").result
        cam = c.call("camerad", "status").result
        tof_m = c.read_tof_distance()
        audio = c.audio_history()[-12:]
        sops, sop_details = _list_sop_details()
        latest_dir = _resolve_latest_session_dir()

        active_summary: dict[str, Any] | None = None
        active_sid = active_interactive_ref["session_id"]
        if active_sid and active_sid in interactive_sessions:
            sess = interactive_sessions[active_sid]
            if not sess.finished:
                active_summary = {
                    "session_id": sess.session_id,
                    "sop_name": sess.sop_name,
                    "sop_title": sess.sop.title,
                    "current_step_index": sess.current_index,
                    "total_steps": len(sess.sop.steps),
                    "overall_status": sess.overall_status,
                }

        return {
            "manifest": manifest.model_dump(),
            "health": health.model_dump(),
            "thermal": {
                "recommended_profile": thermal.recommended_profile,
                "thermal_state": thermal.thermal_state,
                "should_alert_operator": thermal.should_alert_operator,
                "spoken_notice": thermal.spoken_notice,
            },
            "led": led,
            "camera": cam,
            "tof_distance_m": tof_m,
            "audio_history": audio,
            "available_sops": sops,
            "available_sop_details": sop_details,
            "sop_presets": list_presets(),
            "last_session_dir": str(latest_dir) if latest_dir else None,
            "active_interactive_session": active_summary,
        }

    @router.post("/cockpit/api/capture")
    def cockpit_capture(req: CaptureRequest) -> dict[str, Any]:
        c = _client()
        frame = c.snapshot(scene_hint=req.scene_hint, dark_mode=req.dark_mode)
        quality = evaluate_frame_quality(frame)

        check = VisualCheckSpec(
            target=req.target or req.scene_hint,
            required_tags=[],
            hazard_tags=[
                "exposed_live_bus",
                "lever_on",
                "standing_water",
                "pressure_red_zone",
                "unspecified_hazard",
            ],
            min_confidence=0.65,
        )
        verdict = vlm.verify(frame, check, f"Inspect {req.scene_hint}") if quality.ok else None

        if not quality.ok:
            c.set_led("amber", "blink")
            c.play_tone("warn")
            c.play_tts("Frame unclear. Add light or hold steady.")
        elif verdict and verdict.hazards_detected:
            c.set_led("red", "blink")
            c.play_tone("hazard")
            c.play_tts(verdict.spoken_summary, priority="high")
        else:
            c.set_led("green", "solid")
            c.play_tone("confirm")

        return {
            "frame": frame.model_dump(),
            "quality": {
                "ok": quality.ok,
                "mean_luma": quality.mean_luma,
                "edge_energy": quality.edge_energy,
                "red_alert_ratio": quality.red_alert_ratio,
                "reasons": quality.reasons,
            },
            "verdict": (
                {
                    "passed": verdict.passed,
                    "confidence": verdict.confidence,
                    "detected_tags": verdict.detected_tags,
                    "hazards_detected": verdict.hazards_detected,
                    "spoken_summary": verdict.spoken_summary,
                    "provider": verdict.provider,
                }
                if verdict
                else None
            ),
        }

    @router.post("/cockpit/api/imu")
    def cockpit_imu(req: ImuRequest) -> dict[str, Any]:
        c = _client()
        samples = c.read_imu_window(
            duration_s=req.duration_s,
            sample_rate_hz=req.sample_rate_hz,
            gesture_hint=req.gesture_hint,
        )
        det = classifier.classify(samples)

        if det.gesture == "nod":
            c.set_led("green", "solid")
            c.play_tone("confirm")
            c.play_tts("Head nod detected. Step confirmed.")
        elif det.gesture == "shake":
            c.set_led("amber", "blink")
            c.play_tone("warn")
            c.play_tts("Head shake detected. Repeating step.")
        elif det.gesture == "impact":
            c.set_led("red", "blink")
            c.play_tone("hazard")
            c.play_tts("Impact detected. Halting operation.", priority="high")

        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync(
                "copilot.imu_gesture",
                {
                    "gesture": det.gesture,
                    "confidence": det.confidence,
                    "peak_pitch_rads": det.peak_pitch_rads,
                    "peak_yaw_rads": det.peak_yaw_rads,
                    "peak_accel_mps2": det.peak_accel_mps2,
                },
            )

        return {
            "detection": {
                "gesture": det.gesture,
                "confidence": det.confidence,
                "peak_pitch_rads": det.peak_pitch_rads,
                "peak_yaw_rads": det.peak_yaw_rads,
                "peak_accel_mps2": det.peak_accel_mps2,
                "sign_changes": det.sign_changes,
                "rationale": det.rationale,
            },
            "samples": [s.model_dump() for s in samples],
        }

    @router.post("/cockpit/api/thermal")
    def cockpit_thermal(req: ThermalRequest) -> dict[str, Any]:
        c = _client()
        c.call("sysd", "set_temp", {"temp_c": req.temp_c})
        health = c.get_health()
        thermal = evaluate_thermal_policy(health)
        profile_changed = False
        if health.stream_profile != thermal.recommended_profile:
            c.set_camera_profile(thermal.recommended_profile)
            profile_changed = True
            health = c.get_health()
        if thermal.should_alert_operator and thermal.spoken_notice:
            c.set_led("amber", "blink")
            c.play_tone("warn")
            c.play_tts(thermal.spoken_notice, priority="high")
        elif thermal.thermal_state == "nominal":
            c.set_led("green", "solid")
        return {
            "health": health.model_dump(),
            "profile_changed": profile_changed,
            "thermal": {
                "recommended_profile": thermal.recommended_profile,
                "thermal_state": thermal.thermal_state,
                "should_alert_operator": thermal.should_alert_operator,
                "spoken_notice": thermal.spoken_notice,
            },
        }

    @router.post("/cockpit/api/speak")
    def cockpit_speak(req: SpeakRequest) -> dict[str, Any]:
        c = _client()
        out: dict[str, Any] = {"tts": c.play_tts(req.text)}
        if req.tone:
            out["tone"] = c.play_tone(req.tone)
        if req.led_color:
            out["led"] = c.set_led(req.led_color)
        return out

    @router.post("/cockpit/api/voice-intent")
    def cockpit_voice_intent(req: VoiceIntentRequest) -> dict[str, Any]:
        intent = parse_voice_intent(req.text)
        payload = intent.to_dict()
        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync("copilot.voice_intent", payload)
        if intent.action == "help":
            payload["supported_commands"] = supported_voice_commands()
        return payload

    @router.get("/cockpit/api/sop/presets")
    def cockpit_sop_presets() -> dict[str, Any]:
        return {"presets": list_presets()}

    @router.post("/cockpit/api/sop/create")
    def cockpit_sop_create(req: SopCreateRequest) -> dict[str, Any]:
        parsed_steps = _parse_builder_steps(req.steps)
        sops_root.mkdir(parents=True, exist_ok=True)

        if req.filename:
            raw_name = req.filename.strip()
            if "/" in raw_name or "\\" in raw_name or ".." in raw_name:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid filename. Provide a simple name without path separators.",
                )
            stem = slugify(Path(raw_name).stem, fallback="custom_sop")
            dest = (sops_root / f"{stem}.yaml").resolve()
            if dest.parent != sops_root:
                raise HTTPException(status_code=400, detail="Invalid SOP output filename.")
        else:
            base_slug = slugify(req.title or req.preset or "custom_sop", fallback="custom_sop")
            dest = (sops_root / f"{base_slug}.yaml").resolve()
            suffix = 2
            while dest.exists() and not req.overwrite:
                dest = (sops_root / f"{base_slug}_{suffix}.yaml").resolve()
                suffix += 1

        try:
            created_path, spec = create_sop_file(
                output_path=dest,
                title=req.title,
                steps=parsed_steps or None,
                preset=req.preset or None,
                environment=req.environment or None,
                max_tof_distance_m=req.max_tof_distance_m,
                overwrite=req.overwrite,
            )
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync(
                "copilot.sop_created",
                {
                    "filename": created_path.name,
                    "sop_id": spec.id,
                    "title": spec.title,
                    "step_count": len(spec.steps),
                },
            )

        return {
            "filename": created_path.name,
            "path": str(created_path),
            "sop_id": spec.id,
            "title": spec.title,
            "step_count": len(spec.steps),
            "steps": [_serialize_sop_step(s, i) for i, s in enumerate(spec.steps)],
            "yaml": created_path.read_text(encoding="utf-8"),
        }

    @router.post("/cockpit/api/run-sop")
    def cockpit_run_sop(req: RunSopRequest) -> dict[str, Any]:
        sop_path = _resolve_sop_path(req.sop_name)

        c = _client()
        sop = load_sop(sop_path)
        scene_overrides: dict[str, str] = {}
        gesture_overrides = {s.id: "nod" for s in sop.steps}
        if req.simulate_hazard and sop.steps:
            scene_overrides[sop.steps[0].id] = "hazard_live_bus"
        if req.simulate_impact and sop.steps:
            gesture_overrides[sop.steps[0].id] = "impact"
        elif req.simulate_shake_step is not None and 0 <= req.simulate_shake_step < len(sop.steps):
            gesture_overrides[sop.steps[req.simulate_shake_step].id] = "shake"

        engine = SopCopilotEngine(c, vlm=vlm, gesture_classifier=classifier)
        result = engine.run_sop(
            sop=sop,
            output_dir=sessions_root,
            scene_overrides=scene_overrides,
            gesture_overrides=gesture_overrides,
        )
        ok, count, msg = verify_audit_chain(result.session_dir / "audit_log.jsonl")
        last_session_ref["session_dir"] = str(result.session_dir)

        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync(
                "copilot.sop_completed",
                {
                    "session_id": result.session_id,
                    "sop_id": result.sop_id,
                    "overall_status": result.overall_status,
                    "audit_verified": ok,
                    "audit_entries": count,
                },
            )

        session_json = json.loads((result.session_dir / "session.json").read_text(encoding="utf-8"))
        return {
            "session_id": result.session_id,
            "sop_id": result.sop_id,
            "sop_title": result.sop_title,
            "overall_status": result.overall_status,
            "session_dir": str(result.session_dir),
            "audit_verified": ok,
            "audit_entries": count,
            "audit_message": msg,
            "report_md": (result.session_dir / "report.md").read_text(encoding="utf-8"),
            "session_json": session_json,
            "steps": [_serialize_outcome(o) for o in result.step_outcomes],
        }

    @router.post("/cockpit/api/sop/start")
    def cockpit_sop_start(req: SopStartRequest) -> dict[str, Any]:
        sop_path = _resolve_sop_path(req.sop_name)
        sop = load_sop(sop_path)
        c = _client()
        manifest = c.get_manifest()
        session_info = c.start_session(label=sop.id)
        session_id = str(session_info["session_id"])
        started_ns = int(session_info["started_monotonic_ns"])
        started_utc = str(session_info["started_utc"])

        session_dir = sessions_root / session_id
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
                "mode": "interactive_walkthrough",
                "device_model": manifest.device_model,
                "simulated": manifest.simulated,
                "expansion_modules": manifest.expansion_modules,
            },
        )

        c.play_tone("start")
        c.play_tts(f"Starting {sop.title}.")

        preview_frame = None
        first_step = sop.steps[0] if sop.steps else None
        if first_step is not None:
            c.set_led("amber", "blink")
            c.play_tts(first_step.spoken_prompt)
            preview_frame = c.snapshot(scene_hint=first_step.visual_check.target)

        session = InteractiveSopSession(
            session_id=session_id,
            sop_name=req.sop_name,
            sop=sop,
            session_dir=session_dir,
            frames_dir=frames_dir,
            imu_dir=imu_dir,
            started_ns=started_ns,
            started_utc=started_utc,
            audit=audit,
            manifest_device_model=manifest.device_model,
            manifest_simulated=manifest.simulated,
        )
        interactive_sessions[session_id] = session
        active_interactive_ref["session_id"] = session_id

        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync(
                "copilot.sop_started",
                {
                    "session_id": session_id,
                    "sop_id": sop.id,
                    "sop_title": sop.title,
                    "total_steps": len(sop.steps),
                },
            )

        return {
            "session_id": session_id,
            "sop_name": req.sop_name,
            "sop_id": sop.id,
            "sop_title": sop.title,
            "safety_notice": sop.safety_notice,
            "total_steps": len(sop.steps),
            "current_step_index": 0,
            "current_step": _serialize_sop_step(first_step, 0) if first_step else None,
            "steps_plan": [_serialize_sop_step(s, i) for i, s in enumerate(sop.steps)],
            "preview_frame": preview_frame.model_dump() if preview_frame else None,
            "progress": {"completed": 0, "total": len(sop.steps), "percent": 0},
            "status": "in_progress",
        }

    @router.post("/cockpit/api/sop/step")
    def cockpit_sop_step(req: SopStepRequest) -> dict[str, Any]:
        session = _resolve_interactive_session(req.session_id)
        if session.finished or session.overall_status in ("halted_hazard", "halted_impact"):
            raise HTTPException(
                status_code=409,
                detail="This walkthrough has already finished or halted. Call /cockpit/api/sop/finish to export.",
            )
        if session.current_index >= len(session.sop.steps):
            raise HTTPException(
                status_code=409,
                detail="All SOP steps have been evaluated. Call /cockpit/api/sop/finish to finalize the audit bundle.",
            )

        action = req.action.strip().lower()
        if action not in {"nod", "shake", "hazard", "impact", "dark"}:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported action '{req.action}'. Use one of: nod, shake, hazard, impact, dark.",
            )

        c = _client()
        step_idx = session.current_index
        step = session.sop.steps[step_idx]

        # 1. Thermal governor check
        health = c.get_health()
        thermal = evaluate_thermal_policy(health)
        if health.stream_profile != thermal.recommended_profile:
            c.set_camera_profile(thermal.recommended_profile)
            session.audit.append(
                "sysd.thermal_governor",
                {
                    "temp_c": health.temp_c,
                    "previous_profile": health.stream_profile,
                    "new_profile": thermal.recommended_profile,
                    "thermal_state": thermal.thermal_state,
                },
            )
        if thermal.should_alert_operator and thermal.spoken_notice:
            c.play_tts(thermal.spoken_notice, priority="high")

        # 2. Optional ToF distance check
        tof_m = c.read_tof_distance()
        if tof_m is not None:
            session.tof_samples.append({"step_id": step.id, "distance_m": tof_m, "monotonic_ns": monotonic_ns()})
            if step.max_tof_distance_m is not None and tof_m > step.max_tof_distance_m:
                c.play_tts(f"Move closer. Target is {tof_m:.1f} meters away.")

        # 3. Capture keyframe + Tier-0 NPU quality gate
        is_dark = req.dark_mode or (action == "dark")
        if req.scene_hint:
            scene_hint = req.scene_hint
        elif action == "hazard":
            scene_hint = "hazard_simulated"
        else:
            scene_hint = step.visual_check.target

        frame = c.snapshot(scene_hint=scene_hint, dark_mode=is_dark)
        (session.frames_dir / f"{frame.frame_id}.jpg").write_bytes(base64.b64decode(frame.jpeg_b64))
        quality = evaluate_frame_quality(frame)

        verdict = None
        gesture = None
        imu_window: list[ImuSample] = []

        if not quality.ok:
            c.set_led("amber", "solid")
            c.play_tone("warn")
            c.play_tts("Image unclear. Hold steady and add light.")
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
            session.outcomes.append(outcome)
            session.audit.append(
                "sop.step_quality_failed",
                {"step_id": step.id, "frame_id": frame.frame_id, "reasons": quality.reasons},
            )
            session.overall_status = "incomplete"
            session.current_index += 1
        else:
            # 4. Tier-1 VLM verification
            verdict = vlm.verify(frame, step.visual_check, step.title)
            if verdict.hazards_detected:
                c.set_led("red", "blink")
                c.play_tone("hazard")
                c.play_tts(verdict.spoken_summary, priority="high")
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
                session.outcomes.append(outcome)
                session.audit.append(
                    "sop.hazard_blocked",
                    {
                        "step_id": step.id,
                        "frame_id": frame.frame_id,
                        "hazards": verdict.hazards_detected,
                        "confidence": verdict.confidence,
                    },
                )
                session.overall_status = "halted_hazard"
                session.current_index += 1
            else:
                # 5. 6-axis IMU hands-free gesture
                gesture_hint = action if action in {"nod", "shake", "impact"} else "nod"
                imu_window = c.read_imu_window(gesture_hint=gesture_hint)
                session.all_imu_samples.extend(imu_window)
                gesture = classifier.classify(imu_window)

                if gesture.gesture == "impact":
                    c.set_led("red", "blink")
                    c.play_tone("hazard")
                    c.play_tts("Impact detected. Are you okay? Halting checklist.", priority="high")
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
                    session.outcomes.append(outcome)
                    session.audit.append(
                        "safety.impact_alert",
                        {"step_id": step.id, "peak_accel_mps2": gesture.peak_accel_mps2},
                    )
                    session.overall_status = "halted_impact"
                    session.current_index += 1
                else:
                    if verdict.passed and gesture.gesture == "nod":
                        c.set_led("green", "solid")
                        c.play_tone("confirm")
                        c.play_tts(f"{verdict.spoken_summary} Confirmed.")
                        step_status = "passed"
                    else:
                        c.set_led("amber", "solid")
                        c.play_tone("warn")
                        c.play_tts("Step not confirmed. Flagged for supervisor review.")
                        step_status = "rejected_by_operator"
                        session.overall_status = "incomplete"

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
                    session.outcomes.append(outcome)
                    session.audit.append(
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
                    session.current_index += 1

        halted = session.overall_status in ("halted_hazard", "halted_impact")
        all_steps_done = (not halted) and (session.current_index >= len(session.sop.steps))
        next_step: SopStep | None = None
        if not halted and not all_steps_done:
            next_step = session.sop.steps[session.current_index]
            c.play_tts(next_step.spoken_prompt)

        total_steps = max(1, len(session.sop.steps))
        completed_steps = len(session.outcomes)

        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync(
                "copilot.sop_step",
                {
                    "session_id": session.session_id,
                    "step_id": outcome.step_id,
                    "status": outcome.status,
                    "completed": completed_steps,
                    "total": len(session.sop.steps),
                    "halted": halted,
                },
            )

        return {
            "session_id": session.session_id,
            "step_index": step_idx,
            "outcome": _serialize_outcome(outcome),
            "frame": frame.model_dump(),
            "quality": {
                "ok": quality.ok,
                "mean_luma": quality.mean_luma,
                "edge_energy": quality.edge_energy,
                "red_alert_ratio": quality.red_alert_ratio,
                "reasons": quality.reasons,
            },
            "verdict": (
                {
                    "passed": verdict.passed,
                    "confidence": verdict.confidence,
                    "detected_tags": verdict.detected_tags,
                    "hazards_detected": verdict.hazards_detected,
                    "spoken_summary": verdict.spoken_summary,
                    "provider": verdict.provider,
                }
                if verdict
                else None
            ),
            "gesture": (
                {
                    "gesture": gesture.gesture,
                    "confidence": gesture.confidence,
                    "peak_pitch_rads": gesture.peak_pitch_rads,
                    "peak_yaw_rads": gesture.peak_yaw_rads,
                    "peak_accel_mps2": gesture.peak_accel_mps2,
                    "sign_changes": gesture.sign_changes,
                    "rationale": gesture.rationale,
                }
                if gesture
                else None
            ),
            "imu_samples": [s.model_dump() for s in imu_window],
            "progress": {
                "completed": completed_steps,
                "total": len(session.sop.steps),
                "percent": round((completed_steps / total_steps) * 100),
            },
            "halted": halted,
            "all_steps_done": all_steps_done,
            "can_continue": (not halted) and (not all_steps_done),
            "overall_status": session.overall_status,
            "next_step": _serialize_sop_step(next_step, session.current_index) if next_step else None,
            "steps": [_serialize_outcome(o) for o in session.outcomes],
        }

    @router.post("/cockpit/api/sop/finish")
    def cockpit_sop_finish(req: SopFinishRequest) -> dict[str, Any]:
        session = _resolve_interactive_session(req.session_id)
        if session.finished and session.final_result is not None:
            return session.final_result

        c = _client()
        if session.overall_status == "in_progress":
            if len(session.outcomes) == len(session.sop.steps) and all(
                o.status == "passed" for o in session.outcomes
            ):
                session.overall_status = "completed"
            else:
                session.overall_status = "incomplete"

        stop_info = c.stop_session()
        session.audit.append(
            "session.completed",
            {
                "overall_status": session.overall_status,
                "steps_recorded": len(session.outcomes),
            },
        )

        rgimu_path = session.imu_dir / "track.rgimu"
        write_rgimu(rgimu_path, session.all_imu_samples)

        audio_entries = c.audio_history()
        (session.session_dir / "audio_log.json").write_text(
            json.dumps(audio_entries, indent=2),
            encoding="utf-8",
        )

        tracks = [
            TrackEntry(
                name="keyframes",
                kind="video_keyframes",
                path="frames/",
                sample_count=len(session.outcomes),
            ),
            TrackEntry(
                name="audio_cues",
                kind="audio_log",
                path="audio_log.json",
                sample_count=len(audio_entries),
            ),
            TrackEntry(
                name="imu_6axis",
                kind="imu",
                path="imu/track.rgimu",
                sample_count=len(session.all_imu_samples),
            ),
            TrackEntry(
                name="audit_chain",
                kind="audit",
                path="audit_log.jsonl",
                sample_count=session.audit.count,
            ),
        ]
        if session.tof_samples:
            (session.session_dir / "tof_samples.json").write_text(
                json.dumps(session.tof_samples, indent=2),
                encoding="utf-8",
            )
            tracks.append(
                TrackEntry(
                    name="tof_depth",
                    kind="tof",
                    path="tof_samples.json",
                    sample_count=len(session.tof_samples),
                )
            )

        session_manifest = SessionManifest(
            session_id=session.session_id,
            device_model=session.manifest_device_model,
            simulated=session.manifest_simulated,
            started_utc=session.started_utc,
            ended_utc=str(stop_info["ended_utc"]),
            started_monotonic_ns=session.started_ns,
            ended_monotonic_ns=int(stop_info["ended_monotonic_ns"]),
            tracks=tracks,
            metadata={
                "sop_id": session.sop.id,
                "sop_title": session.sop.title,
                "overall_status": session.overall_status,
                "mode": "interactive_walkthrough",
                "safety_notice": session.sop.safety_notice,
            },
        )
        (session.session_dir / "session.json").write_text(
            session_manifest.model_dump_json(indent=2),
            encoding="utf-8",
        )
        report_md = _render_markdown_report(
            session.sop,
            session.session_id,
            session.overall_status,
            session.outcomes,
            session.audit.prev_hash,
        )
        (session.session_dir / "report.md").write_text(report_md, encoding="utf-8")

        ok, count, msg = verify_audit_chain(session.session_dir / "audit_log.jsonl")
        last_session_ref["session_dir"] = str(session.session_dir)

        if session.overall_status == "completed":
            c.set_led("green", "solid")
            c.play_tone("confirm")
            c.play_tts(f"{session.sop.title} complete. Audit chain verified.")
        else:
            c.play_tts(f"Checklist exported with status {session.overall_status.replace('_', ' ')}.")

        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync(
                "copilot.sop_completed",
                {
                    "session_id": session.session_id,
                    "sop_id": session.sop.id,
                    "overall_status": session.overall_status,
                    "audit_verified": ok,
                    "audit_entries": count,
                },
            )

        result = {
            "session_id": session.session_id,
            "sop_id": session.sop.id,
            "sop_title": session.sop.title,
            "overall_status": session.overall_status,
            "session_dir": str(session.session_dir),
            "audit_verified": ok,
            "audit_entries": count,
            "audit_message": msg,
            "audit_tail_sha256": session.audit.prev_hash,
            "report_md": report_md,
            "session_json": session_manifest.model_dump(),
            "steps": [_serialize_outcome(o) for o in session.outcomes],
        }
        session.finished = True
        session.final_result = result
        return result

    @router.post("/cockpit/api/verify-audit")
    def cockpit_verify_audit(req: VerifyAuditRequest) -> dict[str, Any]:
        target = _validate_session_dir_within_root(req.session_dir)
        ok, count, msg = verify_audit_chain(target / "audit_log.jsonl")
        return {
            "session_dir": str(target),
            "verified": ok,
            "entries": count,
            "message": msg,
            "has_session_json": (target / "session.json").exists(),
            "has_rgimu": (target / "imu" / "track.rgimu").exists(),
        }

    @router.get("/cockpit/api/session/latest")
    def cockpit_latest_session(session_dir: str | None = None) -> dict[str, Any]:
        target = _resolve_latest_session_dir(session_dir)
        if target is None:
            return {
                "available": False,
                "message": "No inspection session recorded yet. Run an SOP to generate a report and SHA-256 audit bundle.",
            }

        audit_path = target / "audit_log.jsonl"
        ok, count, msg = verify_audit_chain(audit_path)
        report_path = target / "report.md"
        session_json_path = target / "session.json"

        report_md = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
        session_json = (
            json.loads(session_json_path.read_text(encoding="utf-8"))
            if session_json_path.is_file()
            else None
        )

        tail_sha = None
        audit_entries_preview: list[dict[str, Any]] = []
        if audit_path.is_file():
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                tail_sha = rec.get("entry_sha256")
                audit_entries_preview.append(
                    {
                        "seq": rec.get("seq"),
                        "event_type": rec.get("event_type"),
                        "wall_time_utc": rec.get("wall_time_utc"),
                        "entry_sha256": str(rec.get("entry_sha256", ""))[:16],
                    }
                )

        return {
            "available": True,
            "session_dir": str(target),
            "session_id": session_json.get("session_id") if isinstance(session_json, dict) else target.name,
            "audit_verified": ok,
            "audit_entries": count,
            "audit_message": msg,
            "audit_tail_sha256": tail_sha,
            "has_rgimu": (target / "imu" / "track.rgimu").exists(),
            "report_md": report_md,
            "session_json": session_json,
            "audit_preview": audit_entries_preview,
        }

    @router.post("/cockpit/api/tamper-demo")
    def cockpit_tamper_demo(req: TamperDemoRequest | None = None) -> dict[str, Any]:
        requested_dir = req.session_dir if req is not None else None
        target = _resolve_latest_session_dir(requested_dir)
        if target is None or not (target / "audit_log.jsonl").is_file():
            raise HTTPException(
                status_code=404,
                detail="No audit_log.jsonl found yet. Run or finish an SOP inspection first.",
            )

        audit_path = target / "audit_log.jsonl"
        orig_ok, orig_count, orig_msg = verify_audit_chain(audit_path)

        with tempfile.TemporaryDirectory(prefix="regoggles_tamper_demo_") as tmp_dir:
            tmp_audit = Path(tmp_dir) / "audit_log.jsonl"
            shutil.copy2(audit_path, tmp_audit)
            flip_offset, orig_char, new_char = _flip_one_byte_in_jsonl(tmp_audit)
            tampered_ok, tampered_seq, tampered_msg = verify_audit_chain(tmp_audit)

        real_ok, real_count, real_msg = verify_audit_chain(audit_path)

        gw = getattr(app.state, "gateway", None)
        if gw is not None:
            gw.publish_event_sync(
                "audit.tamper_demo",
                {
                    "session_dir": str(target),
                    "original_verified": orig_ok,
                    "tampered_verified": tampered_ok,
                    "tampered_failed_seq": tampered_seq,
                    "real_session_still_verified": real_ok,
                },
            )

        return {
            "session_dir": str(target),
            "original_verified": orig_ok,
            "original_entries": orig_count,
            "original_message": orig_msg,
            "tampered_verified": tampered_ok,
            "tampered_failed_seq": tampered_seq,
            "tampered_message": tampered_msg,
            "tamper_detail": (
                f"Flipped 1 byte at offset {flip_offset} ('{orig_char}' -> '{new_char}') in temporary copy"
            ),
            "real_session_still_verified": real_ok,
            "real_entries": real_count,
            "real_message": real_msg,
        }

    @router.get("/cockpit/api/mcp-config")
    def cockpit_mcp_config(request: Request) -> dict[str, Any]:
        from regoggles_copilot.cli import build_mcp_config

        base = str(request.base_url).rstrip("/")
        if not base or "testserver" in base or "mock.regoggles" in base:
            live_url = "http://127.0.0.1:8765"
        else:
            live_url = base

        return {
            "live_url": live_url,
            "mock_config": build_mcp_config(url=live_url, mock=True),
            "live_config": build_mcp_config(url=live_url, mock=False),
        }

    app.include_router(router)
    return router


def create_cockpit_app(
    config: MockHardwareConfig | None = None,
    output_dir: Path | None = None,
    sops_dir: Path | None = None,
) -> FastAPI:
    """Create a complete FastAPI app with mock regogglesd gateway + interactive /cockpit UI."""
    app = create_mock_app(config or MockHardwareConfig())
    attach_cockpit(app, output_dir=output_dir, sops_dir=sops_dir)
    return app


def run_cli(argv: list[str] | None = None) -> None:
    from regoggles_copilot.cli import _add_server_args, _cmd_start

    parser = argparse.ArgumentParser(
        prog="regoggles-cockpit",
        description="Run reGoggles Copilot Live Web Cockpit + Mock Gateway",
    )
    _add_server_args(parser)
    args = parser.parse_args(argv)
    _cmd_start(args)
