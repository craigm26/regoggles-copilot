"""Tests for the mock regogglesd gateway (HTTP /v1/call, manifest, WebSocket /v1/events) and typed SDK."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from regoggles_copilot.mock_gateway import MockHardwareConfig, create_mock_app
from regoggles_copilot.sdk import ReGogglesClient, ReGogglesError


def _make_client(config: MockHardwareConfig | None = None) -> tuple[TestClient, ReGogglesClient]:
    app = create_mock_app(config or MockHardwareConfig())
    tc = TestClient(app)
    return tc, ReGogglesClient(base_url="http://mock.regoggles", client=tc)


def test_manifest_and_expansion_discovery() -> None:
    _, client_with_tof = _make_client(MockHardwareConfig(has_tof_expansion=True))
    manifest = client_with_tof.get_manifest()
    assert manifest.device_model == "reGoggles A1011"
    assert manifest.simulated is True
    assert client_with_tof.has_object("tofd") is True
    assert client_with_tof.read_tof_distance() == pytest.approx(0.85)

    _, client_no_tof = _make_client(MockHardwareConfig(has_tof_expansion=False))
    assert client_no_tof.has_object("tofd") is False
    assert client_no_tof.read_tof_distance() is None


def test_camera_audio_led_and_error_handling() -> None:
    _, client = _make_client()
    frame = client.snapshot(scene_hint="disconnect_switch")
    assert frame.frame_id == "frame_00001"
    assert frame.width == 640
    assert len(frame.jpeg_b64) > 200

    assert client.set_camera_profile("720p_eis") == "720p_eis"
    client.play_tts("Check main disconnect lever.")
    client.play_tone("confirm")
    client.set_led("green", "solid")

    history = client.audio_history()
    assert len(history) == 2
    assert history[0]["kind"] == "tts"
    assert history[1]["tone"] == "confirm"

    with pytest.raises(ReGogglesError):
        client.set_camera_profile("8k_raw_invalid")


def test_websocket_event_stream() -> None:
    tc, client = _make_client()
    with tc.websocket_connect("/v1/events") as ws:
        hello = ws.receive_json()
        assert hello["event"] == "gateway.connected"
        client.set_led("amber", "blink")
        evt = ws.receive_json()
        assert evt["event"] == "iod.led"
        assert evt["payload"]["color"] == "amber"
