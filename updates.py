"""GitHub Releases client. Run in a separate process to keep sensor polling responsive."""
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from install import FILES, install
from launcher import installed, rollback, version_number

REPO = "PallasCat311/ManulControl"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
VERSION = (HERE / "VERSION").read_text().strip()


def download(url, limit):
    request = Request(url, headers={"User-Agent": f"ManulControl/{VERSION}"})
    with urlopen(request, timeout=20) as response:
        if not response.url.startswith("https://"):
            raise ValueError("Ожидалось защищённое соединение HTTPS.")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Размер ответа превышает допустимый.")
    return data


def latest():
    release = json.loads(download(LATEST, 2_000_000))
    version = release["tag_name"].removeprefix("v")
    version_number(version)
    if release.get("draft") or release.get("prerelease") or release["tag_name"] != "v" + version:
        raise ValueError("Ожидался стабильный выпуск.")
    if version_number(version) <= version_number(VERSION):
        return None
    name = f"ManulControl-{version}.tar.gz"
    url = f"https://github.com/{REPO}/releases/download/v{version}/{name}"
    for asset in release["assets"]:
        if asset["name"] == name and asset["browser_download_url"] == url:
            digest = asset.get("digest") or ""
            if re.fullmatch("sha256:[0-9a-f]{64}", digest):
                return version, url, digest[7:]
    raise ValueError("В выпуске отсутствует архив с контрольной суммой SHA‑256.")


def unpack(data, version, digest, folder):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Контрольная сумма архива не совпала.")
    prefix = f"ManulControl-{version}/"
    found = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            name = member.name.removeprefix(prefix)
            if name not in FILES or member.name != prefix + name:
                continue
            if name in found or not member.isfile() or not 0 < member.size <= 2_000_000:
                raise ValueError("Некорректный файл в архиве.")
            with archive.extractfile(member) as stream:
                (folder / name).write_bytes(stream.read())
            found.add(name)
    if found != set(FILES) or (folder / "VERSION").read_text().strip() != version:
        raise ValueError("Архив неполный или номер версии не совпадает.")


def command(args):
    state = installed()
    if state["current"] != VERSION:
        raise RuntimeError("Версия уже изменилась. Откройте приложение заново.")
    if args == ["rollback"]:
        return {"activated": rollback(VERSION)}
    release = latest()
    if args == ["check"]:
        return {"available": release[0] if release else None}
    if not release or args != ["install", release[0]]:
        raise ValueError("Список выпусков изменился. Повторите проверку.")
    version, url, digest = release
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        unpack(download(url, 16_000_000), version, digest, folder)
        return {"activated": install(folder, expected=VERSION)}


if __name__ == "__main__":
    try:
        result = command(sys.argv[1:])
    except HTTPError as error:
        result = {"error": f"GitHub вернул HTTP {error.code}. Повторите позже."}
    except (URLError, TimeoutError):
        result = {"error": "Нет связи с GitHub. Проверьте подключение и повторите попытку."}
    except Exception as error:
        result = {"error": str(error)}
    print(json.dumps(result))
