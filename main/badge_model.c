// main/badge_model.c —— 随身工牌纯逻辑实现（可在主机编译测试）。
#include "badge_model.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// ---------- UTF-8 与字段处理 ----------

static size_t utf8_char_len(unsigned char c)
{
    if (c < 0x80) return 1;
    if ((c & 0xE0) == 0xC0) return 2;
    if ((c & 0xF0) == 0xE0) return 3;
    if ((c & 0xF8) == 0xF0) return 4;
    return 1;
}

void badge_copy_field(char *dst, size_t cap, const char *src, bool allow_newline)
{
    if (!dst || cap == 0) return;
    dst[0] = '\0';
    if (!src) return;
    const unsigned char *p = (const unsigned char *)src;
    size_t out = 0;
    while (*p && out + 1 < cap) {
        const unsigned char c = *p;
        if (c == '\r') {
            p++;
            continue;
        }
        if (c == '\n' && allow_newline) {
            if (out + 1 < cap) dst[out++] = '\n';
            p++;
            continue;
        }
        if (c < 0x20 || c == 0x7F) {
            // 单行字段里把制表符/换行等替换为空格，其余控制字符直接丢弃。
            if ((c == '\n' || c == '\t') && out > 0 && dst[out - 1] != ' ' && out + 1 < cap) {
                dst[out++] = ' ';
            }
            p++;
            continue;
        }
        const size_t clen = utf8_char_len(c);
        size_t avail = 0;
        while (avail < clen && p[avail] != '\0') avail++;
        if (avail < clen) break;  // 源字符串尾部是不完整 UTF-8，丢弃
        if (out + clen >= cap) break;
        memcpy(dst + out, p, clen);
        out += clen;
        p += clen;
    }
    dst[out] = '\0';
}

// ---------- 类型名称 ----------

const char *badge_type_name(uint8_t type)
{
    switch (type) {
    case BADGE_TYPE_CARD: return "名片";
    case BADGE_TYPE_URL:  return "网址";
    case BADGE_TYPE_TEL:  return "电话";
    case BADGE_TYPE_WIFI: return "WiFi";
    case BADGE_TYPE_TEXT: return "文本";
    case BADGE_TYPE_IMAGE: return "图片";
    case BADGE_TYPE_CONTACT: return "联系方式";
    default:              return "文本";
    }
}

const char *badge_wifi_enc_name(uint8_t enc)
{
    switch (enc) {
    case BADGE_WIFI_WPA:  return "WPA/WPA2";
    case BADGE_WIFI_WEP:  return "WEP";
    case BADGE_WIFI_NONE: return "无密码";
    default:              return "WPA/WPA2";
    }
}

const char *badge_wifi_enc_key(uint8_t enc)
{
    switch (enc) {
    case BADGE_WIFI_WEP:  return "wep";
    case BADGE_WIFI_NONE: return "none";
    default:              return "wpa";
    }
}

uint8_t badge_wifi_enc_from_key(const char *key)
{
    if (!key) return BADGE_WIFI_WPA;
    if (strcmp(key, "wep") == 0) return BADGE_WIFI_WEP;
    if (strcmp(key, "none") == 0) return BADGE_WIFI_NONE;
    return BADGE_WIFI_WPA;
}

// ---------- 默认卡片与存储操作 ----------

static void set_card(badge_card_t *c, uint8_t type, const char *title, const char *name,
                     const char *org, const char *role, const char *tel, const char *email,
                     const char *url, const char *ssid, const char *pass, uint8_t wenc,
                     const char *text)
{
    memset(c, 0, sizeof(*c));
    c->type = type;
    c->wifi_enc = wenc;
    badge_copy_field(c->title, sizeof(c->title), title, false);
    badge_copy_field(c->name, sizeof(c->name), name, false);
    badge_copy_field(c->org, sizeof(c->org), org, false);
    badge_copy_field(c->role, sizeof(c->role), role, false);
    badge_copy_field(c->tel, sizeof(c->tel), tel, false);
    badge_copy_field(c->email, sizeof(c->email), email, false);
    badge_copy_field(c->url, sizeof(c->url), url, false);
    badge_copy_field(c->ssid, sizeof(c->ssid), ssid, false);
    badge_copy_field(c->pass, sizeof(c->pass), pass, false);
    badge_copy_field(c->text, sizeof(c->text), text, true);
}

static void card_set_contact(badge_card_t *c, int idx, const char *label, const char *value)
{
    if (!c || idx < 0 || idx >= BADGE_CONTACT_MAX_FIELDS) return;
    badge_copy_field(c->contact[idx].label, sizeof(c->contact[idx].label), label, false);
    badge_copy_field(c->contact[idx].value, sizeof(c->contact[idx].value), value, false);
    if (c->contact[idx].value[0] && (idx + 1) > c->contact_count) {
        c->contact_count = (uint8_t)(idx + 1);
    }
}

void badge_store_set_defaults(badge_store_t *s)
{
    if (!s) return;
    memset(s, 0, sizeof(*s));
    set_card(&s->cards[0], BADGE_TYPE_CARD, "个人名片", "你的名字", "部门", "岗位",
             "", "", "", "", "", 0, "");
    set_card(&s->cards[1], BADGE_TYPE_CONTACT, "联系方式", "", "", "",
             "", "", "", "", "", 0, "");
    card_set_contact(&s->cards[1], 0, "电话", "138 0000 0000");
    card_set_contact(&s->cards[1], 1, "邮箱", "name@example.com");
    set_card(&s->cards[2], BADGE_TYPE_WIFI, "家中 WiFi", "", "", "", "", "", "",
             "MyHomeWiFi", "12345678", BADGE_WIFI_WPA, "");
    set_card(&s->cards[3], BADGE_TYPE_TEXT, "备注", "", "", "", "", "", "", "", "", 0,
             "轻碰设备背面可读取这张卡片。");
    s->count = 4;
    s->selected = 0;
}

bool badge_store_is_legacy_defaults(const badge_store_t *s)
{
    if (!s || s->count != 5) return false;
    // 逐张构造并比较，避免在任务栈上分配整份 badge_store_t。
    badge_card_t old;
    set_card(&old, BADGE_TYPE_CARD, "我的名片", "你的名字", "公司 / 职位", "",
             "138 0000 0000", "name@example.com", "https://example.com", "", "", 0, "");
    if (memcmp(&s->cards[0], &old, sizeof(old)) != 0) return false;
    set_card(&old, BADGE_TYPE_URL, "个人官网", "", "", "", "", "", "https://example.com",
             "", "", 0, "");
    if (memcmp(&s->cards[1], &old, sizeof(old)) != 0) return false;
    set_card(&old, BADGE_TYPE_TEL, "我的电话", "", "", "", "13800000000", "", "",
             "", "", 0, "");
    if (memcmp(&s->cards[2], &old, sizeof(old)) != 0) return false;
    set_card(&old, BADGE_TYPE_WIFI, "家中 WiFi", "", "", "", "", "", "",
             "MyHomeWiFi", "12345678", BADGE_WIFI_WPA, "");
    if (memcmp(&s->cards[3], &old, sizeof(old)) != 0) return false;
    set_card(&old, BADGE_TYPE_TEXT, "备注", "", "", "", "", "", "", "", "", 0,
             "轻碰设备背面可读取这张卡片。");
    return memcmp(&s->cards[4], &old, sizeof(old)) == 0;
}

bool badge_store_is_old_defaults(const badge_store_t *s)
{
    if (!s || s->count != 4) return false;
    badge_card_t old;
    set_card(&old, BADGE_TYPE_CARD, "我的名片", "你的名字", "岗位", "",
             "138 0000 0000", "name@example.com", "", "", "", 0, "");
    if (memcmp(&s->cards[0], &old, sizeof(old)) != 0) return false;
    set_card(&old, BADGE_TYPE_CARD, "联系方式", "", "", "",
             "13800000000", "name@example.com", "", "", "", 0, "");
    if (memcmp(&s->cards[1], &old, sizeof(old)) != 0) return false;
    set_card(&old, BADGE_TYPE_WIFI, "家中 WiFi", "", "", "", "", "", "",
             "MyHomeWiFi", "12345678", BADGE_WIFI_WPA, "");
    if (memcmp(&s->cards[2], &old, sizeof(old)) != 0) return false;
    set_card(&old, BADGE_TYPE_TEXT, "备注", "", "", "", "", "", "", "", "", 0,
             "轻碰设备背面可读取这张卡片。");
    return memcmp(&s->cards[3], &old, sizeof(old)) == 0;
}

int badge_store_add(badge_store_t *s, const badge_card_t *card)
{
    if (!s || !card || s->count >= BADGE_MAX_CARDS) return -1;
    s->cards[s->count] = *card;
    const int idx = s->count;
    s->count++;
    return idx;
}

bool badge_store_update(badge_store_t *s, int index, const badge_card_t *card)
{
    if (!s || !card || index < 0 || index >= s->count) return false;
    s->cards[index] = *card;
    return true;
}

bool badge_store_delete(badge_store_t *s, int index)
{
    if (!s || index < 0 || index >= s->count) return false;
    if (s->count <= 1) return false;  // 至少保留一张卡片
    for (int i = index; i + 1 < s->count; i++) {
        s->cards[i] = s->cards[i + 1];
    }
    s->count--;
    memset(&s->cards[s->count], 0, sizeof(s->cards[s->count]));
    if (s->selected == index) {
        s->selected = (uint8_t)(index < s->count ? index : s->count - 1);
    } else if (s->selected > index) {
        s->selected--;
    }
    return true;
}

bool badge_store_select(badge_store_t *s, int index)
{
    if (!s || index < 0 || index >= s->count) return false;
    s->selected = (uint8_t)index;
    return true;
}

// ---------- 屏幕显示文本 ----------

typedef struct {
    char *buf;
    size_t cap;
    size_t len;
} strbuf_t;

static void sb_puts(strbuf_t *sb, const char *s)
{
    if (!sb || !s) return;
    while (*s && sb->len + 1 < sb->cap) {
        sb->buf[sb->len++] = *s++;
    }
    sb->buf[sb->len] = '\0';
}

static void sb_printf(strbuf_t *sb, const char *fmt, ...)
{
    if (!sb || sb->len + 1 >= sb->cap) return;
    va_list ap;
    va_start(ap, fmt);
    const int n = vsnprintf(sb->buf + sb->len, sb->cap - sb->len, fmt, ap);
    va_end(ap);
    if (n > 0) {
        const size_t rem = sb->cap - sb->len - 1;
        sb->len += ((size_t)n < rem) ? (size_t)n : rem;
    }
}

static void sb_line(strbuf_t *sb, const char *label, const char *value)
{
    if (!value || !value[0]) return;
    if (sb->len > 0) sb_puts(sb, "\n");
    if (label && label[0]) {
        sb_printf(sb, "%s %s", label, value);
    } else {
        sb_puts(sb, value);
    }
}

size_t badge_card_display(const badge_card_t *c, char *out, size_t cap)
{
    if (!out || cap == 0) return 0;
    out[0] = '\0';
    if (!c) return 0;
    strbuf_t sb = {out, cap, 0};
    switch (c->type) {
    case BADGE_TYPE_CARD:
        sb_line(&sb, "姓名", c->name);
        sb_line(&sb, "部门", c->org);
        sb_line(&sb, "岗位", c->role);
        break;
    case BADGE_TYPE_CONTACT: {
        const int n = (int)c->contact_count > BADGE_CONTACT_MAX_FIELDS
                      ? BADGE_CONTACT_MAX_FIELDS : (int)c->contact_count;
        for (int i = 0; i < n; i++) {
            if (!c->contact[i].value[0]) continue;
            sb_line(&sb, c->contact[i].label, c->contact[i].value);
        }
        break;
    }
    case BADGE_TYPE_IMAGE:
        sb_line(&sb, NULL, c->text[0] ? c->text : "图片卡片");
        break;
    case BADGE_TYPE_URL:
        sb_line(&sb, "网址", c->url);
        break;
    case BADGE_TYPE_TEL:
        sb_line(&sb, "电话", c->tel);
        break;
    case BADGE_TYPE_WIFI:
        sb_line(&sb, "网络", c->ssid);
        sb_line(&sb, "密码", (c->pass[0] || c->wifi_enc != BADGE_WIFI_NONE) ? c->pass : "无");
        sb_line(&sb, "加密", badge_wifi_enc_name(c->wifi_enc));
        break;
    case BADGE_TYPE_TEXT:
    default:
        sb_puts(&sb, c->text[0] ? c->text : c->title);
        break;
    }
    if (sb.len == 0) sb_puts(&sb, "（空卡片）");
    return sb.len;
}

// ---------- 日期时间与农历 ----------

// 农历数据表：1901-2100 年（共 200 年）。
// 低 4 位 = 闰月月份（0 表示无闰月，1..12 为闰几月）；
// bit (3 + m) = 该农历年第 m 个“原始月序”（m=1..13，闰月插在闰月后）的天数：
// 1 = 30 天，0 = 29 天。数据由 .NET ChineseLunisolarCalendar 生成并校验。
static const uint32_t k_lunar_year_info[200] = {
    0x00007520u, 0x0000EA50u, 0x000164A5u, 0x000064B0u,
    0x0000A9B0u, 0x00015564u, 0x000056A0u, 0x0000B590u,
    0x00017522u, 0x00007520u, 0x0001B256u, 0x0000B250u,
    0x0000A4B0u, 0x00014AB5u, 0x00002AD0u, 0x000056B0u,
    0x0000B692u, 0x0000DA90u, 0x0001D927u, 0x0000E920u,
    0x0000D250u, 0x0001A4D5u, 0x0000A560u, 0x00002B60u,
    0x00015B54u, 0x00006D40u, 0x0000EA90u, 0x0001E922u,
    0x0000E920u, 0x0000D266u, 0x000052B0u, 0x0000A570u,
    0x00012B65u, 0x0000B5A0u, 0x00006D40u, 0x0000EC93u,
    0x00007490u, 0x00016937u, 0x0000A930u, 0x000052B0u,
    0x0000A5B6u, 0x0000AAD0u, 0x000056A0u, 0x0001B554u,
    0x0000BA40u, 0x0000B490u, 0x0001A932u, 0x0000A950u,
    0x000152D7u, 0x00005360u, 0x0000AAD0u, 0x00015AA5u,
    0x00005B20u, 0x0000DA50u, 0x0001D4A3u, 0x0000D4A0u,
    0x0000A958u, 0x0000A970u, 0x00005560u, 0x0000AB56u,
    0x0000AD50u, 0x00006D20u, 0x0000EA54u, 0x0000EA50u,
    0x000064A0u, 0x0000C973u, 0x0000A9B0u, 0x000155A7u,
    0x000056A0u, 0x0000B690u, 0x00017525u, 0x0000B520u,
    0x0000B250u, 0x000164B4u, 0x0000A4B0u, 0x00014AB8u,
    0x00002AD0u, 0x000056D0u, 0x0000B696u, 0x0000DA90u,
    0x0000D920u, 0x0001D254u, 0x0000D250u, 0x0001A4DAu,
    0x0000A560u, 0x00002B60u, 0x00005B56u, 0x00006D50u,
    0x0000EA90u, 0x0001E925u, 0x0000E920u, 0x0000D260u,
    0x0000A563u, 0x0000A570u, 0x00014D68u, 0x000035A0u,
    0x00006D50u, 0x00016C95u, 0x00007490u, 0x00006930u,
    0x000152B4u, 0x000052B0u, 0x0000A5B0u, 0x000155A2u,
    0x000056A0u, 0x0001B557u, 0x0000BA40u, 0x0000B490u,
    0x0001A935u, 0x0000A950u, 0x000052D0u, 0x0000AAD4u,
    0x0000AB50u, 0x00015AA9u, 0x00005D20u, 0x0000DA50u,
    0x0001D4A6u, 0x0000D4A0u, 0x0000C950u, 0x000152E4u,
    0x00005560u, 0x0000AB50u, 0x00015B22u, 0x00006D20u,
    0x0000EA56u, 0x00007250u, 0x000064B0u, 0x0000C975u,
    0x0000CAB0u, 0x000055A0u, 0x0000AD63u, 0x0000B690u,
    0x0001752Bu, 0x0000B520u, 0x0000B250u, 0x0001A4B6u,
    0x0000A4B0u, 0x00004AB0u, 0x000055B5u, 0x00005AD0u,
    0x0000B6A0u, 0x0001B522u, 0x0000D920u, 0x0001D257u,
    0x0000D250u, 0x0000A550u, 0x00014AD5u, 0x00004B60u,
    0x00005B50u, 0x0000DAA3u, 0x0000EC90u, 0x0001E928u,
    0x0000E920u, 0x0000D260u, 0x0000A566u, 0x0000A570u,
    0x00004D60u, 0x00006D54u, 0x00007550u, 0x00007490u,
    0x0000E933u, 0x00006930u, 0x000152B7u, 0x000052B0u,
    0x0000A5B0u, 0x000155A5u, 0x000056A0u, 0x0000B650u,
    0x000174A4u, 0x0000B4A0u, 0x0001A958u, 0x0000A950u,
    0x000052D0u, 0x0000AAD6u, 0x0000AB50u, 0x00005AA0u,
    0x0000BA54u, 0x0000DA50u, 0x0000D4A0u, 0x0001C953u,
    0x0000C960u, 0x000194E7u, 0x00005560u, 0x0000AB50u,
    0x00015B25u, 0x00006D20u, 0x0000EA50u, 0x0000E4A4u,
    0x000064B0u, 0x0000C978u, 0x00004AB0u, 0x000055B0u,
    0x0000AD66u, 0x0000B6A0u, 0x00007520u, 0x00017254u,
    0x0000B250u, 0x0000A8B0u, 0x000149B2u, 0x00004AB0u,
};

// 公历日期的天数序号（Howard Hinnant days_from_civil）。
static int64_t days_from_civil(int y, unsigned m, unsigned d)
{
    y -= m <= 2;
    const int64_t era = (y >= 0 ? y : y - 399) / 400;
    const unsigned yoe = (unsigned)(y - era * 400);
    const unsigned doy = (153u * (m + (m > 2 ? -3 : 9)) + 2u) / 5u + d - 1u;
    const unsigned doe = yoe * 365u + yoe / 4u - yoe / 100u + doy;
    return era * 146097 + (int64_t)doe - 719468;
}

bool badge_time_mode_valid(uint8_t mode)
{
    return mode <= BADGE_TIME_MODE_12H;
}

bool badge_lunar_year_month(int year, int month, int day, char *out, size_t cap)
{
    if (!out || cap == 0) return false;
    out[0] = '\0';
    if (year < 1901 || year > 2100 || month < 1 || month > 12 || day < 1 || day > 31) {
        return false;
    }
    static const uint8_t k_mdays[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    int dim = k_mdays[month - 1];
    if (month == 2 && ((year % 4 == 0 && year % 100 != 0) || year % 400 == 0)) dim = 29;
    if (day > dim) return false;

    int64_t offset = days_from_civil(year, (unsigned)month, (unsigned)day) -
                     days_from_civil(1901, 2, 19);  // 1901-02-19 = 农历辛丑年正月初一
    if (offset < 0) return false;

    static const char *const k_stems[10] = {"甲", "乙", "丙", "丁", "戊",
                                            "己", "庚", "辛", "壬", "癸"};
    static const char *const k_branches[12] = {"子", "丑", "寅", "卯", "辰", "巳",
                                               "午", "未", "申", "酉", "戌", "亥"};
    static const char *const k_months[13] = {
        "", "正月", "二月", "三月", "四月", "五月", "六月",
        "七月", "八月", "九月", "十月", "冬月", "腊月"
    };

    for (int yi = 0; yi < (int)(sizeof(k_lunar_year_info) / sizeof(k_lunar_year_info[0])); yi++) {
        const uint32_t info = k_lunar_year_info[yi];
        const int leap_month = (int)(info & 0xFu);  // 0=无闰月；1..12=闰几月
        const int raw_count = leap_month > 0 ? 13 : 12;
        int year_days = 0;
        for (int raw = 1; raw <= raw_count; raw++) {
            year_days += (info & (1u << (3 + raw))) ? 30 : 29;
        }
        if (offset >= year_days) {
            offset -= year_days;
            continue;
        }
        const int lunar_year = 1901 + yi;
        for (int raw = 1; raw <= raw_count; raw++) {
            const int days = (info & (1u << (3 + raw))) ? 30 : 29;
            if (offset >= days) {
                offset -= days;
                continue;
            }
            int actual_month;
            bool is_leap = false;
            if (leap_month == 0) {
                actual_month = raw;
            } else if (raw < leap_month + 1) {
                actual_month = raw;
            } else if (raw == leap_month + 1) {
                actual_month = leap_month;
                is_leap = true;
            } else {
                actual_month = raw - 1;
            }
            const int sg = ((lunar_year - 4) % 10 + 10) % 10;
            const int bg = ((lunar_year - 4) % 12 + 12) % 12;
            snprintf(out, cap, "农历%s%s年%s%s", k_stems[sg], k_branches[bg],
                     is_leap ? "闰" : "", k_months[actual_month]);
            return true;
        }
    }
    return false;
}

size_t badge_format_date(int year, int month, int day, char *out, size_t cap)
{
    if (!out || cap == 0) return 0;
    const int n = snprintf(out, cap, "%04d.%02d.%02d", year, month, day);
    if (n < 0) out[0] = '\0';
    return n > 0 ? (size_t)n : 0;
}

size_t badge_format_time(int hour, int minute, int second, uint8_t mode,
                         char *out, size_t cap)
{
    if (!out || cap == 0) return 0;
    out[0] = '\0';
    int n = -1;
    if (mode == BADGE_TIME_MODE_24H) {
        n = snprintf(out, cap, "%02d:%02d:%02d", hour, minute, second);
    } else if (mode == BADGE_TIME_MODE_12H) {
        int h12 = hour % 12;
        if (h12 == 0) h12 = 12;
        n = snprintf(out, cap, "%02d:%02d:%02d %s", h12, minute, second,
                     hour < 12 ? "AM" : "PM");
    }
    if (n < 0) out[0] = '\0';
    return n > 0 ? (size_t)n : 0;
}

// ---------- 图片卡片 / 个人名片大头照 ----------

static int parse_slot_field(const char *url)
{
    if (!url || !url[0]) return -1;
    const char *p = url;
    if (*p < '0' || *p > '9') return -1;
    long v = 0;
    int digits = 0;
    while (*p >= '0' && *p <= '9') {
        v = v * 10 + (*p - '0');
        if (v >= BADGE_IMAGE_SLOTS || digits > 3) return -1;
        digits++;
        p++;
    }
    if (*p != '\0') return -1;
    return (int)v;
}

static void write_slot_field(badge_card_t *c, int slot)
{
    if (!c) return;
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS) {
        c->url[0] = '\0';
        return;
    }
    char buf[12];
    snprintf(buf, sizeof(buf), "%d", slot);
    badge_copy_field(c->url, sizeof(c->url), buf, false);
}

int badge_card_image_slot(const badge_card_t *c)
{
    if (!c || c->type != BADGE_TYPE_IMAGE) return -1;
    return parse_slot_field(c->url);
}

void badge_card_set_image_slot(badge_card_t *c, int slot)
{
    write_slot_field(c, slot);
}

int badge_card_avatar_slot(const badge_card_t *c)
{
    if (!c || c->type != BADGE_TYPE_CARD) return -1;
    return parse_slot_field(c->url);
}

void badge_card_set_avatar_slot(badge_card_t *c, int slot)
{
    if (!c || c->type != BADGE_TYPE_CARD) return;
    write_slot_field(c, slot);
}

// ---------- NFC 写卡内容 ----------

// vCard 文本值转义：反斜杠、分号、逗号加反斜杠，换行写成 \n。
static void vcard_escape_append(strbuf_t *sb, const char *src)
{
    if (!src) return;
    for (const unsigned char *p = (const unsigned char *)src; *p; p++) {
        if (*p == '\r') continue;
        if (*p == '\n') {
            sb_puts(sb, "\\n");
        } else if (*p == '\\' || *p == ';' || *p == ',') {
            if (sb->len + 2 < sb->cap) {
                sb->buf[sb->len++] = '\\';
                sb->buf[sb->len] = '\0';
            }
            char ch[2] = {(char)*p, '\0'};
            sb_puts(sb, ch);
        } else {
            char ch[2] = {(char)*p, '\0'};
            sb_puts(sb, ch);
        }
    }
}

static void vcard_field(strbuf_t *sb, const char *prop, const char *value)
{
    if (!value || !value[0]) return;
    sb_puts(sb, prop);
    sb_puts(sb, ":");
    vcard_escape_append(sb, value);
    sb_puts(sb, "\r\n");
}

// Wi-Fi 二维码/NDEF 规范转义：反斜杠、分号、逗号、双引号、冒号。
static void wifi_escape_append(strbuf_t *sb, const char *src)
{
    if (!src) return;
    for (const unsigned char *p = (const unsigned char *)src; *p; p++) {
        const char c = (char)*p;
        if (c == '\\' || c == ';' || c == ',' || c == '"' || c == ':') {
            if (sb->len + 2 < sb->cap) {
                sb->buf[sb->len++] = '\\';
                sb->buf[sb->len] = '\0';
            }
        }
        char ch[2] = {c, '\0'};
        sb_puts(sb, ch);
    }
}

// 字段名关键词匹配（ASCII 忽略大小写，中文按原字节比较）。
static bool label_contains_ci(const char *label, const char *key)
{
    if (!label || !key || !key[0]) return false;
    for (const char *p = label; *p; p++) {
        const char *a = p;
        const char *b = key;
        while (*a && *b) {
            unsigned char ca = (unsigned char)*a;
            unsigned char cb = (unsigned char)*b;
            if (ca >= 'A' && ca <= 'Z') ca = (unsigned char)(ca + 32);
            if (cb >= 'A' && cb <= 'Z') cb = (unsigned char)(cb + 32);
            if (ca != cb) break;
            a++;
            b++;
        }
        if (*b == '\0') return true;
    }
    return false;
}

static bool contact_label_is_tel(const char *label)
{
    return label_contains_ci(label, "电话") || label_contains_ci(label, "手机") ||
           label_contains_ci(label, "座机") || label_contains_ci(label, "tel") ||
           label_contains_ci(label, "phone");
}

static bool contact_label_is_email(const char *label)
{
    return label_contains_ci(label, "邮箱") || label_contains_ci(label, "邮件") ||
           label_contains_ci(label, "email") || label_contains_ci(label, "mail");
}

static bool contact_label_is_url(const char *label)
{
    return label_contains_ci(label, "网址") || label_contains_ci(label, "官网") ||
           label_contains_ci(label, "网站") || label_contains_ci(label, "主页") ||
           label_contains_ci(label, "url") || label_contains_ci(label, "web") ||
           label_contains_ci(label, "site");
}

size_t badge_nfc_payload(const badge_card_t *c, char *out, size_t cap)
{
    if (!out || cap == 0) return 0;
    out[0] = '\0';
    if (!c) return 0;
    strbuf_t sb = {out, cap, 0};
    switch (c->type) {
    case BADGE_TYPE_CARD: {
        const char *fn = c->name;
        if (!fn[0] && !c->org[0] && !c->role[0]) return 0;
        sb_puts(&sb, "BEGIN:VCARD\r\nVERSION:3.0\r\n");
        vcard_field(&sb, "FN", fn);
        vcard_field(&sb, "ORG", c->org);     // 部门
        vcard_field(&sb, "TITLE", c->role);  // 岗位
        sb_puts(&sb, "END:VCARD");
        break;
    }
    case BADGE_TYPE_CONTACT: {
        const int n = (int)c->contact_count > BADGE_CONTACT_MAX_FIELDS
                      ? BADGE_CONTACT_MAX_FIELDS : (int)c->contact_count;
        bool any = false;
        for (int i = 0; i < n; i++) {
            if (c->contact[i].label[0] && c->contact[i].value[0]) any = true;
        }
        if (!any) return 0;
        sb_puts(&sb, "BEGIN:VCARD\r\nVERSION:3.0\r\n");
        vcard_field(&sb, "FN", c->title[0] ? c->title : "联系方式");
        strbuf_t note = {NULL, 0, 0};
        char note_buf[512];
        note.buf = note_buf;
        note.cap = sizeof(note_buf);
        note.len = 0;
        note_buf[0] = '\0';
        for (int i = 0; i < n; i++) {
            const char *label = c->contact[i].label;
            const char *value = c->contact[i].value;
            if (!label[0] || !value[0]) continue;
            if (contact_label_is_tel(label)) {
                vcard_field(&sb, "TEL", value);
            } else if (contact_label_is_email(label)) {
                vcard_field(&sb, "EMAIL", value);
            } else if (contact_label_is_url(label)) {
                vcard_field(&sb, "URL", value);
            } else {
                if (note.len > 0) sb_puts(&note, "\\n");
                vcard_escape_append(&note, label);
                sb_puts(&note, ": ");
                vcard_escape_append(&note, value);
            }
        }
        if (note.len > 0) {
            sb_puts(&sb, "NOTE:");
            sb_puts(&sb, note_buf);
            sb_puts(&sb, "\r\n");
        }
        sb_puts(&sb, "END:VCARD");
        break;
    }
    case BADGE_TYPE_URL: {
        if (!c->url[0]) return 0;
        if (strncmp(c->url, "http://", 7) != 0 && strncmp(c->url, "https://", 8) != 0) {
            sb_puts(&sb, "https://");
        }
        sb_puts(&sb, c->url);
        break;
    }
    case BADGE_TYPE_TEL: {
        if (!c->tel[0]) return 0;
        if (strncmp(c->tel, "tel:", 4) != 0) sb_puts(&sb, "tel:");
        for (const char *p = c->tel; *p; p++) {
            if (*p == ' ' || *p == '-' || *p == '\t') continue;
            char ch[2] = {*p, '\0'};
            sb_puts(&sb, ch);
        }
        break;
    }
    case BADGE_TYPE_WIFI: {
        if (!c->ssid[0]) return 0;
        sb_puts(&sb, "WIFI:T:");
        if (c->wifi_enc == BADGE_WIFI_NONE) {
            sb_puts(&sb, "nopass");
            sb_puts(&sb, ";S:");
            wifi_escape_append(&sb, c->ssid);
            sb_puts(&sb, ";;");
        } else {
            sb_puts(&sb, c->wifi_enc == BADGE_WIFI_WEP ? "WEP" : "WPA");
            sb_puts(&sb, ";S:");
            wifi_escape_append(&sb, c->ssid);
            sb_puts(&sb, ";P:");
            wifi_escape_append(&sb, c->pass);
            sb_puts(&sb, ";;");
        }
        break;
    }
    case BADGE_TYPE_IMAGE:
        return 0;  // 图片卡片不支持写入 NFC 标签
    case BADGE_TYPE_TEXT:
    default:
        if (!c->text[0]) return 0;
        sb_puts(&sb, c->text);
        break;
    }
    return sb.len;
}

int badge_ndef_estimate(const badge_card_t *c, size_t payload_len)
{
    if (!c || c->type == BADGE_TYPE_IMAGE) return 0;
    // NDEF 短记录：header(1) + type_len(1) + payload_len(1) + type + payload；
    // 超 255 字节时 payload_len 占 4 字节（反正远超 NTAG213 容量）。
    const int long_hdr = payload_len > 255 ? 3 : 0;
    if (c->type == BADGE_TYPE_CARD || c->type == BADGE_TYPE_CONTACT) {
        return 3 + long_hdr + 10 /*text/vcard*/ + (int)payload_len;
    }
    if (c->type == BADGE_TYPE_URL || c->type == BADGE_TYPE_TEL) {
        return 3 + long_hdr + 1 /*'U'*/ + 1 /*URI 前缀字节*/ + (int)payload_len;
    }
    if (c->type == BADGE_TYPE_WIFI) {
        // WSC MIME 记录（application/vnd.wfa.wsc）估算：
        // 类型 23 字节 + 固定 TLV 约 35 字节 + SSID + 密码。
        const size_t wsc = 35 + strlen(c->ssid) + (c->wifi_enc == BADGE_WIFI_NONE ? 0 : strlen(c->pass));
        return 3 + long_hdr + 23 + (int)wsc;
    }
    // 文本记录：'T' + 状态字节 + 语言码 "zh" + 文本
    return 3 + long_hdr + 1 + 3 + (int)payload_len;
}

const char *badge_nfc_tool_hint(uint8_t type)
{
    switch (type) {
    case BADGE_TYPE_CARD:
    case BADGE_TYPE_CONTACT:
        return "在 NFC 写卡工具选择「vCard/联系人」或「文本」记录，粘贴整段内容";
    case BADGE_TYPE_URL:
        return "在 NFC 写卡工具选择「URL/网址」记录，粘贴网址";
    case BADGE_TYPE_TEL:
        return "在 NFC 写卡工具选择「电话/URI」记录，粘贴 tel: 开头的内容";
    case BADGE_TYPE_WIFI:
        return "在 NFC 写卡工具选择「Wi-Fi」记录，填入网络名称、密码与加密方式";
    case BADGE_TYPE_IMAGE:
        return "图片卡片不能写入 NFC 标签，轻碰设备即可查看";
    case BADGE_TYPE_TEXT:
    default:
        return "在 NFC 写卡工具选择「文本」记录，粘贴内容";
    }
}

// ---------- 表单解析 ----------

static int hex_val(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void trim_incomplete_utf8_tail(char *s, size_t len)
{
    if (len == 0) return;
    size_t i = len;
    while (i > 0 && ((unsigned char)s[i - 1] & 0xC0) == 0x80) i--;
    if (i == 0) return;
    const unsigned char lead = (unsigned char)s[i - 1];
    const size_t need = utf8_char_len(lead);
    if (need > 1 && (len - (i - 1)) < need) {
        s[i - 1] = '\0';
    }
}

bool badge_form_get(const char *form, const char *key, char *out, size_t cap)
{
    if (!out || cap == 0) return false;
    out[0] = '\0';
    if (!form || !key) return false;
    const size_t klen = strlen(key);
    const char *p = form;
    while (*p) {
        const char *amp = strchr(p, '&');
        const size_t seg_len = amp ? (size_t)(amp - p) : strlen(p);
        const char *eq = memchr(p, '=', seg_len);
        const size_t name_len = eq ? (size_t)(eq - p) : seg_len;
        if (name_len == klen && memcmp(p, key, klen) == 0) {
            size_t o = 0;
            if (eq) {
                const char *v = eq + 1;
                const size_t vlen = seg_len - name_len - 1;
                for (size_t i = 0; i < vlen; i++) {
                    char c = v[i];
                    if (c == '+') {
                        c = ' ';
                    } else if (c == '%' && i + 2 < vlen) {
                        const int h = hex_val(v[i + 1]);
                        const int l = hex_val(v[i + 2]);
                        if (h >= 0 && l >= 0) {
                            c = (char)((h << 4) | l);
                            i += 2;
                        }
                    }
                    if (o + 1 < cap) {
                        out[o++] = c;
                    } else {
                        break;
                    }
                }
            }
            out[o] = '\0';
            trim_incomplete_utf8_tail(out, o);
            return true;
        }
        if (!amp) break;
        p = amp + 1;
    }
    return false;
}

static void form_field(const char *form, const char *key, char *dst, size_t cap,
                       bool allow_newline)
{
    char raw[BADGE_TEXT_LEN + 64];
    if (!badge_form_get(form, key, raw, sizeof(raw))) {
        if (cap > 0) dst[0] = '\0';
        return;
    }
    badge_copy_field(dst, cap, raw, allow_newline);
}

static int form_int(const char *form, const char *key, int fallback)
{
    char tmp[16];
    if (!badge_form_get(form, key, tmp, sizeof(tmp)) || tmp[0] == '\0') return fallback;
    char *end = NULL;
    const long v = strtol(tmp, &end, 10);
    if (end == tmp) return fallback;
    return (int)v;
}

bool badge_form_to_card(const char *form, badge_card_t *card, int *index)
{
    if (!form || !card) return false;
    const int idx = form_int(form, "index", -1);
    const int type = form_int(form, "type", -1);
    if (type < 0 || type >= BADGE_TYPE_COUNT) return false;
    memset(card, 0, sizeof(*card));
    card->type = (uint8_t)type;
    int wenc = form_int(form, "wenc", 0);
    if (wenc < 0 || wenc >= 3) wenc = 0;
    card->wifi_enc = (uint8_t)wenc;
    form_field(form, "title", card->title, sizeof(card->title), false);
    form_field(form, "name", card->name, sizeof(card->name), false);
    form_field(form, "org", card->org, sizeof(card->org), false);
    form_field(form, "role", card->role, sizeof(card->role), false);
    form_field(form, "tel", card->tel, sizeof(card->tel), false);
    form_field(form, "email", card->email, sizeof(card->email), false);
    form_field(form, "url", card->url, sizeof(card->url), false);
    form_field(form, "ssid", card->ssid, sizeof(card->ssid), false);
    form_field(form, "pass", card->pass, sizeof(card->pass), false);
    form_field(form, "text", card->text, sizeof(card->text), true);
    int fcount = form_int(form, "fcount", 0);
    if (fcount < 0) fcount = 0;
    if (fcount > BADGE_CONTACT_MAX_FIELDS) fcount = BADGE_CONTACT_MAX_FIELDS;
    card->contact_count = 0;
    if (card->type == BADGE_TYPE_CONTACT) {
        int out_n = 0;
        for (int i = 0; i < fcount; i++) {
            char key[24];
            char label[BADGE_CONTACT_LABEL_LEN];
            char value[BADGE_CONTACT_VALUE_LEN];
            snprintf(key, sizeof(key), "flabel_%d", i);
            form_field(form, key, label, sizeof(label), false);
            snprintf(key, sizeof(key), "fvalue_%d", i);
            form_field(form, key, value, sizeof(value), false);
            if (!value[0]) continue;
            if (!label[0]) badge_copy_field(label, sizeof(label), "字段", false);
            card_set_contact(card, out_n, label, value);
            out_n++;
        }
        card->contact_count = (uint8_t)out_n;
    }
    if (card->title[0] == '\0') {
        badge_copy_field(card->title, sizeof(card->title), badge_type_name(card->type), false);
    }
    if (card->type == BADGE_TYPE_IMAGE) {
        if (badge_card_image_slot(card) < 0) card->url[0] = '\0';
    } else if (card->type == BADGE_TYPE_CARD) {
        if (badge_card_avatar_slot(card) < 0) card->url[0] = '\0';
    }
    if (index) *index = idx < -1 ? -1 : idx;
    return true;
}

// ---------- JSON ----------

size_t badge_json_escape(const char *src, char *out, size_t cap)
{
    if (!out || cap == 0) return 0;
    size_t o = 0;
    if (!src) {
        out[0] = '\0';
        return 0;
    }
    for (const unsigned char *p = (const unsigned char *)src; *p; p++) {
        const char *rep = NULL;
        char ubuf[8];
        switch (*p) {
        case '"':  rep = "\\\""; break;
        case '\\': rep = "\\\\"; break;
        case '\n': rep = "\\n"; break;
        case '\r': rep = "\\r"; break;
        case '\t': rep = "\\t"; break;
        default:
            if (*p < 0x20) {
                snprintf(ubuf, sizeof(ubuf), "\\u%04x", (unsigned)*p);
                rep = ubuf;
            }
            break;
        }
        if (rep) {
            for (const char *r = rep; *r && o + 1 < cap; r++) out[o++] = *r;
        } else if (o + 1 < cap) {
            out[o++] = (char)*p;
        }
    }
    out[o] = '\0';
    return o;
}

static void sb_json_string(strbuf_t *sb, const char *s)
{
    if (!sb->buf || sb->cap == 0) return;
    char tmp[512];
    badge_json_escape(s ? s : "", tmp, sizeof(tmp));
    sb_puts(sb, "\"");
    sb_puts(sb, tmp);
    sb_puts(sb, "\"");
}

static void sb_json_card(strbuf_t *sb, const badge_card_t *c)
{
    sb_puts(sb, "{\"type\":");
    sb_printf(sb, "%u", (unsigned)c->type);
    sb_puts(sb, ",\"title\":");
    sb_json_string(sb, c->title);
    sb_puts(sb, ",\"name\":");
    sb_json_string(sb, c->name);
    sb_puts(sb, ",\"org\":");
    sb_json_string(sb, c->org);
    sb_puts(sb, ",\"role\":");
    sb_json_string(sb, c->role);
    sb_puts(sb, ",\"tel\":");
    sb_json_string(sb, c->tel);
    sb_puts(sb, ",\"email\":");
    sb_json_string(sb, c->email);
    sb_puts(sb, ",\"url\":");
    sb_json_string(sb, c->url);
    sb_puts(sb, ",\"ssid\":");
    sb_json_string(sb, c->ssid);
    sb_puts(sb, ",\"pass\":");
    sb_json_string(sb, c->pass);
    sb_puts(sb, ",\"wenc\":");
    sb_printf(sb, "%u", (unsigned)c->wifi_enc);
    sb_puts(sb, ",\"text\":");
    sb_json_string(sb, c->text);
    sb_puts(sb, ",\"fields\":[");
    const int fn = (int)c->contact_count > BADGE_CONTACT_MAX_FIELDS
                   ? BADGE_CONTACT_MAX_FIELDS : (int)c->contact_count;
    for (int i = 0; i < fn; i++) {
        if (i > 0) sb_puts(sb, ",");
        sb_puts(sb, "{\"label\":");
        sb_json_string(sb, c->contact[i].label);
        sb_puts(sb, ",\"value\":");
        sb_json_string(sb, c->contact[i].value);
        sb_puts(sb, "}");
    }
    sb_puts(sb, "]}");
}

size_t badge_card_to_json(const badge_card_t *c, char *out, size_t cap)
{
    if (!out || cap == 0) return 0;
    out[0] = '\0';
    if (!c) return 0;
    strbuf_t sb = {out, cap, 0};
    sb_json_card(&sb, c);
    return sb.len;
}

size_t badge_store_to_json(const badge_store_t *s, uint16_t timeout_s,
                           uint8_t brightness_pct, char *out, size_t cap)
{
    if (!out || cap == 0) return 0;
    out[0] = '\0';
    if (!s) return 0;
    strbuf_t sb = {out, cap, 0};
    sb_printf(&sb, "{\"selected\":%u,\"timeout\":%u,\"brightness\":%u,\"count\":%u,\"cards\":[",
              (unsigned)s->selected, (unsigned)timeout_s, (unsigned)brightness_pct,
              (unsigned)s->count);
    for (int i = 0; i < s->count && i < BADGE_MAX_CARDS; i++) {
        if (i > 0) sb_puts(&sb, ",");
        sb_json_card(&sb, &s->cards[i]);
    }
    sb_puts(&sb, "]}");
    return sb.len;
}
