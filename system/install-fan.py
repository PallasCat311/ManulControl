#!/usr/bin/python3
"""Optional, one-time installation for the local ThinkPad user."""
import json
import os
from pathlib import Path
import pwd
import subprocess
import tempfile


def run(*args):
    subprocess.run(args, check=True)


def main():
    uid = os.getuid()
    if not uid:
        raise SystemExit("Запустите скрипт от обычного пользователя. Он сам вызовет sudo.")
    if not Path("/proc/acpi/ibm/fan").exists():
        raise SystemExit("Интерфейс вентилятора ThinkPad не найден.")
    source = Path(__file__).resolve().parent
    user = pwd.getpwuid(uid).pw_name
    policy = source / "ru.pallascad.manulcontrol.fan.policy"
    template = (source / "49-manul-control-fan.rules.in").read_text()
    with tempfile.TemporaryDirectory() as temp:
        helper = Path(temp) / "set-fan"
        rule = Path(temp) / f"49-manul-control-fan-{uid}.rules"
        rule.write_text(template.replace("@USER@", json.dumps(user)))
        run("/usr/bin/cc", "-O2", "-Wall", "-Wextra", source / "set-fan.c", "-o", helper)
        print(f"Разрешаем три режима вентилятора пользователю {user} в активном локальном сеансе.", flush=True)
        run("/usr/bin/sudo", "install", "-D", "-m", "755", helper, "/usr/local/lib/manul-control/set-fan")
        run("/usr/bin/sudo", "install", "-m", "644", policy, "/usr/share/polkit-1/actions/")
        run("/usr/bin/sudo", "install", "-m", "644", rule, "/etc/polkit-1/rules.d/")


if __name__ == "__main__":
    main()
