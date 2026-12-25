// main/web_hotspot.h —— 随身工牌热点模式：开启 Wi-Fi AP 与手机编辑网页（HTTP 服务）。
// 仅在热点模式期间运行；退出时关闭 HTTP 服务与 Wi-Fi，释放内存与射频。
#pragma once

#include "esp_err.h"
#include <stdbool.h>

#define WEB_HOTSPOT_URL "http://192.168.4.1"

// 启动热点与网页服务（密码为空表示开放热点；非空时要求至少 8 位 WPA2 密码）。
// 会阻塞约 1 秒完成 Wi-Fi 与 HTTP 服务启动，请勿在按键回调或 LVGL 任务中调用。
esp_err_t web_hotspot_start(const char *ssid, const char *pass);
// 停止网页服务并关闭 Wi-Fi（可重复调用）。
void web_hotspot_stop(void);
// 热点是否正在运行。
bool web_hotspot_running(void);
