idf_component_register(
    SRCS "main.c"
         "app_logic.c"
         "app_ui.c"
         "badge_model.c"
         "badge_sync.c"
         "badge_sync_proto.c"
         "badge_web_assets.c"
         "badge_store.c"
         "ble_bridge.c"
         "image_store.c"
         "voice_capture.c"
         "web_hotspot.c"
    INCLUDE_DIRS "."
    REQUIRES bsp bt esp_timer nvs_flash esp_wifi esp_netif esp_event esp_http_server esp_partition
)

# 本应用的中文界面字库：16 px、4 bpp、覆盖 ASCII + GB2312 汉字与符号
# （生成方式见 tools/gen_cjk_font.py 与 assets/fonts/README.md）。
target_sources(${COMPONENT_LIB} PRIVATE
    "${CMAKE_CURRENT_LIST_DIR}/../assets/fonts/app_font_16.c"
)
