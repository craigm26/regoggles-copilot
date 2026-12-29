"""Deterministic 6-axis IMU gesture & impact detector for screenless, high-noise industrial floors.

Axis convention (reGoggles A1011 temple-mounted IMU frame):
- az: vertical (+9.81 m/s^2 at rest)
- gy: pitch angular velocity (rad/s) -> head nod ("confirm")
- gz: yaw angular velocity (rad/s)   -> head shake ("reject / repeat")
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from regoggles_copilot.protocol import ImuSample

GestureLabel = Literal["nod", "shake", "impact", "idle"]


@dataclass(frozen=True)
class GestureDetection:
    gesture: GestureLabel
    confidence: float
    peak_pitch_rads: float
    peak_yaw_rads: float
    peak_accel_mps2: float
    sign_changes: int
    rationale: str


def _count_significant_sign_changes(signal: np.ndarray, deadband: float = 0.45) -> int:
    """Count transitions between positive (> deadband) and negative (< -deadband) excursions."""
    states = np.zeros_like(signal, dtype=np.int8)
    states[signal > deadband] = 1
    states[signal < -deadband] = -1
    nonzero = states[states != 0]
    if nonzero.size < 2:
        return 0
    return int(np.sum(nonzero[1:] != nonzero[:-1]))


class ImuGestureClassifier:
    """Zero-ML deterministic signal-processing classifier for head nod, shake, and sudden impact."""

    def __init__(
        self,
        gyro_peak_threshold_rads: float = 1.2,
        axis_dominance_ratio: float = 1.5,
        min_sign_changes: int = 2,
        impact_accel_threshold_mps2: float = 24.0,
    ) -> None:
        self.gyro_peak_threshold_rads = gyro_peak_threshold_rads
        self.axis_dominance_ratio = axis_dominance_ratio
        self.min_sign_changes = min_sign_changes
        self.impact_accel_threshold_mps2 = impact_accel_threshold_mps2

    def classify(self, samples: list[ImuSample]) -> GestureDetection:
        if len(samples) < 5:
            return GestureDetection(
                gesture="idle",
                confidence=0.0,
                peak_pitch_rads=0.0,
                peak_yaw_rads=0.0,
                peak_accel_mps2=0.0,
                sign_changes=0,
                rationale="Insufficient IMU samples",
            )

        ax = np.array([s.ax for s in samples], dtype=np.float64)
        ay = np.array([s.ay for s in samples], dtype=np.float64)
        az = np.array([s.az for s in samples], dtype=np.float64)
        gy = np.array([s.gy for s in samples], dtype=np.float64)
        gz = np.array([s.gz for s in samples], dtype=np.float64)

        accel_mag = np.sqrt(ax * ax + ay * ay + az * az)
        peak_accel = float(np.max(accel_mag))

        # Remove slow DC bias on gyro axes
        gy_ac = gy - float(np.mean(gy))
        gz_ac = gz - float(np.mean(gz))

        peak_pitch = float(np.max(np.abs(gy_ac)))
        peak_yaw = float(np.max(np.abs(gz_ac)))
        rms_pitch = float(np.sqrt(np.mean(gy_ac * gy_ac))) + 1e-6
        rms_yaw = float(np.sqrt(np.mean(gz_ac * gz_ac))) + 1e-6

        pitch_flips = _count_significant_sign_changes(gy_ac)
        yaw_flips = _count_significant_sign_changes(gz_ac)

        # Priority 1: Sudden impact / slip / head-bump check
        if peak_accel >= self.impact_accel_threshold_mps2:
            conf = min(0.99, 0.70 + (peak_accel - self.impact_accel_threshold_mps2) / 30.0)
            return GestureDetection(
                gesture="impact",
                confidence=round(conf, 3),
                peak_pitch_rads=round(peak_pitch, 3),
                peak_yaw_rads=round(peak_yaw, 3),
                peak_accel_mps2=round(peak_accel, 3),
                sign_changes=max(pitch_flips, yaw_flips),
                rationale=f"Peak acceleration {peak_accel:.1f} m/s^2 exceeded impact threshold",
            )

        # Priority 2: Deliberate head nod (pitch oscillation dominates yaw)
        if (
            peak_pitch >= self.gyro_peak_threshold_rads
            and pitch_flips >= self.min_sign_changes
            and (rms_pitch / rms_yaw) >= self.axis_dominance_ratio
        ):
            conf = min(0.98, 0.65 + 0.12 * min(peak_pitch, 3.0))
            return GestureDetection(
                gesture="nod",
                confidence=round(conf, 3),
                peak_pitch_rads=round(peak_pitch, 3),
                peak_yaw_rads=round(peak_yaw, 3),
                peak_accel_mps2=round(peak_accel, 3),
                sign_changes=pitch_flips,
                rationale=f"Pitch oscillation detected (peak={peak_pitch:.2f} rad/s, flips={pitch_flips})",
            )

        # Priority 3: Deliberate head shake (yaw oscillation dominates pitch)
        if (
            peak_yaw >= self.gyro_peak_threshold_rads
            and yaw_flips >= self.min_sign_changes
            and (rms_yaw / rms_pitch) >= self.axis_dominance_ratio
        ):
            conf = min(0.98, 0.65 + 0.12 * min(peak_yaw, 3.0))
            return GestureDetection(
                gesture="shake",
                confidence=round(conf, 3),
                peak_pitch_rads=round(peak_pitch, 3),
                peak_yaw_rads=round(peak_yaw, 3),
                peak_accel_mps2=round(peak_accel, 3),
                sign_changes=yaw_flips,
                rationale=f"Yaw oscillation detected (peak={peak_yaw:.2f} rad/s, flips={yaw_flips})",
            )

        return GestureDetection(
            gesture="idle",
            confidence=0.9,
            peak_pitch_rads=round(peak_pitch, 3),
            peak_yaw_rads=round(peak_yaw, 3),
            peak_accel_mps2=round(peak_accel, 3),
            sign_changes=max(pitch_flips, yaw_flips),
            rationale="No deliberate head gesture above threshold",
        )
