// main/badge_sync.c —— 蓝牙工牌同步服务实现：重组 @Q 分片请求、复用卡片模型接口、
// 以 @A 分片 + @Z 结束帧回传 JSON（语义与手机网页 /api/* 接口一致）。
#include "badge_sync.h"
#include "badge_sync_proto.h"

#include "app_ui.h"
#include "badge_model.h"
#include "badge_store.h"
#include "ble_bridge.h"

#include "esp_err.h"
#include "esp_log.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char *TAG = "badge_sync";

static uint8_t s_req[BADGE_SYNC_REQ_MAX + 1];
static size_t s_req_len;
static int s_req_id = -1;
static int s_req_total;

static uint8_t s_frame[BADGE_SYNC_FRAME_MAX];
static uint8_t s_part[3072];
static badge_card_t s_card;

static int s_resp_id = -1;
static uint32_t s_resp_off;
static bool s_resp_active;

static bool send_data(const uint8_t *data, size_t len)
{
    while (len > 0 && s_resp_active) {
        char head[40];
        const int hn = snprintf(head, sizeof(head), "@A:%d:%u:", s_resp_id,
                                (unsigned)s_resp_off);
        if (hn <= 0 || hn >= (int)sizeof(head)) {
            s_resp_active = false;
            return false;
        }
        const uint16_t mtu = ble_bridge_mtu();
        size_t max_frame = mtu > 3 ? (size_t)mtu - 3 : 20;
        if (max_frame > sizeof(s_frame)) max_frame = sizeof(s_frame);
        if ((size_t)hn >= max_frame) {
            s_resp_active = false;
            return false;
        }
        size_t chunk = max_frame - (size_t)hn;
        if (chunk > len) chunk = len;
        memcpy(s_frame, head, (size_t)hn);
        memcpy(s_frame + hn, data, chunk);
        if (ble_bridge_send_ctrl_raw(s_frame, (size_t)hn + chunk) != ESP_OK) {
            s_resp_active = false;
            return false;
        }
        s_resp_off += (uint32_t)chunk;
        data += chunk;
        len -= chunk;
    }
    return s_resp_active;
}

static void send_end(void)
{
    if (!s_resp_active) return;
    char tail[24];
    const size_t n = badge_sync_build_end(tail, sizeof(tail), s_resp_id);
    if (n > 0) (void)ble_bridge_send_ctrl_raw((const uint8_t *)tail, n);
    s_resp_active = false;
}

static void resp_begin(int id)
{
    s_resp_id = id;
    s_resp_off = 0;
    s_resp_active = true;
}

static void send_json(int id, const char *json)
{
    resp_begin(id);
    (void)send_data((const uint8_t *)json, strlen(json));
    send_end();
}

static void send_error(int id, const char *msg)
{
    char esc[192];
    char buf[256];
    badge_json_escape(msg ? msg : "error", esc, sizeof(esc));
    snprintf(buf, sizeof(buf), "{\"ok\":false,\"error\":\"%s\"}", esc);
    send_json(id, buf);
}

static void send_state(int id)
{
    char head[220];
    snprintf(head, sizeof(head),
             "{\"selected\":%d,\"timeout\":%u,\"brightness\":%u,"
             "\"show_date\":%u,\"time_mode\":%u,\"show_lunar\":%u,"
             "\"count\":%d,\"cards\":[",
             badge_store_selected(), (unsigned)app_ui_screen_timeout(),
             (unsigned)app_ui_brightness(),
             app_ui_show_date() ? 1u : 0u, (unsigned)app_ui_time_mode(),
             app_ui_show_lunar() ? 1u : 0u, badge_store_count());
    resp_begin(id);
    bool ok = send_data((const uint8_t *)head, strlen(head));

    const int count = badge_store_count();
    int emitted = 0;
    for (int i = 0; ok && i < count; i++) {
        if (!badge_store_get_card(i, &s_card)) continue;
        const size_t n = badge_card_to_json(&s_card, (char *)s_part + 1, sizeof(s_part) - 1);
        if (n == 0 || n >= sizeof(s_part) - 1) {
            ESP_LOGW(TAG, "卡片 #%d JSON 过长，跳过", i);
            continue;
        }
        if (emitted > 0) {
            s_part[0] = ',';
            ok = send_data(s_part, n + 1);
        } else {
            ok = send_data(s_part + 1, n);
        }
        emitted++;
    }
    if (ok) ok = send_data((const uint8_t *)"]}", 2);
    send_end();
    (void)ok;
}

static bool form_int(const char *body, const char *key, int *out)
{
    char tmp[16];
    if (!badge_form_get(body, key, tmp, sizeof(tmp)) || tmp[0] == '\0') return false;
    char *end = NULL;
    const long v = strtol(tmp, &end, 10);
    if (end == tmp || *end != '\0') return false;
    *out = (int)v;
    return true;
}

static bool timeout_valid(int sec)
{
    return sec == 0 || sec == 15 || sec == 30 || sec == 60 || sec == 120 || sec == 300;
}

static void handle_card(int id, const char *body)
{
    int index = -1;
    if (!badge_form_to_card(body, &s_card, &index)) {
        send_error(id, "卡片参数错误");
        return;
    }
    const int saved = badge_store_upsert(index, &s_card);
    if (saved < 0) {
        send_error(id, "卡片已满或索引无效");
        return;
    }
    char buf[64];
    snprintf(buf, sizeof(buf), "{\"ok\":true,\"index\":%d}", saved);
    ESP_LOGI(TAG, "BLE 同步保存卡片 index=%d type=%u", saved, (unsigned)s_card.type);
    send_json(id, buf);
}

static void handle_settings(int id, const char *body)
{
    char val[16];
    int timeout = -1;
    int brightness = -1;
    if (badge_form_get(body, "timeout", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end != val) timeout = (int)v;
    }
    if (badge_form_get(body, "brightness", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end != val) brightness = (int)v;
    }
    if (timeout >= 0 && !timeout_valid(timeout)) {
        send_error(id, "熄屏时间无效");
        return;
    }
    if (brightness >= 0 && (brightness < 10 || brightness > 100 || brightness % 10 != 0)) {
        send_error(id, "亮度无效");
        return;
    }

    bool has_dt = false;
    bool show_date = app_ui_show_date();
    uint8_t time_mode = app_ui_time_mode();
    bool show_lunar = app_ui_show_lunar();
    if (badge_form_get(body, "show_date", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end == val || (v != 0 && v != 1)) {
            send_error(id, "日期显示设置无效");
            return;
        }
        show_date = v != 0;
        has_dt = true;
    }
    if (badge_form_get(body, "time_mode", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end == val || v < 0 || v > 2) {
            send_error(id, "时间制式无效");
            return;
        }
        time_mode = (uint8_t)v;
        has_dt = true;
    }
    if (badge_form_get(body, "show_lunar", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end == val || (v != 0 && v != 1)) {
            send_error(id, "农历显示设置无效");
            return;
        }
        show_lunar = v != 0;
        has_dt = true;
    }
    if (timeout < 0 && brightness < 0 && !has_dt) {
        send_error(id, "缺少设置项");
        return;
    }
    if (timeout >= 0) app_ui_set_screen_timeout((uint16_t)timeout);
    if (brightness >= 0) app_ui_set_brightness((uint8_t)brightness);
    if (has_dt) app_ui_set_datetime_display(show_date, time_mode, show_lunar);
    ESP_LOGI(TAG, "BLE 同步修改设置 timeout=%d brightness=%d dt=%u/%u/%u", timeout,
             brightness, show_date ? 1u : 0u, (unsigned)time_mode, show_lunar ? 1u : 0u);
    send_json(id, "{\"ok\":true}");
}

static void handle_time(int id, const char *body)
{
    char val[24];
    if (!badge_form_get(body, "epoch", val, sizeof(val)) || !val[0]) {
        send_error(id, "缺少时间");
        return;
    }
    char *end = NULL;
    const long long epoch = strtoll(val, &end, 10);
    if (end == val || *end != '\0' || epoch < 1704067200LL || epoch > 4102444800LL) {
        send_error(id, "时间无效");
        return;
    }
    app_ui_set_time_epoch((int64_t)epoch);
    ESP_LOGI(TAG, "BLE 同步校时 epoch=%lld", epoch);
    send_json(id, "{\"ok\":true}");
}

static void dispatch(int id, char *req)
{
    char *body = strchr(req, '\n');
    if (body) *body++ = '\0';
    size_t rlen = strlen(req);
    while (rlen > 0 && (req[rlen - 1] == '\r' || req[rlen - 1] == ' ')) req[--rlen] = '\0';
    if (body) {
        size_t blen = strlen(body);
        while (blen > 0 && body[blen - 1] == '\r') body[--blen] = '\0';
    }

    if (strcmp(req, "GET /api/state") == 0) {
        send_state(id);
        return;
    }
    if (!body) {
        send_error(id, "缺少请求内容");
        return;
    }
    if (strcmp(req, "POST /api/card") == 0) {
        handle_card(id, body);
    } else if (strcmp(req, "POST /api/delete") == 0) {
        int index = -1;
        if (!form_int(body, "index", &index)) {
            send_error(id, "缺少卡片索引");
        } else if (!badge_store_delete_card(index)) {
            send_error(id, "不能删除最后一张卡片");
        } else {
            ESP_LOGI(TAG, "BLE 同步删除卡片 index=%d", index);
            send_json(id, "{\"ok\":true}");
        }
    } else if (strcmp(req, "POST /api/select") == 0) {
        int index = -1;
        if (!form_int(body, "index", &index)) {
            send_error(id, "缺少卡片索引");
        } else if (!badge_store_select_card(index)) {
            send_error(id, "卡片不存在");
        } else {
            ESP_LOGI(TAG, "BLE 同步切换当前卡片 index=%d", index);
            send_json(id, "{\"ok\":true}");
        }
    } else if (strcmp(req, "POST /api/settings") == 0) {
        handle_settings(id, body);
    } else if (strcmp(req, "POST /api/time") == 0) {
        handle_time(id, body);
    } else {
        send_error(id, "未知接口");
    }
}

bool badge_sync_handle_ctrl(const uint8_t *data, size_t len)
{
    if (!badge_sync_is_request(data, len)) return false;

    int id = -1, total = 0, offset = 0;
    const uint8_t *payload = NULL;
    size_t plen = 0;
    if (!badge_sync_parse_request(data, len, &id, &total, &offset, &payload, &plen)) {
        ESP_LOGW(TAG, "BLE 同步请求帧无效");
        return true;
    }
    if (offset == 0) {
        s_req_id = id;
        s_req_total = total;
        s_req_len = 0;
    }
    if (id != s_req_id || total != s_req_total || (size_t)offset != s_req_len ||
        s_req_len + plen > (size_t)s_req_total) {
        ESP_LOGW(TAG, "BLE 同步分片乱序 id=%d total=%d offset=%d", id, total, offset);
        send_error(id, "请求分片顺序错误");
        s_req_len = 0;
        s_req_id = -1;
        s_req_total = 0;
        return true;
    }
    memcpy(s_req + s_req_len, payload, plen);
    s_req_len += plen;
    if (s_req_len == (size_t)s_req_total) {
        s_req[s_req_len] = '\0';
        dispatch(id, (char *)s_req);
        s_req_len = 0;
        s_req_id = -1;
        s_req_total = 0;
    }
    return true;
}

void badge_sync_reset(void)
{
    s_req_len = 0;
    s_req_id = -1;
    s_req_total = 0;
    s_resp_active = false;
}
