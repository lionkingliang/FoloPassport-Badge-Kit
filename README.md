# FoloPassport 语音输入伴侣

[语音识别模型与工具链指南（中文）](README.VOICE_MODELS_ZH.md) | [Voice Recognition Models Guide (English)](README.VOICE_MODELS.md)

本分支实现一个基于 FoloPassport 硬件的 BLE 语音输入伴侣：

- **设备端（ESP32-C3 固件，`main/`）**：按住 OK 录音（0.5 秒门槛，短按不传输）、松开实时经 BLE 上传 ADPCM 音频；上键发送（模拟回车）、长按断开；下键清屏、双击翻页、长按撤销；双击 OK 进入设置（熄屏时间、屏幕亮度）；识别结果以大/小文字框显示。
- **电脑端（`tools/pc_bridge/`，Python + tkinter）**：接收 BLE 音频并解码 WAV，调用本地 whisper.cpp 识别（简体引导 + 繁转简），可选 DeepSeek 兼容接口润色（支持专业词/热词表），自动粘贴到当前窗口，支持上键回车发送与长按下键 Ctrl+Z 撤销；提供固件烧录页、托盘后台常驻与单实例激活。

## 文档

- 语音识别模型与 whisper.cpp 工具链（位置、模型、管理、复用）：[中文](README.VOICE_MODELS_ZH.md) / [English](README.VOICE_MODELS.md)
- 开发与验证规范：[AGENTS.md](AGENTS.md) / [AGENTS.zh_CN.md](AGENTS.zh_CN.md)
- 文档索引：[docs/README.md](docs/README.md)

## 快速开始

1. 设备开机并连接电脑；
2. 运行 `tools\pc_bridge\start_gui.bat`（无黑窗）；
3. 在客户端点击「开始聆听」，之后按住设备 OK 说话、松开即可自动识别并粘贴；
4. 关闭窗口会隐藏到系统托盘继续在后台保持连接；再次运行启动脚本可唤回窗口。
