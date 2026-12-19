// main/main.c —— 「语音输入伴侣」应用入口（ESP32-C3 / FoloToy AI Passport）。
//
// 定位：手持 BLE 麦克风。按住 OK 说话，松开后把 ADPCM 音频通过 BLE GATT 通知发送给
// 电脑端工具（tools/pc_bridge），由电脑用本地模型或云端 API 识别；识别文本回传到
// 设备屏幕显示，并由电脑端写入剪贴板、自动粘贴到当前光标窗口。
//
// 交互：
//   按住 OK     录音，松开结束并自动发送给电脑识别；蓝牙未连接时提示先连接电脑。
//   上键单击    通知电脑按回车发送消息（模拟 Enter）。
//   上键长按    断开当前电脑连接（断开后自动重新广播）。
//   下键单击    清屏（清除识别结果并回到录音主界面）。
//   下键双击    结果文字较多时翻到下一页（循环，状态行显示页码）。
//   下键长按    撤销电脑端刚粘贴的文本（发送 SEND -> 电脑端模拟回车；UNDO -> Ctrl+Z）。
//   双击 OK     进入/退出设置界面（设置项：熄屏时间、屏幕亮度；保存到 NVS）。
//   设置界面    上/下键选择项，OK 单击切换值，长按 OK 返回主界面。
//   熄屏        空闲达到设定时间后关闭背光；按任意键先唤醒（该次按键不触发动作）。
//
// 线程模型：
//   按键回调（esp_timer 任务）与 NimBLE 回调只把事件写入 s_msg_queue；
//   app_task 处理状态机（app_logic）与界面更新；
//   voice_capture 任务负责录音与 ADPCM 发送。
#include "app_logic.h"
#include "app_ui.h"
#include "ble_bridge.h"
#include "key_guard.h"
#include "voice_capture.h"

#include "bsp_battery.h"
#include "bsp_button.h"
#include "bsp_display.h"
#include "bsp_i2c.h"
#include "sdkconfig.h"

#include "esp_err.h"
#include "esp_log.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include <stdio.h>
#include <string.h>

static const char *TAG = "voice_input";

#define MSG_QUEUE_DEPTH 16
#define APP_TASK_STACK  6144
#define KEY_GUARD_MAX_US (10LL * 1000 * 1000)

typedef enum {
    MSG_BTN = 0,
    MSG_BLE_CONNECTED,
    MSG_BLE_DISCONNECTED,
    MSG_BLE_CTRL,
    MSG_CAP_STARTED,
    MSG_CAP_SENT,
    MSG_CAP_TOO_SHORT,
    MSG_CAP_FAILED,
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
    case VP_ACT_NONE:
    default:
        break;
    }
}

static void handle_message(const app_msg_t *msg)
{
    vp_event_t ev;
    const char *text = NULL;
    vp_cmd_t cmd;
    bool has_event = true;

    switch ((app_msg_type_t)msg->type) {
    case MSG_BTN: {
        const bsp_btn_t btn = (bsp_btn_t)msg->btn;
        const bsp_btn_ev_t bev = (bsp_btn_ev_t)msg->ev;
        // 双击 OK：进入/退出设置界面。
        if (btn == BSP_BTN_OK && bev == BSP_BTN_DOUBLE) {
            if (app_ui_settings_open()) {
                app_ui_settings_close_view();
                s_ctl.error[0] = '\0';
                s_ctl.status[0] = '\0';
                ESP_LOGI(TAG, "双击 OK：退出设置");
            } else {
                if (s_ctl.state == VP_ST_RECORDING || s_ctl.state == VP_ST_SENDING) {
                    voice_capture_abort();
                }
                s_ctl.state = s_ctl.connected ? VP_ST_READY : VP_ST_WAITING;
                s_ctl.error[0] = '\0';
                s_ctl.status[0] = '\0';
                app_ui_settings_open_view();
                ESP_LOGI(TAG, "双击 OK：进入设置");
            }
            has_event = false;
            break;
        }
        if (app_ui_settings_open()) {
            // 设置界面：上/下键选择设置项，OK 单击切换值，长按 OK 返回主界面。
            if (btn == BSP_BTN_UP && bev == BSP_BTN_CLICK) {
                app_ui_settings_select(-1);
                ESP_LOGI(TAG, "设置：上一项");
            } else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_CLICK) {
                app_ui_settings_select(1);
                ESP_LOGI(TAG, "设置：下一项");
            } else if (btn == BSP_BTN_OK && bev == BSP_BTN_CLICK) {
                app_ui_settings_change();
                ESP_LOGI(TAG, "设置：切换当前项的值");
            } else if (btn == BSP_BTN_OK && bev == BSP_BTN_LONG) {
                app_ui_settings_close_view();
                s_ctl.error[0] = '\0';
                s_ctl.status[0] = '\0';
                ESP_LOGI(TAG, "长按 OK：返回主界面");
            }
            has_event = false;
            break;
        }
        if (btn == BSP_BTN_OK && bev == BSP_BTN_PRESS) {
            ev = VP_EV_OK_PRESS;
        } else if (btn == BSP_BTN_OK && bev == BSP_BTN_RELEASE) {
            ev = VP_EV_OK_RELEASE;
        } else if (btn == BSP_BTN_UP && bev == BSP_BTN_CLICK) {
            ev = VP_EV_KEY_UP;
        } else if (btn == BSP_BTN_UP && bev == BSP_BTN_LONG) {
            ev = VP_EV_KEY_UP_LONG;
        } else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_CLICK) {
            ev = VP_EV_KEY_DOWN;
        } else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_LONG) {
            ev = VP_EV_KEY_DOWN_LONG;
        } else if (btn == BSP_BTN_DOWN && bev == BSP_BTN_DOUBLE) {
            ev = VP_EV_KEY_DOWN_DOUBLE;
        } else {
            has_event = false;
        }
        break;
    }
    case MSG_BLE_CONNECTED: ev = VP_EV_BLE_CONNECTED; break;
    case MSG_BLE_DISCONNECTED: ev = VP_EV_BLE_DISCONNECTED; break;
    case MSG_BLE_CTRL: {
        vp_cmd_type_t type = vp_parse_cmd((const uint8_t *)msg->text, msg->len, &cmd);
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
        vp_action_t act = vp_ctl_event(&s_ctl, ev, text);
        apply_action(act);
    }
    app_ui_set_view(&s_ctl);
}

static void app_task(void *arg)
{
    (void)arg;
    for (;;) {
        app_msg_t msg;
        if (xQueueReceive(s_msg_queue, &msg, portMAX_DELAY) != pdTRUE) continue;
        handle_message(&msg);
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
    ESP_LOGI(TAG, "语音输入伴侣启动");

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
    bsp_display_backlight(85);

    if (bsp_battery_init() != ESP_OK) {
        ESP_LOGW(TAG, "电量计初始化失败，界面将显示 --");
    }

    s_msg_queue = xQueueCreate(MSG_QUEUE_DEPTH, sizeof(app_msg_t));
    if (!s_msg_queue) {
        ESP_LOGE(TAG, "创建事件队列失败");
        return;
    }

    vp_ctl_init(&s_ctl);
    app_ui_init();
    app_ui_set_view(&s_ctl);

    if (xTaskCreate(app_task, "app_task", APP_TASK_STACK, NULL, 5, NULL) != pdPASS) {
        ESP_LOGE(TAG, "创建应用任务失败");
        return;
    }

    if (voice_capture_init(on_capture_event, NULL) != ESP_OK) {
        ESP_LOGE(TAG, "录音任务初始化失败");
    }

    ble_bridge_set_cb(on_ble_event, NULL);
    err = ble_bridge_start();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "蓝牙启动失败: %s", esp_err_to_name(err));
        snprintf(s_ctl.error, sizeof(s_ctl.error), "蓝牙启动失败");
        app_ui_set_view(&s_ctl);
    }

    if (bsp_button_init(on_key, NULL) != ESP_OK) {
        ESP_LOGE(TAG, "按键初始化失败");
    }
    s_input_ready = true;
}
