// main/badge_sync.h —— 蓝牙工牌同步服务（工牌模式下经 BLE CTRL 特征读写卡片/设置/时间）。
//
// 电脑端通过 CTRL 特征分片发送请求（@Q 帧），设备在 app_task 上下文重组后执行，
// 再通过 CTRL 通知以 @A 分片 + @Z 结束帧返回 JSON（与热点 HTTP 接口语义一致）。
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// 处理一次 CTRL 特征写入；返回 true 表示该数据已被同步协议消费（无需再交给语音命令解析）。
bool badge_sync_handle_ctrl(const uint8_t *data, size_t len);

// 蓝牙断开或切换模式时清空未完成的重组状态。
void badge_sync_reset(void);
