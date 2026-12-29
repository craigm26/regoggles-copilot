"""Unified CLI for reGoggles Copilot (mock demo, SOP runner, audit verifier, MCP, ROS 2 bridge)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from regoggles_copilot.bridges.mcp_server import build_mcp_server
from regoggles_copilot.bridges.ros2_bridge import ReGogglesRos2Bridge
from regoggles_copilot.cockpit import create_cockpit_app
from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.sop_engine import SopCopilotEngine, load_sop, verify_audit_chain
from regoggles_copilot.vlm import OfflineRuleVLMVerifier, OpenAICompatibleVLMVerifier

DEFAULT_SOP_REL = Path("sops/electrical_panel_loto.yaml")


def _resolve_default_sop() -> Path:
    if DEFAULT_SOP_REL.exists():
        return DEFAULT_SOP_REL
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / DEFAULT_SOP_REL
    if candidate.exists():
        return candidate
    return DEFAULT_SOP_REL


def _cmd_demo(args: argparse.Namespace) -> int:
    sop_path = Path(args.sop) if args.sop else _resolve_default_sop()
    out_dir = Path(args.output_dir)

    cfg = MockHardwareConfig(
        has_tof_expansion=not args.no_tof,
        initial_temp_c=47.0 if args.simulate_thermal else 37.5,
    )
    app = create_mock_app(cfg)
    client = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))

    sop = load_sop(sop_path)
    scene_overrides: dict[str, str] = {}
    gesture_overrides = {step.id: "nod" for step in sop.steps}
    if args.simulate_hazard and sop.steps:
        scene_overrides[sop.steps[0].id] = "hazard_live_bus"

    engine = SopCopilotEngine(client, vlm=OfflineRuleVLMVerifier())
    result = engine.run_sop(
        sop=sop,
        output_dir=out_dir,
        scene_overrides=scene_overrides,
        gesture_overrides=gesture_overrides,
    )
    ok, entries, msg = verify_audit_chain(result.session_dir / "audit_log.jsonl")

    summary = {
        "session_id": result.session_id,
        "sop_id": result.sop_id,
        "overall_status": result.overall_status,
        "session_dir": str(result.session_dir),
        "audit_verified": ok,
        "audit_message": msg,
        "steps": [
            {
                "step_id": o.step_id,
                "status": o.status,
                "frame_id": o.frame_id,
                "gesture": o.gesture.gesture if o.gesture else None,
                "tof_m": o.tof_distance_m,
                "thermal_state": o.thermal.thermal_state,
            }
            for o in result.step_outcomes
        ],
    }
    print(json.dumps(summary, indent=2))
    return 0 if ok else 1


def _cmd_run_sop(args: argparse.Namespace) -> int:
    sop = load_sop(Path(args.sop))
    vlm = OpenAICompatibleVLMVerifier() if args.vlm == "openai-compat" else OfflineRuleVLMVerifier()
    with ReGogglesClient(base_url=args.url) as client:
        engine = SopCopilotEngine(client, vlm=vlm)
        gestures = {s.id: "nod" for s in sop.steps} if args.auto_nod else None
        result = engine.run_sop(sop, Path(args.output_dir), gesture_overrides=gestures)
    ok, _, msg = verify_audit_chain(result.session_dir / "audit_log.jsonl")
    print(f"Session: {result.session_id} | Status: {result.overall_status} | Audit: {msg}")
    print(f"Bundle:  {result.session_dir}")
    return 0 if ok else 1


def _cmd_verify_audit(args: argparse.Namespace) -> int:
    session_dir = Path(args.session_dir)
    ok, count, msg = verify_audit_chain(session_dir / "audit_log.jsonl")
    print(json.dumps({"session_dir": str(session_dir), "verified": ok, "entries": count, "message": msg}, indent=2))
    return 0 if ok else 1


def _cmd_ros2_bridge(args: argparse.Namespace) -> int:
    if args.mock:
        app = create_mock_app(MockHardwareConfig())
        client = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))
    else:
        client = ReGogglesClient(base_url=args.url)

    def _printer(topic: str, msg: dict[str, object]) -> None:
        compact = {k: v for k, v in msg.items() if k != "data_b64"}
        print(f"[ROS2] {topic}: {json.dumps(compact)}")

    bridge = ReGogglesRos2Bridge(client, on_publish=_printer)
    if args.dry_run:
        for _ in range(args.ticks):
            bridge.poll_once(include_image=True)
        return 0
    bridge.spin_rclpy(rate_hz=args.rate_hz)
    return 0


def _cmd_mcp_server(_: argparse.Namespace) -> int:
    build_mcp_server().run(transport="stdio")
    return 0


def _cmd_cockpit(args: argparse.Namespace) -> int:
    import uvicorn

    app = create_cockpit_app(
        config=MockHardwareConfig(has_tof_expansion=not args.no_tof, initial_temp_c=args.temp_c),
        output_dir=Path(args.output_dir),
    )
    print(f"reGoggles Copilot Cockpit -> http://{args.host}:{args.port}/cockpit")
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="regoggles-copilot", description="Hands-Free Industrial AI Copilot for reGoggles")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run zero-hardware offline demo against embedded mock regogglesd")
    p_demo.add_argument("--sop", default="", help="Path to YAML SOP file")
    p_demo.add_argument("--output-dir", default="./sessions", help="Directory for exported session bundle")
    p_demo.add_argument("--simulate-hazard", action="store_true", help="Inject exposed live bus hazard on step 1")
    p_demo.add_argument("--simulate-thermal", action="store_true", help="Start at 47C to trigger thermal governor")
    p_demo.add_argument("--no-tof", action="store_true", help="Simulate device without MIPI ToF expansion")
    p_demo.set_defaults(func=_cmd_demo)

    p_run = sub.add_parser("run-sop", help="Execute a YAML SOP against a live or mock regogglesd gateway")
    p_run.add_argument("--sop", required=True, help="Path to YAML SOP file")
    p_run.add_argument("--url", default="http://127.0.0.1:8765", help="reGoggles gateway URL")
    p_run.add_argument("--output-dir", default="./sessions")
    p_run.add_argument("--vlm", choices=["offline", "openai-compat"], default="offline")
    p_run.add_argument("--auto-nod", action="store_true", help="Inject nod gesture hint (mock gateway only)")
    p_run.set_defaults(func=_cmd_run_sop)

    p_ver = sub.add_parser("verify-audit", help="Verify SHA-256 hash chain in an exported session directory")
    p_ver.add_argument("--session-dir", required=True)
    p_ver.set_defaults(func=_cmd_verify_audit)

    p_ros = sub.add_parser("ros2-bridge", help="Run ROS 2 telemetry bridge (or dry-run JSON emitter)")
    p_ros.add_argument("--url", default="http://127.0.0.1:8765")
    p_ros.add_argument("--mock", action="store_true", help="Use embedded mock gateway")
    p_ros.add_argument("--dry-run", action="store_true", help="Print serialized ROS 2 messages without rclpy")
    p_ros.add_argument("--ticks", type=int, default=2)
    p_ros.add_argument("--rate-hz", type=float, default=5.0)
    p_ros.set_defaults(func=_cmd_ros2_bridge)

    p_mcp = sub.add_parser("mcp-server", help="Start MCP stdio server for AI agent integration")
    p_mcp.set_defaults(func=_cmd_mcp_server)

    p_cockpit = sub.add_parser("cockpit", help="Launch live Web Cockpit UI + mock regogglesd gateway")
    p_cockpit.add_argument("--host", default="127.0.0.1")
    p_cockpit.add_argument("--port", type=int, default=8765)
    p_cockpit.add_argument("--output-dir", default="./sessions")
    p_cockpit.add_argument("--no-tof", action="store_true")
    p_cockpit.add_argument("--temp-c", type=float, default=37.5)
    p_cockpit.set_defaults(func=_cmd_cockpit)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
