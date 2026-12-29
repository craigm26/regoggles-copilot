"""Typed Python SDK for Seeed Studio reGoggles A1011 (real hardware or regoggles-mock)."""

from __future__ import annotations

from typing import Any

import httpx

from regoggles_copilot.protocol import (
    ApiManifest,
    CallRequest,
    CallResponse,
    DeviceHealth,
    FrameCapture,
    ImuSample,
)


class ReGogglesError(RuntimeError):
    """Raised when a /v1/call invocation fails on the reGoggles gateway."""


class ReGogglesClient:
    """Synchronous typed client for the reGoggles unified POST /v1/call control plane."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        timeout_s: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.Client(base_url=self.base_url, timeout=timeout_s)
        self._manifest_cache: ApiManifest | None = None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "ReGogglesClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def call(self, obj: str, method: str, params: dict[str, Any] | None = None) -> CallResponse:
        req = CallRequest(object=obj, method=method, params=params or {})
        resp = self._client.post("/v1/call", json=req.model_dump())
        resp.raise_for_status()
        parsed = CallResponse.model_validate(resp.json())
        if not parsed.ok:
            raise ReGogglesError(f"{obj}.{method} failed: {parsed.error}")
        return parsed

    def get_manifest(self, refresh: bool = False) -> ApiManifest:
        if self._manifest_cache is None or refresh:
            res = self.call("api", "manifest")
            self._manifest_cache = ApiManifest.model_validate(res.result)
        return self._manifest_cache

    def has_object(self, obj_name: str) -> bool:
        return obj_name in self.get_manifest().objects

    def get_health(self) -> DeviceHealth:
        res = self.call("sysd", "health")
        return DeviceHealth.model_validate(res.result)

    def snapshot(self, scene_hint: str | None = None, dark_mode: bool = False) -> FrameCapture:
        params: dict[str, Any] = {}
        if scene_hint is not None:
            params["scene_hint"] = scene_hint
        if dark_mode:
            params["dark_mode"] = True
        res = self.call("camerad", "snapshot", params)
        return FrameCapture.model_validate(res.result)

    def set_camera_profile(self, profile: str) -> str:
        res = self.call("camerad", "set_profile", {"profile": profile})
        return str(res.result["stream_profile"])

    def play_tts(self, text: str, priority: str = "normal") -> dict[str, Any]:
        return self.call("audiod", "play_tts", {"text": text, "priority": priority}).result

    def play_tone(self, tone: str) -> dict[str, Any]:
        return self.call("audiod", "play_tone", {"tone": tone}).result

    def audio_history(self) -> list[dict[str, Any]]:
        return list(self.call("audiod", "history").result.get("entries", []))

    def read_imu_window(
        self,
        duration_s: float = 1.2,
        sample_rate_hz: float = 50.0,
        gesture_hint: str | None = None,
    ) -> list[ImuSample]:
        params: dict[str, Any] = {"duration_s": duration_s, "sample_rate_hz": sample_rate_hz}
        if gesture_hint is not None:
            params["gesture_hint"] = gesture_hint
        res = self.call("sensord", "read_window", params)
        return [ImuSample.model_validate(item) for item in res.result.get("samples", [])]

    def sample_imu(self) -> ImuSample:
        res = self.call("sensord", "sample_imu")
        return ImuSample.model_validate(res.result)

    def read_tof_distance(self) -> float | None:
        """Read ToF distance in meters if the optional MIPI/ToF expansion is present, else None."""
        if not self.has_object("tofd"):
            return None
        res = self.call("tofd", "read_distance")
        return float(res.result["distance_m"])

    def set_led(self, color: str, pattern: str = "solid") -> dict[str, Any]:
        return self.call("iod", "set_led", {"color": color, "pattern": pattern}).result

    def start_session(self, label: str = "inspection") -> dict[str, Any]:
        return self.call("session", "start", {"label": label}).result

    def stop_session(self) -> dict[str, Any]:
        return self.call("session", "stop").result
