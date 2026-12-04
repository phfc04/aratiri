#!/usr/bin/env python3
"""Triagem agent: read-only hardware collector.

Runs on a discarded machine (Linux live USB, as root), reads hardware
metadata only, and prints one JSON document per machine.

Read-only guarantee: the agent only runs non-writing inspection commands
(lshw, lsblk, dmidecode, smartctl reads, /proc file reads). It never reads
file contents and never writes to the machine's disks; the only output is
the JSON it prints (or the file the operator explicitly chose with
--output). The single exception is --active-tests, which starts a
non-destructive `smartctl -t short` in the background and returns at once.

Privacy: with --anonymize, hostnames and serial numbers are SHA-256
hashed. MAC addresses, filesystem UUIDs/labels and mountpoints are never
collected at all. Only allowlisted fields are emitted, never raw blobs.

Usage:
  sudo python3 collect.py                       # JSON to stdout
  sudo python3 collect.py --anonymize -o pc.json
  sudo python3 collect.py --mock fixtures/wsl-partial
  sudo python3 collect.py --active-tests        # also starts short self-tests
  sudo python3 collect.py --send http://<laptop>:8000/api/v1/machines

Exit codes: 0 ok (JSON printed, even with partial errors recorded inside
the JSON), 1 unexpected failure, 2 bad CLI usage / bad mock dir,
3 collection ok but the --send POST failed.
"""

import argparse
import hashlib
import json
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
COLLECTOR_VERSION = "0.1.0"

DEFAULT_TIMEOUT_S = 15
SMARTCTL_TIMEOUT_S = 30
STDERR_TAIL_CHARS = 500

# smartctl(8) RETURN VALUES: the exit status is a bitmask. A failing disk
# still returns valid JSON with a non-zero status, so stdout is always
# parsed and the status is stored, never treated as a fatal error.
SMARTCTL_EXIT_BITS = {
    0: "command line did not parse",
    1: "device open failed or device did not return IDENTIFY data",
    2: "a SMART/ATA command failed or a SMART checksum was bad",
    3: 'SMART status check returned "DISK FAILING"',
    4: "prefail attributes at or below threshold",
    5: "attributes were at or below threshold in the past",
    6: "error log contains records of errors",
    7: "self-test log contains records of errors",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256hex(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def dget(node, *keys, default=None):
    """Nested dict lookup that never raises. Missing -> default."""
    cur = node
    for key in keys:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def safe_int(value):
    """int(value) for ints, floats and leading-int strings; else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        match = re.match(r"\s*(-?\d+)", value)
        if match:
            return int(match.group(1))
    return None


def clean_str(value):
    """Trimmed string, or None for missing/placeholder values."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value in ("Unknown", "Not Specified", "Not Available"):
        return None
    return value


def decode_smartctl_exit(rc):
    """Decode the smartctl exit-status bitmask into human meanings."""
    if not isinstance(rc, int):
        return []
    return ["bit%d: %s" % (bit, SMARTCTL_EXIT_BITS[bit])
            for bit in range(8) if (rc >> bit) & 1]


def run_cmd(cmd, timeout=DEFAULT_TIMEOUT_S):
    """Run one inspection command. Returns a result dict, never raises."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except FileNotFoundError:
        return {"cmd": " ".join(cmd), "rc": None, "stdout": "",
                "stderr": "tool not found: %s" % cmd[0],
                "timed_out": False, "missing": True}
    except subprocess.TimeoutExpired as exc:
        return {"cmd": " ".join(cmd), "rc": None,
                "stdout": exc.stdout or "",
                "stderr": ("timeout after %ds; stderr: %s"
                           % (timeout, (exc.stderr or "")[-STDERR_TAIL_CHARS:])),
                "timed_out": True, "missing": False}
    return {"cmd": " ".join(cmd), "rc": proc.returncode,
            "stdout": proc.stdout or "",
            "stderr": (proc.stderr or "")[-STDERR_TAIL_CHARS:],
            "timed_out": False, "missing": False}


def read_proc_file(path):
    """Read a /proc file into the same result-dict shape as run_cmd."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"cmd": "read " + path, "rc": None, "stdout": "",
                "stderr": "cannot read %s: %s" % (path, exc),
                "timed_out": False, "missing": True}
    return {"cmd": "read " + path, "rc": 0, "stdout": text, "stderr": "",
            "timed_out": False, "missing": False}


def fmt_elapsed(seconds):
    minutes, secs = divmod(seconds, 60)
    return "%02d:%04.1f" % (minutes, secs)


class Progress:
    """Progress bar + elapsed clock on stderr; keeps per-step timings.

    The bar is drawn only when enabled (default: stderr is a terminal), so
    pipes, tests and the JSON on stdout are untouched. Timings are always
    recorded and go into the report as `step_timings_ms`.
    """
    BAR_WIDTH = 24
    SPINNER = "|/-\\"
    # lshw, cpuinfo, dmidecode x2, lsblk, mountinfo, smartctl --scan;
    # disks are added once enumerated (expect_more).
    BASE_STEPS = 7

    def __init__(self, enabled, stream=None):
        self.enabled = enabled
        self.stream = stream or sys.stderr
        self.started = time.monotonic()
        self.total = self.BASE_STEPS
        self.done = 0
        self.running = []  # labels in flight (SMART probes overlap)
        self.timings = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ticker = None
        self._finished = False

    def start(self):
        if self.enabled and self._ticker is None and not self._finished:
            self._stop.clear()
            self._ticker = threading.Thread(target=self._tick, daemon=True)
            self._ticker.start()

    def stop(self):
        """Halt the bar and clear its line (e.g. while JSON is printed)."""
        if self._ticker is not None:
            self._stop.set()
            self._ticker.join()
            self._ticker = None
            self.stream.write("\r\x1b[K")
            self.stream.flush()

    def expect_more(self, count):
        with self._lock:
            self.total += count

    @contextmanager
    def step(self, label):
        t0 = time.monotonic()
        with self._lock:
            self.running.append(label)
        try:
            yield
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            with self._lock:
                self.running.remove(label)
                self.timings.append({"step": label, "ms": ms})
                self.done += 1

    def elapsed(self):
        return time.monotonic() - self.started

    def _tick(self):
        frame = 0
        while not self._stop.wait(0.1):
            self._draw(frame)
            frame += 1

    def _draw(self, frame):
        with self._lock:
            done, total = self.done, max(self.total, self.done, 1)
            label = ", ".join(self.running) or "..."
        filled = self.BAR_WIDTH * done // total
        line = "%s [%s%s] %d/%d  %s  %s" % (
            self.SPINNER[frame % len(self.SPINNER)], "#" * filled,
            "-" * (self.BAR_WIDTH - filled), done, total,
            fmt_elapsed(self.elapsed()), label)
        width = shutil.get_terminal_size((80, 20)).columns - 1
        self.stream.write("\r" + line[:width] + "\x1b[K")
        self.stream.flush()

    def finish(self):
        """Stop the bar and print the per-step summary once (if enabled)."""
        self.stop()
        if not self.enabled or self._finished:
            return
        self._finished = True
        lines = ["triagem: concluído em %s (%d etapas)"
                 % (fmt_elapsed(self.elapsed()), len(self.timings))]
        for item in self.timings:
            lines.append("  %-28s %7.1f s" % (item["step"][:28],
                                              item["ms"] / 1000))
        self.stream.write("\n".join(lines) + "\n")
        self.stream.flush()


# ---------------------------------------------------------------------------
# Parsers: CPU / memory / motherboard (chosen fields only, never raw blobs)
# ---------------------------------------------------------------------------

def parse_cpuinfo_counts(text):
    """Thread and physical-core counts from /proc/cpuinfo text."""
    threads = len(re.findall(r"^processor\s*:", text, re.M)) or None
    cores = None
    blocks = [b for b in text.split("\n\n") if "processor" in b]
    if blocks:
        pairs = set()
        complete = True
        for block in blocks:
            phys = re.search(r"^physical id\s*:\s*(\d+)", block, re.M)
            core = re.search(r"^core id\s*:\s*(\d+)", block, re.M)
            if not phys or not core:
                complete = False
                break
            pairs.add((phys.group(1), core.group(1)))
        if complete and pairs:
            cores = len(pairs)
    model = None
    match = re.search(r"^model name\s*:\s*(.+)$", text, re.M)
    if match:
        model = match.group(1).strip() or None
    return {"threads": threads, "cores": cores, "model": model}


def walk_lshw(node, out):
    if isinstance(node, dict):
        out.append(node)
        for child in node.get("children") or []:
            walk_lshw(child, out)
    elif isinstance(node, list):
        for item in node:
            walk_lshw(item, out)
    return out


def parse_lshw_nodes(text):
    """Parse `lshw -json` stdout into a flat node list (or an error)."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, "lshw output is not valid JSON"
    nodes = walk_lshw(data, [])
    if not nodes:
        return None, "lshw output has no nodes"
    return nodes, None


def parse_lshw_cpu(nodes):
    cpus = [n for n in nodes if n.get("class") == "processor"]
    claimed = [n for n in cpus if n.get("claimed")] or cpus
    first = claimed[0] if claimed else {}
    return {"model": clean_str(first.get("product")),
            "vendor": clean_str(first.get("vendor")),
            "node_count": len(cpus) or None}


def parse_lshw_memory_bytes(nodes):
    """Total RAM in bytes from the 'System memory' node(s)."""
    total = 0
    found = False
    for node in nodes:
        if node.get("class") != "memory":
            continue
        if node.get("description") != "System memory":
            continue
        size = safe_int(node.get("size"))
        if size is not None:
            total += size
            found = True
    return total if found else None


def parse_lshw_board(nodes):
    """Motherboard fallback when dmidecode is unavailable."""
    for node in nodes:
        if node.get("description") == "Motherboard":
            return {"manufacturer": clean_str(node.get("vendor")),
                    "product": clean_str(node.get("product"))}
    return {}


def parse_dmidecode_fields(section):
    fields = {}
    for line in section.splitlines():
        match = re.match(r"\s*([^:]+):\s*(.+)", line)
        if match:
            fields[match.group(1).strip()] = match.group(2).strip()
    return fields


def parse_dmidecode_memory(text):
    """One entry per installed module from `dmidecode -t memory`."""
    modules = []
    for section in text.split("Memory Device")[1:]:
        fields = parse_dmidecode_fields(section)
        size_raw = fields.get("Size", "")
        if not size_raw or "No Module Installed" in size_raw:
            continue
        size_mb = None
        match = re.match(r"(\d+)\s*([MGK]B)", size_raw, re.I)
        if match:
            value, unit = int(match.group(1)), match.group(2).upper()
            size_mb = {"KB": max(value // 1024, 1), "MB": value,
                       "GB": value * 1024}[unit]
        total_w = safe_int(fields.get("Total Width"))
        data_w = safe_int(fields.get("Data Width"))
        # Heuristic: ECC modules carry extra check bits, so total width
        # exceeds data width (e.g. 72 vs 64). Flagged, never asserted.
        ecc = (total_w > data_w) if (total_w and data_w) else None
        modules.append({"slot": clean_str(fields.get("Locator")),
                        "size_mb": size_mb,
                        "type": clean_str(fields.get("Type")),
                        "speed_mts": safe_int(fields.get("Speed")),
                        "total_width_bits": total_w,
                        "data_width_bits": data_w,
                        "ecc": ecc})
    return modules


def parse_dmidecode_board(text):
    """Manufacturer/product/version/serial from `dmidecode -t baseboard`."""
    parts = text.split("Baseboard Information")
    if len(parts) < 2:
        return {}
    fields = parse_dmidecode_fields(parts[1].split("\n\n")[0])
    return {"manufacturer": clean_str(fields.get("Manufacturer")),
            "product": clean_str(fields.get("Product Name")),
            "version": clean_str(fields.get("Version")),
            "serial": clean_str(fields.get("Serial Number"))}


def parse_lsblk(text):
    """Disk list plus a name->parent map from `lsblk -J` stdout."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, None, "lsblk output is not valid JSON"
    parents = {}

    def walk(devices):
        for dev in devices or []:
            if not isinstance(dev, dict):
                continue
            name = dev.get("name")
            if name:
                parents[name] = dev.get("pkname")
            walk(dev.get("children"))

    walk(data.get("blockdevices"))
    disks = []
    for dev in data.get("blockdevices") or []:
        if not isinstance(dev, dict) or dev.get("type") != "disk":
            continue
        name = dev.get("name")
        rota = dev.get("rota")
        disks.append({"name": "/dev/" + name if name else None,
                      "short": name,
                      "size_bytes": safe_int(dev.get("size")),
                      "transport": clean_str(dev.get("tran")),
                      "rotational": rota if isinstance(rota, bool) else None,
                      "model": clean_str(dev.get("model")),
                      "serial": clean_str(dev.get("serial"))})
    return disks, parents, None


def find_root_source(mountinfo_text):
    """Block source mounted at / (e.g. /dev/sda1, or 'overlay')."""
    for line in mountinfo_text.splitlines():
        parts = line.split(" ")
        if len(parts) < 10 or parts[4] != "/":
            continue
        try:
            sep = parts.index("-")
        except ValueError:
            continue
        if sep + 2 < len(parts) and parts[sep + 2]:
            return parts[sep + 2]
    return None


def resolve_top_disk(short_name, parents):
    """Walk the lsblk parent chain: sda1 -> sda, nvme0n1p1 -> nvme0n1."""
    seen = set()
    cur = short_name
    while cur and cur not in seen:
        seen.add(cur)
        parent = parents.get(cur)
        if not parent:
            return cur
        cur = parent
    return cur


# ---------------------------------------------------------------------------
# Parsers: SMART (normalized health for the verdict engine)
# ---------------------------------------------------------------------------

def parse_smart_scan(text):
    """Device list from `smartctl --scan -j`."""
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None, "smartctl --scan output is not valid JSON"
    devices = []
    for dev in data.get("devices") or []:
        if not isinstance(dev, dict):
            continue
        devices.append({"name": dev.get("name"),
                        "info_name": dev.get("info_name"),
                        "dtype": dev.get("type")})
    return devices, None


def smart_disk_argv(dev, dtype):
    """Explicit read-only flags (-a contents spelled out, no ambiguity)."""
    argv = ["smartctl", "-j", "-H", "-i", "-A", "-l", "error", "-l", "selftest"]
    if dtype:
        argv += ["-d", dtype]
    return argv + [dev]


def ata_attr_raw(table, attr_id, *names):
    for attr in table:
        if not isinstance(attr, dict):
            continue
        if attr.get("id") == attr_id:
            return safe_int(dget(attr, "raw", "value"))
    wanted = {n.lower() for n in names}
    for attr in table:
        if not isinstance(attr, dict):
            continue
        if str(attr.get("name", "")).lower() in wanted:
            return safe_int(dget(attr, "raw", "value"))
    return None


def parse_last_ata_selftest(data):
    table = dget(data, "ata_smart_self_test_log", "standard", "table")
    if not isinstance(table, list) or not table:
        return False, None
    first = table[0] if isinstance(table[0], dict) else {}
    status = first.get("status") or {}
    passed = status.get("passed")
    return True, {"type": dget(first, "type", "string"),
                  "passed": passed if isinstance(passed, bool) else None,
                  "detail": clean_str(status.get("string")),
                  "lifetime_hours": safe_int(first.get("lifetime_hours"))}


def parse_last_nvme_selftest(data):
    """Best-effort NVMe self-test summary (entry shape unvalidated)."""
    table = dget(data, "nvme_self_test_log", "table")
    if not isinstance(table, list) or not table:
        return False, None
    first = table[0] if isinstance(table[0], dict) else {}
    status = first.get("status")
    status = status if isinstance(status, dict) else {}
    passed = status.get("passed")
    return True, {"entries": len(table),
                  "passed": passed if isinstance(passed, bool) else None,
                  "detail": clean_str(status.get("string")),
                  "note": "nvme entry shape pending validation on real HW"}


def parse_form_factor(raw):
    if isinstance(raw, dict):
        return clean_str(raw.get("name"))
    if isinstance(raw, str):
        return clean_str(raw)
    return None


def parse_smart_passed(data):
    status = data.get("smart_status")
    if isinstance(status, dict) and isinstance(status.get("passed"), bool):
        return status["passed"]
    legacy = data.get("overall_health_self_assessment")  # smartctl <= 7.1
    if isinstance(legacy, str):
        upper = legacy.upper()
        if "FAIL" in upper:
            return False
        if "PASS" in upper:
            return True
    return None


def parse_smart_disk(data):
    """Normalize one `smartctl -j` document into stable health fields."""
    if not isinstance(data, dict):
        return {"parse_error": "smartctl output is not a JSON object"}
    device = data.get("device") or {}
    nvme = data.get("nvme_smart_health_information_log") or {}
    if not isinstance(nvme, dict):
        nvme = {}
    smart = {
        "device_name": device.get("name"),
        "device_type": device.get("type"),
        "protocol": device.get("protocol"),
        "model": clean_str(data.get("model_name")),
        "serial": clean_str(data.get("serial_number")),
        "capacity_bytes": safe_int(dget(data, "user_capacity", "bytes")),
        "rotation_rate": data.get("rotation_rate"),
        "form_factor": parse_form_factor(data.get("form_factor")),
        "smart_available": dget(data, "smart_support", "available"),
        "smartctl_version": dget(data, "smartctl", "version"),
        "json_exit_status": safe_int(dget(data, "smartctl", "exit_status")),
        "passed": parse_smart_passed(data),
        "power_on_hours": None,
        "reallocated_sectors": None,
        "pending_sectors": None,
        "percentage_used": None,
        "media_errors": None,
        "error_log_count": None,
        "selftest_log_present": False,
        "last_self_test": None,
        "attr_format": "none",
    }
    poh = safe_int(dget(data, "power_on_time", "hours"))
    if poh is None:
        poh = safe_int(nvme.get("power_on_hours"))
    smart["power_on_hours"] = poh

    table = dget(data, "ata_smart_attributes", "table")
    if isinstance(table, list) and table:
        smart["attr_format"] = "ata_table"
        smart["reallocated_sectors"] = ata_attr_raw(
            table, 5, "reallocated_sector_ct")
        smart["pending_sectors"] = ata_attr_raw(
            table, 197, "current_pending_sector")
    if nvme:
        smart["percentage_used"] = safe_int(nvme.get("percentage_used"))
        smart["media_errors"] = safe_int(nvme.get("media_errors"))
        if smart["attr_format"] == "none":
            smart["attr_format"] = "nvme"

    err_count = safe_int(dget(data, "ata_smart_error_log", "summary", "count"))
    if err_count is None:
        err_count = safe_int(nvme.get("num_err_log_entries"))
    smart["error_log_count"] = err_count

    present, last = parse_last_ata_selftest(data)
    if not present:
        present, last = parse_last_nvme_selftest(data)
    smart["selftest_log_present"] = present
    smart["last_self_test"] = last
    return smart


def classify_disk(short_name, lsblk, smart):
    """hdd/ssd/nvme/unknown, with the evidence source recorded."""
    proto = (smart.get("protocol") or "").lower()
    if proto == "nvme" or (short_name or "").startswith("nvme"):
        return "nvme", "protocol"
    rota = (lsblk or {}).get("rotational")
    if rota is True:
        return "hdd", "lsblk-rota"
    if rota is False:
        return "ssd", "lsblk-rota"
    rpm = smart.get("rotation_rate")
    if isinstance(rpm, int) and rpm > 0:
        return "hdd", "rotation-rate"
    if isinstance(rpm, str) and "solid" in rpm.lower():
        return "ssd", "rotation-rate"
    model = ("%s %s" % ((lsblk or {}).get("model") or "",
                        smart.get("model") or "")).lower()
    if "nvme" in model:
        return "nvme", "model-string"
    if "ssd" in model:
        return "ssd", "model-string"
    return "unknown", "none"


def start_short_test(run_fn, dev, dtype):
    """Start `smartctl -t short` (non-destructive, returns at once)."""
    cmd = ["smartctl", "-t", "short"] + (["-d", dtype] if dtype else []) + [dev]
    res = run_fn(cmd, DEFAULT_TIMEOUT_S)
    started = (res["rc"] == 0 and not res["missing"]
               and not res["timed_out"])
    detail = ((res.get("stdout") or "") + "\n" + (res.get("stderr") or ""))
    detail = detail.strip()[-400:] or None
    return {"device": dev, "test": "short", "started": started,
            "exit_status": res["rc"], "detail": detail}


# ---------------------------------------------------------------------------
# Sources: live subprocesses vs mock fixture replay (same pipeline)
# ---------------------------------------------------------------------------

class LiveSource:
    name = "real"
    is_live = True

    def run(self, cmd, timeout=DEFAULT_TIMEOUT_S):
        return run_cmd(cmd, timeout)

    def lshw(self):
        res = self.run(["lshw", "-json", "-sanitize", "-notime", "-quiet"])
        res["sanitize_fallback"] = False
        if (not res["missing"] and not res["timed_out"]
                and res["rc"] != 0 and any(
                    k in (res.get("stderr") or "").lower()
                    for k in ("sanitize", "notime", "unrecogn",
                              "unknown option", "invalid option"))):
            res = self.run(["lshw", "-json", "-quiet"])
            res["sanitize_fallback"] = True
        return res

    def lsblk(self):
        return self.run(["lsblk", "-J", "-b", "-o",
                         "NAME,PKNAME,SIZE,TYPE,TRAN,ROTA,MODEL,SERIAL"])

    def dmidecode_memory(self):
        return self.run(["dmidecode", "-t", "memory"])

    def dmidecode_baseboard(self):
        return self.run(["dmidecode", "-t", "baseboard"])

    def smart_scan(self):
        return self.run(["smartctl", "--scan", "-j"], SMARTCTL_TIMEOUT_S)

    def smart_disk(self, dev, dtype):
        return self.run(smart_disk_argv(dev, dtype), SMARTCTL_TIMEOUT_S)

    def cpuinfo(self):
        return read_proc_file("/proc/cpuinfo")

    def mountinfo(self):
        return read_proc_file("/proc/self/mountinfo")

    def hostname(self):
        try:
            return socket.gethostname()
        except OSError:
            return "unknown-host"

    def arch(self):
        return platform.machine() or None

    def captured_at(self):
        return None


class MockSource:
    """Replays a fixture dir captured by capture.sh (see fixtures/README)."""
    name = "simulated"
    is_live = False

    def __init__(self, root):
        self.root = Path(root)
        with open(self.root / "meta.json", encoding="utf-8") as fh:
            self.meta = json.load(fh)

    def _read(self, name):
        out_p = self.root / (name + ".out")
        rc_p = self.root / (name + ".rc")
        err_p = self.root / (name + ".err")
        if not out_p.exists() and not rc_p.exists():
            return {"cmd": "mock:" + name, "rc": None, "stdout": "",
                    "stderr": "not captured in fixture", "timed_out": False,
                    "missing": True}
        rc_raw = rc_p.read_text(encoding="utf-8").strip() if rc_p.exists() \
            else "0"
        stderr = err_p.read_text(encoding="utf-8")[-STDERR_TAIL_CHARS:] \
            if err_p.exists() else ""
        stdout = out_p.read_text(encoding="utf-8", errors="replace") \
            if out_p.exists() else ""
        if rc_raw == "MISSING":
            return {"cmd": "mock:" + name, "rc": None, "stdout": "",
                    "stderr": stderr or "tool missing on captured machine",
                    "timed_out": False, "missing": True}
        if rc_raw == "TIMEOUT":
            return {"cmd": "mock:" + name, "rc": None, "stdout": stdout,
                    "stderr": stderr or "timed out on captured machine",
                    "timed_out": True, "missing": False}
        try:
            rc = int(rc_raw)
        except ValueError:
            rc = None
        return {"cmd": "mock:" + name, "rc": rc, "stdout": stdout,
                "stderr": stderr, "timed_out": False, "missing": False}

    def run(self, cmd, timeout=DEFAULT_TIMEOUT_S):
        raise RuntimeError("mock source cannot run commands: %s" % " ".join(cmd))

    def lshw(self):
        res = self._read("lshw")
        res["sanitize_fallback"] = False
        return res

    def lsblk(self):
        return self._read("lsblk")

    def dmidecode_memory(self):
        return self._read("dmidecode_memory")

    def dmidecode_baseboard(self):
        return self._read("dmidecode_baseboard")

    def smart_scan(self):
        return self._read("smartctl_scan")

    def smart_disk(self, dev, dtype):
        return self._read("smartctl_" + dev.split("/")[-1])

    def cpuinfo(self):
        return self._read("cpuinfo")

    def mountinfo(self):
        return self._read("mountinfo")

    def hostname(self):
        return self.meta.get("hostname", "mock-machine")

    def arch(self):
        return self.meta.get("architecture")

    def captured_at(self):
        return self.meta.get("captured_at")


# ---------------------------------------------------------------------------
# Collection pipeline
# ---------------------------------------------------------------------------

def tool_error(res):
    if res["missing"]:
        return res["stderr"] or "tool not found"
    if res["timed_out"]:
        return res["stderr"] or "timed out"
    return None


def collect_cpu(source, progress):
    with progress.step("lshw"):
        lshw_res = source.lshw()
    info = {"model": None, "vendor": None, "cores": None, "threads": None,
            "architecture": source.arch(), "error": tool_error(lshw_res)}
    nodes, parse_err = (None, None)
    if not info["error"]:
        nodes, parse_err = parse_lshw_nodes(lshw_res["stdout"])
        if parse_err:
            info["error"] = parse_err
        else:
            info.update(parse_lshw_cpu(nodes))
    with progress.step("/proc/cpuinfo"):
        counts_res = source.cpuinfo()
    if not tool_error(counts_res):
        counts = parse_cpuinfo_counts(counts_res["stdout"])
        info["threads"] = counts["threads"]
        info["cores"] = counts["cores"]
        if not info["model"]:
            info["model"] = counts["model"]
    elif not info["error"]:
        info["error"] = "cpu counts: %s" % tool_error(counts_res)
    sanitized = ("-sanitize" in (lshw_res.get("cmd") or "")
                 and not lshw_res.get("sanitize_fallback")
                 and lshw_res["rc"] == 0)
    return info, nodes, sanitized


def collect_memory(source, lshw_nodes, progress):
    with progress.step("dmidecode memory"):
        res = source.dmidecode_memory()
    err = tool_error(res)
    modules = [] if err else parse_dmidecode_memory(res["stdout"])
    total_mb, total_source = None, None
    if modules:
        sizes = [m["size_mb"] for m in modules if m["size_mb"]]
        if sizes:
            total_mb, total_source = sum(sizes), "dmidecode"
    if total_mb is None and lshw_nodes:
        mem_bytes = parse_lshw_memory_bytes(lshw_nodes)
        if mem_bytes is not None:
            total_mb, total_source = mem_bytes // (1024 * 1024), "lshw"
    return {"modules": modules, "total_mb": total_mb,
            "total_source": total_source, "error": err}


def collect_motherboard(source, lshw_nodes, progress):
    with progress.step("dmidecode baseboard"):
        res = source.dmidecode_baseboard()
    err = tool_error(res)
    board = {} if err else parse_dmidecode_board(res["stdout"])
    source_name = "dmidecode"
    if not board.get("product") and lshw_nodes:
        fallback = parse_lshw_board(lshw_nodes)
        if fallback.get("product"):
            board = {"manufacturer": fallback.get("manufacturer"),
                     "product": fallback.get("product"),
                     "version": None, "serial": None}
            source_name = "lshw"
            err = err or "dmidecode unavailable, lshw fallback"
    return {"manufacturer": board.get("manufacturer"),
            "product": board.get("product"),
            "version": board.get("version"),
            "serial": board.get("serial"),
            "source": source_name if board.get("product") else None,
            "error": err}


def collect_disks(source, boot_short, lsblk_res, progress):
    disks_res = lsblk_res  # probed once by collect(), reused here
    disks_err = tool_error(disks_res)
    lsblk_disks, parents, parse_err = [], {}, None
    if not disks_err:
        lsblk_disks, parents, parse_err = parse_lsblk(disks_res["stdout"])
        disks_err = disks_err or parse_err
    with progress.step("smartctl --scan"):
        scan_res = source.smart_scan()
    scan_err = tool_error(scan_res)
    scan_devices, scan_parse_err = [], None
    if not scan_err:
        scan_devices, scan_parse_err = parse_smart_scan(scan_res["stdout"])
        scan_err = scan_err or scan_parse_err
    dtype_by_short = {}
    for dev in scan_devices or []:
        name = dev.get("name") or ""
        if name:
            dtype_by_short[name.split("/")[-1]] = dev.get("dtype")

    merged = {d["short"]: {"lsblk": d} for d in lsblk_disks or []
              if d.get("short")}
    for dev in scan_devices or []:
        name = dev.get("name") or ""
        short = name.split("/")[-1] if name else None
        if short and short not in merged:
            merged[short] = {"lsblk": None, "scan_name": name}

    jobs = []
    for short in sorted(merged):
        entry = merged[short]
        lsblk = entry.get("lsblk") or {}
        jobs.append((short, lsblk,
                     lsblk.get("name") or entry.get("scan_name"),
                     dtype_by_short.get(short)))
    progress.expect_more(len(jobs))

    def fetch(job):
        short, lsblk, dev_name, dtype = job
        with progress.step("SMART " + (dev_name or short)):
            res = source.smart_disk(dev_name, dtype)
            used_dtype, retried = dtype, False
            if (source.is_live and dtype and not res["missing"]
                    and not res["timed_out"]
                    and not valid_json(res["stdout"])):
                retry = source.smart_disk(dev_name, None)
                if valid_json(retry["stdout"]):
                    res, used_dtype, retried = retry, None, True
        return short, lsblk, dev_name, res, used_dtype, retried

    # SMART probes run in parallel (threads, order preserved): a farm of
    # hanging disks costs one timeout, not one per disk.
    workers = min(8, len(jobs)) or 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fetched = list(pool.map(fetch, jobs))

    disks = []
    for short, lsblk, dev_name, res, used_dtype, retried in fetched:
        smart = build_smart(res)
        dtype_used = used_dtype
        disk_type, type_source = classify_disk(short, lsblk, smart)
        disks.append({
            "name": dev_name,
            "model": lsblk.get("model") or smart.get("model"),
            "model_source": ("lsblk" if lsblk.get("model")
                             else "smartctl" if smart.get("model") else None),
            "serial": smart.get("serial") or lsblk.get("serial"),
            "serial_source": ("smartctl" if smart.get("serial")
                              else "lsblk" if lsblk.get("serial") else None),
            "size_bytes": lsblk.get("size_bytes") if lsblk.get("size_bytes")
                          is not None else smart.get("capacity_bytes"),
            "capacity_source": ("lsblk" if lsblk.get("size_bytes") is not None
                                else "smartctl"
                                if smart.get("capacity_bytes") is not None
                                else None),
            "type": disk_type,
            "type_source": type_source,
            "transport": lsblk.get("transport") or smart.get("device_type"),
            "rotational": lsblk.get("rotational"),
            "is_boot_media": short == boot_short,
            "device_type_arg": dtype_used,
            "dtype_retry": retried,
            "smart": smart,
        })
    return disks, disks_err, scan_err


def valid_json(text):
    try:
        json.loads(text)
        return True
    except (json.JSONDecodeError, TypeError):
        return False


def build_smart(res):
    """Normalize one smartctl run: exit status stored, JSON always parsed."""
    smart = {"exit_status": res["rc"],
             "exit_meanings": decode_smartctl_exit(res["rc"]),
             "timed_out": res["timed_out"],
             "parsed": False}
    if res["missing"]:
        smart["error"] = res["stderr"] or "smartctl not found"
        return smart
    if res["timed_out"]:
        smart["error"] = res["stderr"] or "smartctl timed out"
        return smart
    try:
        data = json.loads(res["stdout"])
    except (json.JSONDecodeError, TypeError):
        smart["error"] = "smartctl returned no valid JSON (rc=%s): %s" % (
            res["rc"], (res.get("stderr") or "")[-200:])
        return smart
    smart.update(parse_smart_disk(data))
    smart["parsed"] = True
    return smart


def detect_boot_short(source, parents, override, progress):
    if override:
        progress.expect_more(-1)  # mountinfo step skipped
        return override.split("/")[-1], "override"
    with progress.step("/proc/self/mountinfo"):
        res = source.mountinfo()
    if tool_error(res):
        return None, "unknown"
    root_src = find_root_source(res["stdout"])
    if root_src and root_src.startswith("/dev/"):
        short = root_src.split("/")[-1]
        if short in parents or not parents:
            return resolve_top_disk(short, parents), "rootfs"
    return None, "unknown"


def anonymize_report(report):
    report["hostname"] = sha256hex(report.get("hostname") or "unknown-host")
    board_serial = (report.get("motherboard") or {}).get("serial")
    if board_serial:
        report["motherboard"]["serial"] = sha256hex(board_serial)
    for disk in report.get("disks") or []:
        if disk.get("serial"):
            disk["serial"] = sha256hex(disk["serial"])
        if (disk.get("smart") or {}).get("serial"):
            disk["smart"]["serial"] = sha256hex(disk["smart"]["serial"])
    report["anonymized"] = True
    return report


def collect(source, args, progress=None):
    progress = progress or Progress(enabled=False)
    started = time.monotonic()
    notices = []
    cpu, lshw_nodes, sanitized = collect_cpu(source, progress)
    memory = collect_memory(source, lshw_nodes, progress)
    motherboard = collect_motherboard(source, lshw_nodes, progress)
    with progress.step("lsblk"):
        lsblk_probe = source.lsblk()
    _, parents, _ = parse_lsblk(lsblk_probe["stdout"]) \
        if not tool_error(lsblk_probe) else ([], {}, None)
    boot_short, boot_method = detect_boot_short(
        source, parents or {}, args.boot_device, progress)
    disks, disks_err, scan_err = collect_disks(source, boot_short,
                                               lsblk_probe, progress)

    active_tests = None
    if args.active_tests:
        if not source.is_live:
            notices.append("mock mode: active tests skipped (no hardware)")
        else:
            active_tests = []
            testable = [d for d in disks
                        if (d.get("smart") or {}).get("parsed")]
            progress.expect_more(len(testable))
            for disk in testable:
                with progress.step("smartctl -t short " + disk["name"]):
                    rec = start_short_test(source.run, disk["name"],
                                           disk.get("device_type_arg"))
                active_tests.append(rec)
                if rec["started"]:
                    notices.append("active test STARTED on %s "
                                   "(runs in background; rerun later to read "
                                   "it from the self-test log)" % disk["name"])
                else:
                    notices.append("active test NOT started on %s (rc=%s)"
                                   % (disk["name"], rec["exit_status"]))

    report = {
        "schema_version": SCHEMA_VERSION,
        "source": source.name,
        "collector": {"name": "triagem-agent",
                      "version": COLLECTOR_VERSION},
        "hostname": source.hostname(),
        "anonymized": False,
        "collected_at": now_iso(),
        "captured_at": source.captured_at(),
        "collection_duration_ms": int((time.monotonic() - started) * 1000),
        "step_timings_ms": list(progress.timings),
        "sanitized_lshw": sanitized if source.is_live else True,
        "boot_media_detection": boot_method,
        "cpu": cpu,
        "memory": memory,
        "motherboard": motherboard,
        "disks": disks,
        "disk_enumeration_error": disks_err,
        "smart_scan_error": scan_err,
        "active_tests": active_tests,
    }
    if args.anonymize:
        anonymize_report(report)
    return report, notices


def emit(report, args):
    text = json.dumps(report, indent=None if args.compact else 2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


def post_json(url, payload_text, timeout=15):
    """POST a JSON document. Returns (status_or_None, detail)."""
    req = urllib.request.Request(url, data=payload_text.encode("utf-8"),
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    # Bypass proxy env: the API lives on the local LAN, and a corporate
    # http_proxy would otherwise swallow the request.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")[:500]
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        return exc.code, detail or str(exc)[:200]
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, str(exc)[:500]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Triagem read-only hardware collector.")
    parser.add_argument("--mock", metavar="DIR",
                        help="replay a captured fixture dir (source=simulated)")
    parser.add_argument("--anonymize", action="store_true",
                        help="SHA-256 hash hostname and serial numbers")
    parser.add_argument("--active-tests", action="store_true",
                        help="start `smartctl -t short` in background; else "
                             "only read the existing self-test log")
    parser.add_argument("--output", "-o", metavar="FILE",
                        help="write JSON to FILE instead of stdout")
    parser.add_argument("--boot-device", metavar="DEV",
                        help="override boot-media detection (e.g. /dev/sdb)")
    parser.add_argument("--compact", action="store_true",
                        help="compact JSON without indentation")
    parser.add_argument("--send", metavar="URL",
                        help="POST the report JSON to URL after emitting it "
                             "(e.g. http://<laptop>:8000/api/v1/machines)")
    parser.add_argument("--no-progress", action="store_true",
                        help="no progress bar / timing summary on stderr "
                             "(default: shown when stderr is a terminal)")
    parser.add_argument("--version", action="version",
                        version="triagem-agent %s (schema %d)"
                        % (COLLECTOR_VERSION, SCHEMA_VERSION))
    args = parser.parse_args(argv)

    progress = Progress(enabled=not args.no_progress and sys.stderr.isatty())
    progress.start()
    try:
        return run(args, progress)
    finally:
        progress.finish()


def run(args, progress):
    """Collect, emit and optionally send. Notices are printed only after
    the progress bar is stopped, so they never collide with it."""
    try:
        if args.mock:
            root = Path(args.mock)
            if not root.is_dir():
                print("error: mock dir not found: %s" % args.mock,
                      file=sys.stderr)
                return 2
            if not (root / "meta.json").exists():
                print("error: mock dir has no meta.json: %s" % args.mock,
                      file=sys.stderr)
                return 2
            source = MockSource(root)
        else:
            source = LiveSource()
        report, notices = collect(source, args, progress)
    except KeyboardInterrupt:
        progress.finish()
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # never die without JSON
        report = {"schema_version": SCHEMA_VERSION,
                  "source": "simulated" if args.mock else "real",
                  "fatal_error": "%s: %s" % (type(exc).__name__, exc)}
        notices = ["fatal: %s" % report["fatal_error"]]
        progress.stop()
        try:
            emit(report, args)
        except OSError as io_exc:
            notices.insert(0, "error: cannot write output: %s" % io_exc)
        progress.finish()
        for notice in notices:
            print(notice, file=sys.stderr)
        return 1
    progress.stop()  # JSON may go to the same terminal
    try:
        emit(report, args)
    except OSError as exc:
        progress.finish()
        print("error: cannot write output: %s" % exc, file=sys.stderr)
        return 1
    send_result = None
    if args.send:
        progress.start()
        with progress.step("POST " + args.send):
            send_result = post_json(args.send, json.dumps(report))
    progress.finish()
    for notice in notices:
        print(notice, file=sys.stderr)
    if send_result is not None:
        status, detail = send_result
        if status is not None and 200 <= status < 300:
            print("sent: HTTP %s %s" % (status, detail), file=sys.stderr)
        else:
            print("error: POST %s failed (status=%s): %s"
                  % (args.send, status, detail or "no response"),
                  file=sys.stderr)
            return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

