# FoloPassport 语音输入与随身工牌运维手册

[English](README.OPERATIONS.md) | [简体中文](README.OPERATIONS_ZH.md) | [项目说明 README](README.md)

> 更新：2026-12-19 ｜ 适用：本机 Windows 10、仓库 `D:\AI-passport-build\ai-passport`、分支 `feature/badge-cardbox`
> 相关文档：语音识别模型与工具链见 [README.VOICE_MODELS_ZH.md](README.VOICE_MODELS_ZH.md)；本机 Whisper 目录速查见仓库外 `D:\AI-passport-build\WHISPER_LOCAL_AGENT_GUIDE.md`。

本文面向日常运维和现场排障：说明程序在哪里、怎么启停、怎么改配置、怎么构建/刷写固件、怎么看日志、出问题怎么查，以及怎么回滚。**首次部署或换机器**请按第 1、4、6 节逐项核对。

> ⚠️ 当前分支 `feature/badge-cardbox` 有并行开发线的大量未提交改动（随身工牌、热点网页、NFC 写卡内容等），部分功能仍在变化，尚未合并验收。运维操作前先看第 11 节“当前状态与注意事项”。

## 1. 一页速查

| 用途 | 位置 | 备注 |
| --- | --- | --- |
| 工作区 | `D:\AI-passport-build` | 原 `D:\自开发` 已不存在 |
| 项目仓库 | `D:\AI-passport-build\ai-passport` | 含固件与电脑端工具 |
| 语音客户端（exe，本轮打包） | `tools\pc_bridge\dist\FoloPassport-Voice.exe` | 单文件、无黑窗；配置 `config.json` 与日志 `gui.log` 同目录 |
| 语音客户端（源码） | `tools\pc_bridge\gui.py`；启动 `tools\pc_bridge\start_gui.bat` | 配置 `tools\pc_bridge\config.json` |
| 工牌+语音客户端（exe，并行分支） | `build\desktop-exe\FoloPassport-Badge.exe` | 配置从旁边 `config.example.json` 复制为 `config.json`；自检输出 `selfcheck.log` |
| 工牌+语音客户端（源码） | `tools\pc_badge\gui.py` | 配置 `tools\pc_badge\config.json`（含密钥，不入库） |
| 合并固件（最新构建） | `build\FoloToy-AI-Passport-full.bin` | **按分支/构建时间被覆盖，刷写前先核对 SHA-256** |
| 固件归档 | `build\firmware\<sha256>\`（含 full.bin、ELF、MAP、manifest.json） | 回滚与溯源用 |
| 语音输入版固件（旧归档） | `build\firmware\ad046d27c80963a3978c0e01774f8f3688b8b83f1961096709db70780082a7af\FoloToy-AI-Passport-full.bin` | 2,065,200 字节；不含徽章功能 |
| 识别工具与模型 | `D:\whisper\` | 必须在纯英文路径，勿移动/改名 |
| 录音留档 | `D:\whisper\recordings\` | 每次录音 WAV，按需清理 |
| 项目虚拟环境 | `.venv\` | 依赖已装：bleak、opencc、esptool、pyserial、pystray、pillow、pyinstaller |
| ESP-IDF 环境 | `D:\esp\esp-idf-v5.5.3` | 5.5.3；命令见第 6 节 |

## 2. 系统组成

```text
FoloPassport 设备（ESP32-C3，8 MB Flash）
  │  BLE GATT：FoloPassport-Mic（16 kHz/16-bit 单声道，IMA ADPCM 实时流）
  ▼
电脑客户端（FoloPassport-Voice.exe 或 FoloPassport-Badge.exe）
  ├─ 解码 ADPCM → 临时 WAV（同时可留档到 D:\whisper\recordings）
  ├─ 本地 whisper.cpp 识别（默认 CUDA + large-v3-turbo；可回退 CPU + small）
  ├─ OpenCC 繁转简 + 可选 DeepSeek/OpenAI 兼容接口润色（带热词纠错）
  ├─ 自动粘贴到当前窗口 + 把文本回传设备屏幕
  └─ 上键发送 = 模拟回车；长按下键撤销 = 模拟 Ctrl+Z
```

- 设备当前分支包含**随身工牌**（默认主界面）与**语音输入**子功能。工牌模式不广播 BLE；在功能页进入「语音输入」后才广播 `FoloPassport-Mic`，退出语音模式即停止 BLE。
- 工牌「热点模式」开启 Wi-Fi 热点 `FoloBadge`（密码 `73915284`，管理地址 `http://192.168.4.1`）；热点与语音不会同时启用。
- 语音客户端**不联网、不使用 Wi-Fi**；识别与润色按客户端配置在电脑侧完成。密钥只保存在本机配置文件。

## 3. 日常启停与操作

### 3.1 启动、后台与退出（电脑端）

- 双击 `tools\pc_bridge\dist\FoloPassport-Voice.exe`（或 `build\desktop-exe\FoloPassport-Badge.exe`）即可启动，不弹出黑色控制台窗口。
- **关闭窗口 = 隐藏到系统托盘**，程序继续运行，蓝牙监听与设备连接不断。托盘图标（蓝色麦克风）菜单：`显示主窗口`、`退出`；真正退出必须点托盘菜单的「退出」。
- 重复双击启动文件不会多开：已有后台实例时只把窗口唤回（单实例端口：语音客户端 `47653`，工牌客户端 `47654`，两者可同时运行）。
- 烧录进行中禁止关闭窗口或退出。
- 源码方式启动：
  ```bat
  cd /d D:\AI-passport-build\ai-passport
  tools\pc_bridge\start_gui.bat
  :: 或（使用虚拟环境）
  .venv\Scripts\python.exe tools\pc_bridge\gui.py
  ```
- 依赖重装（系统 Python 受 PEP 668 保护，不要直接 `pip install`）：
  ```bat
  .venv\Scripts\pip install -r tools\pc_bridge\requirements.txt
  ```

### 3.2 设备操作

| 场景 | 操作 | 行为 |
| --- | --- | --- |
| 工牌主界面 | 单击 OK | 打开功能页（语音输入 / 热点模式 / 设置） |
| 功能页 | 上/下键选择，OK 单击进入；长按 OK 返回 | — |
| 进入「语音输入」 | 功能页选择 | 开启 BLE 广播 `FoloPassport-Mic` |
| 语音输入 | 按住 OK 说话（≥ 0.5 秒），松开 | 自动上传；短于 0.5 秒不传输，屏幕提示“说话时间太短” |
| 语音输入 | 上键单击 / 长按 | 通知电脑按回车发送 / 断开电脑连接（断开后自动重新广播） |
| 语音输入 | 下键单击 / 双击 / 长按 | 清屏 / 长结果翻页 / 通知电脑撤销（Ctrl+Z） |
| 语音输入 | 双击 OK | 退出语音模式并停止 BLE，返回工牌主界面 |
| 设置 | 上/下键选择项，OK 切换值；长按 OK 返回 | 熄屏时间、屏幕亮度，立即生效并存 NVS |
| 任意界面 | 空闲达到熄屏时间 | 关背光；按任意键先唤醒（该次按键不触发动作） |

### 3.3 客户端页面

- **语音输入**：顶部「开始聆听 / 停止聆听」；状态卡显示连接、录音计时与阶段（识别中→润色中）；下方显示识别结果与历史（双击复制）。
- **设置**：识别引擎（OpenAI 兼容接口 / 本地命令）、设备名称、自动粘贴开关、文本润色（地址、Key、模型、提示词）与专业词/热词；「保存设置」写回配置文件；运行中保存会自动重连生效。
- **烧录固件**：选择串口（优先 `ESP32 USB`）与合并固件（默认镜像/选择…）→ 校验大小与 SHA-256 → 确认后从 `0x0` 写入并重启设备；输出实时写入日志页。
- **工牌卡片**（仅工牌客户端）：设备进入热点模式、电脑连上 `FoloBadge` 后，填写设备地址（默认 `http://192.168.4.1`）→「读取设备」在线读写卡片、切显示、改熄屏/亮度；也可离线编辑/导入导出 `badge_cards.json` 后整批同步。
- **日志**：运行日志；与 `gui.log` 文件内容同步。

## 4. 配置文件与密钥

**有两套配置，修改后记得对应关系，避免“改了不生效”：**

| 运行方式 | 配置文件 | 日志文件 |
| --- | --- | --- |
| `tools\pc_bridge` 源码 | `tools\pc_bridge\config.json` | `tools\pc_bridge\gui.log` |
| `tools\pc_bridge\dist\FoloPassport-Voice.exe` | `tools\pc_bridge\dist\config.json` | `tools\pc_bridge\dist\gui.log` |
| `tools\pc_badge` 源码 | `tools\pc_badge\config.json` | `tools\pc_badge\gui.log` |
| `build\desktop-exe\FoloPassport-Badge.exe` | 同目录 `config.json`（可从 `config.example.json` 复制） | 同目录 `gui.log` |

- 打包后的 exe 是**便携模式**：配置、日志、自检结果都读写 exe 所在目录。
- 设置页保存时会保留 `_说明` 等注释键；若在旧窗口打开期间用外部方式改了配置，再点保存可能被旧窗口覆盖——改配置后建议重启客户端。
- 常用字段：

| 字段 | 说明 |
| --- | --- |
| `device_name` | 设备广播名，默认 `FoloPassport-Mic`（与固件一致） |
| `service_uuid` | BLE 服务 UUID `5a1b0001-7c3e-4f2a-9b6d-1a2b3c4d5e6f` |
| `auto_paste` | 识别后自动粘贴到当前光标窗口 |
| `save_audio_dir` | 录音 WAV 留档目录（本机为 `D:/whisper/recordings`） |
| `hotwords` | 逗号分隔的专业词/热词，在润色阶段纠正同音错词 |
| `asr.engine` | `command`（本地 whisper-cli）或 `openai`（OpenAI 兼容 `/audio/transcriptions`） |
| `asr.command` | 本地命令模板，`{wav}` 为录音文件占位符（或字符串） |
| `asr.to_simplified` | 繁转简（OpenCC t2s，默认开启） |
| `asr.timeout_s` | 识别超时；长录音会自动按时长放宽 |
| `polish.enabled` / `base_url` / `model` / `prompt` | 识别后润色；失败时自动回退为识别原文 |
| `polish.api_key` | 润色接口密钥；留空读环境变量 `DEEPSEEK_API_KEY` 或 `VOICE_BRIDGE_POLISH_API_KEY` |

- **密钥管理**：`config.json` 含密钥，已被 `.gitignore` 忽略；`tools/pc_bridge/dist/`、`build/` 也被忽略。**不要把 `dist` 目录或 `config.json` 提交、打包分享或贴到聊天里**。ASR 的 `api_key` 留空时读环境变量 `VOICE_BRIDGE_API_KEY` / `OPENAI_API_KEY`。GUI 保存时会自动去掉误粘贴的 `api:` 前缀。
- 备份配置：复制 `config.json` 到安全位置即可（换机时连同 exe、`D:\whisper` 一起迁移）。

## 5. 语音识别工具链运维（`D:\whisper`）

默认配置（CUDA GPU，已实测正确定向到 RTX 5070 Ti）：

```text
D:/whisper/cuda/Release/whisper-cli.exe -m D:/whisper/models/ggml-large-v3-turbo-q5_0.bin
  -l zh -nt -np -f {wav}
  --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

CPU 回退命令（显存不足、CUDA 异常或需要更快响应时在设置页替换 `asr.command`）：

```text
D:/whisper/bin/Release/whisper-cli.exe -m D:/whisper/models/ggml-small-q5_1.bin
  -l zh -nt -np -t 12 -bs 1 -bo 1 -nf -f {wav}
  --prompt "The following is Mandarin Chinese speech, transcribed in Simplified Chinese."
```

- 模型文件：`ggml-small-q5_1.bin`（190 MB，CPU 约 1.2 秒 / 6.36 秒语音）；`ggml-large-v3-turbo-q5_0.bin`（574 MB，GPU 约 0.76 秒；CPU 约 12 秒）。
- 完整链路实测：识别约 0.7 秒 + 润色约 0.5～1.2 秒。
- **首次 CUDA 启动慢**（本机约 37 秒）是 CUDA 12.4 对 RTX 5070 Ti（Blackwell）做 PTX JIT 编译，之后有缓存，每次约 0.6～0.8 秒；换机器/清缓存后会再出现一次。
- 确认 GPU 是否生效：命令行运行一次 `whisper-cli.exe`，看输出是否含 `ggml_cuda_init: found 1 CUDA devices`、`loaded CUDA backend`、`use gpu = 1`。
- **路径必须是纯英文**：`whisper-cli.exe` 遇到中文路径会崩溃（退出码 `0xC0000409` / 3221226505）。临时 WAV 也不要放在含中文的父路径下。
- 模型下载、校验、切换与 Python 复用示例见 [README.VOICE_MODELS_ZH.md](README.VOICE_MODELS_ZH.md)。
- 录音留档 `D:\whisper\recordings\` 会持续增长，按需清理旧文件；排查识别质量时保留最近几条即可（日志会显示“收到录音 X 秒（丢帧 Y）”）。
- 热词与润色提示词在客户端「设置」页修改并保存；润色失败的日志行是“润色失败（Xs），使用原始识别结果”，此时仍会粘贴识别原文。

## 6. 固件构建、校验与烧录

### 6.1 本机构建环境

- ESP-IDF 5.5.3：`D:\esp\esp-idf-v5.5.3`；工具装在 `D:\tools`（`cc` 包装 zig cc、`python3` 指向 IDF Python 环境）。
- 本机静态检查/构建命令（Git Bash）：
  ```bash
  cd /d/AI-passport-build/ai-passport
  PATH=/d/tools:$PATH CC=/d/tools/cc PYTHONUTF8=1 bash tools/validate.sh --static
  PATH=/d/tools:$PATH CC=/d/tools/cc PYTHONUTF8=1 bash tools/validate.sh --firmware
  ```
- 说明：
  - `D:\tools\run_validate.sh` 里仍写着旧路径 `D:\自开发\ai-passport`，已失效；请用上面的新路径命令。
  - 项目路径已不含中文；之前为规避 `kconfgen`/ccache 中文路径问题加的 `PYTHONUTF8=1`、`IDF_CCACHE_ENABLE=0` 仍可保留，无害。
  - `--firmware` 每次完整编译，耗时较长；成功后会校验合并镜像并归档到 `build/firmware/<sha256>/`。
- 单独跑电脑端测试：`.venv\Scripts\python.exe tests\test_pc_bridge.py`（或 `tests\test_pc_badge.py`）。

### 6.2 产物与版本核对

- 合并镜像从 `0x0` 刷写，`0x8000` 处必须有分区表魔数 `0xAA 0x50`；客户端的「烧录固件」页在选择/默认镜像时会校验并显示大小与 SHA-256，非合并镜像（如 app-only）会被拒绝。
- 刷写前务必核对 SHA-256 与归档目录名一致：
  ```bash
  sha256sum build/FoloToy-AI-Passport-full.bin
  ls build/firmware/
  ```
- **镜像会互相覆盖**：`build\FoloToy-AI-Passport-full.bin` 是共享输出，切分支或并行构建都会覆盖它。已知版本：

| 大小（字节） | SHA-256 | 说明 |
| --- | --- | --- |
| 2,065,200 | `ad046d27c80963a3978c0e01774f8f3688b8b83f1961096709db70780082a7af` | 语音输入完整版（含设置页/熄屏/亮度/热词/分页等），已刷入过设备；**不含**工牌功能 |
| 2,604,816 | `ac943ead0e460270ac54e7cd99d309a9e897648d9e72fea7c21f91a6c975564a` | 当前分支（工牌 + 语音子功能）14:36 构建；之后源码仍在变动，**刷写前应重新构建并核对新哈希** |

### 6.3 烧录

- **推荐：客户端「烧录固件」页**
  1. 插好设备（数据线、开机），点「刷新端口」，选择带 `[ESP32 USB]` 的串口（如 `COM3`）。
  2. 确认镜像路径；如果 `build\FoloToy-AI-Passport-full.bin` 不是想刷的版本，点「选择…」手动选中归档中的 `FoloToy-AI-Passport-full.bin`。
  3. 核对大小与 SHA-256 → 「开始烧录」→ 确认覆盖 Flash 并重启 → 等待日志出现 `Hash of data verified` 和“烧录成功”。
  - 烧录前客户端会自动停止蓝牙监听；烧录中不要拔线、不要关窗口。
- **手动 esptool（与 GUI 等效）**：
  ```bat
  .venv\Scripts\python.exe -m esptool --chip esp32c3 --port COM3 ^
    --before default-reset --after hard-reset ^
    write-flash 0x0 build\FoloToy-AI-Passport-full.bin
  ```
  烧录会覆盖设备现有 Flash 内容（卡片、图片、NVS 设置等以实际镜像为准）并重启，操作前确认已备份需要的卡片内容。
- **烧录后验收**：① 串口监视器看到应用加载、BLE 广播；② 设备屏幕正常显示；③ 进入对应模式（语音/热点）后客户端能连接；④ 按住 OK 说一句话，确认识别、润色、粘贴、设备回传；⑤ 上键发送、长按下键撤销、下键清屏/双击翻页各测一次。

## 7. 日志、自检与健康检查

- **GUI 日志页**：显示最近约 800 行；同时写入 `gui.log`（exe/源码目录；超过 512 KB 时在下次写入前清空）。
- 关键日志行：`识别原文（Xs）: …`、`润色结果（Xs）: …`、`最终文本（Xs，已润色）: …`、`已识别并粘贴到当前窗口（…）`、`润色失败（Xs），使用原始识别结果: …`、`收到录音 X 秒（丢帧 Y）`、`设备消息: SEND/UNDO`。
- **打包自检**：
  ```bat
  :: 语音客户端
  tools\pc_bridge\dist\FoloPassport-Voice.exe --selftest
  :: 结果写入 exe 同目录 selftest.json；ok=true 表示依赖/路径/OpenCC/esptool 数据/进程内烧录均正常
  :: 工牌客户端
  build\desktop-exe\FoloPassport-Badge.exe --selfcheck
  :: 结果写入同目录 selfcheck.log，末行 RESULT: PASS
  ```
- **主机测试**：`tests\test_pc_bridge.py`（协议、ADPCM、ASR、润色、GUI、frozen 路径、进程内 esptool）、`tests\test_pc_badge.py`、`tests\test_font_coverage.py`。
- **日常健康检查清单**：设备电量与屏幕正常 → 语音模式广播可见 → 客户端「开始聆听」连接成功 → 识别耗时正常（GPU 约 0.7 秒，若突然变慢检查是否走了 CPU）→ 粘贴/发送/撤销可用 → 托盘常驻正常。

## 8. 故障排查

| 现象 | 可能原因 | 处理 |
| --- | --- | --- |
| 设备端提示“识别失败” | 电脑端 ASR 未配置/服务未启动/配置读错文件 | 看 GUI 日志中的具体错误；确认 `asr.engine` 与 `asr.command` 路径存在（`D:\whisper\...`）；确认编辑的是当前运行方式对应的 `config.json` |
| 识别时弹出黑窗 | 旧版客户端命令未隐藏子进程窗口 | 使用当前版本（`asr.py` 已设置 `CREATE_NO_WINDOW`），重启客户端 |
| 识别很慢 | 用了 CPU 模型/线程数低/GPU 未加载 | 确认配置指向 `D:/whisper/cuda/Release/whisper-cli.exe` 与 turbo 模型；运行一次 CLI 检查 GPU 日志；首次 CUDA 启动慢属正常 PTX JIT |
| 输出繁体 | 未加简体引导或 OpenCC 不可用 | 设置页确认 `asr.to_simplified` 开启；命令保留 `--prompt "...Simplified Chinese."`；运行 exe `--selftest` 看 `opencc_t2s` |
| 专有名词总是错（如“烧录→烧乌”） | 模型同音误识别，润色热词未覆盖 | 设置页「专业词/热词」加入正确写法并开启润色；可换更大模型（GPU 上的 turbo 已是默认） |
| 开头半秒被吞/丢字 | 短于 0.5 秒门槛；蓝牙/队列异常 | 先按住再说话、持续 ≥0.5 秒；看日志“收到录音 X 秒（丢帧 Y）”；听 `D:\whisper\recordings` 的 WAV 判断是采集还是传输问题 |
| 识别、粘贴完成但设备没显示全文 | 设备回传文本上限约 1000 字节（约 330 汉字） | 分页只对已回传内容生效；超长文本以电脑端为准 |
| 上键不发送 / 长按下键不撤销 | 目标窗口不支持回车 / Ctrl+Z，或焦点不在目标窗口 | 先把光标放到目标窗口；看日志是否收到 `设备消息: SEND/UNDO`；撤销只针对“刚粘贴、尚未发送”的文本 |
| 找不到设备、连不上 | 设备停留在工牌主界面（未进入语音输入，未广播 BLE）；蓝牙被占用；连接残留 | 在设备功能页进入「语音输入」；设备上长按上键断开后重连；点客户端「停止聆听」再「开始聆听」 |
| 关闭窗口后程序不见了 | 使用了旧版客户端 | 当前版本关闭即隐藏托盘；退出请用托盘菜单「退出」 |
| 双击启动没反应/重复窗口 | 已有后台实例（单实例） | 托盘右键「显示主窗口」；排查端口占用 47653/47654 |
| 保存设置后不生效 | 改的不是当前运行方式的配置；旧窗口覆盖了新配置 | 重启客户端；确认配置文件路径（第 4 节表）；重新保存 |
| 烧录失败 / 找不到串口 | 线不支持数据、端口被占用、未选对 COM、镜像不是合并镜像、esptool 依赖异常 | 重新插线并「刷新端口」；关闭占用串口的程序；确认选的是 `build\...\full.bin` 且通过校验；看日志页错误；重新打包 exe 后跑 `--selftest` / `--selfcheck` |
| 烧录时提示依赖未就绪 | 源码方式运行且缺少 esptool/pyserial；或 exe 未内置 | `.venv\Scripts\pip install -r tools\pc_bridge\requirements.txt` 或更新 exe |
| 启动报 `whisper-cli` 崩溃（0xC0000409） | 路径含中文/非 ASCII | 工具、模型、临时 WAV 全部使用纯英文路径（如 `D:\whisper`） |
| 中文变方块/乱码 | 字体未覆盖新文案 | 运行 `tests/test_font_coverage.py`；固件新增中文需更新字体覆盖 |
| 固件构建失败（找不到 cc / 旧路径） | 未设置 `CC`/`PATH`；`D:\tools\run_validate.sh` 旧路径 | 用第 6.1 节命令；勿直接运行旧的 `run_validate.sh` |
| 文档/配置里旧路径 `D:\自开发` | 工作区已迁移 | 新路径为 `D:\AI-passport-build` / `D:\AI-passport-build\ai-passport` |

## 9. 变更与发布流程（建议）

1. **改固件**：在分支开发 → `validate.sh --static` → `validate.sh --firmware` → 记录新镜像 SHA-256 与归档目录 → 烧录 → 真机验收 → 更新本手册“已知版本”表。
2. **改电脑端**：跑 `tests\test_pc_bridge.py` → `.venv\Scripts\python.exe tools\pc_bridge\build_exe.py` 重新打包 → 确认 `dist\config.json` 为所需配置 → 旧 exe 备份一份 → 启动验收并跑 `--selftest`。
3. **改配置或提示词**：先在 GUI 修改保存并实测（日志确认“已润色”），再同步到另一份 `config.json`（如源码/另一客户端也要用）；不要提交含密钥的 `config.json`。
4. **提交 Git 前**：`git status --short` 确认只包含本次改动；当前工作区可能有并行开发线的未提交文件，**不要混提交或清理别人的改动**。
5. **发布/交付记录**：写清固件哈希、exe 哈希、测试结果与未验证项。

## 10. 备份与回滚

- **配置回滚**：用备份的 `config.json` 覆盖 exe/源码目录下的同名文件后重启客户端。改坏前先复制一份。
- **固件回滚**：在客户端烧录页「选择…」选中 `build\firmware\<旧sha256>\FoloToy-AI-Passport-full.bin`（例如要回到不含工牌的语音输入版，选 `ad046d27…`），确认 SHA-256 后从 `0x0` 刷写。
- **模型回滚**：设置页把 `asr.command` 改回第 5 节的 CPU 命令（`bin/Release/whisper-cli.exe` + `ggml-small-q5_1.bin -t 12 -bs 1 -bo 1 -nf`），保存即可。
- **exe 回滚**：保留上一版 `FoloPassport-Voice.exe` 及对应 `config.json`；需要时整体放回 `dist` 目录启动。
- **不要删除** `D:\whisper`（工具、模型、录音）；删除后按 [README.VOICE_MODELS_ZH.md](README.VOICE_MODELS_ZH.md) 重新下载并校验。
- **迁移工作区/换机器**：按第 1 节路径清单迁移，核对 `config.json` 中的路径（`D:/whisper/...` 为绝对路径），并更新外部指南 `WHISPER_LOCAL_AGENT_GUIDE.md` 中的路径。

## 11. 当前状态与注意事项

- 分支 `feature/badge-cardbox` 正处于并行开发中：工牌卡片、热点网页、NFC 写卡内容等改动尚未提交，固件源码和 `build/desktop-exe/` 仍可能变化；当前 `build\FoloToy-AI-Passport-full.bin`（`ac943ead…`）可能落后于最新源码，刷写前先重新构建。
- 语音输入固件版归档 `ad046d27…` 仍在 `build\firmware\`，设备此前刷入的就是该版；当前分支合并镜像包含工牌功能，按键入口与退出语音模式方式有变化（见 3.2）。
- 两个电脑端客户端并存：`tools\pc_bridge`（语音）与 `tools\pc_badge`（工牌 + 语音），配置与日志彼此独立；以“谁会运行”为准维护对应配置。
- 未经过真机验收的内容以各次交付说明为准；固件、热点网页、NFC 写卡、BLE 语音往返等如未在真机逐项验证，不要当作已验收。
- 已知功能边界：短按 < 0.5 秒的录音不传输；设备回传文本约 1000 字节上限；长录音识别耗时随长度增长；撤销仅针对刚粘贴且尚未发送的文本；工牌热点与语音 BLE 互斥。
