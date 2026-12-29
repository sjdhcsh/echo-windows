"""首次运行自检、中文修复提示与容错小工具。纯逻辑，可跨平台测试。

原则：出问题时一步一步告诉用户点哪里，不只甩一句英文报错；
能降级就降级（语音不行用文字、OCR 不行用 UIA），不假装成功。"""
from __future__ import annotations

import os
import time

# ---------------- 配置清洗（配置损坏/手改错类型时不崩） ----------------

_DEFAULT_CONFIG = {
    "only_find": False,
    "continuous": True,
    "preview_ms": 700,
    "voice_mode": "always",
    "return_pointer": False,
    "speak_feedback": False,
    "mic_id": "",
    "theme": "dark",
}
_VOICE_MODES = ("always", "wake", "ptt")


def default_config() -> dict:
    return dict(_DEFAULT_CONFIG)


def sanitize_config(raw) -> dict:
    """把任意来源的配置清洗成安全类型/范围；坏值回退默认值。"""
    cfg = default_config()
    if not isinstance(raw, dict):
        return cfg
    for key in ("only_find", "continuous", "return_pointer", "speak_feedback"):
        if isinstance(raw.get(key), bool):
            cfg[key] = raw[key]
    preview = raw.get("preview_ms")
    if isinstance(preview, (int, float)) and not isinstance(preview, bool):
        cfg["preview_ms"] = max(0, min(3000, int(preview)))
    if raw.get("voice_mode") in _VOICE_MODES:
        cfg["voice_mode"] = raw["voice_mode"]
    if raw.get("theme") in ("dark", "light"):
        cfg["theme"] = raw["theme"]
    if isinstance(raw.get("mic_id"), str):
        cfg["mic_id"] = raw["mic_id"][:300]
    return cfg


# ---------------- 一步一步的中文修复提示 ----------------

def repair_hints(facts: dict) -> list:
    """facts 键（缺省视为未知，不提示）：
    python_ok / deps_ok / zh_speech / microphone / ocr_zh / ocr_language /
    powershell_ok / tkinter_ok。返回给用户看的编号步骤列表。"""
    hints = []

    def add(title, steps):
        lines = [title]
        lines += [f"  {i}. {s}" for i, s in enumerate(steps, 1)]
        hints.append("\n".join(lines))

    if facts.get("python_ok") is False:
        add("【没有可用的 Python 3.10+】", [
            "先确认压缩包已经解压，不要在压缩包预览里直接双击启动文件。",
            "重新双击「Echo.bat」，它会自动安装 Python 和组件，"
            "会自动用 winget 安装 Python 3.12（需要联网）。",
            "如果自动安装失败：打开 https://www.python.org/downloads/ 下载 "
            "Python 3.12，安装时勾选「Add python.exe to PATH」。",
            "装完后关掉黑窗口，再双击启动文件。",
        ])
    if facts.get("tkinter_ok") is False:
        add("【Python 缺少界面库 tkinter】", [
            "这通常是精简版/嵌入版 Python。卸载后从 python.org 重装完整版，"
            "安装时保留默认勾选（包含 tcl/tk）。",
            "装完删除程序文件夹里的 .venv 文件夹，再双击启动文件。",
        ])
    if facts.get("deps_ok") is False:
        add("【依赖安装失败（Pillow / comtypes）】", [
            "检查网络：能打开网页吗？公司/校园网或代理可能拦 pip。",
            "关掉黑窗口，重新双击启动文件，它会自动重试安装。",
            "还失败就删掉程序文件夹里的 .venv 文件夹，再双击启动文件重建环境。",
            "仍失败时把黑窗口最后一行报错截图留好，那一行能说明是网络、"
            "权限还是杀毒软件拦截。",
        ])
    if facts.get("powershell_ok") is False:
        add("【PowerShell 不可用，语音和 OCR 桥接跑不起来】", [
            "Windows 自带 PowerShell 一般不用装；先重启电脑再试。",
            "确认没有被安全软件禁用 powershell.exe（不要直接关杀毒软件，"
            "把本程序文件夹加入信任即可）。",
            "这段时间可以先用界面输入框打文字命令，点击功能不受影响。",
        ])
    if facts.get("zh_speech") is False:
        add("【没有中文语音识别器，语音命令暂时用不了】", [
            "打开 Windows 设置 > 时间和语言 > 语音。",
            "确认已安装中文语音包；没有就点「添加语音」选中文（简体）。",
            "再打开 设置 > 时间和语言 > 语言和区域，确认中文语言包已安装。",
            "装完重启本程序，点「开始语音」。等待期间可先用文字命令。",
        ])
    if facts.get("microphone") is False:
        add("【麦克风用不了（无设备或没权限）】", [
            "打开 Windows 设置 > 隐私和安全性 > 麦克风，"
            "打开「麦克风访问」和「允许桌面应用访问麦克风」。",
            "打开 设置 > 系统 > 声音 > 输入，选对正在用的麦克风，"
            "对着它说话看音量条动不动。",
            "耳机麦克风检查插头/蓝牙连接；被其他软件独占时先关掉那个软件。",
            "弄好后重启本程序点「开始语音」；也可以先用文字命令。",
        ])
    ocr_lang = facts.get("ocr_language") or ""
    if facts.get("ocr_zh") is False or (ocr_lang and not ocr_lang.lower()
                                        .startswith("zh")):
        add("【中文 OCR 语言包缺失，屏幕文字识别会不准】"
            + (f"（当前 OCR 语言：{ocr_lang}）" if ocr_lang else ""), [
            "打开 Windows 设置 > 时间和语言 > 语言和区域。",
            "点「添加语言」选「中文（简体，中国）」，安装时勾选语言包。",
            "装完重启本程序。控件级识别（UIA）不受影响，"
            "按钮多的软件现在也能点。",
        ])
    return hints


def classify_speech_error(message: str) -> str:
    """把语音桥接的报错归类成带修复步骤的中文说明。"""
    msg = (message or "").lower()
    if "no_zh_recognizer" in msg or "中文语音识别器" in (message or ""):
        return "\n".join(repair_hints({"zh_speech": False}))
    if any(k in msg for k in ("[microphone]", "audio", "microphone",
                              "麦克风", "录音",
                              "no device", "default audio", "0x8004503a",
                              "access is denied", "拒绝访问")):
        return "\n".join(repair_hints({"microphone": False}))
    if "powershell" in msg:
        return "\n".join(repair_hints({"powershell_ok": False}))
    return ""


def ocr_language_ok(language: str) -> bool:
    return (language or "").lower().startswith("zh")


# ---------------- 失败退避（OCR/扫描反复失败时别每 2 秒重试） ----------------

class FailureBackoff:
    """连续失败后暂停一段时间再试；成功即清零。now 可注入便于测试。"""

    def __init__(self, pause_after: int = 3, pause_seconds: float = 60.0):
        self.pause_after = max(1, pause_after)
        self.pause_seconds = pause_seconds
        self.failures = 0
        self.paused_until = 0.0

    def should_try(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return now >= self.paused_until

    def note_failure(self, now: float | None = None) -> bool:
        """记录一次失败；返回 True 表示刚进入暂停期（值得提示一次）。"""
        now = time.time() if now is None else now
        self.failures += 1
        if self.failures >= self.pause_after and now >= self.paused_until:
            self.paused_until = now + self.pause_seconds
            return True
        return False

    def note_success(self):
        self.failures = 0
        self.paused_until = 0.0


# ---------------- 坐标合理性（窗口切换/拔显示器/缩放变化后防点旧坐标） ----------------

def point_in_rect(x: float, y: float, rect) -> bool:
    if not rect:
        return False
    left, top, right, bottom = rect
    return left <= x <= right and top <= y <= bottom


def candidate_still_plausible(center, virtual_rect, foreground_rect,
                              source: str = "") -> bool:
    """目标中心必须还在虚拟桌面内；非任务栏/桌面目标还应落在当前
    前台窗口范围内（窗口被移动/切换/显示器拔掉时旧坐标会落空）。"""
    cx, cy = center
    if virtual_rect and not point_in_rect(cx, cy, virtual_rect):
        return False
    if source in ("taskbar", "desktop"):
        return True
    if foreground_rect and (foreground_rect[2] - foreground_rect[0] > 0):
        # 容忍少量外扩（阴影/菜单弹出层略超出窗口边框）
        l, t, r, b = foreground_rect
        return point_in_rect(cx, cy, (l - 40, t - 40, r + 40, b + 40))
    return True


# ---------------- 临时文件清理（截图/词表残留） ----------------

def cleanup_stale_temp(directory: str, prefixes=("screenhelper_ocr_", "screenhelper_targets_"),
                       max_age_seconds: float = 3600.0,
                       now: float | None = None) -> int:
    """删掉自己留下的过期临时文件（崩溃时没来得及删的 OCR 截图等）。
    只删指定前缀，绝不碰其他文件。返回删除数量。"""
    now = time.time() if now is None else now
    removed = 0
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    for name in names:
        if not name.startswith(prefixes):
            continue
        path = os.path.join(directory, name)
        try:
            if os.path.isfile(path) and now - os.path.getmtime(path) \
                    > max_age_seconds:
                os.remove(path)
                removed += 1
        except OSError:
            continue
    return removed
