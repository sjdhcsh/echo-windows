"""夜间优化轮次测试：语音容错/门控、位置词、融合去重、坐标换算、危险拦截。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenhelper import commands as C
from screenhelper import voice as V
from screenhelper.bridges import map_ocr_word, ocr_scale
from screenhelper.matching import (Candidate, candidate_bounds, dedupe, find_best,
                            position_label)
from screenhelper.phonetics import same_sound
from screenhelper.wininput import double_click_gap_ms


def cand(name, x=0, y=0, w=80, h=30, **kw):
    return Candidate(name=name, x=x, y=y, w=w, h=h, **kw)


class TestVoiceTolerance(unittest.TestCase):
    def test_homophone_verbs(self):
        self.assertEqual(C.parse_command("电机微信").target, "微信")
        self.assertEqual(C.parse_command("电机微信").action, C.CLICK)
        self.assertEqual(C.parse_command("双机回收站").action, C.DOUBLE_CLICK)
        self.assertEqual(C.parse_command("又见桌面").action, C.RIGHT_CLICK)
        self.assertEqual(C.parse_command("听只").action, C.STOP)
        self.assertEqual(C.parse_command("却认").action, C.CONFIRM)

    def test_fillers(self):
        self.assertEqual(C.parse_command("请帮我点击微信").target, "微信")
        self.assertEqual(C.parse_command("帮我打开微信").target, "微信")
        cmd = C.parse_command("帮我输入你好")
        self.assertEqual((cmd.action, cmd.text), (C.TYPE_TEXT, "你好"))

    def test_homophone_target_matching(self):
        cands = [cand("微信", 0, 0), cand("确定", 300, 0), cand("保存", 600, 0)]
        self.assertEqual(find_best("威新", cands).best.name, "微信")
        self.assertEqual(find_best("却订", cands).best.name, "确定")
        self.assertEqual(find_best("宝存", cands).best.name, "保存")
        self.assertTrue(same_sound("删除", "山除"))

    def test_stop_variants(self):
        for text in ("停一下", "别动", "算了", "取消操作"):
            self.assertEqual(C.parse_command(text).action, C.STOP, text)


class TestPositionWords(unittest.TestCase):
    def test_parse_position(self):
        cmd = C.parse_command("点击左上角的确定")
        self.assertEqual((cmd.target, cmd.position), ("确定", "top-left"))
        cmd = C.parse_command("右下角的删除")
        self.assertEqual((cmd.target, cmd.position), ("删除", "bottom-right"))
        cmd = C.parse_command("点击中间的播放")
        self.assertEqual((cmd.target, cmd.position), ("播放", "center"))
        cmd = C.parse_command("点击确定")
        self.assertEqual(cmd.position, "")

    def test_position_disambiguates_duplicates(self):
        cands = [cand("确定", 0, 0), cand("确定", 1800, 1000),
                 cand("取消", 900, 500)]
        r = find_best("确定", cands, position="bottom-right")
        self.assertEqual((r.best.x, r.best.y), (1800, 1000))
        self.assertFalse(r.ambiguous)
        r = find_best("确定", cands, position="top-left")
        self.assertEqual((r.best.x, r.best.y), (0, 0))
        # 不带位置词仍然歧义
        self.assertTrue(find_best("确定", cands).ambiguous)

    def test_position_label(self):
        cands = [cand("a", 0, 0), cand("b", 1800, 1000), cand("c", 900, 500)]
        bounds = candidate_bounds(cands)
        self.assertEqual(position_label(cands[0], bounds), "左上")
        self.assertEqual(position_label(cands[1], bounds), "右下")
        self.assertEqual(position_label(cands[2], bounds), "中间")


class TestVoiceGate(unittest.TestCase):
    def test_wake_mode(self):
        gate = V.VoiceGate(V.MODE_WAKE)
        allowed, _, why = gate.check("点击微信", now=100.0)
        self.assertFalse(allowed)
        self.assertEqual(why, "no_wake_word")
        allowed, text, _ = gate.check("助手点击微信", now=101.0)
        self.assertTrue(allowed)
        self.assertEqual(text, "点击微信")
        # 唤醒窗口内可连续下命令
        self.assertTrue(gate.check("向下滚动", now=110.0)[0])
        # 窗口过期后要重新唤醒
        self.assertFalse(gate.check("向下滚动", now=200.0)[0])
        # 只喊唤醒词
        allowed, _, why = gate.check("助手", now=300.0)
        self.assertEqual((allowed, why), (False, "wake_only"))
        self.assertTrue(gate.check("点击微信", now=301.0)[0])

    def test_stop_always_passes(self):
        for mode in V.MODES:
            gate = V.VoiceGate(mode)
            self.assertTrue(gate.check("停止", now=0.0)[0], mode)

    def test_ptt_mode(self):
        gate = V.VoiceGate(V.MODE_PTT)
        self.assertFalse(gate.check("点击微信", now=100.0)[0])
        gate.note_ptt_down(now=100.0)
        self.assertTrue(gate.check("点击微信", now=101.5)[0])
        self.assertFalse(gate.check("点击微信", now=105.0)[0])

    def test_confidence_gate(self):
        risky = C.parse_command("点击删除")
        self.assertEqual(V.confidence_decision(risky, 0.3)[0], "confirm")
        self.assertEqual(V.confidence_decision(risky, 0.9)[0], "run")
        typing = C.parse_command("输入你好")
        self.assertEqual(V.confidence_decision(typing, 0.2)[0], "reject")
        self.assertEqual(V.confidence_decision(typing, 0.9)[0], "run")
        bare = C.parse_command("微信")
        self.assertEqual(V.confidence_decision(bare, 0.1)[0], "reject")
        self.assertEqual(V.confidence_decision(bare, 0.8)[0], "run")
        # 文字命令置信度 1.0 全部放行
        self.assertEqual(V.confidence_decision(risky, 1.0)[0], "run")


class TestSequence(unittest.TestCase):
    def test_split(self):
        self.assertEqual(
            C.split_sequence("打开微信，然后点击文件传输助手"),
            ["打开微信", "点击文件传输助手"])
        self.assertEqual(len(C.split_sequence("点击确定")), 1)
        # 输入文字不拆
        self.assertEqual(C.split_sequence("输入然后再见"), ["输入然后再见"])
        # 最多 6 步
        many = "，然后".join(["点击确定"] * 10)
        self.assertLessEqual(len(C.split_sequence(many)), 6)


class TestFusionDedupe(unittest.TestCase):
    def test_ocr_inside_uia_dropped(self):
        uia = cand("确定", 100, 100, w=120, h=40, source="uia",
                   control_type="button", patterns=["invoke"])
        ocr = cand("确定", 130, 108, w=60, h=24, source="ocr")
        out = dedupe([ocr, uia])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].source, "uia")

    def test_ocr_phrase_covers_single_chars(self):
        phrase = cand("确定", 100, 100, w=64, h=24, source="ocr")
        single = cand("确", 100, 100, w=24, h=24, source="ocr")
        out = dedupe([single, phrase])
        self.assertEqual([c.name for c in out], ["确定"])

    def test_far_duplicates_kept(self):
        out = dedupe([cand("删除", 0, 0), cand("删除", 1500, 900)])
        self.assertEqual(len(out), 2)


class TestCoordinates(unittest.TestCase):
    def test_ocr_scale(self):
        self.assertEqual(ocr_scale(800, 600), 1.6)
        self.assertEqual(ocr_scale(1920, 1080), 1.0)
        self.assertAlmostEqual(ocr_scale(8000, 2000), 0.5)

    def test_map_ocr_word_negative_origin(self):
        # 左侧副屏 left=-1920，放大 1.6 倍 OCR 后坐标除回来
        w = map_ocr_word({"text": "确定", "x": 160, "y": 80, "w": 64, "h": 32},
                         left=-1920, top=0, scale=1.6)
        self.assertEqual((w["x"], w["y"], w["w"], w["h"]),
                         (-1820.0, 50.0, 40.0, 20.0))

    def test_double_click_gap(self):
        self.assertEqual(double_click_gap_ms(500), 120)
        self.assertEqual(double_click_gap_ms(200), 50)
        self.assertEqual(double_click_gap_ms(0), 120)


class TestRisky(unittest.TestCase):
    def test_risky_words(self):
        for w in ("删除", "发送", "确认支付", "清空回收站", "永久删除"):
            self.assertTrue(C.is_risky(w), w)
        self.assertFalse(C.is_risky("确定"))
        self.assertFalse(C.is_risky("保存"))


if __name__ == "__main__":
    unittest.main()
