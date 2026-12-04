#!/usr/bin/python3
"""Install the desktop application for the current user, or stage a verified update."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
from launcher import PACKAGE, ROOT, STATE, VERSIONS, activate, atomic_write, installed, locked, version_number

LEGACY = ("main.py", "interface.py", "hardware.py", "fan_control.py", "night_palette.py",
          "configure-fan.sh", "icon.svg", "style.qss")
FILES = LEGACY + ("VERSION", "requirements.lock", "launcher.py", "install.py", "updates.py",
                  "update_dialog.py", "manul-control.desktop.in")


def libraries(source, wheels):
    lock = source / "requirements.lock"
    if PACKAGE:
        if lock.read_bytes() != (PACKAGE / lock.name).read_bytes():
            raise RuntimeError("Для новой версии библиотек установите свежий DEB из GitHub Releases.")
        return PACKAGE / "lib"
    path = ROOT / "libraries" / hashlib.sha256(lock.read_bytes()).hexdigest()
    if path.is_dir():
        return path
    path.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        target = Path(temp) / "lib"
        command = ["/usr/bin/python3", "-IB", "-m", "pip", "--isolated", "--disable-pip-version-check",
                   "install", "--no-compile", "--no-deps", "--require-hashes", "--only-binary=:all:",
                   "--target", str(target), "-r", str(lock)]
        if wheels:
            command.extend(["--no-index", "--find-links", str(wheels)])
        subprocess.run(command, check=True, timeout=300, stdout=sys.stderr)
        target.rename(path)
    return path


def stage(source, version, names, lib):
    dest = VERSIONS / version
    if dest.exists():
        if any((dest / n).read_bytes() != (source / n).read_bytes() for n in names):
            raise RuntimeError(f"Версия {version} уже существует с другим содержимым.")
        return dest
    with tempfile.TemporaryDirectory(dir=VERSIONS) as temp:
        folder = Path(temp) / "app"
        folder.mkdir()
        for name in names:
            shutil.copyfile(source / name, folder / name)
        (folder / "lib").symlink_to(lib, target_is_directory=True)
        if "VERSION" in names:
            subprocess.run(["/usr/bin/python3", "-IB", str(folder / "main.py"), "--self-test"],
                           env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), check=True,
                           stdout=sys.stderr, timeout=30)
        folder.rename(dest)
    return dest


def desktop_entry(source):
    if any(c in str(ROOT) for c in '"\\`$%\n\r'):
        raise ValueError("Неподдерживаемые символы в пути домашнего каталога.")
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    menu = data / "applications"
    menu.mkdir(parents=True, exist_ok=True)
    entry = (source / "manul-control.desktop.in").read_text().replace("@ROOT@", str(ROOT))
    atomic_write(menu / "manul-control.desktop", entry.encode())


def install(source, wheels=None, expected=None):
    if os.geteuid() == 0:
        raise RuntimeError("Запустите установку от обычного пользователя без sudo.")
    version = (source / "VERSION").read_text().strip()
    version_number(version)
    with locked():
        VERSIONS.mkdir(exist_ok=True)
        state = installed() if PACKAGE or STATE.exists() else None
        current = state["current"] if state else None
        if expected and (current != expected or version_number(version) <= version_number(current)):
            raise RuntimeError("Версия изменилась. Повторите проверку.")
        legacy = not state and (ROOT / "main.py").exists()
        if legacy:
            if not all((ROOT / name).is_file() for name in LEGACY) or not (ROOT / "lib").is_dir():
                raise RuntimeError(f"Другая установка в {ROOT}. Сохраните её перед установкой.")
            current = "6.2.0"
            stage(ROOT, current, LEGACY, ROOT / "lib")
        folder = stage(source, version, FILES, libraries(source, wheels))
        if not state:
            activate(current or version, None)
        if not PACKAGE:
            atomic_write(ROOT / "icon.svg", (folder / "icon.svg").read_bytes())
            atomic_write(ROOT / "main.py", (folder / "launcher.py").read_bytes())
            desktop_entry(folder)
        if current and current != version:
            activate(version, current)
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheels", type=Path, help="Каталог локальных пакетов PySide6 и Shiboken")
    args = parser.parse_args()
    print("Установлен Manul Control", install(SOURCE, args.wheels))
