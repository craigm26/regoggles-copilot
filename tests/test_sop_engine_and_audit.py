"""Tests for YAML SOP execution, NPU quality gate, thermal governor, and SHA-256 audit chains."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.safety_npu import evaluate_frame_quality
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.sop_engine import SopCopilotEngine, load_sop, verify_audit_chain

REPO_ROOT = Path(__file__).resolve().parents[1]
LOTO_SOP = REPO_ROOT / "sops" / "electrical_panel_loto.yaml"


def _client_with_cfg(cfg: MockHardwareConfig | None = None) -> ReGogglesClient:
    app = create_mock_app(cfg or MockHardwareConfig())
    return ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))


def test_full_loto_sop_happy_path_and_tamper_detection(tmp_path: Path) -> None:
    client = _client_with_cfg()
    sop = load_sop(LOTO_SOP)
    engine = SopCopilotEngine(client)

    result = engine.run_sop(
        sop=sop,
        output_dir=tmp_path,
        gesture_overrides={s.id: "nod" for s in sop.steps},
    )

    assert result.overall_status == "completed"
    assert len(result.step_outcomes) == 4
    assert all(o.status == "passed" for o in result.step_outcomes)

    # Verify synchronized reGoggles session files exist
    assert (result.session_dir / "session.json").exists()
    assert (result.session_dir / "imu" / "track.rgimu").exists()
    assert (result.session_dir / "report.md").exists()
    assert (result.session_dir / "frames" / "frame_00001.jpg").exists()

    audit_path = result.session_dir / "audit_log.jsonl"
    ok, count, _ = verify_audit_chain(audit_path)
    assert ok is True
    assert count == result.audit_entries

    # Tamper with one line and verify offline detector catches it
    lines = audit_path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[1])
    tampered["payload"]["status"] = "tampered_value"
    lines[1] = json.dumps(tampered, sort_keys=True)
    audit_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    ok_after, _, msg = verify_audit_chain(audit_path)
    assert ok_after is False
    assert "mismatch" in msg.lower()


def test_hazard_halts_sop_immediately(tmp_path: Path) -> None:
    client = _client_with_cfg()
    sop = load_sop(LOTO_SOP)
    result = SopCopilotEngine(client).run_sop(
        sop=sop,
        output_dir=tmp_path,
        scene_overrides={sop.steps[0].id: "hazard_live_bus"},
        gesture_overrides={s.id: "nod" for s in sop.steps},
    )
    assert result.overall_status == "halted_hazard"
    assert len(result.step_outcomes) == 1
    assert result.step_outcomes[0].status == "hazard_blocked"
    assert "exposed_live_bus" in (result.step_outcomes[0].visual.hazards_detected if result.step_outcomes[0].visual else [])


def test_head_shake_rejects_step_and_impact_halts(tmp_path: Path) -> None:
    sop = load_sop(LOTO_SOP)

    # Operator shakes head on step 2
    res_shake = SopCopilotEngine(_client_with_cfg()).run_sop(
        sop=sop,
        output_dir=tmp_path / "shake",
        gesture_overrides={
            sop.steps[0].id: "nod",
            sop.steps[1].id: "shake",
            sop.steps[2].id: "nod",
            sop.steps[3].id: "nod",
        },
    )
    assert res_shake.overall_status == "incomplete"
    assert res_shake.step_outcomes[1].status == "rejected_by_operator"

    # Sudden head impact on step 1
    res_impact = SopCopilotEngine(_client_with_cfg()).run_sop(
        sop=sop,
        output_dir=tmp_path / "impact",
        gesture_overrides={sop.steps[0].id: "impact"},
    )
    assert res_impact.overall_status == "halted_impact"
    assert len(res_impact.step_outcomes) == 1
    assert res_impact.step_outcomes[0].status == "impact_alert"


def test_thermal_governor_steps_down_profile_and_dark_frame_rejected(tmp_path: Path) -> None:
    hot_client = _client_with_cfg(MockHardwareConfig(initial_temp_c=47.2, has_tof_expansion=False))
    sop = load_sop(REPO_ROOT / "sops" / "cnc_pre_shift_safety.yaml")
    result = SopCopilotEngine(hot_client).run_sop(
        sop=sop,
        output_dir=tmp_path,
        gesture_overrides={s.id: "nod" for s in sop.steps},
    )
    assert result.overall_status == "completed"
    assert hot_client.get_health().stream_profile == "keyframe_only"
    assert all(o.tof_distance_m is None for o in result.step_outcomes)

    dark_frame = hot_client.snapshot(scene_hint="cnc_guarding", dark_mode=True)
    quality = evaluate_frame_quality(dark_frame)
    assert quality.ok is False
    assert any("underexposed" in r.lower() for r in quality.reasons)
