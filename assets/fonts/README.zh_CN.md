<p align="right"><strong>简体中文</strong> · <a href="README.md">English</a></p>

# 字库资源（Fonts）

本目录存放「小伴」AI 语音伙伴应用使用的中文界面字库。

| 文件 | 用途 | 来源 / 许可 |
| --- | --- | --- |
| `NotoSansSC-Regular.otf` | 用于生成子集的源字体 | Noto Sans SC（Google / Adobe），SIL Open Font License 1.1 |
| `app_font_16.c` | 生成的 LVGL 字体（`app_font_16`），16 px，4 bpp，未压缩 | 由 `tools/gen_cjk_font.py` 从上面的 OTF 生成 |
| `charset_gb2312.txt` | 生成时使用的字符清单 | 可打印 ASCII + GB2312 双字节区 + 常用中文标点与全角符号 |

## 重新生成

需要 Node.js 与 `lv_font_conv` 1.5.2（例如 `npx lv_font_conv@1.5.2 --help` 可用）：

```bash
python3 tools/gen_cjk_font.py
```

字库由 `main/CMakeLists.txt` 编译进应用，并在 `main/app_ui.c` 中对每个标签显式选择该字体。缺失字形会显示 LVGL 占位框（`CONFIG_LV_USE_FONT_PLACEHOLDER=y`），不会静默消失。
