from pathlib import Path
import subprocess
import tempfile
import unittest

import hardware as hw


class PowerTests(unittest.TestCase):
    def test_package_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, domain in (("intel-rapl:0:0", "core"), ("intel-rapl:1", "psys"),
                                 ("intel-rapl-mmio:0", "package-0"), ("intel-rapl:0", "package-0")):
                zone = root / name
                zone.mkdir()
                (zone / "name").write_text(domain)
            self.assertEqual(hw.package_zone(root), root / "intel-rapl:0")
            self.assertIsNone(hw.package_zone(root / "missing"))

    def test_measured_interval_and_missing_data(self):
        meter = hw.PackagePower(None)
        self.assertIsNone(meter.measure(0, 10))
        self.assertAlmostEqual(meter.measure(10_500_000, 11.25), 8.4)
        self.assertEqual(meter.measure(10_500_000, 12), 0)
        self.assertIsNone(meter.measure(None, 13))
        self.assertIsNone(meter.measure(11_000_000, 14))
        self.assertIsNone(meter.measure(12_000_000, 24))

    def test_wrap_and_reset(self):
        meter = hw.PackagePower(None)
        meter.limit = 100_000_000
        meter.measure(98_000_000, 0)
        self.assertEqual(meter.measure(3_000_000, 1), 5)
        self.assertIsNone(meter.measure(1_000_000, 2))

    def test_reader_exits_on_closed_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            zone = Path(tmp) / "intel-rapl:0"
            zone.mkdir()
            (zone / "name").write_text("package-0")
            (zone / "energy_uj").write_text("4200000")
            script = hw.POWER_READER.replace("/sys/class/powercap", tmp)
            args = ["/usr/bin/python3", "-ISBu", "-c", script]
            result = subprocess.run(args + [zone.name], input="", text=True, capture_output=True,
                                    timeout=3, check=True)
            self.assertEqual(result.stdout.split()[1], "4200000")
            self.assertNotEqual(subprocess.run(args + ["../bad"]).returncode, 0)
