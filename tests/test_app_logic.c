// tests/test_app_logic.c —— 语音输入伴侣纯逻辑主机测试（不依赖 ESP-IDF）。
#include "app_logic.h"

#include <stdio.h>
#include <string.h>

static int g_fail;

#define CHECK(cond)                                                             \
    do {                                                                        \
        if (!(cond)) {                                                          \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);              \
            g_fail++;                                                           \
        }                                                                       \
    } while (0)

static void test_adpcm_vector(void)
{
    static const int16_t samples[16] = {
        0, 1000, 2000, 4000, 8000, -4000, -8000, -16000,
        300, -300, 12000, 24000, 0, 0, 32000, -32000,
    };
    static const uint8_t expect_encoded[8] = {
        0x70, 0x77, 0xF7, 0xFF, 0x96, 0x77, 0x8C, 0xF7,
    };
    static const int16_t expect_decoded[16] = {
        0, 11, 41, 104, 240, -53, -684, -2041,
        481, -549, 4135, 14180, 1258, -479, 23210, -27575,
    };
    uint8_t encoded[8] = { 0 };
    vp_adpcm_state_t st;
    vp_adpcm_init(&st);
    vp_adpcm_encode(&st, samples, 16, encoded);
    CHECK(memcmp(encoded, expect_encoded, sizeof(encoded)) == 0);

    int16_t decoded[16] = { 0 };
    vp_adpcm_state_t dst;
    vp_adpcm_init(&dst);
    vp_adpcm_decode(&dst, encoded, sizeof(encoded), decoded);
    CHECK(memcmp(decoded, expect_decoded, sizeof(decoded)) == 0);
}

static void test_adpcm_roundtrip(void)
{
    // 三角波（等效约 440Hz）：验证稳态误差足够小且连续块编码状态不丢失。
    enum { N = VP_ADPCM_BLOCK_SAMPLES * 10 };
    static int16_t pcm[N];
    static int16_t out[N];
    static uint8_t adpcm[N / 2];
    for (int i = 0; i < N; i++) {
        int phase = i % 36;
        int tri = phase < 18 ? phase : 36 - phase;
        pcm[i] = (int16_t)((tri - 9) * 888);
    }
    vp_adpcm_state_t enc_st, dec_st;
    vp_adpcm_init(&enc_st);
    vp_adpcm_init(&dec_st);
    size_t a = 0;
    for (int off = 0; off < N; off += VP_ADPCM_BLOCK_SAMPLES) {
        vp_adpcm_encode(&enc_st, pcm + off, VP_ADPCM_BLOCK_SAMPLES, adpcm + a);
        a += VP_ADPCM_BLOCK_BYTES;
    }
    CHECK(a == N / 2);
    for (int off = 0; off < N / 2; off += VP_ADPCM_BLOCK_BYTES) {
        vp_adpcm_decode(&dec_st, adpcm + off, VP_ADPCM_BLOCK_BYTES, out + off * 2);
    }
    int max_err = 0;
    for (int i = 200; i < N; i++) {
        int e = pcm[i] - out[i];
        if (e < 0) e = -e;
        if (e > max_err) max_err = e;
    }
    CHECK(max_err < 600);
    CHECK(VP_ADPCM_BLOCK_SAMPLES == 320);
    CHECK(VP_ADPCM_BLOCK_BYTES == 160);
}

static void test_frames(void)
{
    uint8_t payload[3] = { 0x11, 0x22, 0x33 };
    uint8_t buf[16] = { 0 };
    size_t n = vp_frame_build(buf, sizeof(buf), VP_FRAME_AUDIO, 0x1234, payload, sizeof(payload));
    CHECK(n == 6);
    CHECK(buf[0] == VP_FRAME_AUDIO);
    CHECK(buf[1] == 0x34 && buf[2] == 0x12);
    CHECK(buf[3] == 0x11 && buf[4] == 0x22 && buf[5] == 0x33);

    uint8_t type = 0;
    uint16_t seq = 0;
    const uint8_t *pp = NULL;
    size_t plen = 0;
    CHECK(vp_frame_parse(buf, n, &type, &seq, &pp, &plen));
    CHECK(type == VP_FRAME_AUDIO && seq == 0x1234);
    CHECK(plen == 3 && pp[0] == 0x11 && pp[2] == 0x33);
    CHECK(!vp_frame_parse(buf, 2, &type, &seq, &pp, &plen));
    CHECK(vp_frame_build(buf, 5, VP_FRAME_AUDIO, 0, payload, sizeof(payload)) == 0);

    CHECK(vp_frame_payload_max(23) == 17);
    CHECK(vp_frame_payload_max(256) == 250);
    CHECK(vp_frame_payload_max(6) == 0);
    CHECK(vp_frame_payload_max(5) == 0);

    uint8_t end[VP_END_FRAME_LEN];
    CHECK(vp_end_frame_build(end, 0x00123456, 1) == VP_END_FRAME_LEN);
    CHECK(end[0] == VP_FRAME_END);
    CHECK(end[1] == 0x56 && end[2] == 0x34 && end[3] == 0x12 && end[4] == 0x00);
    CHECK(end[5] == 1);
    uint32_t samples = 0;
    uint8_t reason = 0;
    CHECK(vp_end_frame_parse(end, sizeof(end), &samples, &reason));
    CHECK(samples == 0x00123456 && reason == 1);
    CHECK(!vp_end_frame_parse(end, 5, &samples, &reason));
    end[0] = 0xA1;
    CHECK(!vp_end_frame_parse(end, sizeof(end), &samples, &reason));
}

static void test_parse_cmd(void)
{
    vp_cmd_t cmd;
    const char *ping = "PING\r\n";
    CHECK(vp_parse_cmd((const uint8_t *)ping, strlen(ping), &cmd) == VP_CMD_PING);

    const char *text = "TEXT:你好，世界";
    CHECK(vp_parse_cmd((const uint8_t *)text, strlen(text), &cmd) == VP_CMD_TEXT);
    CHECK(strcmp(cmd.text, "你好，世界") == 0);
    CHECK(cmd.len == strlen("你好，世界"));

    const char *status = "STATUS:正在识别...\n";
    CHECK(vp_parse_cmd((const uint8_t *)status, strlen(status), &cmd) == VP_CMD_STATUS);
    CHECK(strcmp(cmd.text, "正在识别...") == 0);

    const char *err = "STATUS:ERR:识别失败";
    CHECK(vp_parse_cmd((const uint8_t *)err, strlen(err), &cmd) == VP_CMD_STATUS);
    CHECK(strcmp(cmd.text, "ERR:识别失败") == 0);

    const char *unknown = "HELLO";
    CHECK(vp_parse_cmd((const uint8_t *)unknown, strlen(unknown), &cmd) == VP_CMD_UNKNOWN);
    CHECK(vp_parse_cmd((const uint8_t *)"", 0, &cmd) == VP_CMD_UNKNOWN);

    // 超长中文文本：按 UTF-8 边界截断到缓冲区容量内。
    char big[400];
    strcpy(big, "TEXT:");
    for (int i = 0; i < 100; i++) strcat(big, "中");
    CHECK(vp_parse_cmd((const uint8_t *)big, strlen(big), &cmd) == VP_CMD_TEXT);
    CHECK(strlen(cmd.text) <= sizeof(cmd.text) - 1);
    CHECK(strlen(cmd.text) % 3 == 0);
    CHECK(cmd.len == strlen(cmd.text));

    // 分片追加命令 MORE:
    CHECK(vp_parse_cmd((const uint8_t *)"MORE:后续", strlen("MORE:后续"), &cmd) == VP_CMD_MORE);
    CHECK(strcmp(cmd.text, "后续") == 0);
    CHECK(cmd.len == strlen("后续"));

    // 电脑端同步翻译开关：TRANS:1 / TRANS:0。
    CHECK(vp_parse_cmd((const uint8_t *)"TRANS:1", strlen("TRANS:1"), &cmd) == VP_CMD_TRANS);
    CHECK(strcmp(cmd.text, "1") == 0);
    CHECK(vp_parse_cmd((const uint8_t *)"TRANS:0\r\n", strlen("TRANS:0\r\n"), &cmd) == VP_CMD_TRANS);
    CHECK(strcmp(cmd.text, "0") == 0);
}

static void test_text_pages(void)
{
    char out[VP_RESULT_MAX];
    int total = 0;

    // 空文本
    CHECK(vp_text_page_count("") == 1);
    CHECK(vp_text_page_get("", 0, out, sizeof(out), &total) == 0 && total == 1);

    // ASCII：每行 24 字符、每页 9 行
    char ascii[400];
    for (int i = 0; i < 216; i++) ascii[i] = 'a';
    ascii[216] = '\0';
    CHECK(vp_text_page_count(ascii) == 1);
    CHECK(vp_text_page_get(ascii, 0, out, sizeof(out), &total) == 216 && total == 1);
    strcat(ascii, "b");
    CHECK(vp_text_page_count(ascii) == 2);
    CHECK(vp_text_page_get(ascii, 0, out, sizeof(out), &total) == 216 && total == 2);
    CHECK(vp_text_page_get(ascii, 1, out, sizeof(out), &total) == 1 && total == 2);
    CHECK(strcmp(out, "b") == 0);

    // 中文：每行 12 字、每页 9 行 = 108 字；109 字分两页，且不截断 UTF-8
    char zh[400];
    char *p = zh;
    for (int i = 0; i < 109; i++) {
        memcpy(p, "中", 3);
        p += 3;
    }
    *p = '\0';
    CHECK(vp_text_page_count(zh) == 2);
    size_t n0 = vp_text_page_get(zh, 0, out, sizeof(out), &total);
    CHECK(total == 2 && n0 == 108 * 3);
    size_t n1 = vp_text_page_get(zh, 1, out, sizeof(out), &total);
    CHECK(n1 == 3 && strcmp(out, "中") == 0);
    CHECK(vp_text_page_get(zh, 5, out, sizeof(out), &total) == 0);

    // 显式换行保留
    CHECK(vp_text_page_count("a\nb") == 1);
    CHECK(vp_text_page_get("a\nb", 0, out, sizeof(out), &total) == 3);
    CHECK(strcmp(out, "a\nb") == 0);
}

static void test_utf8_char_count(void)
{
    CHECK(vp_utf8_char_count("") == 0);
    CHECK(vp_utf8_char_count("abc") == 3);
    CHECK(vp_utf8_char_count("你好") == 2);
    CHECK(vp_utf8_char_count("你好，abc！") == 7);   // 含全角标点
    CHECK(vp_utf8_char_count("a\r\nb") == 3);        // \r 不计
}

static void test_utf8_truncate(void)
{
    char buf[16];
    strcpy(buf, "你好世界");
    size_t n = vp_utf8_truncate(buf, 8);
    CHECK(strcmp(buf, "你好") == 0);
    CHECK(n == 6);

    char ascii[8];
    strcpy(ascii, "abcdef");
    CHECK(vp_utf8_truncate(ascii, 4) == 3);
    CHECK(strcmp(ascii, "abc") == 0);
}

static void test_state_machine(void)
{
    vp_ctl_t c;
    vp_ctl_init(&c);
    CHECK(c.state == VP_ST_WAITING);
    CHECK(!c.connected && c.advertising);

    // 未连接时按 OK：提示错误、不录音。
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_WAITING);
    CHECK(strcmp(c.error, "请先连接电脑蓝牙") == 0);

    // 连接后清除错误，可开始录音。
    CHECK(vp_ctl_event(&c, VP_EV_BLE_CONNECTED, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_READY && c.connected && !c.advertising);
    CHECK(c.error[0] == '\0');
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(c.state == VP_ST_RECORDING);

    // 录音中蓝牙断开：中止录音并回到等待。
    CHECK(vp_ctl_event(&c, VP_EV_BLE_DISCONNECTED, NULL) == VP_ACT_ABORT_RECORD);
    CHECK(c.state == VP_ST_WAITING && !c.connected && c.advertising);

    // 重新连接 -> 录音 -> 松开 -> 太短。
    CHECK(vp_ctl_event(&c, VP_EV_BLE_CONNECTED, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_OK_RELEASE, NULL) == VP_ACT_STOP_RECORD);
    CHECK(c.state == VP_ST_SENDING);
    // 收尾期间再次按下 OK 应被忽略。
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_SENDING);
    CHECK(vp_ctl_event(&c, VP_EV_REC_TOO_SHORT, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_READY);
    CHECK(strcmp(c.error, "说话时间太短") == 0);

    // 正常一轮：按下（清错误）-> 松开 -> 发送完成 -> 等待识别 -> 收到文本。
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(c.error[0] == '\0' && c.state == VP_ST_RECORDING);
    CHECK(vp_ctl_event(&c, VP_EV_OK_RELEASE, NULL) == VP_ACT_STOP_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_REC_SENT, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_RECOGNIZING);
    CHECK(vp_ctl_event(&c, VP_EV_STATUS, "正在识别...") == VP_ACT_NONE);
    CHECK(strcmp(c.status, "正在识别...") == 0 && c.state == VP_ST_RECOGNIZING);
    CHECK(vp_ctl_event(&c, VP_EV_TEXT, "你好世界") == VP_ACT_NONE);
    CHECK(c.state == VP_ST_READY);
    CHECK(strcmp(c.result, "你好世界") == 0);
    CHECK(c.status[0] == '\0' && c.error[0] == '\0');

    // 识别失败：STATUS:ERR 设置错误并恢复就绪。
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_OK_RELEASE, NULL) == VP_ACT_STOP_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_REC_SENT, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_RECOGNIZING);
    CHECK(vp_ctl_event(&c, VP_EV_STATUS, "ERR:识别失败") == VP_ACT_NONE);
    CHECK(c.state == VP_ST_READY);
    CHECK(strcmp(c.error, "识别失败") == 0);
    CHECK(strcmp(c.result, "你好世界") == 0);

    // 上键：空闲时单击 = 通知电脑按回车发送；录音中单击/下键忽略。
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP, NULL) == VP_ACT_SEND_ENTER);
    CHECK(c.state == VP_ST_READY);
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_OK_RELEASE, NULL) == VP_ACT_STOP_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_REC_FAILED, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_READY && strcmp(c.error, "录音失败") == 0);

    // 上键长按断开；未连接时按键无动作；重连后长按下键撤销。
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP_LONG, NULL) == VP_ACT_DISCONNECT);
    CHECK(vp_ctl_event(&c, VP_EV_BLE_DISCONNECTED, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_WAITING);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP_LONG, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN_LONG, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_BLE_CONNECTED, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN_LONG, NULL) == VP_ACT_UNDO);

    // 下键清屏。
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN, NULL) == VP_ACT_NONE);
    CHECK(c.result[0] == '\0' && c.error[0] == '\0' && c.status[0] == '\0');
    // 无结果时双击下键不翻页。
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN_DOUBLE, NULL) == VP_ACT_NONE);

    // 上键双击切换翻译开/关；录音/发送/识别中忽略；电脑端可同步覆盖。
    CHECK(!c.translate_enabled);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP_DOUBLE, NULL) == VP_ACT_TRANS_ON);
    CHECK(c.translate_enabled);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP_DOUBLE, NULL) == VP_ACT_TRANS_OFF);
    CHECK(!c.translate_enabled);
    CHECK(vp_ctl_event(&c, VP_EV_SET_TRANSLATE, "1") == VP_ACT_NONE);
    CHECK(c.translate_enabled);
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP_DOUBLE, NULL) == VP_ACT_NONE);
    CHECK(c.translate_enabled);
    CHECK(vp_ctl_event(&c, VP_EV_OK_RELEASE, NULL) == VP_ACT_STOP_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_REC_SENT, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_UP_DOUBLE, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_TEXT, "临时") == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_SET_TRANSLATE, "0") == VP_ACT_NONE);
    CHECK(!c.translate_enabled);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN, NULL) == VP_ACT_NONE);
    CHECK(c.result[0] == '\0');

    // 分片回传：TEXT 首片 + MORE 追加；有结果时双击下键翻页。
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_OK_RELEASE, NULL) == VP_ACT_STOP_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_REC_SENT, NULL) == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_TEXT, "第一片") == VP_ACT_NONE);
    CHECK(vp_ctl_event(&c, VP_EV_TEXT_MORE, "第二片") == VP_ACT_NONE);
    CHECK(strcmp(c.result, "第一片第二片") == 0);
    CHECK(c.state == VP_ST_READY);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN_DOUBLE, NULL) == VP_ACT_NEXT_PAGE);
    CHECK(vp_ctl_event(&c, VP_EV_KEY_DOWN, NULL) == VP_ACT_NONE);
    CHECK(c.result[0] == '\0');

    // 等待识别时断开 -> 回到等待。
    CHECK(vp_ctl_event(&c, VP_EV_OK_PRESS, NULL) == VP_ACT_START_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_OK_RELEASE, NULL) == VP_ACT_STOP_RECORD);
    CHECK(vp_ctl_event(&c, VP_EV_REC_SENT, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_RECOGNIZING);
    CHECK(vp_ctl_event(&c, VP_EV_BLE_DISCONNECTED, NULL) == VP_ACT_NONE);
    CHECK(c.state == VP_ST_WAITING);
}

int main(void)
{
    test_adpcm_vector();
    test_adpcm_roundtrip();
    test_frames();
    test_parse_cmd();
    test_utf8_truncate();
    test_text_pages();
    test_utf8_char_count();
    test_state_machine();
    if (g_fail == 0) {
        printf("test_app_logic: all tests passed\n");
        return 0;
    }
    printf("test_app_logic: %d failure(s)\n", g_fail);
    return 1;
}
