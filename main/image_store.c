// main/image_store.c —— 图片卡片存储实现（images 数据分区，每槽 64KB）。
#include "image_store.h"

#include "esp_log.h"
#include "esp_partition.h"
#include <string.h>

static const char *TAG = "badge_img";

#define IMAGE_PART_LABEL   "images"
#define IMAGE_PART_SUBTYPE 0x40
#define IMAGE_SLOT_SIZE    0x10000u  // 64KB，一页 MMU 映射
#define IMAGE_META_OFFSET  (BADGE_IMAGE_SLOT_BYTES)
#define IMAGE_MAGIC        0x31474D49u  // "IMG1" (小端)

static bool size_supported(uint16_t w, uint16_t h)
{
    return (w == BADGE_IMAGE_SIZE && h == BADGE_IMAGE_SIZE) ||
           (w == BADGE_AVATAR_SIZE_W && h == BADGE_AVATAR_SIZE_H);
}

typedef struct __attribute__((packed)) {
    uint32_t magic;
    uint16_t width;
    uint16_t height;
    uint32_t reserved[6];
} image_meta_t;

static const esp_partition_t *s_part;
static bool s_ready;

// 映射缓存：切换卡片时避免反复 munmap + mmap（会触碰 Flash 页表与 cache，
// 与 NVS 写入并发时会造成渲染卡顿）。保留最近使用的 2 个槽位映射。
#define IMAGE_MAP_CACHE 2
typedef struct {
    int slot;
    const uint8_t *ptr;
    uint32_t handle;
    uint32_t stamp;
} image_map_entry_t;
static image_map_entry_t s_maps[IMAGE_MAP_CACHE];
static uint32_t s_map_stamp;

static void maps_reset(void)
{
    for (int i = 0; i < IMAGE_MAP_CACHE; i++) {
        s_maps[i].slot = -1;
        s_maps[i].ptr = NULL;
        s_maps[i].handle = 0;
        s_maps[i].stamp = 0;
    }
    s_map_stamp = 0;
}

static void drop_map_slot(int slot)
{
    for (int i = 0; i < IMAGE_MAP_CACHE; i++) {
        if (s_maps[i].slot == slot) {
            if (s_maps[i].handle != 0) {
                esp_partition_munmap((esp_partition_mmap_handle_t)s_maps[i].handle);
            }
            s_maps[i].slot = -1;
            s_maps[i].ptr = NULL;
            s_maps[i].handle = 0;
        }
    }
}

esp_err_t badge_image_init(void)
{
    if (s_ready) return ESP_OK;
    const esp_partition_t *part = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, (esp_partition_subtype_t)IMAGE_PART_SUBTYPE,
        IMAGE_PART_LABEL);
    if (!part) {
        ESP_LOGW(TAG, "未找到图片分区 %s，图片卡片不可用", IMAGE_PART_LABEL);
        return ESP_ERR_NOT_FOUND;
    }
    const size_t need = (size_t)BADGE_IMAGE_SLOTS * IMAGE_SLOT_SIZE;
    if (part->size < need || part->erase_size == 0 ||
        (IMAGE_SLOT_SIZE % part->erase_size) != 0) {
        ESP_LOGW(TAG, "图片分区大小或擦除粒度不合适: size=%u erase=%u",
                 (unsigned)part->size, (unsigned)part->erase_size);
        return ESP_ERR_INVALID_SIZE;
    }
    s_part = part;
    maps_reset();
    s_ready = true;
    ESP_LOGI(TAG, "图片分区就绪: offset=0x%x size=%u 槽位=%u",
             (unsigned)part->address, (unsigned)part->size,
             (unsigned)BADGE_IMAGE_SLOTS);
    return ESP_OK;
}

bool badge_image_ready(void)
{
    return s_ready;
}

int badge_image_slots(void)
{
    return BADGE_IMAGE_SLOTS;
}

static esp_err_t read_meta(int slot, image_meta_t *meta)
{
    if (!s_ready) return ESP_ERR_INVALID_STATE;
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS) return ESP_ERR_INVALID_ARG;
    if (!meta) return ESP_ERR_INVALID_ARG;
    return esp_partition_read(s_part,
                              (size_t)slot * IMAGE_SLOT_SIZE + IMAGE_META_OFFSET,
                              meta, sizeof(*meta));
}

bool badge_image_get_size(int slot, uint16_t *width, uint16_t *height)
{
    image_meta_t meta;
    if (read_meta(slot, &meta) != ESP_OK) return false;
    if (meta.magic != IMAGE_MAGIC || !size_supported(meta.width, meta.height)) return false;
    if (width) *width = meta.width;
    if (height) *height = meta.height;
    return true;
}

bool badge_image_valid(int slot)
{
    return badge_image_get_size(slot, NULL, NULL);
}

esp_err_t badge_image_begin(int slot)
{
    if (!s_ready) return ESP_ERR_INVALID_STATE;
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS) return ESP_ERR_INVALID_ARG;
    drop_map_slot(slot);
    return esp_partition_erase_range(s_part, (size_t)slot * IMAGE_SLOT_SIZE,
                                     IMAGE_SLOT_SIZE);
}

esp_err_t badge_image_write(int slot, size_t offset, const uint8_t *data, size_t len)
{
    if (!s_ready) return ESP_ERR_INVALID_STATE;
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS || !data || len == 0) return ESP_ERR_INVALID_ARG;
    if (offset > BADGE_IMAGE_SLOT_BYTES || len > BADGE_IMAGE_SLOT_BYTES - offset) {
        return ESP_ERR_INVALID_SIZE;
    }
    if ((offset % 4) != 0 || (len % 4) != 0) return ESP_ERR_INVALID_ARG;
    return esp_partition_write(s_part, (size_t)slot * IMAGE_SLOT_SIZE + offset,
                               data, len);
}

esp_err_t badge_image_finish_size(int slot, uint16_t width, uint16_t height)
{
    if (!s_ready) return ESP_ERR_INVALID_STATE;
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS) return ESP_ERR_INVALID_ARG;
    if (!size_supported(width, height)) return ESP_ERR_INVALID_SIZE;
    drop_map_slot(slot);
    image_meta_t meta;
    memset(&meta, 0, sizeof(meta));
    meta.magic = IMAGE_MAGIC;
    meta.width = width;
    meta.height = height;
    return esp_partition_write(s_part,
                               (size_t)slot * IMAGE_SLOT_SIZE + IMAGE_META_OFFSET,
                               &meta, sizeof(meta));
}

esp_err_t badge_image_finish(int slot)
{
    return badge_image_finish_size(slot, BADGE_IMAGE_SIZE, BADGE_IMAGE_SIZE);
}

esp_err_t badge_image_map(int slot, const uint8_t **out_data, uint32_t *out_handle)
{
    if (!s_ready) return ESP_ERR_INVALID_STATE;
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS || !out_data || !out_handle) {
        return ESP_ERR_INVALID_ARG;
    }
    for (int i = 0; i < IMAGE_MAP_CACHE; i++) {
        if (s_maps[i].slot == slot) {
            s_maps[i].stamp = ++s_map_stamp;
            *out_data = s_maps[i].ptr;
            *out_handle = s_maps[i].handle;
            return ESP_OK;
        }
    }
    int victim = 0;
    bool found_empty = false;
    for (int i = 0; i < IMAGE_MAP_CACHE; i++) {
        if (s_maps[i].slot < 0) {
            victim = i;
            found_empty = true;
            break;
        }
    }
    if (!found_empty) {
        for (int i = 1; i < IMAGE_MAP_CACHE; i++) {
            if (s_maps[i].stamp < s_maps[victim].stamp) victim = i;
        }
        if (s_maps[victim].handle != 0) {
            esp_partition_munmap((esp_partition_mmap_handle_t)s_maps[victim].handle);
        }
        s_maps[victim].slot = -1;
        s_maps[victim].ptr = NULL;
        s_maps[victim].handle = 0;
    }
    const void *ptr = NULL;
    esp_partition_mmap_handle_t handle = 0;
    esp_err_t err = esp_partition_mmap(s_part, (size_t)slot * IMAGE_SLOT_SIZE,
                                       IMAGE_SLOT_SIZE, ESP_PARTITION_MMAP_DATA,
                                       &ptr, &handle);
    if (err != ESP_OK) return err;
    s_maps[victim].slot = slot;
    s_maps[victim].ptr = (const uint8_t *)ptr;
    s_maps[victim].handle = (uint32_t)handle;
    s_maps[victim].stamp = ++s_map_stamp;
    *out_data = s_maps[victim].ptr;
    *out_handle = s_maps[victim].handle;
    return ESP_OK;
}

void badge_image_unmap(uint32_t handle)
{
    if (handle == 0) return;
    for (int i = 0; i < IMAGE_MAP_CACHE; i++) {
        if (s_maps[i].slot >= 0 && s_maps[i].handle == handle) {
            esp_partition_munmap((esp_partition_mmap_handle_t)handle);
            s_maps[i].slot = -1;
            s_maps[i].ptr = NULL;
            s_maps[i].handle = 0;
            return;
        }
    }
    esp_partition_munmap((esp_partition_mmap_handle_t)handle);
}
