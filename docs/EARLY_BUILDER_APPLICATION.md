# Seeed Studio reGoggles Early Builder Program — Application Pitch

- **Track:** `01 — Community Builder`
- **Project Name:** **reGoggles Copilot** — Hands-Free Industrial AI SOP & Safety Assistant
- **GitHub Repository:** https://github.com/craigm26/regoggles-copilot
- **Target Hardware:** Seeed Studio reGoggles (Model A1011, Allwinner V881M3-WB2 + WQ7036AX)
- **License:** Apache-2.0 (100% open source)

---

## 1. The Problem

Frontline technicians running Lockout/Tagout (LOTO) checks, electrical cabinet inspections, and CNC workcell pre-shift startups have **dirty or gloved hands** and **eyes locked on machinery**. Tablets interrupt workflow, and voice-only smart glasses struggle on 90–95 dB factory floors. Meanwhile, most industrial AI demos assume a heavy AR display and continuous cloud video streaming—which overheats sealed eyewear temples and breaks in offline plants.

## 2. What We Are Building

**reGoggles Copilot** is an open-source, **screenless, audio-first + head-gesture industrial AI copilot** engineered specifically around reGoggles A1011's real strengths and constraints:

1. **Zero-Touch Voice + 6-Axis IMU Confirmation:** Operators step through declarative YAML Standard Operating Procedures (SOPs) using spoken cues (`audiod`) and deterministic **head-nod (confirm) / head-shake (repeat or flag defect)** gestures decoded from `sensord`—working reliably even in loud industrial environments.
2. **Thermal-Aware 2-Tier Edge Pipeline:**
   - **On-device tier (1 TOPS NPU / OpenWrt):** Lightweight frame-quality + PPE/hazard pre-screen and a `sysd` thermal governor that automatically drops from continuous 1080p streaming to keyframe-only inspection if sealed temple temperatures rise.
   - **Edge host tier (Wi-Fi 6 / USB-C):** Pluggable Vision-Language Model verifier (local Ollama/vLLM or API VLM) executing step checks and emitting concise (<12-word) spoken feedback.
3. **Cryptographically Hash-Chained `session.json` Audit Bundles:** Every completed inspection exports a synchronized reGoggles session (`session.json` + `.rgimu` + keyframes) paired with a tamper-evident **SHA-256 `audit_log.jsonl`** and instant Markdown compliance report.
4. **Community Ecosystem Multipliers (Already Built & Runnable Today):**
   - **`regoggles-mock` Gateway + Live Web Cockpit (`/cockpit`):** A drop-in FastAPI mock of `regogglesd` (`POST /v1/call`, `api.manifest`, WebSocket `/v1/events`, synthetic inspection frames, 6-axis IMU waveform canvas, thermal throttle slider, and one-click 60s guided showcase) so **any** Community Builder can prototype and run CI before first-batch units ship in early 2027.
   - **MCP Server (`regoggles-mcp`):** Exposes reGoggles capture, health, SOP checks, and audio prompts to LLM agents via Model Context Protocol.
   - **ROS 2 Bridge (`ros2_bridge`):** Publishes synchronized IMU, compressed camera frames, optional ToF range, and safety alerts into industrial robotics / Physical AI stacks.

## 3. Why It Fits reGoggles A1011 Specifically

- Uses the **unified `/v1/call` + `api.manifest`** contract—automatically adapts when optional MIPI/ToF expansion modules (`tofd`) are present or absent.
- Respects **128 MB DDR3 & sealed-temple thermal limits** via event-driven keyframe capture rather than blind 4K streaming.
- Explicitly honors safety reality: advisory decision-support only, with clear guidance that UV-cured prototype frames are for non-hazardous bench evaluation only.

## 4. 6-Week Early Builder Delivery Plan (Upon Receiving Hardware)

- **Week 1:** Swap `REGOGGLES_URL` from `regoggles-mock` to live A1011 hardware; verify `api.manifest` parity and contribute any schema diffs upstream to `Seeed-Studio/reGoggles`.
- **Week 2:** Calibrate 6-axis IMU nod/shake thresholds against real head-motion `.rgimu` captures in walking, crouching, and bench-work postures.
- **Week 3:** Benchmark end-to-end latency, Wi-Fi 6 bitrate, and temple thermal envelope (`sysd`) across 30-minute continuous SOP inspection runs.
- **Week 4:** Port the Tier-0 keyframe sharpness / PPE pre-filter onto the Allwinner V881 1 TOPS NPU toolchain.
- **Week 5:** Validate live MCP + ROS 2 workflows in a real workshop/lab demo and record a reproducible showcase video.
- **Week 6:** Publish full open-source release, benchmark report, and community starter template on GitHub and Seeed Discord.

## 5. Short Discord Application Summary (Copy-Paste Ready)

> **Track:** Community Builder
> **Project:** **reGoggles Copilot** — an open-source, screenless hands-free industrial SOP & safety assistant built for reGoggles A1011's audio + 6-axis IMU + 1 TOPS NPU architecture.
> **Repo (live with CI & mock cockpit):** https://github.com/craigm26/regoggles-copilot
> **Already Built:** Full Python SDK against `/v1/call` + `api.manifest`, a FastAPI `regoggles-mock` simulator + live zero-CDN Web Cockpit UI (`/cockpit` with real-time 6-axis IMU canvas & WS `/v1/events`), deterministic 6-axis IMU nod/shake/impact detection for noisy floors, YAML SOP engine with SHA-256 hash-chained `session.json` + `.rgimu` audit exports, an MCP server (`regoggles-mcp`), and a ROS 2 bridge.
> **Goal with Early Builder Unit:** Validate live `regogglesd` parity, calibrate IMU gestures on real `.rgimu` logs, benchmark 1 TOPS NPU + temple thermals, and open-source the complete toolkit for the reGoggles community.
