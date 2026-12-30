"""联网：自动走 Windows 系统代理（加速器全局/系统代理模式）。"""
import os
import urllib.request


def system_proxies():
    proxies = {}
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        finally:
            winreg.CloseKey(key)
        if enable and server:
            server = str(server).strip()
            if "=" in server:
                for part in server.split(";"):
                    if "=" in part:
                        proto, addr = part.split("=", 1)
                        proxies[proto.strip()] = "http://" + addr.strip()
            elif server:
                proxies = {"http": "http://" + server,
                           "https": "http://" + server}
    except Exception:
        pass
    for name in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
        val = os.environ.get(name)
        if val:
            proxies.setdefault("https" if "https" in name.lower()
                               else "http", val)
    return proxies


def urlopen(req, timeout=30):
    proxies = system_proxies()
    if proxies:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(proxies))
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)
