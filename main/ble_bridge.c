// main/ble_bridge.c —— BLE GATT 语音桥实现（NimBLE 外设，ESP32-C3）。
#include "ble_bridge.h"
#include "app_logic.h"
#include "sdkconfig.h"

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "host/ble_hs.h"
#include "host/util/util.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "services/gap/ble_svc_gap.h"
#include "services/gatt/ble_svc_gatt.h"

#include <string.h>

static const char *TAG = "ble_bridge";

// 128-bit UUID 按小端字节序存放（与字符串表示相反）。
static const ble_uuid128_t s_svc_uuid = BLE_UUID128_INIT(
    0x6f, 0x5e, 0x4d, 0x3c, 0x2b, 0x1a, 0x6d, 0x9b,
    0x2a, 0x4f, 0x3e, 0x7c, 0x01, 0x00, 0x1b, 0x5a);
static const ble_uuid128_t s_ctrl_uuid = BLE_UUID128_INIT(
    0x6f, 0x5e, 0x4d, 0x3c, 0x2b, 0x1a, 0x6d, 0x9b,
    0x2a, 0x4f, 0x3e, 0x7c, 0x02, 0x00, 0x1b, 0x5a);
static const ble_uuid128_t s_audio_uuid = BLE_UUID128_INIT(
    0x6f, 0x5e, 0x4d, 0x3c, 0x2b, 0x1a, 0x6d, 0x9b,
    0x2a, 0x4f, 0x3e, 0x7c, 0x03, 0x00, 0x1b, 0x5a);

static uint16_t s_ctrl_val_handle;
static uint16_t s_audio_val_handle;

static ble_bridge_cb_t s_cb;
static void *s_cb_ctx;

static bool s_started;
static bool s_synced;
static uint8_t s_own_addr_type;
static volatile bool s_connected;
static volatile uint16_t s_conn_handle = BLE_HS_CONN_HANDLE_NONE;
static volatile uint16_t s_mtu = 23;
static bool s_sub_ctrl;
static bool s_sub_audio;
static uint16_t s_seq;

static const char *device_name(void)
{
    return CONFIG_APP_DEVICE_NAME;
}

static void emit_event(ble_bridge_ev_t ev, const uint8_t *data, size_t len)
{
    if (s_cb) s_cb(ev, data, len, s_cb_ctx);
}

static int gatt_access(uint16_t conn_handle, uint16_t attr_handle,
                       struct ble_gatt_access_ctxt *ctxt, void *arg)
{
    (void)conn_handle;
    (void)arg;
    if (ctxt->op == BLE_GATT_ACCESS_OP_WRITE_CHR && attr_handle == s_ctrl_val_handle) {
        uint16_t len = OS_MBUF_PKTLEN(ctxt->om);
        if (len > 240) len = 240;
        uint8_t buf[240];
        if (len > 0 && os_mbuf_copydata(ctxt->om, 0, len, buf) != 0) {
            return BLE_ATT_ERR_UNLIKELY;
        }
        emit_event(BLE_BRIDGE_EV_CTRL_WRITE, buf, len);
        return 0;
    }
    return BLE_ATT_ERR_UNLIKELY;
}

static const struct ble_gatt_chr_def s_chrs[] = {
    {
        .uuid = &s_ctrl_uuid.u,
        .access_cb = gatt_access,
        .flags = BLE_GATT_CHR_F_WRITE | BLE_GATT_CHR_F_WRITE_NO_RSP | BLE_GATT_CHR_F_NOTIFY,
        .val_handle = &s_ctrl_val_handle,
    },
    {
        .uuid = &s_audio_uuid.u,
        .access_cb = gatt_access,
        .flags = BLE_GATT_CHR_F_NOTIFY,
        .val_handle = &s_audio_val_handle,
    },
    { 0 },
};

static const struct ble_gatt_svc_def s_svcs[] = {
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = &s_svc_uuid.u,
        .characteristics = s_chrs,
    },
    { 0 },
};

static int gap_event(struct ble_gap_event *event, void *arg);

static void advertise(void)
{
    if (!s_synced || s_connected) return;

    struct ble_hs_adv_fields fields;
    memset(&fields, 0, sizeof(fields));
    fields.flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP;
    fields.uuids128 = &s_svc_uuid;
    fields.num_uuids128 = 1;
    fields.uuids128_is_complete = 1;
    int rc = ble_gap_adv_set_fields(&fields);
    if (rc != 0) {
        ESP_LOGE(TAG, "设置广播字段失败 rc=%d", rc);
        return;
    }

    struct ble_hs_adv_fields rsp;
    memset(&rsp, 0, sizeof(rsp));
    const char *name = device_name();
    rsp.name = (uint8_t *)name;
    rsp.name_len = (uint8_t)strlen(name);
    rsp.name_is_complete = 1;
    rc = ble_gap_adv_rsp_set_fields(&rsp);
    if (rc != 0) {
        ESP_LOGW(TAG, "设置扫描响应失败 rc=%d（名字过长？）", rc);
    }

    struct ble_gap_adv_params params;
    memset(&params, 0, sizeof(params));
    params.conn_mode = BLE_GAP_CONN_MODE_UND;
    params.disc_mode = BLE_GAP_DISC_MODE_GEN;
    params.itvl_min = BLE_GAP_ADV_ITVL_MS(100);
    params.itvl_max = BLE_GAP_ADV_ITVL_MS(200);
    rc = ble_gap_adv_start(s_own_addr_type, NULL, BLE_HS_FOREVER, &params, gap_event, NULL);
    if (rc != 0 && rc != BLE_HS_EALREADY) {
        ESP_LOGE(TAG, "开始广播失败 rc=%d", rc);
    } else {
        ESP_LOGI(TAG, "开始广播: %s", name);
    }
}

static int gap_event(struct ble_gap_event *event, void *arg)
{
    (void)arg;
    switch (event->type) {
    case BLE_GAP_EVENT_CONNECT:
        if (event->connect.status != 0) {
            ESP_LOGW(TAG, "连接失败 status=%d", event->connect.status);
            advertise();
            return 0;
        }
        s_conn_handle = event->connect.conn_handle;
        s_mtu = 23;
        s_sub_ctrl = false;
        s_sub_audio = false;
        s_connected = true;
        ESP_LOGI(TAG, "BLE 已连接 handle=%u", (unsigned)s_conn_handle);
        {
            struct ble_gap_upd_params up;
            memset(&up, 0, sizeof(up));
            up.itvl_min = 12;               // 15 ms
            up.itvl_max = 24;               // 30 ms
            up.latency = 0;
            up.supervision_timeout = 400;   // 4 s
            (void)ble_gap_update_params(s_conn_handle, &up);
        }
        emit_event(BLE_BRIDGE_EV_CONNECTED, NULL, 0);
        return 0;

    case BLE_GAP_EVENT_DISCONNECT:
        s_connected = false;
        s_sub_ctrl = false;
        s_sub_audio = false;
        s_conn_handle = BLE_HS_CONN_HANDLE_NONE;
        s_mtu = 23;
        ESP_LOGI(TAG, "BLE 已断开 reason=0x%x", event->disconnect.reason);
        emit_event(BLE_BRIDGE_EV_DISCONNECTED, NULL, 0);
        advertise();
        return 0;

    case BLE_GAP_EVENT_SUBSCRIBE:
        if (event->subscribe.attr_handle == s_ctrl_val_handle) {
            s_sub_ctrl = event->subscribe.cur_notify != 0;
        } else if (event->subscribe.attr_handle == s_audio_val_handle) {
            s_sub_audio = event->subscribe.cur_notify != 0;
        }
        return 0;

    case BLE_GAP_EVENT_MTU:
        s_mtu = event->mtu.value;
        ESP_LOGI(TAG, "ATT MTU=%u", (unsigned)s_mtu);
        return 0;

    case BLE_GAP_EVENT_ADV_COMPLETE:
        if (!s_connected) advertise();
        return 0;

    default:
        return 0;
    }
}

static void on_sync(void)
{
    int rc = ble_hs_util_ensure_addr(0);
    if (rc != 0) {
        ESP_LOGE(TAG, "ble_hs_util_ensure_addr 失败 rc=%d", rc);
        return;
    }
    rc = ble_hs_id_infer_auto(0, &s_own_addr_type);
    if (rc != 0) {
        ESP_LOGE(TAG, "ble_hs_id_infer_auto 失败 rc=%d", rc);
        return;
    }
    s_synced = true;
    ESP_LOGI(TAG, "NimBLE 同步完成，地址类型=%u", (unsigned)s_own_addr_type);
    advertise();
}

static void on_reset(int reason)
{
    ESP_LOGE(TAG, "NimBLE 复位 reason=%d", reason);
    s_synced = false;
}

static void host_task(void *param)
{
    (void)param;
    nimble_port_run();
    nimble_port_freertos_deinit();
}

void ble_bridge_set_cb(ble_bridge_cb_t cb, void *ctx)
{
    s_cb = cb;
    s_cb_ctx = ctx;
}

esp_err_t ble_bridge_start(void)
{
    if (s_started) return ESP_OK;
    esp_err_t err = nimble_port_init();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "nimble_port_init 失败: %s", esp_err_to_name(err));
        return err;
    }
    ble_hs_cfg.sync_cb = on_sync;
    ble_hs_cfg.reset_cb = on_reset;
    ble_svc_gap_init();
    ble_svc_gatt_init();
    int rc = ble_gatts_count_cfg(s_svcs);
    if (rc != 0) {
        ESP_LOGE(TAG, "ble_gatts_count_cfg 失败 rc=%d", rc);
        return ESP_FAIL;
    }
    rc = ble_gatts_add_svcs(s_svcs);
    if (rc != 0) {
        ESP_LOGE(TAG, "ble_gatts_add_svcs 失败 rc=%d", rc);
        return ESP_FAIL;
    }
    rc = ble_svc_gap_device_name_set(device_name());
    if (rc != 0) {
        ESP_LOGE(TAG, "设置设备名失败 rc=%d", rc);
        return ESP_FAIL;
    }
    s_started = true;
    nimble_port_freertos_init(host_task);
    return ESP_OK;
}

bool ble_bridge_connected(void)
{
    return s_connected;
}

uint16_t ble_bridge_mtu(void)
{
    uint16_t mtu = s_mtu;
    return mtu > 23 ? mtu : 23;
}

// 发送一条通知（按当前 MTU 截断，mbuf 暂缺时短暂重试）。
static esp_err_t notify_chr(uint16_t val_handle, const uint8_t *data, size_t len)
{
    if (!s_connected) return ESP_ERR_INVALID_STATE;
    const uint16_t conn = s_conn_handle;
    uint16_t mtu = s_mtu;
    if (mtu < 23) mtu = 23;
    size_t max = (size_t)mtu - 3;
    if (len > max) len = max;
    for (int attempt = 0; attempt < 60; attempt++) {
        if (!s_connected || s_conn_handle != conn) return ESP_ERR_INVALID_STATE;
        struct os_mbuf *om = ble_hs_mbuf_from_flat(data, (uint16_t)len);
        if (om != NULL) {
            int rc = ble_gatts_notify_custom(conn, val_handle, om);
            if (rc == 0) return ESP_OK;
            if (rc != BLE_HS_ENOMEM && rc != BLE_HS_EBUSY) {
                ESP_LOGW(TAG, "通知失败 rc=%d", rc);
                return ESP_FAIL;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(5));
    }
    ESP_LOGW(TAG, "通知重试超时（mbuf 耗尽）");
    return ESP_ERR_TIMEOUT;
}

void ble_bridge_stream_reset(void)
{
    s_seq = 0;
}

esp_err_t ble_bridge_send_audio(const uint8_t *adpcm, size_t len)
{
    if (!s_connected) return ESP_ERR_INVALID_STATE;
    const size_t max = vp_frame_payload_max(ble_bridge_mtu());
    if (max == 0) return ESP_ERR_INVALID_SIZE;
    uint8_t frame[260];
    if (VP_FRAME_HEADER + max > sizeof(frame)) return ESP_ERR_INVALID_SIZE;
    size_t off = 0;
    while (off < len) {
        size_t chunk = len - off;
        if (chunk > max) chunk = max;
        size_t flen = vp_frame_build(frame, sizeof(frame), VP_FRAME_AUDIO, s_seq,
                                     adpcm + off, chunk);
        if (flen == 0) return ESP_ERR_INVALID_SIZE;
        esp_err_t err = notify_chr(s_audio_val_handle, frame, flen);
        if (err != ESP_OK) return err;
        s_seq++;
        off += chunk;
    }
    return ESP_OK;
}

esp_err_t ble_bridge_send_end(uint32_t total_samples, uint8_t reason)
{
    uint8_t frame[VP_END_FRAME_LEN];
    vp_end_frame_build(frame, total_samples, reason);
    return notify_chr(s_audio_val_handle, frame, sizeof(frame));
}

esp_err_t ble_bridge_send_ctrl(const char *text)
{
    if (!text) return ESP_ERR_INVALID_ARG;
    return notify_chr(s_ctrl_val_handle, (const uint8_t *)text, strlen(text));
}

esp_err_t ble_bridge_disconnect(void)
{
    if (!s_connected) return ESP_OK;
    int rc = ble_gap_terminate(s_conn_handle, 0x13 /* BLE_ERR_REM_USER_CONN_TERM */);
    return rc == 0 ? ESP_OK : ESP_FAIL;
}

void ble_bridge_restart_adv(void)
{
    if (!s_connected) advertise();
}
