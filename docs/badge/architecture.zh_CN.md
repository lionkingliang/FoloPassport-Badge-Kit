# 项目架构（FoloPassport-Badge-Kit）

简体中文 · [English](architecture.md)

本文说明 FoloPassport-Badge-Kit 的系统组成、固件模块、BLE 与热点协议、数据模型和电脑客户端结构，供开发和排障时参考。快速上手与配置见根目录 [README.md](../../README.md)。

## 1. 系统组成

系统由三部分组成：

| 部分 | 位置 | 说明 |
| --- | --- | --- |
| 设备固件 | `main/`、`components/bsp/` | ESP32-C3 + ESP-IDF 5.5.3 + LVGL + NimBLE；负责卡片显示、手机网页、BLE 同步、语音采集 |
| 电脑客户端 | `tools/pc_badge/` | Windows 桌面程序（Python/tkinter，可打包单文件 exe）；负责卡片编辑、蓝牙/热点同步、语音识别、润色与翻译、模型管理、固件烧录 |
| 手机网页 | `assets/web/badge_editor.html` | 设备热点模式下的离线页面（gzip 后约 9.7 KB 内嵌于固件），编辑卡片、上传图片与头像、设置显示与生成 NFC 内容 |

旧纯语音客户端 `tools/pc_bridge/` 与纯语音固件 `build/FoloToy-AI-Passport-full.bin` 保持独立，不参与工牌的蓝牙同步与热点流程。

## 2. 硬件约束与分区

- 主控 ESP32-C3，8 MB Flash，无 PSRAM，240×320 屏幕，ES8311 音频 codec，三按键，背面 NTAG213 被动标签。
- 分区表（`partitions.csv`）：

| 分区 | 类型 / 子类型 | 偏移 | 大小 | 用途 |
| --- | --- | --- | --- | --- |
| `nvs` | data / nvs | `0x9000` | `0x6000` | 卡片、设置、Wi-Fi/BLE 配置 |
| `phy_init` | data / phy | `0xf000` | `0x1000` | 射频校准数据 |
| `factory` | app / factory | `0x10000` | `0x3f0000` | 应用固件（约 4 MB） |
| `images` | data / 0x40（自定义） | `0x400000` | `0x200000` | 32 个 64 KB 图片/头像槽位 |

内存策略（无 PSRAM 下的关键约束）：

- 音频 I2S/codec 在 BLE 启动之前初始化，避免 BLE 占用内部 RAM 后 DMA 缓冲分配失败；录音发送队列为 8 KB。
- 图片与头像保存在 `images` 分区，设备用只读 mmap 直接交给 LVGL，另保留最近 2 个槽位的映射缓存。
- 不使用 LVGL 圆角裁剪（`clip_corner` 会申请约 120 KB 的 ARGB 图层）；圆角由客户端/网页在裁剪上传时按屏幕背景渐变烘焙进像素。
- 选中卡片写入 NVS 采用延迟合并，避免与切卡时的图片映射争用 Flash。

## 3. 固件模块与启动顺序

| 模块 | 职责 |
| --- | --- |
| `main.c` | 启动初始化、模式状态机、按键事件分发、任务创建 |
| `badge_model.*` | 与 ESP-IDF/LVGL 无关的纯逻辑：卡片模型、默认卡片、屏幕文本、NFC 写卡内容与容量估算、表单/JSON 序列化、日期/农历格式化 |
| `badge_store.*` | 卡片与选中项的 NVS 存储、`badge_card_v1_t` 及旧默认卡片迁移、延迟写回 |
| `image_store.*` | `images` 分区槽位管理（176×176 与 96×128 元数据、映射缓存） |
| `app_ui.*` | LVGL 五个界面（工牌、功能页、语音、设置、热点）与 100 ms 刷新定时器 |
| `web_hotspot.*` | 热点模式下的 HTTP 服务与 `/api/*` 接口、手机网页资源 |
| `badge_sync.*` / `badge_sync_proto.*` | BLE 同步请求分发（复用 `/api/*` 语义）与 `@Q/@A/@Z` 分片帧 |
| `ble_bridge.*` | NimBLE 外设：连接参数、`FoloPassport-Mic` 广播、控制特征与音频通知特征 |
| `voice_capture.*` | I2S 录音、ADPCM 编码、按 MTU 合并发送、队列满丢弃计数 |
| `app_logic.*` | 语音按键状态机、`vp_parse_cmd` 控制指令解析、结果分页 |

启动顺序（简化）：`main` → NVS 初始化 → `voice_capture_init()`（ES8311 与 I2S 初始化，早于 BLE）→ `badge_store_init()` → `badge_image_init()` → `app_ui_init()` 显示工牌主界面 → 启动 BLE 广播（热点模式除外）→ 进入 `app_task` 事件循环。

并发模型：

- 按键回调、录音回调、BLE 回调只向消息队列投递事件，不在回调里执行耗时操作。
- `app_task` 消费事件，处理模式切换与界面更新；热点启动、录音发送各有独立任务。
- LVGL 非线程安全：界面对象只在 LVGL 任务/定时器内访问，其他模块通过 `app_ui_*` 接口（内部加锁）更新状态。

## 4. 界面与状态机

五个界面：`APP_SCREEN_BADGE`（工牌主界面）、`APP_SCREEN_MENU`（功能页：语音输入/热点模式/设置）、`APP_SCREEN_VOICE`（语音输入）、`APP_SCREEN_SETTINGS`（熄屏时间/屏幕亮度）、`APP_SCREEN_HOTSPOT`（热点信息）。完整按键表见根目录 [README.md](../../README.md)。

工牌主界面左上角状态区由 100 ms 定时器刷新（仅在秒变化或标记为脏时更新）：

- 第 1 行：日期 `YYYY.MM.DD` 与时间（24 小时制 `HH:MM:SS` 或 12 小时制 `hh:MM:SS AM/PM`），右上角为电量图标。
- 第 2 行：农历年月，例如「农历丙午年冬月」；闰月显示「农历乙巳年闰六月」。
- 时间按 UTC+8（`epoch + 8h`）换算；未校时显示占位符。
- 农历数据由 .NET `ChineseLunisolarCalendar` 生成的 1901–2100 压缩年表（`main/badge_model.c`），基准 1901-02-19 为正月初一；月名按 正月、二月…冬月、腊月 输出。

## 5. 数据模型与存储

卡片（`badge_card_t`，最多 12 张）：

- `type`：0 个人名片、1 网址、2 电话、3 Wi-Fi、4 文本、5 图片、6 联系方式。
- 字段：`title`、`name`、`org`（个人名片部门 / vCard ORG）、`role`（个人名片岗位 / vCard TITLE）、`tel`、`email`（兼容字段，新界面不使用）、`url`（网址；图片卡片为图片槽位；名片为头像槽位）、`ssid`、`pass`、`wifi_enc`、`text`、`contact_count` 与 `contact[6]`（联系方式自定义字段，label/value）。
- 字段容量（含结尾 NUL）：title 37、name 37、org 61、role 33、tel 33、email 49、url 97、ssid 33、pass 65、text 161、contact label 25、contact value 65。
- 默认 4 张卡片：个人名片、联系方式、家中 WiFi、备注；旧版默认卡片与旧格式自定义卡片（`badge_card_v1_t`）在首次启动时自动迁移。

NVS 与分区：

- `badge` 命名空间：`count`、`sel`、`c0`…`c11`。
- `app_cfg` 命名空间：`screen_to`、`brightness`、`dt_date`、`dt_time`（0 关闭 / 1 24 小时 / 2 12 小时）、`dt_lunar`。
- `images` 分区：每槽 64 KB；图片为 176×176 RGB565 小端 61952 字节；头像为 96×128 RGB565 小端 24576 字节；槽位另有尺寸元数据。

接口 JSON（`/api/state` 及 BLE 同步的 `GET /api/state`）：

```json
{
  "selected": 0, "timeout": 30, "brightness": 80,
  "show_date": 1, "time_mode": 1, "show_lunar": 1,
  "count": 4,
  "cards": [
    {"type": 0, "title": "", "name": "张三", "org": "研发部", "role": "工程师",
     "url": "", "tel": "", "email": "", "ssid": "", "pass": "", "wifi_enc": "wpa", "text": "", "fields": []}
  ]
}
```

表单字段与 JSON 对应关系：`type`、`title`、`name`、`org`、`role`、`tel`、`email`、`url`、`ssid`、`pass`、`wifi_enc`（`wpa`/`wep`/`none`）、`text`，联系方式为 `fcount` 与 `flabel_<i>` / `fvalue_<i>`；保存卡片时可带 `index`（-1 表示新增）。

## 6. BLE 协议

- 广播名称：`FoloPassport-Mic`。
- UUID：服务 `5a1b0001-7c3e-4f2a-9b6d-1a2b3c4d5e6f`；控制特征（CTRL）`5a1b0002-…`；音频通知特征（AUDIO）`5a1b0003-…`。
- 连接参数：最小/最大连接间隔 6/12（×1.25 ms），最大 CE 长度 24；首选 MTU 512，MSYS 块 576。

### 6.1 工牌同步（CTRL 特征）

请求负载与热点 HTTP 接口语义一致：

- 请求分片（电脑 → 设备）：`@Q:<id>:<total>:<offset>:<payload>`
- 响应分片（设备 → 电脑）：`@A:<id>:<offset>:<payload>`
- 响应结束：`@Z:<id>`

`payload` 为 ASCII 文本：

```text
GET /api/state
POST /api/<path>\n<urlencoded form body>
```

- 单次请求负载上限 4096 字节；写帧不超过设备 CTRL 缓冲 240 字节，客户端按 MTU 动态计算每片内容长度（帧头约 26 字节），分片间隔约 12 ms。
- 支持路径：`GET /api/state`、`POST /api/card`、`/api/delete`、`/api/select`、`/api/settings`、`/api/time`。
- **不支持** 通过 BLE 上传/读取图片与头像，也不包含 `/api/image*` 接口，这些只能在热点 HTTP 模式完成。
- 客户端在连接握手（`GET /api/state`）成功后立即发送 `POST /api/time` 校时；失败不影响连接。
- 多设备：客户端把首次连接/选择的设备地址保存到 `config.json` 的 `device_address`；每次连接只匹配该地址，多台同名设备时弹窗选择（显示名称、地址、RSSI）。

### 6.2 语音输入（CTRL 特征 + AUDIO 通知）

- 设备处于语音输入模式时，CTRL 特征用于控制/状态文本与音频通道复用同一 BLE 服务。
- `vp_parse_cmd` 支持指令：`PING`、`TEXT:<文本>`、`MORE:<文本>`、`STATUS:<文本>`、`TRANS:<0|1>`（翻译开关同步）。
- 音频通过 AUDIO 通知特征以 ADPCM 帧上传（按 MTU 合并块，队列满丢弃并计数）。
- 进入语音模式时的连接处理：若当前连接未订阅 AUDIO 特征（即工牌同步连接），设备主动断开并重新广播等待语音端连入，同时通知语音状态机；若已订阅 AUDIO 特征（语音端已连上），保留连接并同步状态。客户端点「开始聆听」前也会自动断开持久的工牌蓝牙连接。
- 设备端不保存识别引擎与翻译引擎配置；翻译开关为会话级，连接时由客户端同步，设备双击上键切换后通过 `TRANS:1/0` 通知电脑，不回发确认以避免循环。

## 7. 热点 HTTP 接口

进入「热点模式」后设备启动 SoftAP：SSID `FoloBadge`，密码 `73915284`，地址 `http://192.168.4.1`。进入热点前会停止 BLE 广播，退出恢复。

| 方法 | 路径 | 参数/说明 |
| --- | --- | --- |
| GET | `/` | 内嵌手机网页（gzip） |
| GET | `/api/state` | 返回完整状态 JSON（见第 5 节） |
| POST | `/api/card` | 表单字段保存卡片；`index` 省略或 -1 为新增，返回 `{"ok":true,"index":N}` |
| POST | `/api/delete` | `index`；至少保留一张卡片 |
| POST | `/api/select` | `index`；切换当前显示卡片 |
| POST | `/api/settings` | 可含 `timeout`、`brightness`、`show_date`、`time_mode`、`show_lunar`，至少一项 |
| POST | `/api/time` | `epoch`（Unix 秒，合理范围 1704067200–4102444800） |
| GET | `/api/image?slot=N` | 读取槽位 RGB565 原始数据（按槽位元数据尺寸） |
| POST | `/api/image/begin` | `slot` 可选；`kind=avatar` 表示头像（默认图片）；返回分配的 `slot` |
| POST | `/api/image/chunk?slot=N&offset=M` | 请求体为二进制分块，每块不超过 2048 字节，按偏移顺序写入 |
| POST | `/api/image/end` | `slot`；校验长度完整后写入尺寸元数据（图片 176×176 / 头像 96×128） |

- 请求体上限约 3.5 KB（图片分块走二进制流，每块 2 KB）；上传总长度为图片 61952 字节、头像 24576 字节。
- 错误统一返回 `{"ok":false,"error":"..."}` 与 4xx/5xx 状态码。
- 客户端以该接口语义为基础做本地状态归一化、备份/恢复（JSON 备份含卡片、设置与图片槽位）。手机网页访问设备热点时需关闭移动数据自动切换，否则请求会失败。

## 8. 电脑客户端结构

| 模块 | 职责 |
| --- | --- |
| `gui.py` | tkinter 主界面：「工牌卡片」「语音输入」「设置」「烧录固件」「日志」；窗口自适应（窄窗口单栏 + 滚动条）；托盘常驻；事件队列回到主线程 |
| `badge_api.py` | 热点 HTTP 客户端、状态归一化、卡片默认值与表单字段、图片/头像裁剪与 RGB565 转换、圆角像素烘焙、备份/恢复、校时 |
| `badge_ble.py` | BLE 扫描/绑定/连接、`@Q/@A/@Z` 分片请求、持久连接与一次性会话、连接后自动校时 |
| `voice_bridge.py` | BLE 语音监听、录音拼接与 WAV 生成、识别→润色→翻译→粘贴流程、热键、托盘、配置读写 |
| `asr.py` | 本地 whisper.cpp 命令行与常驻 `whisper-server`（懒启动、动态 `audio_ctx`、空闲退出、失败回退）；中文提示词每次请求下发；OpenAI 兼容云端接口 |
| `asr_assets.py` / `asr_manager.py` | 预置模型与 CUDA 组件清单（URL、大小、SHA-256）、断点续传下载与校验、本地模型扫描/复用/导入、CUDA 组件解压安装 |
| `translate.py` | 翻译引擎调度：AI 翻译（复用润色接口，判断中英文方向）与 Whisper 离线翻译（非 turbo 模型、自动切换模型） |
| `polish.py` | 识别后润色（DeepSeek/OpenAI 兼容接口，失败保留原文） |
| `settings.py` | 配置加载/保存、whisper 工具目录探测与自动检测 |
| `flash.py` / `esptool_helper.py` | 固件烧录（esptool）与打包时内嵌的 esptool 助手 |
| `build_exe.py` | PyInstaller 单文件打包，内嵌图标与 esptool 助手 |
| `protocol.py` | BLE 名称与 UUID 常量 |

数据流：设备按住 OK 录音 → ADPCM 经 BLE 通知上传 → 客户端解码为 16 kHz 单声道 WAV → 识别（命令行/常驻服务/云端）→ 可选润色 → 可选翻译（仅输出译文）→ 自动粘贴或显示结果；设备端同步显示大/小文字结果。

## 9. 构建、测试与发布

- `tools/validate.sh --static`：`check_repo.py`（文档配对、链接、敏感内容等）+ 主机测试（工牌模型、网页资源、字体覆盖等）。
- `tools/validate.sh --firmware`：ESP-IDF 5.5.3 构建、合并镜像校验并归档到 `build/firmware/<sha256>/`；工牌固件输出到 `build/pc_badge/FoloToy-AI-Passport-full.bin`。
- `tools/gen_badge_web.py`：将 `assets/web/badge_editor.html` 压缩为 `main/badge_web_assets.c`（gzip 需小于 16 KB）。
- `tools/pc_badge/build_exe.py`：生成 `build/desktop-exe/FoloPassport-Badge.exe`（`--selfcheck` 自检）。
- `tools/make_asr_installer.py --variant tiny|full|both`：使用 Inno Setup 6 生成识别引擎安装器（默认输出到 `<仓库根>/release`，可用 `--whisper-dir`、`--out-dir` 覆盖）。
- 构建产物不纳入 git；发布时作为 Release 附件并附 SHA-256，模型与 CUDA 工具由客户端按官方来源下载并校验。
