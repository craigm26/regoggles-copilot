"""Model Context Protocol (MCP) server for Seeed Studio reGoggles A1011.

Lets LLM agents inspect device health, capture egocentric keyframes, decode hands-free
6-axis IMU gestures, speak concise prompts to frontline workers, run YAML SOP checklists,
and verify SHA-256 audit bundles.

Environment variables:
- REGOGGLES_URL: gateway URL (default http://127.0.0.1:8765)
- REGOGGLES_MOCK: set to "1" to run against an embedded in-process mock regogglesd gateway
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

try:
    from mcp.server.fastmcp import FastMCP
except ModuleNotFoundError:  # pragma: no cover - mcp 2.x compatibility
    from mcp.server.mcpserver import MCPServer as FastMCP

from regoggles_copilot.imu_gestures import ImuGestureClassifier
from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.safety_npu import evaluate_frame_quality, evaluate_thermal_policy
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.sop_engine import SopCopilotEngine, load_sop, verify_audit_chain


def build_mcp_server(client: ReGogglesClient | None = None) -> FastMCP:
    """Construct a FastMCP server bound to a live or mock ReGogglesClient."""
    mcp = FastMCP(
        "regoggles-copilot",
        instructions=(
            "Hands-free industrial AI copilot for Seeed Studio reGoggles A1011. "
            "All visual/audio checks are advisory decision-support only (never replacing "
            "certified PPE, LOTO meters, physical guarding, or hardwired ISO 13850 E-stops). "
            "Keep spoken TTS prompts concise (< 12 words)."
        ),
    )

    def _get_client() -> ReGogglesClient:
        if client is not None:
            return client
        if os.environ.get("REGOGGLES_MOCK", "0") == "1":
            app = create_mock_app(MockHardwareConfig())
            return ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))
        return ReGogglesClient(base_url=os.environ.get("REGOGGLES_URL", "http://127.0.0.1:8765"))

    @mcp.tool()
    def get_device_manifest() -> dict[str, Any]:
        """Query api.manifest (regoggles.api) to discover objects, methods, and expansion modules."""
        return _get_client().get_manifest().model_dump()

    @mcp.tool()
    def get_device_health() -> dict[str, Any]:
        """Read sysd health telemetry (temple temperature, battery, eMMC) and thermal governor advice."""
        c = _get_client()
        health = c.get_health()
        thermal = evaluate_thermal_policy(health)
        return {
            "health": health.model_dump(),
            "thermal_policy": {
                "recommended_profile": thermal.recommended_profile,
                "thermal_state": thermal.thermal_state,
                "should_alert_operator": thermal.should_alert_operator,
                "spoken_notice": thermal.spoken_notice,
            },
        }

    @mcp.tool()
    def capture_egocentric_frame(scene_hint: str = "", save_path: str = "") -> dict[str, Any]:
        """Capture an egocentric frame via camerad.snapshot and run the Tier-0 NPU quality gate."""
        import base64

        c = _get_client()
        frame = c.snapshot(scene_hint=scene_hint or None)
        quality = evaluate_frame_quality(frame)
        saved_to: str | None = None
        if save_path:
            dest = Path(save_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(base64.b64decode(frame.jpeg_b64))
            saved_to = str(dest)
        return {
            "frame_id": frame.frame_id,
            "monotonic_ns": frame.monotonic_ns,
            "width": frame.width,
            "height": frame.height,
            "stream_profile": frame.stream_profile,
            "scene_hint": frame.scene_hint,
            "saved_to": saved_to,
            "npu_quality_gate": {
                "ok": quality.ok,
                "mean_luma": quality.mean_luma,
                "edge_energy": quality.edge_energy,
                "red_alert_ratio": quality.red_alert_ratio,
                "reasons": quality.reasons,
            },
        }

    @mcp.tool()
    def detect_operator_gesture(gesture_hint: str = "") -> dict[str, Any]:
        """Read a synchronized 6-axis IMU window from sensord and classify nod/shake/impact/idle."""
        c = _get_client()
        samples = c.read_imu_window(gesture_hint=gesture_hint or None)
        det = ImuGestureClassifier().classify(samples)
        return {
            "sample_count": len(samples),
            "gesture": det.gesture,
            "confidence": det.confidence,
            "peak_pitch_rads": det.peak_pitch_rads,
            "peak_yaw_rads": det.peak_yaw_rads,
            "peak_accel_mps2": det.peak_accel_mps2,
            "rationale": det.rationale,
        }

    @mcp.tool()
    def speak_to_operator(text: str, tone: str = "", led_color: str = "") -> dict[str, Any]:
        """Play a short hands-free TTS prompt on audiod with optional tone and iod LED cue."""
        c = _get_client()
        result: dict[str, Any] = {"tts": c.play_tts(text)}
        if tone:
            result["tone"] = c.play_tone(tone)
        if led_color:
            result["led"] = c.set_led(led_color)
        return result

    @mcp.tool()
    def run_sop_inspection(
        sop_path: str,
        output_dir: str = "./sessions",
        confirm_all_nod: bool = False,
    ) -> dict[str, Any]:
        """Execute a YAML SOP checklist hands-free and export a hash-chained session.json bundle."""
        c = _get_client()
        sop = load_sop(Path(sop_path))
        gestures = {s.id: "nod" for s in sop.steps} if confirm_all_nod else None
        engine = SopCopilotEngine(c)
        run = engine.run_sop(sop, Path(output_dir), gesture_overrides=gestures)
        ok, count, msg = verify_audit_chain(run.session_dir / "audit_log.jsonl")
        return {
            "session_id": run.session_id,
            "sop_id": run.sop_id,
            "overall_status": run.overall_status,
            "session_dir": str(run.session_dir),
            "steps": [{"step_id": o.step_id, "status": o.status, "frame_id": o.frame_id} for o in run.step_outcomes],
            "audit_verified": ok,
            "audit_entries": count,
            "audit_message": msg,
        }

    @mcp.tool()
    def verify_audit_bundle(session_dir: str) -> dict[str, Any]:
        """Verify SHA-256 hash chain integrity of an exported reGoggles inspection bundle."""
        root = Path(session_dir)
        ok, count, msg = verify_audit_chain(root / "audit_log.jsonl")
        return {
            "session_dir": str(root),
            "has_session_json": (root / "session.json").exists(),
            "has_rgimu": (root / "imu" / "track.rgimu").exists(),
            "audit_verified": ok,
            "audit_entries": count,
            "message": msg,
        }

    return mcp


def run_cli() -> None:
    mcp = build_mcp_server()
    mcp.run(transport="stdio")
