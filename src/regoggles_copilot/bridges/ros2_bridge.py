"""ROS 2 bridge for Seeed Studio reGoggles A1011 (IMU, CompressedImage, ToF Range, Copilot Alerts).

Works natively with `rclpy` + `sensor_msgs`/`std_msgs` inside a ROS 2 workspace, AND provides
pure-Python ROS 2 message serializers + a dry-run publisher mode for CI and non-ROS hosts.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from regoggles_copilot.protocol import FrameCapture, ImuSample, monotonic_ns
from regoggles_copilot.sdk import ReGogglesClient

TOPICS = {
    "imu": "/regoggles/imu/data_raw",
    "image": "/regoggles/camera/image_raw/compressed",
    "tof": "/regoggles/tof/range",
    "alert": "/regoggles/copilot/alerts",
}


def _ns_to_ros_stamp(ns: int) -> dict[str, int]:
    return {"sec": ns // 1_000_000_000, "nanosec": ns % 1_000_000_000}


def imu_sample_to_ros2_dict(sample: ImuSample, frame_id: str = "regoggles_imu_link") -> dict[str, Any]:
    """Serialize a reGoggles 6-axis ImuSample into sensor_msgs/msg/Imu schema."""
    return {
        "header": {"stamp": _ns_to_ros_stamp(sample.monotonic_ns), "frame_id": frame_id},
        "orientation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0},
        "orientation_covariance": [-1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        "angular_velocity": {"x": sample.gx, "y": sample.gy, "z": sample.gz},
        "angular_velocity_covariance": [0.01, 0.0, 0.0, 0.0, 0.01, 0.0, 0.0, 0.0, 0.01],
        "linear_acceleration": {"x": sample.ax, "y": sample.ay, "z": sample.az},
        "linear_acceleration_covariance": [0.04, 0.0, 0.0, 0.0, 0.04, 0.0, 0.0, 0.0, 0.04],
    }


def frame_to_ros2_compressed_image_dict(
    frame: FrameCapture, frame_id: str = "regoggles_cam_optical_frame"
) -> dict[str, Any]:
    """Serialize a reGoggles FrameCapture into sensor_msgs/msg/CompressedImage schema."""
    raw = base64.b64decode(frame.jpeg_b64)
    return {
        "header": {"stamp": _ns_to_ros_stamp(frame.monotonic_ns), "frame_id": frame_id},
        "format": "jpeg",
        "data_len": len(raw),
        "data_b64": frame.jpeg_b64,
    }


def tof_to_ros2_range_dict(
    distance_m: float,
    stamp_ns: int | None = None,
    frame_id: str = "regoggles_tof_link",
) -> dict[str, Any]:
    """Serialize an optional MIPI/ToF expansion reading into sensor_msgs/msg/Range schema."""
    return {
        "header": {"stamp": _ns_to_ros_stamp(stamp_ns or monotonic_ns()), "frame_id": frame_id},
        "radiation_type": 1,  # INFRARED
        "field_of_view": 0.44,  # ~25 deg
        "min_range": 0.05,
        "max_range": 4.0,
        "range": round(distance_m, 4),
    }


def alert_to_ros2_string_dict(level: str, message: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """Serialize a copilot safety alert into std_msgs/msg/String (JSON payload)."""
    payload = {
        "level": level,
        "message": message,
        "monotonic_ns": monotonic_ns(),
        "metadata": metadata or {},
    }
    return {"data": json.dumps(payload, sort_keys=True)}


@dataclass
class BridgePublishStats:
    imu_msgs: int = 0
    image_msgs: int = 0
    tof_msgs: int = 0
    alert_msgs: int = 0
    emitted: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


class ReGogglesRos2Bridge:
    """Polls a reGoggles gateway and publishes ROS 2 topics (rclpy if available, or callback/dry-run)."""

    def __init__(
        self,
        client: ReGogglesClient,
        on_publish: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.client = client
        self.on_publish = on_publish
        self.stats = BridgePublishStats()

    def _emit(self, topic: str, msg: dict[str, Any]) -> None:
        self.stats.emitted.append((topic, msg))
        if self.on_publish is not None:
            self.on_publish(topic, msg)

    def poll_once(self, include_image: bool = True, scene_hint: str | None = None) -> BridgePublishStats:
        """Pull one synchronized snapshot of IMU, optional ToF, and optional camera frame."""
        imu = self.client.sample_imu()
        self._emit(TOPICS["imu"], imu_sample_to_ros2_dict(imu))
        self.stats.imu_msgs += 1

        tof = self.client.read_tof_distance()
        if tof is not None:
            self._emit(TOPICS["tof"], tof_to_ros2_range_dict(tof))
            self.stats.tof_msgs += 1

        if include_image:
            frame = self.client.snapshot(scene_hint=scene_hint)
            self._emit(TOPICS["image"], frame_to_ros2_compressed_image_dict(frame))
            self.stats.image_msgs += 1

        return self.stats

    def publish_alert(self, level: str, message: str, metadata: dict[str, Any] | None = None) -> None:
        self._emit(TOPICS["alert"], alert_to_ros2_string_dict(level, message, metadata))
        self.stats.alert_msgs += 1

    def spin_rclpy(self, rate_hz: float = 5.0) -> None:  # pragma: no cover - requires ROS 2 runtime
        """Live ROS 2 node loop (requires sourced ROS 2 Humble/Jazzy environment with rclpy)."""
        import rclpy
        from rclpy.node import Node
        from sensor_msgs.msg import CompressedImage, Imu, Range
        from std_msgs.msg import String

        rclpy.init()
        node = Node("regoggles_copilot_bridge")
        pub_imu = node.create_publisher(Imu, TOPICS["imu"], 10)
        pub_img = node.create_publisher(CompressedImage, TOPICS["image"], 5)
        pub_tof = node.create_publisher(Range, TOPICS["tof"], 10)
        pub_alert = node.create_publisher(String, TOPICS["alert"], 10)

        period = 1.0 / max(0.5, rate_hz)
        try:
            while rclpy.ok():
                sample = self.client.sample_imu()
                imu_msg = Imu()
                imu_msg.header.frame_id = "regoggles_imu_link"
                imu_msg.angular_velocity.x = sample.gx
                imu_msg.angular_velocity.y = sample.gy
                imu_msg.angular_velocity.z = sample.gz
                imu_msg.linear_acceleration.x = sample.ax
                imu_msg.linear_acceleration.y = sample.ay
                imu_msg.linear_acceleration.z = sample.az
                pub_imu.publish(imu_msg)

                tof = self.client.read_tof_distance()
                if tof is not None:
                    r_msg = Range()
                    r_msg.header.frame_id = "regoggles_tof_link"
                    r_msg.radiation_type = Range.INFRARED
                    r_msg.min_range = 0.05
                    r_msg.max_range = 4.0
                    r_msg.range = float(tof)
                    pub_tof.publish(r_msg)

                frame = self.client.snapshot()
                c_msg = CompressedImage()
                c_msg.header.frame_id = "regoggles_cam_optical_frame"
                c_msg.format = "jpeg"
                c_msg.data = list(base64.b64decode(frame.jpeg_b64))
                pub_img.publish(c_msg)

                _ = pub_alert  # kept active for event callbacks
                rclpy.spin_once(node, timeout_sec=0.01)
                time.sleep(period)
        finally:
            node.destroy_node()
            rclpy.shutdown()
