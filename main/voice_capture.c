// main/voice_capture.c —— 录音采集任务实现。
#include "voice_capture.h"
#include "app_logic.h"
#include "ble_bridge.h"
#include "bsp_audio.h"
#include "sdkconfig.h"

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/stream_buffer.h"
#include "freertos/task.h"
#include <stdio.h>
#include <string.h>

static const char *TAG = "voice_capture";

#define CAP_TASK_STACK 6144
#define CAP_TASK_PRIO  4
#define TX_TASK_STACK  4096
#define TX_TASK_PRIO   3
// 8 KB 约 1 秒 ADPCM 缓冲，足够吸收 BLE 发送抖动；更小的连续块也更容易在无 PSRAM 的 C3 上分配。
#define TX_QUEUE_BYTES 8192
// 按下后先本地缓存开头音频；累计达到 APP_RECORD_START_MS 才开始发送与识别。
#define CAP_PRE_MAX_BLOCKS \
    ((CONFIG_APP_RECORD_START_MS + VP_ADPCM_BLOCK_MS - 1) / VP_ADPCM_BLOCK_MS + 1)

static voice_cap_cb_t s_cb;
static void *s_cb_ctx;
static SemaphoreHandle_t s_start_sem;
static TaskHandle_t s_task;
static TaskHandle_t s_tx_task;
static StreamBufferHandle_t s_tx_buf;
static volatile bool s_pending;
static volatile bool s_active;
static volatile bool s_stop_req;
static volatile bool s_abort_req;
static volatile uint32_t s_samples;
static volatile bool s_tx_open;
static volatile bool s_tx_fail;
static volatile uint32_t s_tx_enqueued;
static volatile uint32_t s_tx_sent;
static volatile uint32_t s_tx_dropped;
static bool s_audio_ready;

static void emit(voice_cap_ev_t ev, uint32_t samples)
{
    if (s_cb) s_cb(ev, samples, s_cb_ctx);
}

static esp_err_t audio_prepare(void)
{
    if (!s_audio_ready) {
        esp_err_t err = bsp_audio_init();
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "音频初始化失败: %s（free=%u largest=%u）", esp_err_to_name(err),
                     (unsigned)esp_get_free_heap_size(),
                     (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT));
            return err;
        }
        s_audio_ready = true;
    }
    esp_err_t err = bsp_audio_set_format(VP_AUDIO_RATE, VP_AUDIO_BITS, VP_AUDIO_CHANNELS);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "设置录音格式失败: %s（free=%u largest=%u）", esp_err_to_name(err),
                 (unsigned)esp_get_free_heap_size(),
                 (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT));
    }
    return err;
}

// 当前 MTU 下单个音频通知帧最多可合并的 20ms ADPCM 块数（至少 1，最多 4）。
static size_t tx_blocks_per_packet(void)
{
    const size_t payload = vp_frame_payload_max(ble_bridge_mtu());
    size_t blocks = payload / VP_ADPCM_BLOCK_BYTES;
    if (blocks < 1) blocks = 1;
    if (blocks > 4) blocks = 4;
    return blocks;
}

// 独立的 BLE 音频发送任务：录音任务只把帧写入缓冲，避免 BLE 重试阻塞麦克风采集。
// MTU 512 时单帧可装 3 个 20ms 块（480 字节 = 60ms），通知需求从 50 次/秒降到约
// 16.7 次/秒；客户端按连续 ADPCM 字节流解码，合并发送无需修改协议。
static void sender_task(void *arg)
{
    (void)arg;
    static uint8_t batch[VP_ADPCM_BLOCK_BYTES * 4];
    for (;;) {
        const size_t blocks = tx_blocks_per_packet();
        const size_t target = blocks * VP_ADPCM_BLOCK_BYTES;
        size_t n = xStreamBufferReceive(s_tx_buf, batch, target,
                                        pdMS_TO_TICKS(200));
        if (n == 0) continue;
        if (!s_tx_open) continue;  // 已中止/结束后的残余帧直接丢弃
        if (blocks > 1 && n < target) {
            // 攒满一帧（最多 (blocks-1) 个 20ms 间隔 + 10ms 余量）再发送。
            const TickType_t wait0 = xTaskGetTickCount();
            const TickType_t max_wait =
                pdMS_TO_TICKS(VP_ADPCM_BLOCK_MS * (blocks - 1) + 10);
            while (n < target) {
                const TickType_t elapsed = xTaskGetTickCount() - wait0;
                if (elapsed >= max_wait) break;
                const size_t more = xStreamBufferReceive(
                    s_tx_buf, batch + n, target - n, max_wait - elapsed);
                if (more == 0) break;
                n += more;
            }
        }
        esp_err_t err = ble_bridge_send_audio(batch, n);
        if (err != ESP_OK) {
            s_tx_fail = true;
            ESP_LOGW(TAG, "发送音频失败: %s", esp_err_to_name(err));
        }
        s_tx_sent += (uint32_t)n;
    }
}

static bool enqueue_frame(const uint8_t *adpcm)
{
    if (!s_tx_buf) return false;
    // 队列接近满时最多等一个 20ms 块；仍写不下则丢弃该块继续录音，
    // 避免一次 BLE 抖动直接整段报“录音失败”（发送队列满时的保底降级）。
    size_t n = xStreamBufferSend(s_tx_buf, adpcm, VP_ADPCM_BLOCK_BYTES,
                                 pdMS_TO_TICKS(VP_ADPCM_BLOCK_MS));
    if (n != VP_ADPCM_BLOCK_BYTES) {
        s_tx_dropped++;
        if (s_tx_dropped == 1 || (s_tx_dropped % 25) == 0) {
            ESP_LOGW(TAG, "发送队列已满，丢弃录音帧 dropped=%u samples=%u",
                     (unsigned)s_tx_dropped, (unsigned)s_samples);
        }
        return true;
    }
    s_tx_enqueued += VP_ADPCM_BLOCK_BYTES;
    return true;
}

static void run_capture(void)
{
    const uint32_t min_samples =
        (uint32_t)CONFIG_APP_RECORD_MIN_MS * VP_AUDIO_RATE / 1000;
    const uint32_t start_samples =
        (uint32_t)CONFIG_APP_RECORD_START_MS * VP_AUDIO_RATE / 1000;

    if (!ble_bridge_connected()) {
        ESP_LOGW(TAG, "蓝牙未连接，无法录音");
        emit(VOICE_CAP_FAILED, 0);
        return;
    }
    if (audio_prepare() != ESP_OK) {
        emit(VOICE_CAP_FAILED, 0);
        return;
    }
    if (s_tx_buf) xStreamBufferReset(s_tx_buf);
    s_tx_open = false;
    s_tx_fail = false;
    s_tx_enqueued = 0;
    s_tx_sent = 0;
    s_tx_dropped = 0;
    bsp_audio_flush_rx();

    vp_adpcm_state_t enc;
    vp_adpcm_init(&enc);

    int16_t pcm[VP_ADPCM_BLOCK_SAMPLES];
    uint8_t adpcm[VP_ADPCM_BLOCK_BYTES];
    static uint8_t prebuf[CAP_PRE_MAX_BLOCKS * VP_ADPCM_BLOCK_BYTES];
    uint32_t pre_count = 0;
    bool streaming = false;
    uint32_t samples = 0;
    bool failed = false;
    bool aborted = false;

    for (;;) {
        if (s_abort_req || !ble_bridge_connected()) {
            aborted = true;
            break;
        }
        if (s_tx_fail) {
            failed = true;
            break;
        }
        if (s_stop_req) break;
        if (bsp_audio_read(pcm, sizeof(pcm)) != ESP_OK) {
            ESP_LOGW(TAG, "读取麦克风失败");
            failed = true;
            break;
        }
        vp_adpcm_encode(&enc, pcm, VP_ADPCM_BLOCK_SAMPLES, adpcm);
        samples += VP_ADPCM_BLOCK_SAMPLES;
        s_samples = samples;
        if (!streaming) {
            // 按键未达门槛：只在本地缓存，不发送任何数据。
            if (pre_count < CAP_PRE_MAX_BLOCKS) {
                memcpy(prebuf + pre_count * VP_ADPCM_BLOCK_BYTES, adpcm, sizeof(adpcm));
                pre_count++;
            }
            if (samples >= start_samples) {
                // 达到门槛：开始传输，并把开头缓存的一段一起交给发送任务，避免语音开头丢失。
                ble_bridge_stream_reset();
                (void)ble_bridge_send_ctrl("REC_START 16000 16 1 adpcm");
                emit(VOICE_CAP_STARTED, 0);
                streaming = true;
                s_tx_open = true;
                for (uint32_t i = 0; i < pre_count; i++) {
                    if (!enqueue_frame(prebuf + i * VP_ADPCM_BLOCK_BYTES)) {
                        ESP_LOGW(TAG, "预录队列写入失败 i=%u", (unsigned)i);
                        failed = true;
                        break;
                    }
                }
                pre_count = 0;
                if (failed) break;
            }
        } else if (!enqueue_frame(adpcm)) {
            ESP_LOGW(TAG, "音频队列写入失败 samples=%u", (unsigned)samples);
            failed = true;
            break;
        }
    }

    if (streaming) {
        if (!aborted && !failed) {
            // 等发送任务把队列里的音频帧发完，再发结束帧，保证帧顺序。
            const TickType_t wait0 = xTaskGetTickCount();
            while (s_tx_sent < s_tx_enqueued && !s_tx_fail &&
                   (xTaskGetTickCount() - wait0) < pdMS_TO_TICKS(3000)) {
                vTaskDelay(pdMS_TO_TICKS(5));
            }
            if (s_tx_fail || s_tx_sent < s_tx_enqueued) {
                ESP_LOGW(TAG, "音频发送未完成 sent_bytes=%u enq_bytes=%u",
                         (unsigned)s_tx_sent, (unsigned)s_tx_enqueued);
                failed = true;
            }
        }
        s_tx_open = false;
    }

    if (aborted || failed) {
        if (streaming && failed && ble_bridge_connected()) {
            (void)ble_bridge_send_ctrl("REC_ABORT");
        }
        if (s_tx_buf) xStreamBufferReset(s_tx_buf);
        s_active = false;
        emit(VOICE_CAP_FAILED, samples);
        return;
    }

    if (!streaming) {
        // 按住不足门槛：丢弃本次录音，不通知电脑、不进入识别流程。
        s_active = false;
        ESP_LOGI(TAG, "按键过短未开始传输 samples=%u", (unsigned)samples);
        emit(VOICE_CAP_TOO_SHORT, samples);
        return;
    }

    if (samples < min_samples) {
        ESP_LOGI(TAG, "录音太短丢弃 samples=%u", (unsigned)samples);
        (void)ble_bridge_send_ctrl("REC_ABORT");
        s_active = false;
        emit(VOICE_CAP_TOO_SHORT, samples);
        return;
    }

    uint8_t reason = VP_END_REASON_NORMAL;
    esp_err_t err = ble_bridge_send_end(samples, reason);
    if (err == ESP_OK) {
        char msg[40];
        snprintf(msg, sizeof(msg), "REC_END %u", (unsigned)samples);
        (void)ble_bridge_send_ctrl(msg);
    }
    s_active = false;
    ESP_LOGI(TAG, "录音结束 samples=%u (%u ms) dropped=%u err=%s", (unsigned)samples,
             (unsigned)(samples / (VP_AUDIO_RATE / 1000)),
             (unsigned)s_tx_dropped, esp_err_to_name(err));
    emit(err == ESP_OK ? VOICE_CAP_SENT : VOICE_CAP_FAILED, samples);
}

static void capture_task(void *arg)
{
    (void)arg;
    for (;;) {
        if (xSemaphoreTake(s_start_sem, portMAX_DELAY) != pdTRUE) continue;
        s_pending = false;
        s_active = true;
        run_capture();
        s_active = false;
        // 给结束帧留一点发送时间，避免下一轮 REC_START 紧贴结束帧。
        vTaskDelay(pdMS_TO_TICKS(50));
    }
}

static void cleanup_partial(void)
{
    if (s_task) {
        vTaskDelete(s_task);
        s_task = NULL;
    }
    if (s_tx_task) {
        vTaskDelete(s_tx_task);
        s_tx_task = NULL;
    }
    if (s_tx_buf) {
        vStreamBufferDelete(s_tx_buf);
        s_tx_buf = NULL;
    }
    if (s_start_sem) {
        vSemaphoreDelete(s_start_sem);
        s_start_sem = NULL;
    }
    s_pending = false;
    s_active = false;
}

esp_err_t voice_capture_init(voice_cap_cb_t cb, void *ctx)
{
    s_cb = cb;
    s_cb_ctx = ctx;
    if (s_start_sem && s_tx_buf && s_task && s_tx_task) {
        // 已完整初始化：仅确保音频通道就绪（预打开失败时在此重试）。
        if (audio_prepare() != ESP_OK) {
            ESP_LOGW(TAG, "音频预打开仍失败，首次录音时在任务中重试");
        }
        return ESP_OK;
    }
    // 回收上次初始化失败留下的半成品资源，避免出现“有信号量没发送缓冲”的残缺状态。
    cleanup_partial();
    s_tx_buf = xStreamBufferCreate(TX_QUEUE_BYTES, 1);
    if (!s_tx_buf) goto fail;
    s_start_sem = xSemaphoreCreateBinary();
    if (!s_start_sem) goto fail;
    if (xTaskCreate(capture_task, "voice_cap", CAP_TASK_STACK, NULL, CAP_TASK_PRIO,
                    &s_task) != pdPASS) {
        s_task = NULL;
        goto fail;
    }
    if (xTaskCreate(sender_task, "voice_tx", TX_TASK_STACK, NULL, TX_TASK_PRIO,
                    &s_tx_task) != pdPASS) {
        s_tx_task = NULL;
        goto fail;
    }
    // 启动时预打开麦克风/音频通道，避免第一次按住 OK 时初始化延迟吃掉开头语音。
    if (audio_prepare() != ESP_OK) {
        ESP_LOGW(TAG, "启动预打开音频失败，首次录音时重试");
    }
    return ESP_OK;
fail:
    ESP_LOGE(TAG, "录音任务初始化失败（free=%u largest=%u）",
             (unsigned)esp_get_free_heap_size(),
             (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT));
    cleanup_partial();
    return ESP_ERR_NO_MEM;
}

void voice_capture_start(void)
{
    if (!s_start_sem || s_active || s_pending) return;
    s_stop_req = false;
    s_abort_req = false;
    s_samples = 0;
    s_pending = true;
    (void)xSemaphoreGive(s_start_sem);
}

void voice_capture_stop(void)
{
    s_stop_req = true;
}

void voice_capture_abort(void)
{
    s_abort_req = true;
}

bool voice_capture_active(void)
{
    return s_active;
}

uint32_t voice_capture_samples(void)
{
    return s_samples;
}
