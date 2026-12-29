"""屏幕候选元素与目标名称的模糊匹配。纯逻辑，可跨平台测试。"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from .phonetics import phonetic_key

ALIASES = {
    "浏览器": ["microsoft edge", "edge", "google chrome", "chrome", "浏览器"],
    "网页": ["microsoft edge", "edge", "chrome"],
    "我的电脑": ["此电脑", "文件资源管理器"],
    "电脑": ["此电脑", "文件资源管理器"],
    "文件夹": ["文件资源管理器"],
    "文件": ["文件资源管理器"],
    "开始菜单": ["开始"],
    "开始": ["开始"],
    "搜索框": ["搜索"],
    "输入框": ["搜索", "文本框", "编辑"],
    "关闭窗口": ["关闭"],
    "关掉": ["关闭"],
    "最小化窗口": ["最小化"],
    "最大化窗口": ["最大化", "还原"],
    "微信": ["微信", "wechat"],
    "qq": ["qq", "腾讯qq"],
    "设置": ["设置", "settings"],
    "回收站": ["回收站"],
    "记事本": ["记事本", "notepad"],
    "计算器": ["计算器", "calculator"],
    "任务栏": ["任务栏"],
    "音量": ["扬声器", "音量", "声音"],
    "网络": ["网络", "wi-fi", "wifi", "以太网"],
    "电池": ["电池", "电源"],
    "时间": ["时钟", "时间"],
    "日历": ["日历", "时钟"],
    "钉钉": ["钉钉", "dingtalk"],
    "飞书": ["飞书", "lark"],
    "腾讯会议": ["腾讯会议"],
    "网易云音乐": ["网易云音乐"],
    "音乐": ["网易云音乐", "qq音乐", "spotify"],
    "视频": ["哔哩哔哩", "bilibili", "腾讯视频", "爱奇艺"],
    "b站": ["哔哩哔哩", "bilibili"],
    "淘宝": ["淘宝"],
    "京东": ["京东"],
    "支付宝": ["支付宝"],
    "抖音": ["抖音"],
    "小红书": ["小红书"],
    "文档": ["word", "wps文字", "文档"],
    "表格": ["excel", "wps表格"],
    "演示": ["powerpoint", "wps演示"],
    "wps": ["wps office", "wps"],
    "steam": ["steam"],
    "商店": ["microsoft store", "应用商店"],
    "应用商店": ["microsoft store"],
    "蓝牙": ["蓝牙"],
    "wifi": ["wi-fi", "wifi", "网络"],
    "输入法": ["输入法", "语言"],
}

_PUNCT = re.compile(r"[\s\-_·•|/\\()（）\[\]【】{}<>《》\"'“”‘’.,，。!！?？:：;；]+")


def normalize(s: str) -> str:
    s = (s or "").strip().lower()
    s = "".join(chr(ord(c) - 0xFEE0) if "！" <= c <= "～" else c for c in s)
    s = _PUNCT.sub("", s)
    return s


@dataclass
class Candidate:
    name: str
    x: int
    y: int
    w: int
    h: int
    source: str = "uia"
    control_type: str = ""
    automation_id: str = ""
    help_text: str = ""
    enabled: bool = True
    patterns: list = field(default_factory=list)
    hwnd: int = 0
    element: Any = None

    @property
    def center(self) -> tuple:
        return (self.x + self.w // 2, self.y + self.h // 2)

    @property
    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    def describe(self) -> str:
        cx, cy = self.center
        return f"{self.name}（{self.source}，中心 {cx},{cy}）"


def _subsequence_score(needle: str, hay: str) -> float:
    if not needle:
        return 0.0
    it = iter(hay)
    hit = 0
    for ch in needle:
        for h in it:
            if h == ch:
                hit += 1
                break
        else:
            break
    return hit / len(needle)


def score_candidate(target: str, cand: Candidate) -> float:
    t = normalize(target)
    if not t:
        return 0.0
    names = [normalize(cand.name), normalize(cand.automation_id),
             normalize(cand.help_text)]
    names = [n for n in names if n]
    if not names:
        return 0.0
    best = 0.0
    variants = [t] + [normalize(a) for a in ALIASES.get(t, [])]
    for v in variants:
        alias_penalty = 0.0 if v == t else 4.0
        v_key = phonetic_key(v)
        for n in names:
            if v == n:
                s = 100.0
            elif phonetic_key(n) == v_key and len(v) >= 2:
                s = 94.0  # 同音误识别：威新 -> 微信、却订 -> 确定
            elif n.startswith(v):
                s = 92.0
            elif v in n:
                s = 78.0 + 14.0 * (len(v) / max(len(n), 1))
            elif n in v and len(n) >= 2:
                s = 70.0 + 10.0 * (len(n) / max(len(v), 1))
            elif v_key in phonetic_key(n) and len(v) >= 2:
                s = 76.0
            else:
                ratio = difflib.SequenceMatcher(None, v, n).ratio()
                sub = _subsequence_score(v, n)
                s = max(ratio * 72.0, sub * 60.0)
            best = max(best, s - alias_penalty)
    if best <= 0:
        return 0.0
    ct = (cand.control_type or "").lower()
    if ct in ("button", "menuitem", "tabitem", "listitem", "hyperlink",
              "checkbox", "radiobutton", "splitbutton", "treeitem"):
        best += 3.0
    elif ct in ("edit", "combobox"):
        best += 2.0
    elif ct in ("text", "pane", "window", "group", "image") and cand.source == "uia":
        best -= 6.0
    if cand.patterns:
        best += 2.0
    if cand.source in ("taskbar", "desktop"):
        best += 1.0  # 打开类命令常指向任务栏/桌面图标
    if not cand.enabled:
        best -= 25.0
    if cand.area > 900_000:
        best -= 10.0
    elif cand.area > 300_000:
        best -= 4.0
    if cand.w < 8 or cand.h < 8:
        best -= 5.0  # 太小的元素多半是装饰/分隔线
    return max(0.0, min(108.0, best))


def candidate_bounds(candidates: list) -> tuple:
    """候选集合的外接矩形 (l, t, r, b)，用于位置词判断。"""
    if not candidates:
        return (0, 0, 0, 0)
    return (min(c.x for c in candidates), min(c.y for c in candidates),
            max(c.x + c.w for c in candidates),
            max(c.y + c.h for c in candidates))


def position_label(cand: Candidate, bounds: tuple) -> str:
    """候选在画面中的大致方位，如 左上/右下/中间，给重名列表用。"""
    l, t, r, b = bounds
    if r - l <= 0 or b - t <= 0:
        return ""
    cx, cy = cand.center
    fx = (cx - l) / (r - l)
    fy = (cy - t) / (b - t)
    horiz = "左" if fx < 0.36 else ("右" if fx > 0.64 else "中")
    vert = "上" if fy < 0.36 else ("下" if fy > 0.64 else "中")
    if horiz == "中" and vert == "中":
        return "中间"
    if vert == "中":
        return horiz + "边"
    if horiz == "中":
        return vert + "边"
    return horiz + vert


def _position_bonus(cand: Candidate, position: str, bounds: tuple) -> float:
    if not position:
        return 0.0
    l, t, r, b = bounds
    if r - l <= 0 or b - t <= 0:
        return 0.0
    cx, cy = cand.center
    fx = (cx - l) / (r - l)
    fy = (cy - t) / (b - t)
    want = {
        "top-left": (0.0, 0.0), "top-right": (1.0, 0.0),
        "bottom-left": (0.0, 1.0), "bottom-right": (1.0, 1.0),
        "center": (0.5, 0.5), "top": (None, 0.0), "bottom": (None, 1.0),
        "left": (0.0, None), "right": (1.0, None),
    }.get(position)
    if want is None:
        return 0.0
    dist = 0.0
    if want[0] is not None:
        dist += abs(fx - want[0])
    if want[1] is not None:
        dist += abs(fy - want[1])
    # 位置越吻合加分越多；明确说反了（dist 大）则扣分
    return 14.0 - dist * 22.0


@dataclass
class MatchResult:
    best: Optional[Candidate] = None
    score: float = 0.0
    ranked: list = field(default_factory=list)
    ambiguous: bool = False

    @property
    def found(self) -> bool:
        return self.best is not None


def find_best(target: str, candidates: list, threshold: float = 55.0,
              position: str = "") -> MatchResult:
    bounds = candidate_bounds(candidates)
    scored = []
    for c in candidates:
        s = score_candidate(target, c)
        if s >= 30.0:
            if position:
                s += _position_bonus(c, position, bounds)
            scored.append((s, c))
    scored.sort(key=lambda p: (-p[0], p[1].area))
    result = MatchResult(ranked=scored[:8])
    if not scored or scored[0][0] < threshold:
        return result
    result.best, result.score = scored[0][1], scored[0][0]
    if len(scored) > 1:
        s2, c2 = scored[1]
        cx1, cy1 = result.best.center
        cx2, cy2 = c2.center
        far = abs(cx1 - cx2) > 40 or abs(cy1 - cy2) > 40
        if far and s2 >= threshold and (result.score - s2) <= 4.0:
            result.ambiguous = True
    return result


def _overlap_ratio(a: Candidate, b: Candidate) -> float:
    """交叠面积占较小者面积的比例。"""
    ix = max(0, min(a.x + a.w, b.x + b.w) - max(a.x, b.x))
    iy = max(0, min(a.y + a.h, b.y + b.h) - max(a.y, b.y))
    smaller = min(a.area, b.area)
    return (ix * iy) / smaller if smaller > 0 else 0.0


def _is_duplicate(k: Candidate, c: Candidate) -> bool:
    """UIA 与 OCR 融合去重：同名近距、OCR 文字落在 UIA 控件内、
    OCR 合并短语覆盖单个词，都视为同一目标，保留优先级高的一方。"""
    kn, cn = normalize(k.name), normalize(c.name)
    if not kn or not cn:
        return False
    kx, ky = k.center
    cx, cy = c.center
    near = abs(kx - cx) <= 28 and abs(ky - cy) <= 28
    if kn == cn and (near or _overlap_ratio(k, c) > 0.4):
        return True
    # OCR 读到的文字在 UIA 控件框内且名字互含 -> 同一按钮，留 UIA
    if c.source == "ocr" and k.source != "ocr" and _overlap_ratio(k, c) > 0.6:
        if kn in cn or cn in kn:
            return True
    # OCR 合并短语（如“确定”）覆盖单字词（“确”“定”）：留短语
    if k.source == "ocr" and c.source == "ocr" and _overlap_ratio(k, c) > 0.6:
        if cn in kn and len(kn) > len(cn):
            return True
    return False


def dedupe(candidates: list) -> list:
    order = {"uia": 0, "taskbar": 1, "desktop": 2, "ocr": 3}
    # 同源时名字长的（合并短语）优先保留；用网格分桶避免 O(n^2) 全比较
    ranked = sorted(candidates,
                    key=lambda c: (order.get(c.source, 9), -len(c.name)))
    kept: list = []
    buckets: dict = {}
    cell = 160
    for c in ranked:
        cx, cy = c.center
        dup = False
        for gx in (cx // cell - 1, cx // cell, cx // cell + 1):
            for gy in (cy // cell - 1, cy // cell, cy // cell + 1):
                for k in buckets.get((gx, gy), ()):
                    if _is_duplicate(k, c):
                        dup = True
                        break
                if dup:
                    break
            if dup:
                break
        if not dup:
            kept.append(c)
            buckets.setdefault((cx // cell, cy // cell), []).append(c)
    return kept


def merge_ocr_words(words: list) -> list:
    words = [w for w in words if (w.get("text") or "").strip() and w.get("w", 0) > 0]
    candidates = [Candidate(name=w["text"].strip(), x=int(w["x"]), y=int(w["y"]),
                            w=int(w["w"]), h=int(w["h"]), source="ocr",
                            control_type="text") for w in words]
    lines: list = []
    for w in sorted(words, key=lambda w: (w["y"], w["x"])):
        placed = False
        for line in lines:
            ly = line[0]["y"] + line[0]["h"] / 2
            wy = w["y"] + w["h"] / 2
            if abs(ly - wy) <= max(line[0]["h"], w["h"]) * 0.6:
                line.append(w)
                placed = True
                break
        if not placed:
            lines.append([w])
    for line in lines:
        line.sort(key=lambda w: w["x"])
        group = [line[0]]
        groups = []
        for w in line[1:]:
            prev = group[-1]
            gap = w["x"] - (prev["x"] + prev["w"])
            # 中文逐字间距小；间距大更可能是两个按钮，不能合并成一个目标
            both_cjk = (prev["text"].strip()[-1:] > "\u2e7f"
                        and w["text"].strip()[:1] > "\u2e7f")
            limit = max(prev["h"], w["h"]) * (0.9 if both_cjk else 1.6)
            if gap <= limit:
                group.append(w)
            else:
                groups.append(group)
                group = [w]
        groups.append(group)
        for g in groups:
            if len(g) < 2:
                continue
            text = "".join(w["text"].strip() for w in g)
            x = min(w["x"] for w in g)
            y = min(w["y"] for w in g)
            x2 = max(w["x"] + w["w"] for w in g)
            y2 = max(w["y"] + w["h"] for w in g)
            candidates.append(Candidate(name=text, x=int(x), y=int(y),
                                        w=int(x2 - x), h=int(y2 - y),
                                        source="ocr", control_type="text"))
    return candidates
