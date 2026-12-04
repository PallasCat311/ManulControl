#!/usr/bin/python3
"""Compatibility entry point for the graphical fan setup."""
import os
from pathlib import Path

backend = Path(__file__).resolve().parents[1] / "fan_control.py"
os.execv("/usr/bin/pkexec", ["pkexec", "/usr/bin/python3", "-IB", str(backend), "setup"])
