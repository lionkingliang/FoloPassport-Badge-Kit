// main/app_ui.c —— 语音输入伴侣界面实现。
// 布局（240x320，圆角 30 屏幕，两种主模式）：
//   默认（录音）模式：顶栏连接状态+电量；中部小号圆形麦克风（录音脉动）；
//     状态行；底部卡片显示占位提示或错误；底部按键提示。
//   结果模式：收到识别文本后进入，文字框占据屏幕主要区域并一直保留，
//     仅当用户下键单击清屏后恢复默认模式。
//   文字框字号 16px（行高 21px）：约 12 字/行、9 行/页，可容纳 100+ 汉字。
#include "app_ui.h"
#include "bsp_battery.h"
#include "bsp_display.h"

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "lvgl.h"
#include "nvs.h"
#include <stdio.h>
#include <string.h>

LV_FONT_DECLARE(app_font_16);

#define UI_BG        0x0B1220
#define UI_PANEL     0x152233
#define UI_TEXT      0xF2F6FA
#define UI_MUTED     0x8FA3B8
#define UI_IDLE      0x2DB7A8
#define UI_REC       0xFF5A5F
#define UI_SEND      0xFFB547
#define UI_THINK     0x3E8ED0
#define UI_WAIT      0x5F7185
#define UI_OK        0x5BD68A
#define UI_CARD      0xF3EFE6
#define UI_INK       0x17202A
#define UI_PLACE     0x7C8794
#define UI_ERR_INK   0xB42318
#define UI_ERR_LIGHT 0xFF8A80

#define HINT_TEXT    "上键发送  下键清屏"
#define SHORT_RESULT_MAX_CHARS 35  // 不超过该字数的结果显示在初始界面小框，超过则进入大文字框模式
#define TIMEOUT_OPTION_COUNT 6
#define BRIGHTNESS_OPTION_COUNT 10
#define SETTING_ITEM_COUNT 2

// 熄屏时间选项（秒）：0 表示永不熄屏。
static const uint16_t k_timeout_secs[TIMEOUT_OPTION_COUNT] = {15, 30, 60, 120, 300, 0};
static const char *const k_timeout_names[TIMEOUT_OPTION_COUNT] = {
    "15 秒", "30 秒", "1 分钟", "2 分钟", "5 分钟", "永不"
};
// 屏幕亮度选项（百分比，10% 一档）。
static const uint8_t k_brightness_vals[BRIGHTNESS_OPTION_COUNT] = {
    10, 20, 30, 40, 50, 60, 70, 80, 90, 100
};

static SemaphoreHandle_t s_mux;
static lv_timer_t *s_timer;
static vp_ctl_t s_view;
static bool s_view_dirty;

static lv_obj_t *s_link_dot;
static lv_obj_t *s_link_label;
static lv_obj_t *s_batt_label;
static lv_obj_t *s_ring;
static lv_obj_t *s_mic;
static lv_obj_t *s_mic_cap;
static lv_obj_t *s_mic_arm;
static lv_obj_t *s_mic_base;
static lv_obj_t *s_status_label;
static lv_obj_t *s_card;
static lv_obj_t *s_card_label;
static lv_obj_t *s_hint_label;
static lv_obj_t *s_main_scr;
static lv_obj_t *s_settings_scr;
static lv_obj_t *s_setting_rows[SETTING_ITEM_COUNT];
static lv_obj_t *s_setting_names[SETTING_ITEM_COUNT];
static lv_obj_t *s_setting_values[SETTING_ITEM_COUNT];

// 设置与熄屏状态（跨任务读写用 volatile 标志，LVGL 操作统一在定时器里执行）
static volatile bool s_settings_open;
static volatile bool s_screen_off;
static uint32_t s_last_activity_ms;
static uint16_t s_screen_timeout_s = 30;
static int s_timeout_idx = 1;
static uint8_t s_brightness_pct = 80;
static int s_brightness_idx = 7;
static int s_setting_item;
static bool s_applied_settings_open;
static int s_applied_item = -1;
static int s_applied_timeout_idx = -1;
static int s_applied_brightness_idx = -1;
static uint8_t s_applied_brightness;

// 文本缓存：仅在变化时写入标签，减少重绘
static char s_cache_link[32];
static char s_cache_batt[16];
static char s_cache_status[200];
static int s_page_index;
static char s_page_buf[VP_RESULT_MAX];
static char s_cache_card[VP_RESULT_MAX];

static vp_state_t s_last_state = (vp_state_t)-1;
static bool s_last_result_mode;
static uint32_t s_state_since_ms;
static uint32_t s_tick;
static int s_batt_pct = -1;
static uint32_t s_batt_tick;
static uint32_t s_last_dot_color;
static uint32_t s_last_mic_color;

static lv_obj_t *mk_box(lv_obj_t *parent, int x, int y, int w, int h, uint32_t color,
                        int radius)
{
    lv_obj_t *o = lv_obj_create(parent);
    lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_size(o, w, h);
    lv_obj_set_style_radius(o, radius, 0);
    lv_obj_set_style_border_width(o, 0, 0);
    lv_obj_set_style_pad_all(o, 0, 0);
    lv_obj_set_style_shadow_width(o, 0, 0);
    lv_obj_set_style_bg_color(o, lv_color_hex(color), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    return o;
}

static lv_obj_t *mk_label(lv_obj_t *parent, int x, int y, int w, int h, uint32_t color,
                          lv_label_long_mode_t mode)
{
    lv_obj_t *l = lv_label_create(parent);
    lv_obj_set_pos(l, x, y);
    lv_obj_set_size(l, w, h);
    lv_obj_set_style_text_font(l, &app_font_16, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(color), 0);
    lv_label_set_long_mode(l, mode);
    lv_label_set_text(l, "");
    return l;
}

static void set_label_if_changed(lv_obj_t *label, char *cache, size_t cache_size,
                                 const char *text)
{
    if (!label || !text) return;
    if (strncmp(cache, text, cache_size) == 0) return;
    snprintf(cache, cache_size, "%s", text);
    lv_label_set_text(label, cache);
}

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

static void load_display_settings(void)
{
    uint16_t secs = 30;
    uint8_t bright = 80;
    nvs_handle_t h;
    if (nvs_open("app_cfg", NVS_READONLY, &h) == ESP_OK) {
        (void)nvs_get_u16(h, "screen_to", &secs);
        (void)nvs_get_u8(h, "brightness", &bright);
        nvs_close(h);
    }
    int idx = -1;
    for (int i = 0; i < TIMEOUT_OPTION_COUNT; i++) {
        if (k_timeout_secs[i] == secs) {
            idx = i;
            break;
        }
    }
    if (idx < 0) idx = 1;  // 默认 30 秒
    s_timeout_idx = idx;
    s_screen_timeout_s = k_timeout_secs[idx];

    int bidx = -1;
    for (int i = 0; i < BRIGHTNESS_OPTION_COUNT; i++) {
        if (k_brightness_vals[i] == bright) {
            bidx = i;
            break;
        }
    }
    if (bidx < 0) bidx = 7;  // 默认 80%
    s_brightness_idx = bidx;
    s_brightness_pct = k_brightness_vals[bidx];
}

static void save_nvs_u16(const char *key, uint16_t value)
{
    nvs_handle_t h;
    if (nvs_open("app_cfg", NVS_READWRITE, &h) == ESP_OK) {
        (void)nvs_set_u16(h, key, value);
        (void)nvs_commit(h);
        nvs_close(h);
    }
}

static void save_nvs_u8(const char *key, uint8_t value)
{
    nvs_handle_t h;
    if (nvs_open("app_cfg", NVS_READWRITE, &h) == ESP_OK) {
        (void)nvs_set_u8(h, key, value);
        (void)nvs_commit(h);
        nvs_close(h);
    }
}

static void build_settings_ui(void)
{
    lv_obj_t *scr = lv_obj_create(NULL);
    lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_bg_color(scr, lv_color_hex(UI_BG), 0);
    lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
    s_settings_scr = scr;

    lv_obj_t *title = mk_label(scr, 20, 26, 200, 28, UI_TEXT, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(title, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(title, "设置");

    static const char *const item_names[SETTING_ITEM_COUNT] = {"熄屏时间", "屏幕亮度"};
    for (int i = 0; i < SETTING_ITEM_COUNT; i++) {
        lv_obj_t *row = mk_box(scr, 14, 74 + i * 74, 212, 60, UI_CARD, 14);
        s_setting_rows[i] = row;
        s_setting_names[i] = mk_label(row, 16, 18, 104, 24, UI_INK, LV_LABEL_LONG_CLIP);
        lv_label_set_text(s_setting_names[i], item_names[i]);
        s_setting_values[i] = mk_label(row, 112, 18, 84, 24, UI_INK, LV_LABEL_LONG_CLIP);
        lv_obj_set_style_text_align(s_setting_values[i], LV_TEXT_ALIGN_RIGHT, 0);
        lv_label_set_text(s_setting_values[i], "");
    }

    lv_obj_t *hint1 = mk_label(scr, 10, 234, 220, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(hint1, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(hint1, "上/下键 选择项");

    lv_obj_t *hint2 = mk_label(scr, 10, 261, 220, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(hint2, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(hint2, "OK 键 切换值");

    lv_obj_t *hint3 = mk_label(scr, 10, 288, 220, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(hint3, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(hint3, "长按 OK 返回");
}

static void build_ui(void)
{
    lv_obj_t *scr = lv_obj_create(NULL);
    lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_bg_color(scr, lv_color_hex(UI_BG), 0);
    lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);

    // 顶栏
    s_link_dot = mk_box(scr, 30, 20, 10, 10, UI_WAIT, LV_RADIUS_CIRCLE);
    s_link_label = mk_label(scr, 46, 14, 110, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    s_batt_label = mk_label(scr, 160, 14, 50, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(s_batt_label, LV_TEXT_ALIGN_RIGHT, 0);

    // 小号圆形麦克风（中心 120,96，直径 64；录音时脉动光环）
    s_ring = mk_box(scr, 80, 56, 80, 80, UI_IDLE, LV_RADIUS_CIRCLE);
    lv_obj_set_style_bg_opa(s_ring, LV_OPA_20, 0);

    s_mic = mk_box(scr, 88, 64, 64, 64, UI_IDLE, LV_RADIUS_CIRCLE);
    s_mic_cap = mk_box(s_mic, 25, 11, 14, 25, UI_PANEL, 7);
    s_mic_arm = mk_box(s_mic, 30, 38, 4, 8, UI_PANEL, 2);
    s_mic_base = mk_box(s_mic, 21, 42, 22, 3, UI_PANEL, 2);

    // 状态行
    s_status_label = mk_label(scr, 16, 140, 208, 24, UI_TEXT, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_align(s_status_label, LV_TEXT_ALIGN_CENTER, 0);

    // 卡片（默认模式为底部小卡片；结果模式放大为屏幕主体文字框）
    s_card = mk_box(scr, 14, 172, 212, 110, UI_CARD, 16);
    s_card_label = mk_label(s_card, 10, 8, 192, 94, UI_PLACE, LV_LABEL_LONG_WRAP);

    // 底部提示
    s_hint_label = mk_label(scr, 10, 288, 220, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(s_hint_label, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(s_hint_label, HINT_TEXT);

    snprintf(s_cache_link, sizeof(s_cache_link), "%s", "");
    snprintf(s_cache_batt, sizeof(s_cache_batt), "%s", "");
    snprintf(s_cache_status, sizeof(s_cache_status), "%s", "");
    snprintf(s_cache_card, sizeof(s_cache_card), "%s", "");
    s_last_dot_color = 0xFFFFFFFFU;
    s_last_mic_color = 0xFFFFFFFFU;
    s_last_result_mode = false;
    s_page_index = 0;
    s_main_scr = scr;

    lv_screen_load(scr);
}

static void refresh_battery(void)
{
    if (s_batt_tick == 0) s_batt_pct = bsp_battery_soc();
    if (++s_batt_tick >= 20) s_batt_tick = 0;
    char buf[16];
    if (s_batt_pct >= 0 && s_batt_pct <= 100) {
        snprintf(buf, sizeof(buf), "%d%%", s_batt_pct);
    } else {
        snprintf(buf, sizeof(buf), "--");
    }
    set_label_if_changed(s_batt_label, s_cache_batt, sizeof(s_cache_batt), buf);
}

static const char *state_status_text(const vp_ctl_t *v, char *buf, size_t cap, uint32_t tick)
{
    switch (v->state) {
    case VP_ST_WAITING:
        return "等待电脑连接";
    case VP_ST_READY:
        return v->status[0] ? v->status : "按住 OK 说话";
    case VP_ST_RECORDING: {
        uint32_t sec = (tick - s_state_since_ms) / 1000;
        snprintf(buf, cap, "正在录音 %u:%02u", (unsigned)(sec / 60), (unsigned)(sec % 60));
        return buf;
    }
    case VP_ST_SENDING:
        return "正在发送...";
    case VP_ST_RECOGNIZING:
        return v->status[0] ? v->status : "等待电脑识别...";
    default:
        return "";
    }
}

// 结果模式：识别出文字后文字框成为主要显示区，直到用户清屏才恢复默认布局。
static void apply_layout(bool result_mode)
{
    if (result_mode) {
        lv_obj_add_flag(s_ring, LV_OBJ_FLAG_HIDDEN);
        lv_obj_add_flag(s_mic, LV_OBJ_FLAG_HIDDEN);
        lv_obj_set_pos(s_status_label, 16, 262);
        lv_obj_set_size(s_status_label, 208, 22);
        lv_obj_set_pos(s_card, 10, 40);
        lv_obj_set_size(s_card, 220, 216);
        lv_obj_set_pos(s_card_label, 10, 8);
        lv_obj_set_size(s_card_label, 200, 200);
    } else {
        lv_obj_remove_flag(s_ring, LV_OBJ_FLAG_HIDDEN);
        lv_obj_remove_flag(s_mic, LV_OBJ_FLAG_HIDDEN);
        lv_obj_set_pos(s_status_label, 16, 140);
        lv_obj_set_size(s_status_label, 208, 24);
        lv_obj_set_pos(s_card, 14, 172);
        lv_obj_set_size(s_card, 212, 110);
        lv_obj_set_pos(s_card_label, 10, 8);
        lv_obj_set_size(s_card_label, 192, 94);
    }
}

static void refresh_view(void)
{
    if (!bsp_lvgl_lock(5)) return;
    vp_ctl_t v;
    int page_index;
    if (!s_mux || xSemaphoreTake(s_mux, pdMS_TO_TICKS(5)) != pdTRUE) {
        bsp_lvgl_unlock();
        return;
    }
    v = s_view;
    page_index = s_page_index;
    const bool dirty = s_view_dirty;
    s_view_dirty = false;
    xSemaphoreGive(s_mux);

    // 熄屏计时：录音/发送/识别期间保持亮屏；设置页与主界面同样的空闲超时。
    const uint32_t now = now_ms();
    const bool busy = (v.state == VP_ST_RECORDING || v.state == VP_ST_SENDING ||
                       v.state == VP_ST_RECOGNIZING);
    if (busy && !s_screen_off) s_last_activity_ms = now;
    if (!s_screen_off && s_screen_timeout_s > 0 && !busy &&
        (now - s_last_activity_ms) >= (uint32_t)s_screen_timeout_s * 1000u) {
        s_screen_off = true;
    }
    const uint8_t backlight = s_screen_off ? 0 : s_brightness_pct;
    if (backlight != s_applied_brightness) {
        s_applied_brightness = backlight;
        bsp_display_backlight(backlight);
    }

    // 设置界面切换与设置项文字/高亮刷新。
    if (s_settings_open != s_applied_settings_open) {
        s_applied_settings_open = s_settings_open;
        lv_screen_load(s_settings_open ? s_settings_scr : s_main_scr);
        s_cache_status[0] = '\0';
        s_cache_card[0] = '\0';
        s_applied_item = -1;
        s_applied_timeout_idx = -1;
        s_applied_brightness_idx = -1;
    }
    if (s_settings_open && (s_setting_item != s_applied_item ||
                            s_timeout_idx != s_applied_timeout_idx ||
                            s_brightness_idx != s_applied_brightness_idx)) {
        const int sel = s_setting_item;
        s_applied_item = sel;
        s_applied_timeout_idx = s_timeout_idx;
        s_applied_brightness_idx = s_brightness_idx;
        lv_label_set_text(s_setting_values[0], k_timeout_names[s_timeout_idx]);
        char bbuf[16];
        snprintf(bbuf, sizeof(bbuf), "%u%%", (unsigned)k_brightness_vals[s_brightness_idx]);
        lv_label_set_text(s_setting_values[1], bbuf);
        for (int i = 0; i < SETTING_ITEM_COUNT; i++) {
            const bool active = (i == sel);
            lv_obj_set_style_bg_color(s_setting_rows[i],
                                      lv_color_hex(active ? 0xDCE8FF : UI_CARD), 0);
            lv_obj_set_style_text_color(s_setting_names[i],
                                        lv_color_hex(active ? 0x1D4ED8 : 0x52627A), 0);
            lv_obj_set_style_text_color(s_setting_values[i],
                                        lv_color_hex(active ? 0x1D4ED8 : 0x52627A), 0);
        }
    }

    // 录音/发送瞬间显示录音界面；结果超过 35 字时进入大文字框模式，
    // 35 字以内显示在初始界面小框；初始无结果且无错误时不显示文字框。
    const int result_chars = vp_utf8_char_count(v.result);
    const bool big_mode = (v.result[0] != '\0') && result_chars > SHORT_RESULT_MAX_CHARS &&
                          v.state != VP_ST_RECORDING && v.state != VP_ST_SENDING;
    const bool mode_changed = big_mode != s_last_result_mode;
    if (mode_changed) {
        s_last_result_mode = big_mode;
        apply_layout(big_mode);
        s_cache_status[0] = '\0';
        s_cache_card[0] = '\0';
    }

    if (dirty || mode_changed || v.state != s_last_state) {
        if (v.state != s_last_state) {
            s_last_state = v.state;
            s_state_since_ms = lv_tick_get();
        }

        // 连接状态点与文字
        uint32_t dot_color = v.connected ? UI_OK : UI_WAIT;
        if (dot_color != s_last_dot_color) {
            s_last_dot_color = dot_color;
            lv_obj_set_style_bg_color(s_link_dot, lv_color_hex(dot_color), 0);
        }
        set_label_if_changed(s_link_label, s_cache_link, sizeof(s_cache_link),
                             v.connected ? "已连接电脑" : "等待连接");

        // 状态行
        char sbuf[48];
        const char *status;
        uint32_t status_color = UI_TEXT;
        int page_total = 1;
        if (big_mode) {
            page_total = vp_text_page_count(v.result);
            if (page_index >= page_total) page_index = 0;
            if (v.error[0]) {
                status = v.error;
                status_color = UI_ERR_LIGHT;
            } else if (v.state == VP_ST_RECOGNIZING) {
                status = v.status[0] ? v.status : "等待电脑识别...";
                status_color = UI_SEND;
            } else if (page_total > 1) {
                snprintf(sbuf, sizeof(sbuf), "%d/%d 双击下键翻页",
                         page_index + 1, page_total);
                status = sbuf;
            } else {
                status = v.status;
            }
        } else {
            status = state_status_text(&v, sbuf, sizeof(sbuf), lv_tick_get());
            if (v.state == VP_ST_RECORDING) status_color = UI_REC;
            else if (v.state == VP_ST_SENDING || v.state == VP_ST_RECOGNIZING) {
                status_color = UI_SEND;
            }
        }
        set_label_if_changed(s_status_label, s_cache_status, sizeof(s_cache_status), status);
        lv_obj_set_style_text_color(s_status_label, lv_color_hex(status_color), 0);

        // 卡片：大框模式按页显示文本；否则仅在有错误或短结果(≤35字)时显示小框。
        const bool has_short_result =
            v.result[0] != '\0' && result_chars <= SHORT_RESULT_MAX_CHARS;
        const bool show_card = big_mode || v.error[0] != '\0' || has_short_result;
        const char *card_text = "";
        uint32_t card_color = UI_INK;
        if (show_card) {
            if (big_mode && !v.error[0]) {
                vp_text_page_get(v.result, page_index, s_page_buf, sizeof(s_page_buf), NULL);
                card_text = s_page_buf;
                card_color = UI_INK;
            } else if (v.error[0]) {
                card_text = v.error;
                card_color = UI_ERR_INK;
            } else {
                card_text = v.result;
                card_color = UI_INK;
            }
        }
        if (show_card) {
            lv_obj_remove_flag(s_card, LV_OBJ_FLAG_HIDDEN);
            set_label_if_changed(s_card_label, s_cache_card, sizeof(s_cache_card), card_text);
            lv_obj_set_style_text_color(s_card_label, lv_color_hex(card_color), 0);
        } else {
            lv_obj_add_flag(s_card, LV_OBJ_FLAG_HIDDEN);
        }
    }

    if (!big_mode) {
        // 麦克风颜色与录音脉动光环（每帧更新）
        uint32_t mic_color = UI_WAIT;
        if (v.state == VP_ST_READY) mic_color = UI_IDLE;
        else if (v.state == VP_ST_RECORDING) mic_color = UI_REC;
        else if (v.state == VP_ST_SENDING) mic_color = UI_SEND;
        else if (v.state == VP_ST_RECOGNIZING) mic_color = UI_THINK;
        if (mic_color != s_last_mic_color) {
            s_last_mic_color = mic_color;
            lv_obj_set_style_bg_color(s_mic, lv_color_hex(mic_color), 0);
        }

        int ring = 76;
        lv_opa_t ring_opa = LV_OPA_20;
        if (v.state == VP_ST_RECORDING) {
            int phase = (int)(s_tick % 8);
            int delta = (phase < 4 ? phase : 8 - phase) * 2;
            ring = 76 + delta;
            ring_opa = LV_OPA_40;
        }
        lv_obj_set_size(s_ring, ring, ring);
        lv_obj_set_pos(s_ring, 120 - ring / 2, 96 - ring / 2);
        lv_obj_set_style_bg_opa(s_ring, ring_opa, 0);
        lv_obj_set_style_bg_color(s_ring, lv_color_hex(mic_color), 0);
    }
    s_tick++;

    refresh_battery();
    bsp_lvgl_unlock();
}

static void ui_timer(lv_timer_t *timer)
{
    (void)timer;
    refresh_view();
}

void app_ui_init(void)
{
    s_mux = xSemaphoreCreateMutex();
    vp_ctl_init(&s_view);
    s_view_dirty = true;
    load_display_settings();
    s_last_activity_ms = now_ms();
    s_settings_open = false;
    s_screen_off = false;
    s_setting_item = 0;
    s_applied_settings_open = false;
    s_applied_item = -1;
    s_applied_timeout_idx = -1;
    s_applied_brightness_idx = -1;
    s_applied_brightness = 0;
    build_ui();
    build_settings_ui();
    s_timer = lv_timer_create(ui_timer, 100, NULL);
}

void app_ui_set_view(const vp_ctl_t *ctl)
{
    if (!ctl) return;
    if (s_mux) xSemaphoreTake(s_mux, portMAX_DELAY);
    if (strncmp(s_view.result, ctl->result, sizeof(s_view.result)) != 0) {
        s_page_index = 0;
    }
    s_view = *ctl;
    s_view_dirty = true;
    if (!s_screen_off) s_last_activity_ms = now_ms();
    if (s_mux) xSemaphoreGive(s_mux);
}

void app_ui_next_page(void)
{
    if (!s_mux) return;
    xSemaphoreTake(s_mux, portMAX_DELAY);
    const int total = vp_text_page_count(s_view.result);
    if (total > 1) {
        s_page_index = (s_page_index + 1) % total;
        s_view_dirty = true;
    }
    xSemaphoreGive(s_mux);
}

bool app_ui_settings_open(void)
{
    return s_settings_open;
}

void app_ui_settings_open_view(void)
{
    s_settings_open = true;
    s_last_activity_ms = now_ms();
}

void app_ui_settings_close_view(void)
{
    s_settings_open = false;
    s_last_activity_ms = now_ms();
}

void app_ui_settings_select(int delta)
{
    int item = s_setting_item + delta;
    if (item < 0) item = SETTING_ITEM_COUNT - 1;
    if (item >= SETTING_ITEM_COUNT) item = 0;
    s_setting_item = item;
    s_last_activity_ms = now_ms();
}

void app_ui_settings_change(void)
{
    if (s_setting_item == 0) {
        int idx = s_timeout_idx + 1;
        if (idx >= TIMEOUT_OPTION_COUNT) idx = 0;
        s_timeout_idx = idx;
        s_screen_timeout_s = k_timeout_secs[idx];
        save_nvs_u16("screen_to", s_screen_timeout_s);
    } else {
        int idx = s_brightness_idx + 1;
        if (idx >= BRIGHTNESS_OPTION_COUNT) idx = 0;
        s_brightness_idx = idx;
        s_brightness_pct = k_brightness_vals[idx];
        save_nvs_u8("brightness", s_brightness_pct);
    }
    s_last_activity_ms = now_ms();
}

bool app_ui_screen_is_off(void)
{
    return s_screen_off;
}

void app_ui_wake_screen(void)
{
    s_screen_off = false;
    s_last_activity_ms = now_ms();
}
