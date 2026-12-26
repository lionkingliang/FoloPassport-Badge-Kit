# Troubleshooting (FoloPassport-Badge-Kit)

[简体中文](troubleshooting.zh_CN.md) · English

This page collects common symptoms and fixes across the device, the desktop client, and the speech toolchain. For architecture and protocol details see [architecture.md](architecture.md); for quick start see [README.md](../../README.md).

## 1. Device cannot be flashed / no serial port

- Use a data-capable USB cable; ESP32-C3 usually enters download mode automatically (hold OK/BOOT while powering up if needed).
- Check Windows Device Manager for the port; select the `[ESP32 USB]` COM port on the client Flash page, or use `esptool.py write_flash` from a terminal.
- The full merged image (about 2.6 MB) is written at `0x0`; application-only updates can write `build/fwimage/FoloToy-AI-Passport.bin` at `0x10000`.
- Back up first with Backup (with images): writing at `0x0` clears NVS (cards, settings, selection). Image data in the `images` partition survives, but references to slots are lost.

## 2. BLE cannot connect / device not found

- Keep the device on the badge home screen, menu, or settings screen. Those screens keep advertising `FoloPassport-Mic`. Hotspot mode pauses BLE. The voice input screen reuses the same service with different link semantics.
- Close other programs that hold the device link (old client, voice listening, system Bluetooth settings). The device accepts one BLE connection at a time.
- Click Connect on the Badge Cards page first; Read Device, Sync Local to Device, and Save Settings also connect automatically.
- Multiple same-name devices: pick one in the chooser (name, address, RSSI). The client stores the address in `device_address` in `config.json`. If a stale binding blocks connection, use Change Device or Unbind.
- A PC without a Wi-Fi adapter cannot join the device hotspot; use BLE for text cards, settings, and time (image upload still needs hotspot mode, for example from a phone).
- The device is a BLE peripheral and cannot initiate a connection to the PC; connect from the PC side.

## 3. Badge BLE and voice BLE fight over the link

- The device has a single BLE link. When you start voice listening, the client first releases the persistent badge link, then starts scanning. When the device enters voice input, it disconnects the current link if it has not subscribed to audio notifications (a badge sync link), then advertises again for the voice client. If the voice client is already connected (audio subscribed), the link is kept.
- Stopping voice listening does not reconnect the badge link; click Connect on the Badge Cards page when you need to sync again.
- If it still fails: long-press Up on the device voice screen to drop the current connection (the device advertises again), or reconnect from the client.

## 4. Client says BLE connected but device time does not refresh

- Recent clients send `POST /api/time` immediately after the handshake (`GET /api/state`) succeeds; make sure you run the latest exe.
- The device must be on the badge, menu, or settings screen (hotspot pauses BLE; voice mode uses different link semantics).
- Time is shown in UTC+8. If all three display toggles (show date, time mode, show lunar) are off, the status area shows nothing.
- If placeholders remain, check that the device clock falls in the accepted range (about 2024-2100) and retry Read Device or Sync Local to Device.
- The device has no battery-backed RTC, so the time resets on power loss and needs one sync after reboot.

## 5. Chinese speech is recognized as English

- The usual cause is an English prompt given to the resident `whisper-server` (for example the old `--prompt "The following is Mandarin Chinese speech..."`). With an English prompt the resident server can reliably transcribe Chinese as English, while command-line mode may not reproduce it.
- Fix: update the client. The default prompt is Chinese only, sent per request, and old English default prompts in existing configs are replaced automatically. Also check `asr.command` in `config.json` for any remaining English `--prompt`.
- If translation mode is on (translation-only output), switch back to transcribe. Whisper offline translation itself only targets English. Double-click Up on the device voice screen to toggle translation/transcribe; the footer shows the current mode.
- After changing models, use Test Recognition in Settings with a fixed sample to verify the tool, model, and resident server paths actually in use.

## 6. Pressing OK reports recording failure (ESP_ERR_NO_MEM)

- Typical cause: audio I2S/codec initialization happens after BLE starts. On ESP32-C3 without PSRAM, internal RAM is then insufficient for DMA buffers.
- Fixed builds initialize `voice_capture_init()` before BLE starts and shrink the recording TX queue to 8 KB; flash the current firmware.
- If `ESP_ERR_NO_MEM` still appears, check the boot log for the audio vs BLE order and the `free/largest` heap lines, and avoid adding heavy persistent allocations in later firmware changes.

## 7. Buttons stop responding after switching to an image card / frozen screen

- Older builds enabled LVGL `clip_corner` on the media container. Rendering an image card allocated an ARGB rounded-corner layer of about 120 KB. With too little contiguous internal heap the allocation failed repeatedly, starving IDLE, triggering the task watchdog, and freezing the screen so buttons appeared dead.
- Fixed builds removed the clipping layer; rounded corners are baked into image pixels on the client or phone web page using the screen gradient during crop/upload.
- Older non-baked images still look square; re-crop and upload once to get rounded corners.

## 8. Phone page will not open / settings checkboxes cannot be ticked

- Enter Hotspot Mode on the device first (long-press OK to exit); connect the phone to Wi-Fi `FoloBadge` (password `73915284`) and open `http://192.168.4.1`.
- The hotspot has no internet access. Turn off mobile data or auto-switch to mobile data on the phone, or page requests may fail.
- If the show date / show lunar checkboxes cannot be ticked, the device is serving old embedded web assets (a global `appearance: none` hid checkboxes). Flash the current firmware and refresh the page.

## 9. Image / avatar upload fails

- BLE sync does not transfer images or avatars. Use Wi-Fi hotspot mode (phone web page, or a PC joined to the hotspot).
- There are 32 image slots in total. Delete unused image cards when slots are full, then upload again.
- Upload sizes are fixed: images are 176x176 RGB565 (61952 bytes), avatars are 96x128 RGB565 (24576 bytes). The client and web page crop and convert automatically; do not substitute other sizes.
- An interrupted upload can leave a partially written slot; upload again to overwrite it.

## 10. Cards, settings, or time lost after flashing

- Writing the full merged image at `0x0` clears NVS: cards, timeout/brightness/date display settings, and selection must be restored from a backup (Restore Backup in the client). Image data in `images` survives, but slots not referenced by cards are not reattached automatically.
- Writing only the application partition (`0x10000`, `build/fwimage/FoloToy-AI-Passport.bin`) keeps NVS and images.
- Legacy default cards and legacy format cards migrate automatically on first boot of new firmware; back up first when you have custom cards.

## 11. Wrong firmware flashed: device turns voice-only / turns badge

- The two firmware paths are isolated: the legacy voice client defaults to `build/FoloToy-AI-Passport-full.bin`; the badge client defaults to `build/pc_badge/FoloToy-AI-Passport-full.bin`. The two hashes must differ.
- Check the firmware path and SHA-256 on the Flash page before flashing, or compare with `sha256sum`. If the wrong image was flashed, flash back from the `build/firmware/<sha256>/` archive or from the matching Release.

## 12. Slow model download / SHA-256 mismatch / CUDA unavailable

- Model downloads use two sources (Hugging Face and `hf-mirror.com`) with resume support. On slow links wait or retry later; partial data is kept.
- A mismatch means a corrupt or incomplete file. Delete the `.part` file and target file, then retry. Alternatively download manually from the official page, use Import Local Model, and verify against the SHA-256 values in `tools/pc_badge/asr_assets.py`.
- Existing `ggml-*.bin` files on the machine (for example under `D:\whisper\models`) are detected and reused automatically.
- CUDA unavailable: confirm the NVIDIA GPU and driver, and that the CUDA component shows as installed. The CUDA build comes from whisper.cpp official Release `b5907`. Otherwise fall back to CPU whisper with the small model, or use AI translation.
- Keep paths ASCII-only without spaces (whisper.cpp handles non-ASCII paths poorly) and leave enough disk space for large models.

## 13. Recognition engine installer and uninstall

- The installer defaults to `%LOCALAPPDATA%\FoloPassport\ASR` and sets the user environment variable `WHISPER_DIR` plus registry key `HKCU\Software\FoloPassport\ASR`.
- Uninstall removes tools, the registry key, and `WHISPER_DIR`, but keeps downloaded/imported models under `models\`; delete them manually when no longer needed.
- If auto-detect misses the install directory, use Auto-detect Local Recognition Tools in Settings, or point the recognition command at `bin\Release\whisper-cli.exe` (or `cuda\Release\`) inside the install directory.

## 14. Translation mode has no effect / poor translation quality

- Make sure Translation (output translation only) is enabled in Settings and an engine is chosen. Starting voice listening syncs the toggle to the device.
- Double-click Up on the device voice screen toggles translation/transcribe (ignored while recording or sending). The toggle is session-level and does not change `config.json`.
- Whisper offline translation targets English only, and it does not work with turbo models. The client switches to a non-turbo model such as small or large-v3 in the same directory and notifies you; if none is available it falls back to AI translation. If offline output is stiff, prefer AI translation.
- AI translation reuses the polish API configuration and needs a valid API key; on failure the original text is kept and the reason is logged.

## 15. Buttons hidden when the client window is small

- Update to a client build with the adaptive layout: minimum window 640x480, single-column stacked layout with scrollbars and mouse wheel below about 900 px width, and a shortened subtitle.
- If something is still hidden, maximize the window or drag the sash; Voice, Settings, and Flash pages scroll to reach lower controls.

## 16. Other diagnostics

- The client Log page and `gui.log` record BLE, sync, recognition, and translation steps; a failed resident server falls back to command-line mode with the reason logged.
- Device serial log at 115200 shows boot order, NVS card count, BLE advertising, recording, and watchdog information.
- Client self-check: `FoloPassport-Badge.exe --selfcheck` writes `selfcheck.log` next to the exe.
- Firmware hash check: `build/pc_badge/FoloToy-AI-Passport-full.bin` should match the archive under `build/firmware/<sha256>/`; the maintenance guide lists the most recent local build hashes.
