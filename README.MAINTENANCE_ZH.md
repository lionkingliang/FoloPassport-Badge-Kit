# 随身工牌项目运维手册（客户端与固件路径隔离）

[English](README.MAINTENANCE.md) | [简体中文](README.MAINTENANCE_ZH.md) | [项目说明 README](README.md)

本手册针对「旧语音客户端误刷工牌固件」问题整理，说明本项目（随身工牌 + 语音子功能）与旧纯语音客户端之间的边界、产物路径、构建/烧录方法、校验与回滚步骤。

> 适用范围：`D:\AI-passport-build\ai-passport`（分支 `feature/badge-cardbox`）
> 相关文档：`README.md`（本项目功能与构建）、`README.OPERATIONS_ZH.md`（本机日常运维速查）、`README.VOICE_MODELS_ZH.md`（语音识别工具链）

## 1. 两条产品线的边界（不要混用路径）

| 项目 | 客户端源码 | 客户端 exe | 默认固件（**必须互相独立**） |
| --- | --- | --- | --- |
| 旧纯语音项目 | `tools/pc_bridge/` | `tools/pc_bridge/dist/FoloPassport-Voice.exe` | `build/FoloToy-AI-Passport-full.bin`（纯语音版） |
| 随身工牌项目（本项目） | `tools/pc_badge/` | `build/desktop-exe/FoloPassport-Badge.exe` | `build/pc_badge/FoloToy-AI-Passport-full.bin`（含工牌/图片/热点网页） |

**核心规则：**

1. 工牌项目的任何构建/校验输出都不得写入 `build/FoloToy-AI-Passport-full.bin`，该文件固定留给旧语音客户端与纯语音固件。
2. 工牌客户端（`tools/pc_badge` 源码与 `FoloPassport-Badge.exe`）默认只读取 `build/pc_badge/FoloToy-AI-Passport-full.bin`（或 exe 同目录同名文件），不读取共享 `build/` 根文件。
3. 旧语音客户端（`tools/pc_bridge` 源码与 `FoloPassport-Voice.exe`）默认读取 `build/FoloToy-AI-Passport-full.bin`；不要在 `tools/pc_bridge` 中加入工牌功能或修改其默认固件路径。
4. 一切刷写前，先在客户端烧录页核对文件名、大小和 SHA-256。

## 2. 当前产物清单（2026-12-21）

| 产物 | 路径 | 大小 | SHA-256（前 16 位） | 说明 |
| --- | --- | --- | --- | --- |
| 纯语音固件 | `build/FoloToy-AI-Passport-full.bin` | 2,065,200 B | `ad046d27c80963a3…` | 从旧归档 `build/firmware/ad046d27…/` 恢复，manifest 版本 `5634f42-dirty`，不含工牌 |
| 工牌固件（最新） | `build/pc_badge/FoloToy-AI-Passport-full.bin` | 2,633,744 B | `6255ff3704…` | 新工牌界面（深墨绿精简全屏工牌：个人名片大头照/姓名/部门/岗位、联系方式自定义字段、旧类型保留）；左上角日期/时间/农历两行状态区；工牌模式常驻 BLE 同步（蓝牙读写文字卡片、设置与校时；热点模式暂停 BLE）；修复手机网页设置复选框无法勾选；BLE 音频吞吐优化；修复切卡时名片文字局部残留/切卡短暂无响应（选中项延迟写 NVS 避免与图片映射争用 Flash、图片槽位映射缓存、切卡整屏重绘）；修复工牌蓝牙与语音蓝牙互抢连接（设备进入语音模式时，若当前是工牌同步连接则主动断开并重新广播等待语音端连入，若已是语音端连接则保留并同步已连接状态）；修复工牌版进入语音输入后一按 OK 就提示“录音失败”（ESP_ERR_NO_MEM：常驻 BLE 后内部 RAM 不足以分配 I2S DMA）：把录音/音频初始化提前到 BLE 启动之前，录音发送缓冲 16KB→8KB，初始化部分失败时回收资源可重试；新增翻译模式设备端切换：语音界面双击上键切换翻译开/关并显示模式提示，通过 BLE 控制帧 `TRANS:1/0` 通知电脑，同时接收电脑端同步的翻译开关；修复切到图片卡片后整机按键无反应/屏幕冻结/蓝牙校时不显示：移除媒体容器 `clip_corner`，避免 LVGL 为圆角裁剪分配整块 ARGB8888 图层（内部堆最大连续块不足会分配失败并让渲染循环死循环饿死 IDLE 触发看门狗）；客户端/网页上传裁剪时把圆角烘进图片像素（按设备屏幕渐变填充角像素），设备端呈现圆角且不占用 LVGL 图层；完整哈希 `6255ff370404425c4165d67faa64f0f65806ea5ae651a1a94f661a54865aa6a0` |
| 工牌固件归档 | `build/firmware/6255ff37…/` | — | — | ELF/MAP/manifest 等调试与溯源产物 |
| 语音 exe | `tools/pc_bridge/dist/FoloPassport-Voice.exe` | 25,141,133 B | `571708abb3daac4d…` | 旧纯语音客户端，读写同目录 `config.json`/`gui.log` |
| 工牌 exe | `build/desktop-exe/FoloPassport-Badge.exe` | 41,442,698 B | `a7d2f561a7b5008d…` | 工牌+语音客户端（新工牌卡片编辑：大头照裁剪 + 联系方式自定义字段 + 类型标签；设备设置含日期/时间/农历显示选项并自动校时；连接方式默认「蓝牙（无需热点）」，可切回「Wi-Fi 热点」；「连接设备」主动连接按钮与持久蓝牙连接；多设备绑定：首次连接自动记住设备地址（保存到 config.json 的 `device_address`），多台同名设备时弹窗选择（显示名称/地址/RSSI），工牌页显示「已绑定设备：…（地址）」并提供「更换设备」「解除绑定」，工牌与语音监听共用绑定地址；开始语音聆听前自动释放工牌蓝牙持久连接（停止监听后不自动重连），避免与语音蓝牙互抢连接；窗口自适应：窄窗口三栏自动改为单栏堆叠并带滚动条，标题副标题随宽度缩短；后台回调改为事件队列；蓝牙同步文字卡片/设置/时间，图片上传仍需热点），便携模式，可用 `--selfcheck` 自检；含常驻 whisper-server 与动态 audio_ctx，常驻服务改为每次请求下发中文提示词（旧英文提示词自动替换为中文，修复中文被识别成英文）；热点请求绕过系统代理并提示具体失败原因；设置页补全常驻识别服务开关（asr.server.enabled）与空闲退出秒数（idle_timeout_s），新增「自动检测本地识别工具」（自动探测程序目录 whisper\ 或 D:\whisper，GPU 优先 CUDA + large-v3-turbo，否则 CPU + small-q5_1，并填入识别命令）与「测试识别」按钮（用 test_tts.wav 走一遍当前配置验证链路）；设置页新增「模型与加速组件」卡：预置 Small Q5_1（CPU 推荐）与 Large v3 Turbo Q5_0（NVIDIA 推荐）按需下载（Hugging Face 官方 + hf-mirror 双源、断点续传、SHA-256 校验、自动复用本机已有模型、导入本地模型、设为当前/删除），CUDA 12.4 加速组件按需下载（whisper.cpp 官方 Release b5907）或本地 ZIP 安装，自动检测扩展支持安装器默认目录、WHISPER_DIR 与 HKCU 注册表；新增翻译模式（仅输出译文）：中文⇄英文双向自动，引擎可选 AI 翻译（复用润色接口）或 Whisper 离线翻译（仅译成英文，turbo 模型自动切换到 small/large-v3 等非 turbo 模型，找不到时回退 AI），支持设备端上键双击切换（`TRANS:1/0`）与连接时自动同步；图片/大头照上传裁剪时按设备屏幕渐变烘入圆角像素（设备端无需圆角裁剪图层）；完整哈希 `a7d2f561a7b5008d1ea8baff35782178b38e7ce9b34c9d1180d7f0d558cdd98a` |
| 识别引擎安装器（极小） | `..\release\FoloPassport-ASR-Setup-1.0.0.exe` | 5,134,514 B | `16d44b171db191c2…` | Inno Setup 安装器：仅 CPU 版 whisper-cli/server + DLL + test_tts.wav + manifest，不含模型与 CUDA（客户端按需下载）；安装到 `%LOCALAPPDATA%\FoloPassport\ASR`，写入 `WHISPER_DIR`（用户环境变量）与 `HKCU\Software\FoloPassport\ASR`；卸载保留 `models\` 与已下载模型；完整哈希 `16d44b171db191c2588c373bdeb93d6d03a5fd4bd06ee8b698ab3c19d04e3ba1` |
| 识别引擎安装器（含 CUDA） | `..\release\FoloPassport-ASR-CUDA-Setup-1.0.0.exe` | 671,291,074 B | `e7acee57ca3dd424…` | 同上，额外内置 CUDA 12.4 识别工具与 DLL（安装后 `cuda\Release`，约 1.3 GB）；完整哈希 `e7acee57ca3dd42462db1de3b30ad1fb19895a3e6a4d902aa966c84a18b212aa` |

> 识别引擎安装器由 `tools/make_asr_installer.py --variant tiny|full|both` 生成（默认输出到 `<仓库根>/release`，可用 `--whisper-dir`、`--out-dir` 指定工具目录与输出目录）；模型下载源与 SHA-256 清单见 `tools/pc_badge/asr_assets.py`（与安装目录 `manifest.json` 一致）。
> 固件哈希会随重新构建变化，以 `sha256sum` 实测为准；每次刷写前先在客户端核对。

## 3. 本次问题：旧客户端为什么刷出了工牌固件

**现象**：用旧语音客户端 `FoloPassport-Voice.exe`（或 `tools/pc_bridge`）烧录后，设备显示的是工牌界面/图片功能。

**根因**：旧语音客户端的默认固件路径是仓库共享文件 `build/FoloToy-AI-Passport-full.bin`。此前工牌固件构建完成后被复制到了该共享路径，覆盖了原纯语音固件，旧客户端按默认路径读取时自然刷入了工牌固件。

**修复**：

1. 将 `build/FoloToy-AI-Passport-full.bin` 从旧归档 `build/firmware/ad046d27c80963a3978c0e01774f8f3688b8b83f1961096709db70780082a7af/` 恢复为纯语音固件。
2. 将工牌固件改放到独立目录 `build/pc_badge/FoloToy-AI-Passport-full.bin`。
3. 修改 `tools/pc_badge/flash.py`：源码与打包后默认固件路径仅指向工牌独立目录 / exe 同目录，不再读取共享 `build/FoloToy-AI-Passport-full.bin`。
4. 修改 `tools/validate.sh --firmware`：工牌构建输出改到 `build/pc_badge/FoloToy-AI-Passport-full.bin`。
5. 重新打包 `FoloPassport-Badge.exe` 并做路径解析验证与自检。

**验证方法（可重复执行）：**

```bash
cd /d/AI-passport-build/ai-passport
# 共享路径 = 纯语音固件（旧客户端默认）
sha256sum build/FoloToy-AI-Passport-full.bin
# 工牌独立路径 = 工牌固件（工牌客户端默认）
sha256sum build/pc_badge/FoloToy-AI-Passport-full.bin
# 两个 sha256 不得相同；前者应为 ad046d27…，后者应为 6255ff370404425c…（或最新工牌构建）
build\desktop-exe\FoloPassport-Badge.exe --selfcheck
```

## 4. 构建工牌固件（本项目）

推荐使用项目门禁（自动校验并归档，输出到工牌独立目录）：

```bash
# 在已激活 ESP-IDF 5.5.3 的环境中
./tools/validate.sh --firmware
# 结果：build/pc_badge/FoloToy-AI-Passport-full.bin + build/firmware/<sha256>/
```

手动构建（等价步骤，注意输出到 `build/pc_badge`，不要写到 `build/` 根）：

```cmd
cmd /c "cd /d D:\AI-passport-build\ai-passport && call D:\esp\esp-idf-v5.5.3\export.bat && set PYTHONUTF8=1&& set IDF_CCACHE_ENABLE=0&& idf.py -B build\fwimage -D SDKCONFIG=build\fwimage\sdkconfig build && idf.py -B build\fwimage merge-bin -o FoloToy-AI-Passport-full.bin"
python3 tools/verify_firmware.py build\fwimage
copy /Y build\fwimage\FoloToy-AI-Passport-full.bin build\pc_badge\FoloToy-AI-Passport-full.bin
```

> 注意：仓库路径必须为纯英文（当前 `D:\AI-passport-build\ai-passport`）；中文路径会导致 `ldgen` 调用 `objdump` 失败。

构建后必须运行静态检查（含模型、网页资源一致性、字体覆盖、PC 客户端测试）：

```bash
./tools/validate.sh --static
```

## 5. 烧写固件

### 5.1 通过客户端烧录页

- **旧语音项目**：`FoloPassport-Voice.exe` → 「烧录固件」→ 默认应为 `build\FoloToy-AI-Passport-full.bin`（纯语音，`ad046d27…`）。若不对，点「使用默认镜像」或手动选择 `build\firmware\ad046d27…\FoloToy-AI-Passport-full.bin`。
- **工牌项目**：`FoloPassport-Badge.exe` → 「烧录固件」→ 默认应为 `build\pc_badge\FoloToy-AI-Passport-full.bin`（`6255ff370404425c…`）。固件跟随 exe 时，可直接放一份到 exe 同目录。
- 串口：设备通过 USB 连接后，在「烧录固件」页**进入页面/刷新端口/开始烧录前**应自动重新枚举并优先选中 `[ESP32 USB]` 端口（通常为 COM3；COM1 常为主板系统串口，选错会报 `Failed to connect to ESP32-C3: No serial data received`）。若列表未更新，点「刷新端口」后手动确认。

### 5.2 命令行烧录（等价于客户端行为，从 0x0 整片写入）

```python
# 语音固件
python -m esptool --chip esp32c3 --port COM3 --before default-reset --after hard-reset write-flash 0x0 "D:\AI-passport-build\ai-passport\build\FoloToy-AI-Passport-full.bin"
# 工牌固件
python -m esptool --chip esp32c3 --port COM3 --before default-reset --after hard-reset write-flash 0x0 "D:\AI-passport-build\ai-passport\build\pc_badge\FoloToy-AI-Passport-full.bin"
```

写入前后确认 `Hash of data verified.`。烧录完成后设备会自动重启；工牌固件会打印 `badge_store`、`badge_img` 等启动日志。

## 5.3 在电脑客户端填好工牌后如何同步到设备

### 蓝牙同步（默认，无需 Wi-Fi 热点）

1. 设备保持开机并停在工牌界面（功能页/设置页也可；进入「热点模式」会暂停 BLE 广播）；
2. 在工牌客户端「工牌卡片」页把「连接方式」保持为「蓝牙（无需热点）」（默认），直接点 **「读取设备」** 或 **「同步本地到设备」**；
3. 客户端会自动扫描 `FoloPassport-Mic` 蓝牙广播，读写卡片、设备设置与日期时间显示选项，并把电脑当前时间同步到设备；
4. 蓝牙同步只传文字卡片与设置：图片/大头照上传与图片预览仍需热点模式。若设备正被语音输入连接，请在客户端停止聆听后再连接；开始语音聆听时客户端会自动断开工牌蓝牙连接（设备进入语音模式时也会主动断开占用中的工牌连接）。

### 热点同步（上传图片时需要）

1. 设备工牌界面**单击 OK** 打开功能页；
2. 选择「热点模式」并按 OK 开启（设备屏幕显示热点已开启，SSID `FoloBadge`，密码 `73915284`）；
3. 电脑连接 Wi-Fi `FoloBadge`（密码 `73915284`）；
4. 在工牌客户端「工牌卡片」页直接点 **「同步本地到设备」**，客户端会把本地卡片与设置通过热点 HTTP 接口写入设备。

图片卡片：在手机网页或电脑客户端选择图片后，会先进入裁剪界面——拖动图片调整位置、滑块缩放（100%–300%），确认裁剪后再上传。

**备份与恢复**（电脑客户端「工牌卡片」页）：
- **备份（含图片）…**：保存卡片、设置以及图片卡片引用的图片槽位数据为 `*.json` 备份文件（已连接设备热点并点过读取/同步时，会从设备下载图片一并写入；离线只备份卡片与设置）。
- **恢复备份…**：在线时先上传备份内图片再同步卡片与设置到设备；离线时加载到本地，之后连热点点「同步本地到设备」。
- 刷机前建议先备份。**从 `0x0` 刷写完整合并固件会覆盖 NVS 区（0x9000–0xF000），清空卡片与设置（恢复默认卡片）；`images` 分区在 0x400000 之后，图片数据不受影响**。若只更新应用且分区表未变，可从 `0x10000` 单独刷 `buildwimage\FoloToy-AI-Passport.bin` 以保留 NVS 与图片。

> ⚠️ **不要先点「读取设备」**：读取会用设备里的卡片覆盖本地编辑。仅在确认本地没有未同步修改、想拉取设备现状时才使用（客户端会先弹出确认提示）。
> 同步失败的常见原因：设备不在热点模式、电脑未连接设备热点、或还连着其他网络导致路由不到 `192.168.4.1`。失败时客户端会弹出操作步骤提示。
> 同步只走 Wi-Fi 热点，**USB 串口只用于烧录固件与查看启动日志，不能同步卡片**。

## 6. 重新打包电脑客户端 exe

```bat
cd /d D:\AI-passport-build\ai-passport
:: 工牌+语音客户端 → build/desktop-exe/FoloPassport-Badge.exe
.venv\Scripts\python.exe tools\pc_badge\build_exe.py
:: 旧纯语音客户端 → tools/pc_bridge/dist/FoloPassport-Voice.exe（打包支持此前已有，未在本项目改动）
.venv\Scripts\python.exe tools\pc_bridge\build_exe.py
```

打包前请先退出正在运行的客户端（或 `taskkill /IM FoloPassport-Badge.exe /F`），否则 exe 被占用无法替换。打包后运行自检：

```bat
build\desktop-exe\FoloPassport-Badge.exe --selfcheck
type build\desktop-exe\selfcheck.log
```

## 7. 数据与兼容说明

- 工牌固件使用自定义分区表：`nvs`（0x9000, 24KB）、`phy_init`（0xf000）、`factory`（0x10000, 0x3f0000）、`images`（0x400000, 2MB，SubType 0x40，32 个 64KB 槽位）。
- **从 `0x0` 刷写合并固件（FoloToy-AI-Passport-full.bin）时，镜像在 0x9000–0xF000 范围是 0xFF 填充，会覆盖并清空 NVS 中的卡片与设置**（首次启动将恢复默认 4 张卡片）；`images` 分区（0x400000 起）不在合并镜像范围内，图片数据保留但卡片引用会丢失。刷机前请先在客户端备份（「备份（含图片）…」）。
- 仅更新应用且分区表未变化时，可从 `0x10000` 刷写 `build/fwimage/FoloToy-AI-Passport.bin`（app-only），保留 NVS 卡片、设置与图片。
- 从旧语音固件切换到工牌固件时，NVS 中的旧版默认 5 张卡片会自动迁移为新版默认 4 张（我的名片 / 联系方式 / 家中 WiFi / 备注）。用户自定义卡片不会被迁移逻辑覆盖。
- 从工牌固件刷回旧语音固件时，旧语音应用不使用 `images` 分区与 NVS `badge` 命名空间，数据留在原处不影响运行。
- 工牌固件升级时如遇启动循环（如本次曾出现栈保护错误并已修复），先确认刷入的是最新工牌构建，再通过串口启动日志（`HardReset` 后读取 COM3）排查。

## 8. 回滚与切换速查

| 目标 | 操作 |
| --- | --- |
| 设备回到纯语音 | 用旧语音客户端刷 `build/FoloToy-AI-Passport-full.bin`（`ad046d27…`），或命令行刷该文件 |
| 设备切到最新工牌 | 用工牌客户端刷 `build/pc_badge/FoloToy-AI-Passport-full.bin`，或命令行刷该文件 |
| 找回历史固件 | `build/firmware/<sha256>/FoloToy-AI-Passport-full.bin`（按 manifest.json 核对版本） |
| 防止再次混淆 | 不要在工牌流程中写入 `build/FoloToy-AI-Passport-full.bin`；如需自动化，统一输出到 `build/pc_badge/` |

## 9. 故障速查

| 现象 | 排查 |
| --- | --- |
| 旧客户端刷出工牌界面 | `sha256sum build/FoloToy-AI-Passport-full.bin`；若为工牌哈希，说明又被覆盖：从 `build/firmware/ad046d27…/` 恢复 |
| 工牌客户端刷出纯语音界面 | 检查工牌客户端烧录页固件是否为 `build/pc_badge/FoloToy-AI-Passport-full.bin`，确认 `6255ff370404425c…` 或最新工牌哈希 |
| 工牌客户端蓝牙读取/同步失败 | 确认设备开机停在工牌/功能/设置界面（热点模式会暂停 BLE）、电脑蓝牙已打开且靠近设备、设备未被其他蓝牙客户端（如语音输入）占用；没有无线网卡的电脑用蓝牙模式即可，图片上传仍需热点模式 |
| 工牌客户端热点读取/同步失败 | 台式机没有无线网卡无法连接 `FoloBadge`：把连接方式切到蓝牙，或用手机浏览器访问 `http://192.168.4.1` |
| 烧录报 `Failed to connect ... No serial data received` | 选错串口（COM1）；在烧录页刷新端口并选择 `[ESP32 USB]` 端口（COM3），或确认 USB 线支持数据 |
| 打包 exe 报 `PermissionError: WinError 5` | 旧 exe 仍在运行/托盘常驻，先 `taskkill /IM FoloPassport-Badge.exe /F` 再打包 |
| 固件编译在 ldgen 阶段失败 | 项目路径含中文；使用当前纯英文路径 `D:\AI-passport-build\ai-passport` |
| 工牌图片上传失败 / 手机网页提示 `Failed to fetch` | 若设备串口日志没有上传请求，通常是热点无外网时手机自动切到移动数据：关闭移动数据（或关闭“自动切换移动数据/WLAN 助理”），刷新 `http://192.168.4.1` 重试；否则确认设备在「热点模式」、连接 `FoloBadge`（密码 `73915284`）、启动日志出现 `badge_img: 图片分区就绪`；槽位已满时删除旧图片卡片释放 |
| 设备反复重启 | 采集启动日志（串口 COM3 复位后读取）定位；本分支已修复旧默认卡片迁移导致的栈溢出问题 |
