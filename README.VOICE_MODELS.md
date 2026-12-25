# Speech Recognition Model Selection and Whisper Toolchain Development Guide

[English](README.VOICE_MODELS.md) | [简体中文](README.VOICE_MODELS_ZH.md) | [Project README](README.md) | [Operations Guide](README.OPERATIONS.md)

This document is a general developer reference: how to choose a Whisper model for your hardware and use case, how to run local speech recognition with `whisper.cpp`, how to integrate it into an application (especially Chinese voice input), how to manage models, and measured performance data. For the actual deployment of tools and models on this machine, see the external note `D:\AI-passport-build\WHISPER_LOCAL_AGENT_GUIDE.md`.

## 1. Choosing a model

### 1.1 By hardware

| Environment | Recommended model | Notes |
| --- | --- | --- |
| **CPU (general)** | `small` (q5_1) | Best CPU default: usable Chinese accuracy, near real-time; ~1.2 s for a 6.36 s clip on a 24-thread CPU |
| CPU (weak CPU / real-time) | `base` or `tiny` | Fast and small, but Chinese accuracy drops noticeably; short commands only |
| CPU (offline batch, accuracy first) | `medium` or `large-v3-turbo` (q5_0) | More accurate but much slower (turbo is roughly 4-10x slower than small on CPU) |
| **GPU (CUDA / Metal / Vulkan, ≥ 4 GB VRAM)** | `large-v3-turbo` (q5_0 or f16) | Best overall on GPU: large-model accuracy with turbo speed; ~2 GB VRAM (q5_0) |
| GPU (plenty of VRAM, max accuracy) | `large-v3` | Highest Whisper accuracy; ~3-5 GB VRAM, slower than turbo |
| GPU (tight VRAM / concurrent load) | `medium` or `small` | Use when VRAM is under 3 GB or multiple streams run at once |

Quantization levels (size / speed / accuracy trade-off):

| Quantization | Characteristics |
| --- | --- |
| `f16` | Accuracy baseline, largest files |
| `q8_0` | Near-lossless, about half the f16 size |
| `q5_1` / `q5_0` | Small with little accuracy loss; recommended for distribution and CPU inference |
| `q4_0` | Smallest, noticeable accuracy loss; only for severely constrained devices |

Approximate model sizes: `tiny` 75 MB, `base` 142 MB, `small` f16 466 MB / q5_1 181 MiB, `medium` f16 ~1.5 GB, `large-v3-turbo` f16 ~1.5 GB / q5_0 547 MiB, `large-v3` f16 ~2.9 GB.

### 1.2 By use case

| Use case | Recommended | Notes |
| --- | --- | --- |
| Chinese voice input / dialog (CPU) | `small` q5_1 | With simplified-output prompt, OpenCC t2s conversion, and optional LLM hotword polish (section 4) |
| Chinese voice input / dialog (GPU) | `large-v3-turbo` | Better accuracy and latency than CPU setups |
| Low-latency live captions | `base` / `small` (CPU) or `large-v3-turbo` (GPU) | Greedy decoding and disabled temperature fallback speed it up further |
| Multilingual / auto language detection | `medium` / `large-v3-turbo` | Use `-l auto` |
| Offline batch transcription | `medium` / `large-v3-turbo` / `large-v3` | Relax timeouts; can output txt/srt/json |
| Many technical terms / proper nouns | Larger model + hotword polish | Whisper `--prompt` hotwords are unreliable for homophones; correct after ASR with a glossary (section 4) |

## 2. Toolchain and model format

- Engine: `whisper.cpp` (MIT license) provides `whisper-cli`, `whisper-server` (HTTP), `whisper.dll`, etc. Windows prebuilt packages exist for CPU and GPU (CUDA / Vulkan).
- Model format: GGML (`ggml-*.bin`) from HuggingFace `ggerganov/whisper.cpp` (models derived from OpenAI Whisper, MIT license).
- Deployment conventions:
  - Keep tools and models outside the Git repository (models are hundreds of MB), e.g. under `<WHISPER_ROOT>`;
  - **On Windows the path must be ASCII-only**: `whisper-cli.exe` crashes on paths with Chinese characters (exit code `0xC0000409` / `3221226505`);
  - Keep executables with their DLLs in the same directory; keep models under `models/`.

Suggested layout:

```text
<WHISPER_ROOT>/
  bin/Release/        # CPU build: whisper-cli.exe, whisper-server.exe, whisper.dll, ggml*.dll
  cuda/Release/       # CUDA build: whisper-cli.exe, ggml-cuda.dll, cuBLAS/cuDART DLLs (verified here)
  models/             # ggml-*.bin
  recordings/         # optional: saved WAVs for debugging
  test_tts.wav        # optional: test clip
```

## 3. Invocation

### 3.1 Common CLI options (verified with whisper.cpp v1.9.x)

| Option | Meaning |
| --- | --- |
| `-m <model>` | Path to the GGML model file (required) |
| `-f <audio>` | Input audio (wav / mp3 / flac / ogg, etc.) |
| `-l zh` | Force language (`auto` to detect) |
| `-nt` | No timestamps (plain text only) |
| `-np` | No log output; results go to stdout for easy parsing |
| `-t N` | Thread count (CPU default 4; set to 8-20 based on cores) |
| `-bs 1 -bo 1 -nf` | Greedy decoding with no temperature fallback: much faster, and more consistently simplified Chinese |
| `--prompt "..."` | Initial prompt; an English prompt biases simplified Chinese output |
| `-tr` | Translate to English |
| `-otxt / -osrt / -oj` | Write txt / srt / json output files |

Simplified Chinese example:

```text
whisper-cli.exe -m models/ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f input.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

Current default on this machine (CUDA GPU + large-v3-turbo; on GPU the greedy speed flags are unnecessary and default decoding is more accurate):

```text
D:/whisper/cuda/Release/whisper-cli.exe -m D:/whisper/models/ggml-large-v3-turbo-q5_0.bin -l zh -nt -np -f {wav} --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

### 3.2 Integration notes

1. **Subprocess call** (simplest, see section 6): substitute the `{wav}` path, read stdout as the transcript, use `CREATE_NO_WINDOW` on Windows, and always pass `-np -nt`.
2. **Encoding**: decode output as UTF-8 (fallback `errors="replace"`); do not depend on the system ANSI code page.
3. **Timeout**: ASR time grows with audio length; scale timeouts as `max(base_timeout, duration * factor + margin)`.
4. **Three-stage pipeline** (recommended):
   - 1) Whisper transcription (local/offline);
   - 2) text normalization + traditional-to-simplified conversion (e.g. OpenCC `t2s`);
   - 3) optional LLM polish (OpenAI-compatible `/chat/completions`) with a terminology glossary to fix homophones.
5. **Server mode**: `whisper-server` serves a model over HTTP (default `--host 127.0.0.1 --port 8080`, inference path `--inference-path /inference`, `--convert` uses ffmpeg for non-WAV input). Note it is **not** an OpenAI `/v1/audio/transcriptions`-compatible endpoint; for OpenAI compatibility use faster-whisper, vLLM, or similar, or point this project's `asr.engine = openai` at such a service.
6. **Concurrency**: on CPU limit to 1-2 concurrent jobs; on GPU watch VRAM and batch size.

### 3.3 Integration points in this project

| File | Purpose |
| --- | --- |
| `tools/pc_bridge/asr.py` | ASR engines (command / OpenAI-compatible), OpenCC conversion, adaptive timeout |
| `tools/pc_bridge/polish.py` | DeepSeek/OpenAI-compatible polish, default prompt, quote stripping |
| `tools/pc_bridge/voice_bridge.py` | Main flow: BLE audio → ASR → polish → clipboard/paste → device write-back; hotword assembly |
| `tools/pc_bridge/config.json` / `config.example.json` | Live config / template (command, engines, polish, hotwords; `config.json` is git-ignored) |
| `tools/pc_bridge/gui.py` | Desktop GUI: recognition command, polish, hotwords, tray background, flashing tab |
| `main/` | Device recording, BLE transport, display and settings |

## 4. Chinese recognition best practices

1. **Simplified output**: combine the `--prompt` simplified-Chinese hint with OpenCC `t2s` post-processing (`opencc-python-reimplemented`) as a double safeguard.
2. **Hotwords**: append the comma-separated glossary to the polish prompt, e.g. `烧录, 烧写, 固件, 蓝牙, ESP32, FoloPassport`. Measured to correct homophones (e.g. the Chinese term for flashing was corrected to the right word). Putting hotwords only in whisper `--prompt` was unreliable, so keep polish enabled.
3. **Polish fallback**: if the polish API times out or errors, fall back to the raw transcript so input is never blocked.
4. **Audio quality**: 16 kHz / 16-bit / mono PCM is sufficient; IMA ADPCM (~8 KB/s) works for real-time transport.
5. **Long text write-back**: device display buffers are small (about 1000 bytes and auto-pagination here); split long text across BLE MTUs and reassemble.

## 5. Model management

### 5.1 Download

HuggingFace repository `ggerganov/whisper.cpp`:

```text
https://huggingface.co/ggerganov/whisper.cpp/resolve/main/<model-file-name>
```

Common files: `ggml-small-q5_1.bin`, `ggml-base.bin`, `ggml-medium-q5_0.bin`, `ggml-large-v3-turbo-q5_0.bin`, `ggml-large-v3-turbo.bin`, `ggml-large-v3-q5_0.bin`. Place under `<WHISPER_ROOT>/models/` and record/verify SHA-256.

### 5.2 Switching and verification

- Switching: change the executable and `-m` path in `asr.command` (or the GUI Settings tab), then restart the client so an old window cannot overwrite the new command. If GPU is unavailable, fall back to the CPU command (`D:/whisper/bin/Release/whisper-cli.exe` + `ggml-small-q5_1.bin` + `-t 12 -bs 1 -bo 1 -nf`).
- CUDA build source: whisper.cpp Windows CUDA 12.4 prebuilt package `https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-win-cuda-12.4.0-x64.zip`; extract to `<WHISPER_ROOT>/cuda/Release/` (keep `whisper-cli.exe`, `ggml-cuda.dll`, `cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll` and the other DLLs together).
- Verification (CPU build):

```bat
cd /d <WHISPER_ROOT>
bin\Release\whisper-cli.exe -m models\ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f test_tts.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

- Verification (CUDA build; drop `-np` to see `ggml_cuda_init: found 1 CUDA devices` and `use gpu = 1` on stderr):

```bat
cuda\Release\whisper-cli.exe -m models\ggml-large-v3-turbo-q5_0.bin -l zh -nt -np -f test_tts.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

A healthy run exits with code 0 and prints clean Chinese text to stdout.

### 5.3 Cleanup and backup

- `recordings/` grows over time; delete old WAVs or empty `save_audio_dir`.
- Models can be re-downloaded; keep the recorded SHA-256 values.
- Keep source and license notices (whisper.cpp and OpenAI Whisper are MIT).

## 6. Python example

```python
import subprocess

def transcribe(wav_path: str, whisper_root: str = r"D:/whisper",
               exe: str = "cuda/Release/whisper-cli.exe",
               model: str = "ggml-large-v3-turbo-q5_0.bin", threads: int = 12) -> str:
    # CPU fallback: exe="bin/Release/whisper-cli.exe", model="ggml-small-q5_1.bin",
    # append "-t", str(threads), "-bs", "1", "-bo", "1", "-nf"
    cmd = [
        f"{whisper_root}/{exe}",
        "-m", f"{whisper_root}/models/{model}",
        "-l", "zh", "-nt", "-np",
        "-f", wav_path,
        "--prompt", "The following is Mandarin Chinese speech, transcribed in Simplified Chinese.",
    ]
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}  # hide console on Windows
    result = subprocess.run(cmd, capture_output=True, timeout=120, **kwargs)
    return result.stdout.decode("utf-8", errors="replace").strip()
```

## 7. Performance tests (reference)

Measured on the project development machine (24 logical CPU threads, RTX 5070 Ti 16 GB, whisper.cpp v1.9.2 Windows x64 prebuilt binaries) with a 6.36-second Chinese test clip. These are reference figures, not general guarantees:

| Configuration | Time | Output / notes |
| --- | --- | --- |
| CPU small-q5_1, `-t 4` (default) | about 2.57 s | occasionally traditional; post-processing converts to simplified |
| CPU small-q5_1, `-t 12 -bs 1 -bo 1 -nf` | about 1.23 s | simplified; CPU fallback profile |
| CPU large-v3-turbo-q5_0, `-t 4` (default) | about 12.33 s | simplified |
| CPU large-v3-turbo-q5_0, `-t 20 -bs 1 -bo 1 -nf` | about 5.00 s | simplified |
| **GPU (CUDA) small-q5_1** | **about 0.60 s** | warm cache |
| **GPU (CUDA) large-v3-turbo-q5_0 (default decoding)** | **about 0.76 s** | **current default configuration** |

A real ~3.4-second recording through the full pipeline: CPU (small) 1.19 s ASR + 0.49 s DeepSeek polish; CUDA (turbo) 0.75 s ASR + about 1.2 s polish.

GPU verification logs show `ggml_cuda_init: found 1 CUDA devices (Total VRAM: 16302 MiB)`, `Device 0: NVIDIA GeForce RTX 5070 Ti, compute capability 12.0`, `load_backend: loaded CUDA backend` and `use gpu = 1`. Note: CUDA 12.4 has no native cubin for the RTX 5070 Ti (Blackwell, sm_120), so the **first** load performs PTX JIT compilation (about 37 s here) and caches it in the driver; later runs take 0.6-0.8 s.

## 8. Known limitations and troubleshooting

- **Small models mishear rare proper nouns as homophones** (e.g. the Chinese term for firmware flashing came out as near-homophones). Use a larger model and glossary polish.
- `whisper-cli` only transcribes; polish and traditional-to-simplified conversion are handled by the application (`asr.py` / `polish.py`).
- **Long audio**: recognition time grows roughly linearly with length (small CPU about 0.2-0.4x real time); scale timeouts accordingly.

| Symptom | Cause and fix |
| --- | --- |
| `whisper-cli` crashes with exit code `3221226505` (`0xC0000409`) | Non-ASCII path; move to an ASCII-only path |
| ASR failure / "cannot connect" | Check `config.json` command and paths; restart the client after edits (an old window can overwrite newer settings on save) |
| Traditional Chinese output | Keep `asr.to_simplified=true` and the simplified-Chinese `--prompt` |
| Proper nouns always wrong | Add them to Settings hotwords and keep polish enabled, or use a larger model (slower on CPU) |
| Slow recognition | This machine defaults to CUDA GPU + turbo; on CPU fallback increase `-t`, keep `-bs 1 -bo 1 -nf`, and use small-q5_1 |
| Long recording fails | Timeout already scales with duration; very long audio is slow and device write-back has a length cap |
| CUDA build still runs on CPU | Check you launched `cuda/Release/whisper-cli.exe` with `ggml-cuda.dll` and cuBLAS/cuDART DLLs present and a supported driver; check logs for the GPU device and `use gpu = 1` |
| First CUDA run is very slow (30-40 s) | CUDA 12.4 needs PTX JIT compilation cached for this GPU; only the first run is slow, later runs take 0.6-0.8 s |
