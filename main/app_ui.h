// main/app_ui.h —— 语音输入伴侣的 LVGL 界面（全新“录音笔/声波”风格，240x320）。
// 全部函数可从任意任务调用（内部加锁）；刷新由内部 lv_timer 驱动。
// 中文文案使用 assets/fonts/app_font_16.c（覆盖 ASCII + GB2312）。
#pragma once

#include "app_logic.h"

// 创建界面并启动定时刷新（需在 LVGL 初始化之后调用）。
void app_ui_init(void);

// 更新界面视图（线程安全，拷贝 ctl 内容后由定时器绘制）。
void app_ui_set_view(const vp_ctl_t *ctl);

// 结果文字翻到下一页（多页时循环）；线程安全。
void app_ui_next_page(void);
