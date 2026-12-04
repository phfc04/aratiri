"""Engine tests (stdlib unittest; needs pyyaml, so run with .venv).

Run from the repo root:  python -m unittest engine.test_verdict -v

Inline reports are SYNTHETIC minimal dicts in our own agent format,
exercising our own rule logic (not claimed tool captures).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.verdict import (EngineError, eval_condition, judge, load_rules,
                            render_reason, rule_matches)

HERE = os.path.dirname(os.path.abspath(__file__))
VERDICT = os.path.join(HERE, "verdict.py")
RULES = os.path.join(HERE, "rules.yaml")


def make_report(disks=(), modules=(), cpu=None, board=None):
    return {
        "schema_version": 1, "source": "simulated", "hostname": "mock",
        "anonymized": True, "collected_at": "2026-10-17T00:00:00Z",
        "collection_duration_ms": 10, "boot_media_detection": "unknown",
        "cpu": {"model": "Example CPU", "cores": 6, "threads": 12}
        if cpu is None else cpu,
        "memory": {"modules": list(modules)},
        "motherboard": {"manufacturer": "ExampleCorp", "product": "TRX-1000"}
        if board is None else board,
        "disks": list(disks),
    }


def make_disk(name="/dev/sda", dtype="ssd", boot=False, **smart):
    base = {"parsed": True, "passed": True, "power_on_hours": 100,
            "reallocated_sectors": 0, "pending_sectors": 0,
            "exit_status": 0}
    base.update(smart)
    return {"name": name, "type": dtype, "size_bytes": 500107862016,
            "transport": "sata", "is_boot_media": boot, "smart": base}


def make_ram(slot="DIMM_A1", size_mb=8192, dtype="DDR4", speed=2400,
             ecc=True):
    return {"slot": slot, "size_mb": size_mb, "type": dtype,
            "speed_mts": speed, "ecc": ecc}


def write_tmp(content, suffix):
    handle = tempfile.NamedTemporaryFile("w", suffix=suffix, delete=False)
    handle.write(content)
    handle.close()
    return handle.name


class DslTest(unittest.TestCase):
    def test_conditions(self):
        ctx = {"a": 5, "b": None, "s": "Hello SSD", "flags": [1, 2]}
        yes = lambda c: eval_condition(c, ctx, {"max": 10})  # noqa: E731
        self.assertTrue(yes({"field": "a", "op": "eq", "value": 5}))
        self.assertTrue(yes({"field": "a", "op": "gt", "value": 4}))
        self.assertTrue(yes({"field": "a", "op": "lt", "value": "$max"}))
        self.assertTrue(yes({"field": "b", "op": "missing"}))
        self.assertTrue(yes({"field": "nope", "op": "missing"}))
        self.assertTrue(yes({"field": "a", "op": "exists"}))
        self.assertTrue(yes({"field": "s", "op": "contains", "value": "ssd"}))
        self.assertTrue(yes({"field": "flags", "op": "contains", "value": 2}))
        self.assertFalse(yes({"field": "b", "op": "gt", "value": 0}))
        self.assertFalse(yes({"field": "a", "op": "eq", "value": 6}))
        self.assertFalse(yes({"field": "a", "op": "missing"}))

    def test_bit_set(self):
        ctx = {"rc": 8 + 64}
        self.assertTrue(eval_condition(
            {"field": "rc", "op": "bit_set", "value": 3}, ctx, {}))
        self.assertTrue(eval_condition(
            {"field": "rc", "op": "bit_set", "value": 6}, ctx, {}))
        self.assertFalse(eval_condition(
            {"field": "rc", "op": "bit_set", "value": 7}, ctx, {}))
        self.assertFalse(eval_condition(
            {"field": "nope", "op": "bit_set", "value": 3}, ctx, {}))

    def test_all_any_first_match(self):
        rules = [
            {"id": "R1", "all": [{"field": "a", "op": "gt", "value": 10}]},
            {"id": "R2", "any": [[{"field": "a", "op": "gt", "value": 1}],
                                 [{"field": "b", "op": "eq", "value": 2}]]},
            {"id": "R3"},
        ]
        self.assertTrue(rule_matches(rules[1], {"a": 5}, {}))
        self.assertTrue(rule_matches(rules[1], {"b": 2}, {}))
        self.assertFalse(rule_matches(rules[1], {"a": 0}, {}))
        self.assertTrue(rule_matches(rules[2], {}, {}))  # catch-all

    def test_render_reason(self):
        out = render_reason("disk {smart.power_on_hours}h, max {max}, x {nope}",
                            {"smart": {"power_on_hours": 100}}, {"max": 10})
        self.assertEqual(out, "disk 100h, max 10, x ?")

    def test_load_rules_rejects_bad(self):
        path = write_tmp("version: 99\nrules: []\n", ".yaml")
        try:
            with self.assertRaises(EngineError):
                load_rules(path)
        finally:
            os.remove(path)
        bad = ("version: 1\nthresholds: {}\n"
               "rules:\n  - {id: B1, target: disk, fate: reusar}\n")
        path = write_tmp(bad, ".yaml")
        try:
            with self.assertRaises(EngineError):
                load_rules(path)
        finally:
            os.remove(path)

    def test_real_rules_load(self):
        doc = load_rules(RULES)
        self.assertEqual(doc["version"], 1)
        self.assertTrue(len(doc["rules"]) > 20)


class JudgeTest(unittest.TestCase):
    def judge(self, report, prices="component\n", mass="component\n"):
        prices_path = write_tmp(prices, ".csv")
        mass_path = write_tmp(mass, ".csv")
        try:
            return judge(report, RULES, prices_path, mass_path)
        finally:
            os.remove(prices_path)
            os.remove(mass_path)

    def test_healthy_machine_reuse(self):
        report = make_report(disks=[make_disk()],
                             modules=[make_ram(ecc=False)])
        passport = self.judge(report)
        by_name = {p["name"]: p for p in passport["parts"]}
        # RAM revender forces desmontar; drop RAM for all-reuse case
        self.assertEqual(by_name["/dev/sda"]["fate"], "reusar")
        self.assertEqual(by_name["/dev/sda"]["rule"], "R-DISK-10")
        report = make_report(disks=[make_disk()])
        report["memory"]["modules"] = []
        passport = self.judge(report)
        self.assertEqual(passport["machine"]["fate"], "reusar_inteira")
        self.assertEqual(passport["machine"]["rule"], "R-M-03")

    def test_reallocated_goes_recycle(self):
        report = make_report(disks=[make_disk(reallocated_sectors=3)])
        passport = self.judge(report)
        disk = [p for p in passport["parts"] if p["kind"] == "disk"][0]
        self.assertEqual(disk["fate"], "reciclar")
        self.assertEqual(disk["rule"], "R-DISK-03")
        self.assertIn("3", disk["reason"])
        self.assertEqual(passport["machine"]["fate"], "desmontar")

    def test_failed_smart_and_wear(self):
        bad = make_disk("/dev/sdb", passed=False)
        worn = make_disk("/dev/nvme0n1", "nvme", percentage_used=95)
        report = make_report(disks=[bad, worn])
        passport = self.judge(report)
        by_name = {p["name"]: p for p in passport["parts"]}
        self.assertEqual(by_name["/dev/sdb"]["rule"], "R-DISK-02")
        self.assertEqual(by_name["/dev/nvme0n1"]["rule"], "R-DISK-04")

    def test_unparsed_disk_pending(self):
        report = make_report(disks=[make_disk(parsed=False)])
        passport = self.judge(report)
        disk = [p for p in passport["parts"] if p["kind"] == "disk"][0]
        self.assertEqual(disk["fate"], "testar")
        self.assertEqual(passport["machine"]["fate"], "pendente")

    def test_boot_media_excluded(self):
        report = make_report(disks=[make_disk("/dev/sdb", boot=True)])
        passport = self.judge(report)
        self.assertEqual(passport["excluded_boot_media"], ["/dev/sdb"])
        self.assertFalse([p for p in passport["parts"]
                          if p["name"] == "/dev/sdb"])

    def test_ram_resell_with_caveat(self):
        report = make_report(modules=[make_ram()])
        passport = self.judge(report)
        ram = [p for p in passport["parts"] if p["kind"] == "ram"][0]
        self.assertEqual(ram["fate"], "revender")
        self.assertEqual(ram["rule"], "R-RAM-02e")
        self.assertTrue(ram["caveats"])
        self.assertIn("8GB", ram["reason"])

    def test_value_and_mass(self):
        prices = ("component,match,min_brl,max_brl,unit,price_source,"
                  "collected_at,note\n"
                  "ram,DDR4,38,38,gb,kabum,2026-10-16,teto\n"
                  "disk,ssd,0.15,0.20,gb,exemplo,2026-10-17,\n")
        mass = ("component,match,kg,source,note\n"
                "ram,ddr,0.025,fabricante,\n"
                "disk,ssd,0.045,fabricante,\n")
        report = make_report(disks=[make_disk()],
                             modules=[make_ram(ecc=False)])
        passport = self.judge(report, prices, mass)
        by_kind = {}
        for part in passport["parts"]:
            by_kind.setdefault(part["kind"], []).append(part)
        ram_value = by_kind["ram"][0]["value"]
        self.assertEqual(ram_value["status"], "ok")
        self.assertEqual(ram_value["min_brl"], 304.0)  # 38 × 8GB
        self.assertTrue(ram_value["estimate"])
        disk_value = by_kind["disk"][0]["value"]
        self.assertAlmostEqual(disk_value["min_brl"], 75.02, places=1)
        self.assertEqual(passport["totals"]["revenda_brl"]["parts"], 1)
        self.assertEqual(by_kind["ram"][0]["mass"]["kg"], 0.025)
        self.assertGreater(passport["totals"]["diverted_kg"], 0)
        # CPU/board have no rows: honest gaps
        self.assertEqual(by_kind["cpu"][0]["value"]["status"], "sem preço")
        self.assertIsNone(by_kind["cpu"][0]["mass"])

    def test_no_prices_no_mass(self):
        passport = self.judge(make_report(disks=[make_disk()]))
        disk = [p for p in passport["parts"] if p["kind"] == "disk"][0]
        self.assertEqual(disk["value"]["status"], "sem preço")
        self.assertIsNone(disk["mass"])
        self.assertEqual(passport["totals"]["diverted_kg"], 0)

    def test_bad_report(self):
        with self.assertRaises(EngineError):
            judge({"schema_version": 99}, RULES)


class CliTest(unittest.TestCase):
    def test_cli_end_to_end(self):
        report_path = write_tmp(json.dumps(make_report(
            disks=[make_disk()])), ".json")
        try:
            proc = subprocess.run(
                [sys.executable, VERDICT, report_path, "--compact"],
                capture_output=True, text=True, timeout=60)
        finally:
            os.remove(report_path)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1000:])
        passport = json.loads(proc.stdout)
        self.assertEqual(passport["engine"]["name"], "triagem-engine")
        self.assertIn(passport["machine"]["fate"],
                      ("reusar_inteira", "desmontar", "pendente"))

    def test_cli_bad_input(self):
        proc = subprocess.run([sys.executable, VERDICT, "/nonexistent.json"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error", json.loads(proc.stdout))


if __name__ == "__main__":
    unittest.main()
