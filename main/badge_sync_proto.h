// main/badge_sync_proto.h —— 蓝牙工牌同步分片帧编解码（纯 C，不依赖 ESP-IDF，可主机测试）。
//
// 帧格式（均走 BLE CTRL 特征文本）：
//   客户端 → 设备分片请求： "@Q:<id>:<total>:<offset>:<payload>"
//   设备 → 客户端分片响应： "@A:<id>:<offset>:<payload>"
//   设备 → 客户端响应结束： "@Z:<id>"
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// 单次请求（重组后）的最大字节数，与热点 HTTP BODY_MAX 同量级。
#define BADGE_SYNC_REQ_MAX 4096
// 单个通知帧缓冲上限（含 "@A:<id>:<offset>:" 头）。
#define BADGE_SYNC_FRAME_MAX 520

// 判断是否为本协议请求帧（以 "@Q:" 开头）。
bool badge_sync_is_request(const uint8_t *data, size_t len);

// 解析一帧分片请求。成功返回 true；payload 指向帧内负载（不拷贝）。
// 参数不合法（字段非数字、total/offset 越界、负载超出 total 等）返回 false。
bool badge_sync_parse_request(const uint8_t *data, size_t len, int *id, int *total,
                              int *offset, const uint8_t **payload, size_t *payload_len);

// 构造一帧分片响应，返回写入 out 的字节数；容量不足返回 0。
size_t badge_sync_build_response(char *out, size_t cap, int id, int offset,
                                 const uint8_t *payload, size_t len);

// 构造响应结束帧 "@Z:<id>"，返回写入 out 的字节数；容量不足返回 0。
size_t badge_sync_build_end(char *out, size_t cap, int id);
