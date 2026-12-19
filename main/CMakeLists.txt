idf_component_register(
    SRCS "main.c"
         "app_logic.c"
         "app_ui.c"
         "ble_bridge.c"
         "voice_capture.c"
    INCLUDE_DIRS "."
    REQUIRES bsp bt esp_timer nvs_flash
)

# 本应用的中文界面字库：16 px、4 bpp、覆盖 ASCII + GB2312 汉字与符号
# （生成方式见 tools/gen_cjk_font.py 与 assets/fonts/README.md）。
target_sources(${COMPONENT_LIB} PRIVATE
    "${CMAKE_CURRENT_LIST_DIR}/../assets/fonts/app_font_16.c"
)
