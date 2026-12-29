# Seeed Studio reGoggles Early Builder Program — Application Pitch

- **Track:** `01 — Community Builder`
- **Project Name:** **reGoggles Copilot** — Hands-Free Industrial AI SOP & Safety Assistant
- **GitHub Repository:** https://github.com/craigm26/regoggles-copilot
- **Target Hardware:** Seeed Studio reGoggles (Model A1011, Allwinner V881M3-WB2 + WQ7036AX)
- **License:** Apache-2.0 (100% open source)

---

## 1. The Problem

Frontline technicians running Lockout/Tagout (LOTO) checks, electrical cabinet inspections, CNC workcell startups, and warehouse forklift walkarounds have **dirty or gloved hands** and **eyes locked on machinery**. Tablets interrupt workflow, and voice-only smart glasses struggle on 90–95 dB factory floors. Meanwhile, most industrial AI demos assume a heavy AR display and continuous cloud video streaming — which overheats sealed eyewear temples and breaks in offline plants.

## 2. What We Are Building (Already Runnable Today)

**reGoggles Copilot** is an open-source, **screenless, audio-first + head-gesture industrial AI copilot** engineered specifically around reGoggles A1011's real strengths and constraints:

1. **Zero-Touch Voice + 6-Axis IMU Confirmation:**
   - Operators walk through declarative YAML Standard Operating Procedures (3 built-in industrial SOPs: Electrical Panel LOTO, CNC Pre-Shift Safety, and Warehouse Forklift Walkaround, plus `regoggles-copilot new-sop` to generate and validate custom SOPs in one command).
   - Spoken cues play through `audiod`, an offline zero-dependency **frontline voice intent parser** (`voice_intents.py` / `parse-voice`) handles Wuqi-Micro WQ7036AX phrases with negation guards and hazard priority, and deterministic NumPy **head-nod (confirm) / head-shake (repeat or flag defect) / impact (safety alert)** decoding works reliably even in 95 dB plant noise.
2. **Thermal-Aware 2-Tier Edge Pipeline:**
   - **On-device tier (1 TOPS NPU / OpenWrt):** Lightweight frame-quality + hazard pre-screen and a `sysd` thermal governor that automatically drops streaming (`1080p_eis` → `720p_eis` → `keyframe_only`) before sealed temple arms overheat.
   - **Edge host tier (Wi-Fi 6 / USB-C):** Pluggable Vision-Language Model verifier (`offline` deterministic mode or `openai-compat` Ollama/vLLM/API vision endpoints) emitting concise (<12-word) spoken feedback.
3. **Cryptographically Hash-Chained `session.json` Audit Bundles:**
   - Every completed inspection exports a synchronized reGoggles session (`session.json` + `imu/track.rgimu` + JPEG keyframes) paired with a tamper-evident **SHA-256 `audit_log.jsonl`** and rendered Markdown compliance report (`report.md`).
4. **Community Ecosystem Multipliers & Zero-Friction UX:**
   - **1-Command Launch & Diagnostics:** Bare `regoggles-copilot` / `regoggles-copilot --open` auto-picks a free port and launches the cockpit; `regoggles-copilot doctor` checks Python, dependencies, SOP YAML schemas, mock gateway health, optional live `REGOGGLES_URL`, and MCP readiness in one command.
   - **Zero-CDN Live Web Cockpit (`/cockpit`):** Defaults to a clean **Simple Mode** (live viewport, plain-English status card, keyboard shortcut bar, interactive step-by-step SOP walkthrough, in-browser **+ New SOP** plain-English & preset builder, opt-in browser TTS + unified `voice_intents.py` command bar showing parsed WQ7036AX action & confidence, slide-over **Report & Audit Drawer** with **1-Byte Tamper Check** visual proof, and **1-Click Copy MCP Config** modal), with a 1-click toggle to **Engineer Mode** (6-axis IMU waveform canvas, thermal throttle slider, live WS `/v1/events` stream, and `api.manifest` explorer).
   - **MCP Server (`regoggles-mcp` / `regoggles-copilot mcp-config`) & ROS 2 Bridge:** 7 stdio MCP tools for Claude Desktop / Cursor / Antigravity, plus a ROS 2 bridge publishing IMU, compressed RGB frames, optional ToF range, and safety alerts (with a pure-Python dry-run mode for CI).

## 3. Why It Fits reGoggles A1011 Specifically

- Speaks only the unified **`/v1/call` + `api.manifest` + WS `/v1/events`** contract — automatically adapts when optional MIPI/ToF expansion modules (`tofd`) are present or absent.
- Respects **128 MB DDR3 & sealed-temple thermal limits** via event-driven keyframe capture rather than blind 4K streaming.
- Explicitly honors safety reality: **0 PL/SIL advisory decision-support only**, with clear guidance that UV-cured prototype frames are for non-hazardous bench evaluation only.

## 4. 6-Week Early Builder Delivery Plan (Upon Receiving Hardware)

- **Week 1:** Swap `REGOGGLES_URL` from `regoggles-mock` to live A1011 hardware (`docs/QUICKSTART_60S.md`); verify `api.manifest` parity and contribute any schema diffs upstream to `Seeed-Studio/reGoggles`.
- **Week 2:** Calibrate 6-axis IMU nod/shake thresholds against real head-motion `.rgimu` captures in walking, crouching, and bench-work postures.
- **Week 3:** Benchmark end-to-end latency, Wi-Fi 6 bitrate, and temple thermal envelope (`sysd`) across 30-minute continuous SOP inspection runs.
- **Week 4:** Port the Tier-0 keyframe sharpness / PPE pre-filter onto the Allwinner V881 1 TOPS NPU toolchain.
- **Week 5:** Validate live MCP + ROS 2 workflows in a real workshop/lab demo and record a reproducible showcase video.
- **Week 6:** Publish full open-source release, benchmark report, and community starter template on GitHub and Seeed Discord.

---

## 5. Discord Application Pitch (Copy-Paste Ready)

> **Track:** 01 — Community Builder
> **Project:** **reGoggles Copilot** — an open-source, screenless hands-free industrial SOP & safety assistant built for reGoggles A1011's audio + 6-axis IMU + 1 TOPS NPU architecture.
> **Live Repo (with CI & zero-hardware mock cockpit):** https://github.com/craigm26/regoggles-copilot
> **Try It Today (`pip install -e ".[dev]" && regoggles-copilot --open`):**
> - Full Python SDK against `/v1/call` + `api.manifest` + WS `/v1/events` and a drop-in FastAPI `regoggles-mock` simulator
> - Zero-CDN Live Web Cockpit (`/cockpit`) with **Simple Mode** vs **Engineer Telemetry Mode**, interactive step-by-step SOP walkthroughs (Electrical LOTO, CNC Pre-Shift, Forklift Walkaround), in-browser **+ New SOP** builder, browser TTS + unified `voice_intents.py` command bar, 6-axis IMU waveform canvas, thermal throttle governor, **1-Byte Tamper Check** audit drawer, and 1-click **Copy MCP Config**
> - Offline WQ7036AX frontline voice intent parser (`parse-voice`), plain-English YAML SOP generator (`new-sop`), one-command health check (`doctor`), 7-tool **MCP server**, and **ROS 2 bridge**
> **Goal with Early Builder Unit:** Validate live `regogglesd` parity on Day 1, calibrate IMU nod/shake gestures on real `.rgimu` captures, benchmark 1 TOPS NPU + sealed-temple thermals, and open-source the complete starter toolkit for the reGoggles community.

---

## 6. X / Twitter Showcase Post (Copy-Paste Ready)

> Built **reGoggles Copilot** for @seeedstudio **reGoggles A1011** — a screenless, hands-free industrial AI safety copilot you can run today with zero hardware:
>
> - Audio + 6-axis IMU nod/shake SOP walkthroughs (LOTO, CNC, Forklift)
> - Sealed-temple thermal governor + live 6-axis telemetry cockpit (`/cockpit`)
> - Tamper-evident SHA-256 `session.json` audit bundles (with 1-byte tamper demo)
> - Built-in MCP server (7 tools) & ROS 2 bridge
>
> Try it in 30s (`regoggles-copilot --open`):
> https://github.com/craigm26/regoggles-copilot
> #reGoggles #SeeedStudio #EdgeAI #PhysicalAI #OpenSource
