"""网上找图片：多来源搜索图片直链并下载。纯标准库，无需 API Key。

来源依次尝试：必应图片、DuckDuckGo 图片、Openverse（CC 图片）。
任一来源拿到结果即返回；全部失败返回空列表，由上层兜底打开浏览器搜索页。
"""
from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
import urllib.request
from . import net

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_MAX_BYTES = 15 * 1024 * 1024


def _get(url: str, timeout: float = 12.0) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Accept": "text/html,application/json,image/*,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with net.urlopen(req, timeout=timeout) as resp:
        return resp.read(_MAX_BYTES + 1)


def _dedupe(urls, limit):
    seen, out = set(), []
    for u in urls:
        u = html.unescape(u).strip()
        if u.startswith("http") and u not in seen:
            seen.add(u)
            out.append(u)
            if len(out) >= limit:
                break
    return out


def _bing(query: str, limit: int):
    urls = []
    for host in ("cn.bing.com", "www.bing.com"):
        try:
            page = _get(f"https://{host}/images/search?q="
                        + urllib.parse.quote(query)
                        + "&form=HDRSC2&first=1").decode("utf-8", "ignore")
        except Exception:
            continue
        urls += re.findall(r'murl&quot;:&quot;(https?://.+?)&quot;', page)
        urls += re.findall(r'"murl":"(https?://[^"]+)"', page)
        if urls:
            break
    return _dedupe(urls, limit)


def _duckduckgo(query: str, limit: int):
    page = _get("https://duckduckgo.com/?q=" + urllib.parse.quote(query)
                + "&iax=images&ia=images").decode("utf-8", "ignore")
    m = re.search(r'vqd=["\']?([\d-]+)', page)
    if not m:
        return []
    data = _get("https://duckduckgo.com/i.js?l=zh-cn&o=json&q="
                + urllib.parse.quote(query) + "&vqd=" + m.group(1))
    results = json.loads(data.decode("utf-8", "ignore")).get("results", [])
    return _dedupe([r.get("image", "") for r in results], limit)


def _openverse(query: str, limit: int):
    data = _get("https://api.openverse.org/v1/images/?q="
                + urllib.parse.quote(query) + f"&page_size={limit}")
    results = json.loads(data.decode("utf-8", "ignore")).get("results", [])
    return _dedupe([r.get("url", "") for r in results], limit)


def search_images(query: str, limit: int = 12):
    """返回图片直链列表（可能为空）。"""
    for fn in (_bing, _duckduckgo, _openverse):
        try:
            urls = fn(query, limit)
        except Exception:
            urls = []
        if urls:
            return urls
    return []


def download_image(url: str, dest: str) -> bool:
    """下载图片到 dest；过大或不是图片返回 False。"""
    try:
        data = _get(url, timeout=20.0)
    except Exception:
        return False
    if not data or len(data) > _MAX_BYTES:
        return False
    # 文件头粗检：JPEG/PNG/GIF/WebP/BMP
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
            or data[:6] in (b"GIF87a", b"GIF89a")
            or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
            or data[:2] == b"BM"):
        return False
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(data)
    return True
