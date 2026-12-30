"""自动更新：从 GitHub 公开仓库拉新版，覆盖本地文件后重启。

只更新程序文件，不碰用户配置和 Key（都在 LOCALAPPDATA，不在程序目录）。
"""
import io
import time
import os
import shutil
import urllib.request
import zipfile

REPO = "sjdhcsh/echo-windows"
VERSION_URL = f"https://api.github.com/repos/{REPO}/contents/Echo/version.txt?ref=main"
ZIP_URL = f"https://codeload.github.com/{REPO}/zip/refs/heads/main"
SKIP = {"echo-start.log"}


def local_version(app_dir):
    try:
        with open(os.path.join(app_dir, "version.txt"),
                  encoding="utf-8") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return 0


def remote_version(timeout=8):
    req = urllib.request.Request(
        VERSION_URL,
        headers={"User-Agent": "Echo-Updater",
                 "Accept": "application/vnd.github.raw+json",
                 "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return int(r.read().decode("utf-8").strip())


def apply_update(app_dir, timeout=60):
    """下载仓库 zip，把 Echo/ 下文件覆盖到 app_dir。返回新版本号。"""
    req = urllib.request.Request(
        ZIP_URL, headers={"User-Agent": "Echo-Updater"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    zf = zipfile.ZipFile(io.BytesIO(data))
    prefix = None
    for name in zf.namelist():
        if name.endswith("/Echo/version.txt"):
            prefix = name[: -len("version.txt")]
            break
    if not prefix:
        raise RuntimeError("更新包结构不对")
    new_ver = int(zf.read(prefix + "version.txt").decode().strip())
    for name in zf.namelist():
        if not name.startswith(prefix) or name.endswith("/"):
            continue
        rel = name[len(prefix):]
        if rel in SKIP or "__pycache__" in rel:
            continue
        dest = os.path.join(app_dir, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with zf.open(name) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)
    return new_ver
