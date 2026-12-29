"""Windows UI Automation 扫描：读取前台窗口 + 任务栏的控件名称与位置，
并支持 InvokePattern 等无鼠标点击。仅 Windows + comtypes 可用。"""
from __future__ import annotations

import sys
import time
from collections import deque

from .matching import Candidate

IS_WINDOWS = sys.platform.startswith("win")

# UIA Pattern ID
PATTERN_INVOKE = 10000
PATTERN_VALUE = 10002
PATTERN_EXPAND_COLLAPSE = 10005
PATTERN_SELECTION_ITEM = 10010
PATTERN_TOGGLE = 10015
PATTERN_SCROLL_ITEM = 10017

_PATTERN_NAMES = {
    PATTERN_INVOKE: "invoke", PATTERN_VALUE: "value",
    PATTERN_EXPAND_COLLAPSE: "expand", PATTERN_SELECTION_ITEM: "select",
    PATTERN_TOGGLE: "toggle", PATTERN_SCROLL_ITEM: "scroll_item",
}

_CONTROL_TYPES = {
    50000: "button", 50001: "calendar", 50002: "checkbox", 50003: "combobox",
    50004: "edit", 50005: "hyperlink", 50006: "image", 50007: "listitem",
    50008: "list", 50009: "menu", 50010: "menubar", 50011: "menuitem",
    50012: "progressbar", 50013: "radiobutton", 50014: "scrollbar",
    50015: "slider", 50016: "spinner", 50017: "statusbar", 50018: "tab",
    50019: "tabitem", 50020: "text", 50021: "toolbar", 50022: "tooltip",
    50023: "tree", 50024: "treeitem", 50025: "custom", 50026: "group",
    50027: "thumb", 50028: "datagrid", 50029: "dataitem", 50030: "document",
    50031: "splitbutton", 50032: "window", 50033: "pane", 50034: "header",
    50035: "headeritem", 50036: "table", 50037: "titlebar", 50038: "separator",
}


class UiaUnavailable(RuntimeError):
    pass


def _load_uia():
    if not IS_WINDOWS:
        raise UiaUnavailable("UI Automation 只能在 Windows 上运行")
    try:
        import comtypes
        import comtypes.client
    except ImportError as e:
        raise UiaUnavailable("缺少 comtypes，请运行启动脚本安装依赖") from e
    try:
        comtypes.CoInitialize()
    except Exception:
        pass
    try:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia
    except Exception as e:
        raise UiaUnavailable(f"加载 UIAutomationCore 失败：{e}") from e
    automation = comtypes.client.CreateObject(
        uia.CUIAutomation._reg_clsid_, interface=uia.IUIAutomation)
    return comtypes, uia, automation


def _element_patterns(element, uia) -> list:
    found = []
    checks = [
        (PATTERN_INVOKE, uia.IUIAutomationInvokePattern),
        (PATTERN_TOGGLE, uia.IUIAutomationTogglePattern),
        (PATTERN_SELECTION_ITEM, uia.IUIAutomationSelectionItemPattern),
        (PATTERN_EXPAND_COLLAPSE, uia.IUIAutomationExpandCollapsePattern),
    ]
    for pid, iface in checks:
        try:
            pat = element.GetCurrentPatternAs(pid, iface._iid_)
            if pat:
                found.append(_PATTERN_NAMES[pid])
        except Exception:
            continue
    return found


def _to_candidate(element, uia, source: str, hwnd: int):
    try:
        if element.CurrentIsOffscreen:
            return None
        rect = element.CurrentBoundingRectangle
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 2 or h <= 2 or w > 8000 or h > 8000:
            return None
        name = (element.CurrentName or "").strip()
        auto_id = (element.CurrentAutomationId or "").strip()
        help_text = (element.CurrentHelpText or "").strip()
        if not name and not auto_id and not help_text:
            return None
        ct = _CONTROL_TYPES.get(element.CurrentControlType, "custom")
        # 整窗/大面板没有点击价值，除非它本身有名字且不大
        if ct in ("window", "pane", "document") and w * h > 600_000:
            return None
        # 只对可能可点击的控件查 Pattern，省大量 COM 调用
        clickable = ct in ("button", "checkbox", "combobox", "hyperlink",
                           "listitem", "menuitem", "radiobutton", "tabitem",
                           "treeitem", "splitbutton", "custom")
        patterns = _element_patterns(element, uia) if clickable else []
        return Candidate(
            name=name or auto_id or help_text,
            x=int(rect.left), y=int(rect.top), w=int(w), h=int(h),
            source=source, control_type=ct, automation_id=auto_id,
            help_text=help_text, enabled=bool(element.CurrentIsEnabled),
            patterns=patterns, hwnd=hwnd, element=element)
    except Exception:
        return None


def _walk(root, uia, automation, source: str, hwnd: int,
          max_elements: int = 1500, max_depth: int = 14,
          time_budget: float = 4.0) -> list:
    """用 ControlViewWalker 广度优先遍历，限制数量、深度与总时长，防卡死。
    超时返回已扫到的部分结果，不让无响应窗口拖住整个程序。"""
    walker = automation.ControlViewWalker
    results = []
    queue = deque([(root, 0)])
    seen = 0
    deadline = time.time() + time_budget
    while queue and seen < max_elements:
        if seen % 100 == 0 and time.time() > deadline:
            break
        element, depth = queue.popleft()
        seen += 1
        cand = _to_candidate(element, uia, source, hwnd)
        if cand is not None:
            results.append(cand)
        if depth >= max_depth:
            continue
        try:
            child = walker.GetFirstChildElement(element)
        except Exception:
            child = None
        guard = 0
        while child is not None and guard < 400:
            guard += 1
            queue.append((child, depth + 1))
            try:
                child = walker.GetNextSiblingElement(child)
            except Exception:
                break
    return results


def scan_window(hwnd: int, source: str = "uia") -> list:
    """扫描指定窗口的控件树。失败抛 UiaUnavailable。"""
    comtypes, uia, automation = _load_uia()
    try:
        root = automation.ElementFromHandle(hwnd)
        if root is None:
            return []
        return _walk(root, uia, automation, source, hwnd)
    finally:
        try:
            comtypes.CoUninitialize()
        except Exception:
            pass


def try_invoke(candidate: Candidate) -> bool:
    """用 UIA Pattern 激活控件（不用鼠标）。成功返回 True。
    调用前会复核控件仍启用且位置未大幅移动。"""
    if candidate.element is None or not candidate.patterns:
        return False
    comtypes, uia, _automation = _load_uia()
    element = candidate.element
    try:
        if not element.CurrentIsEnabled or element.CurrentIsOffscreen:
            return False
        rect = element.CurrentBoundingRectangle
        cx, cy = candidate.center
        if not (rect.left - 8 <= cx <= rect.right + 8
                and rect.top - 8 <= cy <= rect.bottom + 8):
            return False  # 位置已变，交给物理点击/重新扫描
    except Exception:
        return False
    attempts = [
        ("invoke", PATTERN_INVOKE, uia.IUIAutomationInvokePattern, "Invoke"),
        ("toggle", PATTERN_TOGGLE, uia.IUIAutomationTogglePattern, "Toggle"),
        ("select", PATTERN_SELECTION_ITEM,
         uia.IUIAutomationSelectionItemPattern, "Select"),
        ("expand", PATTERN_EXPAND_COLLAPSE,
         uia.IUIAutomationExpandCollapsePattern, "Expand"),
    ]
    for name, pid, iface, method in attempts:
        if name not in candidate.patterns:
            continue
        try:
            pat = element.GetCurrentPatternAs(pid, iface._iid_)
            if pat:
                getattr(pat, method)()
                return True
        except Exception:
            continue
    return False
