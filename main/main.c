// main/main.c —— 「随身工牌」应用入口（ESP32-C3 / FoloToy AI Passport）。
//
// 主功能：随身工牌（背面 NTAG213 被动标签由手机 NFC 工具写入当前卡片）。
//   - 开机默认工牌主界面：上/下键切换卡片（断网可用），屏幕显示当前卡片内容（含图片卡片）；
//   - 单击 OK 打开功能页：语音输入 / 热点模式 / 设置 三个平级入口，上/下键选择、OK 进入；
//   - 热点模式：Wi-Fi 热点 + 手机网页（http://192.168.4.1）编辑卡片、上传图片与设置，长按 OK 退出；
//   - 设置：熄屏时间、屏幕亮度（也可在手机网页修改），长按 OK 返回功能页；
//   - 语音输入（子功能）：进入后复用 BLE 广播 FoloPassport-Mic；原有按键逻辑不变
//     （按住 OK 说话、上键发送/长按断开、下键清屏/双击翻页/长按撤销）；双击 OK 退出语音模式并断开连接。
//   - 蓝牙同步：工牌主界面常驻 BLE 广播，电脑端无需热点即可读取/同步卡片、设置与校时；
//     进入热点模式时停止 BLE 释放内存与射频，退出后恢复广播。
//
// 线程模型：
//   按键回调（esp_timer 任务）与 NimBLE/录音回调只把事件写入 s_msg_queue；
//   app_task 处理模式状态机、按键分发与界面更新；录音任务与热点启动任务各自独立。
#include "app_logic.h"
#include "app_ui.h"
#include "badge_model.h"
#include "badge_store.h"
#include "badge_sync.h"
#include "ble_bridge.h"
#include "image_store.h"
#include "key_guard.h"
#include "voice_capture.h"
#include "web_hotspot.h"

#include "bsp_battery.h"
#include "bsp_button.h"
#include "bsp_display.h"
#include "bsp_i2c.h"
#include "sdkconfig.h"

#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include <stdio.h>
#include <string.h>

static const char *TAG = "badge_app";

#define MSG_QUEUE_DEPTH 16
#define APP_TASK_STACK  6144
#define KEY_GUARD_MAX_US (10LL * 1000 * 1000)

#define HOTSPOT_SSID "FoloBadge"
#define HOTSPOT_PASS "73915284"

#define MENU_ITEM_VOICE    0
#define MENU_ITEM_HOTSPOT  1
#define MENU_ITEM_SETTINGS 2
#define MENU_ITEM_COUNT    3

typedef enum {
    APP_MODE_BADGE = 0,
    APP_MODE_MENU,
    APP_MODE_VOICE,
    APP_MODE_SETTINGS,
    APP_MODE_HOTSPOT,
} app_mode_t;

typedef enum {
    HOTSPOT_OFF = 0,
    HOTSPOT_STARTING,
    HOTSPOT_RUNNING,
    HOTSPOT_FAILED,
} hotspot_state_t;

typedef enum {
    MSG_BTN = 0,
    MSG_BLE_CONNECTED,
    MSG_BLE_DISCONNECTED,
    MSG_BLE_CTRL,
    MSG_CAP_STARTED,
    MSG_CAP_SENT,
    MSG_CAP_TOO_SHORT,
    MSG_CAP_FAILED,
    MSG_HOTSPOT_START_DONE,
} app_msg_type_t;

typedef struct {
    uint8_t type;
    uint8_t btn;
    uint8_t ev;
    uint8_t pad;
    uint16_t len;
    char text[240];
} app_msg_t;

static QueueHandle_t s_msg_queue;
static key_guard_t s_key_guard;
static volatile bool s_input_ready;
static volatile int64_t s_wake_ignore_until_us;
static vp_ctl_t s_ctl;

static app_mode_t s_mode = APP_MODE_BADGE;
static int s_menu_sel;
static bool s_voice_inited;
static hotspot_state_t s_hotspot_state = HOTSPOT_OFF;
static bool s_hotspot_exit_pending;

static void post_msg(const app_msg_t *msg)
{
    if (!s_msg_queue) return;
    if (xQueueSend(s_msg_queue, msg, 0) != pdTRUE) {
        ESP_LOGW(TAG, "事件队列已满，丢弃消息 type=%u", (unsigned)msg->type);
    }
}

// 按键回调运行在共享 esp_timer 任务：只入队后立即返回。
static void on_key(bsp_btn_t btn, bsp_btn_ev_t ev, void *user)
{
    (void)user;
    const bool was_armed = s_key_guard.armed;
    if (key_guard_consume(&s_key_guard, ev == BSP_BTN_RELEASE, esp_timer_get_time())) {
        if (was_armed && !s_key_guard.armed) {
            ESP_LOGI(TAG, "唤醒键已松手,按键恢复响应");
        }
        return;
    }
    if (!s_input_ready || !s_msg_queue) return;
    // 熄屏状态下按任意键：只唤醒屏幕，并忽略随后的 release/click 事件，避免误触发动作。
    const int64_t now_us = esp_timer_get_time();
    if (app_ui_screen_is_off()) {
        app_ui_wake_screen();
        s_wake_ignore_until_us = now_us + 600LL * 1000;
        return;
    }
    if (now_us < s_wake_ignore_until_us) return;
    app_msg_t msg;
    memset(&msg, 0, sizeof(msg));
    msg.type = MSG_BTN;
    msg.btn = (uint8_t)btn;
    msg.ev = (uint8_t)ev;
    post_msg(&msg);
}

// NimBLE 回调：只入队。
static void on_ble_event(ble_bridge_ev_t ev, const uint8_t *data, size_t len, void *ctx)
{
    (void)ctx;
    app_msg_t msg;
    memset(&msg, 0, sizeof(msg));
    if (ev == BLE_BRIDGE_EV_CONNECTED) {
        msg.type = MSG_BLE_CONNECTED;
    } else if (ev == BLE_BRIDGE_EV_DISCONNECTED) {
        msg.type = MSG_BLE_DISCONNECTED;
    } else if (ev == BLE_BRIDGE_EV_CTRL_WRITE) {
        msg.type = MSG_BLE_CTRL;
        size_t n = len < sizeof(msg.text) - 1 ? len : sizeof(msg.text) - 1;
        if (data && n > 0) memcpy(msg.text, data, n);
        msg.text[n] = '\0';
        msg.len = (uint16_t)n;
    } else {
        return;
    }
    post_msg(&msg);
}

// 录音任务回调：只入队。
static void on_capture_event(voice_cap_ev_t ev, uint32_t samples, void *ctx)
{
    (void)ctx;
    app_msg_t msg;
    memset(&msg, 0, sizeof(msg));
    switch (ev) {
    case VOICE_CAP_STARTED: msg.type = MSG_CAP_STARTED; break;
    case VOICE_CAP_SENT: msg.type = MSG_CAP_SENT; break;
    case VOICE_CAP_TOO_SHORT: msg.type = MSG_CAP_TOO_SHORT; break;
    case VOICE_CAP_FAILED: msg.type = MSG_CAP_FAILED; break;
    default: return;
    }
    post_msg(&msg);
    ESP_LOGI(TAG, "录音事件 %u samples=%u", (unsigned)ev, (unsigned)samples);
}

static void apply_action(vp_action_t act)
{
    switch (act) {
    case VP_ACT_START_RECORD:
        ESP_LOGI(TAG, "开始录音");
        voice_capture_start();
        break;
    case VP_ACT_STOP_RECORD:
        ESP_LOGI(TAG, "结束录音");
        voice_capture_stop();
        break;
    case VP_ACT_ABORT_RECORD:
        ESP_LOGW(TAG, "中止录音");
        voice_capture_abort();
        break;
    case VP_ACT_SEND_ENTER:
        ESP_LOGI(TAG, "上键：通知电脑按回车发送消息");
        (void)ble_bridge_send_ctrl("SEND");
        break;
    case VP_ACT_DISCONNECT:
        ESP_LOGI(TAG, "长按上键：断开当前连接");
        (void)ble_bridge_disconnect();
        break;
    case VP_ACT_UNDO:
        ESP_LOGI(TAG, "长按下键：撤销电脑端刚粘贴的文本");
        (void)ble_bridge_send_ctrl("UNDO");
        break;
    case VP_ACT_NEXT_PAGE:
        ESP_LOGI(TAG, "下键双击：结果文字翻页");
        app_ui_next_page();
        break;
    case VP_ACT_TRANS_ON:
        ESP_LOGI(TAG, "上键双击：切换为翻译模式");
        (void)ble_bridge_send_ctrl("TRANS:1");
        break;
    case VP_ACT_TRANS_OFF:
        ESP_LOGI(TAG, "上键双击：切换为转写模式");
        (void)ble_bridge_send_ctrl("TRANS:0");
        break;
    case VP_ACT_NONE:
    default:
        break;
    }
}

// ---------- 模式切换 ----------

// 确保工牌模式下的 BLE 广播已开启（已启动则直接返回）。
static void ensure_badge_ble(const char *reason)
{
    if (ble_bridge_started()) return;
    const esp_err_t err = ble_bridge_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "蓝牙广播启动失败: %s", esp_err_to_name(err));
    } else {
        ESP_LOGI(TAG, "工牌模式 BLE 广播已开启（%s）", reason ? reason : "同步");
    }
}

static void back_to_badge(void)
{
    s_mode = APP_MODE_BADGE;
    ensure_badge_ble("返回工牌");
    app_ui_show_screen(APP_SCREEN_BADGE);
    app_ui_touch_activity();
}

static void back_to_menu(void)
{
    s_mode = APP_MODE_MENU;
    app_ui_set_menu_sel(s_menu_sel);
    app_ui_show_screen(APP_SCREEN_MENU);
    app_ui_touch_activity();
}

static void enter_settings_mode(void)
{
    s_mode = APP_MODE_SETTINGS;
    app_ui_show_screen(APP_SCREEN_SETTINGS);
    app_ui_touch_activity();
    ESP_LOGI(TAG, "进入设置");
}

static void enter_voice_mode(void)
{
    vp_ctl_init(&s_ctl);
    if (!s_voice_inited) {
        if (voice_capture_init(on_capture_event, NULL) != ESP_OK) {
            ESP_LOGE(TAG, "录音任务初始化失败");
        } else {
            s_voice_inited = true;
        }
    }
    s_mode = APP_MODE_VOICE;
    app_ui_show_screen(APP_SCREEN_VOICE);
    const esp_err_t err = ble_bridge_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "蓝牙启动失败: %s", esp_err_to_name(err));
        snprintf(s_ctl.error, sizeof(s_ctl.error), "蓝牙启动失败");
        s_ctl.advertising = false;
    } else if (ble_bridge_connected() && ble_bridge_audio_subscribed()) {
        // 电脑端语音监听已经连上：保留连接，把已连接状态同步给语音状态机。
        (void)vp_ctl_event(&s_ctl, VP_EV_BLE_CONNECTED, NULL);
        ESP_LOGI(TAG, "进入语音输入模式（复用已连接的语音蓝牙）");
    } else if (ble_bridge_connected()) {
        // 设备只有一条 BLE 连接：当前是工牌同步连接时主动断开并重新广播，
        // 让电脑端语音监听可以扫描并连入，避免两边互抢连接。
        s_ctl.advertising = true;
        ESP_LOGI(TAG, "进入语音输入模式：断开工牌蓝牙连接，重新广播等待语音端连接");
        (void)ble_bridge_disconnect();
    } else {
        s_ctl.advertising = true;
    }
    app_ui_set_view(&s_ctl);
    app_ui_touch_activity();
    ESP_LOGI(TAG, "进入语音输入模式（BLE 广播已开启）free=%u largest=%u",
             (unsigned)esp_get_free_heap_size(),
             (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT));
}

static void exit_voice_mode(void)
{
    ESP_LOGI(TAG, "退出语音输入模式，断开连接后继续 BLE 广播供工牌同步");
    voice_capture_abort();
    (void)ble_bridge_disconnect();
    vp_ctl_init(&s_ctl);
    back_to_badge();
}

static void hotspot_start_task(void *arg)
{
    (void)arg;
    const esp_err_t err = web_hotspot_start(HOTSPOT_SSID, HOTSPOT_PASS);
    app_msg_t msg;
    memset(&msg, 0, sizeof(msg));
    msg.type = MSG_HOTSPOT_START_DONE;
    msg.ev = (err == ESP_OK) ? 0 : 1;
    if (err != ESP_OK) snprintf(msg.text, sizeof(msg.text), "%s", esp_err_to_name(err));
    post_msg(&msg);
    vTaskDelete(NULL);
}

static void enter_hotspot_mode(void)
{
    s_mode = APP_MODE_HOTSPOT;
    s_hotspot_state = HOTSPOT_STARTING;
    s_hotspot_exit_pending = false;
    // 热点与 BLE 共用 2.4 GHz 射频：进入热点前停止 BLE 释放内存与射频，退出后恢复广播。
    (void)ble_bridge_disconnect();
    (void)ble_bridge_stop();
    badge_sync_reset();
    app_ui_set_hotspot_info(HOTSPOT_SSID, HOTSPOT_PASS, WEB_HOTSPOT_URL, "正在开启热点...", false);
    app_ui_show_screen(APP_SCREEN_HOTSPOT);
    app_ui_touch_activity();
    if (xTaskCreate(hotspot_start_task, "hotspot_up", 4096, NULL, 4, NULL) != pdPASS) {
        s_hotspot_state = HOTSPOT_FAILED;
        app_ui_set_hotspot_info(HOTSPOT_SSID, HOTSPOT_PASS, WEB_HOTSPOT_URL, "热点启动失败", false);
        ESP_LOGE(TAG, "创建热点启动任务失败");
        ensure_badge_ble("热点启动失败");
    } else {
        ESP_LOGI(TAG, "正在开启热点模式");
    }
}

static void exit_hotspot_mode(void)
{
    if (s_hotspot_state == HOTSPOT_STARTING) {
        s_hotspot_exit_pending = true;
        app_ui_touch_activity();
        ESP_LOGI(TAG, "热点启动中，将在启动完成后退出");
        return;
    }
    if (s_hotspot_state == HOTSPOT_RUNNING) {
        web_hotspot_stop();
    }
    s_hotspot_state = HOTSPOT_OFF;
    s_hotspot_exit_pending = false;
    back_to_badge();
    ESP_LOGI(TAG, "退出热点模式");
}

static void handle_hotspot_done(const app_msg_t *msg)
{
    if (msg->ev == 0) {
        if (s_hotspot_exit_pending || s_mode != APP_MODE_HOTSPOT) {
            web_hotspot_stop();
            s_hotspot_state = HOTSPOT_OFF;
            s_hotspot_exit_pending = false;
            if (s_mode == APP_MODE_HOTSPOT) back_to_badge();
            ESP_LOGI(TAG, "热点已启动但已请求退出，已关闭");
        } else {
            s_hotspot_state = HOTSPOT_RUNNING;
            app_ui_set_hotspot_info(HOTSPOT_SSID, HOTSPOT_PASS, WEB_HOTSPOT_URL, "热点已开启", true);
            ESP_LOGI(TAG, "热点模式已开启: %s %s", HOTSPOT_SSID, WEB_HOTSPOT_URL);
        }
    } else {
        s_hotspot_state = HOTSPOT_FAILED;
        s_hotspot_exit_pending = false;
        app_ui_set_hotspot_info(HOTSPOT_SSID, HOTSPOT_PASS, WEB_HOTSPOT_URL, "热点启动失败", false);
        ESP_LOGE(TAG, "热点启动失败: %s", msg->text);
        ensure_badge_ble("热点启动失败");
    }
}

// ---------- 按键分发 ----------

static void handle_voice_key(const app_msg_t *msg)
{
    const bsp_btn_t btn = (bsp_btn_t)msg->btn;
    const bsp_btn_ev_t bev = (bsp_btn_ev_t)msg->ev;
    // 双击 OK 退出语音模式（长按 OK 用于说话，不能用于退出）。
    if (btn == BSP_BTN_OK && bev == BSP_BTN_DOUBLE) {
        exit_voice_mode();
        return;
    }
    vp_event_t ev;
    if (btn == BSP_BTN_OK && bev == BSP_BTN_PRESS) ev = VP_EV_OK_PRESS;
    else if (btn == BSP_BTN_OK && bev == BSP_BTN_RELEASE) ev = VP_EV_OK_RELEASE;
    else if (btn == BSP_BTN_UP && bev == BSP_BTN_CLICK) ev = VP_EV_KEY_UP;
    else if (btn == BSP_BTN_UP && bev == BSP_BTN_LONG) ev = VP_EV_KEY_UP_LONG;
    else if (btn == BSP_BTN_UP && bev == BSP_BTN_DOUBLE) ev = VP_EV_KEY_UP_DOUBLE;
    else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_CLICK) ev = VP_EV_KEY_DOWN;
    else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_LONG) ev = VP_EV_KEY_DOWN_LONG;
    else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_DOUBLE) ev = VP_EV_KEY_DOWN_DOUBLE;
    else return;
    const vp_action_t act = vp_ctl_event(&s_ctl, ev, NULL);
    apply_action(act);
    app_ui_set_view(&s_ctl);
}

static void handle_key(const app_msg_t *msg)
{
    const bsp_btn_t btn = (bsp_btn_t)msg->btn;
    const bsp_btn_ev_t bev = (bsp_btn_ev_t)msg->ev;
    app_ui_touch_activity();
    switch (s_mode) {
    case APP_MODE_BADGE: {
        const int count = badge_store_count();
        if (btn == BSP_BTN_UP && bev == BSP_BTN_CLICK) {
            if (count > 0) {
                const int sel = (badge_store_selected() + count - 1) % count;
                badge_store_select_card(sel);
                ESP_LOGI(TAG, "工牌：上一张卡片 %d/%d", sel + 1, count);
            }
        } else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_CLICK) {
            if (count > 0) {
                const int sel = (badge_store_selected() + 1) % count;
                badge_store_select_card(sel);
                ESP_LOGI(TAG, "工牌：下一张卡片 %d/%d", sel + 1, count);
            }
        } else if (btn == BSP_BTN_OK && bev == BSP_BTN_CLICK) {
            s_mode = APP_MODE_MENU;
            s_menu_sel = 0;
            app_ui_set_menu_sel(s_menu_sel);
            app_ui_show_screen(APP_SCREEN_MENU);
            ESP_LOGI(TAG, "进入功能页");
        }
        break;
    }
    case APP_MODE_MENU:
        if (btn == BSP_BTN_UP && bev == BSP_BTN_CLICK) {
            s_menu_sel = (s_menu_sel + MENU_ITEM_COUNT - 1) % MENU_ITEM_COUNT;
            app_ui_set_menu_sel(s_menu_sel);
        } else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_CLICK) {
            s_menu_sel = (s_menu_sel + 1) % MENU_ITEM_COUNT;
            app_ui_set_menu_sel(s_menu_sel);
        } else if (btn == BSP_BTN_OK && bev == BSP_BTN_CLICK) {
            if (s_menu_sel == MENU_ITEM_VOICE) enter_voice_mode();
            else if (s_menu_sel == MENU_ITEM_HOTSPOT) enter_hotspot_mode();
            else if (s_menu_sel == MENU_ITEM_SETTINGS) enter_settings_mode();
        } else if (btn == BSP_BTN_OK && bev == BSP_BTN_LONG) {
            back_to_badge();
            ESP_LOGI(TAG, "返回工牌主界面");
        }
        break;
    case APP_MODE_SETTINGS:
        if (btn == BSP_BTN_UP && bev == BSP_BTN_CLICK) {
            app_ui_settings_select(-1);
        } else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_CLICK) {
            app_ui_settings_select(1);
        } else if (btn == BSP_BTN_OK && bev == BSP_BTN_CLICK) {
            app_ui_settings_change();
        } else if (btn == BSP_BTN_OK && bev == BSP_BTN_LONG) {
            back_to_menu();
            ESP_LOGI(TAG, "设置返回功能页");
        }
        break;
    case APP_MODE_HOTSPOT:
        if (btn == BSP_BTN_OK && bev == BSP_BTN_LONG) exit_hotspot_mode();
        break;
    case APP_MODE_VOICE:
        handle_voice_key(msg);
        break;
    default:
        break;
    }
}

// 处理不属于按键的消息（BLE/录音/热点启动结果）。
static void handle_async_msg(const app_msg_t *msg)
{
    if (msg->type == MSG_BLE_DISCONNECTED) {
        badge_sync_reset();
    }
    if (msg->type == MSG_HOTSPOT_START_DONE) {
        handle_hotspot_done(msg);
        return;
    }
    if (msg->type == MSG_BLE_CTRL) {
        // 蓝牙工牌同步帧（@Q:）在任意非热点模式均可处理。
        if (badge_sync_handle_ctrl((const uint8_t *)msg->text, msg->len)) return;
        if (s_mode != APP_MODE_VOICE) {
            if (msg->len == 4 && memcmp(msg->text, "PING", 4) == 0) {
                (void)ble_bridge_send_ctrl("PONG");
            }
            return;
        }
    }
    if (s_mode != APP_MODE_VOICE) return;

    vp_event_t ev;
    const char *text = NULL;
    bool has_event = true;
    vp_cmd_t cmd;
    switch ((app_msg_type_t)msg->type) {
    case MSG_BLE_CONNECTED: ev = VP_EV_BLE_CONNECTED; break;
    case MSG_BLE_DISCONNECTED: ev = VP_EV_BLE_DISCONNECTED; break;
    case MSG_BLE_CTRL: {
        const vp_cmd_type_t type = vp_parse_cmd((const uint8_t *)msg->text, msg->len, &cmd);
        if (type == VP_CMD_PING) {
            (void)ble_bridge_send_ctrl("PONG");
            has_event = false;
        } else if (type == VP_CMD_TEXT) {
            ev = VP_EV_TEXT;
            text = cmd.text;
        } else if (type == VP_CMD_MORE) {
            ev = VP_EV_TEXT_MORE;
            text = cmd.text;
        } else if (type == VP_CMD_STATUS) {
            ev = VP_EV_STATUS;
            text = cmd.text;
        } else if (type == VP_CMD_TRANS) {
            ev = VP_EV_SET_TRANSLATE;
            text = cmd.text;
        } else {
            ESP_LOGW(TAG, "收到未知控制命令");
            has_event = false;
        }
        break;
    }
    case MSG_CAP_STARTED: has_event = false; break;
    case MSG_CAP_SENT: ev = VP_EV_REC_SENT; break;
    case MSG_CAP_TOO_SHORT: ev = VP_EV_REC_TOO_SHORT; break;
    case MSG_CAP_FAILED: ev = VP_EV_REC_FAILED; break;
    default: has_event = false; break;
    }
    if (has_event) {
        const vp_action_t act = vp_ctl_event(&s_ctl, ev, text);
        apply_action(act);
        app_ui_set_view(&s_ctl);
    }
}

static void app_task(void *arg)
{
    (void)arg;
    for (;;) {
        app_msg_t msg;
        if (xQueueReceive(s_msg_queue, &msg, portMAX_DELAY) != pdTRUE) continue;
        if (msg.type == MSG_BTN) {
            handle_key(&msg);
        } else {
            handle_async_msg(&msg);
        }
    }
}

static esp_err_t init_nvs(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        (void)nvs_flash_erase();
        err = nvs_flash_init();
    }
    return err;
}

void app_main(void)
{
    ESP_LOGI(TAG, "随身工牌启动");

    const uint32_t wake_causes = esp_sleep_get_wakeup_causes();
    if (wake_causes & (1u << ESP_SLEEP_WAKEUP_GPIO)) {
        key_guard_arm(&s_key_guard, esp_timer_get_time(), KEY_GUARD_MAX_US);
        ESP_LOGI(TAG, "按键唤醒:先屏蔽按键动作,直到那颗键松手");
    }

    esp_err_t err = init_nvs();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "NVS 初始化失败: %s", esp_err_to_name(err));
    }

    bsp_i2c_init();
    if (bsp_display_init() != ESP_OK || !bsp_lvgl_init()) {
        ESP_LOGE(TAG, "显示/LVGL 初始化失败，应用无法继续");
        return;
    }
    bsp_display_backlight(80);

    if (bsp_battery_init() != ESP_OK) {
        ESP_LOGW(TAG, "电量计初始化失败，界面将显示 --");
    }

    s_msg_queue = xQueueCreate(MSG_QUEUE_DEPTH, sizeof(app_msg_t));
    if (!s_msg_queue) {
        ESP_LOGE(TAG, "创建事件队列失败");
        return;
    }

    // 在启动 BLE 之前预初始化录音：I2S DMA 需要较大的连续内部 RAM，
    // 无 PSRAM 的 ESP32-C3 在常驻 BLE 连接后再分配会 ESP_ERR_NO_MEM；
    // 同时预打开麦克风，避免第一次按住 OK 时初始化延迟吃掉开头语音。
    if (voice_capture_init(on_capture_event, NULL) != ESP_OK) {
        ESP_LOGE(TAG, "录音任务预初始化失败，进入语音模式时重试");
    } else {
        s_voice_inited = true;
    }

    badge_store_init();
    (void)badge_image_init();
    vp_ctl_init(&s_ctl);
    ble_bridge_set_cb(on_ble_event, NULL);
    app_ui_init();
    app_ui_show_screen(APP_SCREEN_BADGE);

    if (xTaskCreate(app_task, "app_task", APP_TASK_STACK, NULL, 5, NULL) != pdPASS) {
        ESP_LOGE(TAG, "创建应用任务失败");
        return;
    }

    // 工牌主界面常驻 BLE 广播：电脑端无需热点即可读取/同步卡片与校时；
    // 进入热点模式时停止 BLE、退出后恢复；语音输入模式复用同一 BLE 服务。
    ensure_badge_ble("开机常驻");
    if (bsp_button_init(on_key, NULL) != ESP_OK) {
        ESP_LOGE(TAG, "按键初始化失败");
    }
    s_input_ready = true;
}
