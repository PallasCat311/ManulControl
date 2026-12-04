"""Read-only Linux telemetry. Values that the kernel does not export remain None."""
from pathlib import Path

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
