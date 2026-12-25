// main/app_ui.c —— 设备界面实现（工牌主界面 / 功能页 / 热点模式 / 语音输入 / 设置）。
// 240x320 圆角屏幕，全部中文文案使用 app_font_16（16px，覆盖 ASCII + GB2312）。
// 刷新由内部 100ms lv_timer 驱动：全局熄屏/亮度逻辑 + 当前屏幕的增量刷新。
#include "app_ui.h"
#include "badge_model.h"
#include "badge_store.h"
#include "image_store.h"
#include "bsp_battery.h"
#include "bsp_display.h"

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "lvgl.h"
#include "nvs.h"
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
#include <time.h>

LV_FONT_DECLARE(app_font_16);

#define UI_BG        0x0B1220
#define UI_BG_BADGE  0x101826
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
#define UI_PAPER     0xF7F2E8
#define UI_INK       0x17202A
#define UI_INK_SOFT  0x5E6E82
#define UI_PLACE     0x7C8794
#define UI_ERR_INK   0xB42318
#define UI_ERR_LIGHT 0xFF8A80
#define UI_ACCENT_TEAL   0x1F8A70
#define UI_ACCENT_BLUE   0x2F6FED
#define UI_ACCENT_ORANGE 0xC96A1B
#define UI_ACCENT_PURPLE 0x6A4BC4
#define UI_ACCENT_GRAY   0x5B6B7F
#define UI_ACCENT_VIOLET 0x8B5CF6

#define HINT_TEXT    "上键发送  下键清屏"
#define SHORT_RESULT_MAX_CHARS 35  // 不超过该字数的结果显示在初始界面小框，超过则进入大文字框模式
#define TIMEOUT_OPTION_COUNT 6
#define BRIGHTNESS_OPTION_COUNT 10
#define SETTING_ITEM_COUNT 2
#define MENU_ITEM_COUNT 3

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

// ---- 语音输入界面对象 ----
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

// ---- 工牌主界面对象（新版精简工牌：深墨绿全屏；无外框 / 类型角标 / 序号 / 标题 / 底部提示）----
#define UI_BADGE_BG     0x0C2A26
#define UI_BADGE_BG_BOT 0x061815
#define UI_BADGE_INK    0xF5FBF8
#define UI_BADGE_SOFT   0x9FC2B8
#define UI_BADGE_GOLD   0xE7C57A
#define UI_BADGE_PLACE  0x1A463E
#define UI_BADGE_MUTED  0x6F958B
#define UI_BADGE_TIME   0xDDE9E5

// 日期时间显示配置（NVS app_cfg：dt_date / dt_time / dt_lunar）
static bool s_dt_show_date = true;
static uint8_t s_dt_time_mode = BADGE_TIME_MODE_24H;
static bool s_dt_show_lunar = true;
static bool s_badge_dt_dirty = true;
static int64_t s_badge_last_epoch = -1;
static lv_obj_t *s_badge_dt_date;
static lv_obj_t *s_badge_dt_time;
static lv_obj_t *s_badge_dt_lunar;

static lv_obj_t *s_badge_scr;
static lv_obj_t *s_badge_batt_fill;
static int s_badge_batt_pct = -1;
static lv_obj_t *s_badge_media;
static lv_obj_t *s_badge_media_img;
static lv_obj_t *s_badge_media_ph;
static lv_image_dsc_t s_badge_img_dsc;
static uint32_t s_badge_img_handle;
static int s_badge_img_slot = -1;
static lv_obj_t *s_badge_name;
static lv_obj_t *s_badge_bar;
static lv_obj_t *s_badge_dept;
static lv_obj_t *s_badge_role;
static lv_obj_t *s_badge_ckey[BADGE_CONTACT_MAX_FIELDS];
static lv_obj_t *s_badge_cval[BADGE_CONTACT_MAX_FIELDS];
static lv_obj_t *s_badge_main;
static lv_obj_t *s_badge_sub;
static lv_obj_t *s_badge_text;
static uint32_t s_badge_applied_version;
static uint8_t s_badge_applied_type = 0xFF;

// ---- 功能页对象 ----
static lv_obj_t *s_menu_scr;
static lv_obj_t *s_menu_rows[MENU_ITEM_COUNT];
static lv_obj_t *s_menu_strips[MENU_ITEM_COUNT];
static lv_obj_t *s_menu_titles[MENU_ITEM_COUNT];
static lv_obj_t *s_menu_subs[MENU_ITEM_COUNT];
static lv_obj_t *s_menu_batt;
static volatile int s_menu_sel;
static int s_applied_menu_sel = -1;
static char s_cache_menu_batt[16];

// ---- 热点模式页面对象 ----
static lv_obj_t *s_hot_scr;
static lv_obj_t *s_hot_status;
static lv_obj_t *s_hot_ssid;
static lv_obj_t *s_hot_pass;
static lv_obj_t *s_hot_url;
static lv_obj_t *s_hot_batt;
static char s_hot_info_ssid[33];
static char s_hot_info_pass[65];
static char s_hot_info_url[32];
static char s_hot_info_status[48];
static bool s_hot_info_running;
static bool s_hot_dirty = true;
static char s_cache_hot_batt[16];
static char s_cache_hot_status[48];
static char s_cache_hot_ssid[64];
static char s_cache_hot_pass[96];
static char s_cache_hot_url[64];

// ---- 屏幕与设置状态（跨任务读写用 volatile 标志，LVGL 操作统一在定时器里执行）----
static volatile app_screen_t s_screen = APP_SCREEN_BADGE;
static app_screen_t s_applied_screen = (app_screen_t)-1;
static volatile bool s_screen_off;
static volatile uint32_t s_last_activity_ms;
static volatile uint16_t s_screen_timeout_s = 30;
static volatile int s_timeout_idx = 1;
static volatile uint8_t s_brightness_pct = 80;
static volatile int s_brightness_idx = 7;
static volatile int s_setting_item;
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
static char s_cache_hint[32];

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

static lv_obj_t *mk_screen(uint32_t bg)
{
    lv_obj_t *scr = lv_obj_create(NULL);
    lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_bg_color(scr, lv_color_hex(bg), 0);
    lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);
    return scr;
}

static void badge_widget_show(lv_obj_t *o, bool show)
{
    if (!o) return;
    if (show) lv_obj_remove_flag(o, LV_OBJ_FLAG_HIDDEN);
    else lv_obj_add_flag(o, LV_OBJ_FLAG_HIDDEN);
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

// ---------- 设置与熄屏 ----------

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

    uint8_t dt_date = 1;
    uint8_t dt_time = BADGE_TIME_MODE_24H;
    uint8_t dt_lunar = 1;
    if (nvs_open("app_cfg", NVS_READONLY, &h) == ESP_OK) {
        (void)nvs_get_u8(h, "dt_date", &dt_date);
        (void)nvs_get_u8(h, "dt_time", &dt_time);
        (void)nvs_get_u8(h, "dt_lunar", &dt_lunar);
        nvs_close(h);
    }
    if (!badge_time_mode_valid(dt_time)) dt_time = BADGE_TIME_MODE_24H;
    s_dt_show_date = dt_date != 0;
    s_dt_time_mode = dt_time;
    s_dt_show_lunar = dt_lunar != 0;
    s_badge_dt_dirty = true;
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

uint16_t app_ui_screen_timeout(void)
{
    return s_screen_timeout_s;
}

uint8_t app_ui_brightness(void)
{
    return s_brightness_pct;
}

void app_ui_set_screen_timeout(uint16_t secs)
{
    int idx = -1;
    for (int i = 0; i < TIMEOUT_OPTION_COUNT; i++) {
        if (k_timeout_secs[i] == secs) {
            idx = i;
            break;
        }
    }
    if (idx < 0) return;
    s_timeout_idx = idx;
    s_screen_timeout_s = k_timeout_secs[idx];
    save_nvs_u16("screen_to", s_screen_timeout_s);
    s_last_activity_ms = now_ms();
}

void app_ui_set_brightness(uint8_t pct)
{
    int idx = -1;
    for (int i = 0; i < BRIGHTNESS_OPTION_COUNT; i++) {
        if (k_brightness_vals[i] == pct) {
            idx = i;
            break;
        }
    }
    if (idx < 0) return;
    s_brightness_idx = idx;
    s_brightness_pct = k_brightness_vals[idx];
    save_nvs_u8("brightness", s_brightness_pct);
    s_last_activity_ms = now_ms();
}

bool app_ui_show_date(void)
{
    return s_dt_show_date;
}

uint8_t app_ui_time_mode(void)
{
    return s_dt_time_mode;
}

bool app_ui_show_lunar(void)
{
    return s_dt_show_lunar;
}

void app_ui_set_datetime_display(bool show_date, uint8_t time_mode, bool show_lunar)
{
    if (!badge_time_mode_valid(time_mode)) time_mode = BADGE_TIME_MODE_24H;
    s_dt_show_date = show_date;
    s_dt_time_mode = time_mode;
    s_dt_show_lunar = show_lunar;
    save_nvs_u8("dt_date", show_date ? 1 : 0);
    save_nvs_u8("dt_time", time_mode);
    save_nvs_u8("dt_lunar", show_lunar ? 1 : 0);
    s_badge_dt_dirty = true;
    if (!s_screen_off) s_last_activity_ms = now_ms();
}

void app_ui_set_time_epoch(int64_t epoch)
{
    // 合理范围：2024-01-01 ~ 2100-01-01（同时避免将明显错误的时间写入系统时钟）。
    if (epoch < 1704067200LL || epoch > 4102444800LL) return;
    struct timeval tv;
    tv.tv_sec = (time_t)epoch;
    tv.tv_usec = 0;
    settimeofday(&tv, NULL);
    s_badge_dt_dirty = true;
}

// ---------- 构建界面 ----------

static void build_settings_ui(void)
{
    lv_obj_t *scr = mk_screen(UI_BG);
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

// 工牌主界面：新版精简全屏工牌。仅保留右上角极简电量，其余按卡片类型展示内容。
static void build_badge_ui(void)
{
    lv_obj_t *scr = mk_screen(UI_BADGE_BG);
    s_badge_scr = scr;
    lv_obj_set_style_bg_color(scr, lv_color_hex(UI_BADGE_BG), 0);
    lv_obj_set_style_bg_grad_color(scr, lv_color_hex(UI_BADGE_BG_BOT), 0);
    lv_obj_set_style_bg_grad_dir(scr, LV_GRAD_DIR_VER, 0);

    // 左上角日期时间状态区（两行；全部关闭时不显示）
    s_badge_dt_date = mk_label(scr, 16, 8, 84, 22, UI_BADGE_TIME, LV_LABEL_LONG_CLIP);
    s_badge_dt_time = mk_label(scr, 104, 8, 94, 22, UI_BADGE_TIME, LV_LABEL_LONG_CLIP);
    s_badge_dt_lunar = mk_label(scr, 16, 30, 200, 22, UI_BADGE_GOLD, LV_LABEL_LONG_CLIP);
    lv_label_set_text(s_badge_dt_date, "");
    lv_label_set_text(s_badge_dt_time, "");
    lv_label_set_text(s_badge_dt_lunar, "");
    lv_obj_add_flag(s_badge_dt_date, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(s_badge_dt_time, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(s_badge_dt_lunar, LV_OBJ_FLAG_HIDDEN);

    // 右上角极简电量图标（右移，避开日期时间）
    lv_obj_t *batt = mk_box(scr, 200, 12, 27, 16, UI_BADGE_SOFT, 1);
    lv_obj_set_style_bg_opa(batt, LV_OPA_20, 0);
    lv_obj_t *nub = mk_box(scr, 228, 16, 3, 7, UI_BADGE_SOFT, 1);
    lv_obj_set_style_bg_opa(nub, LV_OPA_40, 0);
    s_badge_batt_fill = mk_box(scr, 203, 15, 20, 10, UI_BADGE_INK, 2);
    lv_obj_set_style_bg_opa(s_badge_batt_fill, LV_OPA_80, 0);
    lv_obj_add_flag(s_badge_batt_fill, LV_OBJ_FLAG_HIDDEN);

    // 公共媒体容器：个人名片大头照（96x128）或图片卡片（176x176）。
    // 不启用 clip_corner：LVGL 的圆角裁剪会为图片子对象创建整块 ARGB8888 图层
    // （176x176x4 ≈ 121KB），在常驻 BLE + 预初始化音频后内部堆无法满足，
    // 分配失败会让 LVGL 渲染循环重试并饿死 IDLE，触发看门狗冻屏。
    s_badge_media = mk_box(scr, 32, 72, BADGE_IMAGE_SIZE, BADGE_IMAGE_SIZE, UI_BADGE_PLACE, 20);
    s_badge_media_img = lv_image_create(s_badge_media);
    lv_obj_remove_flag(s_badge_media_img, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_pos(s_badge_media_img, 0, 0);
    lv_obj_add_flag(s_badge_media_img, LV_OBJ_FLAG_HIDDEN);
    s_badge_media_ph = mk_label(s_badge_media, 0, 76, BADGE_IMAGE_SIZE, 24, UI_BADGE_MUTED,
                                LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(s_badge_media_ph, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(s_badge_media_ph, "");
    lv_obj_add_flag(s_badge_media, LV_OBJ_FLAG_HIDDEN);

    // 个人名片：左大头照，右姓名 / 部门 / 岗位
    s_badge_name = mk_label(scr, 128, 126, 104, 24, UI_BADGE_INK, LV_LABEL_LONG_DOT);
    s_badge_bar = mk_box(scr, 128, 158, 26, 2, UI_BADGE_GOLD, 1);
    s_badge_dept = mk_label(scr, 128, 170, 104, 24, UI_BADGE_INK, LV_LABEL_LONG_DOT);
    s_badge_role = mk_label(scr, 128, 198, 104, 24, UI_BADGE_SOFT, LV_LABEL_LONG_DOT);

    // 联系方式：自定义字段（字段名金色 + 内容白色；6 项全展示时行距 41px）
    for (int i = 0; i < BADGE_CONTACT_MAX_FIELDS; i++) {
        const int y = 56 + i * 41;
        s_badge_ckey[i] = mk_label(scr, 24, y, 200, 20, UI_BADGE_GOLD, LV_LABEL_LONG_DOT);
        s_badge_cval[i] = mk_label(scr, 24, y + 19, 200, 22, UI_BADGE_INK, LV_LABEL_LONG_DOT);
    }

    // 网址 / 电话 / WiFi：居中主文本与副文本；文本：整屏正文
    s_badge_main = mk_label(scr, 20, 144, 200, 72, UI_BADGE_INK, LV_LABEL_LONG_WRAP);
    lv_obj_set_style_text_align(s_badge_main, LV_TEXT_ALIGN_CENTER, 0);
    s_badge_sub = mk_label(scr, 20, 184, 200, 24, UI_BADGE_SOFT, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_align(s_badge_sub, LV_TEXT_ALIGN_CENTER, 0);
    s_badge_text = mk_label(scr, 22, 64, 196, 232, UI_BADGE_INK, LV_LABEL_LONG_WRAP);
    lv_obj_set_style_text_line_space(s_badge_text, 4, 0);

    badge_widget_show(s_badge_name, false);
    badge_widget_show(s_badge_bar, false);
    badge_widget_show(s_badge_dept, false);
    badge_widget_show(s_badge_role, false);
    for (int i = 0; i < BADGE_CONTACT_MAX_FIELDS; i++) {
        badge_widget_show(s_badge_ckey[i], false);
        badge_widget_show(s_badge_cval[i], false);
    }
    badge_widget_show(s_badge_main, false);
    badge_widget_show(s_badge_sub, false);
    badge_widget_show(s_badge_text, false);
}

// 功能页：语音输入 / 热点模式 / 设置 三个平级入口。
static void build_menu_ui(void)
{
    lv_obj_t *scr = mk_screen(UI_BG_BADGE);
    s_menu_scr = scr;

    lv_obj_t *title = mk_label(scr, 20, 24, 200, 28, UI_TEXT, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(title, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(title, "功能");
    s_menu_batt = mk_label(scr, 172, 14, 50, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(s_menu_batt, LV_TEXT_ALIGN_RIGHT, 0);

    static const char *const titles[MENU_ITEM_COUNT] = {"语音输入", "热点模式", "设置"};
    static const char *const subs[MENU_ITEM_COUNT] = {
        "BLE 麦克风 电脑识别", "手机网页编辑卡片", "熄屏时间 屏幕亮度"
    };
    static const uint32_t accents[MENU_ITEM_COUNT] = {
        UI_ACCENT_TEAL, UI_ACCENT_BLUE, UI_ACCENT_ORANGE
    };
    for (int i = 0; i < MENU_ITEM_COUNT; i++) {
        lv_obj_t *row = mk_box(scr, 14, 68 + i * 66, 212, 58, UI_CARD, 14);
        s_menu_rows[i] = row;
        s_menu_strips[i] = mk_box(row, 0, 10, 5, 38, accents[i], 2);
        s_menu_titles[i] = mk_label(row, 20, 7, 180, 22, UI_INK, LV_LABEL_LONG_CLIP);
        lv_label_set_text(s_menu_titles[i], titles[i]);
        s_menu_subs[i] = mk_label(row, 20, 31, 180, 20, UI_INK_SOFT, LV_LABEL_LONG_CLIP);
        lv_label_set_text(s_menu_subs[i], subs[i]);
    }

    lv_obj_t *hint1 = mk_label(scr, 10, 272, 220, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(hint1, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(hint1, "上/下选择  OK 进入");

    lv_obj_t *hint2 = mk_label(scr, 10, 296, 220, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(hint2, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(hint2, "长按 OK 返回");
}

// 热点模式页面：状态、热点名称/密码、管理网址与提示。
static void build_hotspot_ui(void)
{
    lv_obj_t *scr = mk_screen(UI_BG_BADGE);
    s_hot_scr = scr;

    lv_obj_t *title = mk_label(scr, 20, 24, 200, 28, UI_TEXT, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(title, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(title, "热点模式");
    s_hot_batt = mk_label(scr, 172, 14, 50, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(s_hot_batt, LV_TEXT_ALIGN_RIGHT, 0);

    s_hot_status = mk_label(scr, 16, 64, 208, 24, UI_SEND, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(s_hot_status, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(s_hot_status, "正在开启热点...");

    lv_obj_t *card = mk_box(scr, 14, 96, 212, 168, UI_PAPER, 16);
    s_hot_ssid = mk_label(card, 14, 12, 184, 22, UI_INK, LV_LABEL_LONG_DOT);
    s_hot_pass = mk_label(card, 14, 38, 184, 22, UI_INK, LV_LABEL_LONG_DOT);
    s_hot_url = mk_label(card, 14, 66, 184, 44, UI_INK, LV_LABEL_LONG_WRAP);
    lv_obj_t *tip = mk_label(card, 14, 114, 184, 46, UI_INK_SOFT, LV_LABEL_LONG_WRAP);
    lv_label_set_text(tip, "手机连接热点后，打开浏览器访问上方网址编辑卡片");

    lv_obj_t *hint = mk_label(scr, 10, 288, 220, 22, UI_MUTED, LV_LABEL_LONG_CLIP);
    lv_obj_set_style_text_align(hint, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(hint, "长按 OK 退出热点");
}

// 语音输入主界面（原有布局）。
static void build_ui(void)
{
    lv_obj_t *scr = mk_screen(UI_BG);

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
}

// ---------- 刷新辅助 ----------

static void refresh_battery_for(lv_obj_t *label, char *cache, size_t cache_size)
{
    if (!label) return;
    if (s_batt_tick == 0) s_batt_pct = bsp_battery_soc();
    if (++s_batt_tick >= 20) s_batt_tick = 0;
    char buf[16];
    if (s_batt_pct >= 0 && s_batt_pct <= 100) {
        snprintf(buf, sizeof(buf), "%d%%", s_batt_pct);
    } else {
        snprintf(buf, sizeof(buf), "--");
    }
    set_label_if_changed(label, cache, cache_size, buf);
}

static void badge_hide_image(void)
{
    if (!s_badge_media_img) return;
    if (s_badge_img_handle != 0) {
        // 不在切换卡片时 munmap：映射由 image_store 的槽位缓存复用，
        // 避免反复修改 Flash 页表与 NVS 写入争用造成画面残留或切卡卡顿。
        lv_image_set_src(s_badge_media_img, NULL);
        s_badge_img_handle = 0;
    }
    s_badge_img_slot = -1;
    lv_obj_add_flag(s_badge_media_img, LV_OBJ_FLAG_HIDDEN);
}

// 映射图片/头像槽位并交给 LVGL 直接显示（零拷贝，数据来自 Flash 映射）。
static bool badge_show_media(int slot, uint16_t expect_w, uint16_t expect_h)
{
    badge_hide_image();
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS) return false;
    uint16_t w = 0;
    uint16_t h = 0;
    if (!badge_image_get_size(slot, &w, &h)) return false;
    if (w != expect_w || h != expect_h) return false;
    const uint8_t *ptr = NULL;
    uint32_t handle = 0;
    if (badge_image_map(slot, &ptr, &handle) != ESP_OK) return false;
    memset(&s_badge_img_dsc, 0, sizeof(s_badge_img_dsc));
    s_badge_img_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
    s_badge_img_dsc.header.cf = LV_COLOR_FORMAT_RGB565;
    s_badge_img_dsc.header.w = w;
    s_badge_img_dsc.header.h = h;
    s_badge_img_dsc.header.stride = (uint32_t)w * 2;
    s_badge_img_dsc.data_size = (uint32_t)w * h * 2;
    s_badge_img_dsc.data = ptr;
    s_badge_img_handle = handle;
    s_badge_img_slot = slot;
    lv_image_set_src(s_badge_media_img, &s_badge_img_dsc);
    lv_obj_remove_flag(s_badge_media_img, LV_OBJ_FLAG_HIDDEN);
    return true;
}

static void badge_reset_battery_cache(void)
{
    s_badge_batt_pct = -1;
}

static void refresh_badge_battery(void)
{
    if (s_batt_tick == 0) s_batt_pct = bsp_battery_soc();
    if (++s_batt_tick >= 20) s_batt_tick = 0;
    const int pct = (s_batt_pct >= 0 && s_batt_pct <= 100) ? s_batt_pct : 0;
    if (pct == s_badge_batt_pct) return;
    s_badge_batt_pct = pct;
    if (pct <= 0) {
        lv_obj_add_flag(s_badge_batt_fill, LV_OBJ_FLAG_HIDDEN);
        return;
    }
    int w = (20 * pct + 50) / 100;
    if (w < 2) w = 2;
    lv_obj_set_width(s_badge_batt_fill, w);
    lv_obj_remove_flag(s_badge_batt_fill, LV_OBJ_FLAG_HIDDEN);
}

static void badge_hide_content(void)
{
    badge_hide_image();
    badge_widget_show(s_badge_media, false);
    badge_widget_show(s_badge_media_ph, false);
    badge_widget_show(s_badge_name, false);
    badge_widget_show(s_badge_bar, false);
    badge_widget_show(s_badge_dept, false);
    badge_widget_show(s_badge_role, false);
    for (int i = 0; i < BADGE_CONTACT_MAX_FIELDS; i++) {
        badge_widget_show(s_badge_ckey[i], false);
        badge_widget_show(s_badge_cval[i], false);
    }
    badge_widget_show(s_badge_main, false);
    badge_widget_show(s_badge_sub, false);
    badge_widget_show(s_badge_text, false);
}

static void refresh_badge_header(void)
{
    const time_t now = time(NULL);
    if (!s_badge_dt_dirty && (int64_t)now == s_badge_last_epoch) return;
    s_badge_dt_dirty = false;
    s_badge_last_epoch = (int64_t)now;

    const bool valid = now >= (time_t)1704067200;
    char date_s[24] = "";
    char time_s[32] = "";
    char lunar_s[48] = "";
    if (valid) {
        // 设备按北京时间（UTC+8）显示，不依赖系统 TZ 环境。
        const int64_t local = (int64_t)now + 8 * 3600;
        time_t lt = (time_t)local;
        struct tm tmv;
        if (gmtime_r(&lt, &tmv) != NULL) {
            const int year = tmv.tm_year + 1900;
            const int month = tmv.tm_mon + 1;
            const int day = tmv.tm_mday;
            badge_format_date(year, month, day, date_s, sizeof(date_s));
            badge_format_time(tmv.tm_hour, tmv.tm_min, tmv.tm_sec, s_dt_time_mode,
                              time_s, sizeof(time_s));
            if (!badge_lunar_year_month(year, month, day, lunar_s, sizeof(lunar_s))) {
                snprintf(lunar_s, sizeof(lunar_s), "农历----年--月");
            }
        }
    } else {
        snprintf(date_s, sizeof(date_s), "----.--.--");
        if (s_dt_time_mode == BADGE_TIME_MODE_12H) {
            snprintf(time_s, sizeof(time_s), "--:--:-- --");
        } else {
            snprintf(time_s, sizeof(time_s), "--:--:--");
        }
        snprintf(lunar_s, sizeof(lunar_s), "农历----年--月");
    }

    const bool show_date = s_dt_show_date && date_s[0];
    const bool show_time = s_dt_time_mode != BADGE_TIME_MODE_OFF && time_s[0];
    const bool show_lunar = s_dt_show_lunar && lunar_s[0];
    const bool has_row1 = show_date || show_time;

    badge_widget_show(s_badge_dt_date, show_date);
    if (show_date) {
        lv_obj_set_pos(s_badge_dt_date, 16, 8);
        lv_label_set_text(s_badge_dt_date, date_s);
    }
    badge_widget_show(s_badge_dt_time, show_time);
    if (show_time) {
        lv_obj_set_pos(s_badge_dt_time, show_date ? 104 : 16, 8);
        lv_label_set_text(s_badge_dt_time, time_s);
    }
    badge_widget_show(s_badge_dt_lunar, show_lunar);
    if (show_lunar) {
        lv_obj_set_pos(s_badge_dt_lunar, 16, has_row1 ? 30 : 8);
        lv_label_set_text(s_badge_dt_lunar, lunar_s);
    }
}

static void refresh_badge_screen(void)
{
    const uint32_t ver = badge_store_version();
    if (ver == s_badge_applied_version) return;
    s_badge_applied_version = ver;
    badge_hide_content();

    int sel = 0;
    int count = 0;
    badge_card_t card;
    memset(&card, 0, sizeof(card));
    if (!badge_store_current(&sel, &count, &card)) {
        lv_obj_set_pos(s_badge_main, 20, 140);
        lv_obj_set_size(s_badge_main, 200, 40);
        lv_obj_set_style_text_color(s_badge_main, lv_color_hex(UI_BADGE_MUTED), 0);
        lv_label_set_text(s_badge_main, "");
        badge_widget_show(s_badge_main, true);
        lv_obj_invalidate(s_badge_scr);
        return;
    }

    if (s_badge_applied_type != card.type) s_badge_applied_type = card.type;
    switch (card.type) {
    case BADGE_TYPE_CARD: {
        lv_obj_set_pos(s_badge_media, 16, 118);
        lv_obj_set_size(s_badge_media, BADGE_AVATAR_SIZE_W, BADGE_AVATAR_SIZE_H);
        lv_obj_set_style_radius(s_badge_media, 16, 0);
        lv_obj_set_style_bg_color(s_badge_media, lv_color_hex(UI_BADGE_PLACE), 0);
        const int slot = badge_card_avatar_slot(&card);
        if (!badge_show_media(slot, BADGE_AVATAR_SIZE_W, BADGE_AVATAR_SIZE_H)) {
            lv_obj_set_pos(s_badge_media_ph, 0, 52);
            lv_obj_set_size(s_badge_media_ph, BADGE_AVATAR_SIZE_W, 24);
            lv_label_set_text(s_badge_media_ph, "头像");
            badge_widget_show(s_badge_media_ph, true);
        }
        badge_widget_show(s_badge_media, true);
        lv_obj_set_pos(s_badge_name, 128, 126);
        lv_obj_set_size(s_badge_name, 104, 24);
        lv_label_set_text(s_badge_name, card.name);
        lv_obj_set_pos(s_badge_dept, 128, 170);
        lv_obj_set_size(s_badge_dept, 104, 24);
        lv_label_set_text(s_badge_dept, card.org);
        lv_obj_set_pos(s_badge_role, 128, 198);
        lv_obj_set_size(s_badge_role, 104, 24);
        lv_label_set_text(s_badge_role, card.role);
        badge_widget_show(s_badge_name, card.name[0] != '\0');
        badge_widget_show(s_badge_bar, card.name[0] != '\0' || card.org[0] != '\0' || card.role[0] != '\0');
        badge_widget_show(s_badge_dept, card.org[0] != '\0');
        badge_widget_show(s_badge_role, card.role[0] != '\0');
        break;
    }
    case BADGE_TYPE_CONTACT: {
        const int n = (int)card.contact_count > BADGE_CONTACT_MAX_FIELDS
                      ? BADGE_CONTACT_MAX_FIELDS : (int)card.contact_count;
        bool any = false;
        for (int i = 0; i < n; i++) {
            if (!card.contact[i].value[0]) continue;
            any = true;
            lv_label_set_text(s_badge_ckey[i], card.contact[i].label);
            lv_label_set_text(s_badge_cval[i], card.contact[i].value);
            badge_widget_show(s_badge_ckey[i], card.contact[i].label[0] != '\0');
            badge_widget_show(s_badge_cval[i], true);
        }
        if (!any) {
            lv_obj_set_pos(s_badge_main, 20, 140);
            lv_obj_set_size(s_badge_main, 200, 40);
            lv_obj_set_style_text_color(s_badge_main, lv_color_hex(UI_BADGE_MUTED), 0);
            lv_label_set_text(s_badge_main, "未设置联系方式");
            badge_widget_show(s_badge_main, true);
        }
        break;
    }
    case BADGE_TYPE_IMAGE: {
        lv_obj_set_pos(s_badge_media, 32, 96);
        lv_obj_set_size(s_badge_media, BADGE_IMAGE_SIZE, BADGE_IMAGE_SIZE);
        lv_obj_set_style_radius(s_badge_media, 22, 0);
        lv_obj_set_style_bg_color(s_badge_media, lv_color_hex(UI_BADGE_PLACE), 0);
        const int slot = badge_card_image_slot(&card);
        if (!badge_show_media(slot, BADGE_IMAGE_SIZE, BADGE_IMAGE_SIZE)) {
            lv_obj_set_pos(s_badge_media_ph, 0, 76);
            lv_obj_set_size(s_badge_media_ph, BADGE_IMAGE_SIZE, 24);
            lv_label_set_text(s_badge_media_ph, "未设置图片");
            badge_widget_show(s_badge_media_ph, true);
        }
        badge_widget_show(s_badge_media, true);
        break;
    }
    case BADGE_TYPE_URL: {
        const char *url = card.url;
        if (strncmp(url, "https://", 8) == 0) url += 8;
        else if (strncmp(url, "http://", 7) == 0) url += 7;
        lv_obj_set_pos(s_badge_main, 20, 144);
        lv_obj_set_size(s_badge_main, 200, 72);
        lv_obj_set_style_text_color(s_badge_main, lv_color_hex(url[0] ? UI_BADGE_INK : UI_BADGE_MUTED), 0);
        lv_label_set_text(s_badge_main, url[0] ? url : "未设置网址");
        badge_widget_show(s_badge_main, true);
        break;
    }
    case BADGE_TYPE_TEL: {
        lv_obj_set_pos(s_badge_main, 20, 160);
        lv_obj_set_size(s_badge_main, 200, 40);
        lv_obj_set_style_text_color(s_badge_main, lv_color_hex(card.tel[0] ? UI_BADGE_INK : UI_BADGE_MUTED), 0);
        lv_label_set_text(s_badge_main, card.tel[0] ? card.tel : "未设置电话");
        badge_widget_show(s_badge_main, true);
        break;
    }
    case BADGE_TYPE_WIFI: {
        lv_obj_set_pos(s_badge_main, 20, 138);
        lv_obj_set_size(s_badge_main, 200, 40);
        lv_obj_set_style_text_color(s_badge_main, lv_color_hex(card.ssid[0] ? UI_BADGE_INK : UI_BADGE_MUTED), 0);
        lv_label_set_text(s_badge_main, card.ssid[0] ? card.ssid : "未设置网络");
        badge_widget_show(s_badge_main, true);
        if (card.ssid[0]) {
            char sub[96];
            if (card.wifi_enc == BADGE_WIFI_NONE) {
                snprintf(sub, sizeof(sub), "无密码");
            } else {
                snprintf(sub, sizeof(sub), "密码：%s", card.pass);
            }
            lv_obj_set_pos(s_badge_sub, 20, 184);
            lv_label_set_text(s_badge_sub, sub);
            badge_widget_show(s_badge_sub, sub[0] != '\0');
        }
        break;
    }
    case BADGE_TYPE_TEXT:
    default: {
        lv_label_set_text(s_badge_text, card.text[0] ? card.text : card.title);
        badge_widget_show(s_badge_text, true);
        break;
    }
    }
    // 切换卡片/内容变化后整屏重绘一次，确保旧卡片（如名片姓名）不会局部残留在图片上。
    lv_obj_invalidate(s_badge_scr);
}

static void refresh_menu_screen(void)
{
    const int sel = s_menu_sel;
    if (sel == s_applied_menu_sel) return;
    s_applied_menu_sel = sel;
    for (int i = 0; i < MENU_ITEM_COUNT; i++) {
        const bool active = (i == sel);
        lv_obj_set_style_bg_color(s_menu_rows[i], lv_color_hex(active ? 0xDCE8FF : UI_CARD), 0);
        lv_obj_set_style_text_color(s_menu_titles[i], lv_color_hex(active ? 0x1D4ED8 : UI_INK), 0);
        lv_obj_set_style_text_color(s_menu_subs[i], lv_color_hex(active ? 0x1D4ED8 : UI_INK_SOFT), 0);
    }
}

static void refresh_hotspot_screen(void)
{
    if (!s_hot_dirty) return;
    bool dirty = false;
    char ssid[sizeof(s_hot_info_ssid)];
    char pass[sizeof(s_hot_info_pass)];
    char url[sizeof(s_hot_info_url)];
    char status[sizeof(s_hot_info_status)];
    bool running = false;
    if (s_mux && xSemaphoreTake(s_mux, pdMS_TO_TICKS(5)) == pdTRUE) {
        dirty = s_hot_dirty;
        if (dirty) {
            s_hot_dirty = false;
            snprintf(ssid, sizeof(ssid), "%s", s_hot_info_ssid);
            snprintf(pass, sizeof(pass), "%s", s_hot_info_pass);
            snprintf(url, sizeof(url), "%s", s_hot_info_url);
            snprintf(status, sizeof(status), "%s", s_hot_info_status);
            running = s_hot_info_running;
        }
        xSemaphoreGive(s_mux);
    }
    if (!dirty) return;

    uint32_t status_color = UI_SEND;
    if (running) status_color = UI_OK;
    else if (strstr(status, "失败") != NULL) status_color = UI_ERR_LIGHT;
    set_label_if_changed(s_hot_status, s_cache_hot_status, sizeof(s_cache_hot_status), status);
    lv_obj_set_style_text_color(s_hot_status, lv_color_hex(status_color), 0);

    char buf[160];
    snprintf(buf, sizeof(buf), "网络  %s", ssid);
    set_label_if_changed(s_hot_ssid, s_cache_hot_ssid, sizeof(s_cache_hot_ssid), buf);
    snprintf(buf, sizeof(buf), "密码  %s", pass[0] ? pass : "无");
    set_label_if_changed(s_hot_pass, s_cache_hot_pass, sizeof(s_cache_hot_pass), buf);
    snprintf(buf, sizeof(buf), "网址\n%s", url);
    set_label_if_changed(s_hot_url, s_cache_hot_url, sizeof(s_cache_hot_url), buf);
}

static void refresh_settings_screen(void)
{
    if (s_setting_item == s_applied_item && s_timeout_idx == s_applied_timeout_idx &&
        s_brightness_idx == s_applied_brightness_idx) {
        return;
    }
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
        lv_obj_set_style_bg_color(s_setting_rows[i], lv_color_hex(active ? 0xDCE8FF : UI_CARD), 0);
        lv_obj_set_style_text_color(s_setting_names[i], lv_color_hex(active ? 0x1D4ED8 : 0x52627A), 0);
        lv_obj_set_style_text_color(s_setting_values[i], lv_color_hex(active ? 0x1D4ED8 : 0x52627A), 0);
    }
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

static void refresh_voice_screen(const vp_ctl_t *v, int page_index, bool dirty)
{
    // 录音/发送瞬间显示录音界面；结果超过 35 字时进入大文字框模式，
    // 35 字以内显示在初始界面小框；初始无结果且无错误时不显示文字框。
    const int result_chars = vp_utf8_char_count(v->result);
    const bool big_mode = (v->result[0] != '\0') && result_chars > SHORT_RESULT_MAX_CHARS &&
                          v->state != VP_ST_RECORDING && v->state != VP_ST_SENDING;
    const bool mode_changed = big_mode != s_last_result_mode;
    if (mode_changed) {
        s_last_result_mode = big_mode;
        apply_layout(big_mode);
        s_cache_status[0] = '\0';
        s_cache_card[0] = '\0';
    }

    // 录音中即使没有新事件也要每帧刷新，让“正在录音 m:ss”计时持续跳动。
    const bool live_recording = (v->state == VP_ST_RECORDING);
    if (dirty || mode_changed || v->state != s_last_state || live_recording) {
        if (v->state != s_last_state) {
            s_last_state = v->state;
            s_state_since_ms = lv_tick_get();
        }

        // 连接状态点与文字
        uint32_t dot_color = v->connected ? UI_OK : UI_WAIT;
        if (dot_color != s_last_dot_color) {
            s_last_dot_color = dot_color;
            lv_obj_set_style_bg_color(s_link_dot, lv_color_hex(dot_color), 0);
        }
        set_label_if_changed(s_link_label, s_cache_link, sizeof(s_cache_link),
                             v->connected ? "已连接电脑" : "等待连接");

        // 状态行
        char sbuf[48];
        const char *status;
        uint32_t status_color = UI_TEXT;
        int page_total = 1;
        if (big_mode) {
            page_total = vp_text_page_count(v->result);
            if (page_index >= page_total) page_index = 0;
            if (v->error[0]) {
                status = v->error;
                status_color = UI_ERR_LIGHT;
            } else if (v->state == VP_ST_RECOGNIZING) {
                status = v->status[0] ? v->status : "等待电脑识别...";
                status_color = UI_SEND;
            } else if (page_total > 1) {
                snprintf(sbuf, sizeof(sbuf), "%d/%d 双击下键翻页",
                         page_index + 1, page_total);
                status = sbuf;
            } else {
                status = v->status;
            }
        } else {
            status = state_status_text(v, sbuf, sizeof(sbuf), lv_tick_get());
            if (v->state == VP_ST_RECORDING) status_color = UI_REC;
            else if (v->state == VP_ST_SENDING || v->state == VP_ST_RECOGNIZING) {
                status_color = UI_SEND;
            }
        }
        set_label_if_changed(s_status_label, s_cache_status, sizeof(s_cache_status), status);
        lv_obj_set_style_text_color(s_status_label, lv_color_hex(status_color), 0);

        // 底部提示：未连接时提示双击 OK 退出语音；翻译开启时提示当前模式与切换按键。
        const char *hint = v->state == VP_ST_WAITING
                               ? "双击 OK 退出语音"
                               : (v->translate_enabled ? "翻译模式 双击上键切换" : HINT_TEXT);
        set_label_if_changed(s_hint_label, s_cache_hint, sizeof(s_cache_hint), hint);

        // 卡片：大框模式按页显示文本；否则仅在有错误或短结果(≤35字)时显示小框。
        const bool has_short_result =
            v->result[0] != '\0' && result_chars <= SHORT_RESULT_MAX_CHARS;
        const bool show_card = big_mode || v->error[0] != '\0' || has_short_result;
        const char *card_text = "";
        uint32_t card_color = UI_INK;
        if (show_card) {
            if (big_mode && !v->error[0]) {
                vp_text_page_get(v->result, page_index, s_page_buf, sizeof(s_page_buf), NULL);
                card_text = s_page_buf;
                card_color = UI_INK;
            } else if (v->error[0]) {
                card_text = v->error;
                card_color = UI_ERR_INK;
            } else {
                card_text = v->result;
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
        if (v->state == VP_ST_READY) mic_color = UI_IDLE;
        else if (v->state == VP_ST_RECORDING) mic_color = UI_REC;
        else if (v->state == VP_ST_SENDING) mic_color = UI_SEND;
        else if (v->state == VP_ST_RECOGNIZING) mic_color = UI_THINK;
        if (mic_color != s_last_mic_color) {
            s_last_mic_color = mic_color;
            lv_obj_set_style_bg_color(s_mic, lv_color_hex(mic_color), 0);
        }

        int ring = 76;
        lv_opa_t ring_opa = LV_OPA_20;
        if (v->state == VP_ST_RECORDING) {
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
    refresh_battery_for(s_batt_label, s_cache_batt, sizeof(s_cache_batt));
}

static void refresh_view(void)
{
    if (!bsp_lvgl_lock(5)) return;
    const app_screen_t scr = s_screen;

    vp_ctl_t v;
    memset(&v, 0, sizeof(v));
    int page_index = 0;
    bool dirty = false;
    if (scr == APP_SCREEN_VOICE) {
        if (!s_mux || xSemaphoreTake(s_mux, pdMS_TO_TICKS(5)) != pdTRUE) {
            bsp_lvgl_unlock();
            return;
        }
        v = s_view;
        page_index = s_page_index;
        dirty = s_view_dirty;
        s_view_dirty = false;
        xSemaphoreGive(s_mux);
    }

    // 熄屏计时：语音录音/发送/识别与热点模式期间保持亮屏；其余按空闲超时熄屏。
    const uint32_t now = now_ms();
    const bool voice_busy = (scr == APP_SCREEN_VOICE) &&
                            (v.state == VP_ST_RECORDING || v.state == VP_ST_SENDING ||
                             v.state == VP_ST_RECOGNIZING);
    const bool busy = voice_busy || (scr == APP_SCREEN_HOTSPOT);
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

    // 屏幕切换：加载目标屏幕并重置各屏幕的显示缓存。
    if (scr != s_applied_screen) {
        s_applied_screen = scr;
        badge_hide_image();
        lv_obj_t *target = s_badge_scr;
        if (scr == APP_SCREEN_MENU) target = s_menu_scr;
        else if (scr == APP_SCREEN_VOICE) target = s_main_scr;
        else if (scr == APP_SCREEN_SETTINGS) target = s_settings_scr;
        else if (scr == APP_SCREEN_HOTSPOT) target = s_hot_scr;
        lv_screen_load(target);
        s_last_state = (vp_state_t)-1;
        s_cache_link[0] = '\0';
        s_cache_status[0] = '\0';
        s_cache_card[0] = '\0';
        s_badge_applied_version = 0;
        s_badge_applied_type = 0xFF;
        s_badge_dt_dirty = true;
        s_badge_last_epoch = -1;
        badge_reset_battery_cache();
        s_cache_menu_batt[0] = '\0';
        s_applied_menu_sel = -1;
        s_cache_hot_batt[0] = '\0';
        s_cache_hot_status[0] = '\0';
        s_cache_hot_ssid[0] = '\0';
        s_cache_hot_pass[0] = '\0';
        s_cache_hot_url[0] = '\0';
        s_hot_dirty = true;
        s_applied_item = -1;
        s_applied_timeout_idx = -1;
        s_applied_brightness_idx = -1;
    }

    switch (scr) {
    case APP_SCREEN_BADGE:
        refresh_badge_screen();
        refresh_badge_header();
        refresh_badge_battery();
        break;
    case APP_SCREEN_MENU:
        refresh_menu_screen();
        refresh_battery_for(s_menu_batt, s_cache_menu_batt, sizeof(s_cache_menu_batt));
        break;
    case APP_SCREEN_HOTSPOT:
        refresh_hotspot_screen();
        refresh_battery_for(s_hot_batt, s_cache_hot_batt, sizeof(s_cache_hot_batt));
        break;
    case APP_SCREEN_SETTINGS:
        refresh_settings_screen();
        break;
    case APP_SCREEN_VOICE:
    default:
        refresh_voice_screen(&v, page_index, dirty);
        break;
    }
    bsp_lvgl_unlock();
}

static void ui_timer(lv_timer_t *timer)
{
    (void)timer;
    refresh_view();
}

// ---------- 对外接口 ----------

void app_ui_init(void)
{
    s_mux = xSemaphoreCreateMutex();
    vp_ctl_init(&s_view);
    s_view_dirty = true;
    load_display_settings();
    s_last_activity_ms = now_ms();
    s_screen = APP_SCREEN_BADGE;
    s_applied_screen = (app_screen_t)-1;
    s_screen_off = false;
    s_setting_item = 0;
    s_applied_item = -1;
    s_applied_timeout_idx = -1;
    s_applied_brightness_idx = -1;
    s_applied_brightness = 0;
    s_menu_sel = 0;
    snprintf(s_hot_info_ssid, sizeof(s_hot_info_ssid), "%s", "");
    snprintf(s_hot_info_pass, sizeof(s_hot_info_pass), "%s", "");
    snprintf(s_hot_info_url, sizeof(s_hot_info_url), "%s", "");
    snprintf(s_hot_info_status, sizeof(s_hot_info_status), "%s", "正在开启热点...");
    s_hot_info_running = false;
    s_hot_dirty = true;
    build_ui();
    build_settings_ui();
    build_badge_ui();
    build_menu_ui();
    build_hotspot_ui();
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

void app_ui_show_screen(app_screen_t scr)
{
    s_screen = scr;
    if (!s_screen_off) s_last_activity_ms = now_ms();
}

app_screen_t app_ui_screen(void)
{
    return s_screen;
}

void app_ui_set_menu_sel(int sel)
{
    if (sel < 0) sel = 0;
    if (sel >= MENU_ITEM_COUNT) sel = MENU_ITEM_COUNT - 1;
    s_menu_sel = sel;
    if (!s_screen_off) s_last_activity_ms = now_ms();
}

void app_ui_set_hotspot_info(const char *ssid, const char *pass, const char *url,
                             const char *status, bool running)
{
    if (!s_mux) return;
    xSemaphoreTake(s_mux, portMAX_DELAY);
    snprintf(s_hot_info_ssid, sizeof(s_hot_info_ssid), "%s", ssid ? ssid : "");
    snprintf(s_hot_info_pass, sizeof(s_hot_info_pass), "%s", pass ? pass : "");
    snprintf(s_hot_info_url, sizeof(s_hot_info_url), "%s", url ? url : "");
    snprintf(s_hot_info_status, sizeof(s_hot_info_status), "%s", status ? status : "");
    s_hot_info_running = running;
    s_hot_dirty = true;
    xSemaphoreGive(s_mux);
}

void app_ui_touch_activity(void)
{
    if (!s_screen_off) s_last_activity_ms = now_ms();
}

bool app_ui_settings_open(void)
{
    return s_screen == APP_SCREEN_SETTINGS;
}

void app_ui_settings_open_view(void)
{
    app_ui_show_screen(APP_SCREEN_SETTINGS);
}

void app_ui_settings_close_view(void)
{
    app_ui_show_screen(APP_SCREEN_MENU);
}

void app_ui_settings_select(int delta)
{
    int item = s_setting_item + delta;
    if (item < 0) item = SETTING_ITEM_COUNT - 1;
    if (item >= SETTING_ITEM_COUNT) item = 0;
    s_setting_item = item;
    if (!s_screen_off) s_last_activity_ms = now_ms();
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
    if (!s_screen_off) s_last_activity_ms = now_ms();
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
