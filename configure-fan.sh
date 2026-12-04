#!/bin/sh
set -eu
dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec /usr/bin/pkexec /usr/bin/python3 -IB "$dir/fan_control.py" setup
