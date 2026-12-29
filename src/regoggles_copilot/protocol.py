"""Protocol schemas mirroring Seeed Studio reGoggles A1011 (regogglesd / regoggles.api / session.json)."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def monotonic_ns() -> int:
    return time.monotonic_ns()


class CallRequest(BaseModel):
    """Unified POST /v1/call control-plane request."""

    object: str = Field(..., description="Target ubus/service object, e.g. camerad, audiod, sensord, api")
    method: str = Field(..., description="Method on the target object, e.g. snapshot, play_tts, manifest")
    params: dict[str, Any] = Field(default_factory=dict)


class CallResponse(BaseModel):
    """Unified POST /v1/call control-plane response."""

    ok: bool = True
    object: str
    method: str
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    monotonic_ns: int = Field(default_factory=monotonic_ns)
    wall_time_utc: str = Field(default_factory=utc_now_iso)


class MethodSchema(BaseModel):
    description: str
    params: dict[str, str] = Field(default_factory=dict)


class ObjectSchema(BaseModel):
    service: str
    description: str
    methods: dict[str, MethodSchema] = Field(default_factory=dict)


class ApiManifest(BaseModel):
    """Self-describing regoggles.api manifest returned by api.manifest."""

    schema_version: str = "regoggles.api/0.1"
    device_model: str = "reGoggles A1011"
    soc: str = "Allwinner V881M3-WB2"
    audio_coprocessor: str = "Wuqi-Micro WQ7036AX"
    os: str = "Linux 6.6 (OpenWrt)"
    npu_tops: float = 1.0
    ram_mb: int = 128
    storage_gb: int = 64
    simulated: bool = False
    expansion_modules: list[str] = Field(default_factory=list)
    objects: dict[str, ObjectSchema] = Field(default_factory=dict)


class ImuSample(BaseModel):
    """Single 6-axis IMU reading from sensord (accelerometer m/s^2, gyroscope rad/s)."""

    monotonic_ns: int
    ax: float
    ay: float
    az: float
    gx: float
    gy: float
    gz: float


class FrameCapture(BaseModel):
    """Captured egocentric RGB frame from camerad."""

    frame_id: str
    monotonic_ns: int
    wall_time_utc: str = Field(default_factory=utc_now_iso)
    width: int
    height: int
    format: Literal["jpeg"] = "jpeg"
    stream_profile: str = "1080p_eis"
    scene_hint: str = ""
    jpeg_b64: str


class DeviceHealth(BaseModel):
    """System health telemetry reported by sysd."""

    temp_c: float = Field(..., description="Sealed temple arm internal temperature in Celsius")
    battery_pct: float = Field(..., ge=0.0, le=100.0)
    emmc_free_gb: float = Field(..., ge=0.0)
    wifi_rssi_dbm: int = -52
    ble_connected: bool = True
    stream_profile: str = "1080p_eis"
    thermal_state: Literal["nominal", "warm", "throttled", "critical"] = "nominal"


class TrackEntry(BaseModel):
    name: str
    kind: Literal["video_keyframes", "audio_log", "imu", "tof", "audit"]
    path: str
    sample_count: int = 0
    clock_domain: str = "monotonic_ns"


class SessionManifest(BaseModel):
    """Synchronized multimodal capture manifest (session.json)."""

    schema_version: str = "regoggles.session/0.1"
    session_id: str
    device_model: str = "reGoggles A1011"
    simulated: bool = False
    started_utc: str
    ended_utc: str | None = None
    started_monotonic_ns: int
    ended_monotonic_ns: int | None = None
    clock_domains: dict[str, str] = Field(
        default_factory=lambda: {
            "camerad": "v881_monotonic_ns",
            "sensord": "v881_monotonic_ns",
            "audiod": "wq7036_synced_monotonic_ns",
            "tofd": "v881_monotonic_ns",
        }
    )
    tracks: list[TrackEntry] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def write_rgimu(path: Path, samples: list[ImuSample]) -> None:
    """Write synchronized 6-axis IMU samples in line-delimited .rgimu format."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        header = {
            "format": "rgimu/0.1",
            "axes": ["ax_mps2", "ay_mps2", "az_mps2", "gx_rads", "gy_rads", "gz_rads"],
            "sample_count": len(samples),
        }
        fh.write(json.dumps(header) + "\n")
        for sample in samples:
            fh.write(sample.model_dump_json() + "\n")


def read_rgimu(path: Path) -> list[ImuSample]:
    """Read back an .rgimu track file."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) <= 1:
        return []
    return [ImuSample.model_validate_json(line) for line in lines[1:] if line.strip()]
