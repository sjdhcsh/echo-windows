"""05:00 打包与容错轮次：首启提示、配置清洗、桥接失败、风险分级。"""
import os
import queue
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenhelper import bridges, commands as cmd, firstrun as fr  # noqa: E402
from screenhelper.matching import Candidate  # noqa: E402


class TestSanitizeConfig(unittest.TestCase):
    def test_corrupt_types_fall_back(self):
        cfg = fr.sanitize_config({"preview_ms": "快", "voice_mode": "乱写",
                                  "only_find": "yes", "continuous": False})
        self.assertEqual(cfg["preview_ms"], 700)
        self.assertEqual(cfg["voice_mode"], "always")
        self.assertFalse(cfg["only_find"])
        self.assertFalse(cfg["continuous"])

    def test_ranges_clamped_and_non_dict(self):
        self.assertEqual(fr.sanitize_config({"preview_ms": 99999})
                         ["preview_ms"], 3000)
        self.assertEqual(fr.sanitize_config({"preview_ms": -5})
                         ["preview_ms"], 0)
        self.assertEqual(fr.sanitize_config("坏了"), fr.default_config())
        self.assertEqual(fr.sanitize_config(None), fr.default_config())
        self.assertEqual(fr.sanitize_config({"voice_mode": "ptt"})
                         ["voice_mode"], "ptt")


class TestRepairHints(unittest.TestCase):
    def test_each_failure_has_numbered_steps(self):
        for facts, needle in [
                ({"python_ok": False}, "Python"),
                ({"deps_ok": False}, ".venv"),
                ({"zh_speech": False}, "时间和语言"),
                ({"microphone": False}, "隐私和安全性"),
                ({"ocr_zh": False}, "语言和区域"),
                ({"ocr_language": "en-US"}, "en-US"),
                ({"powershell_ok": False}, "PowerShell"),
                ({"tkinter_ok": False}, "tkinter")]:
            hints = fr.repair_hints(facts)
            self.assertEqual(len(hints), 1, facts)
            self.assertIn(needle, hints[0])
            self.assertIn("  1. ", hints[0])

    def test_unknown_facts_no_hint(self):
        self.assertEqual(fr.repair_hints({}), [])
        self.assertEqual(fr.repair_hints({"zh_speech": True,
                                          "ocr_language": "zh-Hans-CN"}), [])

    def test_classify_speech_error(self):
        self.assertIn("语音包", fr.classify_speech_error(
            "[no_zh_recognizer] 系统没有中文语音识别器"))
        self.assertIn("麦克风", fr.classify_speech_error(
            "[microphone] No default audio device"))
        self.assertIn("麦克风", fr.classify_speech_error(
            "SetInputToDefaultAudioDevice failed: access is denied"))
        self.assertEqual(fr.classify_speech_error("某种未知错误"), "")

    def test_ocr_language_ok(self):
        self.assertTrue(fr.ocr_language_ok("zh-Hans-CN"))
        self.assertFalse(fr.ocr_language_ok("en-US"))
        self.assertFalse(fr.ocr_language_ok(""))


class TestBackoffAndGeometry(unittest.TestCase):
    def test_backoff_pauses_then_recovers(self):
        b = fr.FailureBackoff(3, 60)
        self.assertTrue(b.should_try(now=100))
        self.assertFalse(b.note_failure(now=100))
        self.assertFalse(b.note_failure(now=100))
        self.assertTrue(b.note_failure(now=100))   # 第 3 次进入暂停
        self.assertFalse(b.should_try(now=120))
        self.assertTrue(b.should_try(now=161))
        b.note_success()
        self.assertTrue(b.should_try(now=120))
        self.assertEqual(b.failures, 0)

    def test_candidate_plausible(self):
        virtual = (-1920, 0, 1920, 1080)   # 双屏含负坐标
        fg = (0, 0, 1000, 800)
        self.assertTrue(fr.candidate_still_plausible(
            (500, 400), virtual, fg, "uia"))
        self.assertFalse(fr.candidate_still_plausible(
            (1500, 400), virtual, fg, "ocr"))       # 已不在前台窗口
        self.assertFalse(fr.candidate_still_plausible(
            (5000, 400), virtual, fg, "uia"))       # 显示器拔掉后落空
        self.assertTrue(fr.candidate_still_plausible(
            (1500, 1050), virtual, fg, "taskbar"))  # 任务栏不受前台限制
        self.assertTrue(fr.point_in_rect(-100, 50, virtual))

    def test_cleanup_stale_temp_only_own_prefix(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.path.join(d, "screenhelper_ocr_old.png")
            new = os.path.join(d, "screenhelper_ocr_new.png")
            other = os.path.join(d, "别人的文件.png")
            for p in (old, new, other):
                open(p, "w").close()
            past = time.time() - 7200
            os.utime(old, (past, past))
            os.utime(other, (past, past))
            self.assertEqual(fr.cleanup_stale_temp(d), 1)
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(new))
            self.assertTrue(os.path.exists(other))
        self.assertEqual(fr.cleanup_stale_temp("/不存在的目录/xyz"), 0)


class TestRiskTiers(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(cmd.risk_tier("确定"), 0)
        self.assertEqual(cmd.risk_tier("删除"), 1)
        self.assertEqual(cmd.risk_tier("发送"), 1)
        self.assertEqual(cmd.risk_tier("确认支付"), 2)
        self.assertEqual(cmd.risk_tier("清空回收站"), 2)
        self.assertEqual(cmd.risk_tier("格式化"), 2)
        self.assertTrue(cmd.is_extreme_risk("立即购买"))


class TestBridgeFailures(unittest.TestCase):
    def _run_with(self, side_effect=None, return_value=None):
        with mock.patch.object(bridges.subprocess, "run",
                               side_effect=side_effect,
                               return_value=return_value):
            return bridges._run_ps1_json("x.ps1", (), 5, "OCR")

    def test_timeout_becomes_chinese_bridge_error(self):
        with self.assertRaises(bridges.BridgeError) as cm:
            self._run_with(side_effect=subprocess.TimeoutExpired("ps", 5))
        self.assertIn("超时", str(cm.exception))

    def test_missing_powershell(self):
        with self.assertRaises(bridges.BridgeError) as cm:
            self._run_with(side_effect=FileNotFoundError("powershell.exe"))
        self.assertIn("powershell", str(cm.exception))

    def test_no_output_and_bad_json(self):
        proc = mock.Mock(stdout="", stderr="boom", returncode=1)
        with self.assertRaises(bridges.BridgeError):
            self._run_with(return_value=proc)
        proc = mock.Mock(stdout="这不是JSON", stderr="", returncode=0)
        with self.assertRaises(bridges.BridgeError):
            self._run_with(return_value=proc)
        proc = mock.Mock(stdout='{"ok": true}', stderr="", returncode=0)
        self.assertEqual(self._run_with(return_value=proc), {"ok": True})

    def test_speech_spawn_failure(self):
        bridge = bridges.SpeechBridge(lambda *a: None, lambda m: None)
        with mock.patch.object(bridges, "IS_WINDOWS", True), \
                mock.patch.object(bridges.subprocess, "Popen",
                                  side_effect=FileNotFoundError("ps")):
            with self.assertRaises(bridges.BridgeError):
                bridge.start()


class TestExtremeDoubleConfirm(unittest.TestCase):
    """极高风险目标：确认一次不执行，再确认才执行；普通高风险一次即可。"""

    def setUp(self):
        os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="screenhelper_test_")
        import main as M
        self.M = M
        self.q = queue.Queue()
        self.ctrl = M.Controller(self.q)
        self.ctrl.preview_ms = 0
        self.ctrl.continuous = False
        self.acted = []
        self.ctrl._act_on = lambda c, cand, gen: \
            self.acted.append(cand.name) or True

    def _logs(self):
        out = []
        while not self.q.empty():
            kind, payload = self.q.get()
            if kind == "log":
                out.append(str(payload))
        return out

    def test_extreme_needs_two_confirms(self):
        cand = Candidate("确认支付", 100, 100, 80, 30, "uia", "button")
        self.ctrl.candidates = [cand]
        self.ctrl.scan_time = time.time()
        self.assertFalse(self.ctrl.handle_command("点击确认支付", "测试"))
        self.assertEqual(self.acted, [])
        self.assertFalse(self.ctrl.handle_command("确认", "测试"))
        self.assertEqual(self.acted, [])          # 第一次确认只复述
        self.assertTrue(any("极高风险" in x for x in self._logs()))
        self.assertTrue(self.ctrl.handle_command("确认", "测试"))
        self.assertEqual(self.acted, ["确认支付"])

    def test_extreme_cancel_between_confirms(self):
        cand = Candidate("清空回收站", 100, 100, 80, 30, "uia", "button")
        self.ctrl.candidates = [cand]
        self.ctrl.scan_time = time.time()
        self.ctrl.handle_command("点击清空回收站", "测试")
        self.ctrl.handle_command("确认", "测试")
        self.ctrl.handle_command("停止", "测试")   # 紧急停止清待确认
        self.assertFalse(self.ctrl.handle_command("确认", "测试"))
        self.assertEqual(self.acted, [])

    def test_normal_risky_single_confirm(self):
        cand = Candidate("删除", 100, 100, 80, 30, "uia", "button")
        self.ctrl.candidates = [cand]
        self.ctrl.scan_time = time.time()
        self.assertFalse(self.ctrl.handle_command("点击删除", "测试"))
        self.assertTrue(self.ctrl.handle_command("确认", "测试"))
        self.assertEqual(self.acted, ["删除"])


if __name__ == "__main__":
    unittest.main()
