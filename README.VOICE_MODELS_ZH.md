# 语音识别模型与 Whisper 工具链说明

[English](README.VOICE_MODELS.md) | [简体中文](README.VOICE_MODELS_ZH.md) | [项目说明 README](README.md)

本文档说明本机语音识别所使用的模型、工具位置、管理方法与复用方式，供本项目和其它项目参考。

## 1. 总体位置

所有识别工具与模型都放在 **`D:\whisper`**（不在本仓库目录内），原因：

- 模型文件较大（数百 MB），不适合放进 Git 仓库；
- `whisper-cli.exe` 在 Windows 下不兼容含中文的路径（例如放在 `D:\自开发\...` 时进程会直接崩溃，退出码 `0xC0000409`），因此工具和模型必须放在纯英文路径下。

| 路径 | 内容 |
| --- | --- |
| `D:\whisper\bin\Release\` | whisper.cpp **v1.9.2** Windows x64 **CPU** 预编译版：`whisper-cli.exe`、`whisper-server.exe`、`whisper.dll`、`ggml*.dll`、各种 `ggml-cpu-*.dll`（按 CPU 指令集自动选择）等 |
| `D:\whisper\models\` | GGML 格式模型文件（见下表） |
| `D:\whisper\recordings\` | 客户端开启 `save_audio_dir` 后保存的录音 WAV（16 kHz / 16-bit / 单声道），用于排查与复盘 |
| `D:\whisper\cuda\` | 可选 CUDA 加速包下载位置（当前**下载中，尚未安装/验证**，详见第 6 节） |
| `D:\whisper\test_tts.wav` | 6.36 秒中文测试语音，用于验证模型是否可用 |

## 2. 已有模型

| 模型文件 | 大小 | 量化 | SHA-256 | 角色 |
| --- | --- | --- | --- | --- |
| `ggml-small-q5_1.bin` | 190,085,487 字节（约 181 MiB） | Q5_1 | `ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb` | **当前默认**：速度快、资源占用低；中文场景配合简体提示词 + 繁转简 + DeepSeek 润色使用 |
| `ggml-large-v3-turbo-q5_0.bin` | 574,041,195 字节（约 547 MiB） | Q5_0 | `394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2` | 精度更高、CPU 上明显更慢；需要更高识别质量时切换使用 |

本机 CPU（24 逻辑核）实测参考，输入为 6.36 秒测试语音：

| 配置 | 耗时 | 输出（均为简体或可繁转简修正） |
| --- | --- | --- |
| small-q5_1，`-t 4`（默认） | 约 2.57 秒 | 输出偶带繁体，靠后处理转为简体 |
| small-q5_1，`-t 12 -bs 1 -bo 1 -nf` | **约 1.23 秒** | 简体，当前默认配置 |
| large-v3-turbo-q5_0，`-t 4`（默认） | 约 12.33 秒 | 简体 |
| large-v3-turbo-q5_0，`-t 20 -bs 1 -bo 1 -nf` | 约 5.00 秒 | 简体 |

真实录音（约 3.4 秒）走完整链路实测：识别 1.19 秒 + DeepSeek 润色 0.49 秒。

已知局限：

- 小模型对**生僻专有名词/专业术语**容易听成同音词（例如“烧录”曾识别成“烧乌/烧鹿/烧炉”），即使用 whisper 的 `--prompt` 加入热词也不稳定；本项目通过「热词表 + 润色提示词」在 DeepSeek 润色阶段纠正（见第 4 节）。
- `whisper-cli` 本身只负责语音转文字，不做润色、不做繁转简；这些由电脑端 `asr.py` / `polish.py` 完成。

## 3. 本项目如何调用

配置文件：`tools/pc_bridge/config.json`（本地文件，已加入 `.gitignore`，含 API Key 不入库；模板见 `tools/pc_bridge/config.example.json`），也可在客户端「设置」页的「识别引擎 → 本地命令」修改。

当前 `config.json` 中的识别命令（`asr.engine = command`）：

```text
D:/whisper/bin/Release/whisper-cli.exe -m D:/whisper/models/ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f {wav} --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

处理流程（`tools/pc_bridge/voice_bridge.py` + `asr.py` + `polish.py`）：

1. 设备经 BLE 上传 ADPCM 音频，电脑端解码为 WAV（16 kHz/16-bit/单声道），写入临时文件；
2. 用上述命令执行识别：`{wav}` 被替换为临时 WAV 路径，取标准输出作为识别文本；Windows 下子进程使用 `CREATE_NO_WINDOW` 隐藏控制台窗口；
3. `asr.py` 做空白规整，并按 `asr.to_simplified`（默认 `true`）用 OpenCC `t2s` 把繁体统一转成简体；
4. 若 `polish.enabled=true`，调用 DeepSeek/OpenAI 兼容的 `/chat/completions` 润色（默认 `https://api.deepseek.com/v1`、`deepseek-chat`）；顶层 `hotwords`（逗号分隔的专业词）会追加为润色术语表，纠正读音相近的错词；
5. 结果写入剪贴板并自动粘贴到当前窗口，同时分片回传给设备屏幕显示（设备端最多保存约 1000 字节、自动分页）。

超时：`asr.timeout_s` 为基准值（默认 120 秒）；`asr.py` 会读取 WAV 时长并取 `max(timeout_s, 时长×4 + 30 秒)`，避免长录音被误判超时。

## 4. 常用参数与热词

`whisper-cli.exe` 常用参数（v1.9.2 实测可用）：

| 参数 | 说明 |
| --- | --- |
| `-m <模型>` | 模型 GGML 文件路径 |
| `-f <音频>` | 输入音频（支持 wav / mp3 / flac / ogg 等） |
| `-l zh` | 指定语言为中文（`auto` 为自动检测） |
| `-nt` | 不输出时间戳（只要纯文本） |
| `-np` | 不打印日志，结果只写标准输出（便于程序解析） |
| `-t N` | 线程数（CPU 默认 4；本机可用 12~20） |
| `-bs 1 -bo 1 -nf` | 贪心解码 + 关闭温度回退，明显提速；本机实测还更常输出简体 |
| `--prompt "..."` | 初始提示词；当前用英文提示词引导输出简体中文 |
| `-tr` | 翻译成英文 |
| `-otxt / -osrt / -oj` | 输出 txt / srt / json 文件 |

专业词/热词用法：在客户端「设置 → 文本润色 → 专业词/热词」填写逗号分隔的词（当前 `config.json` 预填 `烧录, 烧写, 固件, 蓝牙, ESP32, FoloPassport`）。它通过润色提示词生效——实测把“烧乌”纠正为“烧录”；**仅把热词放进 whisper `--prompt` 对这类同音错词效果不稳定**，所以需要保持润色开启。

## 5. 模型管理

### 5.1 切换模型

编辑 `tools/pc_bridge/config.json` 的 `asr.command` 或客户端设置页「识别命令」中的 `-m` 路径，并在 GUI 点「保存设置」或重启客户端。例如改用 turbo 模型并把线程调高：

```text
D:/whisper/bin/Release/whisper-cli.exe -m D:/whisper/models/ggml-large-v3-turbo-q5_0.bin -l zh -nt -np -t 20 -bs 1 -bo 1 -nf -f {wav} --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

### 5.2 下载新模型

官方模型来源：HuggingFace 仓库 `ggerganov/whisper.cpp`，文件下载地址格式：

```text
https://huggingface.co/ggerganov/whisper.cpp/resolve/main/<模型文件名>
```

常用文件名：`ggml-small-q5_1.bin`、`ggml-large-v3-turbo-q5_0.bin`、`ggml-base.bin`、`ggml-medium-q5_0.bin`、`ggml-large-v3-turbo.bin` 等。下载后放到 `D:\whisper\models\`，建议用 `sha256sum` 记录并校验；路径必须保持纯英文。

### 5.3 验证模型是否可用

```bat
cd /d D:\whisper
bin\Release\whisper-cli.exe -m models\ggml-small-q5_1.bin -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f test_tts.wav --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

正常输出类似：`你好,这是一段语音输入测试。今天天气怎么样?`，退出码 0。

### 5.4 HTTP 服务模式（可选）

`D:\whisper\bin\Release\whisper-server.exe` 可把同一模型起为 HTTP 服务供其它项目调用（默认 `--host 127.0.0.1 --port 8080`，推理路径 `--inference-path /inference`，可用 `--convert` 配合 ffmpeg 转换非 WAV 音频）。它**不是** OpenAI `/v1/audio/transcriptions` 兼容接口；若需要 OpenAI 兼容，需使用本项目 `asr.engine=openai` 配合 whisper.cpp server / faster-whisper / vLLM 等提供相应接口的服务（现有 `asr.py` 支持）。

### 5.5 清理与备份

- `D:\whisper\recordings\` 会随使用增长，可按需删除旧 WAV；不需要时把 `config.json` 的 `save_audio_dir` 置空。
- 模型文件可从官方源重新下载（记录上面的 SHA-256 以便校验）。
- `D:\whisper\bin\Release\` 中的 DLL 必须与 exe 保持在同一目录，勿单独移动 exe。

## 6. GPU（CUDA）加速状态

- 本机 GPU：NVIDIA GeForce RTX 5070 Ti（16 GB 显存），驱动 595.79（支持 CUDA 13.2）。
- 当前使用的是 **CPU 版** whisper.cpp，所以任务管理器里 GPU 不会加载模型，这是正常现象。
- 已开始下载 whisper.cpp 的 Windows CUDA 12.4 预编译包（约 735 MB）：`https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-win-cuda-12.4.0-x64.zip`，保存到 `D:\whisper\cuda\whisper-bin-win-cuda-12.4.0-x64.zip`。
- **状态：下载中 / 尚未解压和验证**。计划解压后用 CUDA 版 `whisper-cli.exe` 实测速度与显存占用（当前显存已用约 13.2/16.3 GB），验证通过后再把配置命令切到 CUDA 版并考虑换回 large-v3-turbo 模型；若显存不足或运行异常则保留 CPU 方案。

## 7. 其它项目复用建议

1. 直接复用 `D:\whisper` 整个目录（或自行拷贝到纯英文路径，确保 exe 与 DLL、模型齐全）。
2. 在 Python 中调用（参考 `tools/pc_bridge/asr.py`）：

   ```python
   import subprocess
   cmd = [
       r"D:/whisper/bin/Release/whisper-cli.exe",
       "-m", r"D:/whisper/models/ggml-small-q5_1.bin",
       "-l", "zh", "-nt", "-np", "-t", "12", "-bs", "1", "-bo", "1", "-nf",
       "-f", wav_path,
       "--prompt", "The following is Mandarin Chinese speech, transcribed in Simplified Chinese.",
   ]
   kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}  # Windows 隐藏黑窗
   out = subprocess.run(cmd, capture_output=True, timeout=120, **kwargs).stdout
   text = out.decode("utf-8", errors="replace").strip()
   ```

3. 若用于长期运行，建议区分：whisper 识别（本地/离线）→ 文本规整/繁转简（OpenCC）→ 可选 LLM 润色（专业词表纠正）三级处理，并把模型路径、线程数、超时做成配置。
4. 注意事项：
   - 路径不要含中文或非 ASCII 字符（crash 退出码 `0xC0000409`）；
   - 取 stdout 文本即可，stderr 是日志；加 `-np -nt` 避免日志混入；
   - 长音频识别耗时近似随长度线性增长（small CPU 约 0.2~0.4 倍实时），超时请按时长放宽；
   - 模型来自 OpenAI Whisper（MIT 许可），whisper.cpp 为 MIT 许可；下载与再分发请保留来源与许可说明。

## 8. 相关文件索引

| 文件 | 作用 |
| --- | --- |
| `tools/pc_bridge/asr.py` | 识别引擎（command / OpenAI 兼容）、繁转简、超时计算 |
| `tools/pc_bridge/polish.py` | DeepSeek/OpenAI 兼容润色、默认提示词、去引号处理 |
| `tools/pc_bridge/voice_bridge.py` | 主流程：BLE 收音频 → 识别 → 润色 → 剪贴板/粘贴 → 回传设备；热词拼接 |
| `tools/pc_bridge/config.json` / `config.example.json` | 运行配置 / 模板（命令行、引擎、润色、热词等） |
| `tools/pc_bridge/gui.py` | 电脑端 GUI：识别命令、润色、专业词/热词、托盘后台、烧录页 |
| `main/`（本仓库固件） | 设备端录音、BLE 传输、屏幕显示与设置 |

## 9. 已知问题与排查

| 现象 | 原因与处理 |
| --- | --- |
| `whisper-cli` 崩溃，退出码 `3221226505`（`0xC0000409`） | 路径含中文或非 ASCII；把 exe/模型移到 `D:\whisper` 这类纯英文路径 |
| 识别失败“无法连接” | 检查 `config.json` 是否保存、命令路径是否正确；旧 GUI 保存会覆盖新命令，改配置后重启客户端 |
| 输出繁体 | 保持 `asr.to_simplified=true`（需 `opencc-python-reimplemented`）并使用 `--prompt` 简体引导 |
| 专有名词总是识别错 | 在设置页「专业词/热词」补充词语并保持润色开启；或换用 `ggml-large-v3-turbo-q5_0.bin`（CPU 更慢） |
| 识别很慢 | 调大 `-t`（CPU 12~20），保留 `-bs 1 -bo 1 -nf`，或等待 CUDA 版验证启用 GPU |
| 长录音识别失败 | `asr.py` 已按时长自动放宽超时；极长音频（>数分钟）耗时较长，设备端回传显示有长度上限（约 330 汉字） |
