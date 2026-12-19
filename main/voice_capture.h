// main/voice_capture.h —— 录音采集任务：按 OK 按住采集 16 kHz 单声道 PCM，
// 实时编码 IMA ADPCM 并通过 BLE 音频特征发送；松开后发送结束帧。
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

typedef enum {
    VOICE_CAP_STARTED = 0, // 已开始采集并发出了 REC_START
    VOICE_CAP_SENT,        // 已发送结束帧；samples 为总采样数
    VOICE_CAP_TOO_SHORT,   // 录音太短，已取消（未发送结束帧）
    VOICE_CAP_FAILED,      // 录音或发送失败/被中止
} voice_cap_ev_t;

typedef void (*voice_cap_cb_t)(voice_cap_ev_t ev, uint32_t samples, void *ctx);

// 创建录音任务。回调运行在录音任务上下文，只能做入队等有界操作。
esp_err_t voice_capture_init(voice_cap_cb_t cb, void *ctx);

// 请求开始新一轮录音（仅在未开始时生效）。
void voice_capture_start(void);
// 请求结束录音：发送完当前块后发结束帧。
void voice_capture_stop(void);
// 请求中止录音：丢弃本轮，不发结束帧（如 BLE 断开）。
void voice_capture_abort(void);

bool voice_capture_active(void);
// 当前这一轮已采集的采样数（用于界面计时）。
uint32_t voice_capture_samples(void);
