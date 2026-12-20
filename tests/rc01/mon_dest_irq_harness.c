// SPDX-License-Identifier: GPL-2.0-only
/* Feed HAL setup parameters into the prepared HTT encoder, stopping at HTC. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint32_t u32, __le32;
typedef uint64_t u64, dma_addr_t;
#define __packed __attribute__((packed))
#define BIT(n) (1U << (n))
#define GENMASK(h, l) ((~0U << (l)) & (~0U >> (31 - (h))))
#define cpu_to_le32(v) ((u32)(v))
#define le32_encode_bits(v, mask) (((u32)(v) << __builtin_ctz(mask)) & (mask))
#define lower_32_bits(v) ((u32)(v))
#define upper_32_bits(v) ((u32)((v) >> 32))
#define fallthrough __attribute__((fallthrough))
#include "headers.inc"

struct hal_srng { struct hal_srng_params params; };
struct ath12k_dp { bool ds; int eid; };
struct hw_ops { bool (*dp_srng_is_tx_comp_ring)(int); };
struct hw_params { struct hw_ops *hw_ops; bool rx_mac_buf_ring; };
struct ath12k_base {
	enum ath12k_hw_rev hw_rev;
	struct hw_params *hw_params;
	struct { struct hal_srng srng_list[1]; } hal;
	struct ath12k_dp dp;
};
struct sk_buff { struct htt_srng_setup_cmd *data; };
static struct htt_srng_setup_cmd sent;
static struct sk_buff packet = { &sent };
static bool rc01;
static bool is_tx(int n) { return n == 0; }
static bool of_machine_is_compatible(const char *name)
{
	return rc01 && !strcmp(name, "xiaomi,be10000");
}

static u32 memory[4096] __attribute__((aligned(HAL_RING_BASE_ALIGN)));
#define dma_alloc_coherent(dev, size, addr, flags) memory
#define PTR_ALIGN(ptr, align) (ptr)
#define ath12k_ab_to_dp(ab) (&(ab)->dp)
#define ath12k_hal_srng_get_entrysize(ab, type) ((int)sizeof(struct hal_mon_dest_desc))
#define ath12k_hal_srng_get_max_entries(ab, type) 1024
#define ath12k_warn(...) ((void)0)
#define ath12k_dbg(...) ((void)0)
#define ath12k_htc_alloc_skb(ab, len) (&packet)
#define skb_put(skb, len) assert((len) == sizeof(sent))
#define dev_kfree_skb_any(skb) ((void)0)
#define ath12k_htc_send(htc, eid, skb) ((void)(eid), 0)
#define ath12k_hal_srng_get_params(ab, srng, out) (*(out) = (srng)->params)
#define ath12k_hal_srng_get_hp_addr(ab, srng) 0
#define ath12k_hal_srng_get_tp_addr(ab, srng) 0
#define HAL_SRNG_SW2RXDMA_BUF0 160
#define HAL_SRNG_SW2RXDMA_BUF1 161

static void ath12k_dp_srng_msi_setup(struct ath12k_base *ab, struct hal_srng_params *p,
				     enum hal_ring_type type, int n)
{
	p->flags |= HAL_SRNG_FLAGS_MSI_INTR;
	p->msi_addr = 0x12345678fee00000ULL;
	p->msi_data = 0x47;
}

static int ath12k_hal_srng_setup(struct ath12k_base *ab, enum hal_ring_type type,
				 int n, int mac_id, struct hal_srng_params *p)
{
	ab->hal.srng_list[0].params = *p;
	return 0;
}

#include "prepared.inc"

static int failures;

static void check(enum ath12k_hw_rev rev, bool board, enum hal_ring_type type,
		  int n, u32 batch, u32 timer, u32 low, u32 intr)
{
	struct hw_ops ops = { is_tx };
	struct hw_params hw = { .hw_ops = &ops };
	struct ath12k_base ab = { .hw_rev = rev, .hw_params = &hw, .dp.ds = n == 6 };
	struct dp_srng ring = {};
	struct hal_srng_params *p = &ab.hal.srng_list[0].params;

	rc01 = board;
	assert(!ath12k_dp_srng_setup(&ab, &ring, type, n, 0, 512));
	assert(p->intr_batch_cntr_thres_entries == batch);
	assert(p->low_threshold == low);
	assert(!!(p->flags & HAL_SRNG_FLAGS_LOW_THRESH_INTR_EN) == !!low);
	assert(!!(p->flags & HAL_SRNG_FLAGS_MSI_INTR) == (type != HAL_PPE2TCL));
	if (p->intr_timer_thres_us != timer) {
		fprintf(stderr, "rev=%d rc01=%d ring=%d timer=%u expected=%u us\n",
			rev, board, type, p->intr_timer_thres_us, timer);
		failures++;
	}
	if (type != HAL_RXDMA_MONITOR_DST)
		return;

	assert(p->msi_addr == 0x12345678fee00000ULL && p->msi_data == 0x47);
	memset(&sent, 0xff, sizeof(sent));
	assert(!ath12k_dp_tx_htt_srng_setup(&ab, ring.ring_id, 0, type));
	assert((sent.info0 & 0xff) == HTT_H2T_MSG_TYPE_SRING_SETUP);
	assert(sent.ring_msi_addr_lo == 0xfee00000 && sent.ring_msi_addr_hi == 0x12345678);
	assert(sent.msi_data == 0x47 && sent.info2 == 0);
	if (sent.intr_info != intr) {
		fprintf(stderr, "rev=%d rc01=%d intr_info=%#010x expected=%#010x\n",
			rev, board, sent.intr_info, intr);
		failures++;
	}
}

int main(void)
{
	enum ath12k_hw_rev qcn[] = { ATH12K_HW_QCN9274_HW10, ATH12K_HW_QCN9274_HW20 };

	assert(HAL_SRNG_INT_TIMER_THRESHOLD_OTHER == 256);
	assert(HAL_SRNG_INT_BATCH_THRESHOLD_OTHER == 1);
	assert(HAL_SRNG_INT_TIMER_THRESHOLD_RX == 200);
	for (int i = 0; i < 2; i++) {
		check(qcn[i], true, HAL_RXDMA_MONITOR_DST, 0, 1, 1000, 0, 0x007d0004);
		check(qcn[i], false, HAL_RXDMA_MONITOR_DST, 0, 1, 256, 0, 0x00200004);
		check(qcn[i], true, HAL_REO_DST, 0, 128, 200, 0, 0);
		check(qcn[i], true, HAL_RXDMA_MONITOR_BUF, 0, 0, 200, 64, 0);
		check(qcn[i], true, HAL_RXDMA_MONITOR_STATUS, 0, 1, 200, 64, 0);
		check(qcn[i], true, HAL_WBM2SW_RELEASE, 0, 256, 1000, 0, 0);
		check(qcn[i], true, HAL_WBM2SW_RELEASE, 6, 256, 1000, 0, 0);
		check(qcn[i], true, HAL_REO_EXCEPTION, 0, 1, 256, 0, 0);
		check(qcn[i], true, HAL_RXDMA_DST, 0, 1, 256, 0, 0);
		check(qcn[i], true, HAL_PPE2TCL, 0, 128, 200, 0, 0);
	}
	check(ATH12K_HW_WCN7850_HW20, true, HAL_RXDMA_MONITOR_DST, 0, 1, 256, 0, 0x00200004);
	check(ATH12K_HW_IPQ5332_HW10, true, HAL_RXDMA_MONITOR_DST, 0, 1, 256, 0, 0x00200004);
	return failures != 0;
}
