// main/app_logic.h —— 语音输入伴侣的纯逻辑（不依赖 ESP-IDF/LVGL，可主机测试）。
// 包含：BLE GATT 协议常量、IMA ADPCM 编解码、音频/控制帧打包解析、
// 按住说话状态机、UTF-8 安全截断。
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// ---- BLE GATT 协议常量（与 tools/pc_bridge/protocol.py 保持一致）----
#define VP_SERVICE_UUID     "5a1b0001-7c3e-4f2a-9b6d-1a2b3c4d5e6f"
#define VP_CTRL_CHAR_UUID   "5a1b0002-7c3e-4f2a-9b6d-1a2b3c4d5e6f"
#define VP_AUDIO_CHAR_UUID  "5a1b0003-7c3e-4f2a-9b6d-1a2b3c4d5e6f"
#define VP_DEVICE_NAME      "FoloPassport-Mic"

#define VP_AUDIO_RATE       16000
#define VP_AUDIO_BITS       16
#define VP_AUDIO_CHANNELS   1
#define VP_ADPCM_BLOCK_MS   20
#define VP_ADPCM_BLOCK_SAMPLES ((VP_AUDIO_RATE / 1000) * VP_ADPCM_BLOCK_MS) // 320
#define VP_ADPCM_BLOCK_BYTES   (VP_ADPCM_BLOCK_SAMPLES / 2)               // 160

// 音频通知帧：[type][seq u16 LE][ADPCM 数据...]
// 结束帧：[0xA2][总计采样数 u32 LE][结束原因 u8]，共 6 字节。
#define VP_FRAME_AUDIO       0xA1
#define VP_FRAME_END         0xA2
#define VP_FRAME_HEADER      3
#define VP_END_FRAME_LEN     6
#define VP_END_REASON_NORMAL 0
#define VP_END_REASON_MAX_LEN 1

// IMA ADPCM（4 bit/采样，低 nibble 为前一个采样）。
typedef struct {
    int16_t predictor;
    int8_t index;
} vp_adpcm_state_t;

void vp_adpcm_init(vp_adpcm_state_t *st);
// samples 个 16-bit 采样编码为 ceil(samples/2) 字节。
void vp_adpcm_encode(vp_adpcm_state_t *st, const int16_t *pcm, size_t samples,
                     uint8_t *out);
// bytes 字节 ADPCM 解码为 2*bytes 个 16-bit 采样。
void vp_adpcm_decode(vp_adpcm_state_t *st, const uint8_t *adpcm, size_t bytes,
                     int16_t *out);

// 构造音频数据帧（type + seq + payload）。返回帧总长度；容量不足返回 0。
size_t vp_frame_build(uint8_t *out, size_t cap, uint8_t type, uint16_t seq,
                      const uint8_t *payload, size_t payload_len);
// 给定 ATT MTU，单帧可携带的 ADPCM 数据上限（扣除 ATT 3 字节与帧头 3 字节）。
size_t vp_frame_payload_max(uint16_t att_mtu);
// 解析音频帧。成功返回 true；payload 指向 buf 内部。
bool vp_frame_parse(const uint8_t *buf, size_t len, uint8_t *type, uint16_t *seq,
                    const uint8_t **payload, size_t *payload_len);
// 构造/解析结束帧。
size_t vp_end_frame_build(uint8_t out[VP_END_FRAME_LEN], uint32_t total_samples,
                          uint8_t reason);
bool vp_end_frame_parse(const uint8_t *buf, size_t len, uint32_t *total_samples,
                        uint8_t *reason);

// 电脑端写入控制特征的命令。
typedef enum {
    VP_CMD_UNKNOWN = 0,
    VP_CMD_PING,
    VP_CMD_TEXT,    // TEXT:<识别结果首片>
    VP_CMD_MORE,    // MORE:<后续分片>
    VP_CMD_STATUS,  // STATUS:<状态> 或 STATUS:ERR:<错误>
    VP_CMD_TRANS,   // TRANS:0/1（电脑端同步翻译开关）
} vp_cmd_type_t;

typedef struct {
    vp_cmd_type_t type;
    char text[200];
    size_t len;
} vp_cmd_t;

vp_cmd_type_t vp_parse_cmd(const uint8_t *data, size_t len, vp_cmd_t *out);

// 就地按 UTF-8 字符边界截断 buf，使 strlen(buf) <= max_bytes - 1。
// 返回截断后的字节长度（不含结尾 NUL）。
size_t vp_utf8_truncate(char *buf, size_t max_bytes);

// 统计 UTF-8 字符数（不含 \r；用于“短文本显示在小框 / 超过 35 字显示大框”判断）。
int vp_utf8_char_count(const char *text);

// ---- 按住说话状态机 ----
typedef enum {
    VP_ST_WAITING = 0,   // BLE 广播中，等待电脑连接
    VP_ST_READY,         // 已连接，可按住 OK 说话
    VP_ST_RECORDING,     // 正在录音（OK 仍按住）
    VP_ST_SENDING,       // 已松开，正在发送剩余音频与结束帧
    VP_ST_RECOGNIZING,   // 已发送，等待电脑回传识别文本
} vp_state_t;

typedef enum {
    VP_EV_BLE_CONNECTED = 0,
    VP_EV_BLE_DISCONNECTED,
    VP_EV_OK_PRESS,
    VP_EV_OK_RELEASE,
    VP_EV_REC_SENT,       // 录音任务已发送完成
    VP_EV_REC_TOO_SHORT,  // 录音过短被丢弃
    VP_EV_REC_FAILED,     // 录音/发送失败
    VP_EV_TEXT,           // 收到识别文本
    VP_EV_STATUS,         // 收到电脑端状态文本
    VP_EV_KEY_UP,         // 上键单击：通知电脑按回车发送消息
    VP_EV_KEY_UP_LONG,    // 长按上键：断开连接（随后自动重新广播）
    VP_EV_KEY_DOWN,       // 下键单击：清屏
    VP_EV_KEY_DOWN_LONG,  // 长按下键：撤销电脑端刚粘贴的文本
    VP_EV_KEY_DOWN_DOUBLE,// 下键双击：结果文字翻下一页
    VP_EV_TEXT_MORE,      // 收到识别文本的后续分片（追加）
    VP_EV_KEY_UP_DOUBLE,  // 上键双击：切换翻译开/关
    VP_EV_SET_TRANSLATE,  // 电脑端同步翻译开关（text 为 "1" 或 "0"）
} vp_event_t;

typedef enum {
    VP_ACT_NONE = 0,
    VP_ACT_START_RECORD,
    VP_ACT_STOP_RECORD,
    VP_ACT_ABORT_RECORD,
    VP_ACT_SEND_ENTER,    // 上键单击：通知电脑模拟回车发送消息
    VP_ACT_DISCONNECT,    // 长按上键断开当前连接
    VP_ACT_UNDO,          // 长按下键通知电脑撤销刚粘贴的文本
    VP_ACT_NEXT_PAGE,     // 下键双击：结果文字翻下一页（由界面处理）
    VP_ACT_TRANS_ON,      // 上键双击：切到翻译模式（通知电脑 TRANS:1）
    VP_ACT_TRANS_OFF,     // 上键双击：切回转写模式（通知电脑 TRANS:0）
} vp_action_t;

// 设备端保存的上屏文本容量（电脑端分片回传，超出按 UTF-8 边界截断）。
#define VP_RESULT_MAX 1024

typedef struct {
    vp_state_t state;
    bool connected;
    bool advertising;
    char result[VP_RESULT_MAX];
    char status[64];
    char error[64];
    bool translate_enabled;  // 翻译模式开关（设备上键双击或电脑端同步）
} vp_ctl_t;

// 结果文字分页（供设备界面显示长文本）。
// 坐标按 16px 字体折算：行宽 24 个半角单位（12 个全角汉字），每页 9 行。
#define VP_PAGE_LINE_UNITS 24
#define VP_PAGE_MAX_LINES  9

// 文本总页数（空文本为 1 页）。
int vp_text_page_count(const char *text);
// 取第 page 页（0 起始）到 out（保证 UTF-8 字符完整），返回字节数；*total_pages 回填总页数。
size_t vp_text_page_get(const char *text, int page, char *out, size_t cap, int *total_pages);

void vp_ctl_init(vp_ctl_t *c);
// 处理事件，更新状态并按需返回动作。text 仅用于 TEXT / STATUS 事件。
vp_action_t vp_ctl_event(vp_ctl_t *c, vp_event_t ev, const char *text);
