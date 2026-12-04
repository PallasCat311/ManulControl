#!/usr/bin/python3
"""Build the Mint 22 amd64 package without running maintainer scripts or using sudo."""
import argparse
import gzip
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
from install import FILES
from launcher import version_number

QT = "https://download.qt.io/archive/qt/6.8/6.8.3/submodules/"
PYSIDE = "https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.8.3-src/"
NOTICES = {
    QT + "qtbase-everywhere-src-6.8.3.tar.xz": "56001b905601bb9023d399f3ba780d7fa940f3e4861e496a7c490331f49e0b80",
    QT + "qtsvg-everywhere-src-6.8.3.tar.xz": "35eb516460f00f264eb504baa253432384351cf23fb9980a5857190e8deef438",
    PYSIDE + "pyside-setup-everywhere-src-6.8.3.tar.xz": "d2c896f7f1a6a7ea4c9f98cfe317272fd139703ddf612b86999f09e48aeef0e6",
    "https://raw.githubusercontent.com/unicode-org/icu/release-73-2/icu4c/LICENSE":
        "f3005e195ff74d8812cc1f182a1c446fab678d70a10e3dada497585befee5416",
}
DEPENDENCIES = (
    "python3 (>= 3.10)", "python3 (<< 3.14)", "python3-psutil", "ca-certificates",
    "pkexec", "polkitd", "systemd", "libc6 (>= 2.28)", "libstdc++6", "libgcc-s1",
    "libgl1", "libegl1", "libglx0", "libglib2.0-0t64", "libdbus-1-3", "libfontconfig1",
    "libfreetype6", "libpng16-16t64", "libx11-6", "libx11-xcb1", "libxkbcommon0",
    "libxkbcommon-x11-0", "libxcb1", "libxcb-glx0", "libxcb-cursor0", "libxcb-icccm4", "libxcb-image0",
    "libxcb-keysyms1", "libxcb-randr0", "libxcb-render-util0", "libxcb-render0",
    "libxcb-shape0", "libxcb-shm0", "libxcb-sync1", "libxcb-xfixes0", "libxcb-xkb1",
    "libzstd1", "zlib1g",
)
RUNTIME = (
    "shiboken6/*.py", "shiboken6/Shiboken.abi3.so", "shiboken6/libshiboken6.abi3.so.6.8",
    "PySide6/*.py", "PySide6/support/*.py", "PySide6/libpyside6.abi3.so.6.8",
    "PySide6/QtCore.abi3.so", "PySide6/QtGui.abi3.so", "PySide6/QtWidgets.abi3.so",
    "PySide6/Qt/lib/libicu*.so.73", "PySide6/Qt/lib/libQt6Core.so.6", "PySide6/Qt/lib/libQt6DBus.so.6",
    "PySide6/Qt/lib/libQt6Gui.so.6", "PySide6/Qt/lib/libQt6Widgets.so.6", "PySide6/Qt/lib/libQt6Svg.so.6",
    "PySide6/Qt/lib/libQt6XcbQpa.so.6", "PySide6/Qt/plugins/platforms/libqxcb.so",
    "PySide6/Qt/plugins/platforms/libqoffscreen.so", "PySide6/Qt/plugins/iconengines/libqsvgicon.so",
    "PySide6/Qt/plugins/imageformats/libqsvg.so", "PySide6/Qt/plugins/xcbglintegrations/*.so",
)


def copy(source, target, mode=0o644):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(mode)


def runtime(work, target, wheels):
    unpacked = work / "wheels"
    command = ["/usr/bin/python3", "-IB", "-m", "pip", "--isolated", "--disable-pip-version-check",
               "install", "--no-compile", "--no-deps", "--require-hashes", "--only-binary=:all:",
               "-r", SOURCE / "requirements.lock", "--target", unpacked]
    if wheels:
        command.extend(["--no-index", "--find-links", wheels])
    subprocess.run(command, check=True)
    for pattern in RUNTIME:
        matches = list(unpacked.glob(pattern))
        if not matches:
            raise RuntimeError(f"Missing runtime component: {pattern}")
        for file in matches:
            copy(file, target / file.relative_to(unpacked))


def notices(cache, docs):
    cache.mkdir(parents=True, exist_ok=True)
    docs.mkdir(parents=True, exist_ok=True)
    sources = []
    with (docs / "third-party.txt.gz").open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as out:
        for url, digest in NOTICES.items():
            path = cache / ("ICU-LICENSE" if url.endswith("/LICENSE") else url.split("/")[-1])
            if not path.exists():
                with urlopen(url, timeout=90) as response:
                    path.write_bytes(response.read())
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise RuntimeError(f"Source checksum mismatch: {path}")
            if path.name == "ICU-LICENSE":
                copy(path, docs / path.name)
                continue
            sources.append(url)
            with tarfile.open(path, "r|xz") as archive:
                for member in archive:
                    name = Path(member.name).name.lower()
                    if member.isfile() and name.startswith(("license", "copying", "notice", "qt_attribution.json")):
                        out.write(("\n" + member.name + "\n").encode())
                        out.write(archive.extractfile(member).read())
    for name in ("GPL-3", "LGPL-3"):
        copy(Path("/usr/share/common-licenses") / name, docs / name)
    (docs / "copyright").write_text("""Manul Control
Project and application source: https://github.com/PallasCat311/ManulControl

This application dynamically uses unmodified components of Qt, PySide6 and
Shiboken 6.8.3, copyright The Qt Company Ltd. and contributors, under LGPLv3.
See LGPL-3, GPL-3 and third-party.txt.gz in this directory. The shared libraries
in /usr/lib/manul-control/lib can be replaced with compatible modified versions.
Modification and reverse engineering for debugging such modifications are permitted.
Corresponding upstream library sources are available free of charge at:
""" + "\n".join(sources) + """
ICU 73.2: see ICU-LICENSE. Source: https://github.com/unicode-org/icu/releases/tag/release-73-2
""")


def build(args):
    version = (SOURCE / "VERSION").read_text().strip()
    version_number(version)
    if subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip() != "amd64":
        raise RuntimeError("Build on Linux Mint 22 amd64")
    os.umask(0o022)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        work = Path(temp)
        root = work / "package"
        app = root / "usr/lib/manul-control"
        for name in FILES:
            copy(SOURCE / name, app / name)
        runtime(work, app / "lib", args.wheels)
        copy(SOURCE / "packaging/manul-control", root / "usr/bin/manul-control", 0o755)
        copy(SOURCE / "icon.svg", root / "usr/share/icons/hicolor/scalable/apps/manul-control.svg")
        menu = root / "usr/share/applications/manul-control.desktop"
        menu.parent.mkdir(parents=True)
        template = (SOURCE / "manul-control.desktop.in").read_text()
        menu.write_text(template.replace('Exec=/usr/bin/python3 -IB "@ROOT@/main.py"', "Exec=/usr/bin/manul-control")
                                .replace("Icon=@ROOT@/icon.svg", "Icon=manul-control"))
        subprocess.run(["desktop-file-validate", menu], check=True)
        docs = root / "usr/share/doc/manul-control"
        notices(args.cache, docs)
        copy(SOURCE / "README.md", docs / "README.md")
        files = sorted(p for p in root.rglob("*") if p.is_file())
        size = sum((p.stat().st_size + 1023) // 1024 for p in files)
        control = root / "DEBIAN"
        control.mkdir()
        (control / "control").write_text(f"""Package: manul-control
Version: {version}-1
Section: utils
Priority: optional
Architecture: amd64
Maintainer: PallasCat311 <363178818+PallasCat311@users.noreply.github.com>
Homepage: https://github.com/PallasCat311/ManulControl
Installed-Size: {size}
Depends: {', '.join(DEPENDENCIES)}
Description: System monitor and ThinkPad fan control for Linux Mint
 Monitor CPU load, memory, storage, temperatures, battery health and graphics.
 Configure supported ThinkPad fans with automatic recovery. Includes a Russian
 graphical interface, a desktop menu entry and checks for GitHub updates.
""")
        with (control / "md5sums").open("w") as sums:
            for file in files:
                digest = hashlib.md5(file.read_bytes(), usedforsecurity=False).hexdigest()
                sums.write(f"{digest}  {file.relative_to(root)}\n")
        artifact = work / "manul-control.deb"
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "-z4", "--threads-max=2",
                        "--build", root, artifact], check=True)
        artifact.replace(args.output)
        print(args.output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheels", type=Path)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/manul-control-build")
    parser.add_argument("--output", type=Path, default=Path("ManulControl-amd64.deb"))
    build(parser.parse_args())
