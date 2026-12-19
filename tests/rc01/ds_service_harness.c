// SPDX-License-Identifier: GPL-2.0-only
/* Host harness for the prepared ath12k_wifi7_ds_service() (WBM ring 6).
 * The function body is the real prepared source; everything it calls is a
 * recording stub. No hardware or kernel headers are involved.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint32_t u32;
typedef uint32_t __le32;
typedef uint64_t u64;
typedef struct { long long counter; } atomic64_t;
typedef struct { int held; } spinlock_t;

#define READ_ONCE(x) (*(volatile __typeof__(x) *)&(x))
#define WRITE_ONCE(x, v) (*(volatile __typeof__(x) *)&(x) = (v))
#define likely(x) __builtin_expect(!!(x), 1)
#define unlikely(x) __builtin_expect(!!(x), 0)
#define BIT(n) (1U << (n))
#define GENMASK(h, l) (((~0U) << (l)) & (~0U >> (31 - (h))))
#define U32_MAX 0xffffffffU
#define FIELD_GET(mask, value) (((value) & (mask)) >> __builtin_ctz(mask))
#define le32_to_cpu(value) (value)
#define le32_get_bits(value, mask) FIELD_GET(mask, value)

#define HAL_WBM_COMPL_TX_INFO0_REL_SRC_MODULE GENMASK(2, 0)
#define HAL_WBM_COMPL_TX_INFO0_TQM_RELEASE_REASON GENMASK(16, 13)
#define HAL_WBM_COMPL_TX_INFO0_CC_DONE BIT(26)
#define HAL_WBM_COMPL_TX_INFO0_WBM_INTERNAL_ERROR BIT(31)
#define BUFFER_ADDR_INFO1_SW_COOKIE GENMASK(19, 0)
#define HTT_TX_WBM_COMP_INFO0_STATUS GENMASK(16, 13)
#define HAL_WBM_REL_SRC_MODULE_TQM 0
#define HAL_WBM_REL_SRC_MODULE_FW 3
#define HAL_WBM_TQM_REL_REASON_FRAME_ACKED 0
#define HAL_WBM_TQM_REL_REASON_REMOVE_MPDU 1
#define HAL_WBM_REL_HTT_TX_COMP_STATUS_REINJ 3
#define HAL_WBM_REL_HTT_TX_COMP_STATUS_INSPECT 4
#define HAL_WBM_REL_HTT_TX_COMP_STATUS_MEC_NOTIFY 5
#define HAL_WBM_REL_HTT_TX_COMP_STATUS_MAX 8

#define expect(cond) do { if (!(cond)) { \
	fprintf(stderr, "%s:%d: expectation failed: %s\n", __FILE__, __LINE__, #cond); \
	exit(1); } } while (0)

struct list_head { struct list_head *next, *prev; };
struct net_device { int refs; };
struct sk_buff { struct net_device *dev; struct sk_buff *next; };
struct sk_buff_head { struct sk_buff *next; };
struct ath12k_base { int unused; };
struct hal_srng { spinlock_t lock; };
struct hal_wbm_completion_ring_tx { __le32 buf_va_lo, buf_va_hi, info0, info1, info2, info3; };
struct htt_tx_wbm_completion { __le32 info0, info1, info2, info3; };
struct ath12k_tx_desc_info { u32 ds_index; };
struct ath12k_ds_buffer { struct ath12k_tx_desc_info *desc; bool in_use; struct list_head list; };
struct ath12k_ds_ring { int id; };
struct qcom_ppe_ds { int unused; };
struct ath12k_ds {
	bool complete_ready, stopped, quarantined, faulted;
	struct ath12k_ds_ring complete;
	spinlock_t tx_lock;
	unsigned int buffer_count;
	struct ath12k_ds_buffer *buffers;
	struct list_head free_buffers;
	struct qcom_ppe_ds *handle;
	atomic64_t tx_completed, tx_acked, tx_dropped, tx_exception, bad_cookie;
};
struct ath12k_dp { struct ath12k_ds *ds; struct ath12k_base *ab; };

#define RING_SLOTS 8
static struct ath12k_ds ds;
static struct ath12k_dp dp;
static struct ath12k_base ab;
static struct hal_srng srng;
static struct qcom_ppe_ds handle;
static struct ath12k_tx_desc_info descs[RING_SLOTS + 1];
static struct ath12k_ds_buffer buffers[RING_SLOTS];
static struct hal_wbm_completion_ring_tx ring[RING_SLOTS];
static unsigned int ring_count, ring_next;
static int irq_held;
static int add_calls[3], access_begin, access_end, flush_rx, sync_calls, refill_ready, fault_calls;
static long long freed;

static void spin_lock(spinlock_t *lock) { expect(!lock->held); lock->held = 1; }
static void spin_unlock(spinlock_t *lock) { expect(lock->held); lock->held = 0; }
#define spin_lock_irqsave(lock, flags) do { (void)(flags); expect(!irq_held); irq_held = 1; spin_lock(lock); } while (0)
#define spin_unlock_irqrestore(lock, flags) do { (void)(flags); spin_unlock(lock); irq_held = 0; } while (0)
static bool no_locks(void) { return !irq_held && !srng.lock.held && !ds.tx_lock.held; }

static void atomic64_inc(atomic64_t *value) { value->counter++; }
static void atomic64_add(long long delta, atomic64_t *value)
{
	if (value == &ds.tx_completed)
		add_calls[0]++;
	else if (value == &ds.tx_acked)
		add_calls[1]++;
	else if (value == &ds.tx_dropped)
		add_calls[2]++;
	value->counter += delta;
}

static void __skb_queue_head_init(struct sk_buff_head *head) { head->next = NULL; }
static struct sk_buff *__skb_dequeue(struct sk_buff_head *head)
{
	struct sk_buff *skb = head->next;

	if (skb)
		head->next = skb->next;
	return skb;
}
static int dev_queue_xmit(struct sk_buff *skb) { (void)skb; expect(0); return 0; }
static void dev_put(struct net_device *dev) { (void)dev; }
static void list_add_tail(struct list_head *item, struct list_head *head)
{
	(void)item; (void)head;
	expect(ds.tx_lock.held);
	freed++;
}

static struct hal_srng *ath12k_ds_srng(struct ath12k_ds *owner, struct ath12k_ds_ring *ref)
{
	expect(owner == &ds && ref == &ds.complete);
	return &srng;
}
static void ath12k_hal_srng_access_begin(struct ath12k_base *base, struct hal_srng *ring_srng)
{
	expect(base == &ab && ring_srng == &srng && srng.lock.held);
	access_begin++;
}
static void ath12k_hal_srng_access_end(struct ath12k_base *base, struct hal_srng *ring_srng)
{
	expect(base == &ab && ring_srng == &srng && srng.lock.held);
	access_end++;
}
static void *ath12k_hal_srng_dst_get_next_entry(struct ath12k_base *base, struct hal_srng *ring_srng)
{
	expect(base == &ab && ring_srng == &srng && srng.lock.held);
	return ring_next < ring_count ? &ring[ring_next++] : NULL;
}
static struct ath12k_tx_desc_info *ath12k_dp_get_tx_desc(struct ath12k_dp *owner, u32 cookie)
{
	expect(owner == &dp);
	return cookie && cookie <= RING_SLOTS ? &descs[cookie] : NULL;
}
static void ath12k_ds_reinject(struct ath12k_ds *owner, struct ath12k_ds_buffer *buffer,
			       struct htt_tx_wbm_completion *htt, struct sk_buff_head *list)
{
	(void)owner; (void)buffer; (void)htt; (void)list;
	expect(0);
}
static void ath12k_ds_flush_rx(struct ath12k_ds *owner) { expect(owner == &ds && no_locks()); flush_rx++; }
static void qcom_ppe_ds_sync(struct qcom_ppe_ds *ppe) { expect(ppe == &handle && no_locks()); sync_calls++; }
static void qcom_ppe_ds_refill_ready(struct qcom_ppe_ds *ppe)
{
	expect(ppe == &handle && no_locks());
	expect(sync_calls == 1);
	refill_ready++;
}
static void ath12k_ds_fault(struct ath12k_ds *owner) { expect(owner == &ds && no_locks()); fault_calls++; }

#include "prepared_ds_service.inc"

static void reset(void)
{
	unsigned int i;

	memset(&ds, 0, sizeof(ds));
	memset(descs, 0, sizeof(descs));
	memset(buffers, 0, sizeof(buffers));
	memset(ring, 0, sizeof(ring));
	memset(add_calls, 0, sizeof(add_calls));
	ring_count = ring_next = 0;
	access_begin = access_end = flush_rx = sync_calls = refill_ready = fault_calls = 0;
	freed = 0;
	ds.complete_ready = true;
	ds.handle = &handle;
	ds.buffers = buffers;
	ds.buffer_count = RING_SLOTS;
	for (i = 0; i < RING_SLOTS; i++) {
		descs[i + 1].ds_index = i + 1;
		buffers[i].desc = &descs[i + 1];
		buffers[i].in_use = true;
	}
	dp.ds = &ds;
	dp.ab = &ab;
}

static void completion(u32 cookie, u32 reason)
{
	struct hal_wbm_completion_ring_tx *entry = &ring[ring_count++];

	entry->buf_va_hi = cookie;
	entry->info0 = HAL_WBM_REL_SRC_MODULE_TQM |
		       (reason << __builtin_ctz(HAL_WBM_COMPL_TX_INFO0_TQM_RELEASE_REASON));
}

static void expect_stats(long long completed, long long acked, long long dropped)
{
	expect(ds.tx_completed.counter == completed);
	expect(ds.tx_acked.counter == acked);
	expect(ds.tx_dropped.counter == dropped);
}

int main(int argc, char **argv)
{
	const char *scenario = argc > 1 ? argv[1] : "";
	int ret;

	reset();
	if (!strcmp(scenario, "empty")) {
		/* WBM6 has no completion: no shared-counter RMW at all, but the
		 * RX flush and PPE index handoff must still run every service.
		 */
		ret = ath12k_wifi7_ds_service(&dp, 64);
		expect(ret == 0);
		expect(add_calls[0] == 0 && add_calls[1] == 0 && add_calls[2] == 0);
		expect_stats(0, 0, 0);
		expect(access_begin == 1 && access_end == 0);
		expect(flush_rx == 1 && sync_calls == 1 && refill_ready == 0 && fault_calls == 0);
	} else if (!strcmp(scenario, "ack-drop")) {
		completion(1, HAL_WBM_TQM_REL_REASON_FRAME_ACKED);
		completion(2, HAL_WBM_TQM_REL_REASON_REMOVE_MPDU);
		ret = ath12k_wifi7_ds_service(&dp, 64);
		expect(ret == 1);
		expect(add_calls[0] == 1 && add_calls[1] == 1 && add_calls[2] == 1);
		expect_stats(2, 1, 1);
		expect(freed == 2 && !buffers[0].in_use && !buffers[1].in_use && buffers[2].in_use);
		expect(access_begin == 1 && access_end == 1);
		expect(flush_rx == 1 && sync_calls == 1 && refill_ready == 1 && fault_calls == 0);
	} else if (!strcmp(scenario, "ack-only")) {
		completion(3, HAL_WBM_TQM_REL_REASON_FRAME_ACKED);
		ret = ath12k_wifi7_ds_service(&dp, 64);
		expect(ret == 1);
		expect(add_calls[0] == 1 && add_calls[1] == 1 && add_calls[2] == 0);
		expect_stats(1, 1, 0);
		expect(flush_rx == 1 && sync_calls == 1 && refill_ready == 1 && fault_calls == 0);
	} else if (!strcmp(scenario, "fault-only")) {
		/* A bad cookie completes nothing: no counter RMW, no PPE sync
		 * while faulted, but the RX flush and fault handling remain.
		 */
		ring[ring_count++].buf_va_hi = RING_SLOTS + 1;
		ret = ath12k_wifi7_ds_service(&dp, 64);
		expect(ret == 1);
		expect(add_calls[0] == 0 && add_calls[1] == 0 && add_calls[2] == 0);
		expect_stats(0, 0, 0);
		expect(ds.bad_cookie.counter == 1 && ds.faulted);
		expect(access_end == 1);
		expect(flush_rx == 1 && sync_calls == 0 && refill_ready == 0 && fault_calls == 1);
	} else {
		fprintf(stderr, "unknown scenario %s\n", scenario);
		return 2;
	}
	puts("host-ds-service:ok");
	return 0;
}
