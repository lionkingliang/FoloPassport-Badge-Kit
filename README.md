# FoloPassport-Badge-Kit（FoloPassport 随身工牌）

[使用说明（中文）](docs/badge/user-guide.zh_CN.md) | [User Guide (English)](docs/badge/user-guide.md) · [项目架构（中文）](docs/badge/architecture.zh_CN.md) | [Architecture (English)](docs/badge/architecture.md) · [故障排查（中文）](docs/badge/troubleshooting.zh_CN.md) | [Troubleshooting (English)](docs/badge/troubleshooting.md)
[维护与构建手册（中文）](README.MAINTENANCE_ZH.md) | [Maintenance & Build Guide (English)](README.MAINTENANCE.md) · [运维手册（中文）](README.OPERATIONS_ZH.md) | [Operations Guide (English)](README.OPERATIONS.md)
[语音识别模型与工具链（中文）](README.VOICE_MODELS_ZH.md) | [Voice Recognition Models Guide (English)](README.VOICE_MODELS.md)

FoloPassport-Badge-Kit（FoloPassport 随身工牌）是基于 [FoloToy AI Passport](https://gitee.com/FoloToy/ai-passport)（ESP32-C3 / 8 MB Flash / 无 PSRAM / 240×320 屏幕 / 三个按键，背面 NTAG213 被动 NFC 标签）的衍生应用。它把设备做成一块可随时查看、可离线使用的电子工牌：开机默认显示卡片盒，支持个人名片、联系方式、网址、电话、Wi-Fi、文本与图片卡片；同时保留原有的 BLE 语音输入伴侣，并增加语音识别、润色与翻译能力。电脑端配套 Windows 客户端（蓝牙/热点同步、语音识别控制、模型管理、固件烧录），手机端通过设备热点网页编辑。

> 本仓库名为 `FoloPassport-Badge-Kit`，上游仓库为 Gitee `FoloToy/ai-passport`（MIT）。本仓库保留上游提交历史，并在其上包含随身工牌相关改动。

## 主要功能

- **工牌卡片盒（开机默认界面）**：设备内部保存多张卡片（最多 12 张），断网时也能用上/下键随时切换查看。卡片类型包括个人名片（大头照 + 姓名/部门/岗位）、联系方式（最多 6 个自定义字段）、网址、电话、Wi-Fi、文本、图片（176×176 彩色），每种卡片独立排版。默认 4 张卡片：个人名片、联系方式、家中 WiFi、备注；旧版默认卡片在首次启动新固件时自动迁移。
- **图片与头像**：在手机热点网页或电脑客户端选择图片后，可拖动调整位置、滑块缩放裁剪为 176×176 彩色 RGB565；个人名片大头照裁剪为 96×128 RGB565。确认裁剪时会按设备屏幕背景渐变把圆角“烘”进图片像素，设备无需圆角裁剪图层；图片保存在 Flash 专用 `images` 分区（32 个 64KB 槽位），设备用只读内存映射交给 LVGL 显示，不占 RAM 缓冲。
- **手机网页编辑（热点模式）**：进入「热点模式」后设备开启 Wi-Fi 热点 `FoloBadge`（密码 `73915284`，管理地址 `http://192.168.4.1`），手机浏览器即可新增/编辑/删除卡片、上传图片与头像、切换当前卡片、修改熄屏时间、屏幕亮度以及日期/时间/农历显示，并生成 NFC 写卡内容。网页为离线内嵌资源（gzip 约 9.7 KB 常驻 Flash）。
- **日期时间显示**：工牌左上角可显示日期（`年.月.日`）、时间（24 小时或 12 小时制）与农历年月，三项可分别开关。设备无电池 RTC，需由手机网页或电脑客户端校时；未校时显示占位符（`----.--.--` / `--:--:--` / `农历----年--月`）。
- **蓝牙同步（无需热点）**：工牌主界面常驻 BLE 广播 `FoloPassport-Mic`；电脑客户端用「蓝牙（无需热点）」读取/同步文字卡片、设置与时间，连接建立时自动校时；图片/大头照上传与预览仍需热点模式。客户端会记住绑定设备的蓝牙地址，多台同名设备时弹窗选择。进入热点模式时 BLE 暂停，退出后恢复。
- **NFC 写卡**：设备背面是 NTAG213 被动标签（用户可写区约 144 字节，NDEF 可用约 137 字节，与主控无连接）。手机网页/客户端按当前卡片生成 vCard / URL / `tel:` / `WIFI:` / 文本内容，并给出 NDEF 字节估算与超容量提示（图片卡片不支持）。用手机 NFC 写卡工具写入背面标签后，任何手机轻碰设备背面即可读取当前这张卡片。标签一次写入当前选中的一张卡片，换卡后需重新写入。
- **语音输入子功能**：功能页选择「语音输入」后复用同一 BLE 广播（进入语音模式时设备会断开仍连接着的工牌同步连接并重新广播，等待电脑语音监听连入；若已是语音端连接则复用）。按住 OK 说话（0.5 秒门槛）、松开自动上传 ADPCM 音频；上键发送（模拟回车）、长按断开；下键清屏、双击翻页、长按撤销；双击上键切换翻译/转写模式；双击 OK 退出语音模式。
- **语音识别、润色与翻译（电脑端）**：支持本地 whisper.cpp 命令行与常驻 `whisper-server`（动态 `audio_ctx`、空闲超时退出、自动回退命令行）、OpenAI 兼容云端接口；可选 DeepSeek 润色与热词；翻译模式仅输出译文（AI 翻译中文⇄英文双向自动；Whisper 离线翻译仅译成英文，turbo 模型会自动切换到 small 等非 turbo 模型或在不可用时回退 AI 翻译）。
- **模型与加速组件管理**：客户端设置页可自动检测本地识别工具、测试识别，按需下载预置模型（Small Q5_1 / Large v3 Turbo Q5_0，Hugging Face 官方与 hf-mirror 双源，断点续传，SHA-256 校验），复用/导入本地已有模型，按需下载安装 whisper.cpp 官方 CUDA 12.4 加速组件。
- **设置**：可设置熄屏时间（15 秒～永不）与屏幕亮度（10%～100%，10% 一档），保存到 NVS；日期/时间/农历显示选项由手机网页与电脑客户端设置。

## 硬件与运行条件

| 项目 | 要求 |
| --- | --- |
| 设备主控 | ESP32-C3，8 MB Flash，无 PSRAM（ESP32-C3 标准模组） |
| 屏幕 | 240×320，LVGL 8.x |
| 音频 | ES8311 codec（麦克风录音，16 kHz / 16 bit / 单声道） |
| 按键 | OK / 上 / 下 三键（GPIO0 单 ADC 分压） |
| NFC | 背面 NTAG213 被动标签（与主控无连接，由手机写入/读取） |
| 电脑 | Windows 10/11（客户端为 Windows 桌面程序；固件构建可在 Linux/macOS） |
| 蓝牙 | 电脑需具备 BLE（蓝牙 4.0+）；没有无线网卡的台式机建议用蓝牙同步 |
| USB | 数据线（烧录/串口日志） |

## 仓库目录结构

```text
ai-passport/
├─ main/                 固件应用层
│  ├─ main.c             启动、模式状态机、按键分发、任务
│  ├─ badge_model.*      卡片数据模型、屏幕文本、NFC 写卡、表单/JSON 纯逻辑
│  ├─ badge_store.*      卡片与选中项 NVS 存储及旧格式迁移
│  ├─ image_store.*      图片/头像槽位（images 分区、mmap 缓存）
│  ├─ app_ui.*           LVGL 界面（工牌/功能页/热点/语音/设置）
│  ├─ web_hotspot.*      热点模式下的 HTTP 服务器与手机网页
│  ├─ badge_web_assets.c 内嵌手机网页资源（由 assets/web/badge_editor.html 生成）
│  ├─ badge_sync.*       蓝牙同步服务（复用 /api/* 语义）
│  ├─ badge_sync_proto.* @Q/@A/@Z 分片帧编解码
│  ├─ ble_bridge.*       NimBLE 外设（服务/控制特征/音频通知特征）
│  ├─ voice_capture.*    I2S 录音、ADPCM 编码与发送
│  └─ app_logic.*        语音输入状态机、控制指令解析
├─ components/bsp/       板级支持包（显示、音频、按键、电量、LVGL）
├─ assets/
│  ├─ web/badge_editor.html  手机网页源码
│  ├─ fonts/             中文字库（Noto Sans SC 及生成的 LVGL 字库）
│  └─ images/            界面与文档图片
├─ tools/
│  ├─ pc_badge/          工牌 + 语音桌面客户端（推荐，Python/PyInstaller）
│  ├─ pc_bridge/         旧纯语音客户端（保留，不混用工牌固件）
│  ├─ validate.sh        仓库检查 + 主机测试 + 固件构建入口
│  ├─ check_repo.py      仓库一致性检查（文档、链接、敏感内容等）
│  ├─ gen_badge_web.py   重新生成 main/badge_web_assets.c
│  ├─ gen_cjk_font.py    生成 LVGL 中文字库
│  ├─ make_asr_installer.py  构建识别引擎安装器（Inno Setup 6）
│  ├─ archive_firmware.py / verify_firmware.py  固件归档与校验
├─ tests/                主机测试（C 与 Python）
├─ docs/                 上游 AI Passport 文档 + badge/ 本项目文档
├─ skills/               上游 AI 开发技能
├─ partitions.csv        分区表：NVS / phy_init / factory(0x10000, 约 4 MB) / images(0x400000, 2 MB)
├─ sdkconfig.defaults    默认配置（BLE MTU、NimBLE、LVGL 等）
├─ dependencies.lock     ESP-IDF 组件依赖锁定
└─ build/                本地构建输出（未纳入 git，包含固件、exe、日志）
```

## 依赖环境

### 固件

- **ESP-IDF 5.5.3**（`idf.py`），以及 Python 3.11+（ESP-IDF 自带环境即可）。
- Windows 下用 ESP-IDF 提供的 `export.bat` 激活环境；Git Bash 中如遇 `Windows CMD only` 提示，请使用 `cmd` 或按 ESP-IDF 文档激活。
- 首次构建会按 `dependencies.lock` 自动恢复 `managed_components/`（该目录不入库）；需联网下载组件。
- 可选：`riscv32-esp-elf-gcc`（随 ESP-IDF 提供）。

### 桌面客户端

- Windows 10/11，Python 3.11+（安装时需包含 tkinter）。
- 安装依赖：`.venv\Scripts\pip install -r tools/pc_badge/requirements.txt`（`bleak`、`opencc-python-reimplemented`、`esptool`、`pyserial`、`pystray`、`pillow`）。
- 打包单文件 exe（可选）：额外安装 `PyInstaller`。
- 构建 ASR 安装器（可选）：安装 [Inno Setup 6](https://jrsoftware.org/isinfo.php)（提供 `ISCC.exe`）。
- 可选：Node.js（仅用于 `node --check` 检查手机网页 JS）。

### 语音识别工具与模型

二者**不随仓库提供**，请任选一种方式获取：

1. **识别引擎安装器（推荐）**：运行 `FoloPassport-ASR-Setup-<版本>.exe`，安装 CPU 版 `whisper-cli.exe` / `whisper-server.exe` 与 DLL 到 `%LOCALAPPDATA%\FoloPassport\ASR`，并写入用户环境变量 `WHISPER_DIR`。
2. **使用已有的 whisper.cpp 目录**（例如 `D:\whisper`，须为纯英文路径，包含 `bin\Release\whisper-cli.exe`、`whisper-server.exe`；CUDA 版在 `cuda\Release\`）。
3. **模型**：在客户端「设置 → 模型与加速组件」下载或导入 `ggml-small-q5_1.bin`（约 181 MB，CPU 推荐）、`ggml-large-v3-turbo-q5_0.bin`（约 547 MB，NVIDIA GPU 推荐）。下载源与 SHA-256 见 `tools/pc_badge/asr_assets.py`。
4. **CUDA 加速组件**：客户端可下载 whisper.cpp 官方 Release（`b5907`，`whisper-bin-win-cuda-12.4.0-x64.zip`，约 702 MB，含 SHA-256）并安装到 `cuda\Release\`，或使用本地 ZIP。需要 NVIDIA 显卡与驱动。

> whisper.cpp 为 MIT 许可；模型权重与 CUDA 工具遵循各自官方发布页许可。详细选型与参数见 [README.VOICE_MODELS_ZH.md](README.VOICE_MODELS_ZH.md)。

## 安装与运行

### 路线 A：使用发布物（无需编译）

发布物（固件、桌面客户端 exe、ASR 安装器）通过 GitHub Releases 提供；仓库本身只保存源码与构建脚本。版本哈希以对应 Release 说明为准。

1. 从 Release 下载并运行 `FoloPassport-ASR-Setup-<版本>.exe`（有 NVIDIA GPU 且需要加速时可改用 CUDA 完整安装器，或在客户端内按需下载 CUDA 组件）。
2. 下载 `FoloPassport-Badge.exe`，把 `config.example.json` 复制为同目录 `config.json`；双击运行（便携模式，配置、卡片缓存与日志均读写 exe 所在目录）。
3. 打开客户端「设置」页：
   - 点「自动检测本地识别工具」，确认命中安装目录/已有 whisper 目录；
   - 在「模型与加速组件」下载或导入模型（本机已有同名模型会自动复用）；
   - 点「测试识别」，确认返回文本。
4. 用数据线连接设备，打开「烧录固件」页，选择固件并烧录（完整合并固件从 `0x0` 写入；仅更新应用可写 `build/fwimage/FoloToy-AI-Passport.bin` 到 `0x10000`）。
5. 设备开机进入工牌界面；客户端进入「工牌卡片」页，连接方式保持「蓝牙（无需热点）」，点「连接设备」「读取设备」或「同步本地到设备」。首次连接会记住绑定设备地址并自动校准设备时间。

### 路线 B：源码开发

```bash
# 1. 桌面客户端依赖（Windows 路径示例）
python -m venv .venv
.venv\Scripts\pip install -r tools\pc_badge\requirements.txt
.venv\Scripts\python tools\pc_badge\gui.py        # 直接运行客户端

# 2. 静态检查与主机测试（无需 ESP-IDF）
./tools/validate.sh --static

# 3. 固件构建（需 ESP-IDF 5.5.3 环境）
./tools/validate.sh --firmware

# 4. 打包客户端 exe（需 PyInstaller）
.venv\Scripts\python tools\pc_badge\build_exe.py

# 5. 构建 ASR 安装器（需 Inno Setup 6 与 whisper 工具目录）
.venv\Scripts\python tools\make_asr_installer.py --variant tiny --whisper-dir D:\whisper --out-dir release
```

常用产物：
- 固件：`build/pc_badge/FoloToy-AI-Passport-full.bin`（完整合并镜像，从 `0x0` 刷写）；`build/fwimage/FoloToy-AI-Passport.bin`（应用镜像，`0x10000`）。
- 归档：`build/firmware/<sha256>/`（ELF/MAP/manifest，便于溯源）。
- 桌面客户端：`build/desktop-exe/FoloPassport-Badge.exe`（`--selfcheck` 可自检并写入 `selfcheck.log`）。
- 手机网页：修改 `assets/web/badge_editor.html` 后运行 `.venv\Scripts\python tools\gen_badge_web.py`，重新生成 `main/badge_web_assets.c`。

> 工牌固件独立输出到 `build/pc_badge/`；`build/FoloToy-AI-Passport-full.bin` 是旧纯语音固件，工牌构建不会覆盖它。两类客户端不要混用固件。

## 配置说明

### 电脑客户端 `config.json`

首次运行可从 `tools/pc_badge/config.example.json` 复制。`config.json`、`gui.log`、`badge_cards.json` 已在 `.gitignore` 中，**不要提交到仓库**。

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `device_name` | `FoloPassport-Mic` | 设备 BLE 广播名称/过滤名 |
| `device_address` | 空 | 已绑定的设备蓝牙地址（如 `AA:BB:CC:DD:EE:FF`）；空表示未绑定，首次连接自动记住；多台同名设备时客户端弹窗选择 |
| `service_uuid` | `5a1b0001-7c3e-4f2a-9b6d-1a2b3c4d5e6f` | BLE 服务 UUID（控制特征 `...0002`，音频特征 `...0003`） |
| `auto_paste` | `true` | 识别完成后自动粘贴到前台窗口 |
| `hotwords` | 空 | 逗号分隔的热词/专业词，用于润色纠错与提示词 |
| `asr.engine` | `openai` | 识别引擎：`command`（本地 whisper.cpp）、`openai`（OpenAI 兼容云端）、`local`（本地 /v1 兼容服务，如 whisper-server） |
| `asr.base_url` | `http://127.0.0.1:8000/v1` | 云端/本地服务地址（`engine=openai/local` 时） |
| `asr.api_key` | 空 | 识别服务 Key；建议留空并改用环境变量 `OPENAI_API_KEY` / `VOICE_BRIDGE_API_KEY` |
| `asr.model` | `whisper-1` | 云端/本地服务模型名 |
| `asr.language` | `zh` | 识别语言 |
| `asr.timeout_s` | `60` | 识别超时（秒） |
| `asr.command` | `[]` | 本地 whisper.cpp 命令参数（含 `{wav}` 占位，exe 与模型路径、提示词；自动检测会生成） |
| `asr.server.enabled` | `true` | `engine=command` 时启用常驻 `whisper-server.exe`（与 `whisper-cli.exe` 同目录） |
| `asr.server.idle_timeout_s` | `60` | 常驻服务空闲退出秒数；启动/请求失败自动回退命令行模式 |
| `polish.enabled` | `false` | 是否调用 DeepSeek/OpenAI 兼容 `/chat/completions` 润色 |
| `polish.base_url` | `https://api.deepseek.com/v1` | 润色接口地址 |
| `polish.api_key` | 空 | 润色 Key；建议留空并改用环境变量 `DEEPSEEK_API_KEY` / `VOICE_BRIDGE_POLISH_API_KEY` |
| `polish.model` | `deepseek-chat` | 润色模型 |
| `polish.prompt` | 空 | 附加润色提示词 |
| `translate.enabled` | `false` | 翻译模式开关（仅输出译文）；开始语音聆听时会同步给设备 |
| `translate.engine` | `ai` | 翻译引擎：`ai`（复用 `polish` 接口，双向自动）或 `whisper`（离线，仅译成英文） |

- 默认本地命令提示词固定使用中文「以下是普通话语音，请用简体中文转写。」；常驻服务在英文提示词下会把中文识别成英文，客户端会自动替换旧配置里的英文默认提示词。
- 设备端不保存识别/翻译引擎配置；设备语音界面双击上键只切换翻译开关（`TRANS:1/0`），为会话级覆盖。

### 设备端数据与设置

| 存储 | 内容 |
| --- | --- |
| NVS `badge` | `count` / `sel` / `c0`…`c11`：卡片与选中项（最多 12 张） |
| NVS `app_cfg` | `screen_to`（熄屏秒数）、`brightness`（亮度百分比）、`dt_date` / `dt_time` / `dt_lunar`（日期/时间/农历显示，`dt_time`: 0 关闭 / 1 24 小时 / 2 12 小时） |
| `images` 分区 | 32 个 64KB 槽位（从 `0x400000` 开始，2 MB）；每槽存 176×176 RGB565 图片（61952 B）或 96×128 头像（24576 B）+ 元数据 |
| NVS 其他 | Wi-Fi/NimBLE 自身配置（ESP-IDF 管理） |

- 热点名称 `FoloBadge`、密码 `73915284`、管理地址 `http://192.168.4.1`。
- 从 `0x0` 刷写完整合并固件会清空 NVS 卡片与设置（`images` 分区的图片数据保留，但其引用会丢），刷机前请先用客户端「备份（含图片）…」备份；仅刷写 `0x10000` 应用分区会保留 NVS 与图片。
- 日期时间按北京时间（UTC+8）显示；农历表覆盖 1901–2100 年（由 .NET `ChineseLunisolarCalendar` 生成，闰月名如「农历乙巳年闰六月」）。

## 使用示例

### 1. 首次连接与校时（蓝牙，无需热点）

1. 设备开机停在工牌主界面（BLE 广播 `FoloPassport-Mic`）。
2. 打开 `FoloPassport-Badge.exe` →「工牌卡片」页 → 连接方式选「蓝牙（无需热点）」→ 点「连接设备」。
3. 连接成功后设备左上角日期时间立即刷新；点「读取设备」可把设备卡片拉到本地编辑；编辑后点「同步本地到设备」写回。
4. 页面顶部会显示「已绑定设备：…（地址）」，可用「更换设备」「解除绑定」管理。

### 2. 编辑卡片与图片

1. 在客户端编辑个人名片（大头照、姓名、部门、岗位）或联系方式（最多 6 个自定义字段），也可编辑网址/电话/Wi-Fi/文本。
2. 图片卡片与头像点击「选择图片…」→ 拖动/缩放裁剪 →「确认裁剪」→ 保存卡片。
3. 图片/头像上传需切到「Wi-Fi 热点」模式：设备单击 OK → 功能页 →「热点模式」→ 按 OK；电脑连接热点 `FoloBadge` 后执行同步（或直接用手机浏览器访问 `http://192.168.4.1` 编辑）。
4. 手机浏览器连接热点时请关闭移动数据或关闭「自动切换移动数据」，否则热点无外网会导致页面请求失败。

### 3. 语音输入与翻译

1. 客户端「语音输入」页点「开始聆听」；如果工牌页的持久蓝牙连接还在，客户端会自动先断开它再启动监听（设备也会在进入语音模式时主动断开仍连接的工牌同步连接并重新广播）。
2. 设备单击 OK → 功能页 →「语音输入」→ 按住 OK 说话，松开自动识别；默认完成识别后按 `auto_paste` 粘贴。
3. 翻译：在客户端「设置 → 翻译（仅输出译文）」启用并选择引擎（AI 翻译或 Whisper 离线翻译）；也可在设备语音界面双击上键在「翻译/转写」间切换，底部提示会显示当前模式。
4. 电脑没有无线网卡也可用蓝牙同步文字卡片、设置与时间；只有图片/头像上传需要热点。

### 4. 模型与加速组件

1. 客户端「设置 → 识别引擎」点「自动检测本地识别工具」：优先检测 NVIDIA GPU（CUDA + large-v3-turbo），否则 CPU（small-q5_1），并填入识别命令、默认启用常驻服务。
2. 「设置 → 模型与加速组件」：查看预置模型状态，一键下载（支持断点续传与 SHA-256 校验）或「导入本地模型…」（本机已有 `ggml-*.bin` 会自动复用）；支持设为当前或删除（仅允许删除引擎 `models` 目录内文件）。
3. 需要 GPU 加速时，在 CUDA 组件区下载 whisper.cpp 官方包并安装，或选择本地 ZIP 安装。
4. 点「测试识别」，确认返回正确中文文本（首次会启动常驻服务并加载模型）。

## 按键与操作

| 场景 | 操作 | 行为 |
| --- | --- | --- |
| 工牌主界面 | 上键 / 下键单击 | 切换上一张 / 下一张卡片（循环） |
| 工牌主界面 | 单击 OK | 打开功能页（语音输入 / 热点模式 / 设置） |
| 功能页 | 上/下键单击，OK 单击 | 选择并进入对应功能；长按 OK 返回工牌主界面 |
| 热点模式 | 长按 OK | 停止热点与网页服务，返回工牌主界面 |
| 设置 | 上/下键选择项，OK 切换值 | 立即生效并保存 NVS；长按 OK 返回功能页 |
| 语音输入 | 按住 OK 说话，松开结束 | 蓝牙未连接时提示等待电脑连接；短于 0.5 秒不传输 |
| 语音输入 | 上键单击 / 长按 | 通知电脑按回车发送 / 断开电脑连接 |
| 语音输入 | 上键双击 | 切换「翻译 / 转写」模式（录音/发送中忽略） |
| 语音输入 | 下键单击 / 双击 / 长按 | 清屏 / 长结果翻页 / 通知电脑撤销（Ctrl+Z） |
| 语音输入 | 双击 OK | 退出语音模式并停止 BLE，返回工牌主界面（长按 OK 用于说话） |
| 任意界面 | 空闲达到熄屏时间 | 关闭背光；按任意键先唤醒（该次按键不触发动作） |

## 构建与测试

```bash
./tools/validate.sh --static    # 仓库检查 + 主机测试（工牌模型、网页资源、字体覆盖、客户端）
./tools/validate.sh --firmware  # ESP-IDF 5.5.3 构建 + 合并镜像校验与归档
./tools/validate.sh             # 完整检查（需激活 ESP-IDF 5.5.3）
```

- `--static` 中的 C 主机测试与本机是否有 `cc` 相关；Windows 无 C 编译器时请以固件构建 + Python 测试为准。
- Python 测试：`.venv\Scripts\python -m unittest tests.test_pc_badge tests.test_badge_web tests.test_font_coverage`（请勿与 `tests.test_pc_bridge` 在同一进程混跑，二者有同名模块）。
- 手机网页 JS 语法检查：`node --check`（提取 `assets/web/badge_editor.html` 内联脚本）；生成内嵌资源：`.venv\Scripts\python tools\gen_badge_web.py`。
- 维护与发布细节（固件/客户端/安装器哈希、烧录与回滚）见 [README.MAINTENANCE_ZH.md](README.MAINTENANCE_ZH.md)。

## 文档导航

- 使用说明（开箱、客户端安装、卡片编辑、语音翻译、刷机与日常步骤）：[中文](docs/badge/user-guide.zh_CN.md) / [English](docs/badge/user-guide.md)
- 项目架构（模块、启动顺序、BLE 与热点协议、数据格式）：[中文](docs/badge/architecture.zh_CN.md) / [English](docs/badge/architecture.md)
- 故障排查（蓝牙、校时、识别、看门狗、热点、刷机、模型）：[中文](docs/badge/troubleshooting.zh_CN.md) / [English](docs/badge/troubleshooting.md)
- 客户端与固件维护手册（路径隔离、产物哈希、打包、烧录）：[中文](README.MAINTENANCE_ZH.md) / [English](README.MAINTENANCE.md)
- 运维手册（启停、配置、密钥、日志与回滚）：[中文](README.OPERATIONS_ZH.md) / [English](README.OPERATIONS.md)
- 语音识别模型与 whisper.cpp 工具链：[中文](README.VOICE_MODELS_ZH.md) / [English](README.VOICE_MODELS.md)
- 开发与验证规范（含中英文档配对、UI 重设计要求）：[AGENTS.md](AGENTS.md) / [AGENTS.zh_CN.md](AGENTS.zh_CN.md)
- 上游 AI Passport 文档索引：[docs/README.md](docs/README.md) / [docs/README.zh_CN.md](docs/README.zh_CN.md)

## 已知限制

- 背面 NTAG213 是只读 UID 的 Type 2 被动标签，无法模拟普通 IC 饭卡（Mifare Classic / CPU 卡）的 UID 与加密扇区，因此**不包含饭卡克隆/模拟功能**；NFC 写卡由手机 NFC 工具完成，固件无法直接读写标签。
- 热点与 BLE 不同时占用无线资源：进入热点模式会停止 BLE 广播，退出后恢复；图片/头像上传只能用热点模式。
- 设备无电池 RTC，掉电后时间需重新校时（客户端连接、读取、同步、保存设置时会自动校时；手机网页打开与保存设置时也会校时）。
- 语音与工牌共用同一条 BLE 连接：设备进入语音模式或客户端点「开始聆听」时会自动释放/断开另一边的连接，停止聆听后不会自动重连工牌页。
- 设备内部 RAM 无 PSRAM 扩展，音频初始化必须在 BLE 启动之前完成，录音发送缓冲为 8 KB；后续继续增加常驻功能需留意内部堆余量。
- Whisper 离线翻译只支持译成英文，且 turbo 模型不生效（会自动切换 small 等模型，译文质量一般）；跨语言使用建议选 AI 翻译。
- 设备端图片/头像的圆角是通过裁剪上传时烘焙像素实现的；旧的未烘焙图片仍按直角显示，重新裁剪上传一次即可。
- 手机网页编辑、NFC 写卡内容与客户端部分按钮的人工全流程尚未在每台设备/浏览器上完整复测；如遇问题见故障排查文档。

## 许可与第三方声明

- 本仓库代码基于 FoloToy AI Passport，遵循 **MIT License**（`Copyright (c) 2026 FoloToy`，见 [LICENSE](LICENSE)）；本分支衍生改动在相同许可下提供，请在再分发时保留原始版权与许可声明。
- **whisper.cpp**：MIT 许可（`https://github.com/ggml-org/whisper.cpp`）。
- **语音识别模型**（`ggml-small-q5_1.bin`、`ggml-large-v3-turbo-q5_0.bin`）：来自 Hugging Face `ggerganov/whisper.cpp` 官方仓库；本仓库不镜像模型，使用/再分发请遵循其官方页面许可说明，并核对 `tools/pc_badge/asr_assets.py` 中的 SHA-256。
- **CUDA 加速组件**：来自 whisper.cpp 官方 GitHub Release，内含 NVIDIA CUDA 运行时库，请遵循 NVIDIA 相应许可条款。
- **字体**：Noto Sans SC 使用 SIL Open Font License 1.1；`assets/fonts/app_font_16.c` 为按项目需求生成的 LVGL 字库。
- 上游 `docs/`、`assets/images/`、品牌素材等随上游仓库保留；FoloToy 名称与标识归其权利人所有，不代表对本衍生项目的官方背书。
