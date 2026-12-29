"""Tier-0 on-device 1 TOPS NPU frame quality gate & sealed-temple thermal governor."""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass

import numpy as np
from PIL import Image

from regoggles_copilot.protocol import DeviceHealth, FrameCapture


@dataclass(frozen=True)
class FrameQualityReport:
    ok: bool
    mean_luma: float
    edge_energy: float
    red_alert_ratio: float
    reasons: list[str]


@dataclass(frozen=True)
class ThermalDecision:
    recommended_profile: str
    thermal_state: str
    should_alert_operator: bool
    spoken_notice: str | None


def evaluate_frame_quality(
    frame: FrameCapture,
    min_luma: float = 28.0,
    min_edge_energy: float = 2.0,
) -> FrameQualityReport:
    """Fast local image pre-screen mimicking an on-device 1 TOPS NPU / ISP quality gate.

    Prevents transmitting dark or severely blurred keyframes over 2.4 GHz Wi-Fi 6.
    """
    raw = base64.b64decode(frame.jpeg_b64)
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    arr = np.asarray(img, dtype=np.float32)

    # BT.601 luminance
    luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    mean_luma = float(np.mean(luma))

    # Fast finite-difference gradient energy (sharpness proxy)
    gx = np.abs(np.diff(luma, axis=1))
    gy = np.abs(np.diff(luma, axis=0))
    edge_energy = float(0.5 * (np.mean(gx) + np.mean(gy)))

    # High-saturation red pixel ratio (basic visual cue for red hazard banners / indicators)
    red_mask = (arr[:, :, 0] > 170.0) & (arr[:, :, 1] < 85.0) & (arr[:, :, 2] < 85.0)
    red_alert_ratio = float(np.mean(red_mask))

    reasons: list[str] = []
    if mean_luma < min_luma:
        reasons.append(f"Frame underexposed (mean_luma={mean_luma:.1f} < {min_luma})")
    if edge_energy < min_edge_energy:
        reasons.append(f"Frame lacks detail/sharpness (edge_energy={edge_energy:.2f} < {min_edge_energy})")

    return FrameQualityReport(
        ok=len(reasons) == 0,
        mean_luma=round(mean_luma, 2),
        edge_energy=round(edge_energy, 2),
        red_alert_ratio=round(red_alert_ratio, 4),
        reasons=reasons,
    )


def evaluate_thermal_policy(health: DeviceHealth) -> ThermalDecision:
    """Keep sealed reGoggles A1011 temple arms inside comfortable operating thermals."""
    if health.temp_c >= 52.0:
        return ThermalDecision(
            recommended_profile="keyframe_only",
            thermal_state="critical",
            should_alert_operator=True,
            spoken_notice="Goggles temple hot. Switching to keyframe only mode.",
        )
    if health.temp_c >= 46.0:
        return ThermalDecision(
            recommended_profile="keyframe_only",
            thermal_state="throttled",
            should_alert_operator=True,
            spoken_notice="Thermal limit reached. Dropping video stream to keyframes.",
        )
    if health.temp_c >= 42.0:
        return ThermalDecision(
            recommended_profile="720p_eis",
            thermal_state="warm",
            should_alert_operator=False,
            spoken_notice=None,
        )
    return ThermalDecision(
        recommended_profile="1080p_eis",
        thermal_state="nominal",
        should_alert_operator=False,
        spoken_notice=None,
    )
