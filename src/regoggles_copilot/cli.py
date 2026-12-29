"""Unified CLI for reGoggles Copilot (live cockpit, doctor, SOP builder, voice parser, MCP, ROS 2)."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any

import httpx

from regoggles_copilot import __version__
from regoggles_copilot.bridges.ros2_bridge import ReGogglesRos2Bridge
from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.sop_builder import (
    SOP_PRESETS,
    create_sop_file,
    list_presets,
    slugify,
)
from regoggles_copilot.sop_engine import SopCopilotEngine, load_sop, verify_audit_chain
from regoggles_copilot.vlm import OfflineRuleVLMVerifier, OpenAICompatibleVLMVerifier
from regoggles_copilot.voice_intents import parse_voice_intent, supported_voice_commands

DEFAULT_SOP_REL = Path("sops/electrical_panel_loto.yaml")
DEFAULT_PORT = 8765

_REQUIRED_DEPS: tuple[tuple[str, str], ...] = (
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("httpx", "httpx"),
    ("websockets", "websockets"),
    ("pydantic", "pydantic"),
    ("numpy", "numpy"),
    ("PIL", "Pillow"),
    ("yaml", "PyYAML"),
    ("mcp", "mcp"),
)

_START_FLAG_PREFIXES: tuple[str, ...] = (
    "--open",
    "--host",
    "--port",
    "--output-dir",
    "--no-tof",
    "--temp-c",
)


def _resolve_default_sop() -> Path:
    if DEFAULT_SOP_REL.exists():
        return DEFAULT_SOP_REL
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / DEFAULT_SOP_REL
    if candidate.exists():
        return candidate
    return DEFAULT_SOP_REL


def _resolve_sops_dir(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit
    cwd_sops = Path("sops")
    if cwd_sops.is_dir():
        return cwd_sops
    repo_sops = Path(__file__).resolve().parents[2] / "sops"
    if repo_sops.is_dir():
        return repo_sops
    return cwd_sops


def find_free_port(host: str = "127.0.0.1", start_port: int = DEFAULT_PORT, max_attempts: int = 50) -> int:
    """Return the first available TCP port starting at start_port."""
    bind_host = host or "127.0.0.1"
    for port in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((bind_host, port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((bind_host, 0))
        return int(sock.getsockname()[1])


def format_startup_banner(
    url: str,
    *,
    host: str,
    port: int,
    has_tof: bool,
    temp_c: float,
    output_dir: Path,
    port_note: str = "",
) -> str:
    """Format a clean boxed terminal banner with clickable cockpit URL and keyboard shortcuts."""
    tof_label = "MIPI ToF attached" if has_tof else "No ToF expansion"
    lines = [
        f"reGoggles Copilot v{__version__}  —  Live Industrial Cockpit",
        f"Open URL  : {url}",
        f"Hardware  : Mock A1011 ({tof_label}, {temp_c:.1f} C)",
        f"Sessions  : {output_dir}",
    ]
    if port_note:
        lines.append(f"Port Info : {port_note}")
    lines.extend(
        [
            "Shortcuts : [Space] Capture  [N] Nod  [S] Shake  [H] Hazard",
            "            [T] Thermal      [G] 60s Showcase    [Ctrl+C] Quit",
        ]
    )
    width = max(len(line) for line in lines) + 4
    top = "+" + "-" * (width - 2) + "+"
    sep = "+" + "-" * (width - 2) + "+"
    body = [f"| {lines[0].ljust(width - 4)} |", sep]
    for line in lines[1:]:
        body.append(f"| {line.ljust(width - 4)} |")
    return "\n".join([top, *body, top])


def _launch_browser_delayed(url: str, delay_s: float = 0.6) -> threading.Timer:
    timer = threading.Timer(delay_s, webbrowser.open, args=(url,))
    timer.daemon = True
    timer.start()
    return timer


def build_mcp_config(
    *,
    url: str = "http://127.0.0.1:8765",
    mock: bool = False,
    command: str = "regoggles-copilot",
) -> dict[str, Any]:
    """Generate ready-to-paste MCP server JSON config for Claude Desktop / Cursor / Antigravity."""
    env: dict[str, str] = {"REGOGGLES_MOCK": "1"} if mock else {"REGOGGLES_URL": url}
    return {
        "mcpServers": {
            "regoggles-copilot": {
                "command": command,
                "args": ["mcp-server"],
                "env": env,
            }
        }
    }


def run_doctor_checks(
    *,
    live_url: str | None = None,
    sops_dir: Path | None = None,
) -> tuple[bool, list[dict[str, str]]]:
    """Run all local and optional live-hardware readiness checks."""
    checks: list[dict[str, str]] = []

    # 1. Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        checks.append({"name": "Python", "status": "PASS", "detail": f"Python {py_ver} (>= 3.11 required)"})
    else:
        checks.append({"name": "Python", "status": "FAIL", "detail": f"Python {py_ver} is below 3.11"})

    # 2. Dependencies
    missing_deps: list[str] = []
    for mod_name, pkg_name in _REQUIRED_DEPS:
        try:
            importlib.import_module(mod_name)
        except Exception:
            missing_deps.append(pkg_name)
    if not missing_deps:
        checks.append(
            {
                "name": "Dependencies",
                "status": "PASS",
                "detail": f"{len(_REQUIRED_DEPS)}/{len(_REQUIRED_DEPS)} packages installed",
            }
        )
    else:
        checks.append(
            {
                "name": "Dependencies",
                "status": "FAIL",
                "detail": f"Missing: {', '.join(missing_deps)} (run: pip install -e .)",
            }
        )

    # 3. SOP YAML files
    resolved_sops = _resolve_sops_dir(sops_dir)
    yaml_files = sorted(resolved_sops.glob("*.yaml")) if resolved_sops.is_dir() else []
    if not yaml_files:
        checks.append(
            {
                "name": "SOP Library",
                "status": "WARN",
                "detail": f"No *.yaml SOP files found in {resolved_sops}",
            }
        )
    else:
        bad_sops: list[str] = []
        loaded_ids: list[str] = []
        for yf in yaml_files:
            try:
                spec = load_sop(yf)
                if not spec.steps:
                    raise ValueError("SOP has 0 steps")
                loaded_ids.append(spec.id)
            except Exception as exc:
                bad_sops.append(f"{yf.name}: {exc}")
        if bad_sops:
            checks.append(
                {
                    "name": "SOP Library",
                    "status": "FAIL",
                    "detail": f"Invalid YAML SOPs -> {'; '.join(bad_sops)}",
                }
            )
        else:
            checks.append(
                {
                    "name": "SOP Library",
                    "status": "PASS",
                    "detail": f"{len(loaded_ids)} valid SOPs ({', '.join(loaded_ids)})",
                }
            )

    # 4. Mock gateway health
    try:
        from fastapi.testclient import TestClient

        app = create_mock_app(MockHardwareConfig())
        mock_client = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))
        manifest = mock_client.get_manifest()
        health = mock_client.get_health()
        checks.append(
            {
                "name": "Mock Gateway",
                "status": "PASS",
                "detail": f"{manifest.device_model} healthy ({health.temp_c:.1f} C, battery {health.battery_pct:.0f}%)",
            }
        )
    except Exception as exc:
        checks.append({"name": "Mock Gateway", "status": "FAIL", "detail": f"Mock health check error: {exc}"})

    # 5. Optional live REGOGGLES_URL reachability
    target_url = (live_url if live_url is not None else os.environ.get("REGOGGLES_URL", "")).strip()
    if not target_url:
        checks.append(
            {
                "name": "Live A1011",
                "status": "WARN",
                "detail": "REGOGGLES_URL not set (offline mock mode ready; set REGOGGLES_URL for real glasses)",
            }
        )
    else:
        try:
            with httpx.Client(timeout=2.0) as http_client:
                resp = http_client.post(
                    f"{target_url.rstrip('/')}/v1/call",
                    json={"object": "sysd", "method": "health", "params": {}},
                )
                resp.raise_for_status()
            checks.append({"name": "Live A1011", "status": "PASS", "detail": f"Reachable at {target_url}"})
        except Exception as exc:
            checks.append(
                {
                    "name": "Live A1011",
                    "status": "WARN",
                    "detail": f"Not reachable at {target_url} ({type(exc).__name__}); offline mock mode ready",
                }
            )

    # 6. MCP Server readiness
    try:
        from fastapi.testclient import TestClient

        from regoggles_copilot.bridges.mcp_server import build_mcp_server

        mock_app = create_mock_app(MockHardwareConfig())
        mcp_client = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(mock_app))
        mcp = build_mcp_server(client=mcp_client)
        tools = asyncio.run(mcp.list_tools())
        checks.append(
            {
                "name": "MCP Server",
                "status": "PASS",
                "detail": f"{len(tools)} stdio tools ready (run: regoggles-copilot mcp-config --mock)",
            }
        )
    except Exception as exc:
        checks.append({"name": "MCP Server", "status": "FAIL", "detail": f"MCP initialization failed: {exc}"})

    ready = all(row["status"] != "FAIL" for row in checks)
    return ready, checks


def _cmd_start(args: argparse.Namespace) -> int:
    import uvicorn

    from regoggles_copilot.cockpit import create_cockpit_app

    requested_port = int(args.port)
    chosen_port = find_free_port(host=args.host, start_port=requested_port)
    port_note = (
        f"Requested port {requested_port} was busy; auto-selected {chosen_port}"
        if chosen_port != requested_port
        else ""
    )

    out_dir = Path(args.output_dir)
    app = create_cockpit_app(
        config=MockHardwareConfig(has_tof_expansion=not args.no_tof, initial_temp_c=args.temp_c),
        output_dir=out_dir,
    )
    display_host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
    url = f"http://{display_host}:{chosen_port}/cockpit"

    print(
        format_startup_banner(
            url,
            host=args.host,
            port=chosen_port,
            has_tof=not args.no_tof,
            temp_c=args.temp_c,
            output_dir=out_dir,
            port_note=port_note,
        )
    )
    if args.open:
        _launch_browser_delayed(url)
    uvicorn.run(app, host=args.host, port=chosen_port)
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    sops_dir = Path(args.sops_dir) if args.sops_dir else None
    ready, checks = run_doctor_checks(live_url=args.url, sops_dir=sops_dir)
    if args.json:
        print(json.dumps({"ready": ready, "checks": checks}, indent=2))
        return 0 if ready else 1

    print(f"reGoggles Copilot Doctor (v{__version__})")
    print("-" * 64)
    for row in checks:
        tag = f"[{row['status']}]".ljust(6)
        print(f"  {tag}  {row['name'].ljust(14)} {row['detail']}")
    print("-" * 64)
    if ready:
        print("Status: READY — run `regoggles-copilot` to launch the Live Web Cockpit.")
    else:
        print("Status: NOT READY — resolve [FAIL] items above and re-run `regoggles-copilot doctor`.")
    return 0 if ready else 1


def _cmd_new_sop(args: argparse.Namespace) -> int:
    if args.list_presets:
        print(json.dumps({"presets": list_presets()}, indent=2))
        return 0

    try:
        output_path = (
            Path(args.output)
            if args.output
            else Path("sops") / f"{slugify(args.title or args.preset or 'custom_sop')}.yaml"
        )
        dest, spec = create_sop_file(
            output_path=output_path,
            title=args.title or "",
            steps=args.steps,
            preset=args.preset or None,
            environment=args.environment or None,
            max_tof_distance_m=args.max_tof_distance,
            overwrite=args.force,
        )
    except (ValueError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Created & validated SOP: {dest}")
    print(f"  ID    : {spec.id}")
    print(f"  Title : {spec.title}")
    print(f"  Steps : {len(spec.steps)}")
    print(f"  Next  : regoggles-copilot demo --sop {dest}")
    return 0


def _cmd_mcp_config(args: argparse.Namespace) -> int:
    cfg = build_mcp_config(url=args.url, mock=args.mock, command=args.command)
    print(json.dumps(cfg, indent=2))
    return 0


def _cmd_parse_voice(args: argparse.Namespace) -> int:
    if args.list:
        print(json.dumps({"commands": supported_voice_commands()}, indent=2))
        return 0
    phrase = " ".join(args.phrase).strip()
    if not phrase:
        print("Error: provide a phrase to parse or pass --list.", file=sys.stderr)
        return 2
    intent = parse_voice_intent(phrase)
    print(json.dumps(intent.to_dict(), indent=2))
    return 0


def _cmd_demo(args: argparse.Namespace) -> int:
    from fastapi.testclient import TestClient

    sop_path = Path(args.sop) if args.sop else _resolve_default_sop()
    if not sop_path.exists():
        print(f"Error: SOP file not found: {sop_path}", file=sys.stderr)
        return 1
    try:
        sop = load_sop(sop_path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error: failed to load SOP '{sop_path}': {exc}", file=sys.stderr)
        return 1

    out_dir = Path(args.output_dir)

    cfg = MockHardwareConfig(
        has_tof_expansion=not args.no_tof,
        initial_temp_c=47.0 if args.simulate_thermal else 37.5,
    )
    app = create_mock_app(cfg)
    client = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))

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
    ok, _, msg = verify_audit_chain(result.session_dir / "audit_log.jsonl")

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
    sop_path = Path(args.sop)
    if not sop_path.exists():
        print(f"Error: SOP file not found: {sop_path}", file=sys.stderr)
        return 1
    try:
        sop = load_sop(sop_path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error: failed to load SOP '{sop_path}': {exc}", file=sys.stderr)
        return 1

    vlm = OpenAICompatibleVLMVerifier() if args.vlm == "openai-compat" else OfflineRuleVLMVerifier()
    try:
        with ReGogglesClient(base_url=args.url) as client:
            engine = SopCopilotEngine(client, vlm=vlm)
            gestures = {s.id: "nod" for s in sop.steps} if args.auto_nod else None
            result = engine.run_sop(sop, Path(args.output_dir), gesture_overrides=gestures)
    except (httpx.HTTPError, OSError, ValueError) as exc:
        print(f"Error: failed to run SOP against {args.url}: {exc}", file=sys.stderr)
        return 1

    ok, _, msg = verify_audit_chain(result.session_dir / "audit_log.jsonl")
    print(f"Session: {result.session_id} | Status: {result.overall_status} | Audit: {msg}")
    print(f"Bundle:  {result.session_dir}")
    return 0 if ok else 1


def _cmd_verify_audit(args: argparse.Namespace) -> int:
    session_dir = Path(args.session_dir)
    try:
        ok, count, msg = verify_audit_chain(session_dir / "audit_log.jsonl")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error: failed to verify audit log in '{session_dir}': {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"session_dir": str(session_dir), "verified": ok, "entries": count, "message": msg}, indent=2))
    return 0 if ok else 1


def _cmd_ros2_bridge(args: argparse.Namespace) -> int:
    if args.mock:
        from fastapi.testclient import TestClient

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
    from regoggles_copilot.bridges.mcp_server import build_mcp_server

    build_mcp_server().run(transport="stdio")
    return 0


def _add_server_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    subparser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Preferred TCP port; auto-picks next free port if busy (default: {DEFAULT_PORT})",
    )
    subparser.add_argument("--output-dir", default="./sessions", help="Directory for exported session bundles")
    subparser.add_argument("--no-tof", action="store_true", help="Simulate A1011 without MIPI ToF expansion")
    subparser.add_argument("--temp-c", type=float, default=37.5, help="Initial simulated temple temperature (C)")
    subparser.add_argument("--open", action="store_true", help="Automatically open the Live Web Cockpit in browser")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="regoggles-copilot",
        description=(
            "Hands-Free Industrial AI Copilot for Seeed Studio reGoggles (A1011). "
            "Run with no subcommand (or 'start') to launch the Live Web Cockpit."
        ),
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=False)

    p_start = sub.add_parser("start", help="Launch Live Web Cockpit + mock gateway (auto-picks free port)")
    _add_server_args(p_start)
    p_start.set_defaults(func=_cmd_start)

    p_cockpit = sub.add_parser("cockpit", help="Alias for 'start' — launch Live Web Cockpit + mock gateway")
    _add_server_args(p_cockpit)
    p_cockpit.set_defaults(func=_cmd_start)

    p_doc = sub.add_parser("doctor", help="Run one-command environment, SOP, mock gateway, and MCP health check")
    p_doc.add_argument("--url", default=None, help="Optional live regogglesd URL to probe (defaults to REGOGGLES_URL)")
    p_doc.add_argument("--sops-dir", default="", help="Optional SOP directory to validate")
    p_doc.add_argument("--json", action="store_true", help="Output machine-readable JSON report")
    p_doc.set_defaults(func=_cmd_doctor)

    p_new_sop = sub.add_parser("new-sop", help="Generate and schema-validate a plain-English YAML SOP in 1 command")
    p_new_sop.add_argument("--title", default="", help="Plain-English title for the inspection SOP")
    p_new_sop.add_argument(
        "--steps",
        default="",
        help='Comma-separated plain-English steps, e.g. "Inspect forks,Test horn,Check leaks"',
    )
    p_new_sop.add_argument(
        "--output",
        "-o",
        default="",
        help="Output YAML path (defaults to sops/<slug>.yaml)",
    )
    p_new_sop.add_argument(
        "--preset",
        choices=sorted(SOP_PRESETS.keys()),
        default="",
        help="Optional starter preset (loto, cnc, forklift, ppe, maintenance)",
    )
    p_new_sop.add_argument("--environment", default="", help="Optional work environment description")
    p_new_sop.add_argument(
        "--max-tof-distance",
        type=float,
        default=None,
        help="Max ToF distance in meters (defaults to preset value or 1.5)",
    )
    p_new_sop.add_argument("--force", action="store_true", help="Overwrite output file if it already exists")
    p_new_sop.add_argument("--list-presets", action="store_true", help="List available starter presets and exit")
    p_new_sop.set_defaults(func=_cmd_new_sop)

    p_mcp_cfg = sub.add_parser(
        "mcp-config",
        help="Print ready-to-paste MCP server JSON config for Claude Desktop / Cursor / Antigravity",
    )
    p_mcp_cfg.add_argument("--url", default="http://127.0.0.1:8765", help="Live regogglesd gateway URL")
    p_mcp_cfg.add_argument("--mock", action="store_true", help="Use embedded mock gateway (REGOGGLES_MOCK=1)")
    p_mcp_cfg.add_argument("--command", default="regoggles-copilot", help="Executable command name in MCP config")
    p_mcp_cfg.set_defaults(func=_cmd_mcp_config)

    p_voice = sub.add_parser("parse-voice", help="Test offline frontline voice intent parsing (WQ7036AX phrases)")
    p_voice.add_argument("phrase", nargs="*", help='Voice phrase to parse, e.g. "looks good confirm"')
    p_voice.add_argument("--list", action="store_true", help="List supported voice intents and example phrases")
    p_voice.set_defaults(func=_cmd_parse_voice)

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

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args:
        raw_args = ["start"]
    elif any(raw_args[0] == flag or raw_args[0].startswith(f"{flag}=") for flag in _START_FLAG_PREFIXES):
        raw_args = ["start", *raw_args]

    parser = build_parser()
    args = parser.parse_args(raw_args)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
