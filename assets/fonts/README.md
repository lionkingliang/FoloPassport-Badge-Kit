<p align="right"><a href="README.zh_CN.md">简体中文</a> · <strong>English</strong></p>

# Fonts

This directory holds the Chinese UI font used by the XiaoBan voice companion application.

| File | Purpose | Source / license |
| --- | --- | --- |
| `NotoSansSC-Regular.otf` | Source font used for subsetting | Noto Sans SC (Google / Adobe), SIL Open Font License 1.1 |
| `app_font_16.c` | Generated LVGL font (`app_font_16`), 16 px, 4 bpp, uncompressed | Generated from the OTF above by `tools/gen_cjk_font.py` |
| `charset_gb2312.txt` | Character inventory used for generation | Printable ASCII + GB2312 double-byte area + common CJK punctuation / full-width forms |

## Regenerate

Requires Node.js and `lv_font_conv` 1.5.2 (for example via `npx lv_font_conv@1.5.2 --help`):

```bash
python3 tools/gen_cjk_font.py
```

The font is compiled into the application by `main/CMakeLists.txt` and selected explicitly on every label in `main/app_ui.c`. Missing glyphs render with the LVGL placeholder box (`CONFIG_LV_USE_FONT_PLACEHOLDER=y`) instead of silently disappearing.
