"""Tests for the Live Web Cockpit UI (/cockpit), /cockpit/api/* endpoints, and live WS events."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from regoggles_copilot import cli as cli_mod
from regoggles_copilot import cockpit as cockpit_mod
from regoggles_copilot.cockpit import create_cockpit_app
from regoggles_copilot.mock_gateway import MockHardwareConfig
from regoggles_copilot.sop_engine import verify_audit_chain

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
    # Simple vs Engineer Mode, shortcuts, unified voice-intent bar, +New SOP modal, audit drawer, MCP modal
    assert 'body class="mode-simple"' in page.text
    assert "setUiMode('engineer')" in page.text
    assert "browserTtsToggle" in page.text
    assert "commandInput" in page.text
    assert "/cockpit/api/voice-intent" in page.text
    assert "/cockpit/api/sop/create" in page.text
    assert "openNewSopBtn" in page.text
    assert "newSopModal" in page.text
    assert "cameraHeading" in page.text
    assert "auditDrawer" in page.text
    assert "mcpModal" in page.text
    assert "runTamperDemo" in page.text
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
    assert any(
        d["filename"] == "electrical_panel_loto.yaml" and d["step_count"] == 4
        for d in state["available_sop_details"]
    )
    assert any(p["key"] == "forklift" for p in state["sop_presets"])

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
    assert sop_run["session_json"]["session_id"] == sop_run["session_id"]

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


def test_interactive_sop_walkthrough_full_pass_and_idempotent_finish(tmp_path: Path) -> None:
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=tmp_path,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    # Start 4-step LOTO walkthrough
    started = tc.post("/cockpit/api/sop/start", json={"sop_name": "electrical_panel_loto.yaml"})
    assert started.status_code == 200
    sdata = started.json()
    sid = sdata["session_id"]
    assert sdata["total_steps"] == 4
    assert sdata["current_step_index"] == 0
    assert sdata["current_step"]["step_id"] == "verify_ppe_and_clear_zone"
    assert sdata["preview_frame"]["jpeg_b64"]

    # Step through all 4 steps with nod
    for expected_idx in range(4):
        step_resp = tc.post("/cockpit/api/sop/step", json={"session_id": sid, "action": "nod"})
        assert step_resp.status_code == 200
        body = step_resp.json()
        assert body["step_index"] == expected_idx
        assert body["outcome"]["status"] == "passed"
        assert body["quality"]["ok"] is True
        assert body["verdict"]["passed"] is True
        assert body["gesture"]["gesture"] == "nod"
        assert len(body["imu_samples"]) >= 50
        assert body["progress"]["completed"] == expected_idx + 1
        assert body["progress"]["total"] == 4
        if expected_idx < 3:
            assert body["can_continue"] is True
            assert body["next_step"]["index"] == expected_idx + 1
        else:
            assert body["all_steps_done"] is True
            assert body["can_continue"] is False
            assert body["next_step"] is None

    # Extra step after completion returns 409
    extra = tc.post("/cockpit/api/sop/step", json={"session_id": sid, "action": "nod"})
    assert extra.status_code == 409

    # Finish exports synchronized bundle + verified SHA-256 chain
    fin = tc.post("/cockpit/api/sop/finish", json={"session_id": sid})
    assert fin.status_code == 200
    fdata = fin.json()
    assert fdata["overall_status"] == "completed"
    assert fdata["audit_verified"] is True
    assert fdata["audit_entries"] >= 6
    assert "# Inspection Report:" in fdata["report_md"]
    assert fdata["session_json"]["metadata"]["mode"] == "interactive_walkthrough"

    session_dir = Path(fdata["session_dir"])
    assert (session_dir / "session.json").is_file()
    assert (session_dir / "report.md").is_file()
    assert (session_dir / "imu" / "track.rgimu").is_file()
    ok, _, _ = verify_audit_chain(session_dir / "audit_log.jsonl")
    assert ok is True

    # Calling finish again is idempotent
    fin_again = tc.post("/cockpit/api/sop/finish", json={"session_id": sid})
    assert fin_again.status_code == 200
    assert fin_again.json()["session_id"] == sid


def test_interactive_sop_hazard_shake_impact_dark_and_errors(tmp_path: Path) -> None:
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=tmp_path,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    # Error cases before any session
    assert tc.post("/cockpit/api/sop/step", json={"action": "nod"}).status_code == 404
    assert tc.post("/cockpit/api/sop/start", json={"sop_name": "does_not_exist.yaml"}).status_code == 404
    assert tc.post("/cockpit/api/sop/start", json={"sop_name": "../pyproject.toml"}).status_code == 404

    # Hazard injection on step 2 of LOTO (tests generic hazard_simulated matching step-specific hazard tags)
    s1 = tc.post("/cockpit/api/sop/start", json={"sop_name": "electrical_panel_loto.yaml"}).json()
    sid1 = s1["session_id"]
    assert tc.post("/cockpit/api/sop/step", json={"session_id": sid1, "action": "invalid"}).status_code == 400
    r1 = tc.post("/cockpit/api/sop/step", json={"session_id": sid1, "action": "nod"}).json()
    assert r1["outcome"]["status"] == "passed"
    r2 = tc.post("/cockpit/api/sop/step", json={"session_id": sid1, "action": "hazard"}).json()
    assert r2["outcome"]["status"] == "hazard_blocked"
    assert r2["halted"] is True
    assert len(r2["outcome"]["hazards"]) >= 1
    assert tc.post("/cockpit/api/sop/step", json={"session_id": sid1, "action": "nod"}).status_code == 409
    f1 = tc.post("/cockpit/api/sop/finish", json={"session_id": sid1}).json()
    assert f1["overall_status"] == "halted_hazard"
    assert f1["audit_verified"] is True

    # Shake + dark frame on 2-step CNC SOP
    s2 = tc.post("/cockpit/api/sop/start", json={"sop_name": "cnc_pre_shift_safety.yaml"}).json()
    sid2 = s2["session_id"]
    sh = tc.post("/cockpit/api/sop/step", json={"session_id": sid2, "action": "shake"}).json()
    assert sh["outcome"]["status"] == "rejected_by_operator"
    dk = tc.post("/cockpit/api/sop/step", json={"session_id": sid2, "action": "dark"}).json()
    assert dk["outcome"]["status"] == "quality_failed"
    assert dk["quality"]["ok"] is False
    f2 = tc.post("/cockpit/api/sop/finish", json={"session_id": sid2}).json()
    assert f2["overall_status"] == "incomplete"
    assert f2["audit_verified"] is True

    # Impact halt
    s3 = tc.post("/cockpit/api/sop/start", json={"sop_name": "cnc_pre_shift_safety.yaml"}).json()
    sid3 = s3["session_id"]
    imp = tc.post("/cockpit/api/sop/step", json={"session_id": sid3, "action": "impact"}).json()
    assert imp["outcome"]["status"] == "impact_alert"
    assert imp["halted"] is True
    f3 = tc.post("/cockpit/api/sop/finish", json={"session_id": sid3}).json()
    assert f3["overall_status"] == "halted_impact"
    assert f3["audit_verified"] is True


def test_latest_session_drawer_tamper_demo_and_session_dir_confinement(tmp_path: Path) -> None:
    sessions_dir = tmp_path / "sessions"
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)

    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=sessions_dir,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    # Before any session exists
    empty = tc.get("/cockpit/api/session/latest").json()
    assert empty["available"] is False
    assert tc.post("/cockpit/api/tamper-demo", json={}).status_code == 404

    # Path traversal / outside sessions_root must return HTTP 400
    assert tc.get("/cockpit/api/session/latest", params={"session_dir": str(outside_dir)}).status_code == 400
    assert tc.post("/cockpit/api/tamper-demo", json={"session_dir": str(outside_dir)}).status_code == 400
    assert tc.post("/cockpit/api/verify-audit", json={"session_dir": str(outside_dir)}).status_code == 400
    assert tc.post("/cockpit/api/verify-audit", json={"session_dir": str(sessions_dir / ".." / "outside")}).status_code == 400

    # Run an SOP
    sop_run = tc.post(
        "/cockpit/api/run-sop",
        json={"sop_name": "cnc_pre_shift_safety.yaml", "simulate_hazard": False},
    ).json()
    audit_file = Path(sop_run["session_dir"]) / "audit_log.jsonl"
    original_bytes = audit_file.read_bytes()

    # Latest session endpoint serves report.md, session.json, and audit preview
    latest = tc.get("/cockpit/api/session/latest").json()
    assert latest["available"] is True
    assert latest["session_id"] == sop_run["session_id"]
    assert latest["audit_verified"] is True
    assert "# Inspection Report:" in latest["report_md"]
    assert latest["session_json"]["session_id"] == sop_run["session_id"]
    assert latest["has_rgimu"] is True
    assert len(latest["audit_preview"]) == sop_run["audit_entries"]

    # Simulate 1-byte tamper check on temp copy
    tamper = tc.post("/cockpit/api/tamper-demo", json={})
    assert tamper.status_code == 200
    tdata = tamper.json()
    assert tdata["original_verified"] is True
    assert tdata["tampered_verified"] is False
    assert "Tampered payload hash mismatch" in tdata["tampered_message"]
    assert tdata["real_session_still_verified"] is True
    assert "Flipped 1 byte" in tdata["tamper_detail"]

    # Prove real audit_log.jsonl on disk was NOT modified by a single byte
    assert audit_file.read_bytes() == original_bytes
    ok, _, _ = verify_audit_chain(audit_file)
    assert ok is True


def test_voice_intent_endpoint_uses_wq7036ax_parser(tmp_path: Path) -> None:
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=tmp_path,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    haz = tc.post("/cockpit/api/voice-intent", json={"text": "Hey reGoggles, yes stop hazard!"}).json()
    assert haz["action"] == "hazard_stop"
    assert haz["args"]["wake_word_stripped"] is True
    assert haz["confidence"] >= 0.85

    neg = tc.post("/cockpit/api/voice-intent", json={"text": "do not confirm"}).json()
    assert neg["action"] == "flag_issue"

    ok = tc.post("/cockpit/api/voice-intent", json={"text": "looks good confirm"}).json()
    assert ok["action"] == "confirm"

    forklift = tc.post("/cockpit/api/voice-intent", json={"text": "start forklift"}).json()
    assert forklift["action"] == "start_sop"
    assert forklift["args"]["sop_key"] == "forklift"

    hot = tc.post("/cockpit/api/voice-intent", json={"text": "how hot"}).json()
    assert hot["action"] == "check_thermal"

    batt = tc.post("/cockpit/api/voice-intent", json={"text": "battery"}).json()
    assert batt["action"] == "check_battery"

    hlp = tc.post("/cockpit/api/voice-intent", json={"text": "help"}).json()
    assert hlp["action"] == "help"
    assert len(hlp["supported_commands"]) >= 5


def test_sop_create_and_presets_endpoints(tmp_path: Path) -> None:
    sops_dir = tmp_path / "sops"
    sessions_dir = tmp_path / "sessions"
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=sessions_dir,
        sops_dir=sops_dir,
    )
    tc = TestClient(app)

    presets = tc.get("/cockpit/api/sop/presets")
    assert presets.status_code == 200
    keys = {p["key"] for p in presets.json()["presets"]}
    assert {"loto", "cnc", "forklift", "ppe", "maintenance"}.issubset(keys)

    # Validation errors
    assert tc.post("/cockpit/api/sop/create", json={"title": "", "steps": ""}).status_code == 400
    assert (
        tc.post(
            "/cockpit/api/sop/create",
            json={"title": "Bad Path", "steps": "Step 1", "filename": "../escape.yaml"},
        ).status_code
        == 400
    )

    # Create custom plain-English SOP (newline + comma separated)
    created = tc.post(
        "/cockpit/api/sop/create",
        json={
            "title": "Hydraulic Press Pre-Shift",
            "steps": "Check light curtain\nInspect hydraulic hoses, Verify E-stop clear",
            "max_tof_distance_m": 1.6,
        },
    )
    assert created.status_code == 200
    cdata = created.json()
    assert cdata["filename"] == "hydraulic_press_pre_shift.yaml"
    assert cdata["step_count"] == 3
    assert (sops_dir / cdata["filename"]).is_file()

    # Newly created SOP immediately appears in state and runs cleanly step-by-step
    state = tc.get("/cockpit/api/state").json()
    assert cdata["filename"] in state["available_sops"]

    started = tc.post("/cockpit/api/sop/start", json={"sop_name": cdata["filename"]})
    assert started.status_code == 200
    sid = started.json()["session_id"]
    for _ in range(3):
        st = tc.post("/cockpit/api/sop/step", json={"session_id": sid, "action": "nod"})
        assert st.status_code == 200
        assert st.json()["outcome"]["status"] == "passed"
    fin = tc.post("/cockpit/api/sop/finish", json={"session_id": sid}).json()
    assert fin["overall_status"] == "completed"
    assert fin["audit_verified"] is True

    # Preset-based creation
    p_created = tc.post("/cockpit/api/sop/create", json={"preset": "forklift"})
    assert p_created.status_code == 200
    assert p_created.json()["step_count"] == 3
    assert "max_tof_distance_m: 1.8" in p_created.json()["yaml"]


def test_mcp_config_aligned_with_cli_and_run_cli_delegates(tmp_path: Path, monkeypatch: Any) -> None:
    app = create_cockpit_app(
        config=MockHardwareConfig(),
        output_dir=tmp_path,
        sops_dir=REPO_ROOT / "sops",
    )
    tc = TestClient(app)

    resp = tc.get("/cockpit/api/mcp-config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["mock_config"] == cli_mod.build_mcp_config(url=data["live_url"], mock=True)
    assert data["live_config"] == cli_mod.build_mcp_config(url=data["live_url"], mock=False)
    assert data["mock_config"]["mcpServers"]["regoggles-copilot"]["command"] == "regoggles-copilot"
    assert data["mock_config"]["mcpServers"]["regoggles-copilot"]["args"] == ["mcp-server"]

    captured: dict[str, Any] = {}

    def _fake_cmd_start(args: Any) -> int:
        captured["host"] = args.host
        captured["port"] = args.port
        captured["open"] = args.open
        return 0

    monkeypatch.setattr(cli_mod, "_cmd_start", _fake_cmd_start)
    cockpit_mod.run_cli(["--host", "127.0.0.1", "--port", "9010", "--open"])
    assert captured == {"host": "127.0.0.1", "port": 9010, "open": True}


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
