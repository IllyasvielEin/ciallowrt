/* Real ath12k REO queue retirement functions on the host. The command ring,
 * status ring, allocator and DMA unmap are fault-injected; this checks command
 * order, resume, ownership and status dispatch, not REO cache behaviour or
 * device write-back. */
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef uint64_t u64;
typedef uint32_t __le32; typedef u64 dma_addr_t;
#define __packed __attribute__((packed))
#define BIT(n) (1U << (n))
#define ALIGN(x, a) (((x) + (a) - 1) / (a) * (a))
#define BUILD_BUG_ON(c) _Static_assert(!(c), #c)
#define lower_32_bits(x) ((u32)(x))
#define upper_32_bits(x) ((u32)((u64)(x) >> 32))
#define IEEE80211_NUM_TIDS 16
#define DP_MAX_PEER_ID 2047
#define GFP_ATOMIC 0
#define DMA_BIDIRECTIONAL 0
struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD_INIT(h) { &(h), &(h) }
static void list_add_tail(struct list_head *n, struct list_head *h) {
 n->prev = h->prev; n->next = h; h->prev->next = n; h->prev = n;
}
static void list_del(struct list_head *n) { n->prev->next = n->next; n->next->prev = n->prev; }
#define container_of(p, t, m) ((t *)((char *)(p) - offsetof(t, m)))
#define list_entry(p, t, m) container_of(p, t, m)
#define list_for_each_entry(e, h, m) \
 for (e = list_entry((h)->next, __typeof__(*e), m); &e->m != (h); \
      e = list_entry(e->m.next, __typeof__(*e), m))
#define list_for_each_entry_safe(e, n, h, m) \
 for (e = list_entry((h)->next, __typeof__(*e), m), \
      n = list_entry(e->m.next, __typeof__(*e), m); &e->m != (h); \
      e = n, n = list_entry(n->m.next, __typeof__(*n), m))
static int list_count(struct list_head *h) { int n = 0; for (struct list_head *p = h->next; p != h; p = p->next) n++; return n; }
#define spin_lock_bh(p) assert(++*(p) == 1)
#define spin_unlock_bh(p) assert(--*(p) == 0)
#define lockdep_assert_held(p) assert(*(p) == 1)
static int warnings, outstanding, fail_alloc_at, alloc_calls;
#define ath12k_warn(ab, ...) ((void)(ab), warnings++)
static void *harness_alloc(size_t n) {
 if (fail_alloc_at && ++alloc_calls == fail_alloc_at) return NULL;
 outstanding++; return calloc(1, n);
}
static void harness_free(void *p) { if (p) outstanding--; free(p); }
#define kzalloc_obj(o, g) ((__typeof__(&(o)))harness_alloc(sizeof(o)))
#define kfree harness_free
static unsigned long jiffies = 1000;
#define time_after(a, b) ((long)((b) - (a)) < 0)
#define msecs_to_jiffies(m) ((unsigned long)(m))
#define u32_encode_bits(v, f) ((void)(f), (u32)(v))
#define HAL_REO_CMD_UPD2_SSN 0
/* status TLV tags; the parsers are replaced by fake_parse() below */
enum { HAL_REO_GET_QUEUE_STATS_STATUS = 1, HAL_REO_FLUSH_QUEUE_STATUS, HAL_REO_FLUSH_CACHE_STATUS,
 HAL_REO_UNBLOCK_CACHE_STATUS, HAL_REO_FLUSH_TIMEOUT_LIST_STATUS,
 HAL_REO_DESCRIPTOR_THRESHOLD_REACHED_STATUS, HAL_REO_UPDATE_RX_REO_QUEUE_STATUS };
enum hal_pn_type { HAL_PN_TYPE_NONE };
typedef unsigned refcount_t;
#define refcount_set(p, v) (*(p) = (v))
#define refcount_inc(p) assert((*(p))++ > 0)
#define refcount_dec_and_test(p) (assert(*(p)), --*(p) == 0)
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
#define __set_bit(i, ids) ((ids)[i] = true)
#define __clear_bit(i, ids) ((ids)[i] = false)
static unsigned find_first_zero_bit(bool *ids, unsigned n) {
 unsigned i = 0; while (i < n && ids[i]) i++; return i;
}
struct ath12k_dp;
#include "reo-records.inc"
struct hal_reo_status { struct hal_reo_status_header uniform_hdr;
 union { struct hal_reo_status_flush_cache flush_cache; } u; };
struct hal_srng { int id, lock; };
struct hal_ops { u16 (*reo_status_dec_tlv_hdr)(void *tlv, void **desc); };
struct ath12k_hal { struct hal_srng srng_list[2]; const struct hal_ops *ops; };
struct dp_srng { int ring_id; };
struct hw_params { bool dp_primary_link_only, reoq_lut_support; };
struct lut { void *vaddr; };
struct ath12k_base { struct ath12k_dp *dp; struct ath12k_hal hal; const struct hw_params *hw_params; int dev; };
struct ath12k_dp { struct ath12k_base *ab; struct ath12k_hal *hal; struct dp_srng reo_cmd_ring, reo_status_ring;
 bool reo_cmd_ids[DP_REO_CMD_RING_SIZE];
 int dp_lock, reo_rxq_flush_lock, reo_cmd_lock; struct lut reoq_lut, ml_reoq_lut;
 struct list_head reo_cmd_list, reo_cmd_update_rx_queue_list, reo_cmd_cache_flush_list;
 int reo_cmd_cache_flush_count; };
struct ath12k { struct ath12k_base *ab; };
struct ath12k_dp_rx_tid { u8 tid; u32 ba_win_sz; struct ath12k_reoq_buf qbuf; };
struct ath12k_dp_peer { struct ath12k_reoq_buf reoq_bufs[IEEE80211_NUM_TIDS + 1];
 struct ath12k_dp_rx_tid rx_tid[IEEE80211_NUM_TIDS + 1]; };
struct ath12k_dp_link_peer { int peer_id; bool mlo, primary_link; u16 ml_id;
 u32 rx_tid_active_bitmask; struct ath12k_dp_peer *dp_peer; };
#define ath12k_ab_to_dp(a) ((a)->dp)

/* The HAL encodes the provided command ID independently of the ring slot.
 * Commands with NEED_STATUS append a response for deferred delivery. */
#define MAX_CMDS 64
static struct { int type; u32 lo, hi, flag, upd0, upd1; u16 win; int lock_held, num; } sent[MAX_CMDS];
static int nsent, ring_slots = 1000, zero_cmd_num;
static u64 reject_mask;
struct fake_status { u16 tag, num; enum hal_reo_cmd_status status;
 struct hal_reo_status_flush_cache flush; };
static struct fake_status statq[MAX_CMDS];
static int nstat, nstat_read;
/* BA window of a modelled REO queue descriptor, changed only by an UPDATE
 * that succeeds; FLUSH_QUEUE_1K_DESC on its base must match a window > 256. */
static struct { u32 lo; int win; } hwq = { .win = -1 };
static struct ath12k_dp dp = { .reo_cmd_list = LIST_HEAD_INIT(dp.reo_cmd_list),
 .reo_cmd_update_rx_queue_list = LIST_HEAD_INIT(dp.reo_cmd_update_rx_queue_list),
 .reo_cmd_cache_flush_list = LIST_HEAD_INIT(dp.reo_cmd_cache_flush_list) };
static struct hw_params hw = { .dp_primary_link_only = true, .reoq_lut_support = true };
static struct ath12k_base ab = { .dp = &dp, .hw_params = &hw };
static int ath12k_wifi7_hal_reo_cmd_send(struct ath12k_base *b, struct hal_srng *srng,
                                         enum hal_reo_cmd_type type, struct ath12k_hal_reo_cmd *cmd) {
 if (!ring_slots) return -ENOBUFS;
 ring_slots--;
 assert(nsent < MAX_CMDS);
 int num = cmd->cmd_num;
 enum hal_reo_cmd_status st = reject_mask & (1ULL << nsent) ? HAL_REO_CMD_FAILED : HAL_REO_CMD_SUCCESS;
 sent[nsent].type = type; sent[nsent].lo = cmd->addr_lo; sent[nsent].hi = cmd->addr_hi;
 sent[nsent].flag = cmd->flag; sent[nsent].upd0 = cmd->upd0; sent[nsent].upd1 = cmd->upd1;
 sent[nsent].win = cmd->ba_window_size; sent[nsent].num = num;
 sent[nsent].lock_held = dp.reo_cmd_lock; nsent++;
 if (hwq.win >= 0 && cmd->addr_lo == hwq.lo) {
  if (type == HAL_REO_CMD_UPDATE_RX_QUEUE && st == HAL_REO_CMD_SUCCESS &&
      (cmd->upd0 & HAL_REO_CMD_UPD0_BA_WINDOW_SIZE))
   hwq.win = cmd->ba_window_size;
  if (type == HAL_REO_CMD_FLUSH_CACHE)
   assert(!!(cmd->flag & HAL_REO_CMD_FLG_FLUSH_QUEUE_1K_DESC) == (hwq.win > 256));
 }
 if (cmd->flag & HAL_REO_CMD_FLG_NEED_STATUS)
  statq[nstat++] = (struct fake_status){ type == HAL_REO_CMD_FLUSH_CACHE ?
   HAL_REO_FLUSH_CACHE_STATUS : HAL_REO_UPDATE_RX_REO_QUEUE_STATUS, num, st };
 if (zero_cmd_num) return 0;
 return num;
}
/* status ring model */
#define ath12k_hal_srng_access_begin(a, s) ((void)0)
#define ath12k_hal_srng_access_end(a, s) ((void)0)
static void *ath12k_hal_srng_dst_get_next_entry(struct ath12k_base *b, struct hal_srng *s) {
 return nstat_read < nstat ? &statq[nstat_read++] : NULL;
}
static u16 dec_tlv(void *tlv, void **desc) { *desc = tlv; return ((struct fake_status *)tlv)->tag; }
static const struct hal_ops hal_ops = { .reo_status_dec_tlv_hdr = dec_tlv };
static void fake_parse(void *d, struct hal_reo_status *s) {
 s->uniform_hdr.cmd_num = ((struct fake_status *)d)->num;
 s->uniform_hdr.cmd_status = ((struct fake_status *)d)->status;
 s->u.flush_cache = ((struct fake_status *)d)->flush;
}
#define ath12k_wifi7_hal_reo_status_queue_stats(a, d, s) fake_parse(d, s)
#define ath12k_wifi7_hal_reo_flush_queue_status(a, d, s) fake_parse(d, s)
#define ath12k_wifi7_hal_reo_flush_cache_status(a, d, s) fake_parse(d, s)
#define ath12k_wifi7_hal_reo_unblk_cache_status(a, d, s) fake_parse(d, s)
#define ath12k_wifi7_hal_reo_flush_timeout_list_status(a, d, s) fake_parse(d, s)
#define ath12k_wifi7_hal_reo_desc_thresh_reached_status(a, d, s) fake_parse(d, s)
#define ath12k_wifi7_hal_reo_update_rx_reo_queue_status(a, d, s) fake_parse(d, s)
static int unmaps; static u32 unmap_size;
static void dma_unmap_single(int dev, dma_addr_t a, u32 size, int dir) { unmaps++; unmap_size = size; }
static int list_processed;
static void ath12k_dp_rx_process_reo_cmd_update_rx_queue_list(struct ath12k_dp *d) { list_processed++; }
void ath12k_dp_reo_cmd_free(struct ath12k_dp *d, void *ctx, enum hal_reo_cmd_status status);
int ath12k_wifi7_dp_reo_cache_flush(struct ath12k_base *b, struct ath12k_dp_rx_tid_rxq *rx_tid);
#define ath12k_dp_arch_reo_cache_flush(d, t) ath12k_wifi7_dp_reo_cache_flush((d)->ab, t)
/* rx tid setup collaborators */
static struct ath12k_dp_link_peer *lookup_peer;
static int assign_calls, fail_assign, qref_calls;
#define ath12k_dp_link_peer_find_by_vdev_and_addr(d, v, a) (lookup_peer)
#define ath12k_dp_arch_peer_rx_tid_reo_update(d, p, t, w, s, u) ((t)->ba_win_sz = (w), 0)
#define ath12k_wmi_peer_rx_reorder_queue_setup(...) 0
#define ath12k_dp_arch_peer_rx_tid_qref_setup(d, id, t, pa) ((void)(pa), qref_calls++)
static int ath12k_dp_arch_rx_assign_reoq(struct ath12k_dp *d, struct ath12k_dp_peer *p,
                                         struct ath12k_dp_rx_tid *t, u16 ssn, enum hal_pn_type pn) {
 struct ath12k_reoq_buf *buf = &p->reoq_bufs[t->tid];
 assign_calls++;
 if (fail_assign) return -ENOMEM;
 if (!buf->vaddr) { buf->vaddr = harness_alloc(1); buf->paddr_aligned = 0x1000; buf->size = 1536; }
 t->qbuf = *buf;
 return 0;
}

#include "reo-functions.inc"

static const u32 F_STATUS = HAL_REO_CMD_FLG_NEED_STATUS, F_FWD = HAL_REO_CMD_FLG_FLUSH_FWD_ALL_MPDUS,
 F_1K = HAL_REO_CMD_FLG_FLUSH_QUEUE_1K_DESC;
#define BASE 0xfffffc00ULL /* +0x400 crosses 4 GiB */
static void reset(void) {
 nsent = 0; ring_slots = 1000; zero_cmd_num = 0; fail_alloc_at = 0; alloc_calls = 0;
 ath12k_dp_rx_reo_cmd_list_cleanup(&ab);
 warnings = 0; unmaps = 0; reject_mask = 0; nstat = nstat_read = 0; hwq.win = -1;
 for (int i = 0; i < DP_REO_CMD_RING_SIZE; i++) assert(!dp.reo_cmd_ids[i]);
 assert(!dp.dp_lock && !dp.reo_cmd_lock && !dp.reo_rxq_flush_lock);
}
static struct ath12k_dp_rx_tid_rxq queue(u8 tid, u32 size, u16 win) {
 struct ath12k_dp_rx_tid_rxq q = { .tid = tid, .ba_win_sz = win,
  .qbuf = { .paddr_aligned = BASE, .size = size } };
 return q;
}
static void check_sequence(u32 size, u32 final_flag) {
 u32 lines = size / 128;
 assert(nsent == (int)lines);
 for (u32 i = 0; i + 1 < lines; i++) {
  u64 a = BASE + size - 128 * (i + 1);
  assert(sent[i].type == HAL_REO_CMD_FLUSH_CACHE && sent[i].flag == F_STATUS && sent[i].lock_held);
  assert(sent[i].lo == lower_32_bits(a) && sent[i].hi == upper_32_bits(a));
 }
 assert(sent[lines - 1].lo == lower_32_bits(BASE) && sent[lines - 1].hi == 0);
 assert(sent[lines - 1].flag == final_flag);
}
/* Run the flush until the final command is queued; return the number of calls. */
static int flush_to_end(struct ath12k_dp_rx_tid_rxq *q) {
 int calls = 1;
 while (ath12k_wifi7_dp_reo_cache_flush(&ab, q)) { ring_slots = 1000; fail_alloc_at = 0; calls++; assert(calls < 20); }
 return calls;
}

/* A QoS queue of a peer whose BA window is programmed and then retired */
static struct ath12k_dp_peer wpeer;
static struct ath12k_dp_link_peer wlink = { .peer_id = 7, .primary_link = true, .dp_peer = &wpeer,
 .rx_tid_active_bitmask = BIT(3) };
static struct ath12k_dp_rx_tid *window_queue(u16 win) {
 struct ath12k_dp_rx_tid *t = &wpeer.rx_tid[3];
 *t = (struct ath12k_dp_rx_tid){ .tid = 3, .ba_win_sz = win,
  .qbuf = { .vaddr = harness_alloc(1), .paddr_aligned = 0x2000, .size = 1536 } };
 hwq.lo = 0x2000; hwq.win = win;
 return t;
}

int main(int argc, char **argv) {
 dp.ab = &ab; ab.hal.ops = &hal_ops; dp.hal = &ab.hal;
 assert(argc == 2);
 if (!strcmp(argv[1], "controller")) {
  /* A clean base status cannot vouch for a dirty extension line. */
  for (int error = 0; error <= 4; error++) {
   reset();
   int before = outstanding;
   struct ath12k_dp_rx_tid_rxq q = queue(3, 1536, 1024);
   q.qbuf.vaddr = harness_alloc(1);
   if (!error) reject_mask = 1ULL << 4;
   dp.reo_cmd_cache_flush_count = ATH12K_DP_RX_REO_DESC_FREE_THRES;
   ath12k_dp_rx_tid_del_func(&dp, &q, HAL_REO_CMD_SUCCESS);
   assert(nstat == 12 && statq[11].status == HAL_REO_CMD_SUCCESS);
   statq[4].flush.err_detected = error == 4;
   statq[4].flush.cache_controller_flush_status_err = error & 3;
   /* Busy precedes the base. Deliver a locked-line error after the base. */
   if (error == 2) {
    struct fake_status last = statq[4];
    statq[4] = statq[11]; statq[11] = last;
   }
   nstat = 11;
   ath12k_wifi7_dp_rx_process_reo_status(&dp);
   assert(!unmaps && !warnings && list_count(&dp.reo_cmd_list) == 1);
   nstat = 12;
   ath12k_wifi7_dp_rx_process_reo_status(&dp);
   assert(!unmaps && outstanding == before + 1 && warnings == 1);
   harness_free(q.qbuf.vaddr);
  }
 } else if (!strcmp(argv[1], "flush")) {
  static const struct { u16 win; bool big; } wins[] = { {1, 0}, {64, 0}, {256, 0}, {257, 1}, {1024, 1} };
  for (unsigned i = 0; i < sizeof(wins) / sizeof(wins[0]); i++) {
   reset();
   struct ath12k_dp_rx_tid_rxq q = queue(0, 1536, wins[i].win);
   assert(ath12k_wifi7_dp_reo_cache_flush(&ab, &q) == 0);
   check_sequence(1536, F_STATUS | F_FWD | (wins[i].big ? F_1K : 0));
   assert(sent[0].lo == 0x180 && sent[0].hi == 1 && sent[10].lo == 0xfffffc80 && sent[10].hi == 0);
   assert(nstat == 12 && list_count(&dp.reo_cmd_list) == 12);
   struct ath12k_dp_rx_reo_cmd *c;
   int k = 0;
   list_for_each_entry(c, &dp.reo_cmd_list, list) {
    assert(c->handler == ath12k_dp_reo_cmd_free && c->cmd_num == statq[k++].num);
    assert(c->data.qbuf.size == 1536 && q.qbuf.size == 1536);
   }
  }
  reset();
  struct ath12k_dp_rx_tid_rxq q = queue(HAL_DESC_REO_NON_QOS_TID, 128, 1024);
  assert(ath12k_wifi7_dp_reo_cache_flush(&ab, &q) == 0);
  check_sequence(128, F_STATUS | F_FWD);
 } else if (!strcmp(argv[1], "resume")) {
  for (int slots = 0; slots <= 12; slots++) {
   reset();
   struct ath12k_dp_rx_tid_rxq q = queue(3, 1536, 1024);
   ring_slots = slots;
   int calls = flush_to_end(&q);
   assert(calls == (slots < 12 ? 2 : 1));
   check_sequence(1536, F_STATUS | F_FWD | F_1K);
   assert(q.qbuf.size == 1536 && list_count(&dp.reo_cmd_list) == 12);
  }
  /* tracking entry allocation fails after all prefixes were queued */
  reset();
  struct ath12k_dp_rx_tid_rxq q = queue(3, 1536, 64);
  fail_alloc_at = 12;
  assert(ath12k_wifi7_dp_reo_cache_flush(&ab, &q) == -ENOMEM);
  assert(nsent == 11 && list_count(&dp.reo_cmd_list) == 11);
  assert(ath12k_wifi7_dp_reo_cache_flush(&ab, &q) == 0);
  check_sequence(1536, F_STATUS | F_FWD);
 } else if (!strcmp(argv[1], "track")) {
  struct ath12k_hal_reo_cmd cmd = {};
  struct ath12k_dp_rx_tid_rxq q = queue(1, 1536, 1);
  reset();
  int before = outstanding;
  fail_alloc_at = 1;
  assert(ath12k_wifi7_dp_reo_cmd_send(&ab, &q, HAL_REO_CMD_UPDATE_RX_QUEUE, &cmd,
                                      ath12k_dp_rx_tid_del_func) == -ENOMEM);
  assert(nsent == 0 && outstanding == before);
  reset(); ring_slots = 0;
  assert(ath12k_wifi7_dp_reo_cmd_send(&ab, &q, HAL_REO_CMD_UPDATE_RX_QUEUE, &cmd,
                                      ath12k_dp_rx_tid_del_func) == -ENOBUFS);
  assert(outstanding == before && list_count(&dp.reo_cmd_list) == 0);
  reset(); zero_cmd_num = 1;
  assert(ath12k_wifi7_dp_reo_cmd_send(&ab, &q, HAL_REO_CMD_UPDATE_RX_QUEUE, &cmd,
                                      ath12k_dp_rx_tid_del_func) == -EINVAL);
  assert(outstanding == before && list_count(&dp.reo_cmd_list) == 0);
  reset();
  assert(ath12k_wifi7_dp_reo_cmd_send(&ab, &q, HAL_REO_CMD_UPDATE_RX_QUEUE, &cmd,
                                      ath12k_dp_rx_tid_del_func) == 0);
  assert(sent[0].lock_held == 1 && list_count(&dp.reo_cmd_list) == 1);
  assert(ath12k_wifi7_dp_reo_cmd_send(&ab, &q, HAL_REO_CMD_UPDATE_RX_QUEUE, &cmd, NULL) == 0);
  assert(sent[1].lock_held == 0 && list_count(&dp.reo_cmd_list) == 1);
  reset();
  assert(outstanding == before);
 } else if (!strcmp(argv[1], "free")) {
  static const enum hal_reo_cmd_status bad[] = { HAL_REO_CMD_BLOCKED, HAL_REO_CMD_FAILED,
   HAL_REO_CMD_RESOURCE_BLOCKED };
  for (unsigned i = 0; i < 3; i++) {
   reset();
   struct ath12k_dp_rx_tid_rxq q = queue(2, 1536, 1);
   q.qbuf.vaddr = harness_alloc(1);
   ath12k_dp_reo_cmd_free(&dp, &q, bad[i]);
   assert(unmaps == 0 && q.qbuf.vaddr && warnings == 1);
   harness_free(q.qbuf.vaddr);
  }
  static const enum hal_reo_cmd_status good[] = { HAL_REO_CMD_SUCCESS, HAL_REO_CMD_DRAIN };
  for (unsigned i = 0; i < 2; i++) {
   reset();
   int before = outstanding;
   struct ath12k_dp_rx_tid_rxq q = queue(2, 1536, 1);
   q.qbuf.vaddr = harness_alloc(1);
   ath12k_dp_reo_cmd_free(&dp, &q, good[i]);
   assert(unmaps == 1 && unmap_size == 1536 && !q.qbuf.vaddr && outstanding == before);
  }
  /* delete completion cannot queue the flush: keep the descriptor */
  reset();
  struct ath12k_dp_rx_tid_rxq q = queue(2, 1536, 1);
  q.qbuf.vaddr = harness_alloc(1);
  fail_alloc_at = 1;
  ath12k_dp_rx_tid_del_func(&dp, &q, HAL_REO_CMD_SUCCESS);
  assert(unmaps == 0 && q.qbuf.vaddr && warnings == 1 && dp.reo_cmd_cache_flush_count == 0);
  /* normal completion queues it; the aged entry is flushed and retired once */
  reset();
  ath12k_dp_rx_tid_del_func(&dp, &q, HAL_REO_CMD_SUCCESS);
  assert(dp.reo_cmd_cache_flush_count == 1 && nsent == 0 && unmaps == 0);
  jiffies += ATH12K_DP_RX_REO_DESC_FREE_TIMEOUT_MS + 1;
  ring_slots = 5;
  struct ath12k_dp_rx_tid_rxq q2 = queue(4, 128, 1);
  q2.qbuf.vaddr = harness_alloc(1);
  ath12k_dp_rx_tid_del_func(&dp, &q2, HAL_REO_CMD_SUCCESS);
  assert(nsent == 5 && dp.reo_cmd_cache_flush_count == 2);
  ath12k_wifi7_dp_rx_process_reo_status(&dp);
  assert(!unmaps && !list_count(&dp.reo_cmd_list));
  ring_slots = 1000;
  jiffies += ATH12K_DP_RX_REO_DESC_FREE_TIMEOUT_MS + 1;
  struct ath12k_dp_rx_tid_rxq q3 = queue(5, 128, 1);
  q3.qbuf.vaddr = harness_alloc(1);
  ath12k_dp_rx_tid_del_func(&dp, &q3, HAL_REO_CMD_SUCCESS);
  /* first entry resumes at its cursor, second (128 B) is base only, third is young */
  assert(nsent == 13 && dp.reo_cmd_cache_flush_count == 1 && list_count(&dp.reo_cmd_list) == 8);
  for (int i = 0; i + 1 < 12; i++) assert(sent[i].lo == lower_32_bits(BASE + 1536 - 128 * (i + 1)));
  assert(sent[11].lo == lower_32_bits(BASE) && sent[11].flag == (F_STATUS | F_FWD));
  assert(sent[12].lo == lower_32_bits(BASE));
  /* status completions release each descriptor exactly once */
  ath12k_wifi7_dp_rx_process_reo_status(&dp);
  assert(unmaps == 2 && unmap_size == 128);
  struct ath12k_dp_rx_tid_rxq q4 = queue(6, 1536, 1);
  q4.qbuf.vaddr = harness_alloc(1);
  ath12k_dp_rx_tid_del_func(&dp, &q4, HAL_REO_CMD_DRAIN);
  assert(unmaps == 3 && unmap_size == 1536 && !q4.qbuf.vaddr);
 } else if (!strcmp(argv[1], "drain")) {
  for (int slots = 0; slots <= 12; slots++) {
   reset();
   int before = outstanding;
   struct ath12k_dp_rx_tid_rxq q = queue(3, 1536, 64);
   q.qbuf.vaddr = harness_alloc(1);
   dp.reo_cmd_cache_flush_count = ATH12K_DP_RX_REO_DESC_FREE_THRES;
   ring_slots = slots;
   ath12k_dp_rx_tid_del_func(&dp, &q, HAL_REO_CMD_SUCCESS);
   assert(nsent == slots && !unmaps);
   ath12k_dp_rx_reo_cmd_list_cleanup(&ab);
   assert(unmaps == 1 && unmap_size == 1536 && outstanding == before);
  }
 } else if (!strcmp(argv[1], "setup")) {
  struct ath12k ar = { .ab = &ab };
  static struct ath12k_dp_peer dp_peer;
  struct ath12k_dp_link_peer peer = { .peer_id = 7, .primary_link = true, .dp_peer = &dp_peer };
  static int lut;
  dp.reoq_lut.vaddr = dp.ml_reoq_lut.vaddr = &lut;
  lookup_peer = &peer;
  reset();
  int before = outstanding;
  fail_alloc_at = 1;
  assert(ath12k_dp_rx_peer_tid_setup(&ar, NULL, 0, 3, 1, 0, HAL_PN_TYPE_NONE) == -ENOMEM);
  assert(assign_calls == 0 && !peer.rx_tid_active_bitmask && !dp_peer.reoq_bufs[3].vaddr);
  assert(outstanding == before && list_count(&dp.reo_cmd_update_rx_queue_list) == 0);
  reset(); fail_assign = 1;
  assert(ath12k_dp_rx_peer_tid_setup(&ar, NULL, 0, 3, 1, 0, HAL_PN_TYPE_NONE) == -ENOMEM);
  assert(outstanding == before && !peer.rx_tid_active_bitmask && qref_calls == 0);
  reset(); fail_assign = 0;
  assert(ath12k_dp_rx_peer_tid_setup(&ar, NULL, 0, 3, 1, 0, HAL_PN_TYPE_NONE) == 0);
  assert(peer.rx_tid_active_bitmask == BIT(3) && qref_calls == 1);
  assert(list_count(&dp.reo_cmd_update_rx_queue_list) == 1);
  struct dp_reo_update_rx_queue_elem *live = list_entry(dp.reo_cmd_update_rx_queue_list.next,
   struct dp_reo_update_rx_queue_elem, list);
  assert(live->rx_tid.active && live->rx_tid.qbuf.vaddr == dp_peer.reoq_bufs[3].vaddr);
  /* ADDBA on the active queue, then delete: snapshot the window under dp_lock */
  assert(ath12k_dp_rx_peer_tid_setup(&ar, NULL, 0, 3, 1024, 0, HAL_PN_TYPE_NONE) == 0);
  assert(list_count(&dp.reo_cmd_update_rx_queue_list) == 1 && live->rx_tid.ba_win_sz == 1);
  /* an older retired record of the same peer id and tid must not take the snapshot */
  struct dp_reo_update_rx_queue_elem *stale = harness_alloc(sizeof(*stale));
  stale->peer_id = 7; stale->rx_tid.tid = 3; stale->rx_tid.ba_win_sz = 1;
  list_del(&live->list);
  list_add_tail(&stale->list, &dp.reo_cmd_update_rx_queue_list);
  list_add_tail(&live->list, &dp.reo_cmd_update_rx_queue_list);
  spin_lock_bh(&dp.dp_lock);
  ath12k_wifi7_dp_rx_peer_tid_delete(&ab, &peer, 3);
  spin_unlock_bh(&dp.dp_lock);
  assert(!live->rx_tid.active && live->rx_tid.ba_win_sz == 1024 && stale->rx_tid.ba_win_sz == 1);
  /* a secondary link borrows the queue without a second retirement owner */
  struct ath12k_dp_link_peer second = { .peer_id = 8, .primary_link = false, .dp_peer = &dp_peer };
  hw.dp_primary_link_only = false;
  lookup_peer = &second;
  before = outstanding;
  assert(ath12k_dp_rx_peer_tid_setup(&ar, NULL, 0, 3, 1, 0, HAL_PN_TYPE_NONE) == 0);
  assert(outstanding == before && list_count(&dp.reo_cmd_update_rx_queue_list) == 2);
 } else if (!strcmp(argv[1], "wrap")) {
  /* A full ID space stalls submission, even when the hardware has slots.
   * Untracked updates cannot consume a retirement status. */
  for (int ok = 0; ok < 2; ok++) {
   reset();
   struct ath12k_dp_rx_tid *t = window_queue(64);
   assert(ath12k_wifi7_peer_rx_tid_reo_update(&dp, &wlink, t, 1024, 0, false) == 0);
   memset(dp.reo_cmd_ids, true, sizeof(dp.reo_cmd_ids));
   struct ath12k_dp_rx_tid_rxq q;
   ath12k_dp_init_rx_tid_rxq(&q, t, false);
   reject_mask = ok ? 0 : 1ULL << 12;
   assert(ath12k_wifi7_dp_reo_cache_flush(&ab, &q) == -ENOBUFS && nsent == 1);
   memset(dp.reo_cmd_ids, false, sizeof(dp.reo_cmd_ids));
   dp.reo_cmd_cache_flush_count = ATH12K_DP_RX_REO_DESC_FREE_THRES;
   ath12k_dp_rx_tid_del_func(&dp, &q, HAL_REO_CMD_SUCCESS);
   assert(nsent == 13 && sent[12].num != sent[0].num && (sent[12].flag & F_1K));
   ath12k_wifi7_dp_rx_process_reo_status(&dp);
   assert(nstat_read == nstat && list_count(&dp.reo_cmd_list) == 0);
   assert(unmaps == ok && warnings == !ok);
   assert(sent[0].flag == 0 && nstat == 12 && statq[11].num == sent[12].num);
   if (!ok) harness_free(t->qbuf.vaddr);
  }
 } else if (!strcmp(argv[1], "window")) {
  /* BA update outcome x delete update outcome. The REO model asserts that
   * FLUSH_QUEUE_1K_DESC on the base matches the window it really holds. */
  static const struct { u16 from, to; bool ba_ok, del_ok; } cases[] = {
   { 64, 1024, 0, 1 }, { 64, 1024, 1, 1 }, { 64, 1024, 0, 0 }, { 1024, 1, 0, 1 },
   { 1024, 1, 1, 1 }, { 1024, 256, 0, 1 }, { 64, 257, 0, 1 } };
  for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
   reset();
   struct ath12k_dp_rx_tid *t = window_queue(cases[i].from);
   reject_mask = (cases[i].ba_ok ? 0 : 1ULL << 0) | (cases[i].del_ok ? 0 : 1ULL << 1);
   assert(ath12k_wifi7_peer_rx_tid_reo_update(&dp, &wlink, t, cases[i].to, 0, false) == 0);
   assert(t->ba_win_sz == cases[i].to && hwq.win == (cases[i].ba_ok ? cases[i].to : cases[i].from));
   /* the retirement record as ath12k_dp_mark_tid_as_inactive() leaves it */
   struct ath12k_dp_rx_tid_rxq q;
   ath12k_dp_init_rx_tid_rxq(&q, t, false);
   assert(ath12k_wifi7_dp_rx_tid_delete_handler(&ab, &q) == 0);
   dp.reo_cmd_cache_flush_count = ATH12K_DP_RX_REO_DESC_FREE_THRES; /* flush at once */
   ath12k_wifi7_dp_rx_process_reo_status(&dp); /* delete status queues the flush */
   ath12k_wifi7_dp_rx_process_reo_status(&dp); /* flush status frees it */
   assert(list_count(&dp.reo_cmd_list) == 0 && nstat_read == nstat);
   /* the delete update keeps its VLD fields and rewrites the window */
   assert(sent[1].type == HAL_REO_CMD_UPDATE_RX_QUEUE && sent[1].flag == F_STATUS);
   assert(sent[1].upd0 == (HAL_REO_CMD_UPD0_VLD | HAL_REO_CMD_UPD0_BA_WINDOW_SIZE));
   assert(sent[1].upd1 == HAL_REO_CMD_UPD1_VLD && sent[1].win == cases[i].to);
   if (cases[i].del_ok) {
    assert(nsent == 14 && hwq.win == cases[i].to && unmaps == 1 && unmap_size == 1536);
    assert(!!(sent[13].flag & F_1K) == (cases[i].to > 256));
   } else {
    /* unconfirmed window: no flush, and the descriptor is retained */
    assert(nsent == 2 && unmaps == 0 && warnings == 1);
    harness_free(t->qbuf.vaddr);
   }
  }
  /* NON_QOS maps a 128 B queue: the HAL update encoder raises any window to
   * a 256 B layout, so the delete update must leave the window untouched. */
  for (u16 w = 0; w <= 1; w++) {
   reset();
   struct ath12k_dp_rx_tid_rxq q = queue(HAL_DESC_REO_NON_QOS_TID, 128, w);
   q.qbuf.vaddr = harness_alloc(1);
   assert(ath12k_wifi7_dp_rx_tid_delete_handler(&ab, &q) == 0);
   assert(nsent == 1 && sent[0].type == HAL_REO_CMD_UPDATE_RX_QUEUE && sent[0].flag == F_STATUS);
   assert(sent[0].upd0 == HAL_REO_CMD_UPD0_VLD && sent[0].upd1 == HAL_REO_CMD_UPD1_VLD);
   assert(!(sent[0].upd0 & HAL_REO_CMD_UPD0_BA_WINDOW_SIZE) && sent[0].win == 0);
   dp.reo_cmd_cache_flush_count = ATH12K_DP_RX_REO_DESC_FREE_THRES;
   ath12k_wifi7_dp_rx_process_reo_status(&dp);
   ath12k_wifi7_dp_rx_process_reo_status(&dp);
   assert(nsent == 2 && sent[1].flag == (F_STATUS | F_FWD) && sent[1].lo == lower_32_bits(BASE));
   assert(list_count(&dp.reo_cmd_list) == 0 && unmaps == 1 && unmap_size == 128);
  }
 } else {
  return 2;
 }
 return 0;
}
