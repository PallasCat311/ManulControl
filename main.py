#!/usr/bin/python3
"""Manul Control — мониторинг ThinkPad и управление охлаждением."""
import argparse
import json
from pathlib import Path
import sys
import time

APPDIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APPDIR / "lib"))
sys.path.insert(0, str(APPDIR))
import hardware as hw


def snapshot():
    hw.metrics()  # psutil needs two samples for a CPU interval.
    time.sleep(.25)
    return {**hw.metrics(), "root": hw.storage(), "sensors": hw.sensors(), "power": hw.power(),
            "graphics": hw.gpu_runtime(hw.display_devices()), "model": model(), "cpu_model": hw.cpu_model()}


def model():
    return hw.read(Path("/sys/class/dmi/id/product_version")) or hw.read(Path("/sys/class/dmi/id/product_name")) or "Linux"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--snapshot", action="store_true", help="снимок реальных показаний в JSON")
    args = parser.parse_args()
    if args.snapshot:
        print(json.dumps(snapshot(), ensure_ascii=False))
        return 0
    if args.self_test:
        from interface import QApplication, Window
        import update_dialog
        import night_palette
        app = QApplication([])
        window = Window()
        window.show()
        app.processEvents()
        window.close()
        return 0
    from interface import run
    return run()


if __name__ == "__main__":
    sys.exit(main())
