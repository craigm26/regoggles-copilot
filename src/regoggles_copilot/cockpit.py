"""Live Web Cockpit backend for Seeed Studio reGoggles Copilot.

Serves a zero-CDN interactive industrial telemetry dashboard at /cockpit connected
directly to the regogglesd gateway (/v1/call + WS /v1/events) for live demos,
60-second Early Builder showcase recordings, and bench debugging.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from regoggles_copilot.imu_gestures import ImuGestureClassifier
from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.safety_npu import evaluate_frame_quality, evaluate_thermal_policy
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.sop_engine import SopCopilotEngine, load_sop, verify_audit_chain
from regoggles_copilot.vlm import OfflineRuleVLMVerifier, VisualCheckSpec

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


class RunSopRequest(BaseModel):
    sop_name: str = "electrical_panel_loto.yaml"
    simulate_hazard: bool = False
    simulate_shake_step: int | None = None
    simulate_impact: bool = False


class VerifyAuditRequest(BaseModel):
    session_dir: str


def _discover_sops_dir() -> Path:
    cwd_sops = Path("sops")
    if cwd_sops.is_dir():
        return cwd_sops.resolve()
    repo_sops = Path(__file__).resolve().parents[2] / "sops"
    if repo_sops.is_dir():
        return repo_sops
    return cwd_sops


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

    def _client() -> ReGogglesClient:
        return ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))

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
        sops = sorted(p.name for p in sops_root.glob("*.yaml")) if sops_root.exists() else []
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
            "last_session_dir": last_session_ref["session_dir"],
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

    @router.post("/cockpit/api/run-sop")
    def cockpit_run_sop(req: RunSopRequest) -> dict[str, Any]:
        sop_path = (sops_root / req.sop_name).resolve()
        if not sop_path.is_file() or sop_path.parent != sops_root:
            raise HTTPException(status_code=404, detail=f"SOP not found: {req.sop_name}")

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
            "steps": [
                {
                    "step_id": o.step_id,
                    "title": o.title,
                    "status": o.status,
                    "frame_id": o.frame_id,
                    "gesture": o.gesture.gesture if o.gesture else None,
                    "tof_distance_m": o.tof_distance_m,
                    "thermal_state": o.thermal.thermal_state,
                    "hazards": o.visual.hazards_detected if o.visual else [],
                }
                for o in result.step_outcomes
            ],
        }

    @router.post("/cockpit/api/verify-audit")
    def cockpit_verify_audit(req: VerifyAuditRequest) -> dict[str, Any]:
        target = Path(req.session_dir).resolve()
        ok, count, msg = verify_audit_chain(target / "audit_log.jsonl")
        return {
            "session_dir": str(target),
            "verified": ok,
            "entries": count,
            "message": msg,
            "has_session_json": (target / "session.json").exists(),
            "has_rgimu": (target / "imu" / "track.rgimu").exists(),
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


def run_cli() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Run reGoggles Copilot Live Web Cockpit + Mock Gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--output-dir", default="./sessions")
    parser.add_argument("--no-tof", action="store_true")
    parser.add_argument("--temp-c", type=float, default=37.5)
    args = parser.parse_args()

    app = create_cockpit_app(
        config=MockHardwareConfig(has_tof_expansion=not args.no_tof, initial_temp_c=args.temp_c),
        output_dir=Path(args.output_dir),
    )
    print(f"reGoggles Copilot Cockpit -> http://{args.host}:{args.port}/cockpit")
    uvicorn.run(app, host=args.host, port=args.port)
