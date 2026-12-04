import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import launcher
import updates


class Updates(unittest.TestCase):
    def test_numeric_order(self):
        self.assertGreater(launcher.version_number("6.10.0"), launcher.version_number("6.9.9"))
        with self.assertRaises(ValueError):
            launcher.version_number("../7.0.0")

    def test_verified_archive(self):
        version = updates.VERSION
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as bundle:
            for name in updates.FILES:
                bundle.add(updates.HERE / name, f"ManulControl-{version}/{name}")
            outside = tarfile.TarInfo("../outside")
            bundle.addfile(outside)
        data = archive.getvalue()
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "app"
            folder.mkdir()
            with self.assertRaises(ValueError):
                updates.unpack(data + b"x", version, digest, folder)
            self.assertFalse(list(folder.iterdir()))
            updates.unpack(data, version, digest, folder)
            self.assertFalse((folder.parent / "outside").exists())
            self.assertEqual({p.name for p in folder.iterdir()}, set(updates.FILES))

    def test_rollback_and_stale_window(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            versions = root / "versions"
            for number in ("6.2.0", "6.3.0"):
                (versions / number).mkdir(parents=True)
                (versions / number / "main.py").touch()
            with patch.multiple(launcher, ROOT=root, VERSIONS=versions, STATE=root / "installed.json"):
                launcher.activate("6.3.0", "6.2.0")
                self.assertEqual(launcher.rollback("6.3.0"), "6.2.0")
                with self.assertRaises(RuntimeError):
                    launcher.rollback("6.3.0")
                self.assertEqual(launcher.rollback(), "6.3.0")
                (versions / "6.2.0/main.py").unlink()
                with self.assertRaises(RuntimeError):
                    launcher.rollback()
                self.assertEqual(launcher.installed()["current"], "6.3.0")

    def test_system_package_update_and_rollback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            package = root / "system"
            package.mkdir()
            (package / "main.py").touch()
            (package / "VERSION").write_text("6.4.1")
            versions = root / "versions"
            update = versions / "6.4.2"
            update.mkdir(parents=True)
            (update / "main.py").touch()
            with patch.multiple(launcher, ROOT=root, PACKAGE=package, VERSIONS=versions,
                                STATE=root / "installed.json"):
                self.assertEqual(launcher.installed(), dict(current="6.4.1", previous=None))
                launcher.activate("6.4.2", "6.4.1")
                self.assertEqual(launcher.application(launcher.rollback()), package)
                self.assertEqual(launcher.application(launcher.rollback()), update)
                (package / "VERSION").write_text("6.5.0")
                self.assertEqual(launcher.installed(), dict(current="6.5.0", previous="6.4.2"))
                self.assertEqual(launcher.rollback(), "6.4.2")
                self.assertEqual(launcher.rollback(), "6.5.0")
