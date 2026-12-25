// main/web_hotspot.c —— 工牌热点模式：Wi-Fi AP + 手机编辑网页 HTTP 服务。
#include "web_hotspot.h"

#include "app_ui.h"
#include "badge_model.h"
#include "badge_store.h"
#include "image_store.h"

#include "esp_event.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char *TAG = "web_hotspot";

// 由 tools/gen_badge_web.py 生成（gzip 压缩的编辑网页）。
extern const unsigned char badge_web_html_gz[];
extern const unsigned int badge_web_html_gz_len;

#define BODY_MAX 3584
#define IMAGE_CHUNK_MAX 2048
#define STATE_CHUNK_MAX 3584

static httpd_handle_t s_server;
static bool s_wifi_inited;
static esp_netif_t *s_ap_netif;
static bool s_netif_inited;
static bool s_event_inited;

static char s_body[BODY_MAX + 1];
static char s_state_chunk[STATE_CHUNK_MAX];
static int s_upload_slot = -1;
static int s_upload_kind = 0;  // 0=图片 176x176；1=大头照 96x128
static uint32_t s_upload_next;

static size_t upload_expected_bytes(int kind)
{
    return kind == 1 ? (size_t)BADGE_AVATAR_BYTES : (size_t)BADGE_IMAGE_SLOT_BYTES;
}

static esp_err_t send_json(httpd_req_t *req, const char *status, const char *json)
{
    if (status) httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json; charset=utf-8");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_sendstr(req, json);
}

static esp_err_t send_error(httpd_req_t *req, int code, const char *msg)
{
    char buf[160];
    char esc[96];
    badge_json_escape(msg ? msg : "error", esc, sizeof(esc));
    snprintf(buf, sizeof(buf), "{\"ok\":false,\"error\":\"%s\"}", esc);
    return send_json(req, code == 400 ? "400 Bad Request" : "500 Internal Server Error", buf);
}

// 读取 POST 请求体到 s_body；失败返回 -1。
static int read_body(httpd_req_t *req)
{
    if (req->content_len == 0 || req->content_len > BODY_MAX) return -1;
    size_t got = 0;
    while (got < req->content_len) {
        const size_t want = req->content_len - got;
        const int r = httpd_req_recv(req, s_body + got, want);
        if (r == HTTPD_SOCK_ERR_TIMEOUT) continue;
        if (r <= 0) return -1;
        got += (size_t)r;
    }
    s_body[got] = '\0';
    return (int)got;
}

static esp_err_t root_handler(httpd_req_t *req)
{
    httpd_resp_set_type(req, "text/html; charset=utf-8");
    httpd_resp_set_hdr(req, "Content-Encoding", "gzip");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_send(req, (const char *)badge_web_html_gz,
                           (ssize_t)badge_web_html_gz_len);
}

static esp_err_t favicon_handler(httpd_req_t *req)
{
    httpd_resp_set_status(req, "204 No Content");
    return httpd_resp_send(req, NULL, 0);
}

static esp_err_t state_handler(httpd_req_t *req)
{
    httpd_resp_set_type(req, "application/json; charset=utf-8");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");

    char head[220];
    snprintf(head, sizeof(head),
             "{\"selected\":%d,\"timeout\":%u,\"brightness\":%u,"
             "\"show_date\":%u,\"time_mode\":%u,\"show_lunar\":%u,"
             "\"count\":%d,\"cards\":[",
             badge_store_selected(), (unsigned)app_ui_screen_timeout(),
             (unsigned)app_ui_brightness(),
             app_ui_show_date() ? 1u : 0u, (unsigned)app_ui_time_mode(),
             app_ui_show_lunar() ? 1u : 0u, badge_store_count());
    if (httpd_resp_send_chunk(req, head, HTTPD_RESP_USE_STRLEN) != ESP_OK) return ESP_FAIL;

    const int count = badge_store_count();
    for (int i = 0; i < count; i++) {
        badge_card_t card;
        if (!badge_store_get_card(i, &card)) continue;
        const size_t n = badge_card_to_json(&card, s_state_chunk + 1, STATE_CHUNK_MAX - 1);
        if (i > 0) {
            s_state_chunk[0] = ',';
            if (httpd_resp_send_chunk(req, s_state_chunk, (ssize_t)(n + 1)) != ESP_OK) {
                return ESP_FAIL;
            }
        } else if (httpd_resp_send_chunk(req, s_state_chunk + 1, (ssize_t)n) != ESP_OK) {
            return ESP_FAIL;
        }
    }
    if (httpd_resp_send_chunk(req, "]}", 2) != ESP_OK) return ESP_FAIL;
    return httpd_resp_send_chunk(req, NULL, 0);
}

static esp_err_t card_handler(httpd_req_t *req)
{
    if (read_body(req) < 0) return send_error(req, 400, "请求内容无效或过长");
    badge_card_t card;
    int index = -1;
    if (!badge_form_to_card(s_body, &card, &index)) {
        return send_error(req, 400, "卡片参数错误");
    }
    const int saved = badge_store_upsert(index, &card);
    if (saved < 0) return send_error(req, 400, "卡片已满或索引无效");
    char buf[64];
    snprintf(buf, sizeof(buf), "{\"ok\":true,\"index\":%d}", saved);
    ESP_LOGI(TAG, "网页保存卡片 index=%d type=%u", saved, (unsigned)card.type);
    return send_json(req, "200 OK", buf);
}

static bool form_int_index(const char *body, int *out)
{
    char tmp[16];
    if (!badge_form_get(body, "index", tmp, sizeof(tmp)) || tmp[0] == '\0') return false;
    char *end = NULL;
    const long v = strtol(tmp, &end, 10);
    if (end == tmp) return false;
    *out = (int)v;
    return true;
}

static esp_err_t delete_handler(httpd_req_t *req)
{
    if (read_body(req) < 0) return send_error(req, 400, "请求内容无效或过长");
    int index = -1;
    if (!form_int_index(s_body, &index)) return send_error(req, 400, "缺少卡片索引");
    if (!badge_store_delete_card(index)) return send_error(req, 400, "不能删除最后一张卡片");
    ESP_LOGI(TAG, "网页删除卡片 index=%d", index);
    return send_json(req, "200 OK", "{\"ok\":true}");
}

static esp_err_t select_handler(httpd_req_t *req)
{
    if (read_body(req) < 0) return send_error(req, 400, "请求内容无效或过长");
    int index = -1;
    if (!form_int_index(s_body, &index)) return send_error(req, 400, "缺少卡片索引");
    if (!badge_store_select_card(index)) return send_error(req, 400, "卡片不存在");
    ESP_LOGI(TAG, "网页切换当前卡片 index=%d", index);
    return send_json(req, "200 OK", "{\"ok\":true}");
}

static bool timeout_valid(int sec)
{
    return sec == 0 || sec == 15 || sec == 30 || sec == 60 || sec == 120 || sec == 300;
}

static esp_err_t settings_handler(httpd_req_t *req)
{
    if (read_body(req) < 0) return send_error(req, 400, "请求内容无效或过长");
    char val[16];
    int timeout = -1;
    int brightness = -1;
    if (badge_form_get(s_body, "timeout", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end != val) timeout = (int)v;
    }
    if (badge_form_get(s_body, "brightness", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end != val) brightness = (int)v;
    }
    if (timeout >= 0 && !timeout_valid(timeout)) return send_error(req, 400, "熄屏时间无效");
    if (brightness >= 0 && (brightness < 10 || brightness > 100 || brightness % 10 != 0)) {
        return send_error(req, 400, "亮度无效");
    }

    bool has_dt = false;
    bool show_date = app_ui_show_date();
    uint8_t time_mode = app_ui_time_mode();
    bool show_lunar = app_ui_show_lunar();
    if (badge_form_get(s_body, "show_date", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end == val || (v != 0 && v != 1)) return send_error(req, 400, "日期显示设置无效");
        show_date = v != 0;
        has_dt = true;
    }
    if (badge_form_get(s_body, "time_mode", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end == val || v < 0 || v > 2) {
            return send_error(req, 400, "时间制式无效");
        }
        time_mode = (uint8_t)v;
        has_dt = true;
    }
    if (badge_form_get(s_body, "show_lunar", val, sizeof(val)) && val[0]) {
        char *end = NULL;
        const long v = strtol(val, &end, 10);
        if (end == val || (v != 0 && v != 1)) return send_error(req, 400, "农历显示设置无效");
        show_lunar = v != 0;
        has_dt = true;
    }
    if (timeout < 0 && brightness < 0 && !has_dt) return send_error(req, 400, "缺少设置项");
    if (timeout >= 0) app_ui_set_screen_timeout((uint16_t)timeout);
    if (brightness >= 0) app_ui_set_brightness((uint8_t)brightness);
    if (has_dt) app_ui_set_datetime_display(show_date, time_mode, show_lunar);
    ESP_LOGI(TAG, "网页修改设置 timeout=%d brightness=%d dt=%u/%u/%u", timeout,
             brightness, show_date ? 1u : 0u, (unsigned)time_mode, show_lunar ? 1u : 0u);
    return send_json(req, "200 OK", "{\"ok\":true}");
}

static esp_err_t time_handler(httpd_req_t *req)
{
    if (read_body(req) < 0) return send_error(req, 400, "请求内容无效或过长");
    char val[24];
    if (!badge_form_get(s_body, "epoch", val, sizeof(val)) || !val[0]) {
        return send_error(req, 400, "缺少时间");
    }
    char *end = NULL;
    const long long epoch = strtoll(val, &end, 10);
    if (end == val || *end != '\0' || epoch < 1704067200LL || epoch > 4102444800LL) {
        return send_error(req, 400, "时间无效");
    }
    app_ui_set_time_epoch((int64_t)epoch);
    ESP_LOGI(TAG, "网页校时 epoch=%lld", epoch);
    return send_json(req, "200 OK", "{\"ok\":true}");
}

// ---------- 图片卡片上传/读取接口 ----------

static bool query_int(httpd_req_t *req, const char *key, int *out)
{
    char q[128];
    if (httpd_req_get_url_query_len(req) + 1 > (int)sizeof(q)) return false;
    if (httpd_req_get_url_query_str(req, q, sizeof(q)) != ESP_OK) return false;
    char val[16];
    if (httpd_query_key_value(q, key, val, sizeof(val)) != ESP_OK) return false;
    char *end = NULL;
    const long v = strtol(val, &end, 10);
    if (end == val) return false;
    if (out) *out = (int)v;
    return true;
}

static bool form_int_value(const char *key, int *out)
{
    char val[16];
    if (!badge_form_get(s_body, key, val, sizeof(val)) || val[0] == '\0') return false;
    char *end = NULL;
    const long v = strtol(val, &end, 10);
    if (end == val) return false;
    if (out) *out = (int)v;
    return true;
}

static int find_free_image_slot(void)
{
    bool used[BADGE_IMAGE_SLOTS];
    memset(used, 0, sizeof(used));
    const int count = badge_store_count();
    for (int i = 0; i < count; i++) {
        badge_card_t card;
        if (!badge_store_get_card(i, &card)) continue;
        int slot = -1;
        if (card.type == BADGE_TYPE_IMAGE) {
            slot = badge_card_image_slot(&card);
        } else if (card.type == BADGE_TYPE_CARD) {
            slot = badge_card_avatar_slot(&card);
        }
        if (slot >= 0 && slot < BADGE_IMAGE_SLOTS) used[slot] = true;
    }
    for (int slot = 0; slot < BADGE_IMAGE_SLOTS; slot++) {
        if (!used[slot]) return slot;
    }
    return -1;
}

static esp_err_t image_begin_handler(httpd_req_t *req)
{
    if (!badge_image_ready()) return send_error(req, 500, "图片分区不可用");
    if (read_body(req) < 0) return send_error(req, 400, "请求内容无效或过长");
    int kind = 0;
    char kind_str[16];
    if (badge_form_get(s_body, "kind", kind_str, sizeof(kind_str)) &&
        strcmp(kind_str, "avatar") == 0) {
        kind = 1;
    }
    int slot = -1;
    if (!form_int_value("slot", &slot)) slot = -1;
    if (slot < 0) {
        slot = find_free_image_slot();
        if (slot < 0) return send_error(req, 400, "图片槽位已满（最多 32 张）");
    }
    if (slot >= BADGE_IMAGE_SLOTS) return send_error(req, 400, "图片槽位无效");
    const esp_err_t err = badge_image_begin(slot);
    if (err != ESP_OK) return send_error(req, 500, "图片槽位擦除失败");
    s_upload_slot = slot;
    s_upload_kind = kind;
    s_upload_next = 0;
    char buf[64];
    snprintf(buf, sizeof(buf), "{\"ok\":true,\"slot\":%d}", slot);
    ESP_LOGI(TAG, "网页开始上传%s slot=%d", kind ? "大头照" : "图片", slot);
    return send_json(req, "200 OK", buf);
}

static esp_err_t image_chunk_handler(httpd_req_t *req)
{
    if (!badge_image_ready()) return send_error(req, 500, "图片分区不可用");
    int slot = -1;
    int offset = -1;
    if (!query_int(req, "slot", &slot) || !query_int(req, "offset", &offset)) {
        return send_error(req, 400, "缺少槽位或偏移");
    }
    if (slot < 0 || slot >= BADGE_IMAGE_SLOTS || offset < 0) {
        return send_error(req, 400, "图片槽位无效");
    }
    if (req->content_len == 0 || req->content_len > IMAGE_CHUNK_MAX) {
        return send_error(req, 400, "分块大小无效");
    }
    const size_t expected = upload_expected_bytes(slot == s_upload_slot ? s_upload_kind : 0);
    if ((size_t)offset + req->content_len > expected) {
        return send_error(req, 400, "上传数据超出长度");
    }
    size_t got = 0;
    while (got < req->content_len) {
        const int r = httpd_req_recv(req, s_body + got, req->content_len - got);
        if (r == HTTPD_SOCK_ERR_TIMEOUT) continue;
        if (r <= 0) return send_error(req, 400, "读取分块失败");
        got += (size_t)r;
    }
    const esp_err_t err = badge_image_write(slot, (size_t)offset,
                                            (const uint8_t *)s_body, got);
    if (err != ESP_OK) return send_error(req, 400, "写入图片数据失败");
    if (slot == s_upload_slot) s_upload_next = (uint32_t)(offset + (int)got);
    char buf[96];
    snprintf(buf, sizeof(buf), "{\"ok\":true,\"slot\":%d,\"offset\":%d}",
             slot, offset + (int)got);
    return send_json(req, "200 OK", buf);
}

static esp_err_t image_end_handler(httpd_req_t *req)
{
    if (!badge_image_ready()) return send_error(req, 500, "图片分区不可用");
    if (read_body(req) < 0) return send_error(req, 400, "请求内容无效或过长");
    int slot = -1;
    if (!form_int_value("slot", &slot) || slot < 0 || slot >= BADGE_IMAGE_SLOTS) {
        return send_error(req, 400, "图片槽位无效");
    }
    const size_t expected = upload_expected_bytes(s_upload_kind);
    if (slot != s_upload_slot || s_upload_next != expected) {
        return send_error(req, 400, "图片未上传完整");
    }
    const uint16_t w = s_upload_kind == 1 ? BADGE_AVATAR_SIZE_W : BADGE_IMAGE_SIZE;
    const uint16_t h = s_upload_kind == 1 ? BADGE_AVATAR_SIZE_H : BADGE_IMAGE_SIZE;
    const esp_err_t err = badge_image_finish_size(slot, w, h);
    if (err != ESP_OK) return send_error(req, 500, "保存图片信息失败");
    s_upload_slot = -1;
    s_upload_kind = 0;
    s_upload_next = 0;
    badge_store_notify_changed();
    ESP_LOGI(TAG, "网页%s上传完成 slot=%d", w == BADGE_AVATAR_SIZE_W ? "大头照" : "图片", slot);
    return send_json(req, "200 OK", "{\"ok\":true}");
}

static esp_err_t image_get_handler(httpd_req_t *req)
{
    if (!badge_image_ready()) return send_error(req, 500, "图片分区不可用");
    int slot = -1;
    if (!query_int(req, "slot", &slot) || slot < 0 || slot >= BADGE_IMAGE_SLOTS) {
        return send_error(req, 400, "图片槽位无效");
    }
    uint16_t w = 0;
    uint16_t h = 0;
    if (!badge_image_get_size(slot, &w, &h)) return send_error(req, 400, "该槽位没有图片");
    const uint8_t *ptr = NULL;
    uint32_t handle = 0;
    if (badge_image_map(slot, &ptr, &handle) != ESP_OK) {
        return send_error(req, 500, "图片读取失败");
    }
    const size_t total = (size_t)w * h * 2;
    httpd_resp_set_type(req, "application/octet-stream");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    esp_err_t send = ESP_OK;
    for (size_t off = 0; off < total; off += 2048) {
        size_t n = total - off;
        if (n > 2048) n = 2048;
        send = httpd_resp_send_chunk(req, (const char *)(ptr + off), (ssize_t)n);
        if (send != ESP_OK) break;
    }
    if (send == ESP_OK) send = httpd_resp_send_chunk(req, NULL, 0);
    badge_image_unmap(handle);
    return send;
}

static esp_err_t register_uri(httpd_handle_t srv, const char *uri, httpd_method_t method,
                              esp_err_t (*handler)(httpd_req_t *))
{
    httpd_uri_t h = {
        .uri = uri,
        .method = method,
        .handler = handler,
        .user_ctx = NULL,
    };
    return httpd_register_uri_handler(srv, &h);
}

static esp_err_t ensure_netif(void)
{
    if (!s_netif_inited) {
        esp_err_t err = esp_netif_init();
        if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return err;
        s_netif_inited = true;
    }
    if (!s_event_inited) {
        esp_err_t err = esp_event_loop_create_default();
        if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return err;
        s_event_inited = true;
    }
    if (!s_ap_netif) {
        s_ap_netif = esp_netif_create_default_wifi_ap();
        if (!s_ap_netif) return ESP_FAIL;
    }
    return ESP_OK;
}

esp_err_t web_hotspot_start(const char *ssid, const char *pass)
{
    if (s_server) return ESP_OK;
    if (!ssid || !ssid[0]) return ESP_ERR_INVALID_ARG;
    const bool secured = pass && pass[0];
    if (secured && strlen(pass) < 8) return ESP_ERR_INVALID_ARG;

    esp_err_t err = ensure_netif();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "网络接口初始化失败: %s", esp_err_to_name(err));
        return err;
    }

    wifi_init_config_t wcfg = WIFI_INIT_CONFIG_DEFAULT();
    err = esp_wifi_init(&wcfg);
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        ESP_LOGE(TAG, "Wi-Fi 初始化失败: %s", esp_err_to_name(err));
        return err;
    }
    s_wifi_inited = true;
    err = esp_wifi_set_mode(WIFI_MODE_AP);
    if (err == ESP_OK) err = esp_wifi_set_storage(WIFI_STORAGE_RAM);
    wifi_config_t ap = {0};
    size_t slen = strlen(ssid);
    if (slen > sizeof(ap.ap.ssid)) slen = sizeof(ap.ap.ssid);
    memcpy(ap.ap.ssid, ssid, slen);
    ap.ap.ssid_len = (uint8_t)slen;
    ap.ap.channel = 1;
    ap.ap.max_connection = 2;
    ap.ap.authmode = secured ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    ap.ap.pmf_cfg.required = false;
    if (secured) {
        snprintf((char *)ap.ap.password, sizeof(ap.ap.password), "%s", pass);
    }
    if (err == ESP_OK) err = esp_wifi_set_config(WIFI_IF_AP, &ap);
    if (err == ESP_OK) err = esp_wifi_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "启动热点失败: %s", esp_err_to_name(err));
        esp_wifi_stop();
        esp_wifi_deinit();
        s_wifi_inited = false;
        return err;
    }

    httpd_config_t hc = HTTPD_DEFAULT_CONFIG();
    hc.max_uri_handlers = 13;
    // CONFIG_LWIP_MAX_SOCKETS=6，httpd 内部占用 3 个 socket，客户端可用 3 个。
    hc.max_open_sockets = 3;
    hc.lru_purge_enable = true;
    hc.stack_size = 6144;
    err = httpd_start(&s_server, &hc);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "HTTP 服务启动失败: %s", esp_err_to_name(err));
        s_server = NULL;
        esp_wifi_stop();
        esp_wifi_deinit();
        s_wifi_inited = false;
        return err;
    }
    esp_err_t reg = ESP_OK;
    reg = reg == ESP_OK ? register_uri(s_server, "/", HTTP_GET, root_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/favicon.ico", HTTP_GET, favicon_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/state", HTTP_GET, state_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/card", HTTP_POST, card_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/delete", HTTP_POST, delete_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/select", HTTP_POST, select_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/settings", HTTP_POST, settings_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/time", HTTP_POST, time_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/image", HTTP_GET, image_get_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/image/begin", HTTP_POST, image_begin_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/image/chunk", HTTP_POST, image_chunk_handler) : reg;
    reg = reg == ESP_OK ? register_uri(s_server, "/api/image/end", HTTP_POST, image_end_handler) : reg;
    if (reg != ESP_OK) {
        ESP_LOGE(TAG, "注册网页接口失败: %s", esp_err_to_name(reg));
        web_hotspot_stop();
        return reg;
    }
    ESP_LOGI(TAG, "热点已启动: ssid=%s url=%s gzip=%uB", ssid, WEB_HOTSPOT_URL,
             badge_web_html_gz_len);
    return ESP_OK;
}

void web_hotspot_stop(void)
{
    if (s_server) {
        httpd_stop(s_server);
        s_server = NULL;
    }
    if (s_wifi_inited) {
        esp_wifi_stop();
        esp_wifi_deinit();
        s_wifi_inited = false;
    }
    ESP_LOGI(TAG, "热点已停止，内存与射频已释放");
}

bool web_hotspot_running(void)
{
    return s_server != NULL;
}
