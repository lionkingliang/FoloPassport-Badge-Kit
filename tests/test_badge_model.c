// tests/test_badge_model.c —— 随身工牌纯逻辑主机测试（不依赖 ESP-IDF/LVGL）。
#include "badge_model.h"
#include "badge_sync_proto.h"

#include <stdio.h>
#include <string.h>

static int g_failures;

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        g_failures++; \
    } \
} while (0)

#define CHECK_STR(a, b) do { \
    if (strcmp((a), (b)) != 0) { \
        fprintf(stderr, "FAIL %s:%d: \"%s\" != \"%s\"\n", __FILE__, __LINE__, (a), (b)); \
        g_failures++; \
    } \
} while (0)

#define CHECK_HAS(hay, needle) do { \
    if (strstr((hay), (needle)) == NULL) { \
        fprintf(stderr, "FAIL %s:%d: \"%s\" missing \"%s\"\n", __FILE__, __LINE__, (hay), (needle)); \
        g_failures++; \
    } \
} while (0)

static void test_defaults_and_store_ops(void)
{
    badge_store_t s;
    badge_store_set_defaults(&s);
    CHECK(s.count == 4);
    CHECK(s.selected == 0);
    CHECK(s.cards[0].type == BADGE_TYPE_CARD);
    CHECK(s.cards[1].type == BADGE_TYPE_CONTACT);
    CHECK(s.cards[2].type == BADGE_TYPE_WIFI);
    CHECK(s.cards[3].type == BADGE_TYPE_TEXT);
    CHECK_STR(s.cards[0].title, "个人名片");
    CHECK_STR(s.cards[0].name, "你的名字");
    CHECK_STR(s.cards[0].org, "部门");
    CHECK_STR(s.cards[0].role, "岗位");
    CHECK_STR(s.cards[0].url, "");
    CHECK(s.cards[0].contact_count == 0);
    CHECK_STR(s.cards[1].title, "联系方式");
    CHECK(s.cards[1].contact_count == 2);
    CHECK_STR(s.cards[1].contact[0].label, "电话");
    CHECK_STR(s.cards[1].contact[0].value, "138 0000 0000");
    CHECK_STR(s.cards[1].contact[1].label, "邮箱");
    CHECK_STR(s.cards[1].contact[1].value, "name@example.com");
    CHECK_STR(s.cards[2].ssid, "MyHomeWiFi");
    CHECK(!badge_store_is_old_defaults(&s));

    // 旧版默认 5 张卡片可被识别用于迁移。
    badge_store_t legacy;
    memset(&legacy, 0, sizeof(legacy));
    legacy.count = 5;
    legacy.cards[0].type = BADGE_TYPE_CARD;
    badge_copy_field(legacy.cards[0].title, sizeof(legacy.cards[0].title), "我的名片", false);
    badge_copy_field(legacy.cards[0].name, sizeof(legacy.cards[0].name), "你的名字", false);
    badge_copy_field(legacy.cards[0].org, sizeof(legacy.cards[0].org), "公司 / 职位", false);
    badge_copy_field(legacy.cards[0].tel, sizeof(legacy.cards[0].tel), "138 0000 0000", false);
    badge_copy_field(legacy.cards[0].email, sizeof(legacy.cards[0].email), "name@example.com", false);
    badge_copy_field(legacy.cards[0].url, sizeof(legacy.cards[0].url), "https://example.com", false);
    legacy.cards[1].type = BADGE_TYPE_URL;
    badge_copy_field(legacy.cards[1].title, sizeof(legacy.cards[1].title), "个人官网", false);
    badge_copy_field(legacy.cards[1].url, sizeof(legacy.cards[1].url), "https://example.com", false);
    legacy.cards[2].type = BADGE_TYPE_TEL;
    badge_copy_field(legacy.cards[2].title, sizeof(legacy.cards[2].title), "我的电话", false);
    badge_copy_field(legacy.cards[2].tel, sizeof(legacy.cards[2].tel), "13800000000", false);
    legacy.cards[3].type = BADGE_TYPE_WIFI;
    badge_copy_field(legacy.cards[3].title, sizeof(legacy.cards[3].title), "家中 WiFi", false);
    badge_copy_field(legacy.cards[3].ssid, sizeof(legacy.cards[3].ssid), "MyHomeWiFi", false);
    badge_copy_field(legacy.cards[3].pass, sizeof(legacy.cards[3].pass), "12345678", false);
    legacy.cards[4].type = BADGE_TYPE_TEXT;
    badge_copy_field(legacy.cards[4].title, sizeof(legacy.cards[4].title), "备注", false);
    badge_copy_field(legacy.cards[4].text, sizeof(legacy.cards[4].text),
                     "轻碰设备背面可读取这张卡片。", true);
    CHECK(badge_store_is_legacy_defaults(&legacy));
    legacy.cards[0].org[0] = 'X';
    CHECK(!badge_store_is_legacy_defaults(&legacy));
    CHECK(!badge_store_is_legacy_defaults(&s));

    CHECK(badge_store_select(&s, 2));
    CHECK(s.selected == 2);
    CHECK(!badge_store_select(&s, 4));
    CHECK(!badge_store_select(&s, -1));

    badge_card_t c;
    memset(&c, 0, sizeof(c));
    c.type = BADGE_TYPE_TEXT;
    badge_copy_field(c.title, sizeof(c.title), " 新卡片 ", false);
    int idx = badge_store_add(&s, &c);
    CHECK(idx == 4);
    CHECK(s.count == 5);

    c.type = BADGE_TYPE_URL;
    CHECK(badge_store_update(&s, 4, &c));
    CHECK(s.cards[4].type == BADGE_TYPE_URL);
    CHECK(!badge_store_update(&s, 9, &c));
    CHECK(!badge_store_update(&s, -1, &c));

    // 删除当前选中项之前的卡片，选中索引随之调整。
    CHECK(badge_store_select(&s, 3));
    CHECK(badge_store_delete(&s, 1));
    CHECK(s.count == 4);
    CHECK(s.selected == 2);
    CHECK(!badge_store_delete(&s, 99));

    // 删到只剩一张后禁止继续删除。
    while (s.count > 1) {
        CHECK(badge_store_delete(&s, 0));
    }
    CHECK(s.count == 1);
    CHECK(!badge_store_delete(&s, 0));
    CHECK(s.selected == 0);

    // 新增上限。
    badge_store_t full;
    badge_store_set_defaults(&full);
    while (full.count < BADGE_MAX_CARDS) {
        CHECK(badge_store_add(&full, &c) == full.count - 1);
    }
    CHECK(badge_store_add(&full, &c) == -1);
}

static void test_copy_field_and_names(void)
{
    char buf[8];
    // "张三李四" 每个汉字 3 字节；容量 7 只能放下 2 个汉字 + NUL。
    badge_copy_field(buf, sizeof(buf), "张三李四", false);
    CHECK_STR(buf, "张三");
    // 单行字段：换行/制表符变空格，其他控制字符丢弃。
    badge_copy_field(buf, sizeof(buf), "a\tb\nc\x01" "d", false);
    CHECK_STR(buf, "a b cd");
    // 多行字段保留换行。
    char text[32];
    badge_copy_field(text, sizeof(text), "第一行\n第二行", true);
    CHECK_STR(text, "第一行\n第二行");
    // 不完整 UTF-8 尾部不会写进字段。
    badge_copy_field(buf, sizeof(buf), "张\xE4\xB8", false);
    CHECK_STR(buf, "张");

    CHECK_STR(badge_type_name(BADGE_TYPE_CARD), "名片");
    CHECK_STR(badge_type_name(BADGE_TYPE_URL), "网址");
    CHECK_STR(badge_type_name(BADGE_TYPE_TEL), "电话");
    CHECK_STR(badge_type_name(BADGE_TYPE_WIFI), "WiFi");
    CHECK_STR(badge_type_name(BADGE_TYPE_TEXT), "文本");
    CHECK_STR(badge_type_name(BADGE_TYPE_IMAGE), "图片");
    CHECK_STR(badge_type_name(BADGE_TYPE_CONTACT), "联系方式");
    CHECK_STR(badge_wifi_enc_name(BADGE_WIFI_WPA), "WPA/WPA2");
    CHECK_STR(badge_wifi_enc_name(BADGE_WIFI_NONE), "无密码");
    CHECK_STR(badge_wifi_enc_key(BADGE_WIFI_WEP), "wep");
    CHECK(badge_wifi_enc_from_key("none") == BADGE_WIFI_NONE);
    CHECK(badge_wifi_enc_from_key("bogus") == BADGE_WIFI_WPA);
}

static void test_display(void)
{
    badge_store_t s;
    badge_store_set_defaults(&s);
    char out[384];

    badge_card_display(&s.cards[0], out, sizeof(out));
    CHECK_HAS(out, "姓名 你的名字");
    CHECK_HAS(out, "部门 部门");
    CHECK_HAS(out, "岗位 岗位");
    CHECK(strstr(out, "电话") == NULL);
    CHECK(strstr(out, "邮箱") == NULL);

    badge_card_display(&s.cards[1], out, sizeof(out));
    CHECK_HAS(out, "电话 138 0000 0000");
    CHECK_HAS(out, "邮箱 name@example.com");
    badge_card_display(&s.cards[2], out, sizeof(out));
    CHECK_HAS(out, "网络 MyHomeWiFi");
    CHECK_HAS(out, "密码 12345678");
    CHECK_HAS(out, "加密 WPA/WPA2");
    badge_card_display(&s.cards[3], out, sizeof(out));
    CHECK_HAS(out, "轻碰设备背面");

    // 空卡片有占位提示。
    badge_card_t empty;
    memset(&empty, 0, sizeof(empty));
    empty.type = BADGE_TYPE_TEXT;
    badge_card_display(&empty, out, sizeof(out));
    CHECK_HAS(out, "空卡片");
}

static void test_nfc_payload_and_ndef(void)
{
    badge_store_t s;
    badge_store_set_defaults(&s);
    char out[384];

    // 个人名片 vCard：FN 姓名、ORG 部门、TITLE 岗位；不再输出电话/邮箱
    size_t n = badge_nfc_payload(&s.cards[0], out, sizeof(out));
    CHECK(n > 0);
    CHECK_HAS(out, "BEGIN:VCARD\r\nVERSION:3.0\r\n");
    CHECK_HAS(out, "FN:你的名字\r\n");
    CHECK_HAS(out, "ORG:部门\r\n");
    CHECK_HAS(out, "TITLE:岗位\r\n");
    CHECK(strstr(out, "TEL:") == NULL);
    CHECK(strstr(out, "EMAIL:") == NULL);
    CHECK_HAS(out, "END:VCARD");
    int est = badge_ndef_estimate(&s.cards[0], n);
    CHECK(est == (int)n + 13);

    // 联系方式：自定义字段映射为 vCard（电话/邮箱/网址）与 NOTE
    n = badge_nfc_payload(&s.cards[1], out, sizeof(out));
    CHECK(n > 0);
    CHECK_HAS(out, "FN:联系方式\r\n");
    CHECK_HAS(out, "TEL:138 0000 0000\r\n");
    CHECK_HAS(out, "EMAIL:name@example.com\r\n");
    badge_card_t contact;
    memset(&contact, 0, sizeof(contact));
    contact.type = BADGE_TYPE_CONTACT;
    badge_copy_field(contact.title, sizeof(contact.title), "联系方式", false);
    badge_copy_field(contact.contact[0].label, sizeof(contact.contact[0].label), "微信", false);
    badge_copy_field(contact.contact[0].value, sizeof(contact.contact[0].value), "wx_id", false);
    badge_copy_field(contact.contact[1].label, sizeof(contact.contact[1].label), "官网", false);
    badge_copy_field(contact.contact[1].value, sizeof(contact.contact[1].value), "folotoy.com", false);
    contact.contact_count = 2;
    n = badge_nfc_payload(&contact, out, sizeof(out));
    CHECK(n > 0);
    CHECK_HAS(out, "URL:folotoy.com\r\n");
    CHECK_HAS(out, "NOTE:微信: wx_id\r\n");
    CHECK(badge_ndef_estimate(&contact, n) == (int)n + 13);

    // URL 自动补 https://，已带协议不改写
    badge_card_t url;
    memset(&url, 0, sizeof(url));
    url.type = BADGE_TYPE_URL;
    badge_copy_field(url.url, sizeof(url.url), "example.com/me", false);
    n = badge_nfc_payload(&url, out, sizeof(out));
    CHECK_STR(out, "https://example.com/me");
    CHECK(badge_ndef_estimate(&url, n) == (int)n + 5);
    badge_copy_field(url.url, sizeof(url.url), "http://a.cn", false);
    badge_nfc_payload(&url, out, sizeof(out));
    CHECK_STR(out, "http://a.cn");
    url.url[0] = '\0';
    CHECK(badge_nfc_payload(&url, out, sizeof(out)) == 0);

    // 电话：去掉空格与连字符
    badge_card_t tel;
    memset(&tel, 0, sizeof(tel));
    tel.type = BADGE_TYPE_TEL;
    badge_copy_field(tel.tel, sizeof(tel.tel), "138 0000-1234", false);
    n = badge_nfc_payload(&tel, out, sizeof(out));
    CHECK_STR(out, "tel:13800001234");
    CHECK(badge_ndef_estimate(&tel, n) == (int)n + 5);

    // Wi-Fi：转义特殊字符；无密码模式
    badge_card_t wifi;
    memset(&wifi, 0, sizeof(wifi));
    wifi.type = BADGE_TYPE_WIFI;
    wifi.wifi_enc = BADGE_WIFI_WPA;
    badge_copy_field(wifi.ssid, sizeof(wifi.ssid), "My;Net", false);
    badge_copy_field(wifi.pass, sizeof(wifi.pass), "p:a,s\"s\\", false);
    n = badge_nfc_payload(&wifi, out, sizeof(out));
    CHECK_STR(out, "WIFI:T:WPA;S:My\\;Net;P:p\\:a\\,s\\\"s\\\\;;");
    est = badge_ndef_estimate(&wifi, n);
    CHECK(est > 3 + 23 + 35);
    wifi.wifi_enc = BADGE_WIFI_NONE;
    badge_nfc_payload(&wifi, out, sizeof(out));
    CHECK_STR(out, "WIFI:T:nopass;S:My\\;Net;;");

    // 文本
    badge_card_t txt;
    memset(&txt, 0, sizeof(txt));
    txt.type = BADGE_TYPE_TEXT;
    badge_copy_field(txt.text, sizeof(txt.text), "你好", true);
    n = badge_nfc_payload(&txt, out, sizeof(out));
    CHECK_STR(out, "你好");
    CHECK(n == 6);
    CHECK(badge_ndef_estimate(&txt, n) == 13);

    // 超 255 字节 payload 使用长记录头（+3 字节）
    CHECK(badge_ndef_estimate(&txt, 300) == 3 + 3 + 4 + 300);

    // vCard 转义
    badge_card_t card;
    memset(&card, 0, sizeof(card));
    card.type = BADGE_TYPE_CARD;
    badge_copy_field(card.name, sizeof(card.name), "张;三,", false);
    badge_copy_field(card.org, sizeof(card.org), "A\\B", false);
    badge_copy_field(card.role, sizeof(card.role), "R;1", false);
    badge_nfc_payload(&card, out, sizeof(out));
    CHECK_HAS(out, "FN:张\\;三\\,\r\n");
    CHECK_HAS(out, "ORG:A\\\\B\r\n");
    CHECK_HAS(out, "TITLE:R\\;1\r\n");
    card.name[0] = '\0';
    card.org[0] = '\0';
    card.role[0] = '\0';
    CHECK(badge_nfc_payload(&card, out, sizeof(out)) == 0);

    // 图片卡片：不能写入 NFC 标签；槽位存在 url 字段。
    badge_card_t img;
    memset(&img, 0, sizeof(img));
    img.type = BADGE_TYPE_IMAGE;
    CHECK(badge_card_image_slot(&img) == -1);
    badge_card_set_image_slot(&img, 17);
    CHECK(badge_card_image_slot(&img) == 17);
    CHECK_STR(img.url, "17");
    badge_card_set_image_slot(&img, 99);
    CHECK(badge_card_image_slot(&img) == -1);
    badge_copy_field(img.url, sizeof(img.url), "abc", false);
    CHECK(badge_card_image_slot(&img) == -1);
    badge_copy_field(img.url, sizeof(img.url), "32", false);
    CHECK(badge_card_image_slot(&img) == -1);
    CHECK(badge_nfc_payload(&img, out, sizeof(out)) == 0);
    CHECK(badge_ndef_estimate(&img, 0) == 0);
    CHECK_HAS(badge_nfc_tool_hint(BADGE_TYPE_IMAGE), "NFC");

    CHECK_HAS(badge_nfc_tool_hint(BADGE_TYPE_CARD), "vCard");
    CHECK_HAS(badge_nfc_tool_hint(BADGE_TYPE_CONTACT), "vCard");
    CHECK_HAS(badge_nfc_tool_hint(BADGE_TYPE_WIFI), "Wi-Fi");

    // 个人名片大头照槽位存在 url 字段，与图片槽位解析一致。
    badge_card_t avatar;
    memset(&avatar, 0, sizeof(avatar));
    avatar.type = BADGE_TYPE_CARD;
    CHECK(badge_card_avatar_slot(&avatar) == -1);
    badge_card_set_avatar_slot(&avatar, 5);
    CHECK(badge_card_avatar_slot(&avatar) == 5);
    CHECK_STR(avatar.url, "5");
    CHECK(badge_card_image_slot(&avatar) == -1);
    badge_card_set_avatar_slot(&avatar, 99);
    CHECK(badge_card_avatar_slot(&avatar) == -1);
}

static void test_form_and_json(void)
{
    char out[64];
    CHECK(badge_form_get("a=1&title=%E5%BC%A0%E4%B8%89&x=hello+world&empty=", "title", out,
                         sizeof(out)));
    CHECK_STR(out, "张三");
    CHECK(badge_form_get("a=1&x=hello+world", "x", out, sizeof(out)));
    CHECK_STR(out, "hello world");
    CHECK(badge_form_get("empty=&a=1", "empty", out, sizeof(out)));
    CHECK_STR(out, "");
    CHECK(!badge_form_get("title2=abc", "title", out, sizeof(out)));
    CHECK(!badge_form_get("", "title", out, sizeof(out)));
    // 截断到 3 字节时不能留下半个汉字
    CHECK(badge_form_get("title=%E5%BC%A0%E4%B8%89", "title", out, 3));
    CHECK_STR(out, "");
    CHECK(badge_form_get("title=%E5%BC%A0%E4%B8%89", "title", out, 4));
    CHECK_STR(out, "张");

    badge_card_t card;
    int index = 99;
    CHECK(badge_form_to_card("index=-1&type=3&title=%E5%AE%B6&ssid=home&pass=a%26b&wenc=1",
                             &card, &index));
    CHECK(index == -1);
    CHECK(card.type == BADGE_TYPE_WIFI);
    CHECK(card.wifi_enc == BADGE_WIFI_WEP);
    CHECK_STR(card.title, "家");
    CHECK_STR(card.ssid, "home");
    CHECK_STR(card.pass, "a&b");

    CHECK(badge_form_to_card("index=2&type=1&url=https%3A%2F%2Fexample.com&text=%E7%AC%AC%E4%B8%80%E8%A1%8C%0A%E7%AC%AC%E4%BA%8C%E8%A1%8C",
                             &card, &index));
    CHECK(index == 2);
    CHECK(card.type == BADGE_TYPE_URL);
    CHECK_STR(card.title, "网址");  // 空标题回退到类型名
    CHECK_STR(card.url, "https://example.com");
    CHECK_STR(card.text, "第一行\n第二行");

    CHECK(badge_form_to_card("index=-1&type=5&title=%E7%85%A7%E7%89%87&url=7",
                             &card, &index));
    CHECK(card.type == BADGE_TYPE_IMAGE);
    CHECK(badge_card_image_slot(&card) == 7);
    CHECK_STR(card.title, "照片");
    CHECK(badge_form_to_card("index=-1&type=5&url=bad", &card, &index));
    CHECK(badge_card_image_slot(&card) == -1);
    CHECK_STR(card.url, "");

    // 个人名片：头像槽位与岗位字段
    CHECK(badge_form_to_card("index=-1&type=0&title=%E4%B8%AA%E4%BA%BA%E5%90%8D%E7%89%87&name=Tom&org=Dept&role=Lead&url=5",
                             &card, &index));
    CHECK(card.type == BADGE_TYPE_CARD);
    CHECK_STR(card.name, "Tom");
    CHECK_STR(card.org, "Dept");
    CHECK_STR(card.role, "Lead");
    CHECK(badge_card_avatar_slot(&card) == 5);
    CHECK_STR(card.title, "个人名片");
    CHECK(badge_form_to_card("index=-1&type=0&name=Tom&url=bad", &card, &index));
    CHECK(badge_card_avatar_slot(&card) == -1);
    CHECK_STR(card.url, "");

    // 联系方式自定义字段
    CHECK(badge_form_to_card("index=-1&type=6&fcount=3&flabel_0=Tel&fvalue_0=123&flabel_1=WeChat&fvalue_1=wxid&flabel_2=Empty&fvalue_2=",
                             &card, &index));
    CHECK(card.type == BADGE_TYPE_CONTACT);
    CHECK_STR(card.title, "联系方式");
    CHECK(card.contact_count == 2);
    CHECK_STR(card.contact[0].label, "Tel");
    CHECK_STR(card.contact[0].value, "123");
    CHECK_STR(card.contact[1].label, "WeChat");
    CHECK_STR(card.contact[1].value, "wxid");
    CHECK(badge_form_to_card("index=-1&type=6&fcount=99&flabel_0=X&fvalue_0=1", &card, &index));
    CHECK(card.contact_count == 1);

    CHECK(!badge_form_to_card("index=0&type=9", &card, &index));
    CHECK(!badge_form_to_card("index=0", &card, &index));

    char esc[64];
    badge_json_escape("a\"b\\c\nd\te", esc, sizeof(esc));
    CHECK_STR(esc, "a\\\"b\\\\c\\nd\\te");

    badge_store_t s;
    badge_store_set_defaults(&s);
    char json[4096];
    size_t n = badge_store_to_json(&s, 30, 80, json, sizeof(json));
    CHECK(n > 0 && n < sizeof(json));
    CHECK_HAS(json, "\"selected\":0,\"timeout\":30,\"brightness\":80,\"count\":4,\"cards\":[");
    CHECK_HAS(json, "\"title\":\"个人名片\"");
    CHECK_HAS(json, "\"role\":\"岗位\"");
    CHECK_HAS(json, "\"fields\":[{\"label\":\"电话\",\"value\":\"138 0000 0000\"}");
    CHECK_HAS(json, "\"type\":3");
    CHECK_HAS(json, "\"ssid\":\"MyHomeWiFi\"");
    CHECK(json[n - 1] == '}');
    CHECK(json[n - 2] == ']');
    CHECK(json[n] == '\0');

    char card_json[1024];
    size_t cn = badge_card_to_json(&s.cards[0], card_json, sizeof(card_json));
    CHECK(cn > 0);
    CHECK(card_json[0] == '{');
    CHECK(card_json[cn - 1] == '}');
    CHECK_HAS(card_json, "\"role\":\"岗位\"");
    CHECK_HAS(card_json, "\"fields\":[]");
    cn = badge_card_to_json(&s.cards[1], card_json, sizeof(card_json));
    CHECK(cn > 0);
    CHECK_HAS(card_json, "\"fields\":[{\"label\":\"电话\",\"value\":\"138 0000 0000\"},{\"label\":\"邮箱\",\"value\":\"name@example.com\"}]");
}

static void test_datetime(void)
{
    char buf[48];
    CHECK(badge_time_mode_valid(BADGE_TIME_MODE_OFF));
    CHECK(badge_time_mode_valid(BADGE_TIME_MODE_24H));
    CHECK(badge_time_mode_valid(BADGE_TIME_MODE_12H));
    CHECK(!badge_time_mode_valid(3));

    CHECK(badge_lunar_year_month(1901, 2, 19, buf, sizeof(buf)));
    CHECK_STR(buf, "农历辛丑年正月");
    CHECK(badge_lunar_year_month(2026, 12, 21, buf, sizeof(buf)));
    CHECK_STR(buf, "农历丙午年冬月");
    CHECK(badge_lunar_year_month(2026, 2, 17, buf, sizeof(buf)));
    CHECK_STR(buf, "农历丙午年正月");
    CHECK(badge_lunar_year_month(2026, 1, 20, buf, sizeof(buf)));
    CHECK_STR(buf, "农历乙巳年腊月");
    CHECK(badge_lunar_year_month(2025, 7, 25, buf, sizeof(buf)));
    CHECK_STR(buf, "农历乙巳年闰六月");
    CHECK(badge_lunar_year_month(2025, 8, 23, buf, sizeof(buf)));
    CHECK_STR(buf, "农历乙巳年七月");
    CHECK(!badge_lunar_year_month(1900, 1, 1, buf, sizeof(buf)));
    CHECK(!badge_lunar_year_month(2026, 2, 30, buf, sizeof(buf)));

    badge_format_date(2026, 12, 21, buf, sizeof(buf));
    CHECK_STR(buf, "2026.12.21");
    badge_format_time(14, 35, 8, BADGE_TIME_MODE_24H, buf, sizeof(buf));
    CHECK_STR(buf, "14:35:08");
    badge_format_time(14, 35, 8, BADGE_TIME_MODE_12H, buf, sizeof(buf));
    CHECK_STR(buf, "02:35:08 PM");
    badge_format_time(0, 5, 9, BADGE_TIME_MODE_12H, buf, sizeof(buf));
    CHECK_STR(buf, "12:05:09 AM");
    badge_format_time(12, 0, 0, BADGE_TIME_MODE_12H, buf, sizeof(buf));
    CHECK_STR(buf, "12:00:00 PM");
    CHECK(badge_format_time(14, 35, 8, BADGE_TIME_MODE_OFF, buf, sizeof(buf)) == 0);
    CHECK_STR(buf, "");
}

static void test_ble_sync_proto(void)
{
    int id = -1, total = -1, offset = -1;
    const uint8_t *payload = NULL;
    size_t plen = 0;

    CHECK(badge_sync_is_request((const uint8_t *)"@Q:1:5:0:hello", 14));
    CHECK(badge_sync_parse_request((const uint8_t *)"@Q:1:12:0:GET /api/sta", 22,
                                   &id, &total, &offset, &payload, &plen));
    CHECK(id == 1 && total == 12 && offset == 0 && plen == 12);
    CHECK(memcmp(payload, "GET /api/sta", 12) == 0);

    // 后续分片：payload 中允许出现冒号（例如 POST 路径后的换行与表单）。
    CHECK(badge_sync_parse_request((const uint8_t *)"@Q:2:22:7:POST /api/state:", 25,
                                   &id, &total, &offset, &payload, &plen));
    CHECK(id == 2 && total == 22 && offset == 7 && plen == 15);
    CHECK(memcmp(payload, "POST /api/state:", 15) == 0);

    // 非法帧
    CHECK(!badge_sync_is_request((const uint8_t *)"PING", 4));
    CHECK(!badge_sync_is_request((const uint8_t *)"@Q", 2));
    CHECK(!badge_sync_parse_request((const uint8_t *)"@Q:x:5:0:abc", 12,
                                    &id, &total, &offset, &payload, &plen));
    CHECK(!badge_sync_parse_request((const uint8_t *)"@Q:1:0:0:abc", 12,
                                    &id, &total, &offset, &payload, &plen));
    CHECK(!badge_sync_parse_request((const uint8_t *)"@Q:1:5:0:abcdef", 15,
                                    &id, &total, &offset, &payload, &plen));
    CHECK(!badge_sync_parse_request((const uint8_t *)"@Q:1:5000:0:abc", 15,
                                    &id, &total, &offset, &payload, &plen));
    CHECK(!badge_sync_parse_request((const uint8_t *)"@Q:1:5:6:abc", 13,
                                    &id, &total, &offset, &payload, &plen));

    // 响应帧
    char frame[64];
    const uint8_t body[] = "{\"ok\":true}";
    const size_t fn = badge_sync_build_response(frame, sizeof(frame), 3, 12, body, 11);
    CHECK(fn == 19);
    CHECK(memcmp(frame, "@A:3:12:{\"ok\":true}", 19) == 0);
    CHECK(badge_sync_build_response(frame, 8, 3, 12, body, 11) == 0);
    const size_t en = badge_sync_build_end(frame, sizeof(frame), 3);
    CHECK(en == 4);
    CHECK_STR(frame, "@Z:3");
}

int main(void)
{
    test_defaults_and_store_ops();
    test_copy_field_and_names();
    test_display();
    test_nfc_payload_and_ndef();
    test_form_and_json();
    test_datetime();
    test_ble_sync_proto();
    if (g_failures) {
        fprintf(stderr, "test_badge_model: %d failure(s)\n", g_failures);
        return 1;
    }
    printf("test_badge_model: all tests passed\n");
    return 0;
}
