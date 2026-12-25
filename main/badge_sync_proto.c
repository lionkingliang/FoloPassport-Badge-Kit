// main/badge_sync_proto.c —— 蓝牙工牌同步分片帧编解码实现。
#include "badge_sync_proto.h"

#include <stdio.h>
#include <string.h>

static bool parse_nonneg(const uint8_t *s, size_t n, int *out)
{
    if (n == 0 || n > 9) return false;
    int v = 0;
    for (size_t i = 0; i < n; i++) {
        if (s[i] < '0' || s[i] > '9') return false;
        v = v * 10 + (int)(s[i] - '0');
    }
    *out = v;
    return true;
}

static bool next_uint(const uint8_t *data, size_t len, size_t *pos, int *out,
                      size_t *colon_out)
{
    const size_t start = *pos;
    size_t colon = start;
    while (colon < len && data[colon] != ':') colon++;
    if (colon >= len) return false;
    if (!parse_nonneg(data + start, colon - start, out)) return false;
    *colon_out = colon;
    *pos = colon + 1;
    return true;
}

bool badge_sync_is_request(const uint8_t *data, size_t len)
{
    return data != NULL && len >= 3 && memcmp(data, "@Q:", 3) == 0;
}

bool badge_sync_parse_request(const uint8_t *data, size_t len, int *id, int *total,
                              int *offset, const uint8_t **payload, size_t *payload_len)
{
    if (!badge_sync_is_request(data, len) || !id || !total || !offset || !payload ||
        !payload_len) {
        return false;
    }
    size_t pos = 3;
    size_t colon = 0;
    if (!next_uint(data, len, &pos, id, &colon)) return false;
    if (!next_uint(data, len, &pos, total, &colon)) return false;
    if (!next_uint(data, len, &pos, offset, &colon)) return false;
    if (*total <= 0 || *total > BADGE_SYNC_REQ_MAX) return false;
    if (*offset < 0 || *offset > *total) return false;
    const size_t plen = len - pos;
    if ((size_t)*offset + plen > (size_t)*total) return false;
    *payload = data + pos;
    *payload_len = plen;
    return true;
}

size_t badge_sync_build_response(char *out, size_t cap, int id, int offset,
                                 const uint8_t *payload, size_t len)
{
    if (!out || cap == 0) return 0;
    char head[32];
    const int hn = snprintf(head, sizeof(head), "@A:%d:%d:", id, offset);
    if (hn <= 0 || (size_t)hn >= sizeof(head)) return 0;
    if ((size_t)hn + len > cap) return 0;
    memcpy(out, head, (size_t)hn);
    if (len > 0 && payload) memcpy(out + hn, payload, len);
    return (size_t)hn + len;
}

size_t badge_sync_build_end(char *out, size_t cap, int id)
{
    if (!out || cap == 0) return 0;
    const int n = snprintf(out, cap, "@Z:%d", id);
    if (n <= 0 || (size_t)n >= cap) return 0;
    return (size_t)n;
}
