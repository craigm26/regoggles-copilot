"""Mock regogglesd hardware gateway for developing and testing reGoggles A1011 apps before hardware ships.

Implements:
- POST /v1/call (unified object/method control plane)
- GET  /v1/manifest (regoggles.api self-describing capability manifest)
- GET  /health
- WS   /v1/events (live event stream for audio, LED, input, thermal, and capture events)
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import math
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from PIL import Image, ImageDraw

from regoggles_copilot.protocol import (
    ApiManifest,
    CallRequest,
    CallResponse,
    DeviceHealth,
    FrameCapture,
    ImuSample,
    MethodSchema,
    ObjectSchema,
    monotonic_ns,
    utc_now_iso,
)


@dataclass
class MockHardwareConfig:
    """Configurable simulated reGoggles A1011 hardware state."""

    has_tof_expansion: bool = True
    initial_temp_c: float = 37.5
    initial_battery_pct: float = 88.0
    emmc_free_gb: float = 52.4
    default_scene: str = "ppe_and_zone"
    default_tof_distance_m: float = 0.85
    frame_width: int = 640
    frame_height: int = 360


def generate_imu_waveform(
    gesture: str,
    sample_rate_hz: float = 50.0,
    duration_s: float = 1.2,
    start_ns: int | None = None,
) -> list[ImuSample]:
    """Synthesize physically plausible 6-axis IMU waveforms (pitch=gy, yaw=gz, gravity=az)."""
    t0 = start_ns if start_ns is not None else monotonic_ns()
    n = max(10, int(sample_rate_hz * duration_s))
    dt_ns = int(1_000_000_000 / sample_rate_hz)
    samples: list[ImuSample] = []

    for i in range(n):
        t = i / sample_rate_hz
        ax = 0.05 * math.sin(2.0 * math.pi * 0.7 * t)
        ay = 0.04 * math.cos(2.0 * math.pi * 0.5 * t)
        az = 9.81 + 0.03 * math.sin(2.0 * math.pi * 1.1 * t)
        gx = 0.02 * math.sin(2.0 * math.pi * 0.6 * t)
        gy = 0.02 * math.cos(2.0 * math.pi * 0.8 * t)
        gz = 0.02 * math.sin(2.0 * math.pi * 0.4 * t)

        if gesture == "nod":
            # Two deliberate pitch oscillations (gy) ~ 1.8 Hz, peak ~2.4 rad/s
            if 0.15 <= t <= 1.05:
                gy += 2.4 * math.sin(2.0 * math.pi * 1.8 * (t - 0.15))
                ax += 0.45 * math.sin(2.0 * math.pi * 1.8 * (t - 0.15))
        elif gesture == "shake":
            # Two deliberate yaw oscillations (gz) ~ 2.1 Hz, peak ~2.7 rad/s
            if 0.15 <= t <= 1.05:
                gz += 2.7 * math.sin(2.0 * math.pi * 2.1 * (t - 0.15))
                ay += 0.4 * math.sin(2.0 * math.pi * 2.1 * (t - 0.15))
        elif gesture == "impact":
            # Sharp multi-axis jolt > 28 m/s^2 (e.g., bump / slip / fall)
            if 0.45 <= t <= 0.55:
                ax += 22.0
                ay -= 14.0
                az += 18.0
                gx += 4.5
                gy -= 3.8

        samples.append(
            ImuSample(
                monotonic_ns=t0 + i * dt_ns,
                ax=round(ax, 4),
                ay=round(ay, 4),
                az=round(az, 4),
                gx=round(gx, 4),
                gy=round(gy, 4),
                gz=round(gz, 4),
            )
        )
    return samples


def render_synthetic_scene_jpeg(
    scene_hint: str,
    width: int = 640,
    height: int = 360,
    dark_mode: bool = False,
) -> str:
    """Render a deterministic industrial bench scene frame as base64 JPEG."""
    bg = (14, 18, 22) if dark_mode else (36, 44, 54)
    img = Image.new("RGB", (width, height), color=bg)
    draw = ImageDraw.Draw(img)

    # Subtle industrial panel background grid
    grid_color = (22, 26, 30) if dark_mode else (54, 64, 76)
    for x in range(0, width, 40):
        draw.line([(x, 0), (x, height)], fill=grid_color, width=1)
    for y in range(0, height, 40):
        draw.line([(0, y), (width, y)], fill=grid_color, width=1)

    if not dark_mode:
        # Cabinet outline
        draw.rectangle([90, 45, width - 90, height - 45], outline=(180, 196, 212), width=3)
        if "hazard" in scene_hint or "unsafe" in scene_hint or "live" in scene_hint:
            accent = (220, 48, 48)
            status_label = f"SCENE: {scene_hint} [HAZARD PRESENT]"
        else:
            accent = (42, 196, 118)
            status_label = f"SCENE: {scene_hint} [NOMINAL]"

        draw.rectangle([130, 95, 290, 240], fill=(48, 58, 70), outline=accent, width=4)
        draw.ellipse([350, 110, 490, 250], fill=(30, 36, 44), outline=(230, 190, 40), width=4)
        draw.line([(420, 180), (470, 145)], fill=accent, width=5)
        draw.rectangle([110, 260, width - 110, 300], fill=(24, 30, 38), outline=accent, width=2)
        draw.text((125, 272), status_label, fill=(240, 246, 252))
        draw.text((105, 58), "reGoggles A1011 MOCK CAMERAD 1080p EIS", fill=(160, 220, 180))
    else:
        draw.text((20, 20), "LOW-LIGHT FRAME", fill=(32, 36, 40))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("ascii")


@dataclass
class MockGatewayState:
    config: MockHardwareConfig = field(default_factory=MockHardwareConfig)
    temp_c: float = 37.5
    battery_pct: float = 88.0
    stream_profile: str = "1080p_eis"
    led_color: str = "off"
    led_pattern: str = "solid"
    current_scene: str = "ppe_and_zone"
    tof_distance_m: float = 0.85
    dark_frame: bool = False
    active_session_id: str | None = None
    active_session_start_ns: int | None = None
    active_session_start_utc: str | None = None
    audio_log: list[dict[str, Any]] = field(default_factory=list)
    gesture_queue: deque[str] = field(default_factory=deque)
    frame_counter: int = 0
    event_subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = field(
        default_factory=set
    )

    def __post_init__(self) -> None:
        self.temp_c = self.config.initial_temp_c
        self.battery_pct = self.config.initial_battery_pct
        self.current_scene = self.config.default_scene
        self.tof_distance_m = self.config.default_tof_distance_m

    def thermal_state(self) -> str:
        if self.temp_c >= 52.0:
            return "critical"
        if self.temp_c >= 46.0:
            return "throttled"
        if self.temp_c >= 42.0:
            return "warm"
        return "nominal"

    def build_manifest(self) -> ApiManifest:
        objects: dict[str, ObjectSchema] = {
            "api": ObjectSchema(
                service="regogglesd",
                description="Self-describing capability manifest",
                methods={"manifest": MethodSchema(description="Return regoggles.api capability manifest")},
            ),
            "camerad": ObjectSchema(
                service="camerad",
                description="12 MP RGB camera & RAW-domain EIS streaming daemon",
                methods={
                    "snapshot": MethodSchema(
                        description="Capture JPEG inspection keyframe",
                        params={"scene_hint": "optional string override in mock mode"},
                    ),
                    "set_profile": MethodSchema(
                        description="Set stream profile (1080p_eis | 720p_eis | keyframe_only)",
                        params={"profile": "string"},
                    ),
                    "status": MethodSchema(description="Return current camera profile and frame count"),
                },
            ),
            "audiod": ObjectSchema(
                service="audiod",
                description="Wuqi-Micro WQ7036AX 3-mic / 2-speaker audio daemon",
                methods={
                    "play_tts": MethodSchema(
                        description="Speak short hands-free prompt on temple speakers",
                        params={"text": "string", "priority": "normal|high"},
                    ),
                    "play_tone": MethodSchema(
                        description="Play tactile audio cue (confirm|warn|hazard|start)",
                        params={"tone": "string"},
                    ),
                    "history": MethodSchema(description="Return spoken prompt and tone history"),
                },
            ),
            "sensord": ObjectSchema(
                service="sensord",
                description="6-axis IMU sampling and camera-frame synchronization daemon",
                methods={
                    "sample_imu": MethodSchema(description="Read a single 6-axis IMU sample"),
                    "read_window": MethodSchema(
                        description="Read synchronized IMU sample window for gesture detection",
                        params={"duration_s": "float", "sample_rate_hz": "float", "gesture_hint": "optional string"},
                    ),
                    "queue_gesture": MethodSchema(
                        description="[Mock] Queue next simulated operator gesture (nod|shake|idle|impact)",
                        params={"gesture": "string"},
                    ),
                },
            ),
            "sysd": ObjectSchema(
                service="sysd",
                description="Thermal, battery, eMMC, and connectivity health daemon",
                methods={
                    "health": MethodSchema(description="Return temple temperature, battery, eMMC, and thermal state"),
                    "set_temp": MethodSchema(
                        description="[Mock] Override simulated temple temperature in Celsius",
                        params={"temp_c": "float"},
                    ),
                },
            ),
            "iod": ObjectSchema(
                service="iod",
                description="Peripheral indicator LED and expansion GPIO daemon",
                methods={
                    "set_led": MethodSchema(
                        description="Set peripheral status LED (off|green|amber|red)",
                        params={"color": "string", "pattern": "solid|blink"},
                    ),
                    "status": MethodSchema(description="Return current LED state"),
                },
            ),
            "session": ObjectSchema(
                service="regogglesd",
                description="Synchronized multimodal session lifecycle manager",
                methods={
                    "start": MethodSchema(description="Start synchronized capture session", params={"label": "string"}),
                    "stop": MethodSchema(description="Stop active capture session"),
                    "status": MethodSchema(description="Return active session state"),
                },
            ),
        }

        expansions: list[str] = []
        if self.config.has_tof_expansion:
            expansions.append("mipi_tof_depth_v1")
            objects["tofd"] = ObjectSchema(
                service="tofd",
                description="Modular MIPI/I2C Time-of-Flight working-distance expansion",
                methods={
                    "read_distance": MethodSchema(description="Read target distance in meters"),
                    "set_distance": MethodSchema(
                        description="[Mock] Override simulated ToF distance in meters",
                        params={"distance_m": "float"},
                    ),
                },
            )

        return ApiManifest(
            simulated=True,
            expansion_modules=expansions,
            objects=objects,
        )

    def publish_event_sync(self, event_type: str, payload: dict[str, Any]) -> None:
        event = {
            "event": event_type,
            "monotonic_ns": monotonic_ns(),
            "wall_time_utc": utc_now_iso(),
            "payload": payload,
        }
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        for sub_loop, q in list(self.event_subscribers):
            if sub_loop.is_closed():
                self.event_subscribers.discard((sub_loop, q))
                continue
            if current_loop is sub_loop:
                if not q.full():
                    q.put_nowait(event)
            else:
                def _enqueue(queue: asyncio.Queue[dict[str, Any]] = q, item: dict[str, Any] = event) -> None:
                    if not queue.full():
                        queue.put_nowait(item)

                sub_loop.call_soon_threadsafe(_enqueue)

    async def publish_event(self, event_type: str, payload: dict[str, Any]) -> None:
        self.publish_event_sync(event_type, payload)


def create_mock_app(config: MockHardwareConfig | None = None) -> FastAPI:
    """Create a FastAPI app implementing the mock reGoggles A1011 regogglesd gateway."""
    state = MockGatewayState(config=config or MockHardwareConfig())
    app = FastAPI(
        title="reGoggles Mock Gateway (regogglesd simulator)",
        version="0.1.0",
    )
    app.state.gateway = state

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "device_model": "reGoggles A1011",
            "simulated": True,
            "temp_c": state.temp_c,
            "thermal_state": state.thermal_state(),
        }

    @app.get("/v1/manifest")
    async def get_manifest() -> dict[str, Any]:
        return state.build_manifest().model_dump()

    @app.post("/v1/call", response_model=CallResponse)
    async def v1_call(req: CallRequest) -> CallResponse:
        obj, method, params = req.object, req.method, req.params

        if obj == "api" and method == "manifest":
            return CallResponse(ok=True, object=obj, method=method, result=state.build_manifest().model_dump())

        if obj == "camerad":
            if method == "snapshot":
                scene = str(params.get("scene_hint") or state.current_scene)
                dark = bool(params.get("dark_mode", state.dark_frame))
                state.frame_counter += 1
                frame = FrameCapture(
                    frame_id=f"frame_{state.frame_counter:05d}",
                    monotonic_ns=monotonic_ns(),
                    width=state.config.frame_width,
                    height=state.config.frame_height,
                    stream_profile=state.stream_profile,
                    scene_hint=scene,
                    jpeg_b64=render_synthetic_scene_jpeg(
                        scene,
                        width=state.config.frame_width,
                        height=state.config.frame_height,
                        dark_mode=dark,
                    ),
                )
                await state.publish_event(
                    "camerad.snapshot",
                    {"frame_id": frame.frame_id, "scene_hint": scene, "stream_profile": state.stream_profile},
                )
                return CallResponse(ok=True, object=obj, method=method, result=frame.model_dump())

            if method == "set_profile":
                profile = str(params.get("profile", "1080p_eis"))
                if profile not in {"1080p_eis", "720p_eis", "keyframe_only"}:
                    return CallResponse(ok=False, object=obj, method=method, error=f"Unsupported profile: {profile}")
                state.stream_profile = profile
                await state.publish_event("camerad.profile_changed", {"profile": profile})
                return CallResponse(ok=True, object=obj, method=method, result={"stream_profile": state.stream_profile})

            if method == "set_scene":
                state.current_scene = str(params.get("scene_hint", state.current_scene))
                state.dark_frame = bool(params.get("dark_mode", False))
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={"current_scene": state.current_scene, "dark_mode": state.dark_frame},
                )

            if method == "status":
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={
                        "stream_profile": state.stream_profile,
                        "frame_counter": state.frame_counter,
                        "current_scene": state.current_scene,
                    },
                )

        if obj == "audiod":
            if method == "play_tts":
                text = str(params.get("text", "")).strip()
                priority = str(params.get("priority", "normal"))
                entry = {"kind": "tts", "text": text, "priority": priority, "monotonic_ns": monotonic_ns()}
                state.audio_log.append(entry)
                await state.publish_event("audiod.tts", entry)
                return CallResponse(ok=True, object=obj, method=method, result={"played": True, **entry})

            if method == "play_tone":
                tone = str(params.get("tone", "confirm"))
                entry = {"kind": "tone", "tone": tone, "monotonic_ns": monotonic_ns()}
                state.audio_log.append(entry)
                await state.publish_event("audiod.tone", entry)
                return CallResponse(ok=True, object=obj, method=method, result={"played": True, **entry})

            if method == "history":
                return CallResponse(ok=True, object=obj, method=method, result={"entries": list(state.audio_log)})

        if obj == "sensord":
            if method == "sample_imu":
                sample = generate_imu_waveform("idle", sample_rate_hz=50.0, duration_s=0.2)[0]
                return CallResponse(ok=True, object=obj, method=method, result=sample.model_dump())

            if method == "read_window":
                duration_s = float(params.get("duration_s", 1.2))
                sample_rate_hz = float(params.get("sample_rate_hz", 50.0))
                if params.get("gesture_hint"):
                    gesture = str(params["gesture_hint"])
                elif state.gesture_queue:
                    gesture = state.gesture_queue.popleft()
                else:
                    gesture = "idle"
                samples = generate_imu_waveform(gesture, sample_rate_hz=sample_rate_hz, duration_s=duration_s)
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={
                        "sample_rate_hz": sample_rate_hz,
                        "gesture_injected": gesture,
                        "samples": [s.model_dump() for s in samples],
                    },
                )

            if method == "queue_gesture":
                gesture = str(params.get("gesture", "nod"))
                state.gesture_queue.append(gesture)
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={"queued": gesture, "queue_depth": len(state.gesture_queue)},
                )

        if obj == "tofd":
            if not state.config.has_tof_expansion:
                return CallResponse(ok=False, object=obj, method=method, error="Expansion module tofd not attached")
            if method == "read_distance":
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={
                        "distance_m": state.tof_distance_m,
                        "confidence": 0.96,
                        "monotonic_ns": monotonic_ns(),
                    },
                )
            if method == "set_distance":
                state.tof_distance_m = float(params.get("distance_m", state.tof_distance_m))
                return CallResponse(ok=True, object=obj, method=method, result={"distance_m": state.tof_distance_m})

        if obj == "sysd":
            if method == "health":
                health_obj = DeviceHealth(
                    temp_c=state.temp_c,
                    battery_pct=state.battery_pct,
                    emmc_free_gb=state.config.emmc_free_gb,
                    stream_profile=state.stream_profile,
                    thermal_state=state.thermal_state(),  # type: ignore[arg-type]
                )
                return CallResponse(ok=True, object=obj, method=method, result=health_obj.model_dump())

            if method == "set_temp":
                state.temp_c = float(params.get("temp_c", state.temp_c))
                await state.publish_event(
                    "sysd.thermal",
                    {"temp_c": state.temp_c, "thermal_state": state.thermal_state()},
                )
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={"temp_c": state.temp_c, "thermal_state": state.thermal_state()},
                )

        if obj == "iod":
            if method == "set_led":
                state.led_color = str(params.get("color", "off"))
                state.led_pattern = str(params.get("pattern", "solid"))
                await state.publish_event(
                    "iod.led",
                    {"color": state.led_color, "pattern": state.led_pattern},
                )
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={"color": state.led_color, "pattern": state.led_pattern},
                )
            if method == "status":
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={"color": state.led_color, "pattern": state.led_pattern},
                )

        if obj == "session":
            if method == "start":
                label = str(params.get("label", "inspection"))
                state.active_session_id = f"{label}-{uuid.uuid4().hex[:8]}"
                state.active_session_start_ns = monotonic_ns()
                state.active_session_start_utc = utc_now_iso()
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={
                        "session_id": state.active_session_id,
                        "started_monotonic_ns": state.active_session_start_ns,
                        "started_utc": state.active_session_start_utc,
                    },
                )
            if method == "stop":
                sid = state.active_session_id
                end_ns = monotonic_ns()
                end_utc = utc_now_iso()
                state.active_session_id = None
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={
                        "session_id": sid,
                        "ended_monotonic_ns": end_ns,
                        "ended_utc": end_utc,
                    },
                )
            if method == "status":
                return CallResponse(
                    ok=True,
                    object=obj,
                    method=method,
                    result={"active_session_id": state.active_session_id},
                )

        return CallResponse(
            ok=False,
            object=obj,
            method=method,
            error=f"Unknown object/method: {obj}.{method}",
        )

    @app.websocket("/v1/events")
    async def v1_events(websocket: WebSocket) -> None:
        await websocket.accept()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        sub = (loop, queue)
        state.event_subscribers.add(sub)
        try:
            await websocket.send_json(
                {
                    "event": "gateway.connected",
                    "monotonic_ns": monotonic_ns(),
                    "wall_time_utc": utc_now_iso(),
                    "payload": {"device_model": "reGoggles A1011", "simulated": True},
                }
            )
            while True:
                event = await queue.get()
                await websocket.send_json(event)
        except WebSocketDisconnect:
            pass
        finally:
            state.event_subscribers.discard(sub)

    return app


def run_cli() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Run mock reGoggles A1011 regogglesd gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-tof", action="store_true", help="Simulate hardware without ToF expansion module")
    parser.add_argument("--temp-c", type=float, default=37.5, help="Initial simulated temple temperature")
    args = parser.parse_args()

    cfg = MockHardwareConfig(has_tof_expansion=not args.no_tof, initial_temp_c=args.temp_c)
    app = create_mock_app(cfg)
    uvicorn.run(app, host=args.host, port=args.port)
