// main/app_logic.c —— 语音输入伴侣纯逻辑实现（协议、ADPCM、状态机）。
#include "app_logic.h"

#include <string.h>

// ---- IMA ADPCM ----
static const int8_t k_index_table[16] = {
    -1, -1, -1, -1, 2, 4, 6, 8,
    -1, -1, -1, -1, 2, 4, 6, 8,
};

static const int16_t k_step_table[89] = {
    7,     8,     9,     10,    11,    12,    13,    14,    16,    17,
    19,    21,    23,    25,    28,    31,    34,    37,    41,    45,
    50,    55,    60,    66,    73,    80,    88,    97,    107,   118,
    130,   143,   157,   173,   190,   209,   230,   253,   279,   307,
    337,   371,   408,   449,   494,   544,   598,   658,   724,   796,
    876,   963,   1060,  1166,  1282,  1411,  1552,  1707,  1878,  2066,
    2272,  2499,  2749,  3024,  3327,  3660,  4026,  4428,  4871,  5358,
    5894,  6484,  7132,  7845,  8630,  9493,  10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
};

static int16_t clamp16(int32_t v)
{
    if (v > 32767) return 32767;
    if (v < -32768) return -32768;
    return (int16_t)v;
}

void vp_adpcm_init(vp_adpcm_state_t *st)
{
    st->predictor = 0;
    st->index = 0;
}

static uint8_t encode_nibble(vp_adpcm_state_t *st, int16_t sample)
{
    const int32_t step = k_step_table[(int)st->index];
    int32_t diff = (int32_t)sample - st->predictor;
    uint8_t code = 0;
    if (diff < 0) {
        code = 8;
        diff = -diff;
    }
    if (diff >= step) {
        code |= 4;
        diff -= step;
    }
    if (diff >= (step >> 1)) {
        code |= 2;
        diff -= step >> 1;
    }
    if (diff >= (step >> 2)) {
        code |= 1;
        diff -= step >> 2;
    }
    const int8_t delta = k_index_table[code];
    int32_t vpdiff = step >> 3;
    if (code & 4) vpdiff += step;
    if (code & 2) vpdiff += step >> 1;
    if (code & 1) vpdiff += step >> 2;
    st->predictor = clamp16((code & 8) ? st->predictor - vpdiff : st->predictor + vpdiff);
    int idx = (int)st->index + delta;
    if (idx < 0) idx = 0;
    if (idx > 88) idx = 88;
    st->index = (int8_t)idx;
    return code;
}

void vp_adpcm_encode(vp_adpcm_state_t *st, const int16_t *pcm, size_t samples, uint8_t *out)
{
    size_t i = 0;
    size_t o = 0;
    while (i < samples) {
        const uint8_t lo = encode_nibble(st, pcm[i]);
        uint8_t hi = 0;
        if (i + 1 < samples) hi = encode_nibble(st, pcm[i + 1]);
        out[o++] = (uint8_t)((hi << 4) | (lo & 0x0F));
        i += 2;
    }
}

static int16_t decode_nibble(vp_adpcm_state_t *st, uint8_t code)
{
    const int32_t step = k_step_table[(int)st->index];
    int32_t vpdiff = step >> 3;
    if (code & 4) vpdiff += step;
    if (code & 2) vpdiff += step >> 1;
    if (code & 1) vpdiff += step >> 2;
    st->predictor = clamp16((code & 8) ? st->predictor - vpdiff : st->predictor + vpdiff);
    int idx = (int)st->index + k_index_table[code & 0x0F];
    if (idx < 0) idx = 0;
    if (idx > 88) idx = 88;
    st->index = (int8_t)idx;
    return st->predictor;
}

void vp_adpcm_decode(vp_adpcm_state_t *st, const uint8_t *adpcm, size_t bytes, int16_t *out)
{
    for (size_t i = 0; i < bytes; i++) {
        out[i * 2] = decode_nibble(st, adpcm[i] & 0x0F);
        out[i * 2 + 1] = decode_nibble(st, (adpcm[i] >> 4) & 0x0F);
    }
}

// ---- 帧 ----
size_t vp_frame_payload_max(uint16_t att_mtu)
{
    if (att_mtu <= VP_FRAME_HEADER + 3) return 0;
    return (size_t)att_mtu - 3 - VP_FRAME_HEADER;
}

size_t vp_frame_build(uint8_t *out, size_t cap, uint8_t type, uint16_t seq,
                      const uint8_t *payload, size_t payload_len)
{
    if (!out || cap < VP_FRAME_HEADER || payload_len > cap - VP_FRAME_HEADER) return 0;
    out[0] = type;
    out[1] = (uint8_t)(seq & 0xFF);
    out[2] = (uint8_t)(seq >> 8);
    if (payload_len > 0 && payload) memcpy(out + VP_FRAME_HEADER, payload, payload_len);
    return VP_FRAME_HEADER + payload_len;
}

bool vp_frame_parse(const uint8_t *buf, size_t len, uint8_t *type, uint16_t *seq,
                    const uint8_t **payload, size_t *payload_len)
{
    if (!buf || len < VP_FRAME_HEADER) return false;
    if (type) *type = buf[0];
    if (seq) *seq = (uint16_t)(buf[1] | ((uint16_t)buf[2] << 8));
    if (payload) *payload = buf + VP_FRAME_HEADER;
    if (payload_len) *payload_len = len - VP_FRAME_HEADER;
    return true;
}

size_t vp_end_frame_build(uint8_t out[VP_END_FRAME_LEN], uint32_t total_samples, uint8_t reason)
{
    out[0] = VP_FRAME_END;
    out[1] = (uint8_t)(total_samples & 0xFF);
    out[2] = (uint8_t)((total_samples >> 8) & 0xFF);
    out[3] = (uint8_t)((total_samples >> 16) & 0xFF);
    out[4] = (uint8_t)((total_samples >> 24) & 0xFF);
    out[5] = reason;
    return VP_END_FRAME_LEN;
}

bool vp_end_frame_parse(const uint8_t *buf, size_t len, uint32_t *total_samples, uint8_t *reason)
{
    if (!buf || len < VP_END_FRAME_LEN || buf[0] != VP_FRAME_END) return false;
    if (total_samples) {
        *total_samples = (uint32_t)buf[1] | ((uint32_t)buf[2] << 8) |
                         ((uint32_t)buf[3] << 16) | ((uint32_t)buf[4] << 24);
    }
    if (reason) *reason = buf[5];
    return true;
}

// 从 s 的前 limit 字节中取最长的完整 UTF-8 前缀长度（末尾不完整字符被丢弃）。
static size_t utf8_prefix_len(const char *s, size_t limit)
{
    size_t p = limit;
    int cont = 0;
    while (p > 0) {
        unsigned char c = (unsigned char)s[p - 1];
        if ((c & 0xC0) == 0x80) {
            cont++;
            p--;
            continue;
        }
        int need = 1;
        if ((c >> 5) == 0x6) need = 2;
        else if ((c >> 4) == 0xE) need = 3;
        else if ((c >> 3) == 0x1E) need = 4;
        if (cont + 1 < need) return p - 1;
        return limit;
    }
    return 0;
}

static void copy_bytes_utf8(char *dst, size_t cap, const void *src, size_t len)
{
    if (!dst || cap == 0) return;
    size_t n = len < cap - 1 ? len : cap - 1;
    if (n > 0) memcpy(dst, src, n);
    dst[n] = '\0';
    if (len > n) {
        size_t cut = utf8_prefix_len(dst, n);
        dst[cut] = '\0';
    }
}

// ---- 控制命令 ----
static void copy_truncated(char *dst, size_t cap, const uint8_t *src, size_t len)
{
    copy_bytes_utf8(dst, cap, src, len);
}

vp_cmd_type_t vp_parse_cmd(const uint8_t *data, size_t len, vp_cmd_t *out)
{
    vp_cmd_t tmp;
    memset(&tmp, 0, sizeof(tmp));
    // 去掉末尾的 NUL / 换行 / 回车 / 空白。
    while (len > 0 && (data[len - 1] == '\0' || data[len - 1] == '\n' ||
                       data[len - 1] == '\r' || data[len - 1] == ' ')) {
        len--;
    }
    tmp.type = VP_CMD_UNKNOWN;
    if (len == 0) {
        if (out) *out = tmp;
        return tmp.type;
    }
    static const char k_ping[] = "PING";
    static const char k_text[] = "TEXT:";
    static const char k_more[] = "MORE:";
    static const char k_status[] = "STATUS:";
    static const char k_trans[] = "TRANS:";
    if (len == sizeof(k_ping) - 1 && memcmp(data, k_ping, len) == 0) {
        tmp.type = VP_CMD_PING;
    } else if (len >= sizeof(k_text) - 1 && memcmp(data, k_text, sizeof(k_text) - 1) == 0) {
        tmp.type = VP_CMD_TEXT;
        const uint8_t *p = data + sizeof(k_text) - 1;
        size_t n = len - (sizeof(k_text) - 1);
        copy_truncated(tmp.text, sizeof(tmp.text), p, n);
        tmp.len = strlen(tmp.text);
    } else if (len >= sizeof(k_more) - 1 && memcmp(data, k_more, sizeof(k_more) - 1) == 0) {
        tmp.type = VP_CMD_MORE;
        const uint8_t *p = data + sizeof(k_more) - 1;
        size_t n = len - (sizeof(k_more) - 1);
        copy_truncated(tmp.text, sizeof(tmp.text), p, n);
        tmp.len = strlen(tmp.text);
    } else if (len >= sizeof(k_status) - 1 &&
               memcmp(data, k_status, sizeof(k_status) - 1) == 0) {
        tmp.type = VP_CMD_STATUS;
        const uint8_t *p = data + sizeof(k_status) - 1;
        size_t n = len - (sizeof(k_status) - 1);
        copy_truncated(tmp.text, sizeof(tmp.text), p, n);
        tmp.len = strlen(tmp.text);
    } else if (len >= sizeof(k_trans) - 1 &&
               memcmp(data, k_trans, sizeof(k_trans) - 1) == 0) {
        tmp.type = VP_CMD_TRANS;
        const uint8_t *p = data + sizeof(k_trans) - 1;
        size_t n = len - (sizeof(k_trans) - 1);
        copy_truncated(tmp.text, sizeof(tmp.text), p, n);
        tmp.len = strlen(tmp.text);
    }
    if (out) *out = tmp;
    return tmp.type;
}

// ---- UTF-8 截断 ----
size_t vp_utf8_truncate(char *buf, size_t max_bytes)
{
    if (!buf || max_bytes == 0) return 0;
    size_t len = strlen(buf);
    size_t limit = max_bytes - 1;
    if (len <= limit) return len;
    size_t cut = utf8_prefix_len(buf, limit);
    buf[cut] = '\0';
    return cut;
}

int vp_utf8_char_count(const char *text)
{
    if (!text) return 0;
    int n = 0;
    for (const char *p = text; *p; p++) {
        unsigned char c = (unsigned char)*p;
        if (c == '\r') continue;
        if ((c & 0xC0) != 0x80) n++;
    }
    return n;
}

// ---- 结果文字分页 ----
// 返回一个 UTF-8 字符的字节数，*units 回填显示宽度（半角单位：ASCII=1，其余=2）。
static size_t utf8_char_info(const char *s, size_t len, int *units)
{
    unsigned char c = (unsigned char)s[0];
    size_t n = 1;
    int u = 2;
    if (c >= 0xF0) {
        n = 4;
    } else if (c >= 0xE0) {
        n = 3;
    } else if (c >= 0xC0) {
        n = 2;
    } else {
        n = 1;
        u = (c >= 0x20) ? 1 : 0;
    }
    if (n > len) n = len;
    if (units) *units = u;
    return n;
}

int vp_text_page_count(const char *text)
{
    if (!text || !text[0]) return 1;
    size_t len = strlen(text);
    size_t i = 0;
    int pages = 1, lines = 1, units = 0;
    while (i < len) {
        unsigned char c = (unsigned char)text[i];
        if (c == '\r') {
            i++;
            continue;
        }
        if (c == '\n') {
            i++;
            if (lines >= VP_PAGE_MAX_LINES) {
                pages++;
                lines = 1;
            } else {
                lines++;
            }
            units = 0;
            continue;
        }
        int u = 0;
        size_t n = utf8_char_info(text + i, len - i, &u);
        if (units > 0 && units + u > VP_PAGE_LINE_UNITS) {
            if (lines >= VP_PAGE_MAX_LINES) {
                pages++;
                lines = 1;
            } else {
                lines++;
            }
            units = 0;
        }
        units += u;
        i += n;
    }
    return pages;
}

size_t vp_text_page_get(const char *text, int page, char *out, size_t cap, int *total_pages)
{
    if (page < 0) page = 0;
    size_t out_len = 0;
    if (out && cap > 0) out[0] = '\0';
    if (!text || !text[0]) {
        if (total_pages) *total_pages = 1;
        return 0;
    }
    size_t len = strlen(text);
    size_t i = 0;
    int cur_page = 0, lines = 1, units = 0;
    while (i < len) {
        unsigned char c = (unsigned char)text[i];
        if (c == '\r') {
            i++;
            continue;
        }
        if (c == '\n') {
            if (cur_page == page && out && cap > 0 && out_len + 1 < cap) {
                out[out_len++] = '\n';
            }
            i++;
            if (lines >= VP_PAGE_MAX_LINES) {
                cur_page++;
                lines = 1;
            } else {
                lines++;
            }
            units = 0;
            continue;
        }
        int u = 0;
        size_t n = utf8_char_info(text + i, len - i, &u);
        if (units > 0 && units + u > VP_PAGE_LINE_UNITS) {
            if (lines >= VP_PAGE_MAX_LINES) {
                cur_page++;
                lines = 1;
            } else {
                lines++;
            }
            units = 0;
        }
        if (cur_page == page && out && out_len + n < cap) {
            memcpy(out + out_len, text + i, n);
            out_len += n;
        }
        units += u;
        i += n;
    }
    if (out && cap > 0) out[out_len < cap ? out_len : cap - 1] = '\0';
    if (total_pages) *total_pages = cur_page + 1;
    return out_len;
}

// ---- 状态机 ----
void vp_ctl_init(vp_ctl_t *c)
{
    memset(c, 0, sizeof(*c));
    c->state = VP_ST_WAITING;
    c->advertising = true;
}

static void set_str(char *dst, size_t cap, const char *src)
{
    if (!src) {
        if (cap > 0) dst[0] = '\0';
        return;
    }
    copy_bytes_utf8(dst, cap, src, strlen(src));
}

vp_action_t vp_ctl_event(vp_ctl_t *c, vp_event_t ev, const char *text)
{
    switch (ev) {
    case VP_EV_BLE_CONNECTED:
        c->connected = true;
        c->advertising = false;
        c->error[0] = '\0';
        c->status[0] = '\0';
        if (c->state == VP_ST_WAITING) c->state = VP_ST_READY;
        return VP_ACT_NONE;

    case VP_EV_BLE_DISCONNECTED:
        c->connected = false;
        c->advertising = true;
        c->error[0] = '\0';
        c->status[0] = '\0';
        if (c->state == VP_ST_RECORDING || c->state == VP_ST_SENDING) {
            c->state = VP_ST_WAITING;
            return VP_ACT_ABORT_RECORD;
        }
        c->state = VP_ST_WAITING;
        return VP_ACT_NONE;

    case VP_EV_OK_PRESS:
        if (c->state == VP_ST_RECORDING || c->state == VP_ST_SENDING) return VP_ACT_NONE;
        if (!c->connected) {
            set_str(c->error, sizeof(c->error), "请先连接电脑蓝牙");
            return VP_ACT_NONE;
        }
        c->error[0] = '\0';
        c->status[0] = '\0';
        c->state = VP_ST_RECORDING;
        return VP_ACT_START_RECORD;

    case VP_EV_OK_RELEASE:
        if (c->state != VP_ST_RECORDING) return VP_ACT_NONE;
        c->state = VP_ST_SENDING;
        return VP_ACT_STOP_RECORD;

    case VP_EV_REC_SENT:
        if (c->state != VP_ST_SENDING) return VP_ACT_NONE;
        c->state = c->connected ? VP_ST_RECOGNIZING : VP_ST_WAITING;
        return VP_ACT_NONE;

    case VP_EV_REC_TOO_SHORT:
        if (c->state == VP_ST_SENDING || c->state == VP_ST_RECORDING) {
            c->state = c->connected ? VP_ST_READY : VP_ST_WAITING;
            set_str(c->error, sizeof(c->error), "说话时间太短");
        }
        return VP_ACT_NONE;

    case VP_EV_REC_FAILED:
        if (c->state == VP_ST_SENDING || c->state == VP_ST_RECORDING) {
            c->state = c->connected ? VP_ST_READY : VP_ST_WAITING;
            set_str(c->error, sizeof(c->error), "录音失败");
        }
        return VP_ACT_NONE;

    case VP_EV_TEXT:
        if (text && text[0]) {
            copy_bytes_utf8(c->result, sizeof(c->result), text, strlen(text));
            c->error[0] = '\0';
        }
        c->status[0] = '\0';
        if (c->state == VP_ST_RECOGNIZING || c->state == VP_ST_SENDING) {
            c->state = c->connected ? VP_ST_READY : VP_ST_WAITING;
        }
        return VP_ACT_NONE;

    case VP_EV_TEXT_MORE:
        if (text && text[0]) {
            size_t cur = strlen(c->result);
            if (cur < sizeof(c->result) - 1) {
                copy_bytes_utf8(c->result + cur, sizeof(c->result) - cur, text,
                                strlen(text));
            }
            c->error[0] = '\0';
        }
        return VP_ACT_NONE;

    case VP_EV_STATUS:
        if (!text || !text[0]) {
            c->status[0] = '\0';
        } else if (strncmp(text, "ERR:", 4) == 0) {
            set_str(c->error, sizeof(c->error), text + 4);
            c->status[0] = '\0';
            if (c->state == VP_ST_RECOGNIZING) {
                c->state = c->connected ? VP_ST_READY : VP_ST_WAITING;
            }
        } else {
            set_str(c->status, sizeof(c->status), text);
        }
        return VP_ACT_NONE;

    case VP_EV_KEY_UP:
        // 上键单击：通知电脑按回车发送消息（录音/发送中忽略）。
        if (c->state == VP_ST_RECORDING || c->state == VP_ST_SENDING) return VP_ACT_NONE;
        if (!c->connected) return VP_ACT_NONE;
        c->status[0] = '\0';
        return VP_ACT_SEND_ENTER;

    case VP_EV_KEY_UP_LONG:
        // 长按上键：断开当前连接（ble_bridge 断开后自动重新广播）。
        if (!c->connected) return VP_ACT_NONE;
        return VP_ACT_DISCONNECT;

    case VP_EV_KEY_UP_DOUBLE:
        // 上键双击：切换翻译开/关（录音/发送中忽略，避免误触）。
        if (c->state == VP_ST_RECORDING || c->state == VP_ST_SENDING) return VP_ACT_NONE;
        c->translate_enabled = !c->translate_enabled;
        c->error[0] = '\0';
        return c->translate_enabled ? VP_ACT_TRANS_ON : VP_ACT_TRANS_OFF;

    case VP_EV_SET_TRANSLATE:
        // 电脑端同步翻译开关（text 为 "1" 或 "0"）；不回发确认，避免来回循环。
        c->translate_enabled = (text && text[0] == '1');
        return VP_ACT_NONE;

    case VP_EV_KEY_DOWN:
        if (c->state == VP_ST_RECORDING || c->state == VP_ST_SENDING) return VP_ACT_NONE;
        c->result[0] = '\0';
        c->status[0] = '\0';
        c->error[0] = '\0';
        return VP_ACT_NONE;

    case VP_EV_KEY_DOWN_LONG:
        // 长按下键：通知电脑撤销刚粘贴的文本。
        if (!c->connected) return VP_ACT_NONE;
        return VP_ACT_UNDO;

    case VP_EV_KEY_DOWN_DOUBLE:
        // 下键双击：结果文字翻页（仅在有结果且非录音/发送时有效）。
        if (c->state == VP_ST_RECORDING || c->state == VP_ST_SENDING) return VP_ACT_NONE;
        if (!c->result[0]) return VP_ACT_NONE;
        return VP_ACT_NEXT_PAGE;

    default:
        return VP_ACT_NONE;
    }
}
