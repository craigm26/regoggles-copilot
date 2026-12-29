"""Tests for deterministic 6-axis IMU gesture classification and .rgimu track serialization."""

from __future__ import annotations

from pathlib import Path

from regoggles_copilot.imu_gestures import ImuGestureClassifier
from regoggles_copilot.mock_gateway import generate_imu_waveform
from regoggles_copilot.protocol import read_rgimu, write_rgimu


def test_classify_nod_shake_impact_and_idle() -> None:
    clf = ImuGestureClassifier()

    nod = clf.classify(generate_imu_waveform("nod"))
    assert nod.gesture == "nod"
    assert nod.confidence >= 0.75
    assert nod.sign_changes >= 2

    shake = clf.classify(generate_imu_waveform("shake"))
    assert shake.gesture == "shake"
    assert shake.confidence >= 0.75
    assert shake.sign_changes >= 2

    impact = clf.classify(generate_imu_waveform("impact"))
    assert impact.gesture == "impact"
    assert impact.peak_accel_mps2 >= 24.0

    idle = clf.classify(generate_imu_waveform("idle"))
    assert idle.gesture == "idle"


def test_short_window_returns_idle() -> None:
    clf = ImuGestureClassifier()
    det = clf.classify(generate_imu_waveform("nod")[:3])
    assert det.gesture == "idle"
    assert det.confidence == 0.0


def test_rgimu_roundtrip(tmp_path: Path) -> None:
    samples = generate_imu_waveform("nod", sample_rate_hz=25.0, duration_s=0.8)
    out = tmp_path / "imu" / "track.rgimu"
    write_rgimu(out, samples)
    loaded = read_rgimu(out)
    assert len(loaded) == len(samples)
    assert loaded[0] == samples[0]
    assert loaded[-1] == samples[-1]
