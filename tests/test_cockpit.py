"""Tests for the Live Web Cockpit UI (/cockpit), /cockpit/api/* endpoints, and live WS events."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from regoggles_copilot.cockpit import create_cockpit_app
from regoggles_copilot.mock_gateway import MockHardwareConfig

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_cockpit_html_served_offline_zero_cdn(tmp_path: Path) -> None:
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=tmp_path,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    root = tc.get("/", follow_redirects=False)
    assert root.status_code in (302, 307)
    assert root.headers["location"] == "/cockpit"

    page = tc.get("/cockpit")
    assert page.status_code == 200
    assert "reGoggles Copilot" in page.text
    assert "imuCanvas" in page.text
    assert "runGuidedShowcase" in page.text
    # Ensure zero external CDN script/stylesheet dependencies
    assert "https://" not in page.text
    assert "http://" not in page.text


def test_cockpit_capture_imu_thermal_and_sop_lifecycle(tmp_path: Path) -> None:
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=tmp_path,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    state = tc.get("/cockpit/api/state").json()
    assert state["manifest"]["device_model"] == "reGoggles A1011"
    assert "electrical_panel_loto.yaml" in state["available_sops"]

    # Nominal capture
    cap_ok = tc.post("/cockpit/api/capture", json={"scene_hint": "ppe_and_zone", "dark_mode": False}).json()
    assert cap_ok["quality"]["ok"] is True
    assert cap_ok["verdict"]["passed"] is True

    # Low-light NPU rejection
    cap_dark = tc.post("/cockpit/api/capture", json={"scene_hint": "cnc_guarding", "dark_mode": True}).json()
    assert cap_dark["quality"]["ok"] is False
    assert cap_dark["verdict"] is None

    # Hazard capture
    cap_haz = tc.post("/cockpit/api/capture", json={"scene_hint": "hazard_live_bus", "dark_mode": False}).json()
    assert cap_haz["quality"]["ok"] is True
    assert "exposed_live_bus" in cap_haz["verdict"]["hazards_detected"]

    # IMU gestures
    imu_nod = tc.post("/cockpit/api/imu", json={"gesture_hint": "nod"}).json()
    assert imu_nod["detection"]["gesture"] == "nod"
    assert len(imu_nod["samples"]) >= 50

    imu_impact = tc.post("/cockpit/api/imu", json={"gesture_hint": "impact"}).json()
    assert imu_impact["detection"]["gesture"] == "impact"

    # Thermal governor step-down & recovery
    hot = tc.post("/cockpit/api/thermal", json={"temp_c": 47.5}).json()
    assert hot["thermal"]["thermal_state"] == "throttled"
    assert hot["health"]["stream_profile"] == "keyframe_only"

    cool = tc.post("/cockpit/api/thermal", json={"temp_c": 37.5}).json()
    assert cool["thermal"]["thermal_state"] == "nominal"
    assert cool["health"]["stream_profile"] == "1080p_eis"

    # Full SOP + audit verification
    sop_run = tc.post(
        "/cockpit/api/run-sop",
        json={"sop_name": "electrical_panel_loto.yaml", "simulate_hazard": False},
    ).json()
    assert sop_run["overall_status"] == "completed"
    assert sop_run["audit_verified"] is True
    assert len(sop_run["steps"]) == 4

    verify = tc.post("/cockpit/api/verify-audit", json={"session_dir": sop_run["session_dir"]}).json()
    assert verify["verified"] is True
    assert verify["has_session_json"] is True
    assert verify["has_rgimu"] is True

    # SOP with hazard halt
    sop_haz = tc.post(
        "/cockpit/api/run-sop",
        json={"sop_name": "electrical_panel_loto.yaml", "simulate_hazard": True},
    ).json()
    assert sop_haz["overall_status"] == "halted_hazard"
    assert len(sop_haz["steps"]) == 1


def test_cockpit_streams_events_over_websocket(tmp_path: Path) -> None:
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=tmp_path,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    with tc.websocket_connect("/v1/events") as ws:
        hello = ws.receive_json()
        assert hello["event"] == "gateway.connected"

        resp = tc.post("/cockpit/api/imu", json={"gesture_hint": "nod"})
        assert resp.status_code == 200

        seen = set()
        for _ in range(4):
            evt = ws.receive_json()
            seen.add(evt["event"])
        assert "copilot.imu_gesture" in seen
        assert "audiod.tts" in seen
