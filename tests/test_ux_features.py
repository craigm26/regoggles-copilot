"""Comprehensive tests for offline voice intents, YAML SOP builder, forklift SOP, and CLI UX."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from regoggles_copilot import cli
from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.sdk import ReGogglesClient
from regoggles_copilot.sop_builder import (
    SOP_PRESETS,
    build_sop_dict,
    create_sop_file,
    list_presets,
    render_sop_yaml,
    validate_sop_yaml,
)
from regoggles_copilot.sop_engine import SopCopilotEngine, load_sop, verify_audit_chain
from regoggles_copilot.voice_intents import (
    VoiceIntent,
    VoiceIntentParser,
    parse_voice_intent,
    supported_voice_commands,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FORKLIFT_SOP = REPO_ROOT / "sops" / "warehouse_forklift_walkaround.yaml"


# ---------------------------------------------------------------------------
# 1. Offline Voice Intent Parser (Wuqi-Micro WQ7036AX frontline phrases)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("phrase", "expected_action", "expected_arg_subset"),
    [
        ("confirm", "confirm", {"gesture_equivalent": "nod"}),
        ("looks good", "confirm", {"gesture_equivalent": "nod"}),
        ("looks good confirm", "confirm", {"gesture_equivalent": "nod"}),
        ("nod", "confirm", {"gesture_equivalent": "nod"}),
        ("repeat that", "repeat", {}),
        ("flag issue", "flag_issue", {"gesture_equivalent": "shake"}),
        ("stop hazard", "hazard_stop", {"severity": "critical"}),
        ("how hot", "check_thermal", {"metric": "temp_c"}),
        ("battery", "check_battery", {"metric": "battery_pct"}),
        ("status", "device_status", {"channel": "sysd.health"}),
        ("take photo", "capture_photo", {"channel": "camerad.snapshot"}),
        ("start loto", "start_sop", {"sop_key": "loto", "sop_file": "sops/electrical_panel_loto.yaml"}),
        ("start cnc", "start_sop", {"sop_key": "cnc", "sop_file": "sops/cnc_pre_shift_safety.yaml"}),
        (
            "start forklift",
            "start_sop",
            {"sop_key": "forklift", "sop_file": "sops/warehouse_forklift_walkaround.yaml"},
        ),
        ("help", "help", {}),
    ],
)
def test_voice_intent_canonical_frontline_phrases(
    phrase: str,
    expected_action: str,
    expected_arg_subset: dict[str, Any],
) -> None:
    intent = parse_voice_intent(phrase)
    assert isinstance(intent, VoiceIntent)
    assert intent.action == expected_action
    assert intent.confidence >= 0.85
    assert intent.normalized_text == phrase
    for key, val in expected_arg_subset.items():
        assert intent.args.get(key) == val


def test_voice_intent_wake_word_safety_priority_and_negation() -> None:
    # Wake word stripped cleanly with noisy punctuation
    woken = parse_voice_intent("Hey reGoggles, looks good, confirm!")
    assert woken.action == "confirm"
    assert woken.normalized_text == "looks good confirm"
    assert woken.args.get("wake_word_stripped") is True
    assert woken.confidence >= 0.90

    # Safety-critical hazard ALWAYS beats confirmation words
    conflict = parse_voice_intent("looks good wait stop hazard live wire")
    assert conflict.action == "hazard_stop"
    assert conflict.args.get("severity") == "critical"

    # Negated confirmations must flag an issue, never confirm
    for phrase in ("not good", "don't confirm", "do not confirm", "no good"):
        neg = parse_voice_intent(phrase)
        assert neg.action == "flag_issue", f"Expected flag_issue for {phrase!r}, got {neg.action!r}"

    # Word-boundary guard prevents false triggers on substrings
    assert parse_voice_intent("check node wiring").action == "unknown"
    assert parse_voice_intent("attempt alignment").action == "unknown"

    # Empty / nonsense utterances produce unknown with 0.0 confidence
    empty = VoiceIntentParser().parse("   ")
    assert empty.action == "unknown"
    assert empty.confidence == 0.0
    assert empty.to_dict()["action"] == "unknown"

    cmds = supported_voice_commands()
    actions = {c["action"] for c in cmds}
    assert {"confirm", "repeat", "flag_issue", "hazard_stop", "start_sop", "help"}.issubset(actions)


# ---------------------------------------------------------------------------
# 2. Plain-English YAML SOP Builder + load_sop() round-trip
# ---------------------------------------------------------------------------


def test_sop_builder_custom_steps_roundtrip_and_engine_execution(tmp_path: Path) -> None:
    out_file = tmp_path / "custom_welding.yaml"
    dest, spec = create_sop_file(
        output_path=out_file,
        title="Welding Bay Pre-Shift Check",
        steps="Check fume extractor airflow, Inspect welding helmet lens, Verify fire extinguisher gauge",
    )
    assert dest == out_file
    assert dest.exists()
    assert spec.id == "welding_bay_pre_shift_check_v1"
    assert len(spec.steps) == 3

    # Verify generated SOP executes cleanly end-to-end with OfflineRuleVLMVerifier
    app = create_mock_app(MockHardwareConfig())
    client = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))
    result = SopCopilotEngine(client).run_sop(
        sop=spec,
        output_dir=tmp_path / "sessions",
        gesture_overrides={s.id: "nod" for s in spec.steps},
    )
    assert result.overall_status == "completed"
    assert all(o.status == "passed" for o in result.step_outcomes)
    ok, count, _ = verify_audit_chain(result.session_dir / "audit_log.jsonl")
    assert ok is True
    assert count >= 5


def test_sop_builder_presets_dedup_overwrite_and_errors(tmp_path: Path) -> None:
    presets = list_presets()
    assert {p["key"] for p in presets} == set(SOP_PRESETS.keys())

    # Preset-only build preserves preset max_tof_distance_m (forklift = 1.8)
    preset_file = tmp_path / "preset_forklift.yaml"
    _, spec = create_sop_file(output_path=preset_file, preset="forklift")
    assert len(spec.steps) == 3
    assert all(s.max_tof_distance_m == 1.8 for s in spec.steps)

    # Explicit max_tof_distance_m overrides preset default
    custom_tof_file = tmp_path / "preset_forklift_custom_tof.yaml"
    _, spec_custom_tof = create_sop_file(output_path=custom_tof_file, preset="forklift", max_tof_distance_m=2.4)
    assert all(s.max_tof_distance_m == 2.4 for s in spec_custom_tof.steps)

    # Duplicate step titles get unique IDs & visual targets
    dup_dict = build_sop_dict(title="Dup Test", steps=["Inspect hose", "Inspect hose"])
    yaml_text = render_sop_yaml(dup_dict)
    dup_spec = validate_sop_yaml(yaml_text)
    assert dup_spec.steps[0].id != dup_spec.steps[1].id
    assert dup_spec.steps[0].visual_check.target != dup_spec.steps[1].visual_check.target

    # Refuses overwrite unless overwrite=True
    with pytest.raises(FileExistsError):
        create_sop_file(output_path=preset_file, preset="cnc", overwrite=False)
    _, replaced = create_sop_file(output_path=preset_file, preset="cnc", overwrite=True)
    assert "CNC" in replaced.title

    # Validation errors
    with pytest.raises(ValueError):
        build_sop_dict(title="", steps="Step 1")
    with pytest.raises(ValueError):
        build_sop_dict(title="No Steps", steps="   ,  ")
    with pytest.raises(ValueError):
        build_sop_dict(preset="nonexistent_preset")


# ---------------------------------------------------------------------------
# 3. Third Industrial SOP: sops/warehouse_forklift_walkaround.yaml
# ---------------------------------------------------------------------------


def test_warehouse_forklift_walkaround_sop_happy_and_hazard(tmp_path: Path) -> None:
    assert FORKLIFT_SOP.exists()
    sop = load_sop(FORKLIFT_SOP)
    assert sop.id == "warehouse_forklift_walkaround_v1"
    assert len(sop.steps) == 3

    # Happy path passes OfflineRuleVLMVerifier (frame.scene_hint == check.target)
    app = create_mock_app(MockHardwareConfig())
    client = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app))
    res = SopCopilotEngine(client).run_sop(
        sop=sop,
        output_dir=tmp_path / "happy",
        gesture_overrides={s.id: "nod" for s in sop.steps},
    )
    assert res.overall_status == "completed"
    assert len(res.step_outcomes) == 3
    assert all(o.status == "passed" for o in res.step_outcomes)
    ok, _, _ = verify_audit_chain(res.session_dir / "audit_log.jsonl")
    assert ok is True

    # Hazard injection on step 3 halts immediately
    app_hz = create_mock_app(MockHardwareConfig())
    client_hz = ReGogglesClient(base_url="http://mock.regoggles", client=TestClient(app_hz))
    res_hz = SopCopilotEngine(client_hz).run_sop(
        sop=sop,
        output_dir=tmp_path / "hazard",
        scene_overrides={sop.steps[2].id: "hazard_hydraulic_leak"},
        gesture_overrides={s.id: "nod" for s in sop.steps},
    )
    assert res_hz.overall_status == "halted_hazard"
    assert res_hz.step_outcomes[-1].status == "hazard_blocked"
    assert "hydraulic_leak" in (res_hz.step_outcomes[-1].visual.hazards_detected if res_hz.step_outcomes[-1].visual else [])


# ---------------------------------------------------------------------------
# 4. Ultra-Easy CLI UX (start/bare, doctor, new-sop, mcp-config, parse-voice)
# ---------------------------------------------------------------------------


def test_find_free_port_skips_occupied_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = int(blocker.getsockname()[1])

        chosen = cli.find_free_port(host="127.0.0.1", start_port=busy_port, max_attempts=20)
        assert chosen != busy_port
        assert chosen > busy_port


def test_cli_bare_and_start_with_banner_and_open_flag(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    uvicorn_calls: list[dict[str, Any]] = []
    browser_urls: list[str] = []

    class _FakeUvicorn:
        @staticmethod
        def run(app: Any, host: str, port: int) -> None:
            uvicorn_calls.append({"app": app, "host": host, "port": port})

    monkeypatch.setitem(sys.modules, "uvicorn", _FakeUvicorn)
    monkeypatch.setattr(cli, "find_free_port", lambda host="127.0.0.1", start_port=8765, max_attempts=50: 8766)
    monkeypatch.setattr(cli, "_launch_browser_delayed", lambda url, delay_s=0.6: browser_urls.append(url))

    # Bare invocation (no subcommand) launches start
    rc_bare = cli.main([])
    assert rc_bare == 0
    out_bare = capsys.readouterr().out
    assert "http://127.0.0.1:8766/cockpit" in out_bare
    assert "[Space] Capture" in out_bare
    assert "[G] 60s Showcase" in out_bare
    assert "auto-selected 8766" in out_bare
    assert len(uvicorn_calls) == 1
    assert browser_urls == []

    # Explicit start with --open launches browser
    rc_open = cli.main(["start", "--open", "--output-dir", str(tmp_path)])
    assert rc_open == 0
    _ = capsys.readouterr().out
    assert browser_urls == ["http://127.0.0.1:8766/cockpit"]

    # Root shorthand `--open` also routes to start
    rc_shorthand = cli.main(["--open"])
    assert rc_shorthand == 0
    _ = capsys.readouterr().out
    assert len(browser_urls) == 2


def test_cli_doctor_human_json_and_failure_case(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("REGOGGLES_URL", raising=False)

    rc = cli.main(["doctor"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "[PASS]" in out
    assert "[WARN]" in out
    assert "warehouse_forklift_walkaround_v1" in out
    assert "READY" in out

    rc_json = cli.main(["doctor", "--json"])
    assert rc_json == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ready"] is True
    names = {c["name"] for c in report["checks"]}
    assert {"Python", "Dependencies", "SOP Library", "Mock Gateway", "Live A1011", "MCP Server"} == names

    # Broken SOP YAML triggers FAIL and exit code 1
    bad_dir = tmp_path / "bad_sops"
    bad_dir.mkdir()
    (bad_dir / "broken.yaml").write_text("id: broken\ntitle: Broken\nsteps: []\n", encoding="utf-8")
    rc_fail = cli.main(["doctor", "--sops-dir", str(bad_dir), "--json"])
    assert rc_fail == 1
    fail_report = json.loads(capsys.readouterr().out)
    assert fail_report["ready"] is False
    sop_row = next(c for c in fail_report["checks"] if c["name"] == "SOP Library")
    assert sop_row["status"] == "FAIL"


def test_cli_new_sop_mcp_config_parse_voice_and_forklift_demo(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # new-sop --list-presets
    assert cli.main(["new-sop", "--list-presets"]) == 0
    presets_payload = json.loads(capsys.readouterr().out)
    assert len(presets_payload["presets"]) >= 3

    # new-sop custom
    out_yaml = tmp_path / "pump_check.yaml"
    rc_new = cli.main(
        [
            "new-sop",
            "--title",
            "Hydraulic Pump Check",
            "--steps",
            "Check oil sight glass,Verify hose clamps,Test pressure relief",
            "--output",
            str(out_yaml),
        ]
    )
    assert rc_new == 0
    out_text = capsys.readouterr().out
    assert "Created & validated SOP" in out_text
    assert out_yaml.exists()
    assert len(load_sop(out_yaml).steps) == 3

    # Refuses overwrite without --force, succeeds with --force and preserves forklift preset ToF (1.8)
    assert cli.main(["new-sop", "--preset", "forklift", "--output", str(out_yaml)]) == 1
    assert "Error:" in capsys.readouterr().err
    assert cli.main(["new-sop", "--preset", "forklift", "--output", str(out_yaml), "--force"]) == 0
    _ = capsys.readouterr()
    assert all(s.max_tof_distance_m == 1.8 for s in load_sop(out_yaml).steps)

    # mcp-config default, custom --url, and --mock
    assert cli.main(["mcp-config"]) == 0
    cfg_default = json.loads(capsys.readouterr().out)
    assert cfg_default["mcpServers"]["regoggles-copilot"]["env"] == {"REGOGGLES_URL": "http://127.0.0.1:8765"}

    assert cli.main(["mcp-config", "--url", "http://192.168.1.55:8765"]) == 0
    cfg_url = json.loads(capsys.readouterr().out)
    assert cfg_url["mcpServers"]["regoggles-copilot"]["env"] == {"REGOGGLES_URL": "http://192.168.1.55:8765"}

    assert cli.main(["mcp-config", "--mock"]) == 0
    cfg_mock = json.loads(capsys.readouterr().out)
    assert cfg_mock["mcpServers"]["regoggles-copilot"]["env"] == {"REGOGGLES_MOCK": "1"}

    # parse-voice single quoted string, multi-word unquoted, --list, and empty error
    assert cli.main(["parse-voice", "looks good confirm"]) == 0
    pv1 = json.loads(capsys.readouterr().out)
    assert pv1["action"] == "confirm"
    assert pv1["confidence"] >= 0.9

    assert cli.main(["parse-voice", "start", "forklift"]) == 0
    pv2 = json.loads(capsys.readouterr().out)
    assert pv2["action"] == "start_sop"
    assert pv2["args"]["sop_key"] == "forklift"

    assert cli.main(["parse-voice", "--list"]) == 0
    pv_list = json.loads(capsys.readouterr().out)
    assert len(pv_list["commands"]) >= 8

    assert cli.main(["parse-voice"]) == 2
    _ = capsys.readouterr()

    # demo against new forklift SOP
    rc_demo = cli.main(["demo", "--sop", str(FORKLIFT_SOP), "--output-dir", str(tmp_path / "demo_out")])
    assert rc_demo == 0
    demo_summary = json.loads(capsys.readouterr().out)
    assert demo_summary["sop_id"] == "warehouse_forklift_walkaround_v1"
    assert demo_summary["overall_status"] == "completed"
    assert demo_summary["audit_verified"] is True

    # Friendly errors (no tracebacks) for missing SOP / corrupted audit log
    assert cli.main(["demo", "--sop", str(tmp_path / "does_not_exist.yaml")]) == 1
    assert "Error: SOP file not found" in capsys.readouterr().err

    assert cli.main(["run-sop", "--sop", str(tmp_path / "does_not_exist.yaml")]) == 1
    assert "Error: SOP file not found" in capsys.readouterr().err

    bad_audit_dir = tmp_path / "bad_audit"
    bad_audit_dir.mkdir()
    (bad_audit_dir / "audit_log.jsonl").write_text("{not valid json\n", encoding="utf-8")
    assert cli.main(["verify-audit", "--session-dir", str(bad_audit_dir)]) == 1
    assert "Error:" in capsys.readouterr().err
