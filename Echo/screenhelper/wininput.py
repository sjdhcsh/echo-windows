"""Win32 输入注入：鼠标、滚轮、键盘、全局热键、DPI。仅 Windows 有效，
在其他平台导入不会报错，调用时抛 RuntimeError。"""
from __future__ import annotations

import ctypes
import sys
import threading
import time

IS_WINDOWS = sys.platform.startswith("win")

if IS_WINDOWS:
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _advapi32 = ctypes.windll.advapi32
else:
    _user32 = _kernel32 = _advapi32 = None


def _declare_signatures(user32, kernel32, advapi32) -> None:
    """给返回句柄/指针的 Win32 函数声明类型。

    不声明时 ctypes 按 32 位 int 截断返回值和整数参数，64 位
    Python 上 GlobalLock 指针、窗口句柄会被截断，剪贴板读写
    可能直接崩。声明后空句柄返回 None（调用处用 not 判断）。"""
    vp, ul, ui, i = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_int
    sigs = [
        # (函数, 返回类型, [参数类型])
        (user32.GetForegroundWindow, vp, []),
        (user32.FindWindowW, vp, [ctypes.c_wchar_p, ctypes.c_wchar_p]),
        (user32.GetWindow, vp, [vp, ui]),
        (user32.GetParent, vp, [vp]),
        (user32.MonitorFromWindow, vp, [vp, ul]),
        (user32.GetClipboardData, vp, [ui]),
        (user32.SetClipboardData, vp, [ui, vp]),
        (user32.OpenClipboard, i, [vp]),
        (user32.GetWindowTextW, i, [vp, ctypes.c_wchar_p, i]),
        (user32.GetClassNameW, i, [vp, ctypes.c_wchar_p, i]),
        (user32.GetWindowRect, i, [vp, vp]),
        (user32.GetCursorPos, i, [vp]),
        (user32.GetMonitorInfoW, i, [vp, vp]),
        (user32.GetWindowThreadProcessId, ul, [vp, vp]),
        (user32.IsWindowVisible, i, [vp]),
        (user32.IsIconic, i, [vp]),
        (user32.ShowWindow, i, [vp, i]),
        (user32.SetForegroundWindow, i, [vp]),
        (user32.PostMessageW, i, [vp, ui, vp, vp]),
        (user32.SetWindowPos, i, [vp, vp, i, i, i, i, ui]),
        (user32.RegisterHotKey, i, [vp, i, ui, ui]),
        (user32.UnregisterHotKey, i, [vp, i]),
        (user32.GetMessageW, i, [vp, vp, ui, ui]),
        (user32.PostThreadMessageW, i, [ul, ui, vp, vp]),
        (user32.EnumWindows, i, [vp, vp]),
        (user32.SendInput, ui, [ui, vp, i]),
        (user32.SetCursorPos, i, [i, i]),
        (user32.GetWindowLongW, i, [vp, i]),
        (user32.SetWindowLongW, i, [vp, i, i]),
        (kernel32.OpenProcess, vp, [ul, i, ul]),
        (kernel32.CreateMutexW, vp, [vp, i, ctypes.c_wchar_p]),
        (kernel32.GlobalAlloc, vp, [ui, ctypes.c_size_t]),
        (kernel32.GlobalLock, vp, [vp]),
        (kernel32.GlobalUnlock, i, [vp]),
        (kernel32.GlobalFree, vp, [vp]),
        (kernel32.CloseHandle, i, [vp]),
        (advapi32.OpenProcessToken, i, [vp, ul, vp]),
        (advapi32.GetTokenInformation, i, [vp, i, vp, ul, vp]),
    ]
    for fn, restype, argtypes in sigs:
        fn.restype = restype
        fn.argtypes = argtypes


if IS_WINDOWS:
    _declare_signatures(_user32, _kernel32, _advapi32)


def _require():
    if not IS_WINDOWS:
        raise RuntimeError("此功能只能在 Windows 上运行")


# ---- DPI ----
def set_dpi_awareness() -> str:
    """尽量启用 Per-Monitor V2，让坐标统一为物理像素。返回实际模式说明。"""
    _require()
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
            return "per-monitor"
    except Exception:
        pass
    try:
        _user32.SetProcessDPIAware()
        return "system"
    except Exception:
        return "none"


# ---- 屏幕/窗口信息 ----
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def virtual_screen_rect() -> tuple:
    """整个虚拟桌面（含多显示器负坐标）：(left, top, right, bottom)"""
    _require()
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
    SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
    x = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return (x, y, x + w, y + h)


def foreground_window() -> tuple:
    """返回 (hwnd, title, (l,t,r,b))，无前台窗口时 hwnd=0。"""
    _require()
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return (0, "", (0, 0, 0, 0))
    buf = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, buf, 512)
    rect = _RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return (hwnd, buf.value, (rect.left, rect.top, rect.right, rect.bottom))


def window_class(hwnd: int) -> str:
    _require()
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_rect(hwnd: int) -> tuple:
    _require()
    rect = _RECT()
    if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return (0, 0, 0, 0)


def find_window(class_name: str) -> int:
    _require()
    return _user32.FindWindowW(class_name, None) or 0


def cursor_pos() -> tuple:
    _require()
    pt = _POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return (pt.x, pt.y)


# ---- SendInput ----
_INPUT_MOUSE, _INPUT_KEYBOARD = 0, 1
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
_MOUSEEVENTF_WHEEL = 0x0800
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


def _send(inputs: list) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    sent = _user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise OSError(f"SendInput 只发送了 {sent}/{len(inputs)} 个事件"
                      "（目标可能是管理员窗口、UAC 弹窗，或带反作弊的游戏拦截了合成输入）")


def _mouse_event(flags: int, data: int = 0) -> _INPUT:
    inp = _INPUT(type=_INPUT_MOUSE)
    inp.mi = _MOUSEINPUT(0, 0, data & 0xFFFFFFFF, flags, 0, None)
    return inp


def move_mouse(x: int, y: int, smooth_steps: int = 0,
               should_cancel=None) -> bool:
    """平滑移动到绝对坐标（支持多显示器负坐标）。
    smooth_steps=0 时按距离自适应步数。should_cancel() 返回 True 时
    中途停下并返回 False（用户抢鼠标/紧急停止）。"""
    _require()
    sx, sy = cursor_pos()
    dist = max(abs(x - sx), abs(y - sy))
    if dist == 0:
        return True
    steps = smooth_steps if smooth_steps > 0 else max(4, min(24, dist // 60))
    if steps <= 1:
        _user32.SetCursorPos(int(x), int(y))
        return True
    for i in range(1, steps + 1):
        if should_cancel is not None and should_cancel():
            return False
        t = i / steps
        t = t * t * (3 - 2 * t)  # smoothstep 缓入缓出
        _user32.SetCursorPos(int(sx + (x - sx) * t), int(sy + (y - sy) * t))
        time.sleep(0.01)
    return True


def double_click_gap_ms(system_ms: int) -> int:
    """两次点击之间的间隔：明显小于系统双击判定时间，又不至于太快被吞。"""
    if system_ms <= 0:
        system_ms = 500
    return max(40, min(120, system_ms // 4))


def key_down(vk: int) -> bool:
    """物理按键当前是否按下（按键说话 F8=0x77 用）。"""
    _require()
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


def release_all() -> None:
    """紧急停止时释放可能卡住的鼠标键和修饰键。"""
    _require()
    try:
        _send([_mouse_event(_MOUSEEVENTF_LEFTUP),
               _mouse_event(_MOUSEEVENTF_RIGHTUP),
               _mouse_event(0x0040)])  # 中键抬起
    except Exception:
        pass
    for vk in (0x11, 0x10, 0x12, 0x5B):  # Ctrl Shift Alt Win
        try:
            inp = _INPUT(type=_INPUT_KEYBOARD)
            inp.ki = _KEYBDINPUT(vk, 0, _KEYEVENTF_KEYUP, 0, None)
            _send([inp])
        except Exception:
            pass


def click(button: str = "left", double: bool = False) -> None:
    _require()
    down, up = ((_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP) if button == "right"
                else (0x0020, 0x0040) if button == "middle"  # MIDDLEDOWN/UP
                else (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP))
    times = 2 if double else 1
    gap = double_click_gap_ms(_user32.GetDoubleClickTime()) / 1000.0
    for i in range(times):
        _send([_mouse_event(down)])
        time.sleep(0.04)
        _send([_mouse_event(up)])
        if i + 1 < times:
            time.sleep(gap)


_MOUSEEVENTF_HWHEEL = 0x01000


def scroll(notches: int, horizontal: bool = False) -> None:
    """notches>0 向上/向右滚，<0 向下/向左滚。逐格发送，兼容只认单格的应用。"""
    _require()
    flag = _MOUSEEVENTF_HWHEEL if horizontal else _MOUSEEVENTF_WHEEL
    step = 120 if notches > 0 else -120
    for _ in range(abs(int(notches))):
        _send([_mouse_event(flag, step)])
        time.sleep(0.02)


def press_key(vk: int) -> None:
    _require()
    down = _INPUT(type=_INPUT_KEYBOARD)
    down.ki = _KEYBDINPUT(vk, 0, 0, 0, None)
    up = _INPUT(type=_INPUT_KEYBOARD)
    up.ki = _KEYBDINPUT(vk, 0, _KEYEVENTF_KEYUP, 0, None)
    _send([down, up])


def press_combo(modifiers: list, vk: int) -> None:
    _require()
    inputs = []
    for m in modifiers:
        i = _INPUT(type=_INPUT_KEYBOARD)
        i.ki = _KEYBDINPUT(m, 0, 0, 0, None)
        inputs.append(i)
    i = _INPUT(type=_INPUT_KEYBOARD)
    i.ki = _KEYBDINPUT(vk, 0, 0, 0, None)
    inputs.append(i)
    i = _INPUT(type=_INPUT_KEYBOARD)
    i.ki = _KEYBDINPUT(vk, 0, _KEYEVENTF_KEYUP, 0, None)
    inputs.append(i)
    for m in reversed(modifiers):
        i = _INPUT(type=_INPUT_KEYBOARD)
        i.ki = _KEYBDINPUT(m, 0, _KEYEVENTF_KEYUP, 0, None)
        inputs.append(i)
    _send(inputs)


def type_plan(text: str) -> list:
    """把待输入文本拆成按键计划：[(种类, 值, 消耗字数)]。

    换行用 Shift+Enter 而不是裸回车/Unicode 换行：聊天框里裸回车
    会直接把没写完的话发出去，违背「输入与发送分开」；Shift+Enter
    在聊天框是换行、在记事本/Word/编辑器里同样是换行。
    制表符用真正的 Tab 键，Unicode 制表符在很多应用里没反应。
    """
    plan, i, s = [], 0, text or ""
    while i < len(s):
        ch = s[i]
        if ch in "\r\n":
            n = 2 if s[i:i + 2] == "\r\n" else 1
            plan.append(("newline", None, n))
            i += n
        elif ch == "\t":
            plan.append(("tab", None, 1))
            i += 1
        else:
            plan.append(("char", ch, 1))
            i += 1
    return plan


def type_text(text: str, should_cancel=None) -> int:
    """用 KEYEVENTF_UNICODE 逐字输入，中文/emoji 都可；换行走
    Shift+Enter 防聊天框误发。返回实际输入字数（\r\n 算 2 字）；
    should_cancel() 为 True 时中途停下。"""
    _require()
    typed = 0
    for kind, ch, consumed in type_plan(text):
        if should_cancel is not None and should_cancel():
            break
        if kind == "newline":
            press_combo([0x10], 0x0D)   # Shift+Enter
            typed += consumed
            time.sleep(0.008)
            continue
        if kind == "tab":
            press_key(0x09)             # Tab
            typed += consumed
            time.sleep(0.008)
            continue
        code = ord(ch)
        units = [code] if code <= 0xFFFF else [
            0xD800 + ((code - 0x10000) >> 10),
            0xDC00 + ((code - 0x10000) & 0x3FF)]
        inputs = []
        for u in units:
            d = _INPUT(type=_INPUT_KEYBOARD)
            d.ki = _KEYBDINPUT(0, u, _KEYEVENTF_UNICODE, 0, None)
            inputs.append(d)
            up = _INPUT(type=_INPUT_KEYBOARD)
            up.ki = _KEYBDINPUT(0, u, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, None)
            inputs.append(up)
        _send(inputs)
        typed += consumed
        time.sleep(0.008)
    return typed


# ---- 管理员窗口 / 全屏检测（点不了时给清楚提示） ----
def _process_elevated(pid: int):
    """进程是否以管理员权限运行；查不到返回 None。"""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TOKEN_QUERY = 0x0008
    TokenElevation = 20
    handle = _kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        token = ctypes.c_void_p()
        if not _advapi32.OpenProcessToken(handle, TOKEN_QUERY,
                                          ctypes.byref(token)):
            return None
        try:
            elevation = ctypes.c_ulong(0)
            size = ctypes.c_ulong(0)
            if not _advapi32.GetTokenInformation(
                    token, TokenElevation, ctypes.byref(elevation),
                    ctypes.sizeof(elevation), ctypes.byref(size)):
                return None
            return bool(elevation.value)
        finally:
            _kernel32.CloseHandle(token)
    finally:
        _kernel32.CloseHandle(handle)


def own_elevated() -> bool:
    if not IS_WINDOWS:
        return False
    result = _process_elevated(_kernel32.GetCurrentProcessId())
    return bool(result)


def window_elevated(hwnd: int):
    """窗口所属进程是否管理员运行；查不到返回 None。"""
    _require()
    pid = ctypes.c_ulong(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return None
    return _process_elevated(pid.value)


def is_fullscreen(hwnd: int) -> bool:
    """前台窗口是否铺满整块显示器（独占全屏游戏常拦截合成点击）。"""
    _require()
    if not hwnd:
        return False
    rect = window_rect(hwnd)
    monitor = _user32.MonitorFromWindow(hwnd, 2)  # NEAREST

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT),
                    ("rcWork", _RECT), ("dwFlags", ctypes.c_ulong)]

    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not _user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return False
    m = info.rcMonitor
    return (rect[0] <= m.left and rect[1] <= m.top
            and rect[2] >= m.right and rect[3] >= m.bottom)


# ---- 全局热键 Ctrl+Alt+S ----
class HotkeyListener(threading.Thread):
    """在独立线程注册全局热键并跑消息循环。"""

    def __init__(self, callback, vk: int = 0x53):  # S
        super().__init__(daemon=True, name="hotkey")
        self.callback = callback
        self.vk = vk
        self.registered = False
        self._thread_id = None

    def run(self):
        if not IS_WINDOWS:
            return
        MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
        self._thread_id = _kernel32.GetCurrentThreadId()
        self.registered = bool(_user32.RegisterHotKey(
            None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, self.vk))
        if not self.registered:
            return

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                        ("wParam", ctypes.c_void_p), ("lParam", ctypes.c_void_p),
                        ("time", ctypes.c_ulong), ("pt", _POINT)]

        msg = MSG()
        WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
        while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                try:
                    self.callback()
                except Exception:
                    pass
            elif msg.message == WM_QUIT:
                break
        _user32.UnregisterHotKey(None, 1)

    def stop(self):
        if IS_WINDOWS and self._thread_id:
            _user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)


def set_click_through(tk_window_id: int) -> bool:
    """把 Tk 窗口设为置顶透明鼠标穿透（标记层用，不挡点击）。"""
    if not IS_WINDOWS:
        return False
    try:
        hwnd = _user32.GetParent(tk_window_id)
        if not hwnd:
            return False
        GWL_EXSTYLE = -20
        WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = \
            0x80000, 0x20, 0x80
        style = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        _user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE,
            style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW)
        return True
    except Exception:
        return False


def single_instance_lock(name: str = "ScreenHelperMutex") -> bool:
    """True 表示本进程是第一个实例。"""
    if not IS_WINDOWS:
        return True
    handle = _kernel32.CreateMutexW(None, False, name)
    return _kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


# ---- 扩展操作：长按/拖拽/缩放/窗口/剪贴板/文件 ----
def long_press(seconds: float = 0.8, should_cancel=None) -> bool:
    _require()
    _send([_mouse_event(_MOUSEEVENTF_LEFTDOWN)])
    try:
        deadline = time.time() + max(0.2, min(3.0, seconds))
        while time.time() < deadline:
            if should_cancel is not None and should_cancel():
                return False
            time.sleep(0.05)
        return True
    finally:
        try:
            _send([_mouse_event(_MOUSEEVENTF_LEFTUP)])
        except Exception:
            pass


def drag_to(x: int, y: int, should_cancel=None) -> bool:
    """按住左键平滑拖到目标点再松开；取消时也保证松开。"""
    _require()
    _send([_mouse_event(_MOUSEEVENTF_LEFTDOWN)])
    try:
        time.sleep(0.15)
        ok = move_mouse(int(x), int(y), smooth_steps=18,
                        should_cancel=should_cancel)
        time.sleep(0.15)
        return ok
    finally:
        try:
            _send([_mouse_event(_MOUSEEVENTF_LEFTUP)])
        except Exception:
            pass


def zoom(notches: int) -> None:
    """Ctrl+滚轮缩放页面。"""
    _require()
    ctrl = _INPUT(type=_INPUT_KEYBOARD)
    ctrl.ki = _KEYBDINPUT(0x11, 0, 0, 0, None)
    _send([ctrl])
    try:
        scroll(notches)
    finally:
        up = _INPUT(type=_INPUT_KEYBOARD)
        up.ki = _KEYBDINPUT(0x11, 0, _KEYEVENTF_KEYUP, 0, None)
        _send([up])


def list_windows(limit: int = 30) -> list:
    """可见顶层窗口 [(hwnd, title)]，按 Z 序。"""
    _require()
    out = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p,
                                   ctypes.c_void_p)

    def _cb(hwnd, _lparam):
        if _user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(512)
            _user32.GetWindowTextW(hwnd, buf, 512)
            title = buf.value.strip()
            if title and not _user32.GetWindow(hwnd, 4):  # 无 owner
                out.append((int(hwnd), title))
        return len(out) < limit

    _user32.EnumWindows(enum_proc(_cb), 0)
    return out


def activate_window(hwnd: int) -> bool:
    _require()
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(_user32.SetForegroundWindow(hwnd))


def window_action(op: str) -> str:
    """对前台窗口做最小化/最大化/分屏/关闭/切换/显示桌面。返回说明。"""
    _require()
    if op == "desktop":
        press_combo([0x5B], 0x44)  # Win+D
        return "已显示桌面（再说一次可恢复窗口）。"
    if op == "switch":
        press_combo([0x12], 0x09)  # Alt+Tab 切到上一个窗口
        return "已切换到上一个窗口。"
    if op == "next_desktop":
        press_combo([0x5B, 0x11], 0x27)  # Win+Ctrl+Right
        return "已切到下一个虚拟桌面（没有下一个时系统不会动）。"
    if op == "prev_desktop":
        press_combo([0x5B, 0x11], 0x25)  # Win+Ctrl+Left
        return "已切到上一个虚拟桌面。"
    if op == "new_desktop":
        press_combo([0x5B, 0x11], 0x44)  # Win+Ctrl+D
        return "已新建虚拟桌面并切过去。"
    if op == "close_desktop":
        press_combo([0x5B, 0x11], 0x73)  # Win+Ctrl+F4
        return "已关闭当前虚拟桌面（里面的窗口会移到相邻桌面）。"
    if op == "task_view":
        press_combo([0x5B], 0x09)  # Win+Tab
        return "已打开任务视图，说“点击”某个窗口或按 Esc 退出。"
    if op == "move_screen":
        press_combo([0x5B, 0x10], 0x27)  # Win+Shift+Right
        return "已把当前窗口移到另一块屏幕（单屏时不会动）。"
    if op == "minimize_all":
        press_combo([0x5B], 0x4D)  # Win+M
        return "已最小化所有窗口（说“恢复所有窗口”可还原）。"
    if op == "restore_all":
        press_combo([0x5B, 0x10], 0x4D)  # Win+Shift+M
        return "已恢复最小化的窗口。"
    hwnd, title, _rect = foreground_window()
    if not hwnd:
        return "没有找到当前窗口。"
    if op == "min":
        _user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return f"已最小化「{title}」。"
    if op == "max":
        _user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        return f"已最大化「{title}」。"
    if op == "restore":
        _user32.ShowWindow(hwnd, 9)
        return f"已还原「{title}」。"
    if op == "close":
        _user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE（应用可拦截保存）
        return f"已请求关闭「{title}」，如有未保存内容应用会弹窗询问。"
    if op in ("left", "right"):
        # 用所在显示器工作区的一半
        monitor = _user32.MonitorFromWindow(hwnd, 2)

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT),
                        ("rcWork", _RECT), ("dwFlags", ctypes.c_ulong)]

        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not _user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return "读不到显示器工作区，分屏失败。"
        w = info.rcWork
        half = (w.right - w.left) // 2
        x = w.left if op == "left" else w.left + half
        _user32.ShowWindow(hwnd, 9)
        _user32.SetWindowPos(hwnd, 0, x, w.top, half, w.bottom - w.top,
                             0x0040)  # SWP_SHOWWINDOW
        return f"已把「{title}」{'靠左' if op == 'left' else '靠右'}分屏。"
    return f"未知窗口操作：{op}"


# 剪贴板（文本 CF_UNICODETEXT=13，图片 CF_DIB=8）
def clipboard_get_text() -> str:
    _require()
    if not _user32.OpenClipboard(None):
        return ""
    try:
        handle = _user32.GetClipboardData(13)
        if not handle:
            return ""
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def _clipboard_set(fmt: int, data: bytes) -> bool:
    if not _user32.OpenClipboard(None):
        return False
    try:
        _user32.EmptyClipboard()
        handle = _kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        if not handle:
            return False
        ptr = _kernel32.GlobalLock(handle)
        ctypes.memmove(ptr, data, len(data))
        _kernel32.GlobalUnlock(handle)
        if not _user32.SetClipboardData(fmt, handle):
            _kernel32.GlobalFree(handle)
            return False
        return True
    finally:
        _user32.CloseClipboard()


def clipboard_set_text(text: str) -> bool:
    _require()
    return _clipboard_set(13, (text or "").encode("utf-16-le") + b"\x00\x00")


def clipboard_set_image_file(path: str) -> bool:
    """把图片文件放进剪贴板（转 DIB），之后 Ctrl+V 粘贴到聊天/文档。"""
    _require()
    import io
    from PIL import Image
    img = Image.open(path).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="BMP")
    return _clipboard_set(8, buf.getvalue()[14:])  # 去 BMP 文件头即 DIB


def open_path(path: str) -> None:
    _require()
    import os
    os.startfile(path)  # noqa: S606 用户明确要求打开


# 只允许打开这些系统自带应用/位置（白名单，不运行未知程序）
KNOWN_APPS = {
    "task_manager": "taskmgr.exe",
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "paint": "mspaint.exe",
    "control_panel": "control.exe",
    "settings": "ms-settings:",
    "recycle_bin": "shell:RecycleBinFolder",
    "explorer": "explorer.exe",
}


def launch_known_app(app: str) -> str:
    """打开白名单里的系统应用，返回实际启动目标。未知 app 抛 ValueError。"""
    _require()
    target = KNOWN_APPS.get(app)
    if not target:
        raise ValueError(f"不在可打开的系统应用名单里：{app}")
    import os
    os.startfile(target)  # noqa: S606 白名单系统应用
    return target


def empty_recycle_bin() -> bool:
    """清空回收站（不可恢复！上层必须双重确认后才调用）。"""
    _require()
    # SHERB_NOCONFIRMATION|SHERB_NOPROGRESSUI|SHERB_NOSOUND
    result = ctypes.windll.shell32.SHEmptyRecycleBinW(
        None, None, 0x0001 | 0x0002 | 0x0004)
    return result == 0


def common_folder(name_en: str) -> str:
    import os
    home = os.path.expanduser("~")
    return os.path.join(home, name_en) if name_en else home


def search_files(query: str, roots: list, limit: int = 200,
                 time_budget: float = 6.0) -> list:
    """在常用文件夹里限时限深找文件，返回匹配路径（按 extras.match_files 排序）。"""
    import os
    from .extras import match_files
    found, deadline = [], time.time() + time_budget
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            depth = dirpath[len(root):].count(os.sep)
            if depth >= 3:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames
                           if not d.startswith((".", "$"))]
            for fn in filenames:
                found.append(os.path.join(dirpath, fn))
                if len(found) >= 5000:
                    break
            if time.time() > deadline or len(found) >= 5000:
                break
        if time.time() > deadline:
            break
    return match_files(query, found, limit=limit)


def recycle_file(path: str) -> bool:
    """把文件移到回收站（可恢复），绝不永久删除。SHFileOperationW +
    FOF_ALLOWUNDO；路径需双零结尾。"""
    _require()
    import os
    if not os.path.exists(path):
        return False

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint),
                    ("pFrom", ctypes.c_wchar_p), ("pTo", ctypes.c_wchar_p),
                    ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", ctypes.c_int),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", ctypes.c_wchar_p)]

    op = SHFILEOPSTRUCTW()
    op.wFunc = 0x0003                       # FO_DELETE
    op.pFrom = os.path.abspath(path) + "\0\0"
    op.fFlags = 0x0040 | 0x0010 | 0x0400    # ALLOWUNDO|NOCONFIRMATION|NOERRORUI
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return result == 0 and not op.fAnyOperationsAborted


def save_screenshot(path: str, rect=None) -> str:
    _require()
    from PIL import ImageGrab
    img = (ImageGrab.grab(bbox=tuple(rect), all_screens=True) if rect
           else ImageGrab.grab(all_screens=True))
    img.save(path, format="PNG")
    return path
