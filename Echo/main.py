"""Echo —— Windows 自用看屏语音点击助手。

持续识别屏幕（UI Automation 控件 + Windows OCR 文字），
听中文语音命令或文字命令，自动移动鼠标并点击。
紧急停止：Ctrl+Alt+S / 说“停止” / 点红色按钮。
截图只作临时 OCR 用、用完删除，不保存不上传。
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from screenhelper import ai as ai_mod
from screenhelper import commands as cmd_mod
from screenhelper import extras as ex_mod
from screenhelper import firstrun as fr_mod
from screenhelper import updater as upd_mod
from screenhelper import voice as voice_mod
from screenhelper import webimage as webimg_mod
from screenhelper import wininput
from screenhelper.bridges import (BridgeError, Speaker, SpeechBridge,
                                  list_microphones,
                                  set_default_microphone,
                           environment_check, ocr_image_file, ocr_region)
from screenhelper.matching import (Candidate, candidate_bounds, dedupe, find_best,
                            merge_ocr_words, position_label)
from screenhelper.uia_scan import UiaUnavailable, scan_window, try_invoke

APP_TITLE = "Echo"
OWN_TITLES = (APP_TITLE,)
_EXTENDED_ACTIONS = frozenset(
    getattr(cmd_mod, n) for n in (
        "DRAG", "MARK", "CLEAR_MARKS", "TEACH", "NEXT_STEP", "IMAGE_PIN",
        "IMAGE_SEARCH", "IMAGE_NEXT",
        "IMAGE_PASTE", "IMAGE_CLOSE", "SCREENSHOT_PIN", "SAVE_ANNOTATED",
        "SCREENSHOT", "EXTRACT_TEXT", "READ_ALOUD", "STOP_READ", "SUMMARIZE",
        "FIND_ALL", "WINDOW", "BROWSER", "FILE_OP", "CLIPBOARD", "PHRASE",
        "ALIAS", "MACRO", "TIMER", "DICTATE", "DELETE_LAST", "UNDO_TYPE",
        "ZOOM", "HSCROLL", "WAIT", "DIAGNOSTICS", "HELP", "CLEAR_HISTORY",
        "MAGNIFIER", "DRAW", "PRIVACY_MASK", "TASK_QUEUE", "SEND_TEXT",
        "COPY_ANNOTATED", "WAIT_FOR", "EXTRACT_TABLE", "IMAGE_OCR",
        "SPEAK_TOGGLE", "PERMISSION_WIZARD", "MINI_BAR", "SYSTEM",
        "REPEAT_LAST"))


def config_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "ScreenHelper")
    os.makedirs(path, exist_ok=True)
    return path


class Controller:
    """识别/执行逻辑，与 GUI 通过队列通信。所有耗时操作在工作线程。"""

    def __init__(self, ui_queue: queue.Queue):
        self.q = ui_queue
        self.candidates: list = []
        self.scan_hwnd = 0
        self.scan_title = ""
        self.scan_time = 0.0
        self.generation = 0            # 紧急停止时递增，使排队动作失效
        self.only_find = False
        self.continuous = True
        self.preview_ms = 700
        self.pending_ambiguous: list = []   # [(score, Candidate)]
        self.pending_action = cmd_mod.CLICK
        self.pending_confirm = None         # (Command, Candidate)
        self._scan_lock = threading.Lock()
        self._last_fg = (0, "")
        self._last_thumb_hash = ""
        self.speech = SpeechBridge(self._on_speech, self._on_speech_error,
                                   self._on_speech_ready,
                                   on_rejected=self._on_speech_rejected,
                                   on_crash=self._on_speech_crash)
        self.speech_on = False
        self._speech_targets_key = ""
        self.voice_gate = voice_mod.VoiceGate()
        self.return_pointer = False   # 点击后指针归位（不抢鼠标）
        self._last_rejected_log = 0.0
        self._ocr_cache_key = ""
        self._ocr_cache_words = []
        self._gen_lock = threading.Lock()
        # 扩展功能状态：常用语/别名/宏持久化，剪贴板历史与提醒只在内存
        self.store = ex_mod.JsonStore(os.path.join(config_dir(), "memory.json"))
        self.phrases = ex_mod.PhraseStore(self.store.data["phrases"])
        self.aliases = ex_mod.AliasMemory(self.store.data["aliases"])
        self.macros = ex_mod.MacroBook(self.store.data["macros"])
        self.clip_history = ex_mod.ClipboardHistory()
        self.reminders = ex_mod.ReminderBook()
        self.speaker = Speaker()
        self.last_typed: list = []        # 最近输入的文本（删除上一句/撤销用）
        self.marks: list = []             # 当前标记 [(Candidate, 标签, 形状)]
        self.teach_pending = None         # 教学模式待下一步点击的目标
        self.pending_simple = None        # (说明, 回调) 通用二次确认
        self.pending_files: list = []     # 找文件结果，说第几个打开
        self.last_image_path = ""
        self.web_images: list = []      # 网上图片直链列表
        self.web_image_idx = 0
        self.web_image_query = ""
        self.task_queue = ex_mod.TaskQueue()
        self.mask_rects: list = []        # 隐私遮罩区域 [(x,y,w,h)]
        self.paused_steps: list = []      # 被暂停的多步/宏剩余步骤
        self.pause_requested = False      # 用户说“暂停”后下一步前生效
        self.speak_feedback = False       # 语音播报结果开关（默认关）
        self.takeover = ex_mod.TakeoverDetector()
        self._warned: set = set()         # 同类警告只提示一次，防刷屏
        self._ocr_backoff = fr_mod.FailureBackoff(3, 60.0)
        self._confirm_stage = 0           # 极高风险双重确认进度
        self._display_rect = None         # 虚拟桌面范围（拔屏/改缩放检测）
        self.last_command_text = ""       # 上一个命令（“再来一次”用）
        self.ai_cfg = ai_mod.load_ai_config(
            os.path.join(config_dir(), "ai.json"))  # 默认关
        threading.Thread(target=self._reminder_loop, daemon=True,
                         name="reminders").start()
        if wininput.IS_WINDOWS:
            threading.Thread(target=self._clipboard_loop, daemon=True,
                             name="clipboard-watch").start()

    # ---- 向 GUI 发消息 ----
    def log(self, msg: str):
        self.q.put(("log", msg))

    def status(self, msg: str):
        self.q.put(("status", msg))

    def _warn_once(self, key: str, msg: str):
        if key not in self._warned:
            self._warned.add(key)
            self.log(msg)

    def _set_pending_confirm(self, command, cand):
        self.pending_confirm = (command, cand)
        self._confirm_stage = 0

    # ---- 紧急停止 ----
    def emergency_stop(self, source: str = ""):
        with self._gen_lock:
            self.generation += 1
        if wininput.IS_WINDOWS:
            try:
                wininput.release_all()  # 防鼠标键/修饰键卡住
            except Exception:
                pass
        self.pending_ambiguous = []
        self.pending_confirm = None
        self._confirm_stage = 0
        self.pending_simple = None
        self.teach_pending = None
        self.task_queue.clear()
        self.paused_steps = []
        self.pause_requested = False
        try:
            self.speaker.stop()
        except Exception:
            pass
        self.log(f"已紧急停止{('（' + source + '）') if source else ''}，"
                 "待执行的点击全部取消。")
        self.status("已停止")
        self.q.put(("hide_marker", None))

    # ---- 扫描屏幕 ----
    def scan(self, reason: str = "") -> list:
        """扫描前台窗口（跳过自己）+ 任务栏，UIA 优先、OCR 补充。"""
        if not wininput.IS_WINDOWS:
            self.log("当前不是 Windows，无法扫描屏幕。")
            return []
        with self._scan_lock:
            hwnd, title, rect = wininput.foreground_window()
            if title in OWN_TITLES or hwnd == 0:
                # 前台是自己时保留上一次的候选（目标在别的窗口里）
                if self.candidates:
                    self.log("前台是Echo自己，沿用上一次识别结果。")
                    return self.candidates
                hwnd, title = 0, ""
            found: list = []
            scan_errors = 0
            started = time.time()
            # 1) UIA：前台窗口（桌面图标单独标记来源，打开时双击）
            if hwnd:
                source = "uia"
                try:
                    if wininput.window_class(hwnd) in ("Progman", "WorkerW"):
                        source = "desktop"
                except Exception:
                    pass
                try:
                    found += scan_window(hwnd, source)
                except UiaUnavailable as e:
                    scan_errors += 1
                    self._warn_once(
                        "uia_unavailable",
                        f"控件识别（UIA）不可用：{e}。"
                        "先只靠文字识别（OCR）；重跑启动脚本可修复依赖。")
                except Exception as e:
                    scan_errors += 1
                    self._warn_once("uia_fail", f"控件识别（UIA）失败：{e}。"
                                    "已降级为只靠文字识别，窗口切换后会自动重试。")
            # 2) UIA：任务栏（打开微信/浏览器等常用）
            try:
                tray = wininput.find_window("Shell_TrayWnd")
                if tray and tray != hwnd:
                    found += scan_window(tray, "taskbar")
            except Exception:
                pass
            # 3) OCR：前台窗口区域（UIA 覆盖不到的文字）
            ocr_rect = rect if hwnd else wininput.virtual_screen_rect()
            # 桌面（Progman/WorkerW）时 rect 即整屏，OCR 能读到图标标签
            # OCR 结果按画面缩略图哈希缓存：画面没变就不重复跑，省 CPU
            thumb = self._region_thumb_hash(ocr_rect)
            cache_key = f"{hwnd}:{ocr_rect}:{thumb}"
            if thumb and cache_key == self._ocr_cache_key:
                found += merge_ocr_words(self._ocr_cache_words)
            elif not self._ocr_backoff.should_try():
                pass  # OCR 连续失败暂停中：只用 UIA，不每 2 秒重试拖慢
            else:
                # 识别截图前隐藏标记层，避免把自己的框/标签识别进去
                if self.marks:
                    self.q.put(("hide_marker", None))
                    time.sleep(0.15)
                try:
                    ocr = ocr_region(ocr_rect)
                    if ocr["ok"]:
                        self._ocr_backoff.note_success()
                        self._ocr_cache_key = cache_key
                        self._ocr_cache_words = ocr["words"]
                        found += merge_ocr_words(ocr["words"])
                        lang = ocr.get("language", "")
                        if lang and not fr_mod.ocr_language_ok(lang):
                            self._warn_once(
                                "ocr_lang",
                                f"当前 OCR 语言是 {lang}，中文会识别不准。\n"
                                + "\n".join(fr_mod.repair_hints(
                                    {"ocr_language": lang})))
                        if not ocr["words"]:
                            self._warn_once(
                                "ocr_empty",
                                "这次文字识别没读到字：画面可能是纯图片/视频，"
                                "或文字太小。控件识别到的目标仍可点击；"
                                "也可以放大窗口后再说“重新识别”。")
                    elif ocr.get("error"):
                        scan_errors += 1
                        if self._ocr_backoff.note_failure():
                            self.log(f"OCR：{ocr['error']}\n"
                                     + "\n".join(fr_mod.repair_hints(
                                         {"ocr_zh": False}))
                                     + "\n（OCR 连续失败，先暂停 1 分钟只用控件识别）")
                        else:
                            self._warn_once("ocr_err", f"OCR：{ocr['error']}")
                except BridgeError as e:
                    scan_errors += 1
                    if self._ocr_backoff.note_failure():
                        self.log(f"OCR 失败：{e}（连续失败，先暂停 1 分钟"
                                 "只用控件识别，之后自动重试）")
                    else:
                        self._warn_once("ocr_bridge", f"OCR 失败：{e}")
                except Exception as e:
                    scan_errors += 1
                    self._ocr_backoff.note_failure()
                    self._warn_once("ocr_exc", f"OCR 失败：{e}")
                finally:
                    if self.marks:   # 识别完恢复标记
                        self.q.put(("show_shapes", list(self.marks)))

            if not found and scan_errors and self.candidates \
                    and hwnd == self.scan_hwnd:
                # UIA+OCR 全失败时保留旧候选，不把能用的结果清掉
                self.log("本次识别全部失败，保留上一次识别结果。")
                return self.candidates
            self.candidates = dedupe(found)
            self.scan_hwnd, self.scan_title = hwnd, title
            self.scan_time = time.time()
            self.log(f"识别完成{('（' + reason + '）') if reason else ''}："
                     f"窗口「{title or '桌面/任务栏'}」，"
                     f"共 {len(self.candidates)} 个可点目标"
                     f"（耗时 {time.time() - started:.1f} 秒）。")
            self.q.put(("candidates", list(self.candidates)))
            self._maybe_refresh_speech_targets()
            return self.candidates

    def _maybe_refresh_speech_targets(self):
        """屏幕标签变化明显时，用新标签重建语音语法（防抖：标签集合变了才重启）。"""
        if not self.speech_on or not self.speech.running:
            return
        targets = self._speech_targets()
        key = hashlib.md5("|".join(targets).encode("utf-8")).hexdigest()
        if key != self._speech_targets_key:
            self._speech_targets_key = key
            try:
                self.speech.start(targets)
                self.log("已按当前屏幕更新语音词表。")
            except BridgeError as e:
                self.log(f"语音重启失败：{e}")

    def _speech_targets(self) -> list:
        seen, targets = set(), []
        for c in self.candidates:
            name = c.name.strip()
            if 1 <= len(name) <= 20 and name not in seen:
                seen.add(name)
                targets.append(name)
            if len(targets) >= 80:
                break
        return targets

    def ensure_fresh(self):
        """命令执行前确保候选不太旧：窗口变了或超过 12 秒就重扫。"""
        if not wininput.IS_WINDOWS:
            return
        hwnd, title, _ = wininput.foreground_window()
        stale = time.time() - self.scan_time > 10
        changed = hwnd not in (0, self.scan_hwnd) and title not in OWN_TITLES
        if stale or changed or not self.candidates:
            self.scan("命令前刷新")

    # ---- 持续识别监视 ----
    def _region_thumb_hash(self, rect) -> str:
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(bbox=tuple(rect), all_screens=True)
            img = img.convert("L").resize((48, 27))
            return hashlib.md5(img.tobytes()).hexdigest()
        except Exception:
            return ""

    def watcher_loop(self):
        while True:
            time.sleep(2.0)
            if not self.continuous or not wininput.IS_WINDOWS:
                continue
            try:
                rect_now = wininput.virtual_screen_rect()
                if self._display_rect is not None \
                        and rect_now != self._display_rect:
                    # 拔插显示器/改缩放：旧坐标全部作废，立即重扫
                    self.log("检测到显示器或缩放变化，旧识别结果已作废，重新识别。")
                    self.candidates = []
                    self._ocr_cache_key = ""
                    self._last_thumb_hash = ""
                    self._display_rect = rect_now
                    self.scan("显示变化")
                    continue
                self._display_rect = rect_now
                hwnd, title, _ = wininput.foreground_window()
                if title in OWN_TITLES or hwnd == 0:
                    continue
                thumb = self._thumbnail_hash()
                if (hwnd, title) != self._last_fg or (
                        thumb and thumb != self._last_thumb_hash
                        and time.time() - self.scan_time > 6):
                    self._last_fg = (hwnd, title)
                    self._last_thumb_hash = thumb
                    self.scan("画面变化")
            except Exception:
                continue

    def _thumbnail_hash(self) -> str:
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(all_screens=True).convert("L").resize((48, 27))
            return hashlib.md5(img.tobytes()).hexdigest()
        except Exception:
            return ""

    # ---- 语音 ----
    def start_speech(self):
        try:
            targets = self._speech_targets()
            self._speech_targets_key = hashlib.md5(
                "|".join(targets).encode("utf-8")).hexdigest()
            self.speech.start(targets)
            self.speech_on = True
            self.status("正在启动语音…")
        except Exception as e:
            self.speech_on = False
            self.log(f"语音启动失败：{e}")
            hint = fr_mod.classify_speech_error(str(e))
            if hint:
                self.log(hint)
            self.status("语音不可用，可用文字命令")
            self.q.put(("speech_state", False))

    def stop_speech(self):
        self.speech_on = False
        self.speech.stop()
        self.status("语音已停止")

    def _on_speech_ready(self, recognizer: str):
        self.log(f"语音已就绪（{recognizer}），可以说话了。")
        self.status("语音监听中")
        self.q.put(("speech_state", True))

    def _on_speech_error(self, msg: str):
        self.log(msg)
        hint = fr_mod.classify_speech_error(msg)
        if hint:
            self.log(hint)
        self.speech_on = False
        self.status("语音不可用，可用文字命令")
        self.q.put(("speech_state", False))

    def _on_speech_rejected(self):
        # 没听清：节流提示，5 秒最多一次，避免刷屏
        now = time.time()
        if now - self._last_rejected_log > 5:
            self._last_rejected_log = now
            self.log("没听清，请靠近麦克风再说一遍，例如“点击微信”。")
            self.status("没听清，请重说")

    def _on_speech_crash(self, msg: str):
        self.log(msg)
        self.status("语音恢复中…")

    def _on_speech(self, text: str, confidence: float, alternates: list):
        text = (text or "").strip()
        if not text:
            return
        # 唤醒词 / 按键说话门控（停止命令永远放行）
        allowed, gated_text, why = self.voice_gate.check(text)
        if not allowed:
            if why == "wake_only":
                self.log("已唤醒，请说命令，例如“点击微信”。")
                self.status("已唤醒，等待命令")
            elif why == "no_wake_word":
                self.log(f"（未唤醒，忽略：「{text}」；先说“助手”再下命令）")
            return
        text = gated_text
        self.log(f"听到：「{ex_mod.redact(text, 80)}」（置信度 {confidence:.2f}）")
        # 低置信度时，看看备选里有没有更像屏幕目标/命令的
        if confidence < 0.45 and alternates:
            best_alt = self._pick_alternate([text] + list(alternates))
            if best_alt and best_alt != text:
                self.log(f"置信度低，改用备选：「{best_alt}」")
                text = best_alt
        # 置信度门控：危险/输入类命令听不清时不直接执行
        decision, reason = voice_mod.confidence_decision(
            cmd_mod.parse_command(text), confidence)
        if decision == "reject":
            self.log(reason + "。")
            self.status("没听清，请重说")
            return
        self.handle_command(text, source="语音", confidence=confidence)

    def _pick_alternate(self, options: list) -> str:
        best, best_score = "", -1.0
        for opt in options:
            c = cmd_mod.parse_command(opt)
            score = 0.0
            if c.action in (cmd_mod.STOP, cmd_mod.SCROLL, cmd_mod.KEY,
                            cmd_mod.CONFIRM, cmd_mod.REFRESH):
                score = 80.0
            elif c.needs_target and self.candidates:
                score = find_best(c.target, self.candidates,
                                  position=c.position).score
            if score > best_score:
                best, best_score = opt, score
        return best if best_score >= 55 else ""

    # ---- 命令执行（工作线程） ----
    def handle_command_async(self, text: str, source: str = "文字"):
        threading.Thread(target=self.handle_command, args=(text, source),
                         daemon=True).start()

    def announce(self, msg: str):
        """语音播报反馈（开关打开时）：播报期间语音门控静音防自听。"""
        if not self.speak_feedback:
            return
        try:
            self.voice_gate.note_speaking(min(8.0, 0.6 + len(msg) * 0.22))
            self.speaker.speak(msg)
        except Exception:
            pass

    def _should_pause(self, remaining: list, label: str) -> bool:
        """步间检查：用户说暂停、或用户动了鼠标接手 -> 暂停并保留剩余步骤。"""
        if not remaining:
            return False
        reason = ""
        if self.pause_requested:
            reason = "你说了暂停"
        elif wininput.IS_WINDOWS:
            try:
                if self.takeover.user_took_over(wininput.cursor_pos()):
                    reason = "你动了鼠标，我先让开"
            except Exception:
                pass
        if not reason:
            return False
        self.pause_requested = False
        self.paused_steps = list(remaining)
        self.log(f"{label}已暂停（{reason}），还剩 {len(remaining)} 步。"
                 "说“继续”接着做，说“停止”全部取消。")
        self.status("已暂停，说“继续”接着做")
        self.announce("已暂停，说继续接着做")
        return True

    def _run_steps(self, steps: list, source: str, confidence: float,
                   label: str) -> bool:
        gen = self.generation
        for i, step in enumerate(steps):
            if gen != self.generation:
                self.log(f"{label}已被紧急停止。")
                return False
            self.log(f"{label}第 {i + 1}/{len(steps)} 步：{step}")
            if not self._handle_single(step, source, confidence):
                self.log(f"{label}中断：这一步没完成，后面的不再执行。")
                return False
            remaining = steps[i + 1:]
            if remaining and wininput.IS_WINDOWS:
                try:
                    self.takeover.note_own_position(wininput.cursor_pos())
                except Exception:
                    pass
                time.sleep(0.6)
                if self._should_pause(remaining, label):
                    return False
                self.scan(f"{label}下一步前")
            elif remaining and self._should_pause(remaining, label):
                return False
        self.log(f"{label}全部完成。")
        self.announce(f"{label}全部完成")
        return True

    def handle_command(self, text: str, source: str = "文字",
                       confidence: float = 1.0) -> bool:
        # 多步命令：打开微信，然后点击文件传输助手（每步重扫、失败即停、
        # 用户接手或说暂停则保留剩余步骤，说“继续”续做）
        steps = cmd_mod.split_sequence(text)
        if len(steps) > 1:
            self.log(f"多步命令（{source}）：共 {len(steps)} 步")
            return self._run_steps(steps, source, confidence, "多步命令")
        return self._handle_single(text, source, confidence)

    def _handle_single(self, text: str, source: str = "文字",
                       confidence: float = 1.0, _from_ai: bool = False) -> bool:
        gen = self.generation
        stripped = text.strip()
        for prefix in ("问AI", "问ai", "问 Ai", "问 AI"):
            if stripped.startswith(prefix):
                question = stripped[len(prefix):].lstrip("：:，, ").strip()
                return self._ask_ai(question or "你好", gen)
        command = cmd_mod.parse_command(text)
        command.extra["confidence"] = confidence
        self.log(f"命令（{source}）：{ex_mod.redact(text, 80)}")

        if command.action == cmd_mod.STOP:
            self.emergency_stop(source)
            return True
        if command.action == cmd_mod.PAUSE_TASK:
            self.pause_requested = True
            self.log("好，下一步开始前暂停（正在执行的这一步会先做完；"
                     "想立刻全停说“停止”）。")
            self.status("将在下一步前暂停")
            return True
        if command.action == cmd_mod.RESUME_TASK:
            if self.paused_steps:
                steps, self.paused_steps = self.paused_steps, []
                self.pause_requested = False
                self.log(f"继续执行剩余 {len(steps)} 步。")
                if wininput.IS_WINDOWS:
                    self.scan("继续执行前")
                return self._run_steps(steps, source, confidence, "续做任务")
            if self.task_queue.items:
                return self._task_queue(
                    cmd_mod.Command(cmd_mod.TASK_QUEUE,
                                    extra={"op": "run"}), gen)
            self.log("现在没有暂停的任务。")
            return False
        if command.action == cmd_mod.CONFIRM:
            if self.pending_simple:
                desc, fn = self.pending_simple
                self.pending_simple = None
                self.log(f"已确认：{desc}")
                return bool(fn())
            if self.pending_confirm:
                cmd, cand = self.pending_confirm
                if (cmd_mod.is_extreme_risk(cand.name)
                        or cmd_mod.is_extreme_risk(cmd.target)) \
                        and self._confirm_stage == 0:
                    self._confirm_stage = 1
                    self.log(f"这是极高风险操作：「{cand.name}」。"
                             "请再说一次“确认”才会执行；说“取消”放弃；"
                             f"只想定位就说“查找{cand.name}”。")
                    self.status("极高风险，请再次确认")
                    return False
                self.pending_confirm = None
                self._confirm_stage = 0
                return self._act_on(cmd, cand, gen)
            self.log("现在没有等待确认的操作。")
            return False
        # 有待确认的高风险操作时，其他命令视为放弃
        if self.pending_confirm and command.action != cmd_mod.CONFIRM:
            self.log("已放弃等待确认的操作。")
            self.pending_confirm = None
            self._confirm_stage = 0
        if self.pending_simple and command.action != cmd_mod.CONFIRM:
            self.log("已放弃等待确认的操作。")
            self.pending_simple = None
        # 语义宏录制：记录命令文本（不记宏控制/确认/停止本身）
        if self.macros.recording and command.action not in (
                cmd_mod.MACRO, cmd_mod.CONFIRM, cmd_mod.STOP):
            self.macros.record(text)
        # 记住上一个命令供“再来一次”（停止/确认/重复本身/敏感内容不记）
        if command.action not in (
                cmd_mod.STOP, cmd_mod.CONFIRM, cmd_mod.REPEAT_LAST,
                cmd_mod.PAUSE_TASK, cmd_mod.RESUME_TASK,
                cmd_mod.SELECT_INDEX, cmd_mod.UNKNOWN) \
                and not ex_mod.is_sensitive(text):
            self.last_command_text = text

        if command.action == cmd_mod.REFRESH:
            self.scan("手动")
            return True
        if command.action == cmd_mod.SELECT_INDEX:
            if self.pending_files and not self.pending_ambiguous:
                if command.index < len(self.pending_files):
                    path = self.pending_files[command.index]
                    self.pending_files = []
                    return self._open_path(path)
                self.log("没有这个序号的文件。")
                return False
            if self.pending_ambiguous and command.index < len(self.pending_ambiguous):
                cand = self.pending_ambiguous[command.index][1]
                action = self.pending_action
                self.pending_ambiguous = []
                chosen = cmd_mod.Command(action, target=cand.name)
                if cmd_mod.is_risky(cand.name) and action != cmd_mod.FIND:
                    self._set_pending_confirm(chosen, cand)
                    extra = "（极高风险，需要确认两次）" \
                        if cmd_mod.is_extreme_risk(cand.name) else ""
                    self.log(f"「{cand.name}」可能是高风险操作{extra}，"
                             "请说“确认”执行，或说“取消”放弃。")
                    self.status("等待确认")
                    self.q.put(("show_marker", cand))
                    return False
                return self._act_on(chosen, cand, gen)
            self.log("现在没有待选择的候选。")
            return False
        if command.action == cmd_mod.SCROLL:
            return self._do_scroll(command)
        if command.action == cmd_mod.TYPE_TEXT:
            return self._type_and_remember(
                command.text[:1000], gen,
                force_preview=bool(command.extra.get("preview")))
        if command.action == cmd_mod.KEY:
            try:
                if command.extra.get("vk") is not None:
                    wininput.press_combo(command.extra.get("mods", []),
                                         command.extra["vk"])
                elif command.key_name in cmd_mod.COMBO_MAP:
                    mods, vk = cmd_mod.COMBO_MAP[command.key_name]
                    wininput.press_combo(mods, vk)
                else:
                    wininput.press_key(cmd_mod.KEY_MAP[command.key_name])
                self.log(f"已按键：{command.key_name}")
                return True
            except Exception as e:
                self.log(f"按键失败：{e}（目标可能是管理员窗口或带反作弊的游戏）")
                return False
        if command.action in _EXTENDED_ACTIONS:
            return self._handle_extended(command, gen)
        if command.needs_target:
            return self._find_and_act(command, gen)
        if not _from_ai and (ai_mod.slot_ready(self.ai_cfg, "plan")
                             or ai_mod.slot_ready(self.ai_cfg, "chat")):
            return self._ai_understand(text, gen)
        if command.extra.get("missing_target"):
            self.log("听到了动作但没听清目标，请说全一点，"
                     "例如“点击微信”“打开设置”“输入你好”。")
            self.status("没听懂，请重说")
            return False
        # 不认识的要求：自己上网搜，不干等
        import urllib.parse
        import webbrowser
        q = urllib.parse.quote(text)
        webbrowser.open(f"https://cn.bing.com/search?q={q}")
        self.log(f"「{text}」我不会做，已在浏览器帮你搜了。")
        self.status("已上网搜索")
        return True

    # ---- 可选 AI（默认关；看屏与理解可分别用不同模型） ----
    def set_ai_config(self, cfg: dict):
        self.ai_cfg = ai_mod.sanitize_ai_config(cfg)
        ai_mod.save_ai_config(os.path.join(config_dir(), "ai.json"),
                              self.ai_cfg)

    def _ask_ai(self, question: str, gen: int) -> bool:
        wants_screen = any(k in question for k in
                           ("屏幕", "画面", "看一下", "看看", "这是什么"))
        if wants_screen and ai_mod.slot_ready(self.ai_cfg, "vision"):
            return self._ai_look(question, gen)
        if not ai_mod.slot_ready(self.ai_cfg, "chat"):
            self.log("AI 还没开：点面板里的「AI 设置」，打开开关并填 Key。"
                     "不填 Key 时 Echo 照常本地运行、免费。")
            self.status("AI 未开启")
            return False
        self.status("AI 思考中…")
        usage = []
        try:
            answer = ai_mod.chat_completion(
                self.ai_cfg["chat"],
                [{"role": "system", "content": "你是 Echo 的助手，回答简短、"
                  "用中文，不超过三句话。"},
                 {"role": "user", "content": question[:1000]}],
                max_tokens=250, usage_out=usage)
        except ai_mod.AiError as e:
            self.log(str(e))
            self.status("AI 出错")
            return False
        if gen != self.generation:
            return False
        self.log("AI：" + answer)
        self._log_ai_usage("聊天", usage)
        self.announce(answer[:120])
        self.status("就绪")
        return True

    def _log_ai_usage(self, what: str, usage: list):
        if usage:
            u = usage[0]
            self.log(f"（{what}用量：输入 {u.get('prompt_tokens', '?')} + "
                     f"输出 {u.get('completion_tokens', '?')} token）")

    def _ai_look(self, question: str, gen: int) -> bool:
        self.status("AI 看屏幕中…")
        try:
            img = self._grab_masked()
            names = "、".join(c.name for c in self.candidates[:30] if c.name)
            usage = []
            answer = ai_mod.chat_completion(
                self.ai_cfg["vision"],
                [{"role": "user", "content": [
                    {"type": "text", "text":
                     "这是用户当前屏幕截图（隐私区域已涂黑）。"
                     f"已识别到的可点目标：{names or '无'}。"
                     f"用户问：{question}。用中文简短回答，"
                     "要操作时说清点哪个目标。"},
                    {"type": "image_url", "image_url": {
                        "url": ai_mod.image_to_data_url(img)}}]}],
                timeout=90.0, max_tokens=250, usage_out=usage)
        except ai_mod.AiError as e:
            self.log(str(e))
            self.status("AI 出错")
            return False
        except Exception as e:
            self.log(f"截图失败，没法让 AI 看屏幕：{e}")
            self.status("AI 出错")
            return False
        if gen != self.generation:
            return False
        self.log("AI（看屏）：" + answer)
        self._log_ai_usage("看屏", usage)
        self.announce(answer[:120])
        self.status("就绪")
        return True

    def _ai_understand(self, text: str, gen: int) -> bool:
        """本地没听懂时，让理解模型转成一条已知命令或直接回答。
        转出的命令仍走本地执行，高风险目标照样要确认。"""
        self.status("AI 理解中…")
        names = "、".join(c.name for c in self.candidates[:30] if c.name)
        prompt = (
            "把用户的话转成 Echo 能执行的一条命令，或直接回答。"
            "可用命令格式示例：点击<目标> / 打开<软件> / 输入：<文字> / "
            "向下滚动 / 找一张<东西>的图片 / 查天气。"
            f"当前屏幕可点目标：{names or '无'}。"
            "只输出 JSON：能转命令时 {\"command\": \"点击微信\"}，"
            "否则 {\"answer\": \"简短中文回答\"}。"
            f"用户说：{text[:500]}")
        slot = "plan" if ai_mod.slot_ready(self.ai_cfg, "plan") else "chat"
        usage = []
        try:
            reply = ai_mod.chat_completion(
                self.ai_cfg[slot],
                [{"role": "user", "content": prompt}], timeout=45.0,
                max_tokens=150, usage_out=usage)
            self._log_ai_usage("拆步骤", usage)
        except ai_mod.AiError as e:
            self.log(str(e))
            self.status("没听懂，请重说")
            return False
        if gen != self.generation:
            return False
        decision = ai_mod.parse_ai_decision(reply)
        command_text = decision["command"]
        if command_text and cmd_mod.parse_command(
                command_text).action != cmd_mod.UNKNOWN:
            self.log(f"AI 理解为：{command_text}")
            return self._handle_single(command_text, "AI理解",
                                       _from_ai=True)
        if decision["answer"]:
            self.log("AI：" + decision["answer"])
            self.announce(decision["answer"][:120])
            self.status("就绪")
            return True
        self.log("没听懂这句，可以试试：点击微信 / 打开设置 / 帮助")
        self.status("没听懂，请重说")
        return False

    # ---- 扩展功能 ----
    def _sync_store(self):
        self.store.data["phrases"] = self.phrases.data
        self.store.data["aliases"] = self.aliases.data
        self.store.data["macros"] = self.macros.data
        self.store.save()

    def _reminder_loop(self):
        while True:
            time.sleep(1.0)
            for item in self.reminders.due_now():
                self.log(f"提醒：{item['text']}")
                self.status(f"提醒：{item['text']}")
                try:
                    self.speaker.speak("提醒：" + item["text"])
                except Exception:
                    pass

    def _clipboard_loop(self):
        last = ""
        while True:
            time.sleep(1.5)
            try:
                text = wininput.clipboard_get_text()
            except Exception:
                continue
            if text and text != last:
                last = text
                self.clip_history.add_text(text)  # 敏感内容自动不保存

    def _ask_confirm(self, desc: str, fn) -> bool:
        self.pending_simple = (desc, fn)
        self.log(f"「{desc}」需要确认：说“确认”执行，说“取消”放弃。")
        self.status("等待确认")
        return False

    def _type_and_remember(self, text: str, gen: int,
                           force_preview: bool = False) -> bool:
        text = text[:1000]
        # 长文本/显式预览：先展示预览，确认后才输入；输入本身不发送
        if ex_mod.needs_preview(text, force_preview):
            self.log(f"待输入预览（{len(text)} 字）：\n"
                     + ex_mod.preview_of(text))
            return self._ask_confirm(
                f"输入这段 {len(text)} 字文本",
                lambda: self._type_now(text, gen))
        return self._type_now(text, gen)

    def _type_now(self, text: str, gen: int) -> bool:
        try:
            typed = wininput.type_text(
                text, should_cancel=lambda: gen != self.generation)
        except Exception as e:
            self.log(f"输入失败：{e}（目标可能是管理员窗口或带反作弊的游戏）")
            return False
        if typed:
            self.last_typed.append(text[:typed])
            del self.last_typed[:-20]
        self.log(f"已输入 {typed} 字（未发送）：{ex_mod.redact(text, 50)}")
        return typed == len(text)

    def _backspaces(self, count: int) -> bool:
        try:
            for _ in range(max(0, count)):
                wininput.press_key(0x08)
            return True
        except Exception as e:
            self.log(f"删除失败：{e}")
            return False

    def _open_path(self, path: str) -> bool:
        if not os.path.exists(path):
            self.log(f"路径不存在：{path}")
            return False
        try:
            wininput.open_path(path)
            self.log(f"已打开：{path}")
            return True
        except Exception as e:
            self.log(f"打开失败：{e}")
            return False

    def _handle_extended(self, command, gen: int) -> bool:
        A = cmd_mod
        action, op = command.action, command.extra.get("op", "")
        try:
            if action == A.HELP:
                self.log(ex_mod.HELP_TEXT)
                return True
            if action == A.DIAGNOSTICS:
                return self._diagnostics()
            if action == A.WAIT:
                deadline = time.time() + command.amount
                while time.time() < deadline:
                    if gen != self.generation:
                        return False
                    time.sleep(0.1)
                self.log(f"已等待 {command.amount} 秒。")
                return True
            if action == A.WAIT_FOR:
                return self._wait_for(command, gen)
            if action == A.EXTRACT_TABLE:
                return self._extract_table()
            if action == A.IMAGE_OCR:
                return self._image_ocr()
            if action == A.SPEAK_TOGGLE:
                self.speak_feedback = (op == "on")
                self.q.put(("speak_feedback", self.speak_feedback))
                self.log("已开启语音播报：任务完成/暂停时会读出来，"
                         "播报时我会先不听（停止/暂停除外）。"
                         if self.speak_feedback else "已关闭语音播报。")
                if self.speak_feedback:
                    self.announce("语音播报已开启")
                return True
            if action == A.PERMISSION_WIZARD:
                elevated = False
                if wininput.IS_WINDOWS:
                    try:
                        elevated = wininput.own_elevated()
                    except Exception:
                        pass
                self.log("\n".join(ex_mod.permission_checklist(
                    wininput.IS_WINDOWS, self.speech.running, elevated)))
                self.q.put(("permission_wizard", None))
                return True
            if action == A.MINI_BAR:
                self.q.put(("mini_bar", op == "show"))
                self.log("已收起成迷你状态条（顶部小条，点“展开”恢复，"
                         "红色按钮紧急停止）。" if op == "show"
                         else "已展开助手窗口。")
                return True
            if action == A.CLEAR_MARKS:
                self.marks = []
                self.teach_pending = None
                self.q.put(("hide_marker", None))
                self.log("已清除所有标记。")
                return True
            if action == A.NEXT_STEP:
                if self.teach_pending is not None:
                    cand, self.teach_pending = self.teach_pending, None
                    self.marks = []
                    self.q.put(("hide_marker", None))
                    return self._act_on(
                        A.Command(A.CLICK, target=cand.name), cand, gen)
                self.log("现在没有教学步骤在等你。")
                return False
            if action == A.MARK and command.extra.get("all"):
                return self._mark_all(command)
            if action in (A.MARK, A.TEACH):
                return self._find_and_act(command, gen)
            if action == A.FIND_ALL:
                return self._find_all(command)
            if action == A.DRAG:
                return self._drag(command, gen)
            if action == A.DICTATE:
                return self._type_and_remember(
                    ex_mod.dictation_to_text(command.text), gen)
            if action == A.DELETE_LAST:
                if not self.last_typed:
                    self.log("没有可删除的上一句（只删我刚输入的，不乱删）。")
                    return False
                count = ex_mod.last_sentence_len(self.last_typed[-1])
                if count and self._backspaces(count):
                    self.last_typed[-1] = self.last_typed[-1][:-count]
                    if not self.last_typed[-1]:
                        self.last_typed.pop()
                    self.log(f"已删除上一句（{count} 字）。")
                    return True
                return False
            if action == A.UNDO_TYPE:
                if not self.last_typed:
                    self.log("没有可撤销的输入。")
                    return False
                last = self.last_typed.pop()
                if self._backspaces(len(last)):
                    self.log(f"已撤销上次输入（{len(last)} 字）。")
                    return True
                return False
            if action == A.PHRASE:
                return self._phrase(command, gen)
            if action == A.ALIAS:
                if op == "remember":
                    msg = self.aliases.remember(command.target, command.text)
                    self._sync_store()
                    self.log(msg)
                    return "记住了" in msg
                ok = self.aliases.forget(command.target)
                self._sync_store()
                self.log(f"已忘掉「{command.target}」的别名。" if ok
                         else f"没有记住过「{command.target}」。")
                return ok
            if action == A.MACRO:
                return self._macro(command, gen)
            if action == A.TIMER:
                return self._timer(command)
            if action == A.CLIPBOARD:
                return self._clipboard(command)
            if action == A.CLEAR_HISTORY:
                def _clear():
                    self.store.clear_all()
                    self.phrases.data, self.aliases.data = {}, {}
                    self.macros.data = {}
                    self.clip_history.clear()
                    self.last_typed = []
                    self.log("已清空常用语、别名、宏和剪贴板历史。")
                    return True
                return self._ask_confirm("清空所有记忆和历史", _clear)
            if action == A.WINDOW:
                if op == "close":
                    return self._ask_confirm(
                        "关闭当前窗口",
                        lambda: self._window_now("close"))
                if op == "close_desktop":
                    return self._ask_confirm(
                        "关闭当前虚拟桌面",
                        lambda: self._window_now("close_desktop"))
                if op == "switch_to":
                    return self._switch_to_window(command.target)
                if op in ("min_app", "max_app"):
                    if not self._switch_to_window(command.target):
                        return False
                    return self._window_now(
                        "min" if op == "min_app" else "max")
                if op == "close_app":
                    return self._ask_confirm(
                        f"关闭「{command.target}」",
                        lambda: self._close_app_window(command.target))
                return self._window_now(op)
            if action == A.BROWSER:
                return self._browser(command)
            if action == A.FILE_OP:
                return self._file_op(command)
            if action == A.DRAW:
                strokes = ex_mod.DRAWINGS.get(command.target)
                if strokes:
                    self.q.put(("draw_shape", strokes))
                    self.log(f"画好了：一只{command.target}。"
                             "说“擦掉标记”可以擦掉。")
                    self.status(f"画了{command.target}")
                    return True
                # 不会画的就找图片放出来
                command.action = A.IMAGE_SEARCH
                command.text = command.target
                return self._image(command)
            if action in (A.IMAGE_PIN, A.IMAGE_PASTE, A.IMAGE_CLOSE,
                          A.SCREENSHOT_PIN, A.SAVE_ANNOTATED, A.SCREENSHOT,
                          A.COPY_ANNOTATED, A.IMAGE_SEARCH, A.IMAGE_NEXT):
                return self._image(command)
            if action == A.SEND_TEXT:
                def _send():
                    wininput.press_key(0x0D)   # 回车发送（多数聊天框）
                    self.log("已发送（按回车）。若该应用用 Ctrl+Enter 发送，"
                             "请手动按。")
                    return True
                return self._ask_confirm("发送当前输入框内容", _send)
            if action == A.MAGNIFIER:
                return self._magnifier(command)
            if action == A.PRIVACY_MASK:
                return self._privacy_mask(op)
            if action == A.TASK_QUEUE:
                return self._task_queue(command, gen)
            if action in (A.EXTRACT_TEXT, A.READ_ALOUD, A.SUMMARIZE,
                          A.STOP_READ):
                return self._read_screen(command)
            if action == A.SYSTEM:
                return self._system(command)
            if action == A.REPEAT_LAST:
                return self._repeat_last()
            if action == A.ZOOM:
                wininput.zoom(command.direction * max(1, command.amount))
                self.log("已放大页面。" if command.direction > 0 else "已缩小页面。")
                return True
            if action == A.HSCROLL:
                wininput.scroll(command.direction * command.amount,
                                horizontal=True)
                self.log("已向右滚动。" if command.direction > 0 else "已向左滚动。")
                return True
        except Exception as e:
            self.log(f"执行失败：{e}（目标可能是管理员窗口、UAC 或带反作弊的游戏）")
            return False
        self.log("这个功能还没接好。")
        return False

    def _repeat_last(self) -> bool:
        text = self.last_command_text
        if not text:
            self.log("还没有上一个命令可以重复。")
            return False
        prev = cmd_mod.parse_command(text)
        risky_ops = (cmd_mod.SEND_TEXT, cmd_mod.CLEAR_HISTORY)
        if cmd_mod.is_risky(prev.target) or prev.action in risky_ops \
                or prev.extra.get("op") in ("lock", "empty_recycle",
                                            "close", "delete_file",
                                            "move_file"):
            self.log(f"上一个命令「{ex_mod.redact(text, 40)}」涉及危险操作，"
                     "不自动重复；需要的话请重新说一遍。")
            return False
        self.log(f"重复上一个命令：{ex_mod.redact(text, 60)}")
        return self._handle_single(text, "重复", 1.0)

    def _system(self, command) -> bool:
        op = command.extra.get("op", "")
        # 模式切换（同步界面勾选并持久化）
        if op == "only_find":
            self.only_find = bool(command.extra.get("on"))
            self.q.put(("only_find", self.only_find))
            self.log("已开启只找不点：只框出目标指给你看，绝不点击。"
                     "说“可以点击了”恢复。" if self.only_find
                     else "已恢复正常点击。")
            return True
        if op == "continuous":
            self.continuous = bool(command.extra.get("on"))
            self.q.put(("continuous", self.continuous))
            self.log("已开启持续识别。" if self.continuous
                     else "已关闭持续识别（需要时说“重新识别”）。")
            return True
        if op == "voice_mode":
            mode = command.extra.get("mode", "always")
            self.voice_gate.set_mode(mode)
            self.q.put(("voice_mode", mode))
            self.log({"always": "语音已改成常开模式。",
                      "wake": "语音已改成唤醒词模式：先说“助手”再下命令。",
                      "ptt": "语音已改成按住 F8 说话模式。"}[mode])
            return True
        if op in ("time_query", "date_query"):
            msg = ex_mod.now_text(op)
            self.log(msg)
            self.status(msg)
            self.announce(msg)
            return True
        if op == "mistake":
            return self._ask_confirm(
                "撤销刚才的操作（Ctrl+Z，只对支持撤销的应用有效）",
                lambda: self._combo_now([0x11], 0x5A, "已撤销（Ctrl+Z）。"))
        if op == "lock":
            return self._ask_confirm(
                "锁定电脑（需要重新登录才能回来）",
                lambda: self._combo_now([0x5B], 0x4C, "已锁屏。"))
        if op == "empty_recycle":
            def _second():
                return self._ask_confirm(
                    "再次确认：清空回收站后文件无法还原",
                    lambda: self._empty_recycle_now())
            return self._ask_confirm(
                "清空回收站（极高风险，需要确认两次）", _second)
        if op in ("brightness_up", "brightness_down"):
            # Windows 没有通用亮度快捷键（台式机显示器更调不了），
            # 不假装能调：打开显示设置让用户拖滑杆，或用快速设置。
            try:
                wininput.launch_known_app("settings")
            except Exception:
                pass
            self.log("亮度没有通用快捷键，我帮你打开了系统设置，"
                     "在“系统 > 屏幕”里拖亮度滑杆；笔记本也可以用"
                     "键盘上的亮度键（Fn+太阳图标）。")
            return True
        if op == "launch":
            app = command.extra.get("app", "")
            if app == "browser":
                import webbrowser
                webbrowser.open("https://www.bing.com")
                self.log("已打开默认浏览器。")
                return True
            wininput.launch_known_app(app)
            self.log(f"已打开：{app}")
            if self.continuous:
                threading.Timer(1.2, lambda: self.scan("打开应用后")).start()
            return True
        if op == "mouse_center":
            left, top, right, bottom = wininput.virtual_screen_rect()
            wininput.move_mouse((left + right) // 2, (top + bottom) // 2)
            self.log("鼠标已移到屏幕中间。")
            return True
        # 媒体/系统快捷键：op -> (修饰键, VK, 说明, 重复次数)
        amount = max(1, min(20, command.amount or 1))
        keys = {
            "volume_up": ([], 0xAF, "已调大音量。", amount),
            "volume_down": ([], 0xAE, "已调小音量。", amount),
            "mute": ([], 0xAD, "已切换静音（再说一次“静音”恢复）。", 1),
            "play_pause": ([], 0xB3, "已播放/暂停。", 1),
            "next_track": ([], 0xB0, "已切到下一首。", 1),
            "prev_track": ([], 0xB1, "已切到上一首。", 1),
            "stop_media": ([], 0xB2, "已停止播放。", 1),
            "seek_forward": ([], 0x27, "已快进（方向键右，多数播放器有效）。", 1),
            "seek_back": ([], 0x25, "已快退（方向键左，多数播放器有效）。", 1),
            "start_menu": ([], 0x5B, "已打开开始菜单，说“点击”某个应用，"
                                     "或按 Esc 关闭。", 1),
            "notifications": ([0x5B], 0x4E, "已打开通知中心。", 1),
            "quick_settings": ([0x5B], 0x41,
                               "已打开快速设置（音量/亮度/Wi-Fi 在这里）。", 1),
            "screenshot_tool": ([0x5B, 0x10], 0x53,
                                "已打开截图工具，用鼠标拖框选区域，"
                                "截完自动进剪贴板。", 1),
            "input_method": ([0x5B], 0x20, "已切换输入法。", 1),
        }
        if op in keys:
            mods, vk, msg, times = keys[op]
            for _ in range(times):
                if mods:
                    wininput.press_combo(mods, vk)
                else:
                    wininput.press_key(vk)
            self.log(msg)
            if op in ("start_menu", "notifications", "quick_settings") \
                    and self.continuous:
                threading.Timer(1.0, lambda: self.scan("系统面板后")).start()
            return True
        self.log(f"未知系统操作：{op}")
        return False

    def _empty_recycle_now(self) -> bool:
        if wininput.empty_recycle_bin():
            self.log("回收站已清空（无法还原）。")
            return True
        self.log("清空回收站失败（可能本来就是空的）。")
        return False

    def _mark_all(self, command) -> bool:
        self.ensure_fresh()
        target = self.aliases.resolve(command.target)
        hits = ex_mod.find_all(target, self.candidates)
        if not hits:
            self.log(f"没找到「{target}」，无法标记。")
            return False
        self.marks = [(c, str(i + 1), "circle")
                      for i, (_s, c) in enumerate(hits[:20])]
        self.q.put(("show_shapes", list(self.marks)))
        self.log(f"已圈出 {len(self.marks)} 个「{target}」（只标记不点击）。")
        return True

    def _find_all(self, command) -> bool:
        self.ensure_fresh()
        target = self.aliases.resolve(command.target)
        hits = ex_mod.find_all(target, self.candidates)
        if command.extra.get("count"):
            self.log(f"屏幕上有 {len(hits)} 个「{target}」。")
            return True
        if not hits:
            self.log(f"没找到「{target}」。")
            return False
        self.marks = [(c, str(i + 1), "circle")
                      for i, (_s, c) in enumerate(hits[:20])]
        self.q.put(("show_shapes", list(self.marks)))
        self.log(f"找到 {len(hits)} 个「{target}」，已编号标记。")
        return True

    def _magnifier(self, command) -> bool:
        center = None
        if command.target:
            self.ensure_fresh()
            result = find_best(self.aliases.resolve(command.target),
                               self.candidates)
            if not result.found:
                self.log(f"没找到「{command.target}」，无法放大。")
                return False
            center = result.best.center
        elif self.marks:
            center = self.marks[0][0].center
        elif wininput.IS_WINDOWS:
            center = wininput.cursor_pos()
        if center is None:
            self.log("放大镜需要目标：说“放大镜看确定”，或先标记一个目标。")
            return False
        self.q.put(("magnifier", center))
        self.log("已打开放大镜（放大区域悬浮显示，右键关闭，可滚轮缩放）。")
        return True

    def _privacy_mask(self, op: str) -> bool:
        if op == "off":
            self.mask_rects = []
            self.marks = [m for m in self.marks if m[2] != "mask"]
            if self.marks:
                self.q.put(("show_shapes", list(self.marks)))
            else:
                self.q.put(("hide_marker", None))
            self.log("已关闭隐私遮罩。")
            return True
        self.ensure_fresh()
        targets = ex_mod.privacy_targets(self.candidates)
        if not targets:
            self.log("当前屏幕没识别到密码/验证码等敏感框，未开启遮罩。")
            return False
        self.mask_rects = [(c.x, c.y, c.w, c.h) for c in targets]
        self.marks = [(c, "隐私", "mask") for c in targets]
        self.q.put(("show_shapes", list(self.marks)))
        self.log(f"已遮住 {len(targets)} 处敏感区域；截图/标注保存时也会"
                 "涂黑。说“关闭隐私遮罩”去掉。")
        return True

    def _task_queue(self, command, gen: int) -> bool:
        op = command.extra.get("op", "")
        if op == "add":
            msg = self.task_queue.add(command.text)
            self.log(msg)
            return msg.startswith("已加入")
        if op == "list":
            lines = self.task_queue.describe()
            self.log("任务队列：\n" + "\n".join(lines) if lines
                     else "任务队列是空的，说“加入队列点击微信”添加。")
            return True
        if op == "clear":
            self.log(f"已清空队列（{self.task_queue.clear()} 条）。")
            return True
        if not self.task_queue.items:
            self.log("任务队列是空的。")
            return False
        total = len(self.task_queue.items)
        self.log(f"开始执行队列，共 {total} 条，逐条重扫验证。")
        done = 0
        while self.task_queue.items:
            if gen != self.generation:
                self.log("队列已被紧急停止，剩余命令已清空。")
                return False
            if self.pause_requested:
                self.pause_requested = False
                self.log(f"队列已暂停，还剩 {len(self.task_queue.items)} 条，"
                         "说“继续”接着执行。")
                self.status("队列已暂停")
                return False
            step = self.task_queue.items[0]
            self.log(f"队列第 {done + 1}/{total} 条：{step}")
            if not self._handle_single(step, "队列"):
                self.log("队列停在这条（未完成），剩余保留，"
                         "修好后说“执行队列”继续。")
                return False
            self.task_queue.items.pop(0)
            done += 1
            if self.task_queue.items and wininput.IS_WINDOWS:
                time.sleep(0.6)
                self.scan("队列下一步前")
        self.log("任务队列全部完成。")
        return True

    def _wait_for(self, command, gen: int) -> bool:
        """条件等待：反复重扫直到目标出现/消失，超时或停止则放弃。
        可带 then_target：等到后直接点击（如等确定出现再点确定）。"""
        target = self.aliases.resolve(command.target)
        op = command.extra.get("op", "appear")
        timeout = max(3, min(120, command.amount or 30))
        verb = "出现" if op == "appear" else "消失"
        self.log(f"等待「{target}」{verb}（最多 {timeout} 秒，说“停止”取消）…")
        self.status(f"等待「{target}」{verb}…")
        deadline = time.time() + timeout
        while True:
            if gen != self.generation:
                self.log("等待已被停止取消。")
                return False
            if self.pause_requested:
                self.pause_requested = False
                self.paused_steps = [command.raw or f"等{target}{verb}"]
                self.log("等待已暂停，说“继续”重新等。")
                return False
            self.ensure_fresh()
            if ex_mod.wait_condition_met(target, self.candidates, op):
                self.log(f"「{target}」已{verb}。")
                self.announce(f"{target}已{verb}")
                then = command.extra.get("then_target")
                if then:
                    return self._find_and_act(
                        cmd_mod.Command(cmd_mod.CLICK, target=then), gen)
                return True
            if time.time() >= deadline:
                self.log(f"等了 {timeout} 秒，「{target}」还没{verb}，先停下。"
                         "画面变了可以再说一次。")
                self.status("等待超时")
                return False
            time.sleep(0.8)
            if wininput.IS_WINDOWS:
                self.scan("条件等待中")

    def _extract_table(self) -> bool:
        self.ensure_fresh()
        tsv = ex_mod.extract_table(self.candidates)
        if not tsv:
            self.log("当前屏幕没识别出成行成列的表格（至少两行两列）。"
                     "可以先点“立即识别”，或用“提取文字”。")
            return False
        if wininput.IS_WINDOWS and wininput.clipboard_set_text(tsv):
            self.clip_history.add_text(tsv)
            rows = tsv.count("\n") + 1
            self.log(f"已提取表格 {rows} 行并复制到剪贴板，"
                     "粘贴到 Excel/WPS 会自动分列。")
        else:
            self.log("提取到的表格（制表符分列）：\n" + tsv[:1500])
        return True

    def _image_ocr(self) -> bool:
        path = self.last_image_path
        if not path or not os.path.exists(path):
            for item in self.clip_history.items:
                if item["kind"] == "image" and os.path.exists(item["value"]):
                    path = item["value"]
                    break
        if not path or not os.path.exists(path):
            self.log("还没有图片：先说“放图片”选一张，或“截图保存”，"
                     "再说“提取图片文字”。")
            return False
        try:
            result = ocr_image_file(path)
        except BridgeError as e:
            self.log(f"图片文字识别失败：{e}")
            return False
        if not result.get("ok"):
            self.log("图片文字识别失败：" + (result.get("error") or "未知原因"))
            return False
        text = ex_mod.ocr_words_to_text(result.get("words", []))
        if not text:
            self.log("这张图片里没识别到文字。")
            return False
        if wininput.IS_WINDOWS and wininput.clipboard_set_text(text):
            self.clip_history.add_text(text)
            self.log(f"已提取图片文字 {len(text)} 字并复制到剪贴板：\n"
                     + text[:500])
        else:
            self.log("图片里的文字：\n" + text[:1000])
        return True

    def _switch_to_window(self, target: str) -> bool:
        target = self.aliases.resolve(target)
        try:
            windows = wininput.list_windows()
        except Exception as e:
            self.log(f"列窗口失败：{e}")
            return False
        hits = [(h, t) for h, t in windows
                if target.lower() in t.lower() and t not in OWN_TITLES]
        if not hits:
            names = "、".join(t for _h, t in windows[:8])
            self.log(f"没找到标题带「{target}」的窗口。"
                     + (f"现在开着：{names}" if names else ""))
            return False
        hwnd, title = hits[0]
        if wininput.activate_window(hwnd):
            self.log(f"已切到窗口「{title}」。")
            if self.continuous:
                threading.Timer(1.0, lambda: self.scan("切窗口后")).start()
            return True
        self.log(f"切到「{title}」失败（可能被系统拦，点一下任务栏图标试试）。")
        return False

    def _close_app_window(self, target: str) -> bool:
        if not self._switch_to_window(target):
            return False
        return self._window_now("close")

    def _drag(self, command, gen: int) -> bool:
        dest_name = self.aliases.resolve(command.extra.get("dest", ""))
        if cmd_mod.is_risky(dest_name) or dest_name in ("回收站",):
            return self._ask_confirm(
                f"把「{command.target}」拖到「{dest_name}」",
                lambda: self._drag_now(command, gen))
        return self._drag_now(command, gen)

    def _drag_now(self, command, gen: int) -> bool:
        self.ensure_fresh()
        src = find_best(self.aliases.resolve(command.target), self.candidates)
        dst = find_best(self.aliases.resolve(command.extra.get("dest", "")),
                        self.candidates)
        if not src.found or src.ambiguous:
            self.log(f"拖拽失败：找不到或分不清起点「{command.target}」。")
            return False
        if not dst.found or dst.ambiguous:
            self.log(f"拖拽失败：找不到或分不清终点「{command.extra.get('dest')}」。")
            return False
        sx, sy = src.best.center
        dx, dy = dst.best.center
        self.q.put(("show_shapes", [(src.best, "起点", "rect"),
                                    (dst.best, "终点", "arrow")]))
        if not wininput.move_mouse(sx, sy,
                                   should_cancel=lambda: gen != self.generation):
            return False
        time.sleep(max(0, self.preview_ms) / 1000.0)
        if gen != self.generation:
            return False
        ok = wininput.drag_to(dx, dy,
                              should_cancel=lambda: gen != self.generation)
        self.q.put(("hide_marker", None))
        self.log(f"已把「{src.best.name}」拖到「{dst.best.name}」。" if ok
                 else "拖拽被取消。")
        if self.continuous:
            threading.Timer(1.0, lambda: self.scan("拖拽后")).start()
        return ok

    def _phrase(self, command, gen: int) -> bool:
        op = command.extra.get("op", "")
        if op == "save":
            msg = self.phrases.save(command.target, command.text)
            self._sync_store()
            self.log(msg)
            return "已保存" in msg
        if op == "list":
            names = self.phrases.names()
            self.log("常用语：" + ("、".join(names) if names else "还没有，"
                     "说“保存常用语问候为你好呀”添加。"))
            return True
        text = self.phrases.render(command.target)
        if text is None:
            self.log(f"没有常用语「{command.target}」。")
            return False
        return self._type_and_remember(text, gen)

    def _macro(self, command, gen: int) -> bool:
        op = command.extra.get("op", "")
        if op == "start":
            self.log(self.macros.start(command.target))
            return True
        if op == "stop":
            msg = self.macros.stop()
            self._sync_store()
            self.log(msg)
            return "已保存" in msg
        if op == "list":
            names = self.macros.names()
            self.log("宏：" + ("、".join(names) if names else "还没有。"))
            return True
        steps = self.macros.steps_for(command.target)
        if not steps:
            self.log(f"没有宏「{command.target}」。")
            return False
        self.log(f"运行宏「{command.target}」：共 {len(steps)} 步，逐步重扫。")
        return self._run_steps(steps, "宏", 1.0, "宏")

    def _timer(self, command) -> bool:
        op = command.extra.get("op", "")
        if op == "list":
            lines = self.reminders.describe()
            self.log("提醒：\n" + "\n".join(lines) if lines else "没有提醒。")
            return True
        if op == "clear":
            self.log(f"已取消 {self.reminders.clear()} 个提醒。")
            return True
        parsed = ex_mod.parse_reminder(command.text)
        if not parsed:
            self.log("没听懂提醒时间，试试“5分钟后提醒我喝水”或“9点提醒我交作业”。")
            return False
        due, content = parsed
        self.reminders.add(due, content)
        when = time.strftime("%m月%d日 %H:%M", time.localtime(due))
        self.log(f"好，{when} 提醒你：{content}（程序开着才会提醒）。")
        return True

    def _clipboard(self, command) -> bool:
        op = command.extra.get("op", "")
        if op == "history":
            lines = self.clip_history.describe()
            self.log("剪贴板历史：\n" + "\n".join(lines) if lines
                     else "剪贴板历史是空的（敏感内容不会保存）。")
            return True
        if op == "clear":
            self.clip_history.clear()
            self.log("已清空剪贴板历史。")
            return True
        item = self.clip_history.get(command.index + 1)
        if item is None:
            self.log(f"没有第 {command.index + 1} 条剪贴板记录。")
            return False
        if item["kind"] == "image":
            if not wininput.clipboard_set_image_file(item["value"]):
                self.log("图片放进剪贴板失败。")
                return False
        elif not wininput.clipboard_set_text(item["value"]):
            self.log("文字放进剪贴板失败。")
            return False
        wininput.press_combo([0x11], 0x56)  # Ctrl+V
        self.log(f"已粘贴第 {command.index + 1} 条。")
        return True

    def _window_now(self, op: str) -> bool:
        self.log(wininput.window_action(op))
        if self.continuous:
            threading.Timer(1.0, lambda: self.scan("窗口操作后")).start()
        return True

    def _browser(self, command) -> bool:
        op = command.extra.get("op", "")
        if op in ("url", "search"):
            import webbrowser
            url = ex_mod.url_or_search(command.text)
            webbrowser.open(url)
            self.log(f"已打开：{url}")
            return True
        combos = {"new_tab": ([0x11], 0x54), "back": ([0x12], 0x25),
                  "forward": ([0x12], 0x27), "reload": ([0x11], 0x52),
                  "bookmark": ([0x11], 0x44), "find": ([0x11], 0x46),
                  "restore_tab": ([0x11, 0x10], 0x54),
                  "next_tab": ([0x11], 0x09),
                  "prev_tab": ([0x11, 0x10], 0x09),
                  "address_bar": ([0x11], 0x4C),
                  "zoom_reset": ([0x11], 0x30)}
        if op == "copy_url":
            wininput.press_combo([0x11], 0x4C)   # 选中地址栏
            time.sleep(0.2)
            wininput.press_combo([0x11], 0x43)   # 复制
            self.log("已复制当前网址到剪贴板。")
            return True
        if op == "close_tab":
            return self._ask_confirm("关闭当前标签页", lambda: self._combo_now(
                [0x11], 0x57, "已关闭当前标签页。"))
        if op in combos:
            mods, vk = combos[op]
            wininput.press_combo(mods, vk)
            if op == "find" and command.target:
                time.sleep(0.3)
                wininput.type_text(command.target)
            labels = {"new_tab": "已打开新标签页。", "back": "已后退。",
                      "forward": "已前进。", "reload": "已刷新页面。",
                      "bookmark": "已打开收藏对话框，请确认保存。",
                      "find": f"已在页面里查找「{command.target}」。",
                      "restore_tab": "已恢复刚关闭的标签页。",
                      "next_tab": "已切到下一个标签页。",
                      "prev_tab": "已切到上一个标签页。",
                      "address_bar": "已选中地址栏，可直接打字输入网址。",
                      "zoom_reset": "页面缩放已恢复默认。"}
            self.log(labels[op])
            return True
        return False

    def _combo_now(self, mods, vk, msg) -> bool:
        wininput.press_combo(mods, vk)
        self.log(msg)
        return True

    def _file_op(self, command) -> bool:
        op = command.extra.get("op", "")
        if op == "open_folder":
            folder = ex_mod.COMMON_FOLDERS.get(command.target, "")
            return self._open_path(wininput.common_folder(folder))
        if op == "new_folder":
            dest_dir = wininput.common_folder(ex_mod.COMMON_FOLDERS.get(
                command.extra.get("dest_folder", "桌面"), ""))
            name = ex_mod.safe_new_name(command.target, "")
            if not name:
                self.log("文件夹名字不合法，换个名字试试。")
                return False
            path = os.path.join(dest_dir, name)
            if os.path.exists(path):
                self.log(f"已经有这个文件夹了：{path}")
                return False
            try:
                os.makedirs(path)
            except Exception as e:
                self.log(f"新建文件夹失败：{e}")
                return False
            self.log(f"已新建文件夹：{path}")
            return True
        roots = [wininput.common_folder(ex_mod.COMMON_FOLDERS[k])
                 for k in ("桌面", "下载", "文档", "图片")]
        results = wininput.search_files(command.target, roots)
        if not results:
            self.log(f"在桌面/下载/文档/图片里没找到带「{command.target}」的文件。")
            return False
        if op in ("copy_file", "move_file", "rename_file", "delete_file",
                  "compress_file", "extract_file"):
            if len(results) > 1:
                self.pending_files = results[:8]
                lines = [f"有 {len(results)} 个带「{command.target}」的文件，"
                         "为防动错文件，先说“找文件" + command.target
                         + "”确认是哪一个，再重新下命令："]
                lines += [f"  第{i}个：{p}" for i, p in
                          enumerate(self.pending_files, 1)]
                self.log("\n".join(lines))
                return False
            return self._file_manage(command, results[0])
        if op == "open_file" and len(results) == 1:
            return self._open_path(results[0])
        self.pending_files = results[:8]
        lines = [f"找到 {len(results)} 个文件，说第几个打开："]
        lines += [f"  第{i}个：{p}" for i, p in enumerate(self.pending_files, 1)]
        self.log("\n".join(lines))
        return op == "find_file"

    def _file_manage(self, command, src: str) -> bool:
        op = command.extra.get("op", "")
        dest_dir = ""
        if command.extra.get("dest_folder"):
            dest_dir = wininput.common_folder(
                ex_mod.COMMON_FOLDERS.get(command.extra["dest_folder"], ""))
        plan = ex_mod.plan_file_op(op, src, dest_dir,
                                   command.extra.get("new_name", ""))
        if not plan["ok"]:
            self.log(plan["error"])
            return False

        def _do():
            import shutil
            try:
                if op == "delete_file":
                    if not wininput.recycle_file(src):
                        self.log("移到回收站失败（文件可能正被占用）。")
                        return False
                    self.log(f"已把「{os.path.basename(src)}」移到回收站，"
                             "后悔可去回收站还原。")
                elif op == "copy_file":
                    os.makedirs(dest_dir, exist_ok=True)
                    shutil.copy2(src, plan["dest"])
                    self.log(f"已复制到：{plan['dest']}")
                elif op == "move_file":
                    os.makedirs(dest_dir, exist_ok=True)
                    shutil.move(src, plan["dest"])
                    self.log(f"已移动到：{plan['dest']}")
                elif op == "rename_file":
                    os.replace(src, plan["dest"])
                    self.log(f"已重命名为：{os.path.basename(plan['dest'])}")
                elif op == "compress_file":
                    ex_mod.make_zip(src, plan["dest"])
                    self.log(f"已压缩成：{plan['dest']}")
                elif op == "extract_file":
                    count = ex_mod.safe_extract_zip(src, plan["dest"])
                    self.log(f"已解压 {count} 个文件到：{plan['dest']}")
                self.announce("文件操作完成")
                return True
            except Exception as e:
                self.log(f"文件操作失败：{e}（文件可能正被占用或无权限）")
                return False

        if plan["needs_confirm"]:
            return self._ask_confirm(plan["desc"], _do)
        return _do()

    def _web_image_show(self, idx: int) -> bool:
        """下载并钉出第 idx 张网上图片；失败自动试下一张。"""
        folder = os.path.join(wininput.common_folder("Pictures"), "Echo网上图片")
        tried = 0
        while tried < len(self.web_images):
            i = (idx + tried) % len(self.web_images)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            path = os.path.join(folder, f"{self.web_image_query}-{i + 1}-{stamp}.jpg")
            if webimg_mod.download_image(self.web_images[i], path):
                try:
                    from PIL import Image
                    Image.open(path).verify()
                except Exception:
                    tried += 1
                    continue
                self.web_image_idx = i
                self.last_image_path = path
                self.clip_history.add_image(path)
                self.q.put(("close_images", None))
                self.q.put(("pin_image", path))
                self.log(f"已找到「{self.web_image_query}」的图片，"
                         f"第 {i + 1}/{len(self.web_images)} 张，钉在屏幕上。"
                         "说“下一张”换一张，“关闭图片”收起。")
                self.announce("图片找到了")
                return True
            tried += 1
        self.log("找到的图片都下载失败，换个关键词或检查网络再试。")
        return False

    def _image(self, command) -> bool:
        A = cmd_mod
        if command.action == A.IMAGE_SEARCH:
            query = command.text.strip()
            if not query:
                self.log("想找什么图片？比如说“找一张猫的图片”。")
                return False
            self.log(f"正在网上找「{query}」的图片...")
            urls = webimg_mod.search_images(query, 12)
            if not urls:
                self.log("网上没搜到，先打开浏览器图片搜索给你看。")
                import urllib.parse
                import webbrowser
                webbrowser.open("https://cn.bing.com/images/search?q="
                                + urllib.parse.quote(query))
                return False
            self.web_images = urls
            self.web_image_query = query
            return self._web_image_show(0)
        if command.action == A.IMAGE_NEXT:
            if not self.web_images:
                self.log("还没有网上图片，先说“找一张猫的图片”。")
                return False
            step = 1 if command.extra.get("op") == "next" else -1
            return self._web_image_show(self.web_image_idx + step)
        if command.action == A.IMAGE_CLOSE:
            self.q.put(("close_images", None))
            self.log("已关闭悬浮图片。")
            return True
        if command.action == A.IMAGE_PIN:
            path = command.text.strip().strip('"')
            if path and os.path.exists(path):
                self.last_image_path = path
                self.clip_history.add_image(path)
                self.q.put(("pin_image", path))
                self.log("已把图片钉在屏幕上：可拖动，滚轮缩放，右键关闭。")
                return True
            if path:
                command.text = path
                command.action = A.IMAGE_SEARCH
                return self._image(command)
            self.q.put(("choose_image", "pin"))
            self.log("请选择要钉在屏幕上的图片；也可以说“找一张猫的图片”"
                     "让我上网找。")
            return True
        if command.action == A.SCREENSHOT_PIN:
            self.q.put(("pin_screenshot", None))
            self.log("已把当前画面截图钉住（对照用，右键关闭）。")
            return True
        if command.action == A.IMAGE_PASTE:
            path = self.last_image_path
            if not path:
                for item in self.clip_history.items:
                    if item["kind"] == "image":
                        path = item["value"]
                        break
            if path and os.path.exists(path):
                if wininput.clipboard_set_image_file(path):
                    wininput.press_combo([0x11], 0x56)
                    self.log("已把图片粘贴到当前应用（不支持粘贴图片的应用会没反应）。")
                    return True
                self.log("图片放进剪贴板失败。")
                return False
            self.q.put(("choose_image", "paste"))
            self.log("请选择要粘贴的图片。")
            return True
        # 截图 / 保存标注截图 / 复制标注截图
        folder = wininput.common_folder("Pictures")
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if command.action == A.SCREENSHOT:
            path = ex_mod.unique_path(os.path.join(folder, f"截图-{stamp}.png"))
            self._grab_masked().save(path, format="PNG")
            self.last_image_path = path
            self.clip_history.add_image(path)
            self.log(f"截图已保存：{path}"
                     + ("（隐私区域已涂黑）" if self.mask_rects else ""))
            return True
        path = ex_mod.unique_path(os.path.join(folder, f"标注截图-{stamp}.png"))
        self._save_annotated(path)
        self.last_image_path = path
        self.clip_history.add_image(path)
        if command.action == A.COPY_ANNOTATED:
            if wininput.clipboard_set_image_file(path):
                self.log(f"标注截图已复制到剪贴板，可直接粘贴（也已保存：{path}）")
                return True
            self.log(f"标注截图已保存：{path}，但复制到剪贴板失败。")
            return False
        self.log(f"标注截图已保存：{path}（含 {len(self.marks)} 个标记）")
        return True

    def _grab_masked(self):
        """截虚拟桌面：先隐藏标记层，隐私区域涂黑，截完恢复标记。"""
        from PIL import ImageDraw, ImageGrab
        if self.marks:
            self.q.put(("hide_marker", None))
            time.sleep(0.15)
        rect = wininput.virtual_screen_rect()
        img = ImageGrab.grab(bbox=tuple(rect), all_screens=True).convert("RGB")
        if self.mask_rects:
            draw = ImageDraw.Draw(img)
            for x, y, w, h in self.mask_rects:
                draw.rectangle([x - rect[0], y - rect[1],
                                x - rect[0] + w, y - rect[1] + h],
                               fill=(0, 0, 0))
        if self.marks:
            self.q.put(("show_shapes", list(self.marks)))
        return img

    def _save_annotated(self, path: str):
        from PIL import ImageDraw
        rect = wininput.virtual_screen_rect()
        img = self._grab_masked()
        draw = ImageDraw.Draw(img)
        for cand, label, shape in self.marks:
            x, y = cand.x - rect[0], cand.y - rect[1]
            box = [x - 4, y - 4, x + cand.w + 4, y + cand.h + 4]
            if shape == "mask":
                draw.rectangle(box, fill=(0, 0, 0))
            elif shape == "circle":
                draw.ellipse(box, outline=(255, 51, 85), width=4)
            elif shape == "arrow":
                draw.rectangle(box, outline=(255, 51, 85), width=4)
                cx = x + cand.w // 2
                draw.line([cx, y + cand.h + 34, cx, y + cand.h + 6],
                          fill=(255, 51, 85), width=5)
                draw.polygon([(cx - 9, y + cand.h + 16),
                              (cx + 9, y + cand.h + 16),
                              (cx, y + cand.h + 4)], fill=(255, 51, 85))
            else:
                draw.rectangle(box, outline=(255, 51, 85), width=4)
            draw.text((x, max(0, y - 22)), str(label), fill=(255, 51, 85))
        img.save(path, format="PNG")

    def _read_screen(self, command) -> bool:
        if command.action == cmd_mod.STOP_READ:
            self.speaker.stop()
            self.log("已停止朗读。")
            return True
        self.ensure_fresh()
        text = ex_mod.extract_text(self.candidates)
        if not text:
            self.log("当前屏幕没提取到文字，先点“立即识别”再试。")
            return False
        if command.action == cmd_mod.EXTRACT_TEXT:
            if wininput.IS_WINDOWS and wininput.clipboard_set_text(text):
                self.clip_history.add_text(text)
                self.log(f"已提取 {len(text)} 字并复制到剪贴板，可直接粘贴。")
            else:
                self.log("提取到的文字：\n" + text[:1000])
            return True
        if command.action == cmd_mod.SUMMARIZE:
            self.log("屏幕文字摘要（本地抽取）："
                     + ex_mod.extractive_summary(text))
            return True
        self.speaker.speak(text)
        self.log("开始朗读屏幕文字，说“停止朗读”可停。")
        return True

    def _diagnostics(self) -> bool:
        import platform
        lines = ["自检报告（不含截图和任何 Key）：",
                 f"系统：{platform.system()} {platform.release()}",
                 f"Python：{platform.python_version()}"]
        for mod, label in (("PIL", "Pillow 图片库"), ("comtypes", "comtypes UIA 库")):
            try:
                __import__(mod)
                lines.append(f"{label}：正常")
            except Exception:
                lines.append(f"{label}：缺失（重跑启动脚本安装依赖）")
        if wininput.IS_WINDOWS:
            try:
                lines.append(f"虚拟桌面范围：{wininput.virtual_screen_rect()}"
                             "（多显示器含负坐标）")
                lines.append("本程序管理员权限："
                             + ("是" if wininput.own_elevated() else
                                "否（普通窗口够用；管理员窗口需右键以管理员运行）"))
                hwnd, title, _r = wininput.foreground_window()
                lines.append(f"当前前台窗口：{title or '（无）'}")
            except Exception as e:
                lines.append(f"窗口检测失败：{e}")
            lines.append(f"语音：{'运行中' if self.speech.running else '未启动'}")
            lines.append(f"最近识别目标数：{len(self.candidates)}")
            facts = {}
            try:
                env = environment_check()
                lines.append(f"PowerShell：{env.get('powershell') or '未知'}")
                lines.append("中文语音识别器："
                             + ("有" if env.get("zh_speech") else "没有"))
                langs = env.get("ocr_languages") or []
                lines.append("OCR 语言：" + ("、".join(langs) if langs
                                             else "未检测到"))
                facts = {"zh_speech": bool(env.get("zh_speech")),
                         "ocr_zh": bool(env.get("ocr_zh"))}
            except Exception as e:
                lines.append(f"语音/OCR 环境检测失败：{e}")
                facts = {"powershell_ok": False}
            for hint in fr_mod.repair_hints(facts):
                lines.append(hint)
        else:
            lines.append("当前不是 Windows：识别/点击/语音不可用。")
        lines.append("麦克风权限无法靠程序可靠检测：语音没反应时按使用说明"
                     "里“麦克风用不了”一步一步查。")
        self.log("\n".join(lines))
        return True

    def _do_scroll(self, command) -> bool:
        try:
            hwnd, title, rect = wininput.foreground_window()
            if title not in OWN_TITLES and hwnd:
                cx = (rect[0] + rect[2]) // 2
                cy = (rect[1] + rect[3]) // 2
                wininput.move_mouse(cx, cy, smooth_steps=4)
            edge = command.extra.get("edge", "")
            if edge in ("top", "bottom"):
                wininput.press_key(0x24 if edge == "top" else 0x23)
                wininput.scroll(command.direction * 10)
                self.log("已回到顶部。" if edge == "top" else "已滚到底部。")
            else:
                wininput.scroll(command.direction * command.amount)
                self.log(f"已{'向下' if command.direction < 0 else '向上'}"
                         f"滚动 {command.amount} 格。")
            if self.continuous:
                threading.Timer(0.8, lambda: self.scan("滚动后")).start()
            return True
        except Exception as e:
            self.log(f"滚动失败：{e}（目标可能是管理员窗口或带反作弊的游戏）")
            return False


    def _launch_app_by_name(self, target: str,
                            allow_search: bool = False) -> bool:
        """画面上没找到图标时，去桌面/开始菜单找快捷方式直接启动。"""
        if not wininput.IS_WINDOWS:
            return False
        home = os.path.expanduser("~")
        roots = [
            os.path.join(home, "Desktop"),
            r"C:\Users\Public\Desktop",
            os.path.join(os.environ.get("APPDATA", ""),
                         r"Microsoft\Windows\Start Menu\Programs"),
            r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs",
        ]
        path = ex_mod.find_app_shortcut(target, roots)
        if not path:
            # 没装这个应用：有网页版就用浏览器打开
            url = ex_mod.known_site_url(target)
            import webbrowser
            if url:
                webbrowser.open(url)
                self.log(f"电脑上没装「{target}」，已用浏览器打开网页版。")
                self.status(f"正在打开{target}网页版")
                return True
            if allow_search:
                # 不认识的应用也别干等：搜官网/网页版给用户
                from urllib.parse import quote
                webbrowser.open(
                    "https://cn.bing.com/search?q="
                    + quote(f"{target} 官网 网页版"))
                self.log(f"电脑上没装「{target}」，已在浏览器搜索它的"
                         "官网/网页版。")
                self.status(f"正在搜索{target}")
                return True
            return False
        try:
            os.startfile(path)  # noqa: S606 - 启动用户点名的应用快捷方式
        except OSError as e:
            self.log(f"找到「{target}」快捷方式但启动失败：{e}")
            return False
        self.log(f"画面上没找到「{target}」图标，已从快捷方式启动。")
        self.status(f"正在打开{target}")
        if self.continuous:
            threading.Timer(2.0, lambda: self.scan("启动应用后")).start()
        return True

    def _find_and_act(self, command, gen: int) -> bool:
        command.target = self.aliases.resolve(command.target)
        self.ensure_fresh()
        result = find_best(command.target, self.candidates,
                           position=command.position)
        if not result.found:
            if command.action in (cmd_mod.CLICK, cmd_mod.OPEN):
                if self._launch_app_by_name(
                        command.target,
                        allow_search=command.action == cmd_mod.OPEN):
                    return True
            near = "、".join(c.name for _, c in result.ranked[:5])
            self.log(f"没找到「{command.target}」。"
                     + (f"比较接近的有：{near}" if near else
                        "可以先点“立即识别”，或换个说法。"))
            self.status("没找到目标")
            return False
        if result.ambiguous:
            self.pending_ambiguous = result.ranked[:5]
            self.pending_action = command.action
            bounds = candidate_bounds(self.candidates)
            lines = [f"有多个「{command.target}」，已在屏幕上标号，"
                     "请说第几个（或说左上角的/右下角的），或在列表里双击："]
            for i, (s, c) in enumerate(self.pending_ambiguous, 1):
                lines.append(f"  第{i}个（{position_label(c, bounds)}）："
                             f"{c.describe()}（匹配 {s:.0f} 分）")
            self.log("\n".join(lines))
            self.q.put(("candidates",
                        [c for _, c in self.pending_ambiguous]))
            self.q.put(("show_markers",
                        [c for _, c in self.pending_ambiguous]))
            self.status("有多个同名目标，请选择")
            return False
        cand = result.best
        self.log(f"找到「{cand.name}」（匹配 {result.score:.0f} 分，{cand.source}）。")
        if command.action not in (cmd_mod.FIND, cmd_mod.MARK,
                                   cmd_mod.TEACH, cmd_mod.HOVER,
                                   cmd_mod.FIND_ALL) and (
                cmd_mod.is_risky(cand.name)
                or cmd_mod.is_risky(command.target)
                or voice_mod.confidence_decision(
                    command, command.extra.get("confidence", 1.0),
                    cand.name)[0] == "confirm"):
            self._set_pending_confirm(command, cand)
            extra = "（极高风险，需要确认两次）" if (
                cmd_mod.is_extreme_risk(cand.name)
                or cmd_mod.is_extreme_risk(command.target)) else ""
            self.log(f"「{cand.name}」可能是高风险操作{extra}，"
                     "请说“确认”执行，或说“取消”放弃。")
            self.status("等待确认")
            self.q.put(("show_marker", cand))
            return False
        return self._act_on(command, cand, gen)

    def _recheck_before_click(self, command, cand: Candidate):
        """点击前复查：缓存过期或前台窗口已变时重扫并重新匹配，
        目标位置变了用新位置，找不到就取消，绝不点旧坐标。"""
        if not wininput.IS_WINDOWS:
            return cand
        hwnd, title, fg_rect = wininput.foreground_window()
        # OCR 坐标最容易过期（弹窗消失/列表滚动），4 秒后点击前复查；
        # UIA 控件点击时还会复核元素本身，可放宽到 10 秒。
        age_limit = 4 if cand.source == "ocr" else 10
        expired = time.time() - self.scan_time > age_limit
        window_changed = (hwnd not in (0, self.scan_hwnd)
                          and title not in OWN_TITLES
                          and cand.source not in ("taskbar",))
        try:
            plausible = fr_mod.candidate_still_plausible(
                cand.center, wininput.virtual_screen_rect(),
                fg_rect if title not in OWN_TITLES else None, cand.source)
        except Exception:
            plausible = True
        if not expired and not window_changed and plausible:
            return cand
        if not plausible:
            self.log("目标已不在当前窗口/显示器范围内（窗口切换或显示变化），"
                     "重新识别复查…")
        self.log("画面已变化，点击前重新识别复查…")
        self.scan("点击前复查")
        result = find_best(cand.name, self.candidates,
                           position=command.position)
        if not result.found or result.ambiguous:
            self.log(f"复查后「{cand.name}」已不在原处，取消这次点击。")
            return None
        return result.best

    def _act_on(self, command, cand: Candidate, gen: int) -> bool:
        if gen != self.generation:
            self.log("动作已被紧急停止取消。")
            return False
        if command.action != cmd_mod.FIND and not self.only_find:
            cand = self._recheck_before_click(command, cand)
            if cand is None:
                self.q.put(("hide_marker", None))
                return False
        cx, cy = cand.center
        self.q.put(("show_marker", cand))
        origin = None
        if wininput.IS_WINDOWS:
            try:
                origin = wininput.cursor_pos()
            except Exception:
                origin = None
        if command.action == cmd_mod.FIND or self.only_find:
            try:
                wininput.move_mouse(cx, cy)
            except Exception:
                pass
            self.log(f"只找不点：「{cand.name}」在 ({cx}, {cy})，已移动鼠标指给你看。")
            self.status("已找到（只找不点）")
            threading.Timer(2.5, lambda: self.q.put(("hide_marker", None))).start()
            return True

        if command.action in (cmd_mod.MARK, cmd_mod.TEACH, cmd_mod.HOVER):
            try:
                wininput.move_mouse(cx, cy)
            except Exception:
                pass
            if command.action == cmd_mod.MARK:
                shape = command.extra.get("shape", "rect")
                label = command.extra.get("label") or cand.name
                self.marks = [(cand, label, shape)]
                self.q.put(("show_shapes", list(self.marks)))
                self.log(f"已标记「{cand.name}」（只标记不点击，说“清除标记”去掉）。")
            elif command.action == cmd_mod.TEACH:
                self.marks = [(cand, "点这里：" + cand.name, "arrow")]
                self.q.put(("show_shapes", list(self.marks)))
                self.teach_pending = cand
                self.log(f"教学：请点击箭头指的「{cand.name}」。"
                         "你自己点，或者说“下一步”我帮你点。")
            else:
                self.log(f"已把鼠标悬停在「{cand.name}」上（不点击）。")
            self.status("已标记" if command.action != cmd_mod.HOVER else "已悬停")
            return True

        # 管理员窗口 / 全屏游戏：提前说清点不了的原因，不假装点了
        if wininput.IS_WINDOWS and cand.source not in ("taskbar", "desktop"):
            try:
                hwnd, _title, _rect = wininput.foreground_window()
                if (hwnd and wininput.window_elevated(hwnd)
                        and not wininput.own_elevated()):
                    self.log("目标窗口以管理员身份运行，普通权限点不了。"
                             "需要时右键启动脚本选“以管理员身份运行”再试。")
                    self.status("目标是管理员窗口，点不了")
                    self.q.put(("hide_marker", None))
                    return False
                if hwnd and wininput.is_fullscreen(hwnd):
                    self.log("提示：当前是全屏窗口，独占全屏/带反作弊的游戏"
                             "可能拦截合成点击；点不动时把游戏改成无边框窗口模式。")
            except Exception:
                pass

        # 点击前预览：平滑移动到目标、停顿，用户移动鼠标则取消
        try:
            moved = wininput.move_mouse(
                cx, cy, should_cancel=lambda: gen != self.generation)
            if not moved:
                self.q.put(("hide_marker", None))
                return False
        except Exception as e:
            self.log(f"移动鼠标失败：{e}")
            return False
        self.status(f"即将点击「{cand.name}」，移动鼠标可取消")
        deadline = time.time() + max(0, self.preview_ms) / 1000.0
        while time.time() < deadline:
            if gen != self.generation:
                self.q.put(("hide_marker", None))
                return False
            time.sleep(0.05)
            try:
                mx, my = wininput.cursor_pos()
            except Exception:
                break
            if abs(mx - cx) > 14 or abs(my - cy) > 14:
                self.log("你移动了鼠标，已取消这次点击。")
                self.status("已取消")
                self.q.put(("hide_marker", None))
                return False
        if gen != self.generation:
            self.q.put(("hide_marker", None))
            return False

        action = command.action
        try:
            if action in (cmd_mod.CLICK, cmd_mod.OPEN) and try_invoke(cand):
                self.log(f"已通过控件接口激活「{cand.name}」。")
            elif action == cmd_mod.DOUBLE_CLICK or (
                    action == cmd_mod.OPEN and cand.source in ("desktop", "ocr")):
                wininput.click("left", double=True)
                self.log(f"已双击「{cand.name}」。")
            elif action == cmd_mod.RIGHT_CLICK:
                wininput.click("right")
                self.log(f"已右键「{cand.name}」。")
            elif action == cmd_mod.MIDDLE_CLICK:
                wininput.click("middle")
                self.log(f"已中键点击「{cand.name}」。")
            elif action == cmd_mod.LONG_PRESS:
                wininput.long_press(
                    0.8, should_cancel=lambda: gen != self.generation)
                self.log(f"已长按「{cand.name}」。")
            elif action in (cmd_mod.HOVER, cmd_mod.MARK, cmd_mod.TEACH):
                self.log(f"已把鼠标悬停在「{cand.name}」上（不点击）。")
            else:
                wininput.click("left")
                self.log(f"已点击「{cand.name}」。")
            self.status("完成")
            ok = True
        except Exception as e:
            self.log(f"点击失败：{e}")
            self.status("点击失败")
            ok = False
        finally:
            threading.Timer(0.6, lambda: self.q.put(("hide_marker", None))).start()
        # 指针归位：不抢用户鼠标（用户已自己动过则不归位）
        if ok and self.return_pointer and origin and wininput.IS_WINDOWS:
            try:
                mx, my = wininput.cursor_pos()
                if abs(mx - cx) <= 14 and abs(my - cy) <= 14:
                    wininput.move_mouse(origin[0], origin[1])
            except Exception:
                pass
        if self.continuous:
            threading.Timer(1.0, lambda: self.scan("动作后")).start()
        return ok

    def click_candidate_async(self, cand: Candidate):
        gen = self.generation
        self.pending_ambiguous = []
        if cmd_mod.is_risky(cand.name) and not self.only_find:
            chosen = cmd_mod.Command(cmd_mod.CLICK, target=cand.name)
            self._set_pending_confirm(chosen, cand)
            extra = "（极高风险，需要确认两次）" \
                if cmd_mod.is_extreme_risk(cand.name) else ""
            self.log(f"「{cand.name}」可能是高风险操作{extra}，"
                     "请说“确认”或在输入框打“确认”执行。")
            self.status("等待确认")
            self.q.put(("show_marker", cand))
            return
        threading.Thread(
            target=self._act_on,
            args=(cmd_mod.Command(cmd_mod.CLICK, target=cand.name), cand, gen),
            daemon=True).start()


class Marker:
    """目标标记框：透明、置顶、鼠标穿透的红框 + 名称/编号。"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self._pool = []
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-transparentcolor", "magenta")
        self.canvas = tk.Canvas(self.win, bg="magenta", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.win.withdraw()
        self._make_click_through()

    def _make_click_through(self):
        wininput.set_click_through(self.win.winfo_id())

    def show(self, cand: Candidate):
        pad = 6
        x, y = cand.x - pad, cand.y - pad
        w, h = cand.w + pad * 2, cand.h + pad * 2 + 22
        self.win.geometry(f"{w}x{h}+{x}+{y}")
        self.canvas.delete("all")
        self.canvas.create_rectangle(
            2, 2, w - 3, h - 24, outline="#ff3355", width=3)
        self.canvas.create_text(
            w // 2, h - 11, text=cand.name[:30], fill="#ff3355",
            font=("Microsoft YaHei UI", 11, "bold"))
        self.win.deiconify()
        self.win.lift()

    def draw_strokes(self, strokes, seconds=20):
        """在屏幕中央画简笔画，透明置顶、鼠标穿透。"""
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        size = min(sw, sh) * 0.55
        ox, oy = (sw - size) / 2, (sh - size) / 2
        self.win.geometry(f"{sw}x{sh}+0+0")
        self.canvas.delete("all")
        for stroke in strokes:
            color = "#22c55e"
            if stroke and isinstance(stroke[0], str):
                color, stroke = stroke
            pts = []
            for x, y in stroke:
                pts += [ox + x / 100 * size, oy + y / 100 * size]
            if len(pts) == 2:
                pts += [pts[0] + 4, pts[1] + 4]
            self.canvas.create_line(*pts, fill=color, width=6,
                                    capstyle="round", joinstyle="round",
                                    smooth=True)
        self.win.deiconify()
        self.win.lift()
        self._make_click_through()
        self.root.after(seconds * 1000, self.hide)

    def show_many(self, candidates: list):
        """重名候选编号标记：第1个/第2个…直接标在屏幕上。"""
        self.hide()
        while len(self._pool) < len(candidates):
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.attributes("-transparentcolor", "magenta")
            canvas = tk.Canvas(win, bg="magenta", highlightthickness=0)
            canvas.pack(fill="both", expand=True)
            win.withdraw()
            self._pool.append((win, canvas))
        for i, cand in enumerate(candidates):
            win, canvas = self._pool[i]
            pad = 6
            w, h = cand.w + pad * 2, cand.h + pad * 2 + 26
            win.geometry(f"{w}x{h}+{cand.x - pad}+{cand.y - pad}")
            canvas.delete("all")
            canvas.create_rectangle(2, 2, w - 3, h - 26,
                                    outline="#ff3355", width=3)
            canvas.create_oval(w // 2 - 13, h - 26, w // 2 + 13, h - 1,
                               fill="#ff3355", outline="#ff3355")
            canvas.create_text(w // 2, h - 13, text=str(i + 1), fill="white",
                               font=("Microsoft YaHei UI", 12, "bold"))
            win.deiconify()
            win.lift()
            self._make_click_through_win(win)

    def show_shapes(self, items: list):
        """多标记：items=[(Candidate, 标签, 形状)]，形状 rect/circle/arrow。
        鼠标穿透，不挡点击。"""
        self.hide()
        while len(self._pool) < len(items):
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.attributes("-transparentcolor", "magenta")
            canvas = tk.Canvas(win, bg="magenta", highlightthickness=0)
            canvas.pack(fill="both", expand=True)
            win.withdraw()
            self._pool.append((win, canvas))
        for i, (cand, label, shape) in enumerate(items):
            win, canvas = self._pool[i]
            pad = 8
            w = max(60, cand.w + pad * 2)
            h = cand.h + pad * 2 + 30
            win.geometry(f"{w}x{h}+{cand.x - pad}+{cand.y - pad - 4}")
            canvas.delete("all")
            color = "#ff3355"
            if shape == "mask":
                canvas.create_rectangle(0, 0, w, h - 24, fill="black",
                                        outline="black")
                canvas.create_text(w // 2, (h - 24) // 2, text="隐私",
                                   fill="white",
                                   font=("Microsoft YaHei UI", 11, "bold"))
                win.deiconify()
                win.lift()
                self._make_click_through_win(win)
                continue
            if shape == "circle":
                canvas.create_oval(2, 6, w - 3, h - 28, outline=color, width=3)
            elif shape == "arrow":
                canvas.create_rectangle(2, 6, w - 3, h - 28,
                                        outline=color, width=3)
                canvas.create_line(w // 2, h - 2, w // 2, h - 26,
                                   fill=color, width=4, arrow="first")
            else:
                canvas.create_rectangle(2, 6, w - 3, h - 28,
                                        outline=color, width=3)
            canvas.create_text(w // 2, h - 14, text=str(label)[:24],
                               fill=color,
                               font=("Microsoft YaHei UI", 11, "bold"))
            win.deiconify()
            win.lift()
            self._make_click_through_win(win)

    def _make_click_through_win(self, win):
        wininput.set_click_through(win.winfo_id())

    def hide(self):
        self.win.withdraw()
        for win, _canvas in self._pool:
            win.withdraw()


class ImagePin:
    """悬浮图片：置顶、可拖动、滚轮缩放、+/- 调透明度、右键关闭。
    作为参考图对照操作，或截图钉住。"""

    def __init__(self, root, image, title="参考图"):
        from PIL import Image, ImageTk
        self.root = root
        self.orig = image.convert("RGB")
        self.scale = min(1.0, 520 / max(1, self.orig.width),
                         420 / max(1, self.orig.height))
        self.alpha = 1.0
        self.win = tk.Toplevel(root)
        self.win.title(title)
        self.win.attributes("-topmost", True)
        self.label = tk.Label(self.win, text="拖动移动 · 滚轮缩放 · +/- 透明度 · 右键关闭",
                              font=("Microsoft YaHei UI", 9), fg="#666666")
        self.label.pack()
        self.img_label = tk.Label(self.win)
        self.img_label.pack()
        self._photo = None
        self._render()
        self._drag = None
        for w in (self.win, self.img_label, self.label):
            w.bind("<Button-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<Button-3>", lambda _e: self.close())
            w.bind("<MouseWheel>", self._on_wheel)
            w.bind("<KeyPress>", self._on_key)
        self.win.focus_set()   # 打开就能用 +/- 调透明度，不用先点一下

    def _on_key(self, event):
        if event.char in ("+", "="):
            self._set_alpha(0.1)
        elif event.char in ("-", "_"):
            self._set_alpha(-0.1)

    def _render(self):
        from PIL import Image, ImageTk
        w, h = ex_mod.pin_render_size(self.orig.width, self.orig.height,
                                      self.scale)
        self._photo = ImageTk.PhotoImage(
            self.orig.resize((w, h), Image.LANCZOS))
        self.img_label.configure(image=self._photo)

    def _start_drag(self, event):
        self._drag = (event.x_root - self.win.winfo_x(),
                      event.y_root - self.win.winfo_y())
        self.win.focus_set()

    def _on_drag(self, event):
        if self._drag:
            self.win.geometry(
                f"+{event.x_root - self._drag[0]}+{event.y_root - self._drag[1]}")

    def _on_wheel(self, event):
        factor = 1.12 if event.delta > 0 else 0.89
        self.scale = max(0.08, min(4.0, self.scale * factor))
        self._render()

    def _set_alpha(self, delta):
        self.alpha = max(0.25, min(1.0, self.alpha + delta))
        try:
            self.win.attributes("-alpha", self.alpha)
        except Exception:
            pass

    def close(self):
        try:
            self.win.destroy()
        except Exception:
            pass


def _round_rect(canvas, x1, y1, x2, y2, r, **kw):
    """在画布上画圆角矩形（弧度角）。"""
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r,
           x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r,
           x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


class RoundedButton(tk.Canvas):
    """圆角胶囊按钮（仿 SayHand 的弧度角）。"""

    def __init__(self, parent, text, command, bg, fg, hover_bg,
                 font, parent_bg):
        self._text = text
        self._command = command
        self._bg, self._fg, self._hover = bg, fg, hover_bg
        self._font = font
        width = max(64, 28 + sum(15 if ord(ch) > 127 else 9
                                 for ch in text))
        super().__init__(parent, width=width, height=36, bg=parent_bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self._width = width
        self._draw(bg)
        self.bind("<Enter>", lambda _e: self._draw(self._hover))
        self.bind("<Leave>", lambda _e: self._draw(self._bg))
        self.bind("<ButtonRelease-1>", lambda _e: self._command())

    def _draw(self, bg):
        self.delete("all")
        _round_rect(self, 1, 1, self._width - 1, 35, 17, fill=bg,
                    outline="")
        self.create_text(self._width // 2, 18, text=self._text,
                         font=self._font, fill=self._fg)

    def set_colors(self, bg, fg, hover):
        self._bg, self._fg, self._hover = bg, fg, hover
        self._draw(bg)

    def configure(self, **kw):
        if "text" in kw:
            self._text = kw.pop("text")
            self._draw(self._bg)
        if kw:
            super().configure(**kw)


def _palette(theme):
    if theme == "light":
        return {"BG": "#f5f5f7", "CARD": "#ffffff", "CARD2": "#ececf0",
                "TEXT": "#1c1f26", "MUTED": "#7a7f8c", "ACCENT": "#23262f",
                "HOVER": "#dcdce2", "AHOVER": "#3a3e4a", "DIV": "#eeeef2",
                "LOG": "#555b68", "ICON": ["#d9dbe2", "#e8eaf0",
                                           "#f4f5f8", "#ffffff"]}
    return {"BG": "#17181c", "CARD": "#22242b", "CARD2": "#2e3038",
            "TEXT": "#ececf1", "MUTED": "#9a9fab", "ACCENT": "#ececf1",
            "HOVER": "#3a3d47", "AHOVER": "#d5d7de", "DIV": "#2e3038",
            "LOG": "#b9bdc9", "ICON": ["#3a3d47", "#2e3038",
                                       "#26282f", "#1d1f24"]}


class Ball:
    """顶部悬浮小球（仿 Skydive/SayHand）：平时只有它，点开面板，
    右键菜单，可拖动。状态文字随 Echo 状态变化。"""

    W, H = 308, 68

    def __init__(self, root, on_toggle, on_stop, menu_items,
                 theme="dark"):
        self.on_toggle = on_toggle
        self.on_stop = on_stop
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        sw = root.winfo_screenwidth()
        self.win.geometry(f"{self.W}x{self.H}+{(sw - self.W) // 2}+10")
        if wininput.IS_WINDOWS:
            try:
                self.win.configure(bg="magenta")
                self.win.attributes("-transparentcolor", "magenta")
            except Exception:
                pass
        self.canvas = tk.Canvas(self.win, width=self.W, height=self.H,
                                bg="magenta" if wininput.IS_WINDOWS
                                else "#f5f5f7",
                                highlightthickness=0, bd=0)
        self.canvas.pack()
        self.theme = theme
        self.status = "就绪"
        self._drag = None
        self._moved = False
        self.menu = tk.Menu(self.win, tearoff=0,
                            font=("Microsoft YaHei UI", 10))
        for label, cmd in menu_items:
            if label == "-":
                self.menu.add_separator()
            else:
                self.menu.add_command(label=label, command=cmd)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Button-3>", self._popup)
        self.draw()

    def draw(self):
        c = self.canvas
        c.delete("all")
        pal = _palette(self.theme)
        _round_rect(c, 4, 6, self.W - 4, 62, 28, fill=pal["CARD"],
                    outline=pal["DIV"])
        for r, col in zip([26, 23, 19, 14], pal["ICON"]):
            c.create_oval(34 - r, 34 - r, 34 + r, 34 + r, fill=col,
                          outline="")
        c.create_polygon(28, 22, 28, 44, 35, 38, 39, 47, 43, 45, 39, 36,
                         47, 36, fill=pal["TEXT"], outline="")
        c.create_text(78, 34, text=self.status, anchor="w",
                      font=("Microsoft YaHei UI", 13), fill=pal["TEXT"])
        c.create_oval(self.W - 52, 16, self.W - 16, 52, fill=pal["CARD2"],
                      outline="")
        c.create_rectangle(self.W - 41, 27, self.W - 27, 41,
                           fill=pal["TEXT"], outline="")

    def hide(self):
        self.win.withdraw()

    def show(self):
        self.win.deiconify()
        self.win.lift()

    def visible(self):
        return self.win.state() != "withdrawn"

    def set_status(self, text):
        text = (text or "就绪").strip()
        if len(text) > 9:
            text = text[:9] + "…"
        if text != self.status:
            self.status = text
            self.draw()

    def _press(self, e):
        self._drag = (e.x_root - self.win.winfo_x(),
                      e.y_root - self.win.winfo_y())
        self._moved = False

    def _motion(self, e):
        if self._drag:
            x, y = e.x_root - self._drag[0], e.y_root - self._drag[1]
            if abs(x - self.win.winfo_x()) + abs(y - self.win.winfo_y()) > 4:
                self._moved = True
            self.win.geometry(f"+{x}+{y}")

    def _release(self, e):
        if self._moved:
            return
        if e.x > self.W - 58:      # 点了停止按钮
            self.on_stop()
        else:
            self.on_toggle()

    def _popup(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def lift(self):
        try:
            self.win.lift()
            self.win.attributes("-topmost", True)
        except Exception:
            pass


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.geometry(f"560x{min(800, self.root.winfo_screenheight() - 60)}")
        self.root.minsize(520, 620)
        self.q: queue.Queue = queue.Queue()
        self.ctrl = Controller(self.q)
        self.marker = Marker(self.root)
        self._candidates_shown: list = []
        self._image_pins: list = []
        self._first_run = not os.path.exists(self._config_path())
        # 清掉上次崩溃残留的临时 OCR 截图/语音词表（只删自己的过期文件）
        try:
            import tempfile
            fr_mod.cleanup_stale_temp(tempfile.gettempdir())
        except Exception:
            pass
        self._load_config()
        self._build_ui()
        self._apply_config_to_ctrl()
        self.ball = Ball(
            self.root, on_toggle=self._toggle_panel,
            on_stop=lambda: self.ctrl.emergency_stop("小球"),
            menu_items=[
                ("展开 / 收起面板", self._toggle_panel),
                ("开始 / 停止语音", self._toggle_speech),
                ("立即识别", lambda: threading.Thread(
                    target=self.ctrl.scan, args=("手动",),
                    daemon=True).start()),
                ("自检", lambda: self.ctrl.handle_command_async(
                    "自检", "界面")),
                ("隐藏小球（Ctrl+Alt+E 找回）", self._toggle_ball),
                ("-", None),
                ("紧急停止", lambda: self.ctrl.emergency_stop("小球菜单")),
                ("退出 Echo", self._on_close),
            ], theme=str(self.cfg.get("theme", "dark")))
        self.status_var.trace_add(
            "write", lambda *_a: self.ball.set_status(self.status_var.get()))
        if not self._first_run:
            self.root.withdraw()   # 平时只有小球，点它展开面板

        if wininput.IS_WINDOWS:
            mode = wininput.set_dpi_awareness()
            self.ctrl.log(f"DPI 模式：{mode}（坐标统一为物理像素）")
            self.hotkey = wininput.HotkeyListener(
                lambda: self.ctrl.emergency_stop("Ctrl+Alt+S"))
            self.hotkey.start()
            self.ball_hotkey = wininput.HotkeyListener(
                lambda: self.root.after(0, self._toggle_ball), vk=0x45)
            self.ball_hotkey.start()
            self.ctrl.log("紧急停止热键 Ctrl+Alt+S 已注册"
                          if self.hotkey.registered else
                          "警告：Ctrl+Alt+S 注册失败（可能被其他程序占用），"
                          "可用红色按钮或说“停止”。")
        else:
            self.ctrl.log("当前不是 Windows：只能查看界面，识别/点击不可用。")

        threading.Thread(target=self.ctrl.watcher_loop, daemon=True,
                         name="watcher").start()
        threading.Thread(target=self._ptt_loop, daemon=True,
                         name="ptt").start()
        self.root.after(120, self._poll_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._hide_panel)
        self.root.bind("<Escape>",
                       lambda _e: self.ctrl.emergency_stop("Esc"))
        self.ctrl.log("Echo已启动。点“立即识别”看当前屏幕，"
                      "或点“开始语音”后说话，例如“点击微信”。")
        if self._first_run:
            self.ctrl.log(
                "第一次运行，先做三件事：\n"
                "  1. 看一遍弹出的权限向导（不用全开，麦克风和中文语音包最重要）。\n"
                "  2. 点“自检”，确认中文语音识别器和 OCR 语言都有；"
                "缺哪项日志里会一步一步告诉你怎么装。\n"
                "  3. 打开微信或浏览器，点“开始语音”说“点击微信”试试；"
                "语音不行先在输入框打字命令。\n"
                "紧急停止随时可用：Ctrl+Alt+S / 说“停止” / 红色按钮。")
            self.root.after(600, self._show_permission_wizard)
            self._save_config()
        if wininput.IS_WINDOWS:
            threading.Timer(0.8, lambda: self.ctrl.scan("启动")).start()
            threading.Thread(target=self._check_update, daemon=True,
                             name="updater").start()

    def _check_update(self):
        """启动时查 GitHub 新版，有就自动更新并重启。失败静默。"""
        import time as _t
        app_dir = os.path.dirname(os.path.abspath(__file__))
        while True:
            _t.sleep(3)
            try:
                cur = upd_mod.local_version(app_dir)
                new = upd_mod.remote_version()
                if new > cur:
                    self.ctrl.log(f"发现新版 v{new}，正在自动更新…")
                    upd_mod.apply_update(app_dir)
                    self.ctrl.log(f"已更新到 v{new}，正在重启。")
                    self.root.after(0, self._restart_self)
                    return
            except Exception as e:
                self.ctrl.log(f"自动更新检查失败（不影响使用）：{e}")
            _t.sleep(60)    # 每分钟查一次

    def _on_update_btn(self):
        self.update_var.set("检查中…")

        def work():
            app_dir = os.path.dirname(os.path.abspath(__file__))
            try:
                cur = upd_mod.local_version(app_dir)
                new = upd_mod.remote_version()
                if new > cur:
                    self.root.after(0, lambda: self.update_var.set(
                        f"更新到 v{new}…"))
                    upd_mod.apply_update(app_dir)
                    self.root.after(0, self._restart_self)
                else:
                    self.root.after(0, lambda: self.update_var.set(
                        f"已是最新 v{cur}"))
            except Exception:
                self.root.after(0, lambda: self.update_var.set(
                    "连不上更新服务器"))

        threading.Thread(target=work, daemon=True).start()

    def _restart_self(self):
        import subprocess
        app_dir = os.path.dirname(os.path.abspath(__file__))
        try:
            # 延时启动，等本进程退出释放单实例锁
            subprocess.Popen(
                [sys.executable, "-c",
                 "import time,subprocess,sys;"
                 "time.sleep(2);"
                 "subprocess.Popen([sys.executable, sys.argv[1]])",
                 os.path.join(app_dir, "main.py")],
                cwd=app_dir)
        except OSError:
            return
        self._on_close()

    def _ptt_loop(self):
        """按键说话：轮询 F8 是否按下，喂给语音门控。"""
        while True:
            time.sleep(0.05)
            if not wininput.IS_WINDOWS:
                continue
            if self.ctrl.voice_gate.mode != voice_mod.MODE_PTT:
                continue
            try:
                if wininput.key_down(0x77):  # F8
                    self.ctrl.voice_gate.note_ptt_down()
            except Exception:
                pass

    # ---- 配置 ----
    def _config_path(self):
        return os.path.join(config_dir(), "config.json")

    def _load_config(self):
        # 配置损坏/被手改错类型时回退默认值，绝不因此启动失败
        raw = None
        try:
            with open(self._config_path(), encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            raw = None
        self.cfg = fr_mod.sanitize_config(raw)

    def _save_config(self):
        try:
            self.cfg = fr_mod.sanitize_config(self.cfg)
            tmp = self._config_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._config_path())
        except Exception:
            pass

    def _apply_config_to_ctrl(self):
        self.ctrl.only_find = bool(self.cfg["only_find"])
        self.ctrl.continuous = bool(self.cfg["continuous"])
        self.ctrl.preview_ms = int(self.cfg["preview_ms"])
        self.ctrl.voice_gate.set_mode(str(self.cfg.get("voice_mode", "always")))
        self.ctrl.return_pointer = bool(self.cfg.get("return_pointer", False))
        self.ctrl.speak_feedback = bool(self.cfg.get("speak_feedback", False))

    # ---- 界面 ----
    def _build_ui(self):
        # ---- 白色极简设置页（仿 SayHand）：一行一个设置 ----
        pal = _palette(str(self.cfg.get("theme", "dark")))
        BG, CARD, CARD2 = pal["BG"], pal["CARD"], pal["CARD2"]
        TEXT, MUTED, ACCENT = pal["TEXT"], pal["MUTED"], pal["ACCENT"]
        HOVER, AHOVER = pal["HOVER"], pal["AHOVER"]
        GREEN = "#22a06b"
        RED = "#dc2626"
        FONT = "Microsoft YaHei UI"
        self.root.configure(bg=BG)
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", background=BG, foreground=TEXT, font=(FONT, 10))
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("TSpinbox", fieldbackground=CARD2, background=CARD2,
                        foreground=TEXT, arrowcolor=TEXT)
        style.configure("TCombobox", fieldbackground=CARD2,
                        background=CARD2, foreground=TEXT, arrowcolor=TEXT)
        style.map("TCombobox", fieldbackground=[("readonly", CARD2)],
                  foreground=[("readonly", TEXT)],
                  selectbackground=[("readonly", CARD2)],
                  selectforeground=[("readonly", TEXT)])
        style.configure("Vertical.TScrollbar", background=CARD2,
                        troughcolor=CARD, arrowcolor=MUTED)

        def btn(parent, text, command, primary=False, danger=False):
            bg = ACCENT if primary else (RED if danger else CARD2)
            hover = AHOVER if primary else ("#b91c1c" if danger
                                               else HOVER)
            fg = (BG if primary else "white") if (primary or danger) else TEXT
            return RoundedButton(parent, text, command, bg, fg, hover,
                                 (FONT, 10, "bold" if primary else "normal"),
                                 parent.cget("bg"))

        # ---- 顶部：小球 + 名字 + 状态 ----
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", pady=(10, 2))
        icon = tk.Canvas(header, width=72, height=72, bg=BG,
                         highlightthickness=0, bd=0)
        icon.pack()
        for r, col in zip([34, 30, 24, 17], pal["ICON"]):
            icon.create_oval(36 - r, 36 - r, 36 + r, 36 + r, fill=col,
                             outline="")
        icon.create_polygon(30, 20, 30, 50, 39, 42, 44, 55, 49, 52, 44, 40,
                            55, 40, fill=TEXT, outline="")
        tk.Label(header, text="Echo", bg=BG, fg=TEXT,
                 font=(FONT, 20, "bold")).pack(pady=(4, 0))
        self.status_var = tk.StringVar(value="就绪")
        st = tk.Frame(header, bg=BG)
        st.pack(pady=(2, 6))
        tk.Label(st, text="●", bg=BG, fg=GREEN, font=(FONT, 10)).pack(
            side="left", padx=(0, 4))
        tk.Label(st, textvariable=self.status_var, bg=BG, fg=MUTED,
                 font=(FONT, 11)).pack(side="left")

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=28)

        # ---- 主操作 ----
        row = tk.Frame(body, bg=BG)
        row.pack(fill="x", pady=(0, 10))
        self.speech_btn = btn(row, "开始语音", self._toggle_speech,
                              primary=True)
        self.speech_btn.pack(side="left")
        btn(row, "停止", lambda: self.ctrl.emergency_stop("按钮"),
            danger=True).pack(side="right")

        row3 = tk.Frame(body, bg=BG)
        row3.pack(fill="x", pady=(0, 4))
        self.cmd_entry = tk.Entry(row3, font=(FONT, 11), bg=CARD, fg=TEXT,
                                  insertbackground=TEXT, relief="flat", bd=0)
        self.cmd_entry.pack(side="left", fill="x", expand=True, ipady=9,
                            padx=(0, 8))
        self.cmd_entry.bind("<Return>", lambda _e: self._send_command())
        btn(row3, "执行", self._send_command, primary=True).pack(side="left")
        tk.Label(body, bg=BG, fg=MUTED, font=(FONT, 9), anchor="w",
                 text="比如：点开微信 / 找一张奶蛙的图片 / 问AI：屏幕上有什么"
                 ).pack(fill="x", pady=(2, 8))

        # ---- 设置（一行一个） ----
        card = tk.Frame(body, bg=CARD)
        card.pack(fill="x")

        def setting_row(label):
            r = tk.Frame(card, bg=CARD)
            r.pack(fill="x", padx=18, pady=5)
            tk.Label(r, text=label, bg=CARD, fg=TEXT,
                     font=(FONT, 11)).pack(side="left")
            return r

        def divider():
            tk.Frame(card, bg=pal["DIV"], height=1).pack(fill="x", padx=18)

        # 语音模式：三段切换
        r = setting_row("说话方式")
        self.voice_mode_var = tk.StringVar(
            value={"always": "常开", "wake": "唤醒词（先说“助手”）",
                   "ptt": "按住 F8 说话"}.get(
                       str(self.cfg.get("voice_mode", "always")), "常开"))
        seg_btns = {}

        def pick_mode(label):
            self.voice_mode_var.set(label)
            for name, b in seg_btns.items():
                if name == label:
                    b.set_colors(ACCENT, BG, AHOVER)
                else:
                    b.set_colors(CARD2, TEXT, HOVER)
            self._on_options()

        for label, short in [("按住 F8 说话", "按住F8"),
                             ("唤醒词（先说“助手”）", "唤醒词"),
                             ("常开", "直接说话")]:
            b = RoundedButton(r, short, lambda l=label: pick_mode(l),
                              CARD2, TEXT, HOVER, (FONT, 10), CARD)
            b.pack(side="right", padx=3)
            seg_btns[label] = b
        pick_mode(self.voice_mode_var.get())
        divider()

        r = setting_row("麦克风")
        self.mic_var = tk.StringVar(value="系统默认")
        self._mic_ids = {"系统默认": ""}
        self.mic_box = ttk.Combobox(r, textvariable=self.mic_var,
                                    state="readonly", width=26,
                                    values=["系统默认"])
        self.mic_box.pack(side="right")
        self.mic_box.bind("<<ComboboxSelected>>",
                          lambda _e: self._on_mic_selected())
        threading.Thread(target=self._load_microphones, daemon=True).start()
        divider()

        def toggle_row(label, var):
            r = setting_row(label)
            holder = {}

            def refresh():
                on = bool(var.get())
                holder["b"].set_colors(
                    ACCENT if on else CARD2, BG if on else TEXT,
                    AHOVER if on else HOVER)
                holder["b"].configure(text="开" if on else "关")

            def flip():
                var.set(not var.get())
                refresh()
                self._on_options()

            holder["b"] = RoundedButton(r, "关", flip, CARD2, TEXT,
                                        HOVER, (FONT, 10), CARD)
            holder["b"].pack(side="right")
            refresh()
            divider()

        self.continuous_var = tk.BooleanVar(value=bool(self.cfg["continuous"]))
        toggle_row("持续识别", self.continuous_var)
        self.only_find_var = tk.BooleanVar(value=bool(self.cfg["only_find"]))
        toggle_row("只找不点", self.only_find_var)
        self.speak_var = tk.BooleanVar(
            value=bool(self.cfg.get("speak_feedback", False)))
        toggle_row("语音播报", self.speak_var)
        self.return_pointer_var = tk.BooleanVar(
            value=bool(self.cfg.get("return_pointer", False)))
        toggle_row("指针归位", self.return_pointer_var)

        r = setting_row("鼠标速度")
        self.preview_var = tk.IntVar(value=int(self.cfg["preview_ms"]))
        speed_btns = {}

        def pick_speed(ms):
            self.preview_var.set(ms)
            for val, b in speed_btns.items():
                if val == ms:
                    b.set_colors(ACCENT, BG, AHOVER)
                else:
                    b.set_colors(CARD2, TEXT, HOVER)
            self._on_options()

        for ms, label in [(150, "快"), (700, "慢")]:
            b = RoundedButton(r, label, lambda m=ms: pick_speed(m),
                              CARD2, TEXT, HOVER, (FONT, 10), CARD)
            b.pack(side="right", padx=3)
            speed_btns[ms] = b
        pick_speed(150 if int(self.cfg["preview_ms"]) <= 400 else 700)
        divider()

        r = setting_row("AI")
        self.ai_state_var = tk.StringVar(value=self._ai_state_text())
        tk.Label(r, textvariable=self.ai_state_var, bg=CARD, fg=MUTED,
                 font=(FONT, 10)).pack(side="right", padx=(8, 0))
        RoundedButton(r, "设置", self._open_ai_settings, CARD2, TEXT,
                      HOVER, (FONT, 10), CARD).pack(side="right")

        divider()
        r = setting_row("外观")
        theme_btns = {}

        def pick_theme(theme):
            if theme == str(self.cfg.get("theme", "dark")):
                return
            self.cfg["theme"] = theme
            self._save_config()
            self._restart_self()

        for theme, label in [("light", "浅色"), ("dark", "深色")]:
            cur = str(self.cfg.get("theme", "dark")) == theme
            b = RoundedButton(
                r, label, lambda t=theme: pick_theme(t),
                ACCENT if cur else CARD2, BG if cur else TEXT,
                AHOVER if cur else HOVER, (FONT, 10), CARD)
            b.pack(side="right", padx=3)
            theme_btns[theme] = b

        divider()
        r = setting_row("更新")
        self.update_var = tk.StringVar(value="")
        tk.Label(r, textvariable=self.update_var, bg=CARD, fg=MUTED,
                 font=(FONT, 10)).pack(side="right", padx=(8, 0))
        RoundedButton(r, "检查更新", self._on_update_btn, CARD2, TEXT,
                      HOVER, (FONT, 10), CARD).pack(side="right")
        try:
            _v = upd_mod.local_version(
                os.path.dirname(os.path.abspath(__file__)))
            self.update_var.set(f"当前 v{_v}")
        except Exception:
            pass

        # ---- 快捷操作 ----
        rowq = tk.Frame(body, bg=BG)
        rowq.pack(fill="x", pady=(6, 0))
        btn(rowq, "擦掉标记", lambda: self.ctrl.handle_command_async(
            "清除标记", "界面")).pack(side="left", padx=(0, 6))
        btn(rowq, "识别", self._on_scan_btn).pack(side="left", padx=3)
        btn(rowq, "权限", lambda: self.ctrl.handle_command_async(
            "权限向导", "界面")).pack(side="right", padx=3)
        btn(rowq, "检查", self._on_check_btn).pack(side="right", padx=3)

        # ---- 详情（识别目标 + 日志，默认收起） ----
        self._detail_open = tk.BooleanVar(value=False)
        rowd = tk.Frame(body, bg=BG)
        rowd.pack(fill="x", pady=(8, 4))
        tk.Label(rowd, text="目标与日志", bg=BG, fg=MUTED,
                 font=(FONT, 10)).pack(side="left")
        self._detail_btn = btn(rowd, "展开", self._toggle_detail)
        self._detail_btn.pack(side="right")

        self._detail = tk.Frame(body, bg=BG)
        list_frame = tk.Frame(self._detail, bg=CARD)
        list_frame.pack(fill="both", expand=True)
        self.cand_list = tk.Listbox(
            list_frame, font=(FONT, 10), bg=CARD, fg=TEXT, bd=0,
            highlightthickness=0, activestyle="none", height=7,
            selectbackground=ACCENT, selectforeground=BG)
        scroll = ttk.Scrollbar(list_frame, orient="vertical",
                               command=self.cand_list.yview)
        self.cand_list.configure(yscrollcommand=scroll.set)
        self.cand_list.pack(side="left", fill="both", expand=True,
                            padx=10, pady=8)
        scroll.pack(side="right", fill="y")
        self.cand_list.bind("<Double-Button-1>", self._on_cand_double_click)
        self.log_text = tk.Text(self._detail, height=7, wrap="word",
                                bg=CARD, fg=pal["LOG"], bd=0,
                                highlightthickness=0, font=(FONT, 9),
                                state="disabled", padx=10, pady=8)
        self.log_text.pack(fill="x", pady=(8, 0))

        # ---- 底部 ----
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", side="bottom", pady=(6, 8))
        try:
            _ver = upd_mod.local_version(
                os.path.dirname(os.path.abspath(__file__)))
        except Exception:
            _ver = 0
        tk.Label(bar, text=f"本地运行 · AI 可选 · v{_ver}", bg=BG,
                 fg=MUTED,
                 font=(FONT, 9)).pack(side="left", padx=28)
        tk.Label(bar, text="点小球收起", bg=BG, fg=MUTED,
                 font=(FONT, 9)).pack(side="right", padx=28)


    def _ai_state_text(self):
        cfg = self.ctrl.ai_cfg
        if not cfg.get("enabled"):
            return "未开"
        parts = []
        for slot, title in (("vision", "看屏"), ("plan", "拆步骤"),
                            ("chat", "其他")):
            if ai_mod.slot_ready(cfg, slot):
                parts.append(title + " " + cfg[slot]["provider"])
        return "、".join(parts) if parts else "缺 Key"

    def _open_ai_settings(self):
        # 短词设置页：看屏与理解分开选，Key 只填在这里、不进聊天
        FONT = "Microsoft YaHei UI"
        pal = _palette(str(self.cfg.get("theme", "dark")))
        BG, CARD, CARD2 = pal["BG"], pal["CARD"], pal["CARD2"]
        TEXT, MUTED, ACCENT = pal["TEXT"], pal["MUTED"], pal["ACCENT"]
        HOVER, AHOVER = pal["HOVER"], pal["AHOVER"]
        cfg = ai_mod.sanitize_ai_config(self.ctrl.ai_cfg)
        win = tk.Toplevel(self.root)
        win.title("AI 设置")
        win.configure(bg=BG)
        win.geometry(f"520x{min(760, win.winfo_screenheight() - 80)}")
        win.transient(self.root)
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=24, pady=12)
        tk.Label(body, text="AI", bg=BG, fg=TEXT,
                 font=(FONT, 16, "bold")).pack(anchor="w")
        tk.Label(body, text="默认关。不填 Key 不联网、不花钱。",
                 bg=BG, fg=MUTED, font=(FONT, 10)).pack(anchor="w",
                                                          pady=(2, 8))
        enabled_var = tk.BooleanVar(value=bool(cfg["enabled"]))
        row = tk.Frame(body, bg=CARD)
        row.pack(fill="x")
        tk.Label(row, text="启用 AI", bg=CARD, fg=TEXT,
                 font=(FONT, 11)).pack(side="left", padx=16, pady=7)
        holder = {}

        def refresh_toggle():
            on = enabled_var.get()
            holder["b"].set_colors(ACCENT if on else CARD2,
                                   BG if on else TEXT,
                                   AHOVER if on else HOVER)
            holder["b"].configure(text="开" if on else "关")

        def flip():
            enabled_var.set(not enabled_var.get())
            refresh_toggle()

        holder["b"] = RoundedButton(row, "关", flip, CARD2, TEXT,
                                    HOVER, (FONT, 10), CARD)
        holder["b"].pack(side="right", padx=18)
        refresh_toggle()

        fields = {}
        for slot, title in (("vision", "看屏"), ("plan", "拆步骤"),
                            ("chat", "聊天翻译")):
            tk.Label(body, text=title, bg=BG, fg=TEXT,
                     font=(FONT, 12, "bold")).pack(anchor="w", pady=(9, 4))
            card = tk.Frame(body, bg=CARD)
            card.pack(fill="x")
            vars_ = {}
            for key, label, show in (("provider", "服务商", None),
                                     ("model", "模型", None),
                                     ("base_url", "接口", None),
                                     ("api_key", "Key", "*")):
                r = tk.Frame(card, bg=CARD)
                if key != "base_url":
                    r.pack(fill="x", padx=16, pady=2)
                tk.Label(r, text=label, bg=CARD, fg=TEXT, width=7,
                         anchor="w", font=(FONT, 11)).pack(side="left")
                var = tk.StringVar(value=cfg[slot][key])
                vars_[key] = var
                if key == "provider":
                    box = ttk.Combobox(r, textvariable=var, state="readonly",
                                       width=28,
                                       values=list(ai_mod.PRESETS))
                    box.pack(side="right")
                    box.bind("<<ComboboxSelected>>",
                             lambda _e, s=slot, v=vars_: self._ai_preset(v, s))
                else:
                    tk.Entry(r, textvariable=var, show=show or "",
                             font=(FONT, 10), bg=CARD2, fg=TEXT, bd=0,
                             relief="flat").pack(side="right", ipady=4,
                                                  fill="x", expand=True)
            fields[slot] = vars_
        tk.Label(body, text="Key 只存在这台电脑。看屏时截图会发给看屏的服务商。",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack(anchor="w",
                                                         pady=(8, 0))
        result_var = tk.StringVar(value="")
        tk.Label(body, textvariable=result_var, bg=BG, fg=MUTED,
                 font=(FONT, 10), wraplength=460,
                 justify="left").pack(anchor="w", pady=(6, 0))

        def collect():
            out = {"enabled": bool(enabled_var.get())}
            for slot in ai_mod.SLOTS:
                out[slot] = {k: v.get().strip()
                             for k, v in fields[slot].items()}
            # 看屏与拆步骤同为 GPT 时，Key 只填一处即可
            if (not out["plan"]["api_key"]
                    and out["plan"]["provider"] == out["vision"]["provider"]):
                out["plan"]["api_key"] = out["vision"]["api_key"]
            return ai_mod.sanitize_ai_config(out)

        def save():
            self.ctrl.set_ai_config(collect())
            self.ai_state_var.set(self._ai_state_text())
            self.ctrl.log("AI 设置已保存：" + self._ai_state_text())
            win.destroy()

        def test():
            cfg_now = collect()
            ready = [s for s in ai_mod.SLOTS
                     if ai_mod.slot_ready(cfg_now, s)]
            if not ready:
                result_var.set("先打开开关并填 Key。")
                return
            result_var.set("测试中…")
            names = {"vision": "看屏", "plan": "拆步骤", "chat": "聊天翻译"}

            def work():
                msgs = []
                for slot in ready:
                    try:
                        ai_mod.chat_completion(
                            cfg_now[slot],
                            [{"role": "user", "content": "只回复：好"}],
                            timeout=30.0)
                        msgs.append(names[slot] + "通了")
                    except ai_mod.AiError as e:
                        msgs.append(names[slot] + "：" + str(e))
                msg = "；".join(msgs)
                try:
                    win.after(0, lambda: result_var.set(msg))
                except Exception:
                    pass
            threading.Thread(target=work, daemon=True).start()

        rowb = tk.Frame(body, bg=BG)
        rowb.pack(fill="x", pady=(10, 0), side="bottom")
        RoundedButton(rowb, "测试", test, CARD2, TEXT, HOVER,
                      (FONT, 10), BG).pack(side="left")
        RoundedButton(rowb, "保存", save, ACCENT, BG, AHOVER,
                      (FONT, 10, "bold"), BG).pack(side="right")

    def _ai_preset(self, vars_, slot):
        cfg = ai_mod.default_ai_config()
        cfg[slot] = {k: v.get() for k, v in vars_.items()}
        ai_mod.apply_preset(cfg, slot, vars_["provider"].get())
        for key in ("model", "base_url"):
            vars_[key].set(cfg[slot][key])

    def _load_microphones(self):
        try:
            mics = list_microphones()
        except Exception:
            mics = []
        def apply():
            self._mic_ids = {"系统默认": ""}
            for endpoint, name in mics:
                self._mic_ids[name] = endpoint
            self.mic_box.configure(values=list(self._mic_ids.keys()))
            saved = str(self.cfg.get("mic_id", ""))
            for name, endpoint in self._mic_ids.items():
                if endpoint and endpoint == saved:
                    self.mic_var.set(name)
                    break
        try:
            self.root.after(0, apply)
        except Exception:
            pass

    def _on_mic_selected(self):
        endpoint = self._mic_ids.get(self.mic_var.get(), "")
        self.cfg["mic_id"] = endpoint
        self._save_config()
        if not endpoint:
            self.ctrl.log("麦克风：系统默认。")
            return
        name = self.mic_var.get()
        def work():
            try:
                set_default_microphone(endpoint)
                self.ctrl.log(f"麦克风已切换为「{name}」（同时设为 Windows "
                              "默认录音设备）。")
                if self.ctrl.speech_on:
                    self.ctrl.stop_speech()
                    self.ctrl.start_speech()
            except Exception as e:
                self.ctrl.log(f"切换麦克风失败：{e}。可在 Windows 设置 > "
                              "系统 > 声音 > 输入 里手动选。")
        threading.Thread(target=work, daemon=True).start()

    def _toggle_detail(self):
        # 展开时把窗口拉高，不然目标列表和日志被挤没
        w, h = self.root.winfo_width(), self.root.winfo_height()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        if self._detail_open.get():
            self._detail.pack_forget()
            self._detail_open.set(False)
            self._detail_btn.configure(text="展开")
            self.root.geometry(f"{w}x{max(700, h - 340)}+{x}+{y}")
        else:
            self._detail.pack(fill="both", expand=True, pady=(0, 6))
            self._detail_open.set(True)
            self._detail_btn.configure(text="收起")
            max_h = self.root.winfo_screenheight() - 60
            new_h = min(max_h, h + 340)
            new_y = max(0, min(y, self.root.winfo_screenheight() - new_h))
            self.root.geometry(f"{w}x{new_h}+{x}+{new_y}")

    def _on_options(self):
        if not hasattr(self, "continuous_var"):
            return   # 界面还没建完
        self.cfg["continuous"] = bool(self.continuous_var.get())
        self.cfg["only_find"] = bool(self.only_find_var.get())
        self.cfg["voice_mode"] = {
            "常开": voice_mod.MODE_ALWAYS,
            "唤醒词（先说“助手”）": voice_mod.MODE_WAKE,
            "按住 F8 说话": voice_mod.MODE_PTT,
        }.get(self.voice_mode_var.get(), voice_mod.MODE_ALWAYS)
        self.cfg["return_pointer"] = bool(self.return_pointer_var.get())
        self.cfg["speak_feedback"] = bool(self.speak_var.get())
        try:
            self.cfg["preview_ms"] = int(self.preview_var.get())
        except Exception:
            pass
        self._apply_config_to_ctrl()
        self._save_config()

    def _toggle_speech(self):
        if self.ctrl.speech_on:
            self.ctrl.stop_speech()
            self.speech_btn.configure(text="开始语音")
            self.ball.set_status("就绪")
        else:
            self.speech_btn.configure(text="停止语音")
            self.ball.set_status("聆听中")
            threading.Thread(target=self.ctrl.start_speech, daemon=True).start()

    def _send_command(self):
        text = self.cmd_entry.get().strip()
        if text:
            self.cmd_entry.delete(0, "end")
            self.ctrl.handle_command_async(text, "文字")

    def _on_cand_double_click(self, _event):
        sel = self.cand_list.curselection()
        if sel and sel[0] < len(self._candidates_shown):
            self.ctrl.click_candidate_async(self._candidates_shown[sel[0]])

    # ---- 图片悬浮（主线程） ----
    def _pin_image_file(self, path):
        try:
            from PIL import Image
            self._image_pins.append(ImagePin(self.root, Image.open(path),
                                             title="参考图"))
        except Exception as e:
            self.ctrl.log(f"打开图片失败：{e}")

    def _pin_screenshot(self):
        try:
            from PIL import ImageGrab
            self.marker.hide()   # 截图前隐藏标记层，不把标记截进去
            self.root.update_idletasks()
            img = ImageGrab.grab(all_screens=True)
            if self.ctrl.marks:
                self.marker.show_shapes(list(self.ctrl.marks))
            self._image_pins.append(ImagePin(self.root, img, title="钉住的截图"))
        except Exception as e:
            self.ctrl.log(f"截图钉住失败：{e}")

    def _magnifier(self, center):
        try:
            from PIL import Image, ImageGrab
            self.marker.hide()
            self.root.update_idletasks()
            rect = wininput.virtual_screen_rect()
            shot = ImageGrab.grab(bbox=tuple(rect), all_screens=True)
            box = ex_mod.magnifier_rect(center[0], center[1], rect)
            crop = shot.crop((box[0] - rect[0], box[1] - rect[1],
                              box[2] - rect[0], box[3] - rect[1]))
            crop = crop.resize((crop.width * 2, crop.height * 2),
                               Image.LANCZOS)
            if self.ctrl.marks:
                self.marker.show_shapes(list(self.ctrl.marks))
            self._image_pins.append(ImagePin(self.root, crop, title="放大镜"))
        except Exception as e:
            self.ctrl.log(f"放大镜失败：{e}")

    def _choose_image(self, mode):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            title="选择图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"),
                       ("所有文件", "*.*")])
        if not path:
            self.ctrl.log("已取消选图片。")
            return
        self.ctrl.last_image_path = path
        self.ctrl.clip_history.add_image(path)
        if mode == "paste":
            threading.Thread(
                target=lambda: self.ctrl.handle_command("粘贴图片", "界面"),
                daemon=True).start()
        else:
            self._pin_image_file(path)
            self.ctrl.log("已把图片钉在屏幕上：可拖动，滚轮缩放，右键关闭。")

    # ---- 迷你状态条 / 权限向导（主线程） ----
    def _toggle_ball(self):
        if self.ball.visible():
            self.ball.hide()
            self.ctrl.log("小球已隐藏，按 Ctrl+Alt+E 找回。")
        else:
            self.ball.show()

    def _open_detail(self):
        if not self._detail_open.get():
            self._toggle_detail()

    def _on_check_btn(self):
        # 结果写在日志里，先把日志展开，不然看起来没反应
        self._open_detail()
        self.status_var.set("检查中")
        self.ctrl.handle_command_async("自检", "界面")

    def _on_scan_btn(self):
        self._open_detail()
        self.status_var.set("识别中")
        threading.Thread(target=self.ctrl.scan, args=("手动",),
                         daemon=True).start()

    def _hide_panel(self):
        # 点窗口的 X 只收起面板到小球，不退出；退出走右键小球菜单
        self._on_options()
        self.root.withdraw()
        self.ball.show()

    def _toggle_panel(self):
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self.root.lift()
        else:
            self.root.withdraw()
        self.ball.lift()

    def _set_mini_bar(self, show: bool):
        # 收起 = 只留顶部小球；展开 = 显示面板
        if show:
            self.root.withdraw()
            self.ball.lift()
        else:
            self.root.deiconify()
            self.root.lift()

    def _show_permission_wizard(self):
        win = tk.Toplevel(self.root)
        win.title("权限向导")
        win.geometry("560x520")
        win.attributes("-topmost", True)
        text = tk.Text(win, wrap="word", font=("Microsoft YaHei UI", 10))
        elevated = False
        if wininput.IS_WINDOWS:
            try:
                elevated = wininput.own_elevated()
            except Exception:
                pass
        text.insert("end", "\n\n".join(ex_mod.permission_checklist(
            wininput.IS_WINDOWS, self.ctrl.speech.running, elevated)))
        text.configure(state="disabled")
        text.pack(fill="both", expand=True, padx=10, pady=10)
        ttk.Button(win, text="知道了", command=win.destroy).pack(pady=6)

    # ---- 队列处理（主线程） ----
    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(str(payload))
                elif kind == "status":
                    self.status_var.set(str(payload))
                    if getattr(self, "_mini_bar", None) is not None:
                        self._mini_status.set(str(payload))
                elif kind == "mini_bar":
                    self._set_mini_bar(bool(payload))
                elif kind == "permission_wizard":
                    self._show_permission_wizard()
                elif kind == "speak_feedback":
                    self.speak_var.set(bool(payload))
                    self.cfg["speak_feedback"] = bool(payload)
                    self._save_config()
                elif kind == "only_find":
                    self.only_find_var.set(bool(payload))
                    self.cfg["only_find"] = bool(payload)
                    self._save_config()
                elif kind == "continuous":
                    self.continuous_var.set(bool(payload))
                    self.cfg["continuous"] = bool(payload)
                    self._save_config()
                elif kind == "voice_mode":
                    self.voice_mode_var.set({
                        "always": "常开",
                        "wake": "唤醒词（先说“助手”）",
                        "ptt": "按住 F8 说话"}.get(str(payload), "常开"))
                    self.cfg["voice_mode"] = str(payload)
                    self._save_config()
                elif kind == "candidates":
                    self._show_candidates(payload)
                elif kind == "show_marker":
                    self.marker.show(payload)
                elif kind == "show_markers":
                    self.marker.show_many(payload)
                elif kind == "show_shapes":
                    self.marker.show_shapes(payload)
                elif kind == "pin_image":
                    self._pin_image_file(payload)
                elif kind == "pin_screenshot":
                    self._pin_screenshot()
                elif kind == "magnifier":
                    self._magnifier(payload)
                elif kind == "close_images":
                    for pin in self._image_pins:
                        pin.close()
                    self._image_pins = []
                elif kind == "choose_image":
                    self._choose_image(payload)
                elif kind == "draw_shape":
                    self.marker.draw_strokes(payload)
                elif kind == "hide_marker":
                    self.marker.hide()
                elif kind == "speech_state":
                    self.speech_btn.configure(
                        text="停止语音" if payload else "开始语音")
        except queue.Empty:
            pass
        try:
            flag = os.path.join(config_dir(), "show.flag")
            if os.path.exists(flag):
                os.remove(flag)
                self.ball.show()
                self.root.deiconify()
                self.root.lift()
        except OSError:
            pass
        self.root.after(500, self._poll_queue)

    def _append_log(self, msg: str):
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {msg}\n")
        # 日志最多保留 400 行
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 400:
            self.log_text.delete("1.0", f"{lines - 400}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _show_candidates(self, candidates: list):
        self._candidates_shown = list(candidates)
        self.cand_list.delete(0, "end")
        for c in self._candidates_shown:
            cx, cy = c.center
            self.cand_list.insert(
                "end", f"{c.name}  [{c.source}]  ({cx}, {cy})")

    def _on_close(self):
        self._on_options()
        self.ctrl.stop_speech()
        if getattr(self, "hotkey", None):
            self.hotkey.stop()
        if getattr(self, "ball_hotkey", None):
            self.ball_hotkey.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def _report_crash(exc: BaseException):
    """pythonw 启动时崩溃没有黑窗口：把原因写进本地日志并弹窗说明，
    日志只含错误堆栈，不含截图。"""
    import traceback
    path = ""
    try:
        path = os.path.join(config_dir(), "crash.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("\n[%Y-%m-%d %H:%M:%S] 启动/运行崩溃\n"))
            f.write("".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__)))
    except Exception:
        pass
    msg = ("Echo没能正常启动。\n\n"
           "先试这三步：\n"
           "1. 确认压缩包已解压，不要在压缩包里直接运行；\n"
           "2. 删掉程序文件夹里的 .venv 文件夹，再双击启动文件；\n"
           "3. 还不行就看崩溃日志最后一行："
           + (path or "%LOCALAPPDATA%\\ScreenHelper\\crash.log"))
    try:
        if wininput.IS_WINDOWS:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, APP_TITLE, 0x10)
        else:
            print(msg, file=sys.stderr)
    except Exception:
        pass


def main():
    if wininput.IS_WINDOWS and not wininput.single_instance_lock():
        # 已在运行：通知它把面板弹出来，不弹提示框
        try:
            with open(os.path.join(config_dir(), "show.flag"), "w") as f:
                f.write("1")
        except OSError:
            pass
        return
    try:
        App().run()
    except Exception as e:
        _report_crash(e)
        raise SystemExit(1) from e


if __name__ == "__main__":
    main()
