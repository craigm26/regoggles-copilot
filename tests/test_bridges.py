"""Tests for MCP server tools, ROS 2 message bridge, and CLI entry points."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from regoggles_copilot import cli
from regoggles_copilot.bridges.mcp_server import build_mcp_server
from regoggles_copilot.bridges.ros2_bridge import TOPICS, ReGogglesRos2Bridge
from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.sdk import ReGogglesClient

REPO_ROOT = Path(__file__).resolve().parents[1]
CNC_SOP = REPO_ROOT / "sops" / "cnc_pre_shift_safety.yaml"


def _make_mock_client(has_tof: bool = True) -> ReGogglesClient:
    app = create_mock_app(MockHardwareConfig(has_tof_expansion=has_tof))
    return ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))


def _unwrap_mcp_result(res: object) -> dict[str, object]:
    """Support both FastMCP tuple (content_blocks, structured_dict) and list[TextContent] returns."""
    if isinstance(res, tuple):
        if len(res) >= 2 and isinstance(res[1], dict):
            return res[1]
        blocks = res[0]
    else:
        blocks = res
    assert isinstance(blocks, list) and blocks
    return json.loads(blocks[0].text)


def test_mcp_server_tools_end_to_end(tmp_path: Path) -> None:
    mcp = build_mcp_server(client=_make_mock_client())

    async def _exercise() -> None:
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        assert {
            "get_device_manifest",
            "get_device_health",
            "capture_egocentric_frame",
            "detect_operator_gesture",
            "speak_to_operator",
            "run_sop_inspection",
            "verify_audit_bundle",
        }.issubset(names)

        payload = _unwrap_mcp_result(await mcp.call_tool("get_device_manifest", {}))
        assert payload["device_model"] == "reGoggles A1011"

        gest_payload = _unwrap_mcp_result(await mcp.call_tool("detect_operator_gesture", {"gesture_hint": "nod"}))
        assert gest_payload["gesture"] == "nod"

        sop_payload = _unwrap_mcp_result(
            await mcp.call_tool(
                "run_sop_inspection",
                {"sop_path": str(CNC_SOP), "output_dir": str(tmp_path), "confirm_all_nod": True},
            )
        )
        assert sop_payload["overall_status"] == "completed"
        assert sop_payload["audit_verified"] is True

        ver_payload = _unwrap_mcp_result(
            await mcp.call_tool("verify_audit_bundle", {"session_dir": str(sop_payload["session_dir"])})
        )
        assert ver_payload["audit_verified"] is True
        assert ver_payload["has_session_json"] is True
        assert ver_payload["has_rgimu"] is True

    asyncio.run(_exercise())


def test_ros2_bridge_serialization_with_and_without_tof() -> None:
    bridge = ReGogglesRos2Bridge(_make_mock_client(has_tof=True))
    bridge.poll_once(include_image=True, scene_hint="cnc_guarding")
    bridge.publish_alert("warning", "Temple warm", {"temp_c": 45.0})

    topics = [t for t, _ in bridge.stats.emitted]
    assert topics == [TOPICS["imu"], TOPICS["tof"], TOPICS["image"], TOPICS["alert"]]

    imu_msg = bridge.stats.emitted[0][1]
    assert imu_msg["header"]["frame_id"] == "regoggles_imu_link"
    assert "linear_acceleration" in imu_msg

    tof_msg = bridge.stats.emitted[1][1]
    assert tof_msg["radiation_type"] == 1
    assert tof_msg["range"] > 0.0

    bridge_no_tof = ReGogglesRos2Bridge(_make_mock_client(has_tof=False))
    bridge_no_tof.poll_once(include_image=False)
    assert [t for t, _ in bridge_no_tof.stats.emitted] == [TOPICS["imu"]]


def test_cli_demo_and_ros2_dry_run(tmp_path: Path, capsys: object) -> None:
    rc_demo = cli.main(["demo", "--output-dir", str(tmp_path)])
    assert rc_demo == 0

    session_dirs = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert len(session_dirs) == 1

    rc_ver = cli.main(["verify-audit", "--session-dir", str(session_dirs[0])])
    assert rc_ver == 0

    rc_ros = cli.main(["ros2-bridge", "--mock", "--dry-run", "--ticks", "1"])
    assert rc_ros == 0
