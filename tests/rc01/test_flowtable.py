"""Check the PPE FDB worker guards bridge-private access on upper changes."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
KERNEL = os.environ.get("RC01_KERNEL_SOURCE")
PPE = "drivers/net/ethernet/qualcomm/ppe/ppe_flowtable.c"


def function(source, name):
    pattern = (r"(?m)^(?:(?:static|inline)\s+)*(?:[\w]+(?:\s+|\s*\*\s*))+"
               + re.escape(name) + r"\s*\([^;]*?\)\s*\{")
    match = re.search(pattern, source)
    if not match:
        raise AssertionError(f"missing function {name}")
    start = match.end() - 1
    # Ignore braces inside comments and strings, retaining source offsets.
    masked = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
                    lambda item: " " * len(item[0]), source, flags=re.S)
    depth = 1
    end = start + 1
    while depth:
        if masked[end] == "{":
            depth += 1
        elif masked[end] == "}":
            depth -= 1
        end += 1
    return source[match.start():end] + "\n"


def ppe_source(path, source=PPE):
    if KERNEL:
        return (Path(KERNEL) / source).read_text()
    # Replay the ordered patches creating and modifying this PPE file
    # without requiring a downloaded kernel for ordinary offline tests.
    for patch in sorted((ROOT / "target/linux/qualcommbe/patches-6.18").glob("*.patch")):
        selected = []
        for part in re.split(r"(?m)(?=^--- (?:a/|/dev/null))", patch.read_text()):
            if re.search(r"^\+\+\+ b/" + re.escape(source) + r"(?:\s|$)", part, re.M):
                selected.append(part)
        if selected:
            subprocess.run(["patch", "-s", "--batch", "--fuzz=0", "-p1"],
                           input="".join(selected), text=True, cwd=path,
                           capture_output=True, check=True)
    return (path / source).read_text()


class CompiledBridgeCode(unittest.TestCase):
    def run_c(self, source):
        compiler = shutil.which("cc")
        self.assertIsNotNone(compiler, "bridge failure-path regressions require host cc")
        with tempfile.TemporaryDirectory(prefix="rc01-bridge-c-") as temporary:
            path = Path(temporary)
            (path / "test.c").write_text(source)
            result = subprocess.run([compiler, "-std=c11", "-Wall", "-Wextra", "-Werror",
                                     "-Wno-unused-parameter", "-Wno-unused-function",
                                     str(path / "test.c"), "-o", str(path / "test")],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(path / "test")], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_fdb_worker_rejects_non_bridge_upper_before_vlan_access(self):
        with tempfile.TemporaryDirectory(prefix="rc01-ppe-source-") as temporary:
            source = ppe_source(Path(temporary))
        code = r'''
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef uint16_t u16;
#define container_of(ptr,type,member) ((type *)((char *)(ptr)-offsetof(type,member)))
#define PPE_FLOW_FWD_TYPE_BRIDGE 1
struct net_device { struct net_device *master; bool bridge, vlan; };
struct work_struct { int pending; };
struct list_head { bool empty; };
struct ppe_ft_flow {
    struct list_head zombie_node;
    struct { int fwd_type; } entry;
    struct net_device *path_dev[2];
    int vlan, invalidated;
    struct { struct { int ingress_cvid; struct { unsigned char src[6], dst[6]; } eth; } data; } rule;
};
struct variant { int num_flow_entries; };
struct ppe_device { struct variant *variant; };
struct ppe_flowtable {
    struct ppe_device *ppe_dev;
    struct ppe_ft_flow **flow_owners;
    struct { int cvid; } vlans[4];
    int lock;
    struct work_struct fdb_work;
};
static struct net_device *src_port, *dst_port;
static int rtnl, flow_lock, rcu;
static bool list_empty(const struct list_head *head) { return head->empty; }
static void rtnl_lock(void) { assert(!rtnl && !flow_lock); rtnl=1; }
static void rtnl_unlock(void) { assert(rtnl && !flow_lock); rtnl=0; }
static void mutex_lock(int *lock) { assert(!flow_lock); flow_lock=1; *lock=1; }
static void mutex_unlock(int *lock) { assert(flow_lock); flow_lock=0; *lock=0; }
static void rcu_read_lock(void) { assert(rtnl && flow_lock && !rcu); rcu=1; }
static void rcu_read_unlock(void) { assert(rcu); rcu=0; }
static struct net_device *netdev_master_upper_dev_get_rcu(struct net_device *dev) { return dev->master; }
static bool netif_is_bridge_master(struct net_device *dev) { return dev->bridge; }
static bool br_vlan_enabled(struct net_device *dev) { assert(dev->bridge); return dev->vlan; }
static struct net_device *br_fdb_find_port(struct net_device *master, const unsigned char *mac, u16 vid) {
    assert(master->bridge && rcu && rtnl && flow_lock); assert(vid == 0);
    return mac[0] == 1 ? src_port : dst_port;
}
static void ppe_ft_invalidate_locked(struct ppe_flowtable *ft, struct ppe_ft_flow *flow) {
    assert(flow_lock && !rcu); flow->invalidated++;
    /* Real invalidation may delete and release this owner immediately. */
    for (int i=0; i<ft->ppe_dev->variant->num_flow_entries; i++)
        if (ft->flow_owners[i] == flow) ft->flow_owners[i]=NULL;
}
'''
        code += function(source, "ppe_ft_fdb_work")
        code += r'''
int main(void) {
    struct net_device bridge={.bridge=true}, input={.master=&bridge}, output={.master=&bridge}, other={0};
    struct variant variant={.num_flow_entries=1};
    struct ppe_device ppe={.variant=&variant};
    struct ppe_ft_flow *owners[1]={0};
    struct ppe_flowtable ft={.ppe_dev=&ppe, .flow_owners=owners};
    struct ppe_ft_flow learned={.zombie_node={true}, .entry={PPE_FLOW_FWD_TYPE_BRIDGE}, .path_dev={&input,&output}, .vlan=-1};
    learned.rule.data.eth.src[0]=1; learned.rule.data.eth.dst[0]=2;
    src_port=&input; dst_port=&output;
    owners[0]=&learned;
    ppe_ft_fdb_work(&ft.fdb_work);
    assert(!learned.invalidated && owners[0]==&learned);
    /* Both ports now share a non-bridge upper with no bridge-private state. */
    input.master=&other; output.master=&other;
    ppe_ft_fdb_work(&ft.fdb_work);
    assert(learned.invalidated==1 && !owners[0]);
    assert(!rtnl && !flow_lock && !rcu);
    return 0;
}
'''
        self.run_c(code)
