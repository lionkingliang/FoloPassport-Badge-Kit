# FoloPassport-Badge-Kit User Guide

[简体中文](user-guide.zh_CN.md) · English

This guide is for people who use the device and the Windows client, with no development background required. Follow "Quick start" for the first setup, then look up card editing, voice input and translation, date/time, NFC writing, flashing, and troubleshooting as needed. For architecture and protocols see [Architecture](architecture.md); for failure handling see [Troubleshooting](troubleshooting.md).

> Client screenshots are taken from the real interface with sample data. The device screen overview is drawn to match the firmware layout, and the phone web image is an interface illustration.

## 1. What you need

| Item | Notes |
| --- | --- |
| Badge device | A FoloPassport device (ESP32-C3, 240x320 screen, three buttons, microphone, passive NTAG213 NFC tag on the back) |
| Computer | Windows 10/11; Bluetooth (BLE 4.0 or newer) is required for badge sync and voice input |
| Wi-Fi adapter (optional) | Needed only to upload images/avatars and to back up or restore images through the device hotspot; text cards, settings, and time sync work over Bluetooth without one |
| USB cable | For flashing firmware and serial logs; it must support data transfer, not charging only |
| Phone (optional) | Browser access to the device hotspot web editor; a phone with NFC can write the back tag |
| Speech resources | The ASR engine installer (`FoloPassport-ASR-Setup-<version>.exe`) and recognition models; models are downloaded or imported in the client |

Download these three files from the GitHub Release:

| File | Purpose |
| --- | --- |
| `FoloToy-AI-Passport-full.bin` | Badge firmware (merged full image), written with the client "Flash firmware" page |
| `FoloPassport-Badge.exe` | Windows desktop client: badge card editing and sync, speech recognition, translation, model management, firmware flashing |
| `FoloPassport-ASR-Setup-<version>.exe` | Tiny ASR engine installer: CPU whisper.cpp tools only, no models |

> Model weights and CUDA components are not bundled into the installers. Download them in the client or import local files; see section 2.

## 2. Quick start

1. Put `FoloPassport-Badge.exe` in a path with English letters only and no spaces (for example `D:\FoloPassport-Badge\`), then double-click it.
2. Run `FoloPassport-ASR-Setup-<version>.exe` to install the recognition tools (default `%LOCALAPPDATA%\FoloPassport\ASR`, no administrator rights required).
3. Open the client "Settings" page:
   - Click "Auto-detect local recognition tools"; with an NVIDIA GPU it prefers CUDA + Large v3 Turbo, otherwise CPU + Small;
   - In "Models and acceleration components", download a recommended model or click "Import local model..." to reuse an existing `ggml-*.bin`;
   - Click "Test recognition" and make sure it returns Chinese text.
4. Connect the device with a USB cable, open the "Flash firmware" page, select the serial port and `FoloToy-AI-Passport-full.bin`, and flash (required the first time; back up before upgrades, see section 3).
5. With the device powered on at the badge home screen, open the client "Badge cards" page, keep the connection mode at "Bluetooth (no hotspot)", and click "Connect device". The first connection remembers the device and syncs the device clock automatically.
6. Click "Read device" to pull the cards from the device; after editing click "Save card" and then "Sync local to device" to write them back.
7. To change images or avatars, put the device into "Hotspot mode" and open `http://192.168.4.1` in a phone browser, or switch the client connection mode to "Wi-Fi hotspot" and edit there.

![Badge cards page in the desktop client (sample data)](images/client-badge-personal.png)

*The "Badge cards" page: choose the connection mode and connect/read/sync at the top, edit cards in the middle, and preview NFC content on the right.*

## 3. Install the desktop client and ASR engine

### 3.1 Desktop client

- The client is portable: configuration, local card cache, and logs live next to the exe. On first run it uses built-in defaults; clicking "Save settings" creates `config.json` in the same folder.
- To start from an editable template, copy `tools/pc_badge/config.example.json` from the repository next to the exe and rename it to `config.json`.
- Self-check command (for dependency problems): run `FoloPassport-Badge.exe --selfcheck` in the exe folder; the result is written to `selfcheck.log` there.
- The window has four pages: "Badge cards", "Voice input", "Settings", and "Flash firmware".

### 3.2 ASR engine installer

- Run `FoloPassport-ASR-Setup-<version>.exe` and follow the wizard to install CPU `whisper-cli.exe`, `whisper-server.exe`, and DLLs into `%LOCALAPPDATA%\FoloPassport\ASR`, and to set the user environment variable `WHISPER_DIR`.
- With an NVIDIA GPU, use the full installer that includes CUDA, or download and install the CUDA component on demand from "Settings -> Models and acceleration components". CUDA requires a supported NVIDIA GPU and driver.
- Uninstalling the installer removes tools, registry entries, and `WHISPER_DIR`, but keeps models already stored under `models\`.

### 3.3 Recognition models

1. Open the client "Settings" page and check the preset models under "Models and acceleration components":
   - Small Q5_1 (about 181 MB): recommended for CPU;
   - Large v3 Turbo Q5_0 (about 547 MB): recommended for NVIDIA GPUs.
2. Click download: it supports resume, progress, cancel, and SHA-256 verification; the client also scans and reuses models already present on the computer.
3. You can also click "Import local model..." to choose an existing model, then "Set as current" or delete it (deletion is limited to files inside the engine `models` directory).
4. When done, go back to "Settings -> Recognition engine" and click "Test recognition" to confirm it returns correct text.

![Client settings page: recognition engine and models](images/client-settings-recognition.png)

*Top part of Settings: recognition engine, auto-detect and test recognition, plus models and acceleration components. Model paths vary with your installation.*

> Use paths with English letters only and no spaces for tools and models; whisper.cpp handles non-ASCII paths poorly. The default prompt is a fixed Chinese instruction telling the model to transcribe Mandarin speech in Simplified Chinese. Do not change it to English, or the resident recognition server may output English for Chinese speech.

### 3.4 What if the other person does not have Whisper

They do not need Whisper installed beforehand. Choose one option:

1. **Recommended: send the small installer (about 5 MB)**
   - Send `FoloPassport-ASR-Setup-<version>.exe` from the Release (or let them download it from the Release page). It installs the CPU whisper.cpp tools into `%LOCALAPPDATA%\FoloPassport\ASR` and sets `WHISPER_DIR`.
   - The installer ships tools only, not models. After installing, open "Settings -> Auto-detect local recognition tools", download Small Q5_1 (about 181 MB, recommended for CPU) or Large v3 Turbo (about 547 MB, recommended for NVIDIA GPUs) under "Models and acceleration components", then click "Test recognition".
   - This is the easiest path: no Python, no Git, and no existing whisper folder required; the installer wizard is localized in Chinese.
2. **They already have a whisper folder or model files copied from somewhere**
   - Put the whole folder in an English-only path without spaces (for example `D:\FoloPassport-ASR\`), containing `bin\Release\whisper-cli.exe`, `whisper-server.exe`, DLLs, and `models\ggml-*.bin` (CUDA builds under `cuda\Release\`).
   - Click "Auto-detect local recognition tools" under "Settings -> Recognition engine". If it is not found, select "Local command" and point the recognition command at the `whisper-cli.exe` and model in that folder (keep the Chinese prompt).
   - If they only have model files and no tools: install the tiny installer from option 1 first, then click "Import local model..." to choose the `ggml-*.bin` file.
   - You can also set the `WHISPER_DIR` environment variable to that folder; auto-detect checks it.
3. **No local Whisper at all**
   - In "Settings -> Recognition engine" choose "OpenAI-compatible endpoint (local service or cloud API)", fill in the endpoint URL, API key, and model name from the service provider, then click "Test recognition".
   - Recognition is handled by a compatible service that you or the recipient provide; it needs network access, and availability and cost depend on that service account. This is the fallback when local Whisper is unavailable.
4. **NVIDIA GPU acceleration**
   - Install the CPU tools as in option 1, then download the CUDA component under "Models and acceleration components" (about 702 MB download, about 1.3 GB installed) or use the full CUDA installer if you have it. Without an NVIDIA GPU, CPU + Small is enough.

> Minimum files to send someone: `FoloPassport-Badge.exe` + `FoloPassport-ASR-Setup-<version>.exe`. The firmware `FoloToy-AI-Passport-full.bin` is needed only when they have to reflash the device; models are downloaded in the client or imported from `ggml-*.bin` files.

## 4. Flash firmware (first use or upgrade)

1. Connect the device to the computer with a data-capable USB cable.
2. Open the client "Flash firmware" page and select the device serial port (the `[ESP32 USB]` COM port in Device Manager).
3. Select `FoloToy-AI-Passport-full.bin`, confirm, and wait until flashing finishes and the device restarts.
4. The device then stops at the badge home screen, with date, time, and lunar date in the top-left corner (placeholders until the clock is synced).

> **Important: back up before flashing.** The client writes the merged full image from address `0x0`, which clears NVS data such as cards and settings (the image data in the `images` partition remains, but card references to images are lost). Before upgrading, use "Backup (with images)..." in hotspot mode from the "Badge cards" page, and "Restore backup..." after flashing.
>
> Developers who want to keep data and update only the application can write the app image `build/fwimage/FoloToy-AI-Passport.bin` to `0x10000` with `esptool`; this requires building or obtaining the app image. Regular users can follow the merged-firmware flow above.
>
> This project uses the badge firmware `FoloToy-AI-Passport-full.bin`. The old voice-only firmware `build/FoloToy-AI-Passport-full.bin`, if present outside this repository, must not be mixed with it.

## 5. Device buttons and screens

The badge home screen shows date, time, and lunar date in the top-left corner and battery level in the top-right; the current card fills the middle. Buttons work as follows:

![Device screens and card types overview](images/device-screens.png)

*Device interface overview: drawn to match the firmware layout with sample data; date, time, and lunar display can each be toggled in device settings.*

| Screen | Action | Behavior |
| --- | --- | --- |
| Badge home | Up / Down single click | Previous / next card (wraps around) |
| Badge home | OK single click | Open the function menu (voice input / hotspot mode / settings) |
| Function menu | Up/Down single click, OK single click | Select and enter; long-press OK returns to the badge home |
| Hotspot mode | Long-press OK | Stop hotspot and web server, return to the badge home |
| Settings | Up/Down select, OK changes value | Applies and saves immediately; long-press OK returns to the function menu |
| Voice input | Hold OK to talk, release to stop | Prompts to wait for the computer if not connected; clips shorter than 0.5 s are not sent |
| Voice input | Up single click / long press | Ask the computer to send (Enter) / disconnect the computer |
| Voice input | Up double click | Toggle "Translate / Transcribe" (ignored while recording or sending) |
| Voice input | Down single / double / long press | Clear screen / page long result / ask the computer to undo (Ctrl+Z) |
| Voice input | OK double click | Leave voice mode and return to the badge home (hold OK is for talking) |
| Any screen | Idle until the screen timeout | Backlight turns off; any key wakes it, and that wake press does not trigger an action |

The settings page adjusts screen timeout (15 seconds to never) and brightness (10% to 100%). Date, time, and lunar display options live under "Device settings" in the phone web editor or the desktop client.

## 6. Edit and manage cards

The device stores up to 12 cards. Fresh storage starts with 4 cards: personal card, contact, home Wi-Fi, and note. Supported types:

| Type | What it shows |
| --- | --- |
| Personal card | Avatar (96x128) on the left; name, department, and role on the right |
| Contact | Up to 6 custom label/value fields, such as phone, email, employee ID, or office |
| URL | Title + URL |
| Phone | Name + phone number |
| Wi-Fi | Title, SSID, password, and encryption |
| Text | Title + body (multi-line or paged display) |
| Image | Title + 176x176 color image |

### 6.1 Edit over Bluetooth (recommended; no hotspot or Wi-Fi adapter needed)

1. Make sure the device is powered on at the badge home (function menu and settings also work; Bluetooth pauses in hotspot mode).
2. Open the client "Badge cards" page, select "Bluetooth (no hotspot)", and click "Connect device". On success it reports the connection and syncs the device clock automatically.
3. Click "Read device" to pull the device cards, settings, and selection for local editing. **Note: reading overwrites unsynced local changes with device contents.**
4. Select a card in the left list and edit the form on the right; click "Save card" when done. You can add, delete, move up/down, and "Set as current".
5. Click "Sync local to device" to write all local cards, settings, and the selected card to the device.
6. If several devices share the same name, connecting opens a chooser listing each device's name, Bluetooth address, and signal strength, then remembers the choice. Use "Change device" and "Unbind" in the connection bar later. Badge sync and voice listening share the same binding.

![Badge cards page: contact editing and NFC preview](images/client-badge-contact.png)

*Editing a contact card: add, remove, or reorder fields (up to 6), with live NFC content and size estimate on the right.*

Bluetooth is for text cards, settings, and time sync. Uploading images and avatars, and backing up or restoring images, require hotspot mode.

### 6.2 Edit with the phone hotspot web editor

1. On the device badge screen, click OK, choose "Hotspot mode", and press OK. The device shows hotspot details and pauses Bluetooth advertising.
2. Connect the phone to Wi-Fi `FoloBadge` with password `73915284`. Turn off mobile data, or disable "auto-switch to mobile data", otherwise the phone may use cellular and the page fails to load.
3. Open `http://192.168.4.1` in the phone browser. The page can add/edit/delete cards, upload images and avatars with drag-and-zoom cropping, switch the current card, and set date/time/lunar display.
4. Save as prompted. Opening the page and saving settings both sync the phone's time to the device.
5. Long-press OK on the device to leave hotspot mode; Bluetooth advertising resumes automatically.

![Phone web editor interface illustration](images/phone-web-editor.png)

*Phone web editor illustration: card type tabs, personal-card avatar, custom contact fields, and save buttons.*

### 6.3 Image and avatar cropping

- Image cards crop to 176x176; the personal-card avatar crops to 96x128. In the client or web page, pick an image, drag to position it, zoom with the slider, and click "Confirm crop".
- Confirming the crop bakes the area outside the rounded corners into the image pixels using the screen background gradient. The device then needs no rounded-corners clipping layer and uses less memory.
- Images uploaded earlier without this baking show square corners; crop and save the image again once to get rounded corners.

### 6.4 Backup and restore

- The client "Badge cards" page has "Backup (with images)..." and "Restore backup...". The backup is a `.json` file containing cards, settings, and images.
- **Full backup and restore with images require hotspot mode**: put the device into hotspot mode, switch the client connection mode to "Wi-Fi hotspot", and connect first.
- Bluetooth backup and restore also work, but only cards and settings are saved or written; images are neither downloaded nor uploaded.
- Restoring overwrites the cards currently on the device; the client asks for confirmation first.

## 7. Date, time, and lunar display

- The top-left corner of the badge screen shows three items: date (`2026.12.21`), time (24-hour `14:35:08` or 12-hour `02:35:08 PM`), and lunar year/month (a lunar prefix followed by the sexagenary year and month name; leap months include a leap-month marker).
- Display options are under "Device settings" in the phone web editor or the desktop client:
  - "Show date" toggle;
  - "Time display": Off / 24-hour / 12-hour;
  - "Show lunar" toggle.
  All three are enabled by default (date, 24-hour, lunar); they are stored on the device and take effect immediately.
- The device has no battery-backed RTC, so time is lost on power loss; before syncing it shows placeholder dashes for date, time, and lunar year/month.
- Automatic clock sync happens on client "Connect device / Read device / Sync local to device / Save settings", and when the phone web page opens or saves settings. Time is shown in Beijing time (UTC+8); the lunar table covers 1901-2100.

## 8. Writing the NFC tag

- The back of the device carries a passive NTAG213 NFC tag that is not connected to the MCU, so firmware cannot read or write it; use a phone NFC writer app.
- In the phone hotspot web editor or the client, the currently selected card generates write content: vCard for personal card/contact, a URL for URL cards, `tel:` for phone cards, `WIFI:` format for Wi-Fi cards, and plain text for text cards. Image cards are not supported.
- Copy the generated content and write it to the back tag with a phone NFC writer. The tag has about 144 bytes of user-writable memory (about 137 bytes usable for NDEF); the page shows a size estimate, so shorten content if it exceeds the limit.
- Each write covers only the card selected at that time. Switching cards does not change the tag content automatically; write again to update it.

## 9. Voice input, recognition, and translation

### 9.1 First voice input

1. Open the client "Voice input" page and click "Start listening". If the badge page still holds a Bluetooth connection, the client disconnects it first so the device Bluetooth is free for voice input.
2. On the device, click OK -> "Voice input" -> press OK to enter. If a badge sync connection is still present, the device disconnects it and advertises again so the computer's voice listener can connect.
3. Hold OK and speak; release to finish recording and send to the computer. After recognition the client pastes the text into the foreground window according to `auto_paste`.
4. To finish, click "Stop listening" in the client, or double-click OK on the device. After stopping, return to "Badge cards" and click "Connect device" if you need badge sync again.

![Client voice input page](images/client-voice-input.png)

*The "Voice input" page: Start/Stop listening at the top right, the latest recognition result in the middle, and history below.*

Voice screen keys are listed in section 5: Up single click sends Enter, long press disconnects, double click toggles translation; Down single click clears, double click pages, long press undoes.

### 9.2 Recognition settings

- Recognition engine options are under "Settings -> Recognition engine". The default "Local command" uses local whisper.cpp; auto-detect searches "program folder `whisper\` -> parent folder `whisper\` -> environment variable `WHISPER_DIR` -> `D:\whisper`", preferring CUDA and the Large v3 Turbo model when an NVIDIA GPU is present.
- With "Enable resident recognition service" on, the first recognition starts `whisper-server.exe` from the same folder; the model loads once, exits after "Idle exit (seconds)" (default 60), and falls back to command-line mode if startup or a request fails.
- The recognition language defaults to Chinese, and the prompt is a fixed Chinese instruction telling the model to transcribe Mandarin speech in Simplified Chinese. If an English prompt was configured earlier, the client replaces it with the Chinese one automatically.
- OpenAI-compatible cloud recognition is also supported (`asr.engine=openai` or `local`); it needs an endpoint URL, model, and API key.

### 9.3 Translation mode

1. In the client "Settings -> Translation (output translation only)", enable it and choose an engine:
   - **AI translation**: reuses the polish endpoint configuration (DeepSeek by default). Chinese speech is translated to English and English speech to Simplified Chinese automatically, with only the translation output; it needs network access and an API key (set in Settings or via the environment variable `DEEPSEEK_API_KEY`).
   - **Whisper offline translation**: works offline, but can only translate speech to English. If the current model is turbo, it automatically switches to a non-turbo model such as small in the same folder and reports the change. Output quality is limited; use it only as a fallback.
2. On the device voice screen, **double-click Up** to toggle between "Translate" and "Transcribe"; the bottom hint shows whether translation mode is active. Double clicks during recording or sending are ignored.
3. When the computer connects for voice input, the client syncs its translation toggle to the device. Switching on the device applies to the current session only and does not modify `config.json`.

![Client settings page: translation and polish](images/client-settings-translation.png)

*Lower part of Settings: translation (output translation only) and text polish; the screenshot has AI translation enabled and polish off.*

### 9.4 Polish and hotwords (optional)

- "Settings -> Polish" can enable text polishing after recognition; the default endpoint is also DeepSeek. If no API key is configured, polishing is skipped and the raw recognition result is kept.
- `hotwords` is a comma-separated list of domain terms used to correct homophone mistakes; set it in Settings or `config.json`. Never share a configuration file that contains an API key.

## 10. Everyday tasks

| I want to... | Steps |
| --- | --- |
| Show the right time on the badge every morning | Open the client "Badge cards" page and click "Connect device"; or open the hotspot web page once on a phone |
| Change name, department, or role and sync it | Device at the badge home -> client "Badge cards" -> connect Bluetooth -> "Read device" -> edit the personal card -> "Save card" -> "Sync local to device" |
| Change the avatar or an image card | Put the device in "Hotspot mode" -> connect the phone to `FoloBadge` and open `http://192.168.4.1` to upload, crop, and save; or connect the computer to the hotspot and switch the client to "Wi-Fi hotspot" |
| Dictate a paragraph | Client "Voice input" -> "Start listening" -> device "Voice input" -> hold OK and speak -> release -> wait for recognition and paste |
| Speak Chinese and output English | Enable translation with the AI engine in Settings -> double-click Up on the device voice screen to enter translation mode -> hold OK and speak Chinese |
| Move to a new computer | Install the ASR installer -> run the client -> auto-detect recognition tools in Settings -> download or import models -> test recognition -> connect the device over Bluetooth; fetch existing cards with "Read device" or restore from backup |
| Send the client to a colleague without Whisper | Send `FoloPassport-Badge.exe` together with `FoloPassport-ASR-Setup-<version>.exe`; after installing the ASR installer they auto-detect and download models in the client, or switch to an OpenAI-compatible endpoint (see 3.4) |
| Upgrade firmware | First "Backup (with images)..." in hotspot mode -> flash the new firmware on the "Flash firmware" page -> "Restore backup..." after reboot |

## 11. Data, updates, and uninstalling

| Data | Location / notes |
| --- | --- |
| Client configuration | `config.json` next to the exe (device binding, recognition command, translation/polish settings; may contain API keys, so do not share it) |
| Client local card cache | `badge_cards.json` next to the exe |
| Client logs | `gui.log` next to the exe; self-check log `selfcheck.log` |
| Recognition tools | Default `%LOCALAPPDATA%\FoloPassport\ASR` (`WHISPER_DIR` may point elsewhere) |
| Recognition models | `models\` under the engine folder, or wherever imported local `ggml-*.bin` files live |
| Device cards and settings | Device NVS (`badge` for cards, `app_cfg` for screen timeout, brightness, and date/time display) |
| Device images and avatars | Device `images` partition (32 slots of 64 KB) |

- **Update the client**: close the running client and replace `FoloPassport-Badge.exe`; `config.json` and `badge_cards.json` in the same folder are preserved.
- **Update firmware**: follow section 4. The merged full image clears NVS, so always back up first.
- **Uninstall the ASR engine**: uninstall it from Windows Settings -> Apps; `models\` is kept, so delete model files manually if you want a complete cleanup.

## 12. Quick troubleshooting

| Symptom | What to do |
| --- | --- |
| Client cannot connect, read, or sync | Make sure the device is on at the badge home (hotspot mode pauses Bluetooth), computer Bluetooth is on, and the device is within 1 m; close other client windows using Bluetooth or click "Stop listening" first. On a desktop without a Wi-Fi adapter, use Bluetooth for text cards and do not switch to "Wi-Fi hotspot". |
| Bluetooth and voice fight over the connection | Current builds handle this: "Start listening" disconnects the badge link first, and entering voice mode on the device drops a badge sync link and re-advertises while keeping an existing voice connection. If it still fails, click "Disconnect" on the badge page and retry. |
| Connected but the device clock did not update | Current builds sync time as soon as the Bluetooth connection is established; if it still shows old time, click "Read device", "Sync local to device", or "Save settings", or open the phone hotspot page once. |
| Chinese recognized as English | Make sure you run the current client and the local command prompt is Chinese; clicking "Auto-detect local recognition tools" in Settings fixes it automatically. |
| Pressing OK reports recording failure | Update to the latest badge firmware; older firmware initialized audio after BLE and ran out of internal memory. |
| Device buttons do nothing or the screen is frozen | Update to the latest badge firmware; older firmware could freeze on rounded-corner image cards due to low memory. |
| Phone cannot open `192.168.4.1` | Make sure the phone is on `FoloBadge` with password `73915284`; turn off mobile data or "auto-switch to mobile data"; reopen `http://192.168.4.1`. |
| Several devices with the same name nearby | Use "Change device" on the client "Badge cards" page to scan and choose again, or "Unbind" and reconnect; the chosen Bluetooth address is remembered. |
| Cards are gone after flashing | Writing the merged full image from `0x0` clears NVS; back up in hotspot mode first, then "Restore backup...". |

See [Troubleshooting](troubleshooting.md) for detailed diagnostics.

## 13. Verify downloads and get help

- Release notes list the SHA-256 of every asset. On Windows, run the following and compare the output with the Release notes:

```bat
certutil -hashfile FoloPassport-Badge.exe SHA256
certutil -hashfile FoloToy-AI-Passport-full.bin SHA256
certutil -hashfile FoloPassport-ASR-Setup-1.0.0.exe SHA256
```

- Source, issues, and releases: <https://github.com/lionkingliang/FoloPassport-Badge-Kit>
- Developers and advanced usage: see the repository root [README.md](../../README.md); module and protocol details: [Architecture](architecture.md).
- This project is based on FoloToy AI Passport and is released under the MIT License.
