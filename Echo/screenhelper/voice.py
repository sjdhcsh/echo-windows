"""语音门控纯逻辑：唤醒词 / 按键说话 / 置信度拦截。跨平台可测。

模式：
- always：常开，听到就执行（置信度门控仍生效）
- wake：要先说唤醒词（默认“助手”），唤醒后 15 秒内可连续下命令
- ptt：按住 F8 说话，松开后 2 秒内识别到的才算数
任何模式下“停止/取消”都放行——紧急停止不能被门控挡住。
"""
from __future__ import annotations

import re
import time

from . import commands as cmd_mod

MODE_ALWAYS = "always"
MODE_WAKE = "wake"
MODE_PTT = "ptt"
MODES = (MODE_ALWAYS, MODE_WAKE, MODE_PTT)

WAKE_WORDS = ("助手", "小助手")
WAKE_WINDOW_SEC = 15.0
PTT_GRACE_SEC = 2.0

# 置信度门槛：低于此值的危险动作不直接执行
CONF_RISKY_MIN = 0.55    # 高风险目标（删除/发送/付款…）
CONF_BARE_MIN = 0.35     # 裸目标（只说名字就点击）
CONF_TYPE_MIN = 0.45     # 输入文字 / 按键组合


class VoiceGate:
    def __init__(self, mode: str = MODE_ALWAYS, wake_words=WAKE_WORDS):
        self.mode = mode if mode in MODES else MODE_ALWAYS
        self.wake_words = tuple(wake_words)
        self._wake_until = 0.0
        self._ptt_last_down = 0.0
        self._mute_until = 0.0   # 播报期间静音，防听见自己（停止/暂停除外）

    def note_speaking(self, seconds: float, now: float | None = None):
        now = time.time() if now is None else now
        self._mute_until = max(self._mute_until, now + max(0.0, seconds))

    def set_mode(self, mode: str):
        if mode in MODES:
            self.mode = mode
            self._wake_until = 0.0

    def note_ptt_down(self, now: float | None = None):
        self._ptt_last_down = time.time() if now is None else now

    def check(self, text: str, now: float | None = None) -> tuple:
        """返回 (是否放行, 处理后的文本, 拒绝原因)。"""
        now = time.time() if now is None else now
        clean = re.sub(r"\s+", "", text or "")
        if not clean:
            return False, "", "empty"
        parsed = cmd_mod.parse_command(clean)
        if parsed.action in (cmd_mod.STOP, cmd_mod.PAUSE_TASK):
            return True, text, ""
        if now < self._mute_until:
            return False, "", "speaking"
        if self.mode == MODE_ALWAYS:
            return True, text, ""
        if self.mode == MODE_PTT:
            if now - self._ptt_last_down <= PTT_GRACE_SEC:
                return True, text, ""
            return False, "", "ptt_not_held"
        # wake 模式
        for w in self.wake_words:
            if clean.startswith(w):
                rest = clean[len(w):].lstrip("，。！？、,.!? ")
                self._wake_until = now + WAKE_WINDOW_SEC
                if rest:
                    return True, rest, ""
                return False, "", "wake_only"  # 只喊了唤醒词，等下一句
        if now <= self._wake_until:
            self._wake_until = now + WAKE_WINDOW_SEC  # 连续命令续期
            return True, text, ""
        return False, "", "no_wake_word"


def confidence_decision(command, confidence: float, target_name: str = "") -> tuple:
    """置信度门控。返回 (decision, reason)：
    decision: 'run' 直接执行 / 'confirm' 需用户确认 / 'reject' 不执行请重说。
    文字命令 confidence 传 1.0 即可全部放行。"""
    conf = max(0.0, min(1.0, float(confidence)))
    action = command.action
    risky = cmd_mod.is_risky(target_name or command.target)
    if action in (cmd_mod.CLICK, cmd_mod.DOUBLE_CLICK, cmd_mod.RIGHT_CLICK,
                  cmd_mod.OPEN, cmd_mod.MIDDLE_CLICK, cmd_mod.LONG_PRESS,
                  cmd_mod.DRAG) and risky and conf < CONF_RISKY_MIN:
        return "confirm", (f"置信度 {conf:.2f} 偏低且目标可能是高风险操作，"
                           "请确认或重说一遍")
    if action in (cmd_mod.TYPE_TEXT, cmd_mod.KEY, cmd_mod.DICTATE,
                  cmd_mod.PHRASE, cmd_mod.CLIPBOARD, cmd_mod.WINDOW,
                  cmd_mod.FILE_OP, cmd_mod.MACRO, cmd_mod.CLEAR_HISTORY,
                  cmd_mod.DRAG, cmd_mod.SYSTEM, cmd_mod.REPEAT_LAST,
                  cmd_mod.BROWSER) and conf < CONF_TYPE_MIN:
        return "reject", f"置信度 {conf:.2f} 偏低，输入/按键类命令请重说一遍"
    if command.extra.get("bare") and conf < CONF_BARE_MIN:
        return "reject", f"置信度 {conf:.2f} 太低，没听清目标，请重说"
    return "run", ""
