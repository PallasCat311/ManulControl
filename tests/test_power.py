from pathlib import Path
import socket
import threading
import time
from unittest.mock import Mock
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

    def test_private_socket(self):
        units = hw.power_units(1234)
        config = units["manul-power-1234.socket"]
        self.assertIn("SocketUser=1234", config)
        self.assertIn("SocketMode=0600", config)
        self.assertIn(hw.power_socket(1234), config)

    def test_automatic_connection_and_exit(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            path = str(Path(tmp) / "test.sock")
            client = hw.PowerClient(path)
            self.assertIsNone(client.poll())
            listener.bind(path)
            listener.listen()
            client.retry = 0
            self.assertIsNone(client.poll())
            with listener.accept()[0] as stream:
                meter = Mock()
                meter.sample.return_value = 8.4321
                worker = threading.Thread(target=hw.serve_power, args=(stream, meter), daemon=True)
                worker.start()
                for _ in range(50):
                    if client.poll() is not None:
                        break
                    time.sleep(.01)
                self.assertEqual(client.watts, 8.4)
                client.close()
                worker.join(2)
                self.assertFalse(worker.is_alive())

    def test_partial_read_and_disconnect(self):
        client = hw.PowerClient("unused")
        client.stream, peer = socket.socketpair()
        client.stream.setblocking(False)
        client.last = time.monotonic()
        with peer:
            peer.sendall(b"1.0\n2.")
            self.assertEqual(client.poll(), 1.0)
            peer.sendall(b"5\n")
            self.assertEqual(client.poll(), 2.5)
        self.assertIsNone(client.poll())
        self.assertIsNone(client.stream)
