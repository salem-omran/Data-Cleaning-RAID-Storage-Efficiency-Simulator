"""Automated tests (run:  python -m unittest discover -s tests -v)."""
import hashlib
import os
import shutil
import sys
import tempfile
import threading
import unittest

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from modules import (data_analysis as da, data_cleaning as dc,  # noqa: E402
                     raid_calculations as rc, raid_simulation as rs)

FAST_MS = 0.2  # tiny service time keeps tests quick


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


class TestCalculations(unittest.TestCase):
    def test_1_scenario_a_sanity(self):
        self.assertAlmostEqual(rc.rotational_latency_ms(15000), 2.0)
        st = rc.service_time_ms(5, 15000, 4096, 40)
        self.assertAlmostEqual(st, 7.1, delta=0.05)
        self.assertAlmostEqual(rc.iops_from_service_time(st), 140, delta=1)
        # RAID 5, 1200 IOPS, 67% reads -> 1200*0.67 + 1200*0.33*4
        self.assertAlmostEqual(rc.disk_load(1200, 0.67, 0.33, "RAID 5"), 2388.0)

    def test_capacity(self):
        self.assertEqual(rc.usable_capacity_gb(6, 200, "RAID 5"), 1000)
        self.assertEqual(rc.usable_capacity_gb(4, 200, "RAID 0"), 800)
        self.assertEqual(rc.usable_capacity_gb(4, 200, "RAID 6"), 400)
        self.assertAlmostEqual(rc.redundancy_percent(4, "RAID 5"), 25.0)
        with self.assertRaises(ValueError):
            rc.usable_capacity_gb(2, 200, "RAID 5")


class TestSimulation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _data(self, nblocks, strip_kb=4):
        rng = np.random.default_rng(1)
        return rng.integers(0, 256, nblocks * strip_kb * 1024, dtype=np.uint8).tobytes()

    def test_2_striping_raid0(self):
        blocks = rs.split_into_blocks(self._data(100), 4)
        m = rs.strip_data_to_disks(blocks, 2, 4, "RAID 0")
        rs.run_simulation(2, m, FAST_MS, data_blocks=blocks, base_path=self.tmp, strip_size_kb=4)
        for d in range(2):
            self.assertEqual(len(os.listdir(os.path.join(self.tmp, f"disk{d}"))), 50)

    def test_3_no_orphan_threads(self):
        before = threading.active_count()
        blocks = rs.split_into_blocks(self._data(40), 4)
        m = rs.strip_data_to_disks(blocks, 4, 4, "RAID 5")
        for _ in range(2):
            rs.run_simulation(4, m, FAST_MS, data_blocks=blocks, base_path=self.tmp, strip_size_kb=4)
        self.assertEqual(threading.active_count(), before)

    def _rebuild_case(self, level, ndisks, failed):
        blocks = rs.split_into_blocks(self._data(37), 4)  # 37 -> partial last stripe
        m = rs.strip_data_to_disks(blocks, ndisks, 4, level)
        res = rs.run_simulation(ndisks, m, FAST_MS, data_blocks=blocks,
                                base_path=self.tmp, strip_size_kb=4)
        original = {f"disk{failed}/{e['file']}": _read(os.path.join(self.tmp, f"disk{failed}", e["file"]))
                    for e in m[failed]}
        rs.simulate_failure(self.tmp, failed)
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, f"disk{failed}")))
        out = rs.simulate_rebuild(failed, m, FAST_MS, self.tmp, level, 4, res["manifest"])
        self.assertTrue(out["success"], out["message"])
        for key, content in original.items():  # byte-for-byte
            self.assertEqual(_read(os.path.join(self.tmp, key)), content)

    def test_4_rebuild_raid5_every_disk(self):
        for failed in range(4):
            self._rebuild_case("RAID 5", 4, failed)

    def test_4b_rebuild_raid6_and_mirrors(self):
        for failed in range(5):
            self._rebuild_case("RAID 6", 5, failed)
        self._rebuild_case("RAID 1", 3, 1)
        self._rebuild_case("RAID 10", 4, 2)

    def test_4c_raid0_cannot_rebuild(self):
        blocks = rs.split_into_blocks(self._data(8), 4)
        m = rs.strip_data_to_disks(blocks, 2, 4, "RAID 0")
        res = rs.run_simulation(2, m, FAST_MS, data_blocks=blocks, base_path=self.tmp, strip_size_kb=4)
        rs.simulate_failure(self.tmp, 0)
        out = rs.simulate_rebuild(0, m, FAST_MS, self.tmp, "RAID 0", 4, res["manifest"])
        self.assertFalse(out["success"])

    def test_file_level_mode(self):
        files = []
        for i in range(5):
            p = os.path.join(self.tmp, f"src{i}.bin")
            _write(p, os.urandom(2000 + i))
            files.append(p)
        base = os.path.join(self.tmp, "fl")
        for level in ("RAID 0", "RAID 1", "RAID 5", "RAID 6", "RAID 10"):
            r = rs.run_file_level_simulation(files, 4, base, level)
            self.assertGreater(r["TotalTime_s"], 0)


class TestExportAndCleaning(unittest.TestCase):
    def test_5_export_integrity(self):
        df = da.new_runs_df()
        for i, raid in enumerate(["RAID 0", "RAID 5"]):
            df = da.append_run(df, {"RAID": raid, "NumDisks": 4, "BlockSizeKB": 64,
                                    "TotalBlocks": 100, "TotalTime_s": 1.5 + i,
                                    "IOPS_effective": 300.0, "Throughput_MBps": 4.2,
                                    "UsableCapacity_GB": 800, "DiskLoad_IOPS": 1500})
        path = os.path.join(tempfile.mkdtemp(), "RAID_Report.csv")
        da.save_report_csv(df, path)
        back = pd.read_csv(path)
        self.assertEqual(list(back.columns), da.COLUMNS)
        self.assertTrue(np.isfinite(back.drop(columns="RAID").to_numpy(dtype=float)).all())
        self.assertIn("TotalTime_s", da.summary_statistics(back))

    def test_6_cleaning(self):
        tmp = tempfile.mkdtemp()
        p = os.path.join(tmp, "m.csv")
        _write(p, b"a,b\n 1 , x  y\n1,x y\n2,\n,3\n 4,z\n")
        res = dc.process_file(p)
        s = res["stats"]
        self.assertEqual(s["missing_total"], 2)
        self.assertEqual(list(res["clean_df"]["b"]), ["x y", "z"])
        self.assertEqual(s["rows_after"], 2)
        self.assertEqual(s["dropped_duplicates"], 1)


if __name__ == "__main__":
    unittest.main()
