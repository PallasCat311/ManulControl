"""Read-only Linux telemetry. Values that the kernel does not export remain None."""
from pathlib import Path

import os
import select
import socket
import subprocess
import sys
import tempfile
import time

import psutil


def read(path):
    try:
        return path.read_text().strip() or None
    except (OSError, UnicodeError):
        return None


def number(path):
    try:
        return int(read(path))
    except (TypeError, ValueError):
        return None


def package_zone(root=Path("/sys/class/powercap")):
    # Prefer MSR over MMIO. Both may describe the same physical package.
    for driver in ("intel-rapl", "intel-rapl-mmio", "amd-rapl"):
        for zone in sorted(root.glob(driver + ":*")):
            if zone.name.count(":") == 1 and read(zone / "name") == "package-0":
                return zone
    return None


class PackagePower:
    """Average watts between monotonic samples of the package energy counter."""
    def __init__(self, zone):
        self.zone = zone
        self.limit = number(zone / "max_energy_range_uj") if zone else None
        self.previous = None

    def sample(self):
        return self.measure(number(self.zone / "energy_uj") if self.zone else None, time.monotonic())

    def measure(self, energy, now):
        previous = self.previous
        self.previous = None
        if energy is None or energy < 0 or (self.limit and energy > self.limit):
            return None
        self.previous = (energy, now)
        if previous is None:
            return None
        old, then = previous
        elapsed = now - then
        if not 0 < elapsed <= 4:
            return None
        delta = energy - old
        if delta < 0:
            if not self.limit or old < self.limit * .9 or energy > self.limit * .1:
                return None
            delta += self.limit
        watts = delta / (elapsed * 1_000_000)
        return watts if watts <= 2000 else None


POWER_HELPER = Path("/usr/local/lib/manul-control/power.py")
UNITS = Path("/etc/systemd/system")


def power_socket(uid):
    return f"/run/manul-power-{uid}.sock"


def power_units(uid):
    name = f"manul-power-{uid}"
    return {name + ".socket": f"""[Unit]
Description=Manul Control CPU power socket for UID {uid}

[Socket]
ListenStream={power_socket(uid)}
SocketUser={uid}
SocketMode=0600
Accept=yes
MaxConnections=8
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
""", name + "@.service": f"""[Unit]
Description=Manul Control CPU power measurement

[Service]
ExecStart=/usr/bin/python3 -IB {POWER_HELPER} serve
StandardInput=socket
StandardOutput=socket
StandardError=journal
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_UNIX
RestrictSUIDSGID=yes
LockPersonality=yes
"""}


def serve_power(stream, meter):
    # One connection per window. Never accept commands or expose raw energy samples.
    while True:
        watts = meter.sample()
        message = "-" if watts is None else f"{watts:.1f}"
        try:
            stream.sendall((message + "\n").encode("ascii"))
            if select.select([stream], [], [], 1)[0]:
                return
        except OSError:
            return


class PowerClient:
    def __init__(self, path):
        self.path = path
        self.stream = None
        self.buffer = b""
        self.last = 0
        self.watts = None
        self.retry = 0

    def close(self):
        if self.stream is not None:
            self.stream.close()
        self.stream = None
        self.buffer = b""
        self.watts = None

    def poll(self):
        now = time.monotonic()
        if now < self.retry:
            return None
        try:
            if self.stream is None:
                self.stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.stream.setblocking(False)
                self.stream.connect(self.path)
                self.last = now
            try:
                data = self.stream.recv(4096)
            except BlockingIOError:
                data = None
            if data == b"" or now - self.last > 5:
                raise ConnectionError
            if data:
                self.buffer += data
                if len(self.buffer) > 8192:
                    raise ValueError
                *lines, self.buffer = self.buffer.split(b"\n")
                if lines:
                    self.last = now
                    self.watts = None if lines[-1] == b"-" else float(lines[-1])
            return self.watts
        except (OSError, ValueError):
            self.close()
            self.retry = now + 3
            return None


def setup_power(remove=False):
    uid = int(os.environ["PKEXEC_UID"])
    if uid <= 0 or os.geteuid() != 0:
        raise RuntimeError("Запустите настройку через Polkit из обычного профиля.")
    units = power_units(uid)
    unit = f"manul-power-{uid}.socket"

    def ctl(*args):
        subprocess.run(["/usr/bin/systemctl", *args], check=True)

    if remove:
        ctl("disable", "--now", unit)
        for name in units:
            (UNITS / name).unlink(missing_ok=True)
        ctl("daemon-reload")
        if not any(UNITS.glob("manul-power-*.socket")):
            POWER_HELPER.unlink(missing_ok=True)
        return
    zone = package_zone()
    if not zone or number(zone / "energy_uj") is None:
        raise RuntimeError("Счётчик энергии процессора недоступен.")
    POWER_HELPER.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    for folder in (POWER_HELPER.parent, *POWER_HELPER.parent.parents, UNITS, *UNITS.parents):
        if folder.resolve() != folder or folder.stat().st_uid or folder.stat().st_mode & 0o022:
            raise RuntimeError(f"Проверьте права на {folder}")
    files = {POWER_HELPER: Path(__file__).read_bytes()}
    files.update({UNITS / name: text.encode() for name, text in units.items()})
    for dest, data in files.items():
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            tmp.write(data)
            os.fchmod(tmp.fileno(), 0o644)
        os.replace(tmp.name, dest)
    ctl("daemon-reload")
    ctl("enable", "--now", unit)


def cpu_model():
    for line in (read(Path("/proc/cpuinfo")) or "").splitlines():
        if line.startswith("model name"):
            return line.partition(":")[2].strip().replace("(R)", "").replace("(TM)", "").split(" @")[0]
    return None


def metrics():
    ram = psutil.virtual_memory()
    return {"cpu": psutil.cpu_percent(interval=None), "mem_total": ram.total,
            "mem_available": ram.available, "mem_percent": ram.percent}


def storage(root="/"):
    try:
        volume = psutil.disk_usage(root)
        return {"used": volume.used, "total": volume.total, "free": volume.free, "percent": volume.percent}
    except OSError:
        return None


def sensors(sys=Path("/sys")):
    package = None
    thinkpad_cpu = None
    cores = []
    rpm = None
    for chip in (sys / "class/hwmon").glob("hwmon*"):
        name = read(chip / "name")
        if name not in ("coretemp", "thinkpad", "k10temp", "zenpower"):
            continue
        if name == "thinkpad":
            rpm = number(chip / "fan1_input")
        for label_path in chip.glob("temp*_label"):
            label = read(label_path) or ""
            if name == "thinkpad" and label != "CPU":
                continue
            value = number(label_path.with_name(label_path.name.replace("_label", "_input")))
            if value is None:
                continue
            value /= 1000
            if name == "coretemp" and label.startswith("Package id"):
                package = value
            elif name in ("k10temp", "zenpower") and label in ("Tctl", "Tdie"):
                package = value if package is None else max(package, value)
            elif name == "coretemp" and label.startswith("Core "):
                cores.append((label, value))
            elif name == "thinkpad":
                thinkpad_cpu = value
    return {"cpu_c": package if package is not None else thinkpad_cpu,
            "cores": sorted(cores), "fan_rpm": rpm if rpm is not None and rpm >= 0 else None}


def wear_percent(path):
    for unit in ("energy", "charge"):
        full = number(path / f"{unit}_full")
        design = number(path / f"{unit}_full_design")
        if full is not None and full > 0 and design is not None and design > 0:
            return max(0.0, 100 * (design - full) / design)
    return None


def power(sys=Path("/sys")):
    supplies = sys / "class/power_supply"
    batteries, mains = [], []
    for path in sorted(supplies.glob("*")):
        kind = read(path / "type")
        if kind == "Mains":
            online = number(path / "online")
            if online in (0, 1):
                mains.append(bool(online))
        if kind != "Battery" or read(path / "scope") == "Device" or number(path / "present") == 0:
            continue
        percent = number(path / "capacity")
        energy = number(path / "energy_now")
        full = number(path / "energy_full")
        if percent is None:
            now, maximum = energy, full
            if now is None or not maximum:
                now, maximum = number(path / "charge_now"), number(path / "charge_full")
            if now is not None and maximum and maximum > 0:
                percent = round(100 * now / maximum)
        batteries.append({"name": path.name, "wear_percent": wear_percent(path), "status": read(path / "status"),
                          "percent": percent if percent is not None and 0 <= percent <= 100 else None,
                          "energy_wh": None if energy is None else energy / 1e6,
                          "full_wh": None if full is None else full / 1e6})
    return {"ac": any(mains) if mains else None, "batteries": batteries}


def display_devices(sys=Path("/sys")):
    # PCI IDs from these T480 configurations. Unknown hardware keeps its actual PCI IDs.
    names = {("0x8086", "0x5917"): "Intel UHD Graphics 620",
             ("0x10de", "0x1d10"): "NVIDIA GeForce MX150",
             ("0x10de", "0x1d12"): "NVIDIA GeForce MX150"}
    cards = []
    for dev in sorted((sys / "bus/pci/devices").glob("*")):
        if not (read(dev / "class") or "").startswith("0x03"):
            continue
        vendor, device = read(dev / "vendor"), read(dev / "device")
        fallback = f"PCI {vendor or '?'} · {device or '?'}"
        driver = (dev / "driver").resolve().name if (dev / "driver").is_symlink() else None
        cards.append({"address": dev.name, "name": names.get((vendor, device), fallback),
                      "vendor": vendor, "driver": driver})
    return cards


def gpu_runtime(cards, sys=Path("/sys")):
    result = []
    for card in cards:
        path = sys / "bus/pci/devices" / card["address"]
        if path.exists():
            result.append({**card, "runtime": read(path / "power/runtime_status")})
    return result


def nvidia_args(card):
    if card and card["vendor"] == "0x10de" and card["runtime"] == "active" and card["driver"] == "nvidia":
        return ["--id=" + card["address"], "--query-gpu=utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits"]
    return None

if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        with socket.socket(fileno=0) as stream:
            serve_power(stream, PackagePower(package_zone()))
    elif sys.argv[1:] in (["setup-power"], ["remove-power"]):
        setup_power(sys.argv[1] == "remove-power")
    else:
        raise SystemExit(2)
