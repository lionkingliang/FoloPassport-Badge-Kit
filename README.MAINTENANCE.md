# Badge Project Operations Guide (Client & Firmware Path Isolation)

[English](README.MAINTENANCE.md) | [简体中文](README.MAINTENANCE_ZH.md) | [Project README](README.md)

This guide documents the fix for "the old voice client flashed the badge firmware": it explains the boundary between the legacy voice-only client and this badge project (badge + voice sub-feature), artifact paths, build/flash steps, verification, and rollback.

> Scope: `D:\AI-passport-build\ai-passport` (branch `feature/badge-cardbox`)
> Related: `README.md` (features and build), `README.OPERATIONS_ZH.md` (day-to-day machine operations), `README.VOICE_MODELS_ZH.md` (speech toolchain)

## 1. Boundary Between the Two Product Lines (Do Not Mix Paths)

| Project | Client source | Client exe | Default firmware (**must stay separate**) |
| --- | --- | --- | --- |
| Legacy voice-only project | `tools/pc_bridge/` | `tools/pc_bridge/dist/FoloPassport-Voice.exe` | `build/FoloToy-AI-Passport-full.bin` (voice-only) |
| Badge project (this one) | `tools/pc_badge/` | `build/desktop-exe/FoloPassport-Badge.exe` | `build/pc_badge/FoloToy-AI-Passport-full.bin` (badge + images + hotspot web editor) |

**Core rules:**

1. Badge builds/validation must never write to `build/FoloToy-AI-Passport-full.bin`; that path is reserved for the legacy voice client and voice firmware.
2. The badge client (source and `FoloPassport-Badge.exe`) only reads `build/pc_badge/FoloToy-AI-Passport-full.bin` (or a same-named file next to the exe). It never reads the shared root `build/` file.
3. The legacy voice client (source and `FoloPassport-Voice.exe`) reads `build/FoloToy-AI-Passport-full.bin`. Do not add badge features to `tools/pc_bridge` or change its default firmware path.
4. Before flashing, check the firmware filename, size and SHA-256 on the client's flash page.

## 2. Current Artifacts (2026-12-21)

| Artifact | Path | Size | SHA-256 (first 16) | Notes |
| --- | --- | --- | --- | --- |
| Voice-only firmware | `build/FoloToy-AI-Passport-full.bin` | 2,065,200 B | `ad046d27c80963a3…` | Restored from legacy archive `build/firmware/ad046d27…/`; manifest version `5634f42-dirty`; no badge feature |
| Badge firmware (latest) | `build/pc_badge/FoloToy-AI-Passport-full.bin` | 2,633,744 B | `6255ff3704…` | New badge UI (dark-emerald full-screen badge: personal card portrait/name/dept/role, contact custom fields, legacy types retained); top-left two-line date/time/lunar status area (date, 12/24h time and lunar selectable; battery shifted right; content shifted down); BLE sync channel active in badge mode (text cards/settings/time over BLE, BLE paused in hotspot mode); mobile web settings checkboxes fixed; BLE audio throughput fix; fixed residual badge text / brief card-switch freeze (deferred selection NVS write to avoid Flash contention with image mapping, cached image slot mappings, full-screen redraw on card switch); fixed badge-vs-voice BLE connection contention (entering voice mode disconnects an existing badge-sync connection and re-advertises for the voice client, while an already-connected voice client is kept and its connected state synced); fixed badge-build voice recording failing immediately on OK press (ESP_ERR_NO_MEM: internal RAM after resident BLE was insufficient for I2S DMA): voice/audio init now runs before BLE starts, TX stream buffer 16KB->8KB, partial init failures clean up so retry works; added device-side translation toggle: double-click UP in voice screen toggles translate on/off with a mode hint, reports `TRANS:1/0` over BLE control and accepts the client's synced toggle; fixed frozen UI/unresponsive keys/missing BLE time display after switching to an image card: removed `clip_corner` on the media container so LVGL no longer allocates a full ARGB8888 rounded-clip layer (internal heap cannot satisfy it after resident BLE + audio pre-init, causing an endless render retry loop that starves IDLE and triggers the task watchdog); the desktop client and mobile web editor now bake rounded-corner pixels into uploaded images using the device screen gradient, so images keep rounded corners without any LVGL clipping layer; full hash `6255ff370404425c4165d67faa64f0f65806ea5ae651a1a94f661a54865aa6a0` |
| Badge firmware archive | `build/firmware/6255ff37…/` | — | — | ELF/MAP/manifest debug and trace artifacts |
| Voice client exe | `tools/pc_bridge/dist/FoloPassport-Voice.exe` | 25,141,133 B | `571708abb3daac4d…` | Legacy voice client; config/log in its own directory |
| Badge client exe | `build/desktop-exe/FoloPassport-Badge.exe` | 41,442,698 B | `a7d2f561a7b5008d…` | Badge + voice client (new badge editor: portrait cropping, contact custom fields, type tags; device settings include date/time/lunar display options with automatic clock sync; connection mode selector defaults to BLE sync without hotspot, hotspot HTTP still available; "连接设备" connect button establishing a persistent BLE link; multi-device binding: remembers the first connected device address in config.json `device_address`, shows a chooser (name/address/RSSI) when several same-name devices are found, displays the bound device on the badge page with "更换设备"/"解除绑定", shared by badge and voice listening; starting voice listening automatically releases the persistent badge BLE link to avoid contention with voice BLE (it does not auto-reconnect after stopping); responsive layout: narrow window stacks the three columns into one scrollable column and shortens header subtitle; background callbacks now use the event queue; BLE sync covers text cards/settings/time, image upload stays hotspot-only), portable; supports `--selfcheck`; includes resident whisper-server + dynamic audio_ctx, with the Chinese prompt sent per request (legacy English prompt is replaced automatically to fix Chinese speech being recognized as English); device HTTP requests bypass system proxy and report the concrete connection failure reason (`连接超时` / `连接被拒绝` / `网络不可达`); settings page exposes resident whisper-server enable switch (asr.server.enabled) and idle timeout (idle_timeout_s), plus "auto-detect local ASR tools" (probes program-dir whisper\ or D:\whisper, prefers CUDA + large-v3-turbo when a GPU is available, else CPU + small-q5_1, and fills the recognition command) and "test recognition" button (runs test_tts.wav through the current config to verify the pipeline); settings page adds a "Models & acceleration" card: preset Small Q5_1 (CPU recommended) and Large v3 Turbo Q5_0 (NVIDIA recommended) on-demand downloads (Hugging Face official + hf-mirror sources, resumable transfer, SHA-256 verification, automatic reuse of existing local models, local import, set-active/delete), on-demand CUDA 12.4 acceleration component (official whisper.cpp release b5907) or local ZIP install, and auto-detect now also covers the installer default dir, WHISPER_DIR and HKCU registry; added translation mode (translation only): automatic bidirectional Chinese<->English, engine selectable between AI translation (reuses polish API config) and Whisper offline translation (English only; turbo model auto-switches to a non-turbo model such as small/large-v3, falling back to AI when unavailable), with device UP-double-click toggle (`TRANS:1/0`) and auto-sync on connect; image/avatar uploads bake rounded-corner pixels using the device screen gradient (no LVGL clipping layer needed on device); full hash `a7d2f561a7b5008d1ea8baff35782178b38e7ce9b34c9d1180d7f0d558cdd98a` |
| ASR engine installer (tiny) | `..\release\FoloPassport-ASR-Setup-1.0.0.exe` | 5,134,514 B | `16d44b171db191c2…` | Inno Setup installer: CPU whisper-cli/server + DLLs + test_tts.wav + manifest only; no models or CUDA (downloaded on demand by the client); installs to `%LOCALAPPDATA%\FoloPassport\ASR`, writes user env `WHISPER_DIR` and `HKCU\Software\FoloPassport\ASR`; uninstall preserves `models\` and downloaded models; full hash `16d44b171db191c2588c373bdeb93d6d03a5fd4bd06ee8b698ab3c19d04e3ba1` |
| ASR engine installer (with CUDA) | `..\release\FoloPassport-ASR-CUDA-Setup-1.0.0.exe` | 671,291,074 B | `e7acee57ca3dd424…` | Same as tiny plus bundled local CUDA 12.4 whisper tools and DLLs (`cuda\Release`, about 1.3 GB); full hash `e7acee57ca3dd42462db1de3b30ad1fb19895a3e6a4d902aa966c84a18b212aa` |

> The ASR engine installers are built by `tools/make_asr_installer.py --variant tiny|full|both` (default output under `<repo>/release`; `--whisper-dir` and `--out-dir` override the tool directory and output directory); model sources and SHA-256 values are listed in `tools/pc_badge/asr_assets.py` (matching the installed `manifest.json`).
> Firmware hashes change with every rebuild; always verify with `sha256sum` before flashing.

## 3. Root Cause and Fix

**Symptom**: flashing with the legacy voice client produced the badge UI/image features on the device.

**Root cause**: the legacy voice client's default firmware path is the shared file `build/FoloToy-AI-Passport-full.bin`. A previous badge build copied the badge merged image into that shared path, overwriting the voice-only firmware; the old client then flashed the badge firmware by default.

**Fix**:

1. Restored `build/FoloToy-AI-Passport-full.bin` from the legacy archive `build/firmware/ad046d27c80963a3978c0e01774f8f3688b8b83f1961096709db70780082a7af/`.
2. Moved the badge firmware to its own directory: `build/pc_badge/FoloToy-AI-Passport-full.bin`.
3. Updated `tools/pc_badge/flash.py`: source and frozen modes only resolve the badge-specific directory or same-directory file, never the shared root file.
4. Updated `tools/validate.sh --firmware` to output to `build/pc_badge/FoloToy-AI-Passport-full.bin`.
5. Rebuilt `FoloPassport-Badge.exe` and verified path resolution plus self-check.

**Repeatable verification:**

```bash
cd /d/AI-passport-build/ai-passport
# Shared path = voice-only firmware (legacy client default)
sha256sum build/FoloToy-AI-Passport-full.bin
# Badge path = badge firmware (badge client default)
sha256sum build/pc_badge/FoloToy-AI-Passport-full.bin
# Hashes must differ: ad046d27… vs 6255ff370404425c… (or newest badge build)
build\desktop-exe\FoloPassport-Badge.exe --selfcheck
```

## 4. Building Badge Firmware (This Project)

Use the project gate (validates, archives, and writes to the badge-only directory):

```bash
./tools/validate.sh --firmware
# Outputs: build/pc_badge/FoloToy-AI-Passport-full.bin + build/firmware/<sha256>/
```

Manual equivalent (write to `build/pc_badge`, not `build/` root):

```cmd
cmd /c "cd /d D:\AI-passport-build\ai-passport && call D:\esp\esp-idf-v5.5.3\export.bat && set PYTHONUTF8=1&& set IDF_CCACHE_ENABLE=0&& idf.py -B build\fwimage -D SDKCONFIG=build\fwimage\sdkconfig build && idf.py -B build\fwimage merge-bin -o FoloToy-AI-Passport-full.bin"
python3 tools/verify_firmware.py build\fwimage
copy /Y build\fwimage\FoloToy-AI-Passport-full.bin build\pc_badge\FoloToy-AI-Passport-full.bin
```

> The repository path must be ASCII-only (currently `D:\AI-passport-build\ai-passport`); non-ASCII paths break `ldgen` invoking `objdump`.

After building, run static checks (models, web asset consistency, font coverage, PC clients):

```bash
./tools/validate.sh --static
```

## 5. Flashing Firmware

### 5.1 Via client flash tab

- **Legacy voice project**: `FoloPassport-Voice.exe` → "Flash firmware" → default must be `build\FoloToy-AI-Passport-full.bin` (voice-only, `ad046d27…`). Otherwise use "Use default image" or select `build\firmware\ad046d27…\FoloToy-AI-Passport-full.bin`.
- **Badge project**: `FoloPassport-Badge.exe` → "Flash firmware" → default must be `build\pc_badge\FoloToy-AI-Passport-full.bin` (`6255ff370404425c…`). You may place a copy beside the exe.
- Serial port: after connecting the device over USB, the flash tab re-enumerates ports on entering the tab / refreshing / starting flash and prefers `[ESP32 USB]` (usually COM3; COM1 is typically a motherboard port and fails with `Failed to connect to ESP32-C3: No serial data received`). If the list is stale, click "Refresh ports" and confirm manually.

### 5.2 Command line (equivalent, full image from 0x0)

```python
# Voice firmware
python -m esptool --chip esp32c3 --port COM3 --before default-reset --after hard-reset write-flash 0x0 "D:\AI-passport-build\ai-passport\build\FoloToy-AI-Passport-full.bin"
# Badge firmware
python -m esptool --chip esp32c3 --port COM3 --before default-reset --after hard-reset write-flash 0x0 "D:\AI-passport-build\ai-passport\build\pc_badge\FoloToy-AI-Passport-full.bin"
```

Confirm `Hash of data verified.` after writing. The device reboots automatically; the badge firmware logs `badge_store` and `badge_img` at boot.

## 5.3 Syncing Cards Edited in the Desktop Client to the Device

### BLE sync (default, no Wi-Fi/hotspot required)

1. Keep the device powered on and showing the badge screen (menu/settings screen also works; entering **Hotspot mode pauses BLE**);
2. In the badge client's "Badge cards" tab, keep **Connection mode** as "蓝牙（无需热点）" (the default), then click **"Read device"** or **"Sync local to device"**;
3. The client scans for BLE `FoloPassport-Mic`, reads/writes cards, settings and date/time display options, and sends the PC clock to the device;
4. BLE sync transfers text cards and settings only — uploading images/portraits and image preview still require Hotspot mode. If the device is connected to voice input, stop listening in the client first; starting voice listening automatically releases the badge BLE link (and entering voice mode on the device disconnects an active badge-sync connection).

### Hotspot sync (required for image upload)

1. On the device badge screen, **single-click OK** to open the menu;
2. Select "Hotspot mode" and press OK to start it (screen shows hotspot active; SSID `FoloBadge`, password `73915284`);
3. Connect the PC to Wi-Fi `FoloBadge` (password `73915284`);
4. On the badge client's "Badge cards" tab, click **"Sync local to device"** to write local cards/settings to the device via the hotspot HTTP API.

Image cards: after choosing an image in the mobile web page or desktop client, a crop editor opens — drag to adjust position and use the zoom slider (100%–300%), then confirm to upload.

**Backup and restore** (desktop client "Badge cards" tab):
- **Backup (with images)…**: saves cards, settings and referenced image slots into a `*.json` backup file (downloads images from the device when connected to the device hotspot; offline saves cards/settings only).
- **Restore backup…**: online uploads backed-up images then syncs cards and settings to the device; offline loads into the local client for later "Sync local to device".
- Back up before flashing. **Flashing the full merged image from `0x0` overwrites the NVS range (0x9000–0xF000) with 0xFF, erasing cards and settings (default 4 cards are recreated); the `images` partition at 0x400000 is outside the merged image and survives**. To update only the app when the partition table is unchanged, flash `buildwimage\FoloToy-AI-Passport.bin` at `0x10000` to keep NVS and images.

> ⚠️ **Do not click "Read device" first**: it overwrites local edits with the device's cards. Use it only when you have no unsynced local changes and want to pull device state (the client asks for confirmation).
> Common sync failures: device not in hotspot mode, PC not connected to the device hotspot, or another active network preventing routing to `192.168.4.1`. The client shows the steps in a dialog on failure.
> Sync uses Wi-Fi hotspot only; **USB serial is for flashing and boot logs, not card sync**.

## 6. Rebuilding Desktop Clients

```bat
cd /d D:\AI-passport-build\ai-passport
:: Badge + voice client -> build/desktop-exe/FoloPassport-Badge.exe
.venv\Scripts\python.exe tools\pc_badge\build_exe.py
:: Legacy voice client -> tools/pc_bridge/dist/FoloPassport-Voice.exe (packaging support predates this project; untouched here)
.venv\Scripts\python.exe tools\pc_bridge\build_exe.py
```

Close any running client first (`taskkill /IM FoloPassport-Badge.exe /F`), otherwise the exe cannot be replaced. Then run the self-check:

```bat
build\desktop-exe\FoloPassport-Badge.exe --selfcheck
type build\desktop-exe\selfcheck.log
```

## 7. Data and Compatibility Notes

- The badge firmware uses a custom partition table: `nvs` (0x9000, 24KB), `phy_init` (0xf000), `factory` (0x10000, 0x3f0000), `images` (0x400000, 2MB, SubType 0x40, 32 × 64KB slots).
- **Flashing the full merged image from `0x0` writes 0xFF across 0x9000–0xF000, erasing NVS cards and settings** (default 4 cards are recreated on boot); the `images` partition at 0x400000 is outside the merged image and survives, but card references are lost. Back up first with the client backup button.
- To update only the app when the partition table is unchanged, flash `build/fwimage/FoloToy-AI-Passport.bin` at `0x10000` (app-only) to preserve NVS cards, settings and images.
- When switching from the voice firmware to the badge firmware, the legacy default 5 cards in NVS are migrated automatically to the new default 4 (My Card / Contact / Home WiFi / Note). User-customized cards are not overwritten.
- When switching back to the voice firmware, the voice app ignores the `images` partition and the NVS `badge` namespace; data remains harmlessly.
- If a badge firmware upgrade boot-loops (one such stack-protection bug was fixed in this iteration), verify the flashed image is the latest badge build and inspect the serial boot log (hard reset, read COM3).

## 8. Rollback and Switching Cheat Sheet

| Goal | Action |
| --- | --- |
| Device back to voice-only | Flash `build/FoloToy-AI-Passport-full.bin` (`ad046d27…`) via the voice client or CLI |
| Device to latest badge | Flash `build/pc_badge/FoloToy-AI-Passport-full.bin` via the badge client or CLI |
| Recover historical firmware | `build/firmware/<sha256>/FoloToy-AI-Passport-full.bin` (check `manifest.json`) |
| Avoid confusion | Never write `build/FoloToy-AI-Passport-full.bin` from badge workflows; always use `build/pc_badge/` |

## 9. Troubleshooting

| Symptom | Check |
| --- | --- |
| Voice client flashes badge UI | `sha256sum build/FoloToy-AI-Passport-full.bin`; if it is a badge hash, restore from `build/firmware/ad046d27…/` |
| Badge client flashes voice UI | On the badge flash tab, verify firmware is `build/pc_badge/FoloToy-AI-Passport-full.bin` (`6255ff370404425c…` or newer badge hash) |
| Badge client cannot read/sync over BLE | Ensure the device is powered on and on the badge/menu/settings screen (hotspot mode pauses BLE), PC Bluetooth is on, the device is within range, and no other BLE client (e.g. voice input) is connected. A PC without a Wi-Fi adapter should use BLE mode; image upload still needs Hotspot mode |
| Badge client cannot read/sync over hotspot | A desktop without a Wi-Fi adapter cannot join `FoloBadge`; switch Connection mode to BLE or use a phone browser at `http://192.168.4.1` |
| `Failed to connect ... No serial data received` | Wrong port (COM1); refresh and pick `[ESP32 USB]` (COM3); use a data-capable USB cable |
| Packaging fails with `PermissionError: WinError 5` | Old exe still running/tray resident: `taskkill /IM FoloPassport-Badge.exe /F` then rebuild |
| Firmware build fails in ldgen | Non-ASCII project path; use `D:\AI-passport-build\ai-passport` |
| Badge image upload fails / phone web shows `Failed to fetch` | If device serial logs show no upload request, the phone likely switched to mobile data because the hotspot has no internet: disable mobile data / "auto-switch to mobile data" (WLAN assistant), refresh `http://192.168.4.1`, retry. Otherwise check hotspot mode, Wi-Fi `FoloBadge` (password `73915284`), boot log `badge_img` ready; delete old image cards when slots are full |
| Repeated reboots | Capture the COM3 boot log after reset; the legacy-default migration stack bug is fixed in this branch |
