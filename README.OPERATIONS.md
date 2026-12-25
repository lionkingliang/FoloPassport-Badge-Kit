# FoloPassport Voice Input & Badge Operations Guide

[English](README.OPERATIONS.md) | [简体中文](README.OPERATIONS_ZH.md) | [Project README](README.md)

> Updated: 2026-12-19 | Applies to: this Windows 10 machine, repository `D:\AI-passport-build\ai-passport`, branch `feature/badge-cardbox`
> Related: speech models and the whisper.cpp toolchain are documented in [README.VOICE_MODELS.md](README.VOICE_MODELS.md); the machine-local Whisper quick reference is outside the repo at `D:\AI-passport-build\WHISPER_LOCAL_AGENT_GUIDE.md`.

This is the day-to-day operations and troubleshooting manual: where everything lives, how to start/stop, how to change configuration, how to build and flash firmware, how to read logs, how to diagnose failures, and how to roll back. For a fresh deployment or a new machine, check sections 1, 4 and 6 first.

> ⚠️ Branch `feature/badge-cardbox` currently has substantial uncommitted work from a parallel development line (badge card box, hotspot web editor, NFC write content). Some features are still changing and have not been merged or accepted. Read section 11 before operating.

## 1. Quick reference

| Purpose | Location | Notes |
| --- | --- | --- |
| Workspace | `D:\AI-passport-build` | The old `D:\自开发` no longer exists |
| Repository | `D:\AI-passport-build\ai-passport` | Firmware + desktop tools |
| Voice client (exe) | `tools\pc_bridge\dist\FoloPassport-Voice.exe` | Single-file, no console window; `config.json` and `gui.log` live beside it |
| Voice client (source) | `tools\pc_bridge\gui.py`; launcher `tools\pc_bridge\start_gui.bat` | Config: `tools\pc_bridge\config.json` |
| Badge + voice client (exe) | `build\desktop-exe\FoloPassport-Badge.exe` | Copy `config.example.json` to `config.json` beside it; self-check writes `selfcheck.log` |
| Badge + voice client (source) | `tools\pc_badge\gui.py` | Config: `tools\pc_badge\config.json` (contains keys, not tracked) |
| Merged firmware (latest build) | `build\FoloToy-AI-Passport-full.bin` | **Overwritten by builds/branches — verify SHA-256 before flashing** |
| Firmware archives | `build\firmware\<sha256>\` (full.bin, ELF, MAP, manifest.json) | For rollback and provenance |
| Voice-only firmware archive (older) | `build\firmware\ad046d27c80963a3978c0e01774f8f3688b8b83f1961096709db70780082a7af\FoloToy-AI-Passport-full.bin` | 2,065,200 bytes; no badge features |
| Speech tools & models | `D:\whisper\` | Must stay on a pure-ASCII path; do not move/rename |
| Saved recordings | `D:\whisper\recordings\` | One WAV per recording; clean up as needed |
| Project virtualenv | `.venv\` | Installed: bleak, opencc, esptool, pyserial, pystray, pillow, pyinstaller |
| ESP-IDF environment | `D:\esp\esp-idf-v5.5.3` | 5.5.3; commands in section 6 |

## 2. Architecture

```text
FoloPassport device (ESP32-C3, 8 MB Flash)
  │  BLE GATT: FoloPassport-Mic (16 kHz / 16-bit mono, IMA ADPCM stream)
  ▼
PC client (FoloPassport-Voice.exe or FoloPassport-Badge.exe)
  ├─ Decode ADPCM → temporary WAV (optionally archived to D:\whisper\recordings)
  ├─ Local whisper.cpp recognition (default: CUDA + large-v3-turbo; CPU + small fallback)
  ├─ OpenCC t2s + optional DeepSeek/OpenAI-compatible polish (with hotword correction)
  ├─ Auto-paste into the focused window + send text back to the device screen
  └─ Top button = simulated Enter; long-press bottom button = simulated Ctrl+Z
```

- On this branch the device also provides the **badge card box** (default home screen) and **voice input** as a sub-feature. Badge mode does not advertise BLE; BLE `FoloPassport-Mic` starts only after entering Voice Input from the function menu and stops when leaving voice mode.
- Badge **Hotspot mode** starts Wi-Fi AP `FoloBadge` (password `73915284`, admin page `http://192.168.4.1`). Hotspot mode and voice mode never run at the same time.
- The voice client uses no Wi-Fi/Internet; recognition and polish happen on the PC according to client config. API keys only live in local config files.

## 3. Daily operations

### 3.1 Start, background and exit (PC)

- Double-click `tools\pc_bridge\dist\FoloPassport-Voice.exe` (or `build\desktop-exe\FoloPassport-Badge.exe`). No black console window appears.
- **Closing the window hides it to the system tray**; the app keeps running and keeps its BLE connection. Tray icon (blue microphone) menu: `显示主窗口` (show window), `退出` (exit). To really quit, use the tray menu's Exit.
- Double-clicking again does not open a second instance: it brings the existing window back (single-instance ports: voice client `47653`, badge client `47654`; they can run side by side).
- Closing or exiting is blocked while flashing is in progress.
- Run from source:
  ```bat
  cd /d D:\AI-passport-build\ai-passport
  tools\pc_bridge\start_gui.bat
  :: or with the virtualenv
  .venv\Scripts\python.exe tools\pc_bridge\gui.py
  ```
- Reinstall dependencies (system Python is PEP 668 protected; do not `pip install` into it):
  ```bat
  .venv\Scripts\pip install -r tools\pc_bridge\requirements.txt
  ```

### 3.2 Device controls

| Screen | Action | Behavior |
| --- | --- | --- |
| Badge home | Click OK | Open function menu (Voice Input / Hotspot / Settings) |
| Function menu | Up/Down select, click OK; long-press OK goes back | — |
| Enter "Voice Input" | Select in menu | Starts BLE advertising as `FoloPassport-Mic` |
| Voice input | Hold OK ≥ 0.5 s, release | Auto-upload; shorter presses are discarded with a "too short" hint |
| Voice input | Click / long-press Up | Tell PC to press Enter / disconnect PC (re-advertises) |
| Voice input | Click / double-click / long-press Down | Clear screen / next page for long results / tell PC to undo (Ctrl+Z) |
| Voice input | Double-click OK | Leave voice mode, stop BLE, return to badge home |
| Settings | Up/Down select, OK cycles value; long-press OK goes back | Screen-off timeout, brightness; saved to NVS immediately |
| Any screen | Idle until screen-off timeout | Backlight off; any key only wakes the screen (no action) |

### 3.3 Client pages

- **Voice Input**: top "开始聆听 / 停止聆听" button; status card shows connection, recording timer and stage (recognizing → polishing); recognized text and history below (double-click to copy).
- **Settings**: ASR engine (OpenAI-compatible endpoint or local command), device name, auto-paste, text polish (URL, key, model, prompt) and hotwords. "保存设置" writes the config file; saving while running reconnects with the new settings.
- **Flash Firmware**: pick serial port (ESP32 USB preferred) and merged firmware (default mirror / browse), verify size and SHA-256, confirm, then writes from `0x0` and reboots; output streams into the log page.
- **Badge Cards** (badge client only): put the device into Hotspot mode and connect the PC to `FoloBadge`, set device URL (default `http://192.168.4.1`), click "读取设备" to read/write cards, switch displayed card, change timeout/brightness; or edit/import/export `badge_cards.json` offline and sync in bulk.
- **Log**: runtime log, mirroring `gui.log`.

## 4. Configuration and credentials

**Two config locations exist — make sure you edit the one the running app uses:**

| How it runs | Config file | Log file |
| --- | --- | --- |
| `tools\pc_bridge` from source | `tools\pc_bridge\config.json` | `tools\pc_bridge\gui.log` |
| `tools\pc_bridge\dist\FoloPassport-Voice.exe` | `tools\pc_bridge\dist\config.json` | `tools\pc_bridge\dist\gui.log` |
| `tools\pc_badge` from source | `tools\pc_badge\config.json` | `tools\pc_badge\gui.log` |
| `build\desktop-exe\FoloPassport-Badge.exe` | `config.json` beside the exe (copy from `config.example.json`) | `gui.log` beside the exe |

- Packaged exes are **portable**: config, logs and self-check output are read/written next to the exe.
- Saving in the Settings page preserves comment keys such as `_说明`. If a config was edited externally while an old GUI window was open, saving there can overwrite it — restart the client after external edits.
- Common fields:

| Field | Meaning |
| --- | --- |
| `device_name` | BLE advertised name, default `FoloPassport-Mic` (must match firmware) |
| `service_uuid` | BLE service UUID `5a1b0001-7c3e-4f2a-9b6d-1a2b3c4d5e6f` |
| `auto_paste` | Auto-paste result into the focused window |
| `save_audio_dir` | Where recording WAVs are archived (`D:/whisper/recordings` on this machine) |
| `hotwords` | Comma-separated proper nouns; used by polish to fix homophone errors |
| `asr.engine` | `command` (local whisper-cli) or `openai` (OpenAI-compatible `/audio/transcriptions`) |
| `asr.command` | Local command template; `{wav}` is the recording placeholder |
| `asr.to_simplified` | Traditional→Simplified via OpenCC t2s (default on) |
| `asr.timeout_s` | Recognition timeout; scales up automatically with recording length |
| `polish.enabled` / `base_url` / `model` / `prompt` | Post-recognition polish; falls back to raw text on failure |
| `polish.api_key` | Polish key; if empty, read from `DEEPSEEK_API_KEY` or `VOICE_BRIDGE_POLISH_API_KEY` |

- **Secrets**: `config.json` holds API keys and is gitignored; `tools/pc_bridge/dist/` and `build/` are ignored too. **Never commit, zip/share the `dist` directory, or paste `config.json` into chat.** When `asr.api_key` is empty, `VOICE_BRIDGE_API_KEY` / `OPENAI_API_KEY` are used. The GUI strips an accidentally pasted `api:` prefix on save.
- Back up `config.json` by copying it to a safe place (when moving machines, migrate the exe, config and `D:\whisper` together).

## 5. Speech toolchain operations (`D:\whisper`)

Default config (CUDA GPU, verified on the RTX 5070 Ti):

```text
D:/whisper/cuda/Release/whisper-cli.exe -m D:/whisper/models/ggml-large-v3-turbo-q5_0.bin
  -l zh -nt -np -f {wav}
  --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

CPU fallback (if VRAM/CUDA is unavailable or faster response is preferred — replace `asr.command` in Settings):

```text
D:/whisper/bin/Release/whisper-cli.exe -m D:/whisper/models/ggml-small-q5_1.bin
  -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f {wav}
  --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

- Models: `ggml-small-q5_1.bin` (190 MB, CPU ~1.2 s for 6.36 s audio); `ggml-large-v3-turbo-q5_0.bin` (574 MB, GPU ~0.76 s; CPU ~12 s).
- Measured end-to-end: ~0.7 s recognition + ~0.5–1.2 s polish.
- **First CUDA launch is slow** (~37 s on this machine) because CUDA 12.4 performs PTX JIT compilation for the RTX 5070 Ti (Blackwell). Later launches are cached (~0.6–0.8 s); it can happen again on a new machine or after clearing caches.
- Confirm GPU use by running `whisper-cli.exe` once and checking for `ggml_cuda_init: found 1 CUDA devices`, `loaded CUDA backend` and `use gpu = 1` in the output.
- **Pure-ASCII paths only**: `whisper-cli.exe` crashes on non-ASCII paths (exit code `0xC0000409` / 3221226505). Temporary WAVs must not sit under a non-ASCII parent either.
- Model downloads, checksum verification, switching and Python reuse examples are in [README.VOICE_MODELS_ZH.md](README.VOICE_MODELS_ZH.md).
- `D:\whisper\recordings\` grows over time; prune old files as needed, keeping recent ones while diagnosing quality (the log shows "收到录音 X 秒（丢帧 Y）").
- Edit hotwords and polish prompt in the client Settings page and save. Polish failure is logged as "润色失败（Xs），使用原始识别结果" and the raw recognition text is still pasted.

## 6. Firmware build, verification and flashing

### 6.1 Build environment on this machine

- ESP-IDF 5.5.3 at `D:\esp\esp-idf-v5.5.3`; helpers under `D:\tools` (`cc` wraps zig cc, `python3` points to the IDF Python environment).
- Static checks / build (Git Bash):
  ```bash
  cd /d/AI-passport-build/ai-passport
  PATH=/d/tools:$PATH CC=/d/tools/cc PYTHONUTF8=1 bash tools/validate.sh --static
  PATH=/d/tools:$PATH CC=/d/tools/cc PYTHONUTF8=1 bash tools/validate.sh --firmware
  ```
- Notes:
  - `D:\tools\run_validate.sh` still uses the old path `D:\自开发\ai-passport` and is stale; use the commands above.
  - The project path is now pure ASCII; keeping `PYTHONUTF8=1` and `IDF_CCACHE_ENABLE=0` is harmless.
  - `--firmware` does a full build every time and archives the verified merged image to `build/firmware/<sha256>/`.
- PC-side tests alone: `.venv\Scripts\python.exe tests\test_pc_bridge.py` (or `tests\test_pc_badge.py`).

### 6.2 Artifacts and version checks

- Merged images are flashed from `0x0` and must contain the partition-table magic `0xAA 0x50` at `0x8000`. The Flash page verifies this and shows size and SHA-256; app-only images are rejected.
- Verify SHA-256 matches the archive directory name before flashing:
  ```bash
  sha256sum build/FoloToy-AI-Passport-full.bin
  ls build/firmware/
  ```
- **Images overwrite each other**: `build\FoloToy-AI-Passport-full.bin` is a shared output overwritten by branch switches and concurrent builds. Known versions:

| Size (bytes) | SHA-256 | Description |
| --- | --- | --- |
| 2,065,200 | `ad046d27c80963a3978c0e01774f8f3688b8b83f1961096709db70780082a7af` | Full voice-input firmware (settings/screen-off/brightness/hotwords/pagination); previously flashed to the device; **no** badge features |
| 2,604,816 | `ac943ead0e460270ac54e7cd99d309a9e897648d9e72fea7c21f91a6c975564a` | Current branch build (badge + voice sub-feature) at 14:36; sources changed afterwards — **rebuild and verify a new hash before flashing** |

### 6.3 Flashing

- **Recommended: client "Flash Firmware" page**
  1. Plug in the device (data cable, powered on), click refresh, choose the port tagged `[ESP32 USB]` (e.g. `COM3`).
  2. Check the image path; if `build\FoloToy-AI-Passport-full.bin` is not the intended version, browse to the archived `FoloToy-AI-Passport-full.bin`.
  3. Verify size and SHA-256 → "开始烧录" → confirm overwrite + reboot → wait for `Hash of data verified` and success.
  - The client stops BLE listening automatically; do not unplug or close the window during flashing.
- **Manual esptool (equivalent)**:
  ```bat
  .venv\Scripts\python.exe -m esptool --chip esp32c3 --port COM3 ^
    --before default-reset --after hard-reset ^
    write-flash 0x0 build\FoloToy-AI-Passport-full.bin
  ```
  Flashing overwrites existing Flash content (cards, images, NVS settings depending on the image) and reboots; back up any needed card data first.
- **Post-flash acceptance**: (1) serial log shows app boot and BLE advertising; (2) device screen renders normally; (3) client connects after entering the right mode (voice/hotspot); (4) hold OK and speak once — verify recognition, polish, paste and device display; (5) test Up send, long-press Down undo, Down clear / double-click paging.

## 7. Logs, self-checks and health checks

- **GUI log page**: last ~800 lines; also appended to `gui.log` (beside the exe/source; cleared before writing once it exceeds 512 KB).
- Key log lines: `识别原文（Xs）: …`, `润色结果（Xs）: …`, `最终文本（Xs，已润色）: …`, `已识别并粘贴到当前窗口（…）`, `润色失败（Xs），使用原始识别结果: …`, `收到录音 X 秒（丢帧 Y）`, `设备消息: SEND/UNDO`.
- **Packaged self-checks**:
  ```bat
  :: Voice client — writes selftest.json beside the exe; ok=true means deps/paths/OpenCC/esptool data/in-process flashing are fine
  tools\pc_bridge\dist\FoloPassport-Voice.exe --selftest
  :: Badge client — writes selfcheck.log beside the exe, last line RESULT: PASS
  build\desktop-exe\FoloPassport-Badge.exe --selfcheck
  ```
- **Host tests**: `tests\test_pc_bridge.py` (protocol, ADPCM, ASR, polish, GUI, frozen paths, in-process esptool), `tests\test_pc_badge.py`, `tests\test_font_coverage.py`.
- **Routine health checklist**: battery and screen OK → voice mode advertises BLE → client connects → recognition latency normal (GPU ~0.7 s; sudden slowdown means CPU fallback) → paste/send/undo work → tray persistence works.

## 8. Troubleshooting

| Symptom | Likely cause | Action |
| --- | --- | --- |
| Device shows "识别失败" | PC ASR not configured / service down / wrong config file | Read the GUI log error; confirm `asr.engine` and `asr.command` paths exist (`D:\whisper\...`); confirm you edited the `config.json` used by the running app |
| Black console window flashes during recognition | Older client build without hidden subprocess flag | Use the current build (`asr.py` sets `CREATE_NO_WINDOW`) and restart the client |
| Recognition is slow | CPU model / low threads / GPU not loaded | Point config to `D:/whisper/cuda/Release/whisper-cli.exe` and turbo model; check GPU lines from one CLI run; first CUDA run is slow due to PTX JIT |
| Output is Traditional Chinese | Missing simplified prompt or OpenCC unavailable | Keep `asr.to_simplified` on and `--prompt "...Simplified Chinese."`; run exe `--selftest` and check `opencc_t2s` |
| Proper nouns always wrong (e.g. 烧录→烧乌) | Model homophone error, hotwords missing | Add correct spellings to Settings hotwords with polish enabled; larger model (turbo on GPU) is the default |
| First 0.5 s swallowed / dropped words | Sub-0.5 s threshold; BLE/queue issue | Hold before speaking for ≥0.5 s; check "收到录音 X 秒（丢帧 Y）"; listen to `D:\whisper\recordings` WAV to tell capture vs transport issues |
| Result pasted but device lacks full text | Device write-back cap ~1000 bytes (~330 CJK chars) | Paging covers what was sent; rely on the PC text for very long input |
| Up does not send / long-press Down does not undo | Foreground window lacks Enter/Ctrl+Z support, or focus is elsewhere | Focus the target window first; check log for `设备消息: SEND/UNDO`; undo only applies to just-pasted, unsent text |
| Device not found / cannot connect | Device still on badge home (voice mode not entered, no BLE) / BT busy / stale link | Enter "Voice Input" from the device function menu; long-press Up to disconnect and reconnect; Stop then Start listening in client |
| App disappears after closing window | Old client build | Current build hides to tray on close; quit only via tray Exit |
| Double-click does nothing / duplicate windows | Existing background instance (single-instance) | Tray → Show window; check ports 47653/47654 |
| Saved settings have no effect | Edited the wrong config file; old window overwrote it | Restart the client; verify the config path (section 4 table); save again |
| Flash fails / no serial port | Charge-only cable, port busy, wrong COM, non-merged image, esptool dependency issue | Replug and refresh ports; close port holders; ensure `build\...\full.bin` passes validation; read log; rebuild exe and run `--selftest`/`--selfcheck` |
| "Flash dependencies not ready" | Source mode missing esptool/pyserial, or exe not bundled properly | `.venv\Scripts\pip install -r tools\pc_bridge\requirements.txt` or refresh the exe |
| `whisper-cli` crashes (0xC0000409) | Non-ASCII path | Keep tools, models and temp WAVs on pure-ASCII paths (e.g. `D:\whisper`) |
| Chinese renders as boxes/garbled | Font lacks new glyphs | Run `tests/test_font_coverage.py`; update font coverage when firmware adds Chinese text |
| Firmware build fails (cc not found / old path) | `CC`/`PATH` not set; stale `D:\tools\run_validate.sh` | Use section 6.1 commands; do not run the old `run_validate.sh` |
| Docs/config still mention `D:\自开发` | Workspace moved | New paths: `D:\AI-passport-build` / `D:\AI-passport-build\ai-passport` |

## 9. Change and release flow (recommended)

1. **Firmware change**: develop on a branch → `validate.sh --static` → `validate.sh --firmware` → record new image SHA-256 and archive → flash → on-device acceptance → update the known-versions table above.
2. **PC client change**: run `tests\test_pc_bridge.py` → `.venv\Scripts\python.exe tools\pc_bridge\build_exe.py` → confirm `dist\config.json` → keep a backup of the previous exe → start, verify, run `--selftest`.
3. **Config/prompt change**: edit and save in the GUI and test (log should show polished output), then mirror into the other `config.json` if both clients need it; never commit a config containing keys.
4. **Before committing**: `git status --short` must contain only your change; the workspace may hold uncommitted files from the parallel line — **do not mix, commit, or clean up other people's changes**.
5. **Release record**: firmware hash, exe hash, test results and unverified items.

## 10. Backup and rollback

- **Config rollback**: restore the backup over the `config.json` beside the exe/source and restart. Copy the config before changing it.
- **Firmware rollback**: in the Flash page click Browse and select `build\firmware\<old-sha256>\FoloToy-AI-Passport-full.bin` (e.g. `ad046d27…` to return to the voice-only build), verify SHA-256, flash from `0x0`.
- **Model rollback**: in Settings replace `asr.command` with the CPU command from section 5 (`bin/Release/whisper-cli.exe` + `ggml-small-q5_1.bin -t 12 -bs 1 -bo 1 -nf`) and save.
- **Exe rollback**: keep the previous `FoloPassport-Voice.exe` plus its `config.json`; restore the whole set into `dist` when needed.
- **Do not delete** `D:\whisper` (tools, models, recordings); if lost, re-download and verify per [README.VOICE_MODELS_ZH.md](README.VOICE_MODELS_ZH.md).
- **Moving workspace/machine**: follow the section 1 path table, check absolute paths in `config.json` (`D:/whisper/...`), and update paths in the external guide `WHISPER_LOCAL_AGENT_GUIDE.md`.

## 11. Current state and caveats

- Branch `feature/badge-cardbox` is under parallel development: badge cards, hotspot web editor and NFC write content are uncommitted and still changing; `build/desktop-exe/` can change too. The current `build\FoloToy-AI-Passport-full.bin` (`ac943ead…`) may lag behind latest sources — rebuild before flashing.
- The voice-only archive `ad046d27…` remains under `build\firmware\`; that is what the device was running before. The current branch image includes badge features and changed key entry/exit for voice mode (see 3.2).
- Two PC clients coexist: `tools\pc_bridge` (voice) and `tools\pc_badge` (badge + voice); their configs and logs are separate — maintain whichever one is actually running.
- Anything not verified on real hardware is exactly that; refer to each delivery note. Do not treat firmware, hotspot web UI, NFC writing or BLE voice round-trip as accepted until tested on the device.
- Known boundaries: recordings shorter than 0.5 s are not sent; device text write-back caps around 1000 bytes; long recordings take proportionally longer to recognize; undo only covers just-pasted unsent text; badge hotspot and voice BLE are mutually exclusive.
