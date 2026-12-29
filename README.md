# reGoggles Copilot

**Hands-Free Industrial AI Copilot & Safety Assistant for [Seeed Studio reGoggles (Model A1011)](https://github.com/Seeed-Studio/reGoggles)**

Built for the **Seeed Studio reGoggles Early Builder Program (Community Builder Track, Dec 24, 2026 – Jan 20, 2027)**.

---

## Why This Exists

Seeed Studio **reGoggles A1011** pairs an **Allwinner V881M3-WB2** (Linux 6.6 / OpenWrt, **1 TOPS NPU**, 128 MB DDR3, 64 GB eMMC, RAW-domain EIS) with a **Wuqi-Micro WQ7036AX** always-on Bluetooth audio co-processor, a **12 MP RGB camera**, **6-axis IMU**, **3 microphones**, **2 speakers**, and open **MIPI/ToF expansion interfaces**—intentionally without an optical HUD so frontline workers keep a clear view.

**reGoggles Copilot** turns that screenless form factor into a rugged, hands-free workflow assistant:

- **Voice + 6-Axis IMU Confirmation:** Spoken prompts play through `audiod`, while a deterministic NumPy signal processor decodes **head nod (`confirm`)**, **head shake (`reject/repeat`)**, and **sudden impact (`safety alert`)** from `sensord`—reliable even on 95 dB factory floors.
- **Thermal-Aware 2-Tier Edge Pipeline:** Local Tier-0 frame quality gating + a `sysd` thermal governor that automatically steps streaming down (`1080p_eis` → `720p_eis` → `keyframe_only`) before sealed temple arms overheat, paired with pluggable Tier-1 VLM verification (offline deterministic mode or Ollama/vLLM/OpenAI-compatible vision endpoints).
- **Tamper-Evident Synchronized Audit Bundles:** Every SOP run writes a reGoggles-compatible `session.json` + `.rgimu` 6-axis IMU track + JPEG keyframes + an append-only **SHA-256 hash-chained `audit_log.jsonl`** + `report.md`.
- **Develop Today Before Units Ship:** Includes **`regoggles-mock`**, a FastAPI mock of `regogglesd` implementing `POST /v1/call`, `api.manifest` (`regoggles.api`), WebSocket `/v1/events`, synthetic scenes, and 6-axis IMU waveforms.
- **First-Class Open Ecosystem Bridges:** Ships with an official **MCP server** (`regoggles-mcp`) and a **ROS 2 bridge** (`sensor_msgs/Imu`, `CompressedImage`, `Range`, `std_msgs/String`).

---

## Quick Start

```bash
# 1. Install in editable mode
pip install -e ".[dev]"

# 2. Launch the Live Web Cockpit UI (egocentric feed, 6-axis IMU canvas, WS /v1/events & 60s Showcase)
regoggles-copilot cockpit --port 8765
# Open http://127.0.0.1:8765/cockpit

# 3. Or run the headless offline LOTO inspection demo in the terminal
regoggles-copilot demo --output-dir ./sessions

# 4. Try injecting a live hazard or high temple temperature (47 °C)
regoggles-copilot demo --simulate-hazard --output-dir ./sessions
regoggles-copilot demo --simulate-thermal --output-dir ./sessions

# 5. Run the full test suite
pytest -v
```

### Run Against Live Hardware (or Separate Mock Gateway)

Start the standalone mock gateway on port `8765`:

```bash
regoggles-mock --host 127.0.0.1 --port 8765
```

Then point the CLI, MCP server, or ROS 2 bridge at it (or swap in your real reGoggles A1011 IP when hardware arrives):

```bash
# Run an SOP against the gateway
regoggles-copilot run-sop --sop sops/electrical_panel_loto.yaml --url http://127.0.0.1:8765 --auto-nod

# Verify the SHA-256 audit chain offline
regoggles-copilot verify-audit --session-dir ./sessions/<session_id>

# Start the MCP server (set REGOGGLES_MOCK=1 for embedded mock mode)
REGOGGLES_MOCK=1 regoggles-mcp

# Dry-run the ROS 2 telemetry bridge without needing rclpy installed
regoggles-copilot ros2-bridge --mock --dry-run --ticks 2
```

---

## Repository Structure

```text
regoggles-copilot/
├── docs/
│   ├── ARCHITECTURE.md               # 2-tier compute split, /v1/call mapping & safety boundary
│   └── EARLY_BUILDER_APPLICATION.md  # Ready-to-submit Seeed Early Builder pitch & 6-week roadmap
├── sops/
│   ├── electrical_panel_loto.yaml    # 4-step Electrical Cabinet LOTO checklist
│   └── cnc_pre_shift_safety.yaml     # 2-step CNC workcell pre-shift checklist
├── src/regoggles_copilot/
│   ├── protocol.py                   # /v1/call, regoggles.api manifest, session.json, .rgimu
│   ├── mock_gateway.py               # FastAPI mock regogglesd daemon (HTTP + WS /v1/events)
│   ├── sdk.py                        # Typed Python client with dynamic capability discovery
│   ├── imu_gestures.py               # Deterministic NumPy 6-axis nod / shake / impact classifier
│   ├── safety_npu.py                 # Tier-0 frame sharpness/luma gate & thermal governor
│   ├── vlm.py                        # Offline rule VLM + OpenAI-compatible/Ollama VLM client
│   ├── sop_engine.py                 # YAML SOP engine, SHA-256 audit chain & report generator
│   ├── cockpit.py                    # Live Web Cockpit backend (/cockpit + /cockpit/api/*)
│   ├── cockpit_ui.html               # Zero-CDN interactive telemetry dashboard & 60s showcase
│   ├── cli.py                        # Unified CLI entry point
│   └── bridges/
│       ├── mcp_server.py             # FastMCP server for AI agent integration
│       └── ros2_bridge.py            # ROS 2 rclpy bridge + pure-Python dry-run mode
└── tests/                            # End-to-end unit & integration test suite
```

---

## Safety & Evaluation Disclaimer

> **Advisory Decision-Support Only:** All vision, NPU, VLM, IMU, and ToF checks in `regoggles-copilot` provide **0 PL/SIL advisory guidance only**. They never replace certified PPE, Lockout/Tagout voltage verification meters, physical machine guarding, or hardwired ISO 13850 emergency stops. Per Seeed Studio's Early Builder Program notice, first-batch UV light-cured evaluation units carry **no protective eyewear certification** and are for non-hazardous evaluation only.

## License

Apache-2.0 — see [LICENSE](LICENSE).
