// main/badge_model.h —— 随身工牌纯逻辑（不依赖 ESP-IDF/LVGL，可主机测试）。
// 包含：卡片数据模型、默认卡片、屏幕显示文本、NFC 写卡内容与 NDEF 容量估算、
// 手机网页表单解析、JSON 状态序列化。
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define BADGE_MAX_CARDS 12

// 字段容量（含结尾 NUL，按 UTF-8 字节计）
#define BADGE_TITLE_LEN 37
#define BADGE_NAME_LEN  37
#define BADGE_ORG_LEN   61
#define BADGE_ROLE_LEN  33
#define BADGE_TEL_LEN   33
#define BADGE_EMAIL_LEN 49
#define BADGE_URL_LEN   97
#define BADGE_SSID_LEN  33
#define BADGE_PASS_LEN  65
#define BADGE_TEXT_LEN  161

// 联系方式卡片：自定义字段（字段名 + 内容），最多 6 项。
#define BADGE_CONTACT_MAX_FIELDS 6
#define BADGE_CONTACT_LABEL_LEN 25
#define BADGE_CONTACT_VALUE_LEN 65

// 设备背面 NTAG213 的 NDEF 可用容量（约 137 字节，按常见格式化估算）。
#define BADGE_NTAG213_NDEF_CAPACITY 137

// 图片卡片：屏幕展示 176x176 彩色（RGB565）图片，每槽 64 KB，最多 32 槽。
#define BADGE_IMAGE_SIZE 176
#define BADGE_IMAGE_SLOTS 32
#define BADGE_IMAGE_SLOT_BYTES (BADGE_IMAGE_SIZE * BADGE_IMAGE_SIZE * 2)

// 个人名片大头照：3:4 竖版长方形 96x128 RGB565（24576 字节），存入共用图片槽位。
#define BADGE_AVATAR_SIZE_W 96
#define BADGE_AVATAR_SIZE_H 128
#define BADGE_AVATAR_BYTES (BADGE_AVATAR_SIZE_W * BADGE_AVATAR_SIZE_H * 2)

typedef enum {
    BADGE_TYPE_CARD = 0,  // 个人名片（大头照 + 姓名 / 部门 / 岗位）
    BADGE_TYPE_URL,       // 网址
    BADGE_TYPE_TEL,       // 电话
    BADGE_TYPE_WIFI,      // Wi-Fi
    BADGE_TYPE_TEXT,      // 文本
    BADGE_TYPE_IMAGE,     // 图片（彩色 RGB565，176x176）
    BADGE_TYPE_CONTACT,   // 联系方式（自定义字段）
    BADGE_TYPE_COUNT,
} badge_card_type_t;

typedef enum {
    BADGE_WIFI_WPA = 0,
    BADGE_WIFI_WEP,
    BADGE_WIFI_NONE,
} badge_wifi_enc_t;

typedef struct {
    char label[BADGE_CONTACT_LABEL_LEN];
    char value[BADGE_CONTACT_VALUE_LEN];
} badge_contact_field_t;

typedef struct {
    uint8_t type;
    uint8_t wifi_enc;
    char title[BADGE_TITLE_LEN];
    char name[BADGE_NAME_LEN];
    char org[BADGE_ORG_LEN];      // 个人名片：部门（沿用旧字段名；vCard ORG）
    char tel[BADGE_TEL_LEN];      // 电话卡片
    char email[BADGE_EMAIL_LEN];  // 旧版兼容字段（新界面不再使用）
    char url[BADGE_URL_LEN];      // 网址 / 图片槽位 / 个人名片大头照槽位
    char ssid[BADGE_SSID_LEN];
    char pass[BADGE_PASS_LEN];
    char text[BADGE_TEXT_LEN];
    char role[BADGE_ROLE_LEN];    // 个人名片：岗位（vCard TITLE）
    uint8_t contact_count;        // 联系方式自定义字段数量 0..BADGE_CONTACT_MAX_FIELDS
    badge_contact_field_t contact[BADGE_CONTACT_MAX_FIELDS];
} badge_card_t;

typedef struct {
    uint8_t count;
    uint8_t selected;
    badge_card_t cards[BADGE_MAX_CARDS];
} badge_store_t;

// ---- 字段与卡片基础操作 ----
// 复制字符串到固定容量字段：按 UTF-8 字符边界截断，去掉控制字符；
// allow_newline 为 true 时保留换行（其余控制字符替换为空格）。
void badge_copy_field(char *dst, size_t cap, const char *src, bool allow_newline);

const char *badge_type_name(uint8_t type);
const char *badge_wifi_enc_name(uint8_t enc);
// 网页表单里的加密方式名称：wpa / wep / none。
const char *badge_wifi_enc_key(uint8_t enc);
// 解析加密方式表单值；无法识别时返回 BADGE_WIFI_WPA。
uint8_t badge_wifi_enc_from_key(const char *key);

void badge_store_set_defaults(badge_store_t *s);
// 检测是否为旧版默认 5 张卡片（用于升级后迁移到新版默认卡片）。
bool badge_store_is_legacy_defaults(const badge_store_t *s);
// 检测是否为上一版默认 4 张卡片（名片/联系方式/ WiFi /备注，升级后迁移为新版默认）。
bool badge_store_is_old_defaults(const badge_store_t *s);
// 新增卡片，返回新索引；已满返回 -1。
int badge_store_add(badge_store_t *s, const badge_card_t *card);
bool badge_store_update(badge_store_t *s, int index, const badge_card_t *card);
// 删除卡片；至少保留一张（只剩一张时返回 false）。
bool badge_store_delete(badge_store_t *s, int index);
bool badge_store_select(badge_store_t *s, int index);

// ---- 屏幕显示 ----
// 生成卡片正文多行文本（供设备屏幕显示）。返回写入字节数（不含 NUL）。
size_t badge_card_display(const badge_card_t *c, char *out, size_t cap);

// ---- 图片卡片 / 个人名片大头照 ----
// 读取图片卡片引用的图片槽位（0..BADGE_IMAGE_SLOTS-1，存在 url 字段中）；无效返回 -1。
int badge_card_image_slot(const badge_card_t *c);
// 设置图片卡片的图片槽位；slot 无效时清空引用。
void badge_card_set_image_slot(badge_card_t *c, int slot);
// 读取个人名片大头照的图片槽位（同样存在 url 字段中，96x128 RGB565）；无效返回 -1。
int badge_card_avatar_slot(const badge_card_t *c);
// 设置个人名片大头照槽位；slot 无效时清空引用。
void badge_card_set_avatar_slot(badge_card_t *c, int slot);

// ---- NFC 写卡内容 ----
// 生成放进手机 NFC 写卡工具的内容：
//   名片 -> vCard 3.0 文本；网址 -> URL；电话 -> tel:...；
//   WiFi -> WIFI:T:...;S:...;P:...;;；文本 -> 原文。
// 返回长度；内容为空或容量不足返回 0。
size_t badge_nfc_payload(const badge_card_t *c, char *out, size_t cap);
// 估算写入 NTAG213 时占用的 NDEF 字节数（含记录头；WiFi 按 WSC 记录估算）。
int badge_ndef_estimate(const badge_card_t *c, size_t payload_len);
// 给网页展示的写卡方式提示（中文短句）。
const char *badge_nfc_tool_hint(uint8_t type);

// ---- 网页表单与 JSON ----
// 在 application/x-www-form-urlencoded 中取 key 的值并做 URL 解码（含 UTF-8 尾部修正）。
bool badge_form_get(const char *form, const char *key, char *out, size_t cap);
// 把表单解析为卡片字段与索引（index=-1 表示新建）。类型非法返回 false。
bool badge_form_to_card(const char *form, badge_card_t *card, int *index);
// 单张卡片的 JSON 对象文本（不含数组括号与逗号）。
size_t badge_card_to_json(const badge_card_t *c, char *out, size_t cap);
// 生成整份状态的 JSON（cards 数组 + selected + timeout + brightness）。
// 始终以 NUL 结尾；返回写入长度（截断时等于 cap-1）。
size_t badge_store_to_json(const badge_store_t *s, uint16_t timeout_s,
                           uint8_t brightness_pct, char *out, size_t cap);
// JSON 字符串转义（不含两侧引号）。返回需要写入的长度（与 snprintf 一致）。
size_t badge_json_escape(const char *src, char *out, size_t cap);

// ---- 日期与时间显示 ----
// 时间展示制式：关闭（不显示）/ 24 小时 / 12 小时。
#define BADGE_TIME_MODE_OFF 0
#define BADGE_TIME_MODE_24H 1
#define BADGE_TIME_MODE_12H 2
bool badge_time_mode_valid(uint8_t mode);
// 公历日期转农历年月名称（如 "农历丙午年冬月"、"农历乙巳年闰六月"）。
// 支持公历 1901-2100 年；超出范围或日期无效返回 false。
bool badge_lunar_year_month(int year, int month, int day, char *out, size_t cap);
// 格式化日期 "2026.12.21"；返回写入字节数。
size_t badge_format_date(int year, int month, int day, char *out, size_t cap);
// 格式化时间：24h -> "14:35:08"；12h -> "02:35:08 PM"；OFF 返回 0。
size_t badge_format_time(int hour, int minute, int second, uint8_t mode,
                         char *out, size_t cap);
