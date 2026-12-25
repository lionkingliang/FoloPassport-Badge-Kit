// main/ble_bridge.h —— BLE GATT 语音桥（NimBLE 外设）：
//   广播自定义语音服务，连接电脑后通过通知特征发送 ADPCM 音频帧，
//   并通过控制特征接收电脑端回传的文本（TEXT:/STATUS:/PING）。
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

typedef enum {
    BLE_BRIDGE_EV_CONNECTED = 0,
    BLE_BRIDGE_EV_DISCONNECTED,
    BLE_BRIDGE_EV_CTRL_WRITE, // GATT 写入控制特征（在 NimBLE 任务上下文回调，只可入队）
} ble_bridge_ev_t;

typedef void (*ble_bridge_cb_t)(ble_bridge_ev_t ev, const uint8_t *data, size_t len, void *ctx);

// 设置事件回调（需在 ble_bridge_start 之前调用）。
void ble_bridge_set_cb(ble_bridge_cb_t cb, void *ctx);

// 初始化 NimBLE 栈、GATT 服务并开始广播。可重复调用（已启动直接返回 ESP_OK）。
esp_err_t ble_bridge_start(void);
// 停止广播/连接并反初始化 NimBLE（释放内存与射频）；可再次调用 ble_bridge_start。
esp_err_t ble_bridge_stop(void);
// BLE 服务当前是否已启动（含正在广播/已连接）。
bool ble_bridge_started(void);

bool ble_bridge_connected(void);
// 当前连接是否已订阅音频通知特征（语音监听端会订阅，工牌同步端不订阅）。
bool ble_bridge_audio_subscribed(void);
uint16_t ble_bridge_mtu(void);

// 重置音频帧序号（每次新录音开始时调用）。
void ble_bridge_stream_reset(void);
// 发送 ADPCM 数据（按当前 MTU 自动切片为多帧，帧序号自增）。
esp_err_t ble_bridge_send_audio(const uint8_t *adpcm, size_t len);
// 发送结束帧（0xA2 + 总采样数 + 原因）。
esp_err_t ble_bridge_send_end(uint32_t total_samples, uint8_t reason);
// 发送控制通知文本（UTF-8，自动按 MTU 截断）。
esp_err_t ble_bridge_send_ctrl(const char *text);
// 按原始字节发送控制通知（不按字符串截断；蓝牙同步分片帧使用）。
esp_err_t ble_bridge_send_ctrl_raw(const uint8_t *data, size_t len);

// 主动断开当前连接；断开后会自动重新广播。
esp_err_t ble_bridge_disconnect(void);
// 若未连接且未在广播，则重新开始广播。
void ble_bridge_restart_adv(void);
