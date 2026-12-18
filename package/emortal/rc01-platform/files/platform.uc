// SPDX-License-Identifier: GPL-2.0-only
// Read-only status, with an alternate filesystem root for offline fixtures.
// Do not read bootloader contents, proxy profiles, command lines or logs.
import { readfile, glob, realpath, stat, statvfs, open, lsdir } from 'fs';

function text(path) {
	let value = readfile(path);
	return value == null ? null : trim(value);
}

function number(value) {
	return type(value) == 'string' && match(value, /^(0[xX][0-9a-fA-F]+|0|[1-9][0-9]*)$/)
		? int(value, 0) : null;
}

function numeric(path) {
	return number(text(path));
}

function ppe_counts(value) {
	let fields = value == null ? [] : split(value, /\s+/);
	if (length(fields) == 1 && number(fields[0]) != null)
		return { total: number(fields[0]) };
	if (length(fields) != 3 || number(fields[0]) == null || number(fields[1]) == null)
		return null;
	let usage = split(fields[2], '/');
	let total = number(usage[0]);
	if (total == null || length(usage) > 2) return null;
	let result = { ipv4: number(fields[0]), ipv6: number(fields[1]), total };
	if (length(usage) == 2) {
		let capacity = number(usage[1]);
		if (capacity == null || capacity == 0 || total > capacity) return null;
		result.capacity = capacity;
	}
	return result;
}

// Monotonic seconds since boot, used for sample ages. Wall-clock time can
// step (NTP) and therefore never decides freshness.
function uptime(root) {
	let fields = split(text(root + '/proc/uptime') || '', /\s+/);
	return match(fields[0] || '', /^[0-9]+(\.[0-9]+)?$/) ? +fields[0] : null;
}

// Read at most `limit` bytes. Distinguishes absent sources from sources that
// exist but cannot be read, and flags output longer than the bound.
function bounded(path, limit) {
	if (stat(path) == null)
		return { status: 'missing' };
	let handle = open(path, 'r');
	if (!handle)
		return { status: 'unreadable' };
	let data = handle.read(limit + 1);
	handle.close();
	if (data == null)
		return { status: 'unreadable' };
	if (length(data) > limit)
		return { status: 'truncated', data: substr(data, 0, limit) };
	return { status: 'ok', data };
}

// Kernel counters are kept as decimal strings: 64-bit values exceed the
// exact integer range of JSON consumers, and conversion must not round.
const COUNTER = /^-?(0|[1-9][0-9]*)$/;

// Parse "group key:value key:value group key:value" lines. A bare word opens
// a group; values must be decimal counters, ratios or simple identifiers.
function token_groups(line) {
	let groups = [], current = null;
	for (let token in split(trim(line), /\s+/)) {
		let pair = match(token, /^([a-z0-9_]+):(.+)$/);
		if (pair) {
			if (current == null || exists(current.values, pair[1])) return null;
			let value = pair[2];
			if (!match(value, COUNTER) && !match(value, /^[0-9]+\/[0-9]+$/) && !match(value, /^[a-z][a-z0-9_]*$/))
				return null;
			current.values[pair[1]] = value;
		}
		else if (match(token, /^[a-z][a-z0-9_]*$/)) {
			current = { name: token, values: {} };
			push(groups, current);
		}
		else return null;
	}
	return length(groups) ? groups : null;
}

// Every value must be a counter, except the named identifier or ratio keys.
function counters_only(values, identifiers, ratios) {
	for (let key, value in values) {
		if (index(identifiers || [], key) >= 0 ? !match(value, /^[a-z][a-z0-9_]*$/) :
			index(ratios || [], key) >= 0 ? !match(value, /^[0-9]+\/[0-9]+$/) : !match(value, COUNTER))
			return false;
	}
	return true;
}

function source_record(source, read) {
	return { source, status: read.status };
}

function ppe_resources(path) {
	let read = bounded(path, 8192), result = source_record('debugfs:ppe/resource_stats', read);
	if (read.status != 'ok') return result;
	let failures = {}, groups = {}, ignored = 0;
	for (let line in split(read.data, '\n')) {
		if (!length(trim(line))) continue;
		let parsed = token_groups(line);
		if (parsed == null) { result.status = 'malformed'; return result; }
		for (let group in parsed) {
			if (!counters_only(group.values, group.name == 'failure' ? [ 'stage' ] : [], group.name == 'flow' ? [ 'active' ] : [])) {
				result.status = 'malformed';
				return result;
			}
			if (group.name == 'failure') {
				let stage = group.values.stage;
				if (stage == null || exists(failures, stage)) { result.status = 'malformed'; return result; }
				delete group.values.stage;
				failures[stage] = group.values;
			}
			// Slot budget lines (0684): a "flow" group without the first line's
			// "active" ratio, and "quarantine". Older kernels omit both; they are
			// then reported as null (unavailable), never as zero.
			else if (group.name == 'flow' && !exists(group.values, 'active') && !exists(groups, 'slots'))
				groups.slots = group.values;
			else if (index([ 'host', 'flow', 'nexthop', 'quarantine' ], group.name) >= 0 && !exists(groups, group.name))
				groups[group.name] = group.values;
			else
				ignored++;
		}
	}
	if (!length(groups)) { result.status = 'malformed'; return result; }
	for (let name, keys in { slots: [ 'ipv4_directions', 'ipv6_directions', 'active_slots', 'capacity' ],
			quarantine: [ 'rules', 'slots_budget' ] })
		if (groups[name] != null && length(filter(keys, k => !exists(groups[name], k)))) {
			result.status = 'malformed';
			return result;
		}
	let flow = groups.flow;
	if (flow?.active != null) {
		let pair = split(flow.active, '/');
		if (length(pair) != 2) { result.status = 'malformed'; return result; }
		flow.ipv4_active = pair[0];
		flow.ipv6_active = pair[1];
		delete flow.active;
	}
	return { ...result, host: groups.host, flow, slots: groups.slots, quarantine: groups.quarantine,
		nexthop: groups.nexthop, failures, ignored_groups: ignored };
}

function ppe_direct_switch(path) {
	let read = bounded(path, 8192), result = source_record('debugfs:ppe/direct_switch', read);
	if (read.status != 'ok') return result;
	let nodes = [];
	for (let line in split(read.data, '\n')) {
		if (!length(trim(line))) continue;
		let unregistered = match(line, /^node:([0-9]+) unregistered$/);
		if (unregistered) { push(nodes, { node: int(unregistered[1]), registered: false }); continue; }
		let parsed = token_groups('node ' + line);
		let values = length(parsed) == 1 ? parsed[0].values : null;
		// 0688 appends two indented counter lines to each registered node.
		if (match(line, /^\s+(ring_stats|down_pending):/)) {
			let prev = nodes[length(nodes) - 1];
			if (!prev?.registered || values == null || !counters_only(values) ||
				(exists(values, 'ring_stats') && !match(values.ring_stats, /^[01]$/))) {
				result.status = 'malformed';
				return result;
			}
			for (let key, value in values) {
				if (index([ 'node', 'running', 'faulted' ], key) >= 0 || exists(prev.counters, key) ||
					substr(value, 0, 1) == '-') {
					result.status = 'malformed';
					return result;
				}
				prev.counters[key] = value;
			}
			continue;
		}
		if (values == null || !counters_only(values) || !match(values.node || '', /^[0-9]+$/) ||
			!match(values.running || '', /^[01]$/) || !match(values.faulted || '', /^[01]$/)) {
			result.status = 'malformed';
			return result;
		}
		let node = { node: int(values.node), registered: true,
			running: values.running == '1', faulted: values.faulted == '1', counters: {} };
		for (let key, value in values)
			if (index([ 'node', 'running', 'faulted' ], key) < 0) node.counters[key] = value;
		push(nodes, node);
	}
	if (!length(nodes)) result.status = 'malformed';
	else result.nodes = nodes;
	return result;
}

function ppe_state(root, now) {
	let base = root + '/sys/kernel/debug/ppe';
	let present = stat(root + '/sys/module/qcom_ppe') != null;
	let debugfs = length(lsdir(root + '/sys/kernel/debug') || []) > 0;
	let flows = bounded(base + '/active_flows', 256);
	let counts = flows.status == 'ok' ? ppe_counts(trim(flows.data)) : null;
	// ppe/flows and ppe/reason_counters are never opened: their single_open
	// producers scan complete hardware tables before any read limit applies.
	return {
		present,
		debugfs_accessible: debugfs,
		sampled_at: now,
		active_flows: counts,
		active_flows_source: { source: 'debugfs:ppe/active_flows',
			status: flows.status != 'ok' ? flows.status : counts == null ? 'malformed' : 'ok' },
		resources: ppe_resources(base + '/resource_stats'),
		direct_switch: ppe_direct_switch(base + '/direct_switch')
	};
}

// Fan readings follow the guard's own validity rules: a valid NSS sensor
// between 1 and 130 C, PWM at or above the 77 floor, nonzero tachometer and
// a zero fault flag when exported. Anything else is reported, never "ok".
const FAN_MIN_PWM = 77;

function fan_health(fan) {
	if (fan.rpm == null || fan.pwm == null) return 'unreadable';
	if (fan.fault_available && fan.fault == null) return 'unreadable';
	if (fan.fault_available && fan.fault != 0) return 'fault';
	if (fan.rpm == 0) return 'stopped';
	if (fan.pwm < FAN_MIN_PWM || fan.pwm > 255) return 'pwm-out-of-range';
	return fan.fault_available ? 'ok' : 'ok-no-fault-flag';
}

function nss_temperature(temperatures) {
	let sensors = filter(temperatures, s => index([ 'nss-top-thermal', 'nss_top_thermal' ], s.name) >= 0);
	if (length(sensors) != 1) return { status: length(sensors) ? 'ambiguous' : 'missing', celsius: null };
	let value = sensors[0].celsius;
	return { status: value == null ? 'invalid' : value < 1 || value > 130 ? 'out-of-range' : 'ok', celsius: value };
}

// A short trend kept in the rpcd plugin cache. It samples only while the
// status call is polled, at most once per interval, keeps a bounded window
// and marks gaps instead of drawing through missing time.
const FAN_TREND_INTERVAL = 10;
const FAN_TREND_SAMPLES = 90;

function fan_trend(cache, now, sample) {
	let trend = cache?.fan_trend;
	if (trend == null || now == null || (length(trend) && now < trend[-1].t))
		trend = [];
	if (now != null && (!length(trend) || now - trend[-1].t >= FAN_TREND_INTERVAL))
		push(trend, { t: now, ...sample });
	let horizon = FAN_TREND_INTERVAL * FAN_TREND_SAMPLES;
	trend = filter(trend, x => now - x.t < horizon);
	if (length(trend) > FAN_TREND_SAMPLES)
		trend = slice(trend, length(trend) - FAN_TREND_SAMPLES);
	if (cache != null && now != null) cache.fan_trend = trend;
	let samples = [], previous = null;
	for (let x in trend) {
		push(samples, { ...x, age: now - x.t, gap_before: previous != null && x.t - previous > 2 * FAN_TREND_INTERVAL });
		previous = x.t;
	}
	return { interval: FAN_TREND_INTERVAL, capacity: FAN_TREND_SAMPLES, window: horizon,
		source: 'rpcd status polling', samples };
}

// The fan guard's own decision record, written only by rc01-fan-guard after
// its protection step. It is lossy: a record is current only for the single
// running guard instance (same boot, PID and process start time) and while
// recent. Anything else is an older record or unknown, never a healthy guess.
const GUARD_STATE = '/var/run/rc01-fan-guard.json';
const GUARD_FRESH = 10;
const GUARD_PHASES = [ 'starting', 'monitoring', 'exited' ];
const GUARD_EVENTS = [ 'startup', 'sample', 'controller-unavailable-or-ambiguous', 'pwm-write-failed', 'signal-stop', 'loop-ended' ];
const GUARD_FAILURES = [ 'sensor-missing', 'sensor-invalid', 'rpm-invalid', 'pwm-invalid', 'pwm-out-of-range', 'fault', 'rpm-zero' ];

function guard_record(read) {
	if (read.status != 'ok') return null;
	let r;
	try { r = json(read.data); } catch (error) { return null; }
	let count = v => type(v) == 'int' && v >= 0;
	let seconds = v => (type(v) == 'int' || type(v) == 'double') && v >= 0;
	let latch = split(type(r?.latch_reason) == 'string' ? r.latch_reason : '', ':');
	let latch_ok = r?.latch_reason === null ? r?.latched === false : r?.latched === true &&
		(r.latch_reason == 'over-temperature' || length(latch) == 2 &&
		 index([ 'startup', 'consecutive-failures' ], latch[0]) >= 0 && index(GUARD_FAILURES, latch[1]) >= 0);
	if (type(r) != 'object' || r.schema !== 1 || type(r.boot_id) != 'string' || !match(r.boot_id, /^[0-9a-f-]+$/) ||
	    !count(r.pid) || r.pid == 0 || !count(r.start_ticks) || !seconds(r.updated_uptime) ||
	    !(r.sampled_uptime === null || seconds(r.sampled_uptime) && r.sampled_uptime <= r.updated_uptime) ||
	    index(GUARD_PHASES, r.phase) < 0 || index(GUARD_EVENTS, r.event) < 0 ||
	    index([ 'not-sampled', 'ok', ...GUARD_FAILURES ], r.sample_reason) < 0 || !count(r.failures) || !latch_ok)
		return null;
	return r;
}

function start_ticks(root, pid) {
	let stat = text(root + '/proc/' + pid + '/stat');
	let at = stat == null ? -1 : rindex(stat, ') ');
	return at < 0 ? null : number(split(substr(stat, at + 2), ' ')[19]);
}

function guard_unknown(detail) {
	return { status: 'unknown', detail, age: null, sample_age: null, phase: null, event: null,
		sample_reason: null, failures: null, latched: null, latch_reason: null };
}

function fan_protection(root, now, guard, read) {
	let r = guard_record(read), status = 'current', detail = null;
	if (r == null)
		return guard_unknown(read.status == 'ok' ? 'malformed' : read.status);
	let boot = text(root + '/proc/sys/kernel/random/boot_id');
	let ticks = length(guard) == 1 && guard[0].pid == r.pid ? start_ticks(root, r.pid) : null;
	if (boot == null) status = 'unknown', detail = 'identity-unavailable';
	else if (boot != r.boot_id) status = 'stale', detail = 'previous-boot';
	else if (r.phase == 'exited') status = 'exited';
	else if (!length(guard)) status = 'stale', detail = 'no-guard-process';
	else if (length(guard) > 1) status = 'stale', detail = 'multiple-guard-processes';
	else if (guard[0].pid != r.pid || ticks != null && ticks != r.start_ticks) status = 'stale', detail = 'other-instance';
	else if (ticks == null) status = 'unknown', detail = 'identity-unavailable';
	else if (now == null || now < r.updated_uptime) status = 'stale', detail = 'age-unknown';
	else if (now - r.updated_uptime > GUARD_FRESH) status = 'stale', detail = 'expired';
	if (status == 'unknown')
		return guard_unknown(detail);
	// Uptime restarts at boot, so ages are only computed within this boot.
	let since = t => t == null || now == null || detail == 'previous-boot' || now < t ? null : now - t;
	return { status, detail, age: since(r.updated_uptime), sample_age: since(r.sampled_uptime),
		phase: r.phase, event: r.event, sample_reason: r.sample_reason, failures: r.failures,
		latched: r.latched, latch_reason: r.latch_reason };
}

function enabled(value) {
	return value == '1' || value == 'true' || value == 'yes' || value == 'on';
}

// SFP cage state as the kernel sfp driver sees it. The net device existing
// says nothing about a module: presence is the driver's moddef0 bit from its
// debugfs state file. RC01 wires no MOD_DEF0 GPIO, so the kernel infers
// presence from an I2C read of the module EEPROM; repeated read failures also
// clear it, so "not detected" cannot prove the cage is physically empty.
// No EEPROM, identity or DDM data is read here.
const SFP_DRIVER_ENTRIES = [ 'bind', 'unbind', 'uevent', 'module', 'new_id', 'remove_id' ];

function sfp_presence(root) {
	let cages = filter(lsdir(root + '/sys/bus/platform/drivers/sfp') || [], n => index(SFP_DRIVER_ENTRIES, n) < 0);
	let result = { source: 'debugfs:<cage>/state', method: 'i2c-inferred', cage: null, detected: null, module_state: null };
	if (length(cages) != 1) {
		result.status = length(cages) ? 'ambiguous' : 'driver-missing';
		return result;
	}
	result.cage = cages[0];
	result.source = 'debugfs:' + cages[0] + '/state';
	let read = bounded(root + '/sys/kernel/debug/' + cages[0] + '/state', 4096);
	result.status = read.status;
	if (read.status != 'ok') return result;
	let moddef0 = match(read.data, /(^|\n)moddef0: ([01])\n/);
	let module_state = match(read.data, /^Module state: ([a-z]+)\n/);
	// The pinned producer ends with rs1. Require its final complete line so
	// a short read after moddef0 cannot masquerade as a valid state record.
	if (!moddef0 || !module_state || !match(read.data, /\nrs1: [01]\n$/)) {
		result.status = 'malformed';
		return result;
	}
	result.detected = moddef0[2] == '1';
	result.module_state = module_state[1];
	return result;
}

function sfp_state(root, uci, now, port, processes) {
	let presence = sfp_presence(root);
	let carrier = port.present ? (port.carrier == 0 || port.carrier == 1 ? port.carrier : null) : null;
	let status;
	if (!port.present) status = 'interface-missing';
	else if (presence.status != 'ok') status = 'unknown';
	else if (carrier == 1) status = 'link';
	else if (!presence.detected) status = 'not-detected';
	else status = carrier == null ? 'detected-link-unknown' : 'detected-no-link';
	let controller = filter(processes, p => p.name == 'rc01-sfp-led');
	return { interface: port.name, interface_present: port.present, sampled_at: now, status,
		carrier, carrier_status: !port.present ? 'interface-missing' : carrier == null ? 'unreadable' : 'ok',
		operstate: port.state, presence,
		led: { presence_mode: enabled(uci?.get('system', 'led_sfp', 'rc01_presence')),
			controller: length(controller) == 1 ? 'running' : length(controller) ? 'multiple' : 'absent' } };
}

function executable(path) {
	let file = stat(path);
	return file?.type == 'file' && (file.mode & 73) != 0;
}

// One enumeration per collect: callers reuse these records, nothing is cached across calls.
function mtd_records(root) {
	let records = [];
	for (let path in glob(root + '/sys/class/mtd/mtd[0-9]*') || []) {
		if (!match(split(path, '/')[-1], /^mtd[0-9]+$/)) continue;
		push(records, { name: lc(text(path + '/name') || ''), info: {
			device: '/dev/' + split(path, '/')[-1],
			offset: numeric(path + '/offset'),
			size: numeric(path + '/size'), erase_size: numeric(path + '/erasesize'),
			page_size: numeric(path + '/writesize'),
			bad_blocks: numeric(path + '/bad_blocks'),
			uncorrectable_ecc: numeric(path + '/ecc_failures')
		} });
	}
	return records;
}

function partition(records, wanted) {
	let found = filter(records, record => record.name == wanted);
	return length(found) == 1 ? found[0].info : null;
}

// fw_env.c get_config() uses %lli for offset and %lx for the remaining
// numeric fields, with or without a 0x prefix. Require complete 64-bit
// fields so oversized input cannot wrap to the expected geometry.
function environment_hex(value) {
	return type(value) == 'string' && match(value, /^(0[xX])?[0-9a-fA-F]{1,16}$/)
		? int(value, 16) : null;
}

function environment_map(root, env, contract) {
	let entries = [];
	for (let line in split(readfile(root + '/etc/fw_env.config') || '', '\n')) {
		line = trim(split(line, '#')[0]);
		if (length(line)) push(entries, split(line, /\s+/));
	}
	let fields = length(entries) == 1 ? entries[0] : [];
	return env != null && contract != null && length(fields) == 5 && fields[0] == env.device &&
		match(fields[1], /^(0[xX]0+|0)$/) != null && environment_hex(fields[2]) == contract.environment?.bytes &&
		environment_hex(fields[3]) == contract.environment?.erase_bytes && environment_hex(fields[4]) == contract.environment?.range_blocks;
}

function layout_contract(root) {
	try {
		let value = json(readfile(root + '/usr/share/rc01/layout.json') || 'null');
		return value?.schema == 1 && value?.layout_id == 'rc01-identity-preserved-r1' ? value : null;
	} catch (error) { return null; }
}

function layout_matches(records, contract) {
	if (type(contract?.partitions) != 'object' || length(keys(contract.partitions)) != 26) return false;
	if (length(records) != 26) return false;
	for (let key, wanted in contract.partitions) {
		let actual = partition(records, lc(wanted.name));
		if (actual == null || actual.offset !== wanted.offset || actual.size !== wanted.bytes ||
			actual.erase_size !== contract.nand?.erase_bytes || actual.page_size !== contract.nand?.page_bytes) return false;
	}
	return true;
}

const SHELL_SERVICES = [ 'rc01-fan-guard', 'rc01-sfp-led', 'rc01-netled' ];

function scan_processes(root) {
	let processes = [];
	for (let path in glob(root + '/proc/[0-9]*/comm') || []) {
		let name = text(path);
		if (index([ 'mihomo', 'daed', 'dae', 'honk-core', 'tailscaled', ...SHELL_SERVICES ], name) < 0) continue;
		let status = readfile(replace(path, /comm$/, 'status')) || '';
		let rss = match(status, /(^|\n)VmRSS:\s+(\d+) kB/), ppid = match(status, /(^|\n)PPid:\s+(\d+)/);
		push(processes, { name, pid: int(split(path, '/')[-2]), ppid: ppid ? int(ppid[2]) : null, rss_kib: rss ? int(rss[2]) : null });
	}
	// The shell services fork short-lived subshells that keep their name;
	// these are not separate instances.
	for (let service in SHELL_SERVICES) {
		let pids = map(filter(processes, p => p.name == service), p => p.pid);
		processes = filter(processes, p => p.name != service || index(pids, p.ppid) < 0);
	}
	return processes;
}

// Egress connectivity LED service report. The service rewrites its state
// file every round; a report is only passed on while the configuration is
// enabled, the writing process is the one running now and the report has
// not outlived its own validity bound (interval plus worst-case round time).
// Otherwise the status says why and no previous result is shown.
const NETLED_STATE = '/var/run/rc01-netled/state.json';
const NETLED_OVERALL = [ 'up', 'degraded', 'down', 'unknown' ];

function netled_report(data) {
	let report;
	try { report = json(data); } catch (error) { return null; }
	if (type(report) != 'object' || report.schema !== 1 || index(NETLED_OVERALL, report.overall) < 0 ||
		type(report.pid) != 'int' || type(report.valid_until) != 'int' || type(report.updated_at) != 'int' ||
		type(report.families?.ipv4) != 'object' || type(report.families?.ipv6) != 'object' || type(report.leds) != 'object')
		return null;
	return report;
}

function netled_state(root, read, uci, now, processes) {
	let configured = enabled(uci?.get('rc01_netled', 'main', 'enabled'));
	let pids = map(filter(processes, p => p.name == 'rc01-netled'), p => p.pid);
	let result = { source: NETLED_STATE, sampled_at: now, configured_enabled: configured,
		installed: executable(root + '/usr/libexec/rc01-netled'),
		controller: length(pids) == 1 ? 'running' : length(pids) ? 'multiple' : 'absent', age: null, report: null };
	if (!result.installed) {
		result.status = 'not-installed';
		return result;
	}
	let report = read.status == 'ok' ? netled_report(read.data) : null;
	if (!configured)
		result.status = 'disabled';
	else if (!length(pids))
		result.status = 'not-running';
	else if (read.status == 'missing')
		result.status = 'starting';
	else if (report == null)
		result.status = read.status == 'ok' ? 'malformed' : read.status;
	else if (index(pids, report.pid) < 0)
		result.status = 'not-running';
	else if (now == null || now < report.updated_at || now > report.valid_until)
		result.status = 'stale';
	else
		result.status = 'ok';
	if (report != null && now != null && now >= report.updated_at) result.age = now - report.updated_at;
	if (result.status == 'ok') result.report = report;
	return result;
}

export function connectivity(uci) {
	let read = bounded(NETLED_STATE, 8192);
	return netled_state('', read, uci, uptime(''), scan_processes(''));
}

export function collect(root, uci, cache) {
	root = root || '';
	let read = (c, s, k) => uci?.get(c, s, k);
	let board = text(root + '/tmp/sysinfo/board_name');
	let temperatures = [], fans = [], ports = [], processes;
	for (let path in glob(root + '/sys/class/thermal/thermal_zone*') || []) {
		let milli = numeric(path + '/temp');
		push(temperatures, { name: text(path + '/type'),
			celsius: milli == null || milli > 150000 ? null : milli / 1000.0 });
	}
	for (let path in glob(root + '/sys/class/hwmon/hwmon*') || []) {
		if (text(path + '/name') != 'emc2305') continue;
		if (!match(realpath(path + '/device') || '', /\/[0-9]+-002f$/)) continue;
		push(fans, { hwmon: split(path, '/')[-1], rpm: numeric(path + '/fan1_input'),
			pwm: numeric(path + '/pwm1'), fault: numeric(path + '/fan1_fault'),
			fault_available: stat(path + '/fan1_fault') != null });
	}
	for (let name in [ 'lan1', 'lan2', 'lan3', 'lan4', 'sfp', 'wan' ]) {
		let path = root + '/sys/class/net/' + name;
		push(ports, { name, present: stat(path) != null,
			state: text(path + '/operstate'), carrier: numeric(path + '/carrier'),
			speed_mbps: numeric(path + '/speed'), duplex: text(path + '/duplex') });
	}
	processes = scan_processes(root);
	let defaults = [];
	uci?.foreach('firewall', 'defaults', s => {
		push(defaults, { available: true, software: enabled(s.flow_offloading), hardware: enabled(s.flow_offloading_hw) });
	});
	let firewall = length(defaults) == 1 ? defaults[0] : { available: false, software: null, hardware: null };
	let mtd = mtd_records(root);
	let rootfs = partition(mtd, 'rootfs');
	let env = partition(mtd, '0:appsblenv');
	let license = partition(mtd, '0:license');
	let bdata = partition(mtd, 'bdata');
	let contract = layout_contract(root);
	let ubi = root + '/sys/class/ubi/ubi0';
	let overlay = statvfs(root + '/overlay');
	for (let fan in fans) fan.health = fan_health(fan);
	let nss = nss_temperature(temperatures);
	let fan = length(fans) == 1 ? fans[0] : null;
	let guard = filter(processes, p => p.name == 'rc01-fan-guard');
	// A daemon may publish a new sample during collection. Read both
	// records before taking the shared clock used to evaluate their ages.
	let guard_read = bounded(root + GUARD_STATE, 4096);
	let netled_read = bounded(root + NETLED_STATE, 8192);
	let now = uptime(root);
	let fan_state = {
		controller: length(fans) == 1 ? 'found' : length(fans) ? 'ambiguous' : 'missing',
		temperature: nss,
		// Process presence only: it does not show that protection is working.
		guard_process: length(guard) == 1 ? 'running' : length(guard) ? 'multiple' : 'absent',
		trend: fan_trend(cache, now, { celsius: nss.celsius, rpm: fan?.rpm, pwm: fan?.pwm, health: fan?.health }),
		protection: fan_protection(root, now, guard, guard_read)
	};
	return {
		schema: 1, board, supported: board == 'xiaomi,be10000',
		kernel: text(root + '/proc/sys/kernel/osrelease'),
		sampled_at: { uptime: now, unix: time() },
		physical_acceptance: false,
		temperatures, fans, fan: fan_state, ports, processes,
		storage: { rootfs, environment: env, license, bdata,
			layout_id: contract?.layout_id, layout_matches: layout_matches(mtd, contract),
			bad_block_reserve: contract?.nand?.bad_block_reserve_pebs,
			environment_map_valid: environment_map(root, env, contract),
			environment_crc_checked: false,
			ubi_root_matches: rootfs != null && '/dev/mtd' + numeric(ubi + '/mtd_num') == rootfs.device,
			volumes: map([ 0, 1, 2 ], id => text(root + '/sys/class/ubi/ubi0_' + id + '/name')),
			overlay_available_bytes: overlay ? overlay.bavail * overlay.frsize : null },
		ppe: ppe_state(root, now),
		sfp: sfp_state(root, uci, now, filter(ports, p => p.name == 'sfp')[0], processes),
		connectivity: netled_state(root, netled_read, uci, now, processes),
		proxy: { nikki_installed: executable(root + '/usr/libexec/mihomo'),
			nikki_enabled: enabled(read('nikki', 'config', 'enabled')),
			daed_enabled: enabled(read('daed', 'config', 'enabled')),
			dae_enabled: enabled(read('dae', 'config', 'enabled')),
			honk_installed: executable(root + '/usr/bin/honk-core'),
			honk_enabled: enabled(read('honk', 'config', 'enabled')),
			offload: firewall }
	};
}

export function assess(state, target) {
	let checks = [];
	function check(code, level, message) { push(checks, { code, level, message }); }
	check('board', state.supported ? 'ok' : 'error', 'Requires Xiaomi RC01 / BE10000');
	let storage = state.storage;
	check('layout', storage.layout_matches === true ? 'ok' : 'error', 'Requires the identity-preserved NAND layout');
	let identities = [ storage.license, storage.bdata ];
	check('identity-storage', !length(filter(identities, part => part == null || part.bad_blocks !== 0 ||
		part.uncorrectable_ecc !== 0)) ? 'ok' : 'error', 'Identity partitions require readable ECC and no bad blocks');
	let bad = storage.rootfs?.bad_blocks;
	check('nand-reserve', bad == null || storage.bad_block_reserve == null || bad > storage.bad_block_reserve ? 'error' : 'ok',
		'Rootfs bad blocks must fit the reserved capacity');
	check('environment-map', storage.environment_map_valid ? 'ok' : 'error', 'Requires the 64 KiB environment map; CRC is checked separately during upgrade');
	check('ubi', storage.ubi_root_matches && join(' ', storage.volumes) == 'kernel rootfs rootfs_data' ? 'ok' : 'error',
		'Requires kernel/rootfs/rootfs_data at UBI0 IDs 0/1/2');
	let ecc = storage.rootfs?.uncorrectable_ecc;
	check('nand-ecc', ecc === 0 ? 'ok' : 'error', 'NAND uncorrectable ECC counter must be readable and zero');
	let fan = length(state.fans) == 1 ? state.fans[0] : null;
	check('fan', fan != null && fan.rpm > 0 && fan.pwm != null && fan.pwm >= 77 && fan.pwm <= 255 &&
		(!fan.fault_available || fan.fault === 0) ? 'ok' : 'error', 'Requires one healthy EMC2301 at address 0x2f');
	// Same collect: nss_temperature() keeps celsius only for a single NSS sensor.
	let temperature = state.fan.temperature.celsius;
	check('temperature', temperature == null || temperature < 1 || temperature >= 75 ? 'error' : temperature >= 60 ? 'warn' : 'ok',
		'Requires a valid NSS temperature below the 75 C guard threshold');
	check('ports', !length(filter(state.ports, p => !p.present)) ? 'ok' : 'error', 'Requires lan1..lan4, sfp and wan net devices; cables may be disconnected');
	check('ppe', state.ppe.present ? 'ok' : 'warn', 'Native PPE module presence; zero or unavailable counters do not prove a fault');
	let active = name => length(filter(state.processes, p => p.name == name)) > 0;
	// Nikki is the only supported transparent proxy; a manually installed
	// dae/daed/honk running or enabled alongside it is still a conflict; an
	// installed but stopped and disabled honk is not.
	let proxies = [ 'nikki', 'dae', 'daed', 'honk' ];
	let running = { nikki: active('mihomo'), dae: active('dae'), daed: active('daed'), honk: active('honk-core') };
	check('proxy-conflict', length(filter(proxies, name => running[name] || state.proxy[name + '_enabled'])) > 1 ? 'error' : 'ok',
		'Run only one transparent proxy at a time');
	if (target == 'nikki') {
		check('proxy-installed', state.proxy.nikki_installed ? 'ok' : 'error', 'Requested proxy core is installed');
		check('other-proxy', length(filter(proxies, name => name != target && (running[name] || state.proxy[name + '_enabled']))) ? 'error' : 'ok',
			'Stop and disable the other proxy before switching');
		let offload = state.proxy.offload;
		check('offload-baseline', !offload.available || offload.software || offload.hardware ? 'warn' : 'ok',
			'Validate the proxy with flow offload disabled before testing acceleration coexistence');
		check('traffic-acceptance', 'info', 'Read-only preflight does not test DNS, routing, TCP/UDP, IPv6 or leak protection');
	}
	return { target, passed: !length(filter(checks, c => c.level == 'error')), checks };
}

export function snapshot(uci, cache) {
	let state = collect('', uci, cache);
	state.preflight = map([ 'hardware', 'nikki' ], target => assess(state, target));
	return state;
}
