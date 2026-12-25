// main/image_store.h —— 图片卡片存储（专用 SPI Flash 分区 "images"）。
// 每个槽位 64KB：前 BADGE_IMAGE_SLOT_BYTES（176x176 RGB565）为像素数据，
// 末尾为元数据（魔数 + 尺寸）。显示时用 esp_partition_mmap 直接映射给 LVGL，
// 不占用 RAM 缓冲；上传时按 4 字节对齐分块写入。
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "badge_model.h"
#include "esp_err.h"

// 初始化：查找 images 分区并校验容量。未找到分区时返回 ESP_ERR_NOT_FOUND。
esp_err_t badge_image_init(void);
bool badge_image_ready(void);
int badge_image_slots(void);

// 槽位是否存有有效图片（元数据魔数与尺寸匹配：176x176 图片或 96x128 大头照）。
bool badge_image_valid(int slot);
// 读取槽位图片尺寸；无效槽位返回 false。
bool badge_image_get_size(int slot, uint16_t *width, uint16_t *height);

// 上传：擦除槽位 → 按 4 字节对齐分块写入 RGB565 数据 → 写入元数据标记完成。
esp_err_t badge_image_begin(int slot);
esp_err_t badge_image_write(int slot, size_t offset, const uint8_t *data, size_t len);
esp_err_t badge_image_finish(int slot);
// 指定尺寸写入元数据（176x176 图片或 96x128 大头照）。
esp_err_t badge_image_finish_size(int slot, uint16_t width, uint16_t height);

// 映射槽位为只读内存（返回指向槽位起始像素数据的指针）。
// 内部缓存最近使用的槽位映射，重复映射同一槽位不再触碰 Flash 页表；
// 写入/擦除槽位时自动使该槽位的缓存映射失效。
esp_err_t badge_image_map(int slot, const uint8_t **out_data, uint32_t *out_handle);
// 显式释放映射（一般无需调用，由缓存淘汰自动处理）。
void badge_image_unmap(uint32_t handle);
