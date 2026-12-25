// main/badge_store.h —— 工牌卡片存储（NVS 持久化 + 线程安全 + 版本号）。
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "badge_model.h"

// 从 NVS 载入卡片；首次启动或数据损坏时写入默认卡片。
void badge_store_init(void);

// 数据版本号：每次卡片/选中项变化后递增（供界面刷新判断）。
uint32_t badge_store_version(void);

// 读取当前选中卡片、卡片总数与内容（线程安全）。空存储返回 false。
bool badge_store_current(int *selected, int *count, badge_card_t *card);

// 复制整份存储（约 6.8KB，调用方提供缓冲）。
void badge_store_snapshot(badge_store_t *out);
// 卡片数量与单张读取（线程安全，供网页 /api/state 逐张流式输出）。
int badge_store_count(void);
bool badge_store_get_card(int index, badge_card_t *out);

// 更新已有卡片；index == -1 时新增。返回最终索引，失败返回 -1（含已满）。
int badge_store_upsert(int index, const badge_card_t *card);
// 删除卡片（至少保留一张）；成功保存并递增版本号。
bool badge_store_delete_card(int index);
// 设为设备当前显示卡片；立即更新内存并递增版本号，选中项由后台任务延迟写入 NVS
// （避免与界面刷新/图片映射同时操作 Flash 造成卡顿）。
bool badge_store_select_card(int index);
// 立即把延迟中的选中项写入 NVS（可选，用于需要马上落盘的场合）。
void badge_store_flush_selection(void);
// 当前选中索引。
int badge_store_selected(void);
// 通知界面数据已变化（例如图片上传完成后递增版本号）。
void badge_store_notify_changed(void);
