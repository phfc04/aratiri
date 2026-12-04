"""API tests (stdlib unittest + FastAPI TestClient).

Run from the repo root with .venv active:
  python -m unittest api.test_api -v
"""
import asyncio
import json
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from api.app import app, broadcast, subscribers


def sample_report(source="simulated"):
    return {
        "schema_version": 1, "source": source, "hostname": "mock-1",
        "anonymized": True, "collected_at": "2026-10-17T12:00:00Z",
        "captured_at": "2026-10-17T11:00:00Z",
        "collection_duration_ms": 576, "sanitized_lshw": True,
        "boot_media_detection": "rootfs",
        "cpu": {"model": "Example CPU", "vendor": "Example", "cores": 6,
                "threads": 12, "architecture": "x86_64", "error": None},
        "memory": {"modules": [{"slot": "DIMM_A1", "size_mb": 8192,
                                "type": "DDR4", "speed_mts": 2400,
                                "ecc": True}],
                   "total_mb": 8192, "total_source": "dmidecode",
                   "error": None},
        "motherboard": {"manufacturer": "ExampleCorp", "product": "TRX-1000",
                        "version": "1.2", "serial": "abc",
                        "source": "dmidecode", "error": None},
        "disks": [{"name": "/dev/sda", "model": "Example SSD",
                   "model_source": "lsblk", "serial": "def",
                   "serial_source": "smartctl", "size_bytes": 500107862016,
                   "capacity_source": "lsblk", "type": "ssd",
                   "type_source": "lsblk-rota", "transport": "sata",
                   "rotational": False, "is_boot_media": False,
                   "device_type_arg": "sat", "dtype_retry": False,
                   "smart": {"exit_status": 0, "exit_meanings": [],
                             "timed_out": False, "parsed": True,
                             "passed": True, "power_on_hours": 100,
                             "reallocated_sectors": 0,
                             "pending_sectors": 0}}],
        "disk_enumeration_error": None, "smart_scan_error": None,
        "active_tests": None,
    }


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["DATABASE_URL"] = "sqlite:///%s" % os.path.join(
            self.tmp.name, "test.db")
        self.addCleanup(os.environ.pop, "DATABASE_URL", None)
        self.client = TestClient(app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_health_and_root(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        root = self.client.get("/").json()
        self.assertEqual(root["service"], "triagem-api")

    def test_ingest_valid_roundtrip(self):
        resp = self.client.post("/api/v1/machines", json=sample_report())
        self.assertEqual(resp.status_code, 201, resp.text)
        body = resp.json()
        self.assertEqual(body["id"], 1)
        self.assertEqual(body["source"], "simulated")

        detail = self.client.get("/api/v1/machines/1")
        self.assertEqual(detail.status_code, 200)
        machine = detail.json()
        self.assertEqual(machine["report"]["hostname"], "mock-1")
        self.assertTrue(machine["anonymized"])
        kinds = [c["kind"] for c in machine["components"]]
        self.assertEqual(kinds, ["cpu", "motherboard", "ram", "disk"])
        disk = machine["components"][3]
        self.assertEqual(disk["name"], "/dev/sda")
        self.assertTrue(disk["details"]["smart"]["passed"])
        passport = machine["passport"]
        self.assertIsNotNone(passport)
        self.assertEqual(passport["machine"]["rule"], "R-M-99")
        self.assertEqual(passport["machine"]["fate"], "desmontar")
        self.assertEqual(body["fate"], "desmontar")
        fates = {part["name"]: part["fate"] for part in passport["parts"]}
        self.assertEqual(fates["/dev/sda"], "reusar")

    def test_ingest_invalid(self):
        bad_schema = sample_report()
        bad_schema["schema_version"] = 99
        self.assertEqual(
            self.client.post("/api/v1/machines", json=bad_schema).status_code,
            422)
        bad_source = sample_report()
        bad_source["source"] = "maybe"
        self.assertEqual(
            self.client.post("/api/v1/machines", json=bad_source).status_code,
            422)
        self.assertEqual(
            self.client.post("/api/v1/machines", json=[1, 2]).status_code,
            422)
        raw = self.client.post("/api/v1/machines", content=b"not json",
                               headers={"Content-Type": "application/json"})
        self.assertEqual(raw.status_code, 422)

    def test_list_order_and_counts(self):
        self.client.post("/api/v1/machines", json=sample_report("simulated"))
        self.client.post("/api/v1/machines", json=sample_report("real"))
        body = self.client.get("/api/v1/machines").json()
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["machines"][0]["source"], "real")  # newest first
        self.assertEqual(body["machines"][0]["disk_count"], 1)
        self.assertEqual(body["machines"][0]["ram_modules"], 1)

    def test_detail_404(self):
        self.assertEqual(self.client.get("/api/v1/machines/999").status_code,
                         404)


class BroadcastTest(unittest.IsolatedAsyncioTestCase):
    async def test_broadcast_reaches_subscriber(self):
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        subscribers.add((loop, queue))
        try:
            broadcast({"event": "machine.ingested", "id": 7})
            msg = await asyncio.wait_for(queue.get(), timeout=2)
            self.assertEqual(msg["id"], 7)
        finally:
            subscribers.discard((loop, queue))


if __name__ == "__main__":
    unittest.main()
