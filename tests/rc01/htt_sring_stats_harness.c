// SPDX-License-Identifier: GPL-2.0-only
/* Exercise the real formatter with independent, packed firmware words. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32, __le32;
#define __packed __attribute__((packed))
#define BIT(n) (1U << (n))
#define GENMASK(h, l) ((~0U << (l)) & (~0U >> (31 - (h))))
#define __le32_to_cpu(v) (v)
#define le32_to_cpu(v) (v)
#define u32_get_bits(v, mask) (((v) & (mask)) >> __builtin_ctz(mask))
#define scnprintf(buf, size, ...) snprintf((char *)(buf), size, __VA_ARGS__)
#define ATH12K_HTT_STATS_BUF_SIZE 1024
struct debug_htt_stats_req { u32 buf_len; u8 buf[ATH12K_HTT_STATS_BUF_SIZE]; };

#include "prepared.inc"

int main(void)
{
	struct ath12k_htt_sring_stats_tlv tlv = {
		.mac_id__ring_id__arena__ep = 0x01040302,
		.base_addr_lsb = 0x89abcdef,
		.base_addr_msb = 0x76543210,
		.ring_size = 1024,
		.elem_size = 16,
		.num_avail_words__num_valid_words = 0x00220011,
		.head_ptr__tail_ptr = 0x00440033,
		.consumer_empty__producer_full = 0x00660055,
		.prefetch_count__internal_tail_ptr = 0x00880077,
	};
	struct debug_htt_stats_req req = { .buf_len = 7 };

	ath12k_htt_print_sring_stats_tlv(&tlv, sizeof(tlv) - 1, &req);
	assert(req.buf_len == 7);
	for (int i = 0; i < 2; i++) {
		req.buf_len = 0;
		ath12k_htt_print_sring_stats_tlv(&tlv, sizeof(tlv), &req);
		assert(req.buf_len && req.buf_len < sizeof(req.buf));
		fwrite(req.buf, 1, req.buf_len, stdout);
		tlv.head_ptr__tail_ptr = 0x00990033;
	}
	return 0;
}
