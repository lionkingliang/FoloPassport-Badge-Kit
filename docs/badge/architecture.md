# Architecture (FoloPassport-Badge-Kit)

[简体中文](architecture.zh_CN.md) · English

This document describes the system layout, firmware modules, BLE and hotspot protocols, data model, and desktop client structure of FoloPassport-Badge-Kit. For quick start and configuration, see the root [README.md](../../README.md).

## 1. System overview

The system has three parts:

| Part | Location | Purpose |
| --- | --- | --- |
| Device firmware | `main/`, `components/bsp/` | ESP32-C3 + ESP-IDF 5.5.3 + LVGL + NimBLE; card display, phone web page, BLE sync, voice capture |
| Desktop client | `tools/pc_badge/` | Windows desktop app (Python/tkinter, optionally packaged as a single exe); card editing, BLE/hotspot sync, speech recognition, polish and translation, model management, firmware flashing |
| Phone web page | `assets/web/badge_editor.html` | Offline page served in hotspot mode (about 9.7 KB gzipped, embedded in firmware); edit cards, upload images and avatars, adjust display settings, generate NFC payloads |

The legacy voice-only client in `tools/pc_bridge/` and the voice-only firmware `build/FoloToy-AI-Passport-full.bin` remain separate and do not participate in badge BLE sync or the hotspot flow.

## 2. Hardware constraints and partitions

- MCU: ESP32-C3, 8 MB flash, no PSRAM, 240x320 display, ES8311 audio codec, three buttons, passive NTAG213 tag on the back.
- Partition table (`partitions.csv`):

| Partition | Type / subtype | Offset | Size | Purpose |
| --- | --- | --- | --- | --- |
| `nvs` | data / nvs | `0x9000` | `0x6000` | cards, settings, Wi-Fi/BLE configuration |
| `phy_init` | data / phy | `0xf000` | `0x1000` | RF calibration data |
| `factory` | app / factory | `0x10000` | `0x3f0000` | application firmware (about 4 MB) |
| `images` | data / 0x40 (custom) | `0x400000` | `0x200000` | 32 slots of 64 KB for images and avatars |

Memory strategy under the no-PSRAM constraint:

- Audio I2S/codec is initialized before BLE starts, so internal RAM is still available for DMA buffers. The recording TX queue is 8 KB.
- Images and avatars live in the `images` partition and are mapped read-only for LVGL directly; the last two mapped slots are cached.
- LVGL corner clipping is not used (`clip_corner` allocates an ARGB layer of about 120 KB). Rounded corners are baked into image pixels during client/web cropping, using the screen background gradient.
- Selecting a card is persisted to NVS with a delayed batched write, so it does not contend with image remapping on flash.

## 3. Firmware modules and boot order

| Module | Responsibility |
| --- | --- |
| `main.c` | startup, mode state machine, button event dispatch, task creation |
| `badge_model.*` | pure logic independent of ESP-IDF/LVGL: card model, default cards, display text, NFC payload and capacity estimate, form/JSON serialization, date/lunar formatting |
| `badge_store.*` | NVS storage of cards and selection, migration from `badge_card_v1_t` and legacy defaults, delayed write-back |
| `image_store.*` | `images` partition slot management (176x176 and 96x128 metadata, mapping cache) |
| `app_ui.*` | five LVGL screens (badge, menu, voice, settings, hotspot) and a 100 ms refresh timer |
| `web_hotspot.*` | HTTP server and `/api/*` endpoints in hotspot mode, embedded phone web page |
| `badge_sync.*` / `badge_sync_proto.*` | BLE sync request dispatch (same semantics as `/api/*`) and `@Q/@A/@Z` chunk framing |
| `ble_bridge.*` | NimBLE peripheral: connection parameters, `FoloPassport-Mic` advertising, control and audio notify characteristics |
| `voice_capture.*` | I2S recording, ADPCM encoding, MTU-aware packet packing, drop counter |
| `app_logic.*` | voice button state machine, `vp_parse_cmd` control parser, result pagination |

Boot order (simplified): NVS init, then `voice_capture_init()` (ES8311 and I2S, before BLE), `badge_store_init()`, `badge_image_init()`, `app_ui_init()` showing the badge screen, BLE advertising (unless hotspot mode), then the `app_task` event loop.

Concurrency model:

- Button, capture, and BLE callbacks only post events to a message queue; they never block.
- `app_task` consumes events and handles mode changes and UI updates; hotspot startup and recording TX run in separate tasks.
- LVGL is not thread-safe: widget access stays inside the LVGL task/timer, while other modules update state through `app_ui_*` functions that take a lock.

## 4. Screens and state machine

Five screens: `APP_SCREEN_BADGE` (badge home), `APP_SCREEN_MENU` (menu: voice input / hotspot mode / settings), `APP_SCREEN_VOICE` (voice input), `APP_SCREEN_SETTINGS` (screen timeout / brightness), `APP_SCREEN_HOTSPOT` (hotspot info). The full button map is in the root [README.md](../../README.md).

The top-left status area on the badge screen is refreshed by a 100 ms timer and only redrawn when the second changes or the state is marked dirty:

- Line 1: date `YYYY.MM.DD` and time (`HH:MM:SS` in 24-hour mode or `hh:MM:SS AM/PM` in 12-hour mode); battery icon on the right.
- Line 2: lunar year and month, for example the equivalent of "lunar Bing-Wu year, winter month"; leap months include a "leap" label.
- Time is displayed in UTC+8 (`epoch + 8h`); placeholders appear until the clock is set.
- Lunar data comes from a compressed 1901-2100 year table generated by .NET `ChineseLunisolarCalendar` in `main/badge_model.c`; the base date is 1901-02-19 (first day of the first lunar month). Month names are output in Chinese characters on screen.

## 5. Data model and storage

Card (`badge_card_t`, up to 12 cards):

- `type`: 0 personal card, 1 URL, 2 phone, 3 Wi-Fi, 4 text, 5 image, 6 contact.
- Fields: `title`, `name`, `org` (department; vCard ORG), `role` (job title; vCard TITLE), `tel`, `email` (legacy compatibility field, unused by the new UI), `url` (URL; image slot for image cards; avatar slot for personal cards), `ssid`, `pass`, `wifi_enc`, `text`, `contact_count` and `contact[6]` (custom contact fields with label/value).
- Field capacities (including trailing NUL): title 37, name 37, org 61, role 33, tel 33, email 49, url 97, ssid 33, pass 65, text 161, contact label 25, contact value 65.
- Defaults are four cards: personal card, contact, home Wi-Fi, note. Legacy default cards and legacy custom cards (`badge_card_v1_t`) migrate automatically on first boot.

NVS and partitions:

- Namespace `badge`: `count`, `sel`, `c0` to `c11`.
- Namespace `app_cfg`: `screen_to`, `brightness`, `dt_date`, `dt_time` (0 off / 1 24-hour / 2 12-hour), `dt_lunar`.
- `images` partition: 64 KB per slot; images are 176x176 RGB565 little-endian, 61952 bytes; avatars are 96x128 RGB565 little-endian, 24576 bytes; slot metadata stores dimensions.

State JSON (`/api/state` and `GET /api/state` over BLE sync):

```json
{
  "selected": 0, "timeout": 30, "brightness": 80,
  "show_date": 1, "time_mode": 1, "show_lunar": 1,
  "count": 4,
  "cards": [
    {"type": 0, "title": "", "name": "Zhang San", "org": "Engineering", "role": "Engineer",
     "url": "", "tel": "", "email": "", "ssid": "", "pass": "", "wifi_enc": "wpa", "text": "", "fields": []}
  ]
}
```

Form fields map to JSON as `type`, `title`, `name`, `org`, `role`, `tel`, `email`, `url`, `ssid`, `pass`, `wifi_enc` (`wpa`/`wep`/`none`), `text`; contact fields use `fcount` plus `flabel_<i>` / `fvalue_<i>`. Saving a card accepts `index` (`-1` means append).

## 6. BLE protocol

- Advertising name: `FoloPassport-Mic`.
- UUIDs: service `5a1b0001-7c3e-4f2a-9b6d-1a2b3c4d5e6f`; control characteristic (CTRL) `5a1b0002-...`; audio notify characteristic (AUDIO) `5a1b0003-...`.
- Connection parameters: interval min/max 6/12 (units of 1.25 ms), max CE length 24; preferred MTU 512, MSYS block 576.

### 6.1 Badge sync (CTRL characteristic)

Request payloads follow the same semantics as the hotspot HTTP API:

- Request chunks (PC to device): `@Q:<id>:<total>:<offset>:<payload>`
- Response chunks (device to PC): `@A:<id>:<offset>:<payload>`
- Response end: `@Z:<id>`

The `payload` is ASCII text:

```text
GET /api/state
POST /api/<path>\n<urlencoded form body>
```

- Request payload limit is 4096 bytes; a write frame stays within the 240-byte device CTRL buffer, so the client sizes chunks from the current MTU (header about 26 bytes) and paces chunks at about 12 ms.
- Supported paths: `GET /api/state`, `POST /api/card`, `/api/delete`, `/api/select`, `/api/settings`, `/api/time`.
- Image and avatar upload/read are **not** supported over BLE; `/api/image*` exists only in hotspot HTTP mode.
- After the handshake (`GET /api/state`) succeeds, the client immediately sends `POST /api/time` to set the clock; a failure does not break the connection.
- Multi-device handling: the client stores the first connected/chosen device address in `device_address` in `config.json`; later connections match that address, and when several same-name devices are visible it shows a chooser with name, address, and RSSI.

### 6.2 Voice input (CTRL + AUDIO notify)

- In voice input mode the same BLE service is reused; CTRL carries control/status text frames.
- `vp_parse_cmd` recognizes `PING`, `TEXT:<text>`, `MORE:<text>`, `STATUS:<text>`, and `TRANS:<0|1>` (translation toggle sync).
- Audio streams from the AUDIO notify characteristic as ADPCM frames, merged into larger packets up to MTU; frames are dropped (and counted) when the queue is full.
- Connection handling when entering voice mode: if the current link has not subscribed to AUDIO (a badge sync link), the device disconnects it and advertises again for the voice client, while notifying the voice state machine; if AUDIO is already subscribed (voice client already connected), the link is kept and its state is synchronized. The desktop client also releases its persistent badge link before starting voice listening.
- The device stores no ASR or translation engine configuration. Translation is a session-level toggle: synced by the client on connect, toggled on the device by double-clicking Up, and reported to the PC as `TRANS:1/0`; no echo to avoid loops.

## 7. Hotspot HTTP API

Hotspot mode starts a SoftAP: SSID `FoloBadge`, password `73915284`, address `http://192.168.4.1`. BLE advertising stops while hotspot mode is active and resumes on exit.

| Method | Path | Parameters and behavior |
| --- | --- | --- |
| GET | `/` | Embedded phone web page (gzip) |
| GET | `/api/state` | Full state JSON (section 5) |
| POST | `/api/card` | Form fields to save a card; `index` omitted or -1 appends; returns `{"ok":true,"index":N}` |
| POST | `/api/delete` | `index`; at least one card is kept |
| POST | `/api/select` | `index`; switch the displayed card |
| POST | `/api/settings` | Any of `timeout`, `brightness`, `show_date`, `time_mode`, `show_lunar`; at least one |
| POST | `/api/time` | `epoch` (Unix seconds, valid range 1704067200-4102444800) |
| GET | `/api/image?slot=N` | Raw RGB565 data of a slot (size from slot metadata) |
| POST | `/api/image/begin` | `slot` optional; `kind=avatar` for avatars (default image); returns assigned `slot` |
| POST | `/api/image/chunk?slot=N&offset=M` | Raw binary chunk up to 2048 bytes, written in offset order |
| POST | `/api/image/end` | `slot`; validates complete length and stores dimension metadata (image 176x176, avatar 96x128) |

- Request body limit is about 3.5 KB (image chunks use the binary stream, 2 KB each); total upload length is 61952 bytes for images and 24576 bytes for avatars.
- Errors return `{"ok":false,"error":"..."}` with 4xx/5xx codes.
- The desktop client builds on these API semantics for state normalization and JSON backup/restore (cards, settings, image slots). When a phone connects to the device hotspot, turn off mobile data auto-switching; otherwise requests fail because the hotspot has no internet access.

## 8. Desktop client structure

| Module | Responsibility |
| --- | --- |
| `gui.py` | tkinter UI: Badge Cards, Voice Input, Settings, Flash Firmware, Log pages; window-adaptive layout (single column with scrolling when narrow); tray icon; event queue back to the main thread |
| `badge_api.py` | Hotspot HTTP client, state normalization, card defaults and form fields, image/avatar crop and RGB565 conversion, rounded-corner pixel baking, backup/restore, clock sync |
| `badge_ble.py` | BLE scan/binding/connect, `@Q/@A/@Z` chunked requests, persistent link and one-shot sessions, clock sync on connect |
| `voice_bridge.py` | BLE voice listening, audio assembly and WAV output, recognize-polish-translate-paste pipeline, hotkeys, tray, config I/O |
| `asr.py` | Local whisper.cpp command line and resident `whisper-server` (lazy start, dynamic `audio_ctx`, idle exit, command-line fallback); Chinese prompt sent per request; OpenAI-compatible cloud API |
| `asr_assets.py` / `asr_manager.py` | Preset model and CUDA component catalog (URL, size, SHA-256), resumable download and verification, local model scan/reuse/import, CUDA component extraction and installation |
| `translate.py` | Translation routing: AI translation (reuses polish API config, auto-detects language direction) and Whisper offline translation (non-turbo model, switches model automatically) |
| `polish.py` | Post-recognition polish via DeepSeek/OpenAI-compatible API; keeps raw text on failure |
| `settings.py` | Config load/save, whisper tool directory probing and auto-detect |
| `flash.py` / `esptool_helper.py` | Firmware flashing (esptool) and the esptool helper embedded in the packaged exe |
| `build_exe.py` | PyInstaller one-file build with icon and embedded esptool helper |
| `protocol.py` | BLE name and UUID constants |

Data flow: hold OK on the device to record, ADPCM streams over BLE notify, the client decodes it to a 16 kHz mono WAV, runs recognition (CLI, resident server, or cloud), optionally polishes, optionally translates (translation-only output), then pastes or shows the result; the device shows large/small text results at the same time.

## 9. Build, test, and release

- `tools/validate.sh --static`: `check_repo.py` (document pairing, links, sensitive content, and more) plus host tests (badge model, web assets, font coverage).
- `tools/validate.sh --firmware`: ESP-IDF 5.5.3 build, merged image verification, and archive to `build/firmware/<sha256>/`; the badge firmware is written to `build/pc_badge/FoloToy-AI-Passport-full.bin`.
- `tools/gen_badge_web.py`: compresses `assets/web/badge_editor.html` into `main/badge_web_assets.c` (gzip must stay under 16 KB).
- `tools/pc_badge/build_exe.py`: builds `build/desktop-exe/FoloPassport-Badge.exe` (`--selfcheck` verifies dependencies).
- `tools/make_asr_installer.py --variant tiny|full|both`: builds recognition engine installers with Inno Setup 6 (default output under `<repo>/release`; override with `--whisper-dir` and `--out-dir`).
- Build outputs are not committed to git. Releases attach them with SHA-256 values, while models and CUDA tools are downloaded by the client from official sources and verified.
