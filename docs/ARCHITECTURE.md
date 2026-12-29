# reGoggles Copilot — System Architecture

## 1. Design Philosophy: Built for Screenless Industrial Hardware

Seeed Studio **reGoggles (Model A1011)** is an open, goggle-form industrial wearable powered by an **Allwinner V881M3-WB2** (Linux 6.6 / OpenWrt, **1 TOPS NPU**, 128 MB DDR3, 64 GB eMMC, RAW-domain EIS) paired with a **Wuqi-Micro WQ7036AX** always-on Bluetooth audio & voice-wake co-processor.

Unlike consumer AR glasses, reGoggles intentionally omits an optical HUD so frontline workers keep an unobstructed field of view. **reGoggles Copilot** turns that constraint into its primary UX advantage:

1. **Audio-First + Head-Gesture Control:** Short spoken prompts (< 12 words) play through the dual onboard speakers (`audiod`), while the 6-axis IMU (`sensord`) detects deterministic **nod (confirm)**, **head-shake (repeat / flag anomaly)**, and **sudden impact (safety alert)** gestures—reliable even in 95 dB factory noise where voice recognition degrades.
2. **2-Tier Thermal-Aware Compute Split:**
   - **Tier 0 (On-Device / 1 TOPS NPU + OpenWrt Daemons):** Frame sharpness & exposure pre-screening, lightweight hazard/PPE tag pre-check, 6-axis IMU gesture classification, and a **thermal governor** (`sysd`) that steps streaming down from 1080p to keyframe-only mode before sealed temple arms overheat.
   - **Tier 1 (Edge Host / Workstation over Wi-Fi 6 or USB-C):** Runs the YAML SOP state machine, pluggable Vision-Language Model verification (local Ollama/vLLM or cloud VLM), **MCP server** for AI agent integration, and **ROS 2 bridge** for physical-AI / factory workcell telemetry.
3. **Tamper-Evident Synchronized Audit Sessions:** Every SOP run saves a reGoggles-compatible session directory containing `session.json` (monotonic timestamps across camera, audio, IMU, and optional ToF), `.rgimu` motion tracks, captured keyframes, an append-only **SHA-256 hash-chained `audit_log.jsonl`**, and a human-readable Markdown report.

## 2. Protocol & Control Plane Compatibility

```mermaid
flowchart LR
    subgraph Goggles["reGoggles A1011 (or regoggles-mock)"]
        GW["regogglesd Gateway\nPOST /v1/call + WS /v1/events\napi.manifest (regoggles.api)"]
        CAM["camerad\n12MP RGB / 1080p EIS"]
        AUD["audiod\n3 Mics / 2 Speakers"]
        IMU["sensord\n6-Axis IMU (.rgimu)"]
        TOF["tofd\nExpansion MIPI / ToF"]
        SYS["sysd / iod / inputd\nThermal, Battery, LED, Tap"]
        GW <-->|ubus| CAM
        GW <-->|ubus| AUD
        GW <-->|ubus| IMU
        GW <-->|ubus| TOF
        GW <-->|ubus| SYS
    end

    subgraph Host["Edge Host / Companion (regoggles-copilot)"]
        SDK["Typed Python SDK\n(HTTP/WS + Manifest Discovery)"]
        NPU["Tier-0 Gate & Thermal Governor"]
        GEST["IMU Gesture Classifier\n(Nod / Shake / Impact)"]
        SOP["YAML SOP Copilot Engine\n+ SHA-256 Audit Chain"]
        VLM["Pluggable VLM Verifier\n(Offline Mock / Ollama / OpenAI-API)"]
        MCP["MCP Server\n(regoggles-mcp)"]
        ROS["ROS 2 Bridge\n(sensor_msgs/Imu, CompressedImage)"]
        SDK --> NPU
        SDK --> GEST
        NPU --> SOP
        GEST --> SOP
        VLM --> SOP
        SDK --> MCP
        SDK --> ROS
    end

    GW <-->|Wi-Fi 6 / USB-C| SDK
```

## 3. Unified `/v1/call` Mapping

`regoggles-copilot` communicates exclusively through the unified reGoggles object/method control plane:

| Object (`ubus` service) | Methods Used | Purpose |
|---|---|---|
| `api` (`regoggles.api`) | `manifest` | Dynamic discovery of objects, methods, expansion modules (e.g., `tofd`), and schema versions |
| `camerad` | `snapshot`, `set_profile`, `status` | Capture 12 MP / 1080p inspection keyframes and step down stream profile on thermal warning |
| `audiod` | `play_tts`, `play_tone`, `start_capture`, `stop_capture` | Short spoken SOP prompts, confirmation/warning chimes, and operator voice notes |
| `sensord` | `sample_imu`, `read_window`, `status` | Synchronized 6-axis IMU reads for nod/shake/impact detection and `.rgimu` export |
| `tofd` | `read_distance`, `status` | Optional MIPI expansion ToF working-distance check (gracefully skipped if module absent) |
| `sysd` | `health`, `storage` | Temple temperature (`temp_c`), battery SOC, eMMC free space, Wi-Fi RSSI |
| `iod` | `set_led` | Subtle peripheral status cue (green=pass, amber=attention, red=hazard) |
| `session` | `start`, `stop`, `list` | Synchronized multi-track capture session lifecycle (`session.json`) |

## 4. Safety Boundary

- All computer-vision, NPU, VLM, and IMU checks provide **advisory decision support only** (`0 PL/SIL`).
- They **never** replace physical guarding, hardwired ISO 13850 emergency stops, certified Lockout/Tagout (LOTO) verification meters, or certified ANSI/EN safety eyewear.
- First-batch reGoggles Early Builder units are UV light-cured evaluation prototypes without protective eyewear certification; field testing must only occur in non-hazardous bench or over-certified-PPE setups until certified production frames ship.
