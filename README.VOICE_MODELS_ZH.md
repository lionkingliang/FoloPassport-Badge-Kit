# 语音识别模型选型与 Whisper 工具链开发指南

[English](README.VOICE_MODELS.md) | [简体中文](README.VOICE_MODELS_ZH.md) | [项目说明 README](README.md) | [运维手册](README.OPERATIONS_ZH.md)

本文档是面向开发者的通用参考：说明如何按硬件和场景选择 Whisper 模型、如何用 `whisper.cpp` 完成本地语音识别、如何集成到应用（尤其是中文语音输入）、模型管理方式以及实测性能参考。本机当前的工具与模型部署位置见项目外说明 `D:\AI-passport-build\WHISPER_LOCAL_AGENT_GUIDE.md`。

## 1. 模型选型：什么情况用什么模型

### 1.1 按硬件选择

| 运行环境 | 推荐模型 | 说明 |
| --- | --- | --- |
| **CPU（通用场景）** | `small`（q5_1） | CPU 场景首选：中文可用、速度接近实时；本机 24 核 CPU 识别 6.36 秒语音约 1.2 秒 |
| CPU（性能很弱 / 要求实时） | `base` 或 `tiny` | 速度快、占用低，但中文准确率明显下降，只适合短指令或低要求 |
| CPU（离线批处理、精度优先） | `medium` 或 `large-v3-turbo`（q5_0） | 准确率更高但慢很多（turbo 在 CPU 上约为 small 的 4~10 倍耗时），适合非实时场景 |
| **GPU（CUDA / Metal / Vulkan，显存 ≥ 4 GB）** | `large-v3-turbo`（q5_0 或 f16） | GPU 综合首选：大模型精度 + turbo 架构速度，中文效果好，显存约 2 GB（q5_0） |
| GPU（显存充裕，追求最高精度） | `large-v3` | Whisper 最高精度，显存约 3~5 GB，速度慢于 turbo |
| GPU（显存紧张 / 多路并发） | `medium` 或 `small` | 显存不足 3 GB 或多路并发时使用 |

量化等级（影响体积、速度与精度）：

| 量化 | 特点 |
| --- | --- |
| `f16` | 精度基准，体积最大 |
| `q8_0` | 接近无损，体积约为 f16 的一半 |
| `q5_1` / `q5_0` | 体积小、精度损失较小，适合分发与 CPU 推理（推荐） |
| `q4_0` | 体积最小，精度损失较明显，仅建议资源极度受限时使用 |

模型体积参考（近似）：`tiny` 75 MB、`base` 142 MB、`small` f16 466 MB / q5_1 181 MiB、`medium` f16 约 1.5 GB、`large-v3-turbo` f16 约 1.5 GB / q5_0 547 MiB、`large-v3` f16 约 2.9 GB。

### 1.2 按场景选择

| 场景 | 推荐 | 说明 |
| --- | --- | --- |
| 中文语音输入 / 对话（CPU） | `small` q5_1 | 配合简体引导提示词 + OpenCC 繁转简 + 可选 LLM 热词润色（见第 4 节） |
| 中文语音输入 / 对话（GPU） | `large-v3-turbo` | 精度和延迟都优于 CPU 方案 |
| 低延迟实时字幕 | `base` / `small`（CPU）或 `large-v3-turbo`（GPU） | 配合贪心解码和关闭温度回退进一步提速 |
| 多语言 / 语言自动识别 | `medium` / `large-v3-turbo` | 用 `-l auto` |
| 离线批量转写 | `medium` / `large-v3-turbo` / `large-v3` | 放宽超时，可写 txt/srt/json |
| 专业术语 / 专有名词多 | 更大模型 + 热词润色 | Whisper 自带 `--prompt` 热词对同音错词不可靠，建议在识别后用术语表纠正（见第 4 节） |

## 2. 工具链与模型格式

- 推理工具：`whisper.cpp`（MIT 许可），提供 `whisper-cli`（命令行）、`whisper-server`（HTTP 服务）、`whisper.dll` 等；Windows 预编译包有 CPU 版与 CUDA / Vulkan 等 GPU 版本。
- 模型格式：GGML（`ggml-*.bin`），来源为 HuggingFace 仓库 `ggerganov/whisper.cpp`（模型源自 OpenAI Whisper，MIT 许可）。
- 部署约定：
  - 工具与模型放在仓库外（模型数百 MB，不适合入库），例如 `<WHISPER_ROOT>`；
  - **Windows 下路径必须为纯英文/ASCII**：`whisper-cli.exe` 遇到中文路径会直接崩溃（退出码 `0xC0000409` / `3221226505`）；
  - exe 与同目录 DLL 不要拆开放；模型文件统一放在 `models/` 下。

目录结构建议：

```text
<WHISPER_ROOT>/
  bin/Release/        # CPU 版 whisper-cli.exe、whisper-server.exe、whisper.dll、ggml*.dll
  cuda/Release/       # CUDA 版 whisper-cli.exe、ggml-cuda.dll、cuBLAS/cuDART DLL（本机已解压并验证）
  models/             # ggml-*.bin
  recordings/         # 可选：保存录音 WAV 便于排查
  test_tts.wav        # 可选：测试音频
```

## 3. 调用方式

### 3.1 命令行常用参数（whisper.cpp v1.9.x 实测可用）

| 参数 | 说明 |
| --- | --- |
| `-m <模型>` | GGML 模型文件路径（必填） |
| `-f <音频>` | 输入音频（wav / mp3 / flac / ogg 等） |
| `-l zh` | 指定语言（`auto` 自动检测） |
| `-nt` | 不输出时间戳（只要纯文本） |
| `-np` | 不打印日志，结果只写标准输出，便于程序解析 |
| `-t N` | 线程数（CPU 默认 4；建议按物理/逻辑核数设置，如 8~20） |
| `-bs 1 -bo 1 -nf` | 贪心解码 + 关闭温度回退，明显提速；中文场景还更常输出简体 |
| `--prompt "..."` | 初始提示词；中文场景可用英文提示词引导简体输出 |
| `-tr` | 翻译成英文 |
| `-otxt / -osrt / -oj` | 输出 txt / srt / json 文件 |

中文简体引导示例：

```text
whisper-cli.exe -m models/ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f input.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

本机当前默认（CUDA GPU + large-v3-turbo，GPU 下无需贪心加速参数，默认解码精度更好）：

```text
D:/whisper/cuda/Release/whisper-cli.exe -m D:/whisper/models/ggml-large-v3-turbo-q5_0.bin -l zh -nt -np -f {wav} --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

### 3.2 程序集成要点

1. **子进程调用**（最简单，见第 6 节代码）：用 `{wav}` 路径替换占位，读 stdout 作为文本；Windows 使用 `CREATE_NO_WINDOW` 隐藏控制台窗口；固定 `-np -nt` 避免日志混入。
2. **统一编码**：输出按 UTF-8 解码（可 `errors="replace"` 兜底）；避免依赖系统 ANSI 代码页。
3. **超时**：识别耗时随音频时长增长，超时应按 `max(基准超时, 音频时长 × 倍数 + 裕量)` 放宽，避免长录音误判超时。
4. **三级处理流水线**（推荐）：
   - ① Whisper 识别（本地/离线）；
   - ② 文本规整 + 繁转简（如 OpenCC `t2s`）；
   - ③ 可选 LLM 润色（OpenAI 兼容 `/chat/completions`），并在提示词中附带专业词/热词表纠正同音错别字。
5. **服务化**：`whisper-server` 可把模型起为 HTTP 服务（默认 `--host 127.0.0.1 --port 8080`，推理路径 `--inference-path /inference`，`--convert` 可配合 ffmpeg 转非 WAV 音频）。注意它**不是** OpenAI `/v1/audio/transcriptions` 兼容接口；需要 OpenAI 兼容时使用 faster-whisper、vLLM 等提供对应接口的服务，或在本项目 `asr.engine = openai` 中对接。
6. **多路并发**：CPU 上每个任务都会争抢线程，建议限制并发（1~2 路）；GPU 上注意显存与 batch 设置。

### 3.3 本项目集成位置

| 文件 | 作用 |
| --- | --- |
| `tools/pc_bridge/asr.py` | 识别引擎（本地命令 / OpenAI 兼容）、繁转简、自适应超时 |
| `tools/pc_bridge/polish.py` | DeepSeek/OpenAI 兼容润色、默认提示词、去引号处理 |
| `tools/pc_bridge/voice_bridge.py` | 主流程：BLE 收音频 → 识别 → 润色 → 剪贴板/粘贴 → 回传设备；热词拼接 |
| `tools/pc_bridge/config.json` / `config.example.json` | 运行配置 / 模板（识别命令、引擎、润色、热词；`config.json` 不入库） |
| `tools/pc_bridge/gui.py` | 电脑端 GUI：识别命令、润色、专业词/热词、托盘后台、烧录页 |
| `main/` | 设备端录音、BLE 传输、屏幕显示与设置 |

## 4. 中文识别最佳实践

1. **简体输出**：同时使用 `--prompt` 简体引导与后处理繁转简（OpenCC `t2s`，依赖 `opencc-python-reimplemented`），双保险。
2. **专业词/热词**：在润色阶段把逗号分隔的术语表加入提示词，例如 `烧录, 烧写, 固件, 蓝牙, ESP32, FoloPassport`。实测可将同音错词“烧乌”纠正为“烧录”；**仅把热词放进 whisper `--prompt` 对同音错词效果不稳定**，因此需要保持润色开启。
3. **润色失败回退**：润色接口超时或报错时回退为原始识别文本，不阻断输入。
4. **录音质量**：16 kHz / 16-bit / 单声道 PCM 即可；实时传输可用 IMA ADPCM（约 8 KB/s）压缩。
5. **长文本回传设备**：设备端显示缓冲有限（本项目约 1000 字节、自动分页），长文本需按 MTU 分片并拼接。

## 5. 模型管理

### 5.1 下载

HuggingFace 仓库 `ggerganov/whisper.cpp`，地址格式：

```text
https://huggingface.co/ggerganov/whisper.cpp/resolve/main/<模型文件名>
```

常用文件：`ggml-small-q5_1.bin`、`ggml-base.bin`、`ggml-medium-q5_0.bin`、`ggml-large-v3-turbo-q5_0.bin`、`ggml-large-v3-turbo.bin`、`ggml-large-v3-q5_0.bin`。下载到 `<WHISPER_ROOT>/models/`，记录并校验 SHA-256。

### 5.2 切换与验证

- 切换：修改 `config.json` 的 `asr.command`（或客户端设置页「识别命令」）中的可执行文件与 `-m` 路径；改配置后重启客户端，避免旧窗口保存时覆盖新命令。GPU 不可用时可回退到 CPU 命令（`D:/whisper/bin/Release/whisper-cli.exe` + `ggml-small-q5_1.bin` + `-t 12 -bs 1 -bo 1 -nf`）。
- GPU（CUDA）版来源：whisper.cpp 的 Windows CUDA 12.4 预编译包 `https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-win-cuda-12.4.0-x64.zip`，解压到 `<WHISPER_ROOT>/cuda/Release/`（需包含 `whisper-cli.exe`、`ggml-cuda.dll`、`cublas64_12.dll`、`cublasLt64_12.dll`、`cudart64_12.dll` 等 DLL，保持同目录）。
- 验证（CPU 版）：

```bat
cd /d <WHISPER_ROOT>
bin\Release\whisper-cli.exe -m models\ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f test_tts.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

- 验证（CUDA 版，去掉 `-np` 可在 stderr 看到 `ggml_cuda_init: found 1 CUDA devices` 与 `use gpu = 1`）：

```bat
cuda\Release\whisper-cli.exe -m models\ggml-large-v3-turbo-q5_0.bin -l zh -nt -np -f test_tts.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

正常退出码 0，标准输出为干净的中文句子。

### 5.3 清理与备份

- `recordings/` 随使用增长，可清理旧 WAV 或把 `save_audio_dir` 置空。
- 模型可从官方源重新下载，保留 SHA-256 校验值。
- 预编译包与模型均保留来源与许可说明（whisper.cpp / OpenAI Whisper 均为 MIT）。

## 6. Python 调用示例

```python
import subprocess

def transcribe(wav_path: str, whisper_root: str = r"D:/whisper",
               exe: str = "cuda/Release/whisper-cli.exe",
               model: str = "ggml-large-v3-turbo-q5_0.bin", threads: int = 12) -> str:
    # CPU 回退：exe="bin/Release/whisper-cli.exe", model="ggml-small-q5_1.bin"，
    # 并追加 "-t", str(threads), "-bs", "1", "-bo", "1", "-nf"
    cmd = [
        f"{whisper_root}/{exe}",
        "-m", f"{whisper_root}/models/{model}",
        "-l", "zh", "-nt", "-np",
        "-f", wav_path,
        "--prompt", "The following is Mandarin Chinese speech, transcribed in Simplified Chinese.",
    ]
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}  # Windows 隐藏黑窗
    result = subprocess.run(cmd, capture_output=True, timeout=120, **kwargs)
    return result.stdout.decode("utf-8", errors="replace").strip()
```

## 7. 性能测试（参考）

以下为本项目开发机（24 逻辑核 CPU、RTX 5070 Ti 16 GB、`whisper.cpp` v1.9.2 Windows x64 预编译版）的实测结果，仅作参考，不代表一般机器；输入为 6.36 秒中文测试语音：

| 配置 | 耗时 | 输出/说明 |
| --- | --- | --- |
| CPU small-q5_1，`-t 4`（默认） | 约 2.57 秒 | 偶带繁体，可后处理转简体 |
| CPU small-q5_1，`-t 12 -bs 1 -bo 1 -nf` | 约 1.23 秒 | 简体，CPU 备用配置 |
| CPU large-v3-turbo-q5_0，`-t 4`（默认） | 约 12.33 秒 | 简体 |
| CPU large-v3-turbo-q5_0，`-t 20 -bs 1 -bo 1 -nf` | 约 5.00 秒 | 简体 |
| **GPU（CUDA）small-q5_1** | **约 0.60 秒** | 热缓存后每次 |
| **GPU（CUDA）large-v3-turbo-q5_0（默认解码）** | **约 0.76 秒** | **当前默认配置** |

真实录音（约 3.4 秒）完整链路：CPU（small）识别 1.19 秒 + DeepSeek 润色 0.49 秒；CUDA（turbo）识别 0.75 秒 + 润色约 1.2 秒。

GPU 验证日志显示 `ggml_cuda_init: found 1 CUDA devices (Total VRAM: 16302 MiB)`、`Device 0: NVIDIA GeForce RTX 5070 Ti, compute capability 12.0`、`load_backend: loaded CUDA backend`、`use gpu = 1`。注意：CUDA 12.4 对 RTX 5070 Ti（Blackwell, sm_120）没有原生 cubin，**首次**加载会做 PTX JIT 编译（本机首次约 37 秒）并缓存到驱动，之后每次约 0.6~0.8 秒。

## 8. 已知局限与排查

- **小模型对生僻专有名词容易听成同音词**（如“烧录”识别成“烧乌/烧鹿/烧炉”）；用更大模型 + 热词润色纠正。
- `whisper-cli` 只负责语音转文字，不做润色、不做繁转简；这些由应用层（`asr.py` / `polish.py`）完成。
- **长音频**：识别耗时近似随长度线性增长（small CPU 约 0.2~0.4 倍实时）；超时需按时长放宽。

| 现象 | 原因与处理 |
| --- | --- |
| `whisper-cli` 崩溃，退出码 `3221226505`（`0xC0000409`） | 路径含中文或非 ASCII；移到纯英文路径 |
| 识别失败 / “无法连接” | 检查 `config.json` 的命令与路径；改配置后重启客户端（旧窗口保存会覆盖新命令） |
| 输出繁体 | 保持 `asr.to_simplified=true` 并加 `--prompt` 简体引导 |
| 专有名词总是识别错 | 在设置页「专业词/热词」补充并保持润色开启，或换更大模型（CPU 更慢） |
| 识别很慢 | 本机默认已用 CUDA GPU + turbo；若回退到 CPU，调大 `-t`，保留 `-bs 1 -bo 1 -nf` 并用 small-q5_1 |
| 长录音识别失败 | 已按时长自动放宽超时；极长音频耗时较长，设备端回传显示有长度上限 |
| 启动 CUDA 版仍走 CPU | 检查是否选了 `cuda/Release/whisper-cli.exe`、`ggml-cuda.dll` 与 cuBLAS/cuDART DLL 是否齐全、驱动是否满足；查看日志是否显示 GPU 设备与 `use gpu = 1` |
| 首次 CUDA 运行很慢（约 30~40 秒） | CUDA 12.4 对该显卡需 PTX JIT 编译并缓存，只发生在首次；之后每次约 0.6~0.8 秒 |
