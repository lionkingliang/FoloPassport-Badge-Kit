// main/app_ui.h —— 设备界面（240x320，LVGL）。
// 屏幕：工牌主界面（默认）、功能页、热点模式、语音输入、设置。
// 全部函数可从任意任务调用（内部加锁）；刷新由内部 lv_timer 驱动。
// 中文文案使用 assets/fonts/app_font_16.c（覆盖 ASCII + GB2312）。
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "app_logic.h"

typedef enum {
    APP_SCREEN_BADGE = 0,  // 工牌主界面：上/下键切换卡片
    APP_SCREEN_MENU,       // 功能页：语音输入 / 热点模式 / 设置
    APP_SCREEN_VOICE,      // 语音输入（BLE 麦克风）
    APP_SCREEN_SETTINGS,   // 设置：熄屏时间 / 屏幕亮度
    APP_SCREEN_HOTSPOT,    // 热点模式：显示热点信息
} app_screen_t;

// 创建界面并启动定时刷新（需在 LVGL 初始化之后调用）。
void app_ui_init(void);

// 更新语音输入界面视图（线程安全，拷贝 ctl 内容后由定时器绘制）。
void app_ui_set_view(const vp_ctl_t *ctl);

// 结果文字翻到下一页（多页时循环）；线程安全。
void app_ui_next_page(void);

// ---- 屏幕切换 ----
void app_ui_show_screen(app_screen_t scr);
app_screen_t app_ui_screen(void);
// 功能页选中项（0 语音输入，1 热点模式，2 设置）。
void app_ui_set_menu_sel(int sel);
// 热点模式页面显示信息（线程安全）。
void app_ui_set_hotspot_info(const char *ssid, const char *pass, const char *url,
                             const char *status, bool running);
// 重置空闲熄屏计时（按键活动时调用）。
void app_ui_touch_activity(void);

// ---- 设置界面（功能页进入；长按 OK 返回功能页）----
bool app_ui_settings_open(void);
void app_ui_settings_open_view(void);
void app_ui_settings_close_view(void);
// 上/下键单击：选择上一项/下一项（delta = -1 / +1）。
void app_ui_settings_select(int delta);
// OK 单击：切换当前选中项的值（循环），立即生效并保存到 NVS。
void app_ui_settings_change();

// 设置读写（设备设置页与手机网页共用）。
uint16_t app_ui_screen_timeout(void);
uint8_t app_ui_brightness(void);
void app_ui_set_screen_timeout(uint16_t secs);
void app_ui_set_brightness(uint8_t pct);

// ---- 工牌左上角日期时间显示（手机网页 / 客户端设置，切换后立即生效）----
bool app_ui_show_date(void);
uint8_t app_ui_time_mode(void);   // BADGE_TIME_MODE_OFF / 24H / 12H
bool app_ui_show_lunar(void);
void app_ui_set_datetime_display(bool show_date, uint8_t time_mode, bool show_lunar);
// 校时：epoch 为 Unix 秒；设备按 UTC+8 显示并保存到系统时间。
void app_ui_set_time_epoch(int64_t epoch);

// ---- 息屏与唤醒 ----
// 返回屏幕背光是否已熄灭（线程安全，仅读标志）。
bool app_ui_screen_is_off(void);
// 按键唤醒屏幕并重置空闲计时；由按键回调/主任务调用。
void app_ui_wake_screen(void);
