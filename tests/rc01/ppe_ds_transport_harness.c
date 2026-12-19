// SPDX-License-Identifier: GPL-2.0-only
/* Host harness for the prepared PPE Direct Switch transport (ppe_ds.c):
 * ppe_ds_sync_locked(), ppe_ds_poll(), ppe_ds_poll_retry() and the static
 * helpers they call are the real prepared source. EDMA registers, WLAN
 * index callbacks, NAPI and the hrtimer are recording stubs.
 */
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int64_t s64;
typedef u64 dma_addr_t;
typedef s64 ktime_t;
typedef struct { long long counter; } atomic64_t;
typedef struct { int held; } spinlock_t;

struct device { int unused; };
struct device_link { int unused; };
struct mutex { int unused; };
struct regmap { int unused; };
struct net_device { int unused; };
struct napi_struct { int scheduled; };
struct hrtimer { int armed; };
struct edma_rxfill_desc { u32 word0, word1, word2, word3; };
struct edma_txcmpl_desc { u32 word0, word1, word2, word3; };
struct ppe_device { struct device *dev; struct regmap *regmap; };

enum hrtimer_restart { HRTIMER_NORESTART, HRTIMER_RESTART };
#define HRTIMER_MODE_REL 1
#define NSEC_PER_USEC 1000L

#define READ_ONCE(x) (*(volatile __typeof__(x) *)&(x))
#define WRITE_ONCE(x, v) (*(volatile __typeof__(x) *)&(x) = (v))
#define likely(x) __builtin_expect(!!(x), 1)
#define unlikely(x) __builtin_expect(!!(x), 0)
#define BIT(n) (1U << (n))
#define U32_MAX 0xffffffffU
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - __builtin_offsetof(type, member)))
#define max(a, b) ({ __typeof__(a) _a = (a); __typeof__(b) _b = (b); _a > _b ? _a : _b; })
#define max_t(type, a, b) ({ type _a = (a); type _b = (b); _a > _b ? _a : _b; })
#define min_t(type, a, b) ({ type _a = (a); type _b = (b); _a < _b ? _a : _b; })
#define min3(a, b, c) ({ __typeof__(a) _x = (a); __typeof__(b) _y = (b); __typeof__(c) _z = (c); \
	_x = _x < _y ? _x : _y; _x < _z ? _x : _z; })
#define cpu_to_le32(x) ((u32)(x))
#define lower_32_bits(x) ((u32)(x))
#define upper_32_bits(x) ((u32)((u64)(x) >> 32))
#define dma_rmb() do { } while (0)
#define dma_wmb() do { } while (0)

#define expect(cond) do { if (!(cond)) { \
	fprintf(stderr, "%s:%d: expectation failed: %s\n", __FILE__, __LINE__, #cond); \
	exit(1); } } while (0)

enum {
	R_RXDESC_PROD, R_RXDESC_CONS, R_TXDESC_PROD, R_TXDESC_CONS,
	R_RXFILL_PROD, R_RXFILL_CONS, R_TXCMPL_PROD, R_TXCMPL_CONS,
	R_RXDESC_MASK, R_RXFILL_MASK, R_TX_MASK,
	R_RXDESC_STAT, R_RXFILL_STAT, R_TX_STAT, R_COUNT
};
#define EDMA_BASE_OFFSET 0x10000
#define REG(id, ring) ((id) * 16 + (ring))
#define EDMA_REG_RXDESC_PROD_IDX(r) REG(R_RXDESC_PROD, r)
#define EDMA_REG_RXDESC_CONS_IDX(r) REG(R_RXDESC_CONS, r)
#define EDMA_REG_TXDESC_PROD_IDX(r) REG(R_TXDESC_PROD, r)
#define EDMA_REG_TXDESC_CONS_IDX(r) REG(R_TXDESC_CONS, r)
#define EDMA_REG_RXFILL_PROD_IDX(r) REG(R_RXFILL_PROD, r)
#define EDMA_REG_RXFILL_CONS_IDX(r) REG(R_RXFILL_CONS, r)
#define EDMA_REG_TXCMPL_PROD_IDX(r) REG(R_TXCMPL_PROD, r)
#define EDMA_REG_TXCMPL_CONS_IDX(r) REG(R_TXCMPL_CONS, r)
#define EDMA_REG_RXDESC_INT_MASK(r) REG(R_RXDESC_MASK, r)
#define EDMA_REG_RXFILL_INT_MASK(r) REG(R_RXFILL_MASK, r)
#define EDMA_REG_TX_INT_MASK(r) REG(R_TX_MASK, r)
#define EDMA_REG_RXDESC_INT_STAT(r) REG(R_RXDESC_STAT, r)
#define EDMA_REG_RXFILL_INT_STAT(r) REG(R_RXFILL_STAT, r)
#define EDMA_REG_TX_INT_STAT(r) REG(R_TX_STAT, r)

#define RING 1
#define SLOTS 1024
static u32 regs[R_COUNT * 16];
static int reg_writes[R_COUNT * 16], total_writes;
static struct regmap map;
static int irq_disabled;

static int regmap_read(struct regmap *m, unsigned int reg, unsigned int *value)
{
	expect(m == &map && reg >= EDMA_BASE_OFFSET && reg - EDMA_BASE_OFFSET < R_COUNT * 16);
	*value = regs[reg - EDMA_BASE_OFFSET];
	return 0;
}

static int regmap_write(struct regmap *m, unsigned int reg, unsigned int value)
{
	expect(m == &map && reg >= EDMA_BASE_OFFSET && reg - EDMA_BASE_OFFSET < R_COUNT * 16);
	regs[reg - EDMA_BASE_OFFSET] = value;
	reg_writes[reg - EDMA_BASE_OFFSET]++;
	total_writes++;
	return 0;
}

static void spin_lock(spinlock_t *lock) { expect(!lock->held); lock->held = 1; }
static void spin_unlock(spinlock_t *lock) { expect(lock->held); lock->held = 0; }
#define spin_lock_irqsave(lock, flags) do { (void)(flags); spin_lock(lock); irq_disabled++; } while (0)
#define spin_unlock_irqrestore(lock, flags) do { (void)(flags); irq_disabled--; spin_unlock(lock); } while (0)

static void atomic64_inc(atomic64_t *value) { value->counter++; }
static void atomic64_add(long long delta, atomic64_t *value) { value->counter += delta; }

static u64 now_ns = 1000;
static u64 ktime_get_ns(void) { return now_ns += 1000; }
static ktime_t ns_to_ktime(u64 ns) { return (ktime_t)ns; }

static int napi_completes, napi_schedules, napi_direct;
static bool napi_complete_done(struct napi_struct *napi, int work)
{
	(void)napi;
	expect(work >= 0);
	napi_completes++;
	return true;
}
static void napi_schedule(struct napi_struct *napi) { (void)napi; napi_schedules++; }
static bool napi_schedule_prep(struct napi_struct *napi) { (void)napi; return true; }
static void __napi_schedule(struct napi_struct *napi) { (void)napi; napi_direct++; }

static int timer_starts, timer_mode;
static ktime_t timer_delay;
static void hrtimer_start(struct hrtimer *timer, ktime_t delay, int mode)
{
	(void)timer;
	timer_starts++;
	timer_delay = delay;
	timer_mode = mode;
}

static spinlock_t ppe_ds_fault_lock;
static bool ds_ring_stats;
static unsigned int ds_rx_retry_us = 250;

#include "prepared_types.inc"

static struct qcom_ppe_ds ds;
static struct ppe_ds_provider provider;
static struct ppe_device ppe;
static struct edma_rxfill_desc fill_ring[SLOTS];
static struct edma_txcmpl_desc complete_ring[SLOTS];
static u16 hw_tcl_cons, hw_reo_prod;
static bool more_reo_pending;
static int set_tcl_calls, set_reo_calls, fault_calls, release_calls;
static u16 last_tcl_prod, last_reo_cons;
static unsigned int pool, released_count;
static u64 released_cookies[64];
static int token;

static u16 get_tcl_cons(void *priv) { expect(priv == &token && ds.index_lock.held); return hw_tcl_cons; }
static u16 get_reo_prod(void *priv) { expect(priv == &token && ds.index_lock.held); return hw_reo_prod; }
static void set_tcl_prod(void *priv, u16 index)
{
	expect(priv == &token && ds.index_lock.held);
	set_tcl_calls++;
	last_tcl_prod = index;
}
static void set_reo_cons(void *priv, u16 index)
{
	expect(priv == &token && ds.index_lock.held);
	set_reo_calls++;
	last_reo_cons = index;
}
static bool more_reo(void *priv) { expect(priv == &token); return more_reo_pending; }
static unsigned int refill(void *priv, struct qcom_ppe_ds_buffer *buffers, unsigned int count,
			   unsigned int size)
{
	unsigned int i, granted = count < pool ? count : pool;

	expect(priv == &token && size == 2048);
	for (i = 0; i < granted; i++) {
		buffers[i].addr = 0x40000000ULL + (u64)i * size;
		buffers[i].cookie = 0x1234000000000000ULL | i;
	}
	pool -= granted;
	return granted;
}
static void release(void *priv, const u64 *cookies, unsigned int count)
{
	expect(priv == &token && count <= 64);
	memcpy(released_cookies, cookies, count * sizeof(*cookies));
	released_count = count;
	release_calls++;
}
static void fault(void *priv) { expect(priv == &token); fault_calls++; }

static struct qcom_ppe_ds_ops ops = {
	.get_tcl_cons = get_tcl_cons,
	.set_tcl_prod = set_tcl_prod,
	.get_reo_prod = get_reo_prod,
	.more_reo = more_reo,
	.set_reo_cons = set_reo_cons,
	.refill = refill,
	.release = release,
	.fault = fault,
};

#include "prepared_functions.inc"

/* All four ring indices synchronized; RXFILL full; TX completion empty. */
static void setup(void)
{
	memset(&ds, 0, sizeof(ds));
	memset(regs, 0, sizeof(regs));
	memset(reg_writes, 0, sizeof(reg_writes));
	memset(fill_ring, 0, sizeof(fill_ring));
	memset(complete_ring, 0, sizeof(complete_ring));
	total_writes = napi_completes = napi_schedules = napi_direct = 0;
	timer_starts = timer_mode = 0;
	timer_delay = 0;
	set_tcl_calls = set_reo_calls = fault_calls = release_calls = 0;
	released_count = pool = 0;
	more_reo_pending = false;
	ops.more_reo = more_reo;
	provider.ppe_dev = &ppe;
	ppe.regmap = &map;
	ds.provider = &provider;
	ds.cfg.ops = &ops;
	ds.cfg.priv = &token;
	ds.cfg.ppe2tcl_count = SLOTS;
	ds.cfg.reo2ppe_count = SLOTS;
	ds.cfg.buffer_size = 2048;
	ds.ring = RING;
	ds.running = true;
	ds.fill = fill_ring;
	ds.complete = complete_ring;
	regs[EDMA_REG_RXDESC_PROD_IDX(RING)] = ds.rx_prod = 10;
	hw_tcl_cons = ds.rx_cons = 10;
	hw_reo_prod = ds.tx_prod = 20;
	regs[EDMA_REG_TXDESC_CONS_IDX(RING)] = ds.tx_cons = 20;
	ds.fill_prod = 0;
	regs[EDMA_REG_RXFILL_CONS_IDX(RING)] = 1;
}

static int written(int reg) { return reg_writes[reg]; }
static u32 value(int reg) { return regs[reg]; }

static void expect_quiet_indices(void)
{
	expect(!written(EDMA_REG_RXDESC_CONS_IDX(RING)) && !written(EDMA_REG_TXDESC_PROD_IDX(RING)));
	expect(!set_tcl_calls && !set_reo_calls);
}

static void scenario_idle(void)
{
	qcom_ppe_ds_sync(&ds);
	expect(total_writes == 0);
	expect_quiet_indices();
	expect(ds.index_updates.counter == 1);
	expect(!ds.down_desc.counter && !ds.up_desc.counter && !ds.faulted && !fault_calls);
	qcom_ppe_ds_sync(&ds);
	expect(total_writes == 0 && ds.index_updates.counter == 2);
	expect(!ds.index_lock.held && !irq_disabled);
}

static void scenario_reo_only(void)
{
	hw_reo_prod = 25;
	qcom_ppe_ds_sync(&ds);
	expect(total_writes == 1 && written(EDMA_REG_TXDESC_PROD_IDX(RING)) == 1);
	expect(value(EDMA_REG_TXDESC_PROD_IDX(RING)) == 25 && ds.tx_prod == 25);
	expect(ds.up_desc.counter == 5 && ds.down_desc.counter == 0);
	expect(!set_tcl_calls && !set_reo_calls && ds.index_updates.counter == 1);

	/* A NAPI pass with no TX completion still hands REO progress to EDMA. */
	hw_reo_prod = 30;
	expect(ppe_ds_poll(&ds.napi, 64) == 0);
	expect(release_calls == 0 && ds.released.counter == 0);
	expect(value(EDMA_REG_TXDESC_PROD_IDX(RING)) == 30 && ds.up_desc.counter == 10);
	expect(napi_completes == 1 && timer_starts == 0 && ds.tx_deferred.counter == 0);
	expect(value(EDMA_REG_TX_INT_MASK(RING)) == 1 && value(EDMA_REG_RXDESC_INT_MASK(RING)) == 1);
	expect(value(EDMA_REG_RXFILL_INT_MASK(RING)) == PPE_DS_RXFILL_LOW_IRQ);
}

static void scenario_tcl_only(void)
{
	hw_tcl_cons = 14;
	qcom_ppe_ds_sync(&ds);
	expect(total_writes == 1 && written(EDMA_REG_RXDESC_CONS_IDX(RING)) == 1);
	expect(value(EDMA_REG_RXDESC_CONS_IDX(RING)) == 14 && ds.rx_cons == 14);
	expect(!set_tcl_calls && !set_reo_calls);
	expect(!ds.down_desc.counter && !ds.up_desc.counter && ds.index_updates.counter == 1);
}

static void scenario_edma_progress(void)
{
	regs[EDMA_REG_RXDESC_PROD_IDX(RING)] = 13;
	regs[EDMA_REG_TXDESC_CONS_IDX(RING)] = 22;
	qcom_ppe_ds_sync(&ds);
	expect(total_writes == 0);
	expect(set_tcl_calls == 1 && last_tcl_prod == 13 && ds.rx_prod == 13);
	expect(set_reo_calls == 1 && last_reo_cons == 22 && ds.tx_cons == 22);
	expect(ds.down_desc.counter == 3 && ds.up_desc.counter == 0);
}

static void scenario_wrap(void)
{
	regs[EDMA_REG_RXDESC_PROD_IDX(RING)] = ds.rx_prod = 1022;
	ds.tx_prod = 1022;
	hw_reo_prod = 1022;
	qcom_ppe_ds_sync(&ds);
	expect(total_writes == 0);
	regs[EDMA_REG_RXDESC_PROD_IDX(RING)] = 3;
	hw_reo_prod = 3;
	qcom_ppe_ds_sync(&ds);
	expect(!ds.faulted && !fault_calls);
	expect(ds.down_desc.counter == 5 && last_tcl_prod == 3 && ds.rx_prod == 3);
	expect(ds.up_desc.counter == 5 && ds.tx_prod == 3);
	expect(value(EDMA_REG_TXDESC_PROD_IDX(RING)) == 3);
}

static void scenario_bounds(void)
{
	int index;

	for (index = 0; index < 4; index++) {
		u16 *wlan[] = { &hw_tcl_cons, &hw_reo_prod };
		int edma[] = { EDMA_REG_RXDESC_PROD_IDX(RING), EDMA_REG_TXDESC_CONS_IDX(RING) };

		/* The last slot is valid; one past it is a protocol fault. */
		setup();
		if (index < 2)
			*wlan[index] = SLOTS - 1;
		else
			regs[edma[index - 2]] = SLOTS - 1;
		qcom_ppe_ds_sync(&ds);
		expect(!ds.faulted && !fault_calls && ds.index_updates.counter == 1);

		setup();
		if (index < 2)
			*wlan[index] = SLOTS;
		else
			regs[edma[index - 2]] = SLOTS;
		qcom_ppe_ds_sync(&ds);
		expect(ds.faulted && fault_calls == 1 && ds.index_updates.counter == 0);
		expect(total_writes == 3);
		expect(written(EDMA_REG_RXDESC_INT_MASK(RING)) == 1 && !value(EDMA_REG_RXDESC_INT_MASK(RING)));
		expect(written(EDMA_REG_RXFILL_INT_MASK(RING)) == 1 && !value(EDMA_REG_RXFILL_INT_MASK(RING)));
		expect(written(EDMA_REG_TX_INT_MASK(RING)) == 1 && !value(EDMA_REG_TX_INT_MASK(RING)));
		expect_quiet_indices();
		expect(!ds.down_desc.counter && !ds.up_desc.counter);
		qcom_ppe_ds_sync(&ds);
		expect(fault_calls == 1 && total_writes == 3);
	}

	/* An out-of-range EDMA completion index faults the NAPI pass. */
	setup();
	regs[EDMA_REG_TXCMPL_PROD_IDX(RING)] = SLOTS;
	expect(ppe_ds_poll(&ds.napi, 64) == 0);
	expect(ds.faulted && fault_calls == 1 && release_calls == 0);
	expect(napi_completes == 1 && timer_starts == 0);
	expect(!value(EDMA_REG_TX_INT_MASK(RING)) && !ppe_ds_fault_lock.held);
}

static void scenario_refill_short(void)
{
	unsigned int i;

	regs[EDMA_REG_RXFILL_CONS_IDX(RING)] = 0;
	pool = 10;
	expect(ppe_ds_poll(&ds.napi, 64) == 0);
	expect(ds.refill_short && ds.refill_failures.counter == 1 && ds.refilled.counter == 10);
	expect(ds.fill_prod == 10 && value(EDMA_REG_RXFILL_PROD_IDX(RING)) == 10);
	for (i = 0; i < 10; i++) {
		expect(fill_ring[i].word0 == 0x40000000U + i * 2048);
		expect(fill_ring[i].word1 == 2048U << 16);
		expect(fill_ring[i].word2 == i && fill_ring[i].word3 == 0x12340000U);
	}
	expect(napi_completes == 1);
	expect(written(EDMA_REG_RXDESC_INT_MASK(RING)) == 1 && value(EDMA_REG_RXDESC_INT_MASK(RING)) == 0);
	expect(!written(EDMA_REG_RXFILL_INT_MASK(RING)));
	expect(timer_starts == 1 && timer_mode == HRTIMER_MODE_REL && timer_delay == 250 * NSEC_PER_USEC);

	/* The one-shot retry only schedules NAPI. */
	expect(ppe_ds_poll_retry(&ds.poll_timer) == HRTIMER_NORESTART);
	expect(ds.poll_retries.counter == 1 && napi_schedules == 1);

	/* The WLAN pool recovers: wake the stalled refill once. */
	pool = 1000;
	qcom_ppe_ds_refill_ready(&ds);
	expect(ds.refill_wakes.counter == 1 && napi_direct == 1);
	expect(!value(EDMA_REG_RXDESC_INT_MASK(RING)) && !value(EDMA_REG_TX_INT_MASK(RING)));
	expect(ppe_ds_poll(&ds.napi, 64) == 64);
	expect(!ds.refill_short && ds.fill_prod == 74 && napi_completes == 1);

	/* Consumer has caught up; a partial refill completes and rearms. */
	regs[EDMA_REG_RXFILL_CONS_IDX(RING)] = 80;
	expect(ppe_ds_poll(&ds.napi, 64) == 0);
	expect(!ds.refill_short && ds.fill_prod == 79 && ds.refill_failures.counter == 1);
	expect(napi_completes == 2 && timer_starts == 1);
	expect(value(EDMA_REG_RXDESC_INT_MASK(RING)) == 1 && value(EDMA_REG_TX_INT_MASK(RING)) == 1);
	expect(value(EDMA_REG_RXFILL_INT_MASK(RING)) == PPE_DS_RXFILL_LOW_IRQ);
	qcom_ppe_ds_refill_ready(&ds);
	expect(ds.refill_wakes.counter == 1 && napi_direct == 1);
}

static void scenario_tx_deferred(void)
{
	unsigned int i;

	for (i = 0; i < 3; i++) {
		complete_ring[i].word0 = 0x100 + i;
		complete_ring[i].word1 = 0xa;
	}
	regs[EDMA_REG_TXCMPL_PROD_IDX(RING)] = 3;
	expect(ppe_ds_poll(&ds.napi, 64) == 3);
	expect(release_calls == 1 && released_count == 3 && ds.released.counter == 3);
	for (i = 0; i < 3; i++)
		expect(released_cookies[i] == ((0xaULL << 32) | (0x100 + i)));
	expect(ds.complete_cons == 3 && value(EDMA_REG_TXCMPL_CONS_IDX(RING)) == 3);
	expect(napi_completes == 1 && ds.tx_deferred.counter == 1);
	expect(written(EDMA_REG_TX_INT_MASK(RING)) == 1 && value(EDMA_REG_TX_INT_MASK(RING)) == 0);
	expect(value(EDMA_REG_RXDESC_INT_MASK(RING)) == 1);
	expect(timer_starts == 1 && timer_mode == HRTIMER_MODE_REL && timer_delay == 250 * NSEC_PER_USEC);

	expect(ppe_ds_poll_retry(&ds.poll_timer) == HRTIMER_NORESTART);
	expect(napi_schedules == 1 && ds.poll_retries.counter == 1);

	/* The next, empty pass restores the TX level interrupt. */
	expect(ppe_ds_poll(&ds.napi, 64) == 0);
	expect(release_calls == 1 && ds.tx_deferred.counter == 1 && timer_starts == 1);
	expect(written(EDMA_REG_TX_INT_MASK(RING)) == 2 && value(EDMA_REG_TX_INT_MASK(RING)) == 1);

	/* A stopped transport ignores a late retry timer. */
	ds.running = false;
	expect(ppe_ds_poll_retry(&ds.poll_timer) == HRTIMER_NORESTART);
	expect(napi_schedules == 1 && ds.poll_retries.counter == 1);
}

static void scenario_more_reo(void)
{
	more_reo_pending = true;
	expect(ppe_ds_poll(&ds.napi, 64) == 64);
	expect(napi_completes == 0 && timer_starts == 0);
	expect(!written(EDMA_REG_TX_INT_MASK(RING)) && !written(EDMA_REG_RXDESC_INT_MASK(RING)));
	more_reo_pending = false;
	expect(ppe_ds_poll(&ds.napi, 64) == 0);
	expect(napi_completes == 1);
	ops.more_reo = NULL;
	expect(ppe_ds_poll(&ds.napi, 64) == 0);
	expect(napi_completes == 2);
}

int main(int argc, char **argv)
{
	static const struct { const char *name; void (*run)(void); } scenarios[] = {
		{ "idle", scenario_idle },
		{ "reo-only", scenario_reo_only },
		{ "tcl-only", scenario_tcl_only },
		{ "edma-progress", scenario_edma_progress },
		{ "wrap", scenario_wrap },
		{ "bounds", scenario_bounds },
		{ "refill-short", scenario_refill_short },
		{ "tx-deferred", scenario_tx_deferred },
		{ "more-reo", scenario_more_reo },
	};
	unsigned int i;

	for (i = 0; argc > 1 && i < sizeof(scenarios) / sizeof(scenarios[0]); i++) {
		if (strcmp(argv[1], scenarios[i].name))
			continue;
		setup();
		scenarios[i].run();
		expect(!ds.index_lock.held && !ppe_ds_fault_lock.held && !irq_disabled);
		puts("host-ppe-ds-transport:ok");
		return 0;
	}
	fprintf(stderr, "unknown scenario\n");
	return 2;
}
