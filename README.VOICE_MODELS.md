# Voice Recognition Model and Whisper Toolchain Guide

[English](README.VOICE_MODELS.md) | [简体中文](README.VOICE_MODELS_ZH.md) | [Project README](README.md)

This document describes where the local speech-recognition models and whisper.cpp tools live, which models are installed, how they are managed, and how other projects can reuse them.

## 1. Overall location

All recognition tools and models live under **`D:\whisper`** (outside this repository) for two reasons:

- Model files are large (hundreds of MB) and do not belong in Git;
- On Windows, `whisper-cli.exe` does not support paths containing non-ASCII characters such as Chinese directory names (the process crashes with exit code `0xC0000409`), so tools and models must stay in an ASCII-only path.

| Path | Contents |
| --- | --- |
| `D:\whisper\bin\Release\` | whisper.cpp **v1.9.2** Windows x64 **CPU** prebuilt binaries: `whisper-cli.exe`, `whisper-server.exe`, `whisper.dll`, `ggml*.dll`, and per-ISA `ggml-cpu-*.dll` runtime selectors |
| `D:\whisper\models\` | GGML model files (see next table) |
| `D:\whisper\recordings\` | WAV recordings saved when `save_audio_dir` is enabled in the PC bridge config (16 kHz / 16-bit / mono), useful for debugging |
| `D:\whisper\cuda\` | Optional CUDA acceleration download location (currently **downloading, not installed or verified**; see section 6) |
| `D:\whisper\test_tts.wav` | A 6.36-second Chinese test clip used to verify a model |

## 2. Installed models

| Model file | Size | Quantization | SHA-256 | Role |
| --- | --- | --- | --- | --- |
| `ggml-small-q5_1.bin` | 190,085,487 bytes (~181 MiB) | Q5_1 | `ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb` | **Current default**: fast and light; used with simplified-Chinese prompt, OpenCC conversion and DeepSeek polish |
| `ggml-large-v3-turbo-q5_0.bin` | 574,041,195 bytes (~547 MiB) | Q5_0 | `394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2` | Higher accuracy, much slower on CPU; switch to it when quality matters more |

Measured on this machine (24 logical CPU threads) with the 6.36-second test clip:

| Configuration | Time | Notes |
| --- | --- | --- |
| small-q5_1, `-t 4` (default) | about 2.57 s | output occasionally traditional; post-processing converts to simplified |
| small-q5_1, `-t 12 -bs 1 -bo 1 -nf` | **about 1.23 s** | simplified; current default configuration |
| large-v3-turbo-q5_0, `-t 4` (default) | about 12.33 s | simplified |
| large-v3-turbo-q5_0, `-t 20 -bs 1 -bo 1 -nf` | about 5.00 s | simplified |

A real 3.4-second recording through the full pipeline took 1.19 s for ASR plus 0.49 s for DeepSeek polish.

Known limitations:

- The small model often mishears rare proper nouns or technical terms as homophones (e.g. the Chinese term for firmware flashing was once heard as several near-homophone variants). Adding whisper `--prompt` hotwords alone was unreliable; this project corrects such terms during the DeepSeek polish stage using a glossary (see section 4).
- `whisper-cli` only transcribes speech; it does not polish text or convert traditional characters. Those steps are done by the PC bridge (`asr.py` / `polish.py`).

## 3. How this project invokes it

Config file: `tools/pc_bridge/config.json` (local file, git-ignored because it stores API keys; a template lives in `tools/pc_bridge/config.example.json`). It can also be edited in the client Settings tab under recognition command.

Current recognition command (`asr.engine = command`):

```text
D:/whisper/bin/Release/whisper-cli.exe -m D:/whisper/models/ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f {wav} --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

Pipeline (`tools/pc_bridge/voice_bridge.py`, `asr.py`, `polish.py`):

1. The device streams ADPCM audio over BLE; the PC bridge decodes it into a 16 kHz / 16-bit / mono WAV temp file.
2. The command above runs with `{wav}` replaced by that file path; stdout is the transcript. On Windows the child process uses `CREATE_NO_WINDOW` so no console window appears.
3. `asr.py` normalizes whitespace and, when `asr.to_simplified` is true (default), converts traditional Chinese to simplified with OpenCC `t2s`.
4. When `polish.enabled=true`, the text is polished via a DeepSeek / OpenAI-compatible `/chat/completions` endpoint (default `https://api.deepseek.com/v1`, `deepseek-chat`). The top-level comma-separated `hotwords` list is appended as a terminology glossary to the polish prompt so homophone mistakes are corrected.
5. The result is copied to the clipboard and auto-pasted into the active window, then written back to the device screen in chunks (the device stores up to about 1000 bytes and paginates automatically).

Timeout: `asr.timeout_s` is the baseline (default 120 s); `asr.py` reads the WAV duration and uses `max(timeout_s, duration * 4 + 30 s)` so long recordings are not cut off prematurely.

## 4. Common options and hotwords

Verified `whisper-cli.exe` options (v1.9.2):

| Option | Meaning |
| --- | --- |
| `-m <model>` | Path to the GGML model file |
| `-f <audio>` | Input audio (wav / mp3 / flac / ogg, etc.) |
| `-l zh` | Force Chinese language (`auto` to detect) |
| `-nt` | No timestamps in output (plain text only) |
| `-np` | No log printing; results go to stdout for easy parsing |
| `-t N` | Thread count (default 4; 12-20 works well on this machine) |
| `-bs 1 -bo 1 -nf` | Greedy decoding and no temperature fallback: faster, and produced simplified output more consistently here |
| `--prompt "..."` | Initial prompt; currently an English prompt biases simplified Chinese output |
| `-tr` | Translate to English |
| `-otxt / -osrt / -oj` | Write txt / srt / json output files |

Hotwords: fill comma-separated terms in the client Settings tab (currently prefilled as examples in `config.json`). They take effect through the polish prompt; measured effect: a homophone mistake for the firmware-flashing term was corrected to the right word. Putting hotwords only into whisper `--prompt` was unreliable for such homophones, so keep polish enabled.

## 5. Managing models

### 5.1 Switching models

Edit `-m` in `tools/pc_bridge/config.json` (`asr.command`) or in the GUI Settings tab, then save/restart the client. For example, using the turbo model with more threads:

```text
D:/whisper/bin/Release/whisper-cli.exe -m D:/whisper/models/ggml-large-v3-turbo-q5_0.bin -l zh -nt -np -t 20 -bs 1 -bo 1 -nf -f {wav} --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

### 5.2 Downloading models

Official model source: HuggingFace repository `ggerganov/whisper.cpp`:

```text
https://huggingface.co/ggerganov/whisper.cpp/resolve/main/<model-file-name>
```

Common names: `ggml-small-q5_1.bin`, `ggml-large-v3-turbo-q5_0.bin`, `ggml-base.bin`, `ggml-medium-q5_0.bin`, `ggml-large-v3-turbo.bin`, etc. Place them in `D:\whisper\models\`, record/check SHA-256, and keep the path ASCII-only.

### 5.3 Verifying a model

```bat
cd /d D:\whisper
bin\Release\whisper-cli.exe -m models\ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f test_tts.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

A healthy run exits with code 0 and prints a clean Chinese sentence to stdout.

### 5.4 HTTP server mode (optional)

`D:\whisper\bin\Release\whisper-server.exe` can serve a model over HTTP for other projects (default `--host 127.0.0.1 --port 8080`, inference path `--inference-path /inference`, optional `--convert` using ffmpeg for non-WAV input). It is **not** an OpenAI `/v1/audio/transcriptions` compatible endpoint. For OpenAI-compatible use, configure this project's `asr.engine = openai` against whisper.cpp server / faster-whisper / vLLM or any service exposing that endpoint (`asr.py` supports it).

### 5.5 Cleanup and backup

- `D:\whisper\recordings\` grows over time; delete old WAV files as needed or empty `save_audio_dir` in `config.json`.
- Models can be re-downloaded from the official source; keep the recorded SHA-256 values for verification.
- Keep the DLLs next to the executables inside `D:\whisper\bin\Release\`; do not move an executable alone.

## 6. GPU (CUDA) acceleration status

- GPU on this machine: NVIDIA GeForce RTX 5070 Ti (16 GB VRAM), driver 595.79 (supports CUDA 13.2).
- The current installation is the **CPU** build of whisper.cpp, so the GPU is not used and no model is loaded there; this is expected.
- A Windows CUDA 12.4 prebuilt package (about 735 MB) is being downloaded from `https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-win-cuda-12.4.0-x64.zip` into `D:\whisper\cuda\whisper-bin-win-cuda-12.4.0-x64.zip`.
- **Status: download in progress; not extracted or verified yet.** The plan is to extract it, benchmark speed/VRAM (about 13.2 of 16.3 GB VRAM was already in use at that time), and only then switch the config to the CUDA build and possibly back to the large-v3-turbo model; if VRAM is insufficient or it misbehaves, keep the CPU setup.

## 7. Reuse in other projects

1. Reuse the whole `D:\whisper` folder (or copy it to an ASCII-only path with executables, DLLs and models together).
2. Call it from Python (pattern used by `tools/pc_bridge/asr.py`):

   ```python
   import subprocess
   cmd = [
       r"D:/whisper/bin/Release/whisper-cli.exe",
       "-m", r"D:/whisper/models/ggml-small-q5_1.bin",
       "-l", "zh", "-nt", "-np", "-t", "12", "-bs", "1", "-bo", "1", "-nf",
       "-f", wav_path,
       "--prompt", "The following is Mandarin Chinese speech, transcribed in Simplified Chinese.",
   ]
   kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
   out = subprocess.run(cmd, capture_output=True, timeout=120, **kwargs).stdout
   text = out.decode("utf-8", errors="replace").strip()
   ```

3. For long-running use, keep three stages separate: whisper transcription (offline) -> text normalization / traditional-to-simplified conversion (OpenCC) -> optional LLM polish with a terminology glossary; make model path, thread count and timeout configurable.
4. Cautions:
   - Never put executables/models under a path with non-ASCII characters (crash with `0xC0000409`);
   - Read transcript text from stdout; stderr carries logs; use `-np -nt` to keep stdout clean;
   - Recognition time grows roughly linearly with audio length (small CPU model is roughly 1.2-1.3 s per 6.4 s audio here); extend timeouts for long audio;
   - Models come from OpenAI Whisper (MIT license); whisper.cpp is MIT; keep attribution and license notices when redistributing.

## 8. Related files

| File | Purpose |
| --- | --- |
| `tools/pc_bridge/asr.py` | ASR engines (command / OpenAI-compatible), OpenCC conversion, adaptive timeout |
| `tools/pc_bridge/polish.py` | DeepSeek/OpenAI-compatible polish, default prompt, quote stripping |
| `tools/pc_bridge/voice_bridge.py` | Main flow: BLE audio -> ASR -> polish -> clipboard/paste -> device write-back; hotword prompt assembly |
| `tools/pc_bridge/config.json` / `config.example.json` | Live config / template (command, engines, polish, hotwords) |
| `tools/pc_bridge/gui.py` | Desktop GUI: recognition command, polish, hotwords, tray background, flashing tab |
| `main/` (this repository firmware) | Device recording, BLE transport, display and settings |

## 9. Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `whisper-cli` crashes with exit code `3221226505` (`0xC0000409`) | Non-ASCII path; move exe/models to an ASCII path such as `D:\whisper` |
| "Cannot connect" ASR error | Check that `config.json` exists and command path is correct; an old GUI window may overwrite newer settings on save, so restart the client after edits |
| Output is traditional Chinese | Keep `asr.to_simplified=true` (requires `opencc-python-reimplemented`) and the simplified-output prompt |
| Proper nouns always wrong | Add them to the Settings tab hotwords field and keep polish enabled, or switch to `ggml-large-v3-turbo-q5_0.bin` (slower on CPU) |
| Slow recognition | Increase `-t` (12-20 on CPU), keep `-bs 1 -bo 1 -nf`, or wait for the CUDA build validation to enable GPU |
| Long recording fails | `asr.py` already scales timeout with duration; very long audio is slow and device screen write-back is capped at about 1000 bytes (roughly 330 CJK characters) |
