# reGoggles Copilot

[![CI](https://github.com/craigm26/regoggles-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/craigm26/regoggles-copilot/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

**Hands-Free Industrial AI Copilot & Safety Assistant for [Seeed Studio reGoggles (Model A1011)](https://github.com/Seeed-Studio/reGoggles)**

Built for the **Seeed Studio reGoggles Early Builder Program (Community Builder Track, Dec 24, 2026 – Jan 20, 2027)** — runnable today with zero hardware via the built-in `regoggles-mock` gateway and zero-CDN Live Web Cockpit (`/cockpit`).

> Looking for a 60-second demo script or Day-1 physical hardware swap steps? See **[docs/QUICKSTART_60S.md](docs/QUICKSTART_60S.md)**.

---

## 30-Second Quickstart

```bash
# 1. Install in editable mode
pip install -e ".[dev]"

# 2. Verify Python, dependencies, 3 YAML SOPs, mock gateway, and MCP tools
regoggles-copilot doctor

# 3. Launch the Live Web Cockpit (auto-picks a free port from 8765 & opens your browser)
regoggles-copilot --open
```

`regoggles-copilot` (with no subcommand, or `regoggles-copilot start`) prints a startup banner with the clickable URL (`http://127.0.0.1:8765/cockpit`) and hands-free keyboard shortcuts (`[Space] Capture`, `[N] Nod`, `[S] Shake`, `[H] Hazard`, `[T] Thermal`, `[G] 60s Showcase`).

Prefer the terminal? Run the full offline LOTO workflow, generate a custom SOP, or test frontline voice parsing in seconds:

```bash
# Headless offline Electrical LOTO inspection + SHA-256 audit export
regoggles-copilot demo --output-dir ./sessions

# Inject a live bus hazard or 47 °C temple thermal throttle
regoggles-copilot demo --simulate-hazard --output-dir ./sessions
regoggles-copilot demo --simulate-thermal --output-dir ./sessions

# Create and schema-validate a plain-English YAML SOP in 1 command
regoggles-copilot new-sop --title "Compressor Startup" --steps "Check pressure relief,Verify belt guard,Confirm oil sight glass" -o /tmp/compressor.yaml

# Test offline Wuqi-Micro WQ7036AX frontline voice intent parsing
regoggles-copilot parse-voice "looks good confirm"

# Run the full test suite
pytest -v
```

---

## Why This Exists

Seeed Studio **reGoggles A1011** pairs an **Allwinner V881M3-WB2** (Linux 6.6 / OpenWrt, **1 TOPS NPU**, 128 MB DDR3, 64 GB eMMC, RAW-domain EIS) with a **Wuqi-Micro WQ7036AX** always-on Bluetooth audio & voice-wake co-processor, a **12 MP RGB camera**, **6-axis IMU**, **3 microphones**, **2 speakers**, and open **MIPI/ToF expansion interfaces** — intentionally omitting an optical HUD so frontline workers keep a clear, unobstructed field of view.

**reGoggles Copilot** turns that screenless architecture into a rugged, hands-free workflow assistant:

- **Voice + 6-Axis IMU Confirmation:** Short spoken prompts play over `audiod`, an offline deterministic voice intent parser (`voice_intents.py`) decodes natural factory-floor phrases, and a NumPy 6-axis IMU classifier decodes **head nod (`confirm`)**, **head shake (`reject/repeat`)**, and **sudden impact (`safety alert`)** from `sensord` — reliable even in 95 dB plant noise.
- **Thermal-Aware 2-Tier Edge Pipeline:** Local Tier-0 frame quality gating (exposure, sharpness, red-hazard ratio) + a `sysd` thermal governor that steps streaming down (`1080p_eis` → `720p_eis` → `keyframe_only`) before sealed temples overheat, paired with pluggable Tier-1 VLM verification (`offline` rule verifier or `openai-compat` Ollama/vLLM/API vision endpoints).
- **Tamper-Evident Synchronized Audit Bundles:** Every SOP run writes a reGoggles-compatible `session.json` + `imu/track.rgimu` 6-axis IMU track + JPEG keyframes + an append-only **SHA-256 hash-chained `audit_log.jsonl`** + `report.md`.
- **Zero-Hardware Development + Ecosystem Bridges:** Ships with `regoggles-mock` (`POST /v1/call`, `api.manifest`, WS `/v1/events`), the offline `/cockpit` dashboard, an official **MCP server** (`regoggles-mcp` / `regoggles-copilot mcp-server`), and a **ROS 2 bridge**.

---

## Live Web Cockpit: Simple Mode vs Engineer Mode

Open `http://127.0.0.1:8765/cockpit` (100% offline, zero external CDN URLs). Switch anytime with the header toggle:

| Capability | Simple Mode *(Default)* | Engineer Mode |
|---|---|---|
| **Audience** | Frontline demos, reviewers, 60-second showcase | Firmware, robotics, and AI engineers |
| **Camera & Status** | Live egocentric `camerad` viewport, plain-English Status Hero card, `audiod` TTS banner | Adds NPU numeric HUD (`Luma`, `Edge`, `Red%`) and direct scene preset buttons |
| **Hands-Free Controls** | Big one-tap action buttons + keyboard shortcuts (`[Space]` Capture, `[N]` Nod, `[S]` Shake, `[H]` Hazard, `[T]` Thermal, `[G]` 60s Showcase) | Same shortcuts plus batch hazard/impact stress buttons and `Impact Alert` step action |
| **Voice & Browser TTS** | Opt-in **Spoken Voice (TTS)** (`speechSynthesis`), Web Audio chimes, and a Voice/Text Command Bar backed by `voice_intents.py` (`POST /cockpit/api/voice-intent` — displays parsed WQ7036AX action + confidence %, supports `nod`, `shake`, `hazard`, `how hot`, `battery`, `status`, `start loto`, `start cnc`, `start forklift`, `repeat`, `take photo`, plus UI commands `new sop`, `tamper`, `mcp`, `engineer`, `simple`) | Available in both modes |
| **SOP Execution & Builder** | Interactive **Step-by-Step SOP Walkthrough** (`/cockpit/api/sop/start`, `/step`, `/finish`) with progress bar, `Quick Run Full SOP` (`/cockpit/api/run-sop`), and an in-browser **+ New SOP** modal (`/cockpit/api/sop/create`, `/presets`) to generate & immediately run custom checklists from 1-click presets or plain-English steps | Adds `Batch + Hazard Halt` and `Batch + Impact Halt` stress runners |
| **Telemetry & Protocol** | Compact header pills (`Stream`, `Temple °C`, `ToF m`) | Full **6-Axis IMU Waveform Canvas**, **Thermal Governor Slider (35–55 °C)**, live **WS `/v1/events` stream**, and **`api.manifest` Explorer** |
| **Audit & MCP Tools** | Slide-over **Report & Audit Drawer** (`report.md`, `session.json`, **Simulate 1-Byte Tamper Check** via `/cockpit/api/tamper-demo`) + 1-click **Copy MCP Config** modal (`/cockpit/api/mcp-config`, matching `regoggles-copilot mcp-config`) | Available in both modes |

---

## Mock Gateway vs Real reGoggles A1011 Hardware

`regoggles-copilot` speaks only the unified `regogglesd` control plane, so your SOPs, MCP tools, and ROS 2 topics work identically before and after hardware arrives:

| Subsystem | `regoggles-mock` (Today — No Hardware) | Real reGoggles A1011 (Day-1 Hardware Swap) |
|---|---|---|
| **Control Plane** | FastAPI `POST /v1/call`, `GET /v1/manifest`, WS `/v1/events` | On-device `regogglesd` over Wi-Fi 6 / USB-C (`REGOGGLES_URL=http://<A1011_IP>:8765`) |
| **Camera (`camerad`)** | Synthetic inspection scenes (`ppe_and_zone`, `disconnect_switch`, `voltage_meter`, `hazard_live_bus`, `cnc_guarding`, forklift checks) + low-light simulation | 12 MP RGB camera with Allwinner V881M3-WB2 RAW-domain EIS |
| **6-Axis IMU (`sensord`)** | Deterministic synthetic nod / shake / impact / idle 50 Hz waveforms + `.rgimu` export | Live onboard 6-axis IMU + synchronized `.rgimu` track |
| **Audio & Voice (`audiod`)** | Simulated `play_tts` / `play_tone` + browser Web Audio / `speechSynthesis` + offline `voice_intents.py` | Wuqi-Micro WQ7036AX always-on voice wake + 3 mics / 2 speakers |
| **MIPI ToF (`tofd`)** | Toggleable expansion via `--no-tof` for graceful degradation testing | Auto-discovered via `api.manifest`; skipped cleanly if expansion absent |
| **Thermal (`sysd`)** | Adjustable via `--temp-c`, `--simulate-thermal`, or Cockpit slider (35–55 °C) | Real sealed-temple temperature telemetry driving `1080p_eis` → `720p_eis` → `keyframe_only` |
| **VLM Verification** | `--vlm offline` (`OfflineRuleVLMVerifier`, deterministic & CI-safe) | `--vlm openai-compat` (local Ollama / vLLM / OpenAI-compatible vision API) |
| **Audit Export** | `session.json`, `imu/track.rgimu`, JPEG keyframes, SHA-256 `audit_log.jsonl`, `report.md` | Identical bundle schema verified offline with `regoggles-copilot verify-audit` |

---

## CLI Command Reference

| Command | Purpose | Key Flags |
|---|---|---|
| `regoggles-copilot` *(or `start` / `cockpit`)* | Launch Live Web Cockpit + mock gateway (auto-picks free port from `8765`) | `--host`, `--port`, `--output-dir`, `--no-tof`, `--temp-c`, `--open` |
| `regoggles-copilot doctor` | Health check for Python, deps, `sops/*.yaml`, mock gateway, live `REGOGGLES_URL`, and MCP server | `--url`, `--sops-dir`, `--json` |
| `regoggles-copilot new-sop` | Generate and `load_sop()`-validate a plain-English YAML SOP | `--title`, `--steps`, `--output`/`-o`, `--preset {cnc,forklift,loto,maintenance,ppe}`, `--environment`, `--max-tof-distance`, `--force`, `--list-presets` |
| `regoggles-copilot mcp-config` | Print ready-to-paste MCP JSON config for Claude Desktop / Cursor / Antigravity | `--url`, `--mock`, `--command` |
| `regoggles-copilot parse-voice <phrase...>` | Test offline WQ7036AX frontline voice intent parsing | `--list` |
| `regoggles-copilot demo` | Run zero-hardware offline SOP demo against embedded mock gateway | `--sop`, `--output-dir`, `--simulate-hazard`, `--simulate-thermal`, `--no-tof` |
| `regoggles-copilot run-sop` | Execute a YAML SOP against a running mock or live A1011 gateway | `--sop` *(required)*, `--url`, `--output-dir`, `--vlm {offline,openai-compat}`, `--auto-nod` |
| `regoggles-copilot verify-audit` | Verify SHA-256 hash chain integrity of an exported session bundle | `--session-dir` *(required)* |
| `regoggles-copilot ros2-bridge` | Stream IMU, camera, ToF, and alerts to ROS 2 (or pure-Python dry-run JSON) | `--url`, `--mock`, `--dry-run`, `--ticks`, `--rate-hz` |
| `regoggles-copilot mcp-server` | Start the MCP stdio server (also available as standalone `regoggles-mcp`) | Uses `REGOGGLES_MOCK=1` or `REGOGGLES_URL` |

Standalone console entry points are also installed: `regoggles-mock`, `regoggles-mcp`, and `regoggles-cockpit`.

---

## MCP & ROS 2 Quick Snippets

### Model Context Protocol (MCP) — Claude Desktop, Cursor, Antigravity

Generate a ready-to-paste MCP server block from the CLI (or click **⚡ Copy MCP Config** in `/cockpit`):

```bash
# Embedded mock mode (no hardware required)
regoggles-copilot mcp-config --mock

# Point at a standalone mock gateway or physical reGoggles A1011
regoggles-copilot mcp-config --url http://127.0.0.1:8765
```

Example output (`regoggles-copilot mcp-config --mock`):

```json
{
  "mcpServers": {
    "regoggles-copilot": {
      "command": "regoggles-copilot",
      "args": [
        "mcp-server"
      ],
      "env": {
        "REGOGGLES_MOCK": "1"
      }
    }
  }
}
```

Exposed MCP tools (7): `get_device_manifest`, `get_device_health`, `capture_egocentric_frame`, `detect_operator_gesture`, `speak_to_operator`, `run_sop_inspection`, and `verify_audit_bundle`.

### ROS 2 Bridge (`rclpy` + Pure-Python Dry-Run)

```bash
# Dry-run without ROS 2 installed (prints serialized ROS 2 message payloads)
regoggles-copilot ros2-bridge --mock --dry-run --ticks 2

# Live rclpy publisher (inside a sourced ROS 2 Humble/Jazzy workspace)
regoggles-copilot ros2-bridge --url http://127.0.0.1:8765 --rate-hz 5.0
```

Published topics:
- `/regoggles/imu/data_raw` (`sensor_msgs/msg/Imu`)
- `/regoggles/camera/image_raw/compressed` (`sensor_msgs/msg/CompressedImage`)
- `/regoggles/tof/range` (`sensor_msgs/msg/Range`, published when `tofd` is present)
- `/regoggles/copilot/alerts` (`std_msgs/msg/String`, JSON payload)

---

## Repository Structure

```text
regoggles-copilot/
├── .github/workflows/ci.yml          # Automated pytest, Node JS syntax check, doctor & offline demo CI
├── docs/
│   ├── ARCHITECTURE.md               # 2-tier compute split, /v1/call mapping & safety boundary
│   ├── QUICKSTART_60S.md             # 60-second showcase recording script + Day-1 A1011 hardware swap
│   └── EARLY_BUILDER_APPLICATION.md  # Seeed Early Builder pitch, Discord summary & X/Twitter post
├── sops/
│   ├── electrical_panel_loto.yaml    # 4-step Electrical Cabinet LOTO checklist
│   ├── cnc_pre_shift_safety.yaml     # 2-step CNC workcell pre-shift checklist
│   └── warehouse_forklift_walkaround.yaml  # 3-step Warehouse Forklift pre-shift walkaround
├── src/regoggles_copilot/
│   ├── protocol.py                   # /v1/call, regoggles.api manifest, session.json, .rgimu
│   ├── mock_gateway.py               # FastAPI mock regogglesd daemon (HTTP + WS /v1/events)
│   ├── sdk.py                        # Typed Python client with dynamic capability discovery
│   ├── imu_gestures.py               # Deterministic NumPy 6-axis nod / shake / impact classifier
│   ├── voice_intents.py              # Zero-dep offline WQ7036AX frontline voice intent parser
│   ├── safety_npu.py                 # Tier-0 frame sharpness/luma gate & thermal governor
│   ├── vlm.py                        # Offline rule VLM + OpenAI-compatible/Ollama VLM client
│   ├── sop_engine.py                 # YAML SOP engine, SHA-256 audit chain & report generator
│   ├── sop_builder.py                # Plain-English YAML SOP generator with schema round-trip checks
│   ├── cockpit.py                    # Live Web Cockpit backend (/cockpit + /cockpit/api/*)
│   ├── cockpit_ui.html               # Zero-CDN Simple/Engineer cockpit, walkthrough, audit & MCP UI
│   ├── cli.py                        # Unified CLI (start, doctor, new-sop, mcp-config, parse-voice...)
│   └── bridges/
│       ├── mcp_server.py             # FastMCP server (7 tools) for AI agent integration
│       └── ros2_bridge.py            # ROS 2 rclpy bridge + pure-Python dry-run emitter
└── tests/                            # End-to-end unit, cockpit, UX & integration test suite
```

---

## Safety & Evaluation Disclaimer

> **Advisory Decision-Support Only:** All vision, NPU, VLM, IMU, voice, and ToF checks in `regoggles-copilot` provide **0 PL/SIL advisory guidance only**. They never replace certified PPE, Lockout/Tagout voltage verification meters, physical machine guarding, or hardwired ISO 13850 emergency stops. Per Seeed Studio's Early Builder Program notice, first-batch UV light-cured evaluation units carry **no protective eyewear certification** and are for non-hazardous evaluation only.

## License

Apache-2.0 — see [LICENSE](LICENSE).
