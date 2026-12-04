"""ThinkPad diagnostics and independent fan supervisor. Uses only the standard library.

Keep this file self-contained: the 6.3 updater installs a fixed list of files.
The administrator installs a private, root-owned copy for systemd.
"""
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import pwd
import select
import socket
import subprocess
import sys
import tempfile
import time

FAN = Path("/proc/acpi/ibm/fan")
MODULE = Path("/sys/module/thinkpad_acpi")
DRIVER = MODULE / "parameters/fan_control"
HWMON = Path("/sys/class/hwmon")
DMI = Path("/sys/class/dmi/id")
SYSTEM = Path("/usr/local/lib/manul-control")
HELPER = SYSTEM / "set-fan"
GUARD = SYSTEM / "guard.py"
ACTION = "ru.pallascad.manulcontrol.fan.set-mode"
POLICY = Path("/usr/share/polkit-1/actions/ru.pallascad.manulcontrol.fan.policy")
RULES = Path("/etc/polkit-1/rules.d")
REBOOT = Path("/run/manul-control-fan-reboot-required")
LAST = Path("/run/manul-control-fan-last")
UNIT = "manul-control-fan.service"
PYTHON = "/usr/bin/python3"
HEARTBEAT = 5
LIMIT = 90
MODES = {"auto": "Автоматический", "7": "Штатный максимум", "full-speed": "Полные обороты"}


def read(path):
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return ""


def model():
    def field(name):
        value = read(DMI / name)
        if value.lower() in ("none", "unknown", "default string", "system product name",
                             "system version", "to be filled by o.e.m.", "not specified", "1.0"):
            return ""
        return value
    version, name = field("product_version"), field("product_name")
    if "thinkpad" in version.lower():
        return version
    return name or version or field("board_name") or field("sys_vendor") or "Linux"


@dataclass
class FanState:
    level: str = ""
    rpm: int | None = None
    supports_levels: bool = False
    full_speed: str = ""


def read_fan():
    state = FanState()
    for line in read(FAN).splitlines():
        key, _, value = line.partition(":")
        value = value.strip()
        if key.strip() == "level":
            state.level = "full-speed" if value == "disengaged" else value
        elif key.strip() == "speed" and value.isdecimal():
            state.rpm = int(value)
        elif key.strip() == "commands" and value.startswith("level "):
            state.supports_levels = "auto" in value and "0-7" in value
            if "full-speed" in value:
                state.full_speed = "full-speed"
            elif "disengaged" in value:
                state.full_speed = "disengaged"
    return state


def needs_reboot():
    return REBOOT.exists() or (read(DRIVER) == "N" and Path("/run/pallasfan-reboot-required").exists())


def helper_ready():
    return (os.access(HELPER, os.X_OK) and POLICY.is_file() and GUARD.is_file()
            and read(GUARD) == read(Path(__file__)))


def thermal():
    """Use the hottest CPU reading and the lowest reported critical threshold."""
    temperatures = []
    limits = [LIMIT]
    for chip in HWMON.glob("hwmon*"):
        kind = read(chip / "name")
        if kind not in ("coretemp", "thinkpad", "k10temp", "zenpower"):
            continue
        for label in chip.glob("temp*_label"):
            name = read(label)
            if not name.startswith(("Package id", "Core ", "Tctl", "Tdie")) and name != "CPU":
                continue
            stem = label.name.removesuffix("label")
            value = read(chip / (stem + "input"))
            if not value.isdecimal() or not 0 < int(value) <= 150000:
                raise RuntimeError(f"Недоступен датчик {name}.")
            temperatures.append(int(value) / 1000)
            critical = read(chip / (stem + "crit"))
            if critical.isdecimal() and 30000 <= int(critical) <= 150000:
                limits.append(int(critical) / 1000 - 10)
    if not temperatures:
        raise RuntimeError("Нет достоверной температуры процессора.")
    return max(temperatures), min(limits)


def safe_temperature():
    current, limit = thermal()
    if current >= limit:
        raise RuntimeError(f"Температура {current:g} °C достигла порога {limit:g} °C.")
    return current, limit


def write_level(mode):
    if mode not in ("auto", "7", "full-speed", "disengaged"):
        raise ValueError("Неизвестный режим.")
    data = f"level {mode}\n".encode("ascii")
    fd = os.open(FAN, os.O_WRONLY | os.O_NOFOLLOW)
    try:
        if os.write(fd, data) != len(data):
            raise OSError("Драйвер принял команду не полностью.")
    finally:
        os.close(fd)


def restore():
    for _ in range(3):
        try:
            write_level("auto")
        except OSError:
            pass
        time.sleep(.25)
        if read_fan().level == "auto":
            return
    raise RuntimeError("АВАРИЯ. Контроллер не подтвердил автоматический режим. Проверьте охлаждение.")


def boottime():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def notify_watchdog():
    address = os.environ["NOTIFY_SOCKET"]
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(b"WATCHDOG=1", address)


def monitor(mode):
    if mode not in ("7", "full-speed"):
        raise ValueError("Неверный ручной режим.")
    start = last = boottime()
    stopped_since = None
    active = False
    while True:
        ready, _, _ = select.select([0], [], [], 1)
        now = boottime()
        if now - last >= HEARTBEAT:
            raise RuntimeError("Окно не отвечает или ноутбук вышел из сна.")
        if ready:
            data = os.read(0, 256)
            if not data:
                if not active:
                    raise RuntimeError("Для ручного режима откройте Manul Control 6.4 или новее.")
                return
            if data.strip(b"."):
                raise RuntimeError("Ошибка связи с окном.")
            last = now
        notify_watchdog()
        if not active and not ready:
            continue
        safe_temperature()
        state = read_fan()
        if not active:
            command = state.full_speed if mode == "full-speed" else mode
            if not state.supports_levels or not command:
                raise RuntimeError("Драйвер не поддерживает выбранный режим.")
            write_level(command)
            active = True
            start = now
            continue
        if now - start >= 2 and state.level != mode:
            raise RuntimeError("Режим изменился или контроллер не подтвердил переключение.")
        if state.rpm is not None and state.rpm > 0:
            stopped_since = None
        elif stopped_since is None:
            stopped_since = now
        elif now - stopped_since >= 10:
            raise RuntimeError("В течение 10 с нет подтверждения вращения вентилятора.")


def record(message):
    atomic(LAST, f"{datetime.now():%d.%m %H:%M:%S} · {message}\n".encode())


def supervise(mode):
    try:
        try:
            monitor(mode)
        finally:
            restore()
    except Exception as exc:
        record(str(exc))
        raise


def post_stop():
    try:
        restore()
    except Exception as exc:
        record(str(exc))
        raise
    result = os.environ.get("SERVICE_RESULT", "")
    if result in ("watchdog", "signal", "core-dump", "timeout", "oom-kill"):
        record(f"Служба остановлена ({result}). Автоматический режим подтверждён.")


def command(mode):
    if mode not in MODES:
        raise ValueError("Недопустимый режим.")
    if mode == "auto":
        # Stop a running lease even when another window owns it.
        subprocess.run(["/usr/bin/systemctl", "stop", UNIT], stderr=subprocess.DEVNULL)
        restore()
        return
    guard = [PYTHON, "-IB", str(GUARD)]
    stop = " ".join([*guard, "post-stop"])
    args = ["/usr/bin/systemd-run", "--quiet", "--pipe", "--wait", "--collect", "--unit=" + UNIT,
            "--service-type=exec", "--property=WatchdogSec=8s", "--property=TimeoutAbortSec=1s",
            "--property=TimeoutStopSec=3s", "--property=LimitCORE=0", "--property=Restart=no",
            "--property=ExecStopPost=" + stop,
            *guard, "monitor", mode]
    os.execv(args[0], args)


def atomic(path, data, mode=0o644):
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


def configure_driver():
    import platform
    kernel = platform.release()
    if not Path("/boot", "initrd.img-" + kernel).is_file():
        raise RuntimeError("Не найден загрузочный образ текущего ядра.")
    options = Path("/etc/modprobe.d/99-manul-control-fan.conf")
    legacy = Path("/etc/modprobe.d/99-pallasfan.conf")
    if legacy.exists() and not options.exists():
        options = legacy
    changes = {options: "options thinkpad_acpi fan_control=1"}
    if not MODULE.exists():
        subprocess.run(["/usr/sbin/modinfo", "thinkpad_acpi"], check=True, stdout=subprocess.DEVNULL)
        changes[Path("/etc/modules-load.d/manul-control-fan.conf")] = "thinkpad_acpi"
    created = []
    try:
        for path, setting in changes.items():
            if path.is_symlink() or (path.exists() and read(path) != setting):
                raise RuntimeError(f"Проверьте существующие параметры в {path}.")
            if not path.exists():
                atomic(path, (setting + "\n").encode())
                created.append(path)
        subprocess.run(["/usr/sbin/update-initramfs", "-u", "-k", kernel], check=True)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    atomic(REBOOT, b"1\n")


def setup():
    import fcntl
    uid = int(os.environ["PKEXEC_UID"])
    if uid <= 0:
        raise RuntimeError("Запустите настройку из обычного пользовательского сеанса.")
    user = pwd.getpwuid(uid).pw_name
    if not Path("/run/systemd/system").is_dir() or not os.access("/usr/bin/systemd-run", os.X_OK):
        raise RuntimeError("Для независимой защиты вентилятора необходим systemd.")
    if not FAN.exists() and "thinkpad" not in model().lower():
        raise RuntimeError("Не обнаружен совместимый ThinkPad.")
    if MODULE.exists() and not FAN.exists() and read(DRIVER) != "N":
        raise RuntimeError("Драйвер загружен, но интерфейс вентилятора недоступен.")
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    policy = f"""<?xml version="1.0"?>
<policyconfig>
  <action id="{ACTION}">
    <description>Manul Control · ThinkPad fan</description>
    <message>Change the ThinkPad fan mode</message>
    <message xml:lang="ru">Изменить режим вентилятора ThinkPad</message>
    <defaults><allow_any>no</allow_any><allow_inactive>no</allow_inactive><allow_active>no</allow_active></defaults>
    <annotate key="org.freedesktop.policykit.exec.path">{HELPER}</annotate>
  </action>
</policyconfig>
"""
    rule = f"""polkit.addRule(function(action, subject) {{
    if (action.id === "{ACTION}" && subject.user === {json.dumps(user)}
        && subject.local && subject.active) return polkit.Result.YES;
}});
"""
    wrapper = f'#!/bin/sh\nexec {PYTHON} -IB {GUARD} command "$@"\n'
    with open("/run/manul-control-setup.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        SYSTEM.mkdir(mode=0o755, parents=True, exist_ok=True)
        for folder in (SYSTEM, SYSTEM.parent, SYSTEM.parent.parent, POLICY.parent, RULES):
            if folder.resolve() != folder or folder.stat().st_uid or folder.stat().st_mode & 0o022:
                raise RuntimeError(f"Проверьте владельца и права {folder}.")
        if subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", UNIT]).returncode == 0:
            raise RuntimeError("Сначала выберите автоматический режим.")
        if read(DRIVER) == "N" or not MODULE.exists():
            configure_driver()
        elif read_fan().level != "auto":
            restore()
        atomic(GUARD, Path(__file__).read_bytes())
        atomic(HELPER, wrapper.encode(), 0o755)
        atomic(POLICY, policy.encode())
        atomic(RULES / f"49-manul-control-fan-{uid}.rules", rule.encode())


def main(args):
    if os.geteuid() != 0:
        raise RuntimeError("Операция требует системного помощника.")
    if args == ["setup"]:
        setup()
    elif args == ["post-stop"]:
        post_stop()
    elif len(args) == 2 and args[0] == "command":
        command(args[1])
    elif len(args) == 2 and args[0] == "monitor":
        supervise(args[1])
    else:
        raise ValueError("Недопустимая команда.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception as error:
        print(error, file=sys.stderr)
        sys.exit(1)
