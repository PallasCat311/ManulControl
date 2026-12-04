from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import fan_control as fan


class Cooling(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        paths = patch.multiple(fan, DMI=root, HWMON=root, FAN=root / "fan", LAST=root / "event")
        paths.start()
        self.addCleanup(paths.stop)
        self.chip = root / "hwmon0"
        self.chip.mkdir()
        (self.chip / "name").write_text("coretemp")
        (self.chip / "temp1_label").write_text("Package id 0")
        (self.chip / "temp1_input").write_text("62000")
        self.writes = []
        self.write("auto")
        self.writes.clear()

    def write(self, mode):
        self.writes.append(mode)
        fan.FAN.write_text(f"level: {mode}\nspeed: 3150\ncommands: level <level> (0-7, auto, disengaged)\n")

    def test_model_and_legacy_driver(self):
        (fan.DMI / "product_name").write_text("20L6")
        (fan.DMI / "product_version").write_text("ThinkPad T480")
        self.assertEqual(fan.model(), "ThinkPad T480")
        (fan.DMI / "product_version").write_text("Default string")
        self.assertEqual(fan.model(), "20L6")
        self.write("disengaged")
        self.assertEqual(fan.read_fan().level, "full-speed")

    def test_hot_core_and_lower_limit(self):
        (self.chip / "temp1_crit").write_text("95000")
        self.assertEqual(fan.safe_temperature(), (62, 85))
        (self.chip / "temp2_label").write_text("Core 1")
        (self.chip / "temp2_input").write_text("85000")
        with self.assertRaises(RuntimeError):
            fan.safe_temperature()

    def simulate(self, events, mode="7", times=None):
        with patch.object(fan, "write_level", side_effect=self.write), \
                patch.object(fan, "notify_watchdog"), patch.object(fan.time, "sleep"), \
                patch.object(fan.select, "select", return_value=([0], [], [])), \
                patch.object(fan.os, "read", side_effect=events), \
                patch.object(fan, "boottime", side_effect=times, return_value=0):
            fan.supervise(mode)

    def test_close_and_alias(self):
        self.simulate([b".", b""], "full-speed")
        self.assertEqual(self.writes, ["disengaged", "auto"])

    def test_hot_at_entry(self):
        (self.chip / "temp1_input").write_text("90000")
        with self.assertRaisesRegex(RuntimeError, "порога"):
            self.simulate([b"."])
        self.assertEqual(self.writes, ["auto"])

    def test_sensor_loss_during_manual_mode(self):
        def pulses():
            yield b"."
            (self.chip / "temp1_input").unlink()
            yield b"."
        with self.assertRaisesRegex(RuntimeError, "датчик"):
            self.simulate(pulses())
        self.assertEqual(self.writes, ["7", "auto"])

    def test_stalled_fan(self):
        def pulses():
            yield b"."
            fan.FAN.write_text("level: 7\nspeed: 0\n")
            yield from [b"."] * 4
        with self.assertRaisesRegex(RuntimeError, "вращения"):
            self.simulate(pulses(), times=[0, 0, 1, 5, 9, 11])
        self.assertEqual(self.writes[-1], "auto")

    def test_stale_heartbeat_after_suspend(self):
        with self.assertRaisesRegex(RuntimeError, "не отвечает"):
            self.simulate([b".", b"."], times=[0, 0, 6])
        self.assertEqual(self.writes, ["7", "auto"])

    def test_failed_restore_is_reported(self):
        self.write("7")
        with patch.object(fan, "write_level"), patch.object(fan.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "АВАРИЯ"):
                fan.post_stop()
        self.assertIn("АВАРИЯ", fan.LAST.read_text())

    def test_driver_setup_and_failed_initramfs(self):
        root = self.chip.parent
        (root / "boot").mkdir()
        (root / "boot/initrd.img-test").touch()
        options = root / "etc/modprobe.d/99-manul-control-fan.conf"
        options.parent.mkdir(parents=True)
        reboot = root / "reboot"
        def local_path(first, *rest):
            if Path(first).is_relative_to(root):
                return Path(first, *rest)
            return root / first.lstrip("/") / Path(*rest)
        with patch.object(fan, "Path", side_effect=local_path), \
                patch.multiple(fan, MODULE=root, REBOOT=reboot), \
                patch("platform.release", return_value="test"), \
                patch.object(fan.subprocess, "run") as run:
            run.side_effect = RuntimeError("initramfs")
            with self.assertRaisesRegex(RuntimeError, "initramfs"):
                fan.configure_driver()
            self.assertFalse(options.exists() or reboot.exists())
            run.side_effect = None
            fan.configure_driver()
            self.assertEqual(options.read_text().strip(), "options thinkpad_acpi fan_control=1")
            self.assertTrue(reboot.exists())
            options.write_text("existing settings")
            with self.assertRaises(RuntimeError):
                fan.configure_driver()
            self.assertEqual(options.read_text(), "existing settings")

    def test_reject_other_commands(self):
        for mode in ("0", "disable", "7\\n", "setup", "monitor"):
            with self.assertRaises(ValueError):
                fan.command(mode)
