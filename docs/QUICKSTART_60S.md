# 60-Second Showcase Script & Day-1 reGoggles A1011 Hardware Swap

This guide has two practical playbooks:
1. **60-Second Video Recording Script** — show the complete hands-free industrial AI workflow in one clean take using `regoggles-mock` + `/cockpit`.
2. **Day-1 Real A1011 Hardware Swap Checklist** — switch from the mock gateway to physical Seeed Studio reGoggles A1011 glasses in minutes.

---

## Part 1: 60-Second Demo Recording Script

### Pre-Recording Setup (15 seconds before hitting Record)

```bash
pip install -e ".[dev]"
regoggles-copilot doctor
regoggles-copilot --open
```

- Set browser zoom to `100%` on a `1440×900` or `1920×1080` window (`http://127.0.0.1:8765/cockpit`).
- Confirm **Simple Mode** is active (default) and **Web Audio Chimes** is checked. Optionally check **Spoken Voice (TTS)** if you want live browser speech narration during the take.
- Optional shortcut: press `G` (or click **▶ 60s Showcase**) for an automated guided tour, **or** follow the live interactive beat sheet below for maximum clarity.

### Beat-by-Beat 60-Second Script

| Time | Action in Cockpit / Terminal | What Viewers See | Voiceover Cue |
|---|---|---|---|
| **0:00 – 0:08** | Show terminal startup banner from `regoggles-copilot --open`, then switch to `/cockpit` in **Simple Mode**. | Clean boxed CLI banner, zero-CDN live cockpit, green header pills (`1080p_eis`, `37.5 °C`, `ToF: 0.85 m`). | *"This is reGoggles Copilot — an open-source, screenless hands-free safety assistant built for Seeed Studio reGoggles A1011."* |
| **0:08 – 0:22** | Select `electrical_panel_loto.yaml` (or `warehouse_forklift_walkaround.yaml`) and click **▶ Start Step-by-Step SOP**. Press `N` (**Nod**) on Steps 1–2, then `S` (**Shake**) or `H` (**Hazard**) on Step 3 (or complete all steps with `N`). | Live egocentric `camerad` frames, progress bar advancing, `audiod` spoken prompt, peripheral LED changing green/amber/red, and instant hazard halt if `H` is pressed. | *"No HUD, no touchscreen: spoken prompts guide technicians step-by-step while 6-axis IMU head nods confirm steps and head shakes flag defects — even on 95 dB factory floors."* |
| **0:22 – 0:32** | Press `T` (**Thermal**) to simulate a `47.5 °C` sealed temple, then toggle **Engineer Mode** in the top bar. | Thermal governor steps stream profile down (`1080p_eis` → `keyframe_only`); Engineer Mode reveals the live **6-Axis IMU Waveform Canvas**, **WS `/v1/events`** stream, and **`api.manifest`** explorer. | *"When sealed temples warm up, the `sysd` thermal governor automatically throttles streaming to keyframes, and Engineer Mode exposes live 6-axis IMU waveforms and `/v1/events`."* |
| **0:32 – 0:46** | Click **📋 Report & Audit**, preview `report.md` and `session.json`, switch to **🛡️ Audit & Tamper Check**, and click **🛡️ Simulate 1-Byte Tamper Check**. | Rendered compliance report, synchronized `session.json`, and a side-by-side cryptographic proof where flipping 1 byte in a temp copy breaks the SHA-256 chain while the real log stays verified. | *"Every inspection exports a synchronized `session.json`, `.rgimu` track, Markdown report, and SHA-256 hash chain — flip a single byte and tamper detection catches it immediately."* |
| **0:46 – 0:55** | Close the drawer, type `how hot` or `start forklift` in the Voice/Text Command Bar (showing live WQ7036AX intent + confidence %), click **+ New SOP** to show the in-browser plain-English SOP builder, then click **⚡ Copy MCP Config**. | Unified `voice_intents.py` parser executes hands-free intent, **+ New SOP** creates & runs custom YAML checklists from presets or plain text without leaving `/cockpit`, and 1-click modal copies canonical MCP JSON for Claude Desktop, Cursor, and Antigravity. | *"It ships with a unified offline voice-intent command bar, an in-browser plain-English SOP builder, a ROS 2 bridge, and a 1-click MCP server."* |
| **0:55 – 1:00** | Show repo URL `github.com/craigm26/regoggles-copilot` (or terminal `regoggles-copilot doctor` all-green output). | Passing CI/doctor check and Apache-2.0 repo link. | *"Zero hardware needed to try today — clone, run `regoggles-copilot`, and swap in your A1011 on day one."* |

---

## Part 2: Day-1 Real reGoggles A1011 Hardware Swap Checklist

When your physical **Seeed Studio reGoggles (Model A1011)** unit arrives, no code changes are required to move from `regoggles-mock` to live hardware. Follow this checklist in order:

### 1. Connect & Point `REGOGGLES_URL` at the Glasses
- Connect your A1011 to the same Wi-Fi 6 subnet (or USB-C network link) as your edge host and note its `regogglesd` IP/port (for example `http://192.168.1.50:8765`).
- Export the target URL and run the built-in environment & live gateway health check:

```bash
export REGOGGLES_URL=http://<A1011_IP>:8765
regoggles-copilot doctor --url "$REGOGGLES_URL"
```

Confirm the **`Live A1011`** row switches from `[WARN]` to `[PASS]`.

### 2. Verify `api.manifest` Parity
- Inspect the live daemon's `api.manifest` (`POST /v1/call` with `{"object": "api", "method": "manifest", "params": {}}`) to confirm:
  - Core objects present: `camerad`, `audiod`, `sensord`, `sysd`, `iod`, `session`.
  - Optional MIPI ToF module (`tofd`): automatically used if advertised in `api.manifest`, and gracefully skipped if absent.
  - Record any method or schema differences so upstream adapters stay aligned with `Seeed-Studio/reGoggles`.

### 3. Run a Live SOP Inspection (Without `--auto-nod`)
- For real hardware, **omit `--auto-nod`** so `SopCopilotEngine` reads actual 6-axis IMU nod/shake gestures from `sensord`.
- To use a local Ollama/vLLM or OpenAI-compatible Vision-Language Model instead of the deterministic offline rule verifier, pass `--vlm openai-compat` and configure `OpenAICompatibleVLMVerifier` via `REGOGGLES_VLM_URL` (default `http://127.0.0.1:11434/v1`), `REGOGGLES_VLM_MODEL` (default `qwen2.5vl:7b`), and `REGOGGLES_VLM_API_KEY` (default `local-ollama`):

```bash
# Offline rule check against live device frames & real IMU
regoggles-copilot run-sop \
  --sop sops/electrical_panel_loto.yaml \
  --url "$REGOGGLES_URL" \
  --output-dir ./sessions

# Live VLM verification against local Ollama / vLLM / OpenAI-compatible API
regoggles-copilot run-sop \
  --sop sops/electrical_panel_loto.yaml \
  --url "$REGOGGLES_URL" \
  --vlm openai-compat \
  --output-dir ./sessions
```

### 4. Verify the Exported Audit Bundle
- Confirm `session.json`, `imu/track.rgimu`, JPEG keyframes, `report.md`, and the SHA-256 chain:

```bash
regoggles-copilot verify-audit --session-dir ./sessions/<session_id>
```

### 5. Switch MCP & ROS 2 Bridges to Live Hardware

```bash
# Print live MCP config for Claude Desktop / Cursor / Antigravity
regoggles-copilot mcp-config --url "$REGOGGLES_URL"

# Stream live IMU, compressed camera frames, ToF, and alerts into ROS 2
regoggles-copilot ros2-bridge --url "$REGOGGLES_URL" --rate-hz 5.0
```

### 6. Bench Calibration & Safety Checks Before Field Pilots
- **IMU Threshold Check:** Capture 10 real head nods, 10 head shakes, and normal walking motion into `.rgimu` tracks and confirm zero false positives in `ImuGestureClassifier`.
- **Thermal Envelope Soak:** Run a 15–30 minute continuous inspection loop while logging `sysd.health` (`temp_c`) and confirm `evaluate_thermal_policy` steps down smoothly (`1080p_eis` → `720p_eis` → `keyframe_only`) before temple discomfort.
- **Safety Boundary Reminder:** First-batch UV light-cured evaluation units carry **no protective eyewear certification** and are for non-hazardous bench evaluation only. All Copilot checks remain **0 PL/SIL advisory decision support**.
