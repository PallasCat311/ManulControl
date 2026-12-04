"""Stable user entry point. One atomic file selects both active and fallback versions."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile

PACKAGE = Path("/usr/lib/manul-control") if os.environ.get("MANUL_CONTROL_DEB") == "1" else None
ROOT = Path.home() / ".local/share" / ("manul-control-deb" if PACKAGE else "manul-control")
VERSIONS = ROOT / "versions"
STATE = ROOT / "installed.json"


def version_number(value):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("Некорректный номер версии")
    return tuple(map(int, value.split(".")))


def atomic_write(path, data, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def locked():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / ".install.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Установка уже выполняется. Повторите позже.") from exc
        yield


def application(version):
    version_number(version)
    if PACKAGE and version == (PACKAGE / "VERSION").read_text().strip():
        return PACKAGE
    return VERSIONS / version


def installed():
    if PACKAGE:
        base = (PACKAGE / "VERSION").read_text().strip()
        if not STATE.exists():
            return dict(current=base, previous=None)
    state = json.loads(STATE.read_text())
    version_number(state["current"])
    if state["previous"]:
        version_number(state["previous"])
    if PACKAGE and state.get("package") != base:
        # A system upgrade replaces the old bundled version. Keep a newer user update.
        current = state["current"]
        if current == base or not (application(current) / "main.py").is_file():
            return dict(current=base, previous=None)
        if version_number(current) > version_number(base):
            return dict(current=current, previous=base)
        return dict(current=base, previous=current)
    return state


def activate(current, previous):
    if not (application(current) / "main.py").is_file():
        raise RuntimeError("Файлы выбранной версии отсутствуют.")
    state = dict(current=current, previous=previous)
    if PACKAGE:
        state["package"] = (PACKAGE / "VERSION").read_text().strip()
    data = json.dumps(state) + "\n"
    atomic_write(STATE, data.encode(), 0o600)


def rollback(expected=None):
    with locked():
        state = installed()
        if expected and state["current"] != expected:
            raise RuntimeError("Версия уже изменилась. Откройте приложение заново.")
        if not state["previous"]:
            raise RuntimeError("Предыдущей версии пока нет.")
        activate(state["previous"], state["current"])
        return state["previous"]


if __name__ == "__main__":
    if sys.argv[1:] == ["--rollback"]:
        print("При следующем запуске откроется версия", rollback())
    else:
        program = application(installed()["current"]) / "main.py"
        os.execv("/usr/bin/python3", ["/usr/bin/python3", "-IB", str(program), *sys.argv[1:]])
