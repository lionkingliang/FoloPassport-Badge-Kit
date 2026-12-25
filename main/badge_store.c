// main/badge_store.c —— 工牌卡片 NVS 存储与线程安全封装。
#include "badge_store.h"

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "nvs.h"
#include "nvs_flash.h"

#include <stddef.h>
#include <stdio.h>
#include <string.h>

static const char *TAG = "badge_store";
static const char *NS = "badge";

// 上一版 NVS 卡片格式（个人名片字段改名并新增 role / contact 之前）。
// 新 badge_card_t 保留这些字段为相同前缀，旧 blob 可直接读入后再迁移。
typedef struct {
    uint8_t type;
    uint8_t wifi_enc;
    char title[BADGE_TITLE_LEN];
    char name[BADGE_NAME_LEN];
    char org[BADGE_ORG_LEN];
    char tel[BADGE_TEL_LEN];
    char email[BADGE_EMAIL_LEN];
    char url[BADGE_URL_LEN];
    char ssid[BADGE_SSID_LEN];
    char pass[BADGE_PASS_LEN];
    char text[BADGE_TEXT_LEN];
} badge_card_v1_t;

_Static_assert(offsetof(badge_card_t, role) == sizeof(badge_card_v1_t),
               "badge_card_t old prefix layout changed");

static void old_card_to_v2(badge_card_t *c, const char *old_tel, const char *old_email)
{
    (void)old_tel;
    (void)old_email;
    if (c->type != BADGE_TYPE_CARD) return;
    char old_title[BADGE_TITLE_LEN];
    char old_org[BADGE_ORG_LEN];
    snprintf(old_title, sizeof(old_title), "%s", c->title);
    snprintf(old_org, sizeof(old_org), "%s", c->org);
    const bool generic_title = !old_title[0] || strcmp(old_title, "我的名片") == 0 ||
                               strcmp(old_title, "名片") == 0 ||
                               strcmp(old_title, "联系方式") == 0;
    if (strcmp(old_title, "联系方式") == 0) {
        // 旧版“联系方式”名片 → 新的自定义字段联系方式卡片。
        c->type = BADGE_TYPE_CONTACT;
        badge_copy_field(c->title, sizeof(c->title), "联系方式", false);
        int n = 0;
        if (c->tel[0]) {
            badge_copy_field(c->contact[n].label, sizeof(c->contact[n].label), "电话", false);
            badge_copy_field(c->contact[n].value, sizeof(c->contact[n].value), c->tel, false);
            n++;
        }
        if (c->email[0]) {
            badge_copy_field(c->contact[n].label, sizeof(c->contact[n].label), "邮箱", false);
            badge_copy_field(c->contact[n].value, sizeof(c->contact[n].value), c->email, false);
            n++;
        }
        c->contact_count = (uint8_t)n;
        c->name[0] = '\0';
        c->org[0] = '\0';
        c->role[0] = '\0';
        c->tel[0] = '\0';
        c->email[0] = '\0';
        return;
    }
    // 旧版个人名片：org 字段是岗位，title 曾用于填写部门。
    badge_copy_field(c->role, sizeof(c->role), old_org, false);
    if (!generic_title) {
        badge_copy_field(c->org, sizeof(c->org), old_title, false);
    } else {
        c->org[0] = '\0';
    }
    badge_copy_field(c->title, sizeof(c->title), "个人名片", false);
}

static void append_contact_from_old(badge_store_t *s, const char *tel, const char *email)
{
    if (!tel[0] && !email[0]) return;
    if (s->count >= BADGE_MAX_CARDS) return;
    for (int i = 0; i < s->count; i++) {
        if (s->cards[i].type == BADGE_TYPE_CONTACT) return;  // 已有联系方式卡片，不重复添加
    }
    badge_card_t *c = &s->cards[s->count];
    memset(c, 0, sizeof(*c));
    c->type = BADGE_TYPE_CONTACT;
    badge_copy_field(c->title, sizeof(c->title), "联系方式", false);
    int n = 0;
    if (tel[0]) {
        badge_copy_field(c->contact[n].label, sizeof(c->contact[n].label), "电话", false);
        badge_copy_field(c->contact[n].value, sizeof(c->contact[n].value), tel, false);
        n++;
    }
    if (email[0]) {
        badge_copy_field(c->contact[n].label, sizeof(c->contact[n].label), "邮箱", false);
        badge_copy_field(c->contact[n].value, sizeof(c->contact[n].value), email, false);
        n++;
    }
    c->contact_count = (uint8_t)n;
    s->count++;
}

static badge_store_t s_store;
static SemaphoreHandle_t s_lock;
static volatile uint32_t s_version = 1;
static bool s_inited;

static void card_key(int i, char key[6])
{
    snprintf(key, 6, "c%d", i);
}

static void lock(void)
{
    if (s_lock) xSemaphoreTake(s_lock, portMAX_DELAY);
}

static void unlock(void)
{
    if (s_lock) xSemaphoreGive(s_lock);
}

static void bump_version(void)
{
    s_version++;
}

// 选中项延迟写入 NVS：按键切换卡片与 LVGL 映射图片/渲染可能同时发生，
// 立即写 Flash（擦除/编程期间 cache 停用）会阻塞界面任务，造成切卡卡顿和局部画面残留。
// 这里改为切卡 400ms 后由低优先级任务合并写入最终值，避免与界面刷新抢 Flash。
#define SELECT_PERSIST_DELAY_US (400 * 1000)
static volatile bool s_sel_dirty;
static volatile int64_t s_sel_deadline_us;
static volatile bool s_sel_task_running;

static void persist_selected_now(void)
{
    lock();
    const uint8_t sel = s_store.selected;
    s_sel_dirty = false;
    unlock();
    nvs_handle_t h;
    if (nvs_open(NS, NVS_READWRITE, &h) != ESP_OK) {
        ESP_LOGW(TAG, "选中项写入 NVS 失败: 无法打开命名空间");
        return;
    }
    if (nvs_set_u8(h, "sel", sel) != ESP_OK || nvs_commit(h) != ESP_OK) {
        ESP_LOGW(TAG, "选中项写入 NVS 失败");
    }
    nvs_close(h);
}

static void selection_task(void *arg)
{
    (void)arg;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(100));
        if (s_sel_dirty && esp_timer_get_time() >= s_sel_deadline_us) {
            persist_selected_now();
        }
    }
}

static bool persist_meta(nvs_handle_t h)
{
    esp_err_t err = nvs_set_u8(h, "count", s_store.count);
    if (err == ESP_OK) err = nvs_set_u8(h, "sel", s_store.selected);
    return err == ESP_OK;
}

static bool persist_card(nvs_handle_t h, int i)
{
    char key[6];
    card_key(i, key);
    return nvs_set_blob(h, key, &s_store.cards[i], sizeof(badge_card_t)) == ESP_OK;
}

static bool persist_all(void)
{
    nvs_handle_t h;
    if (nvs_open(NS, NVS_READWRITE, &h) != ESP_OK) return false;
    bool ok = persist_meta(h);
    for (int i = 0; ok && i < s_store.count; i++) {
        ok = persist_card(h, i);
    }
    if (ok) ok = nvs_commit(h) == ESP_OK;
    nvs_close(h);
    return ok;
}

void badge_store_init(void)
{
    if (s_inited) return;
    s_lock = xSemaphoreCreateMutex();
    nvs_handle_t h;
    bool loaded = false;
    bool old_format = false;
    if (nvs_open(NS, NVS_READONLY, &h) == ESP_OK) {
        uint8_t count = 0;
        uint8_t sel = 0;
        if (nvs_get_u8(h, "count", &count) == ESP_OK && count >= 1 &&
            count <= BADGE_MAX_CARDS) {
            if (nvs_get_u8(h, "sel", &sel) != ESP_OK) sel = 0;
            if (sel >= count) sel = 0;
            memset(&s_store, 0, sizeof(s_store));
            s_store.count = count;
            s_store.selected = sel;
            loaded = true;
            for (int i = 0; i < count; i++) {
                char key[6];
                card_key(i, key);
                badge_card_t *dst = &s_store.cards[i];
                memset(dst, 0, sizeof(*dst));
                size_t len = sizeof(*dst);
                if (nvs_get_blob(h, key, dst, &len) != ESP_OK ||
                    (len != sizeof(badge_card_t) && len != sizeof(badge_card_v1_t))) {
                    ESP_LOGW(TAG, "卡片 %d 数据无效，恢复默认卡片", i);
                    loaded = false;
                    break;
                }
                if (len == sizeof(badge_card_v1_t)) old_format = true;
                if (dst->type >= BADGE_TYPE_COUNT || dst->wifi_enc > BADGE_WIFI_NONE ||
                    dst->contact_count > BADGE_CONTACT_MAX_FIELDS) {
                    ESP_LOGW(TAG, "卡片 %d 类型或字段无效，恢复默认卡片", i);
                    loaded = false;
                    break;
                }
            }
        }
        nvs_close(h);
    }
    if (loaded && (badge_store_is_legacy_defaults(&s_store) ||
                   badge_store_is_old_defaults(&s_store) ||
                   old_format)) {
        if (badge_store_is_legacy_defaults(&s_store) ||
            badge_store_is_old_defaults(&s_store)) {
            ESP_LOGI(TAG, "检测到旧版默认卡片，迁移为新版默认卡片");
            badge_store_set_defaults(&s_store);
            if (!persist_all()) {
                ESP_LOGW(TAG, "迁移后的默认卡片写入 NVS 失败（本次运行使用内存数据）");
            }
        } else {
            // 旧格式自定义卡片：保留用户数据并转换为新版语义。
            char lost_tel[BADGE_TEL_LEN];
            char lost_email[BADGE_EMAIL_LEN];
            lost_tel[0] = '\0';
            lost_email[0] = '\0';
            const int old_count = s_store.count;
            for (int i = 0; i < old_count; i++) {
                char old_tel[BADGE_TEL_LEN];
                char old_email[BADGE_EMAIL_LEN];
                badge_copy_field(old_tel, sizeof(old_tel), s_store.cards[i].tel, false);
                badge_copy_field(old_email, sizeof(old_email), s_store.cards[i].email, false);
                const bool was_card = s_store.cards[i].type == BADGE_TYPE_CARD &&
                                      strcmp(s_store.cards[i].title, "联系方式") != 0;
                old_card_to_v2(&s_store.cards[i], old_tel, old_email);
                if (was_card) {
                    if (!lost_tel[0]) badge_copy_field(lost_tel, sizeof(lost_tel), old_tel, false);
                    if (!lost_email[0]) badge_copy_field(lost_email, sizeof(lost_email), old_email, false);
                }
            }
            append_contact_from_old(&s_store, lost_tel, lost_email);
            ESP_LOGI(TAG, "旧版卡片格式已迁移到新版（%u 张）", (unsigned)s_store.count);
            if (!persist_all()) {
                ESP_LOGW(TAG, "迁移后的卡片写入 NVS 失败（本次运行使用内存数据）");
            }
        }
    }
    if (!loaded) {
        badge_store_set_defaults(&s_store);
        if (!persist_all()) {
            ESP_LOGW(TAG, "默认卡片写入 NVS 失败（本次运行使用内存数据）");
        }
    }
    s_version = 1;
    s_inited = true;
    s_sel_dirty = false;
    if (xTaskCreate(selection_task, "badge_sel", 3072, NULL, 1, NULL) == pdPASS) {
        s_sel_task_running = true;
    } else {
        ESP_LOGW(TAG, "创建选中项持久化任务失败，切换卡片将立即写 NVS");
    }
    ESP_LOGI(TAG, "卡片存储就绪：%u 张，当前第 %u 张", (unsigned)s_store.count,
             (unsigned)(s_store.selected + 1));
}

uint32_t badge_store_version(void)
{
    return s_version;
}

bool badge_store_current(int *selected, int *count, badge_card_t *card)
{
    lock();
    const bool ok = s_store.count > 0;
    if (ok) {
        if (selected) *selected = s_store.selected;
        if (count) *count = s_store.count;
        if (card) *card = s_store.cards[s_store.selected];
    }
    unlock();
    return ok;
}

void badge_store_snapshot(badge_store_t *out)
{
    if (!out) return;
    lock();
    *out = s_store;
    unlock();
}

int badge_store_count(void)
{
    lock();
    const int count = s_store.count;
    unlock();
    return count;
}

bool badge_store_get_card(int index, badge_card_t *out)
{
    if (!out) return false;
    lock();
    bool ok = false;
    if (index >= 0 && index < s_store.count) {
        *out = s_store.cards[index];
        ok = true;
    }
    unlock();
    return ok;
}

int badge_store_upsert(int index, const badge_card_t *card)
{
    if (!card) return -1;
    lock();
    int result = -1;
    nvs_handle_t h;
    const bool can_persist = nvs_open(NS, NVS_READWRITE, &h) == ESP_OK;
    bool ok = true;
    if (index >= 0) {
        if (index < s_store.count && badge_store_update(&s_store, index, card)) {
            result = index;
            if (can_persist) ok = persist_card(h, index);
        }
    } else {
        const int added = badge_store_add(&s_store, card);
        if (added >= 0) {
            result = added;
            if (can_persist) ok = persist_meta(h) && persist_card(h, added);
        }
    }
    if (can_persist) {
        if (result >= 0 && ok) ok = nvs_commit(h) == ESP_OK;
        nvs_close(h);
    }
    if (result >= 0) {
        bump_version();
        if (!ok) ESP_LOGW(TAG, "卡片保存到 NVS 失败（内存已更新）");
    }
    unlock();
    return result;
}

bool badge_store_delete_card(int index)
{
    lock();
    bool ok = badge_store_delete(&s_store, index);
    if (ok) {
        nvs_handle_t h;
        if (nvs_open(NS, NVS_READWRITE, &h) == ESP_OK) {
            bool p = persist_meta(h);
            for (int i = index; p && i < s_store.count; i++) {
                p = persist_card(h, i);
            }
            if (p) p = nvs_commit(h) == ESP_OK;
            nvs_close(h);
            if (!p) ESP_LOGW(TAG, "删除写入 NVS 失败（内存已更新）");
        }
        bump_version();
    }
    unlock();
    return ok;
}

bool badge_store_select_card(int index)
{
    lock();
    bool ok = badge_store_select(&s_store, index);
    const bool deferred = s_sel_task_running;
    if (ok) {
        s_sel_deadline_us = esp_timer_get_time() + SELECT_PERSIST_DELAY_US;
        s_sel_dirty = true;
        bump_version();
    }
    unlock();
    if (ok && !deferred) persist_selected_now();
    return ok;
}

int badge_store_selected(void)
{
    lock();
    const int sel = s_store.selected;
    unlock();
    return sel;
}

void badge_store_notify_changed(void)
{
    lock();
    bump_version();
    unlock();
}

void badge_store_flush_selection(void)
{
    if (s_sel_dirty) persist_selected_now();
}
