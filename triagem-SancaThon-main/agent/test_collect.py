#!/usr/bin/env python3
"""Unit + end-to-end tests for collect.py (stdlib unittest only).

Run from this directory:  python3 -m unittest test_collect -v

Inline samples below are SYNTHETIC snippets exercising our own parsing
logic; they are not claimed to be real tool captures (real captures live
in fixtures/ and are replayed by the mock end-to-end test).
"""
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collect

HERE = os.path.dirname(os.path.abspath(__file__))
COLLECT = os.path.join(HERE, "collect.py")


def run_collect(*args, timeout=180):
    return subprocess.run([sys.executable, COLLECT, *args], cwd=HERE,
                          capture_output=True, text=True, timeout=timeout)


class HelpersTest(unittest.TestCase):
    def test_exit_bits(self):
        self.assertEqual(collect.decode_smartctl_exit(0), [])
        self.assertEqual(collect.decode_smartctl_exit(None), [])
        bit3 = collect.decode_smartctl_exit(8)
        self.assertEqual(len(bit3), 1)
        self.assertIn("DISK FAILING", bit3[0])
        self.assertEqual(len(collect.decode_smartctl_exit(8 + 64 + 128)), 3)

    def test_sha(self):
        a = collect.sha256hex("pc1")
        self.assertEqual(len(a), 64)
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", a))
        self.assertEqual(a, collect.sha256hex("pc1"))
        self.assertNotEqual(a, collect.sha256hex("pc2"))

    def test_safe_int(self):
        self.assertEqual(collect.safe_int("2400 MT/s"), 2400)
        self.assertEqual(collect.safe_int("72 bits"), 72)
        self.assertEqual(collect.safe_int(5), 5)
        self.assertIsNone(collect.safe_int("Unknown"))
        self.assertIsNone(collect.safe_int(None))
        self.assertIsNone(collect.safe_int(True))

    def test_clean_str(self):
        self.assertIsNone(collect.clean_str("Not Specified"))
        self.assertIsNone(collect.clean_str("  "))
        self.assertEqual(collect.clean_str(" x "), "x")

    def test_anonymize_deterministic(self):
        report = {"hostname": "pc1", "anonymized": False,
                  "motherboard": {"serial": "M1"},
                  "disks": [{"serial": "D1", "smart": {"serial": "D1"}}]}
        out = collect.anonymize_report(report)
        self.assertTrue(out["anonymized"])
        self.assertEqual(out["hostname"], collect.sha256hex("pc1"))
        self.assertEqual(out["motherboard"]["serial"],
                         collect.sha256hex("M1"))
        self.assertEqual(out["disks"][0]["serial"], collect.sha256hex("D1"))
        self.assertEqual(out["disks"][0]["smart"]["serial"],
                         collect.sha256hex("D1"))


SYNTHETIC_CPUINFO = """processor\t: 0
model name\t: Synthetic CPU 9000
physical id\t: 0
core id\t\t: 0

processor\t: 1
model name\t: Synthetic CPU 9000
physical id\t: 0
core id\t\t: 1
"""

SYNTHETIC_DMI_MEMORY = """# dmidecode 3.3
Handle 0x0016, DMI type 16, 23 bytes
Physical Memory Array
\tMaximum Capacity: 64 GB

Handle 0x0017, DMI type 17, 84 bytes
Memory Device
\tSize: 8192 MB
\tLocator: DIMM_A1
\tType: DDR4
\tSpeed: 2400 MT/s
\tTotal Width: 72 bits
\tData Width: 64 bits

Handle 0x0018, DMI type 17, 84 bytes
Memory Device
\tSize: 8192 MB
\tLocator: DIMM_B1
\tType: DDR3
\tSpeed: 1600 MT/s
\tTotal Width: 64 bits
\tData Width: 64 bits

Handle 0x0019, DMI type 17, 84 bytes
Memory Device
\tSize: No Module Installed
\tLocator: DIMM_C1
"""

SYNTHETIC_DMI_BOARD = """Handle 0x0002, DMI type 2, 15 bytes
Baseboard Information
\tManufacturer: ExampleCorp
\tProduct Name: TRX-1000
\tVersion: 1.2
\tSerial Number: Not Specified
"""

SYNTHETIC_MOUNTINFO = "431 184 8:48 / / ro,nosuid - ext4 /dev/sdd1 rw\n"

# Synthetic smartctl -j shapes using only doc-confirmed keys.
SYNTHETIC_SMART_ATA = {
    "device": {"name": "/dev/sda", "type": "sat", "protocol": "ATA"},
    "model_name": "Example SSD 500",
    "serial_number": "ABC123",
    "user_capacity": {"bytes": 500107862016},
    "form_factor": {"name": "2.5 inches"},
    "smart_status": {"passed": True},
    "power_on_time": {"hours": 14876},
    "ata_smart_attributes": {"table": [
        {"id": 5, "name": "Reallocated_Sector_Ct",
         "raw": {"value": 3, "string": "3"}},
        {"id": 197, "name": "Current_Pending_Sector",
         "raw": {"value": 0, "string": "0"}},
    ]},
    "ata_smart_error_log": {"summary": {"count": 0, "revision": 1}},
    "ata_smart_self_test_log": {"standard": {"revision": 1, "table": [
        {"type": {"string": "Short offline", "value": 1},
         "status": {"value": 0, "string": "Completed without error",
                    "passed": True},
         "lifetime_hours": 14862},
    ]}},
    "smartctl": {"version": [7, 3], "exit_status": 0},
}

SYNTHETIC_SMART_NVME = {
    "device": {"name": "/dev/nvme0", "type": "nvme", "protocol": "NVMe"},
    "model_name": "Example NVMe 1TB",
    "serial_number": "NVME123",
    "smart_status": {"passed": True},
    "nvme_smart_health_information_log": {
        "critical_warning": 0, "temperature": 38, "percentage_used": 7,
        "power_on_hours": 256, "power_cycles": 613, "media_errors": 0,
        "num_err_log_entries": 2},
    "smartctl": {"version": [7, 4], "exit_status": 0},
}


class ParsersTest(unittest.TestCase):
    def test_cpuinfo_counts(self):
        counts = collect.parse_cpuinfo_counts(SYNTHETIC_CPUINFO)
        self.assertEqual(counts["threads"], 2)
        self.assertEqual(counts["cores"], 2)
        self.assertEqual(counts["model"], "Synthetic CPU 9000")
        no_ids = collect.parse_cpuinfo_counts("processor\t: 0\n\n")
        self.assertEqual(no_ids["threads"], 1)
        self.assertIsNone(no_ids["cores"])

    def test_dmi_memory(self):
        mods = collect.parse_dmidecode_memory(SYNTHETIC_DMI_MEMORY)
        self.assertEqual(len(mods), 2)  # empty slot skipped
        self.assertEqual(mods[0]["slot"], "DIMM_A1")
        self.assertEqual(mods[0]["size_mb"], 8192)
        self.assertEqual(mods[0]["type"], "DDR4")
        self.assertEqual(mods[0]["speed_mts"], 2400)
        self.assertTrue(mods[0]["ecc"])   # 72 > 64
        self.assertFalse(mods[1]["ecc"])  # 64 == 64

    def test_dmi_board(self):
        board = collect.parse_dmidecode_board(SYNTHETIC_DMI_BOARD)
        self.assertEqual(board["manufacturer"], "ExampleCorp")
        self.assertEqual(board["product"], "TRX-1000")
        self.assertIsNone(board["serial"])

    def test_mountinfo_root(self):
        self.assertEqual(collect.find_root_source(SYNTHETIC_MOUNTINFO),
                         "/dev/sdd1")
        self.assertIsNone(collect.find_root_source("garbage\n"))

    def test_resolve_top_disk(self):
        parents = {"sdd1": "sdd", "sdd": None, "nvme0n1p1": "nvme0n1"}
        self.assertEqual(collect.resolve_top_disk("sdd1", parents), "sdd")
        self.assertEqual(collect.resolve_top_disk("nvme0n1p1", parents),
                         "nvme0n1")

    def test_smart_ata(self):
        s = collect.parse_smart_disk(SYNTHETIC_SMART_ATA)
        self.assertEqual(s["form_factor"], "2.5 inches")
        self.assertTrue(s["passed"])
        self.assertEqual(s["power_on_hours"], 14876)
        self.assertEqual(s["reallocated_sectors"], 3)
        self.assertEqual(s["pending_sectors"], 0)
        self.assertEqual(s["error_log_count"], 0)
        self.assertEqual(s["attr_format"], "ata_table")
        self.assertEqual(s["json_exit_status"], 0)
        self.assertTrue(s["selftest_log_present"])
        self.assertTrue(s["last_self_test"]["passed"])
        self.assertEqual(s["last_self_test"]["lifetime_hours"], 14862)
        self.assertIsNone(s["percentage_used"])

    def test_smart_nvme(self):
        s = collect.parse_smart_disk(SYNTHETIC_SMART_NVME)
        self.assertTrue(s["passed"])
        self.assertEqual(s["power_on_hours"], 256)
        self.assertEqual(s["percentage_used"], 7)
        self.assertEqual(s["media_errors"], 0)
        self.assertEqual(s["error_log_count"], 2)
        self.assertEqual(s["attr_format"], "nvme")
        self.assertIsNone(s["reallocated_sectors"])

    def test_smart_garbage(self):
        s = collect.parse_smart_disk({"unexpected": "shape"})
        self.assertIsNone(s["passed"])
        self.assertEqual(s["attr_format"], "none")
        self.assertFalse(s["selftest_log_present"])

    def test_classify(self):
        c = collect.classify_disk
        self.assertEqual(c("nvme0n1", {}, {})[0], "nvme")
        self.assertEqual(c("sda", {"rotational": True}, {})[0], "hdd")
        self.assertEqual(c("sda", {"rotational": False}, {})[0], "ssd")
        self.assertEqual(c("sda", {}, {"rotation_rate": 7200})[0], "hdd")
        self.assertEqual(
            c("sda", {}, {"rotation_rate": "Solid State Device"})[0], "ssd")
        self.assertEqual(c("sda", {"model": "Foo SSD 860"}, {})[0], "ssd")
        self.assertEqual(c("sda", {}, {})[0], "unknown")


class EndToEndTest(unittest.TestCase):
    def test_live_run_valid_json(self):
        proc = run_collect()
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        report = json.loads(proc.stdout)  # must be valid JSON
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["source"], "real")
        self.assertIsInstance(report["collection_duration_ms"], int)
        for key in ("cpu", "memory", "motherboard", "disks"):
            self.assertIn(key, report)
        self.assertIsInstance(report["disks"], list)

    def test_live_run_anonymized(self):
        proc = run_collect("--anonymize")
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        report = json.loads(proc.stdout)
        self.assertTrue(report["anonymized"])
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", report["hostname"]))

    def test_mock_run_simulated(self):
        fixture = os.path.join(HERE, "fixtures", "wsl-partial")
        self.assertTrue(os.path.isdir(fixture), "fixture missing: " + fixture)
        proc = run_collect("--mock", fixture, "--compact")
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        report = json.loads(proc.stdout)
        self.assertEqual(report["source"], "simulated")
        self.assertEqual(report["schema_version"], 1)
        self.assertIsNotNone(report["captured_at"])
        names = [d["name"] for d in report["disks"]]
        self.assertEqual(names, sorted(names))  # parallel fetch keeps order

    def test_mock_bad_dir(self):
        proc = run_collect("--mock", os.path.join(HERE, "fixtures", "nope"))
        self.assertEqual(proc.returncode, 2)


class SendTest(unittest.TestCase):
    def test_send_posts_report(self):
        received = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                received["body"] = self.rfile.read(length)
                received["content_type"] = self.headers.get("Content-Type")
                payload = b'{"id": 1}'
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            proc = run_collect("--mock",
                               os.path.join(HERE, "fixtures", "wsl-partial"),
                               "--compact", "--send",
                               "http://127.0.0.1:%d/ingest" % port)
        finally:
            server.shutdown()
            thread.join(timeout=5)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertIn("sent: HTTP 201", proc.stderr)
        self.assertEqual(received["content_type"], "application/json")
        sent = json.loads(received["body"].decode("utf-8"))
        self.assertEqual(sent["source"], "simulated")
        local = json.loads(proc.stdout)
        self.assertEqual(sent["hostname"], local["hostname"])

    def test_send_failure_exit_3(self):
        proc = run_collect("--mock",
                           os.path.join(HERE, "fixtures", "wsl-partial"),
                           "--send", "http://127.0.0.1:1/nope")
        self.assertEqual(proc.returncode, 3)
        self.assertIn("error: POST", proc.stderr)
        # ...but the JSON is still printed (collection succeeded)
        report = json.loads(proc.stdout)
        self.assertEqual(report["source"], "simulated")


if __name__ == "__main__":
    unittest.main()
