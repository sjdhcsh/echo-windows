"""核心逻辑测试：命令解析、目标匹配、OCR 合并。跨平台可跑。
运行：在程序目录执行  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenhelper import commands as C
from screenhelper.matching import (Candidate, dedupe, find_best, merge_ocr_words,
                            normalize)


class TestParseCommand(unittest.TestCase):
    def test_click_variants(self):
        for text, target in [("点击微信", "微信"), ("点确定", "确定"),
                             ("点一下保存按钮", "保存"), ("选择第二个选项", "第二个"),
                             ("微信", "微信")]:
            cmd = C.parse_command(text)
            self.assertEqual(cmd.action, C.CLICK, text)
            self.assertEqual(cmd.target, target, text)

    def test_double_right_open_find(self):
        self.assertEqual(C.parse_command("双击回收站").action, C.DOUBLE_CLICK)
        self.assertEqual(C.parse_command("右键桌面").action, C.RIGHT_CLICK)
        cmd = C.parse_command("打开微信")
        self.assertEqual((cmd.action, cmd.target), (C.OPEN, "微信"))
        # 打开设置 = 系统设置（屏幕上的设置按钮说“点击设置”）
        cmd = C.parse_command("打开设置")
        self.assertEqual(cmd.action, C.SYSTEM)
        self.assertEqual(cmd.extra.get("app"), "settings")
        cmd = C.parse_command("查找确定")
        self.assertEqual((cmd.action, cmd.target), (C.FIND, "确定"))

    def test_stop_confirm_refresh(self):
        self.assertEqual(C.parse_command("停止").action, C.STOP)
        self.assertEqual(C.parse_command("取消").action, C.STOP)
        self.assertEqual(C.parse_command("确认").action, C.CONFIRM)
        self.assertEqual(C.parse_command("重新识别").action, C.REFRESH)

    def test_scroll(self):
        cmd = C.parse_command("向下滚动")
        self.assertEqual((cmd.action, cmd.direction), (C.SCROLL, -1))
        cmd = C.parse_command("向上滚动五格")
        self.assertEqual((cmd.direction, cmd.amount), (1, 5))
        cmd = C.parse_command("往下滚一点")
        self.assertEqual(cmd.amount, 1)

    def test_type_and_key(self):
        cmd = C.parse_command("输入你好 World")
        self.assertEqual((cmd.action, cmd.text), (C.TYPE_TEXT, "你好 World"))
        self.assertEqual(C.parse_command("按回车").key_name, "回车")
        self.assertEqual(C.parse_command("复制").action, C.KEY)
        self.assertEqual(C.parse_command("粘贴").key_name, "粘贴")

    def test_select_index(self):
        self.assertEqual(C.parse_command("第一个").index, 0)
        self.assertEqual(C.parse_command("第3个").index, 2)

    def test_risky(self):
        self.assertTrue(C.is_risky("删除"))
        self.assertTrue(C.is_risky("确认支付"))
        self.assertFalse(C.is_risky("确定"))


def cand(name, x=0, y=0, **kw):
    return Candidate(name=name, x=x, y=y, w=80, h=30, **kw)


class TestMatching(unittest.TestCase):
    def test_exact_and_contains(self):
        cands = [cand("微信", 0, 0), cand("确定", 200, 0), cand("取消", 400, 0)]
        r = find_best("微信", cands)
        self.assertTrue(r.found)
        self.assertEqual(r.best.name, "微信")
        self.assertFalse(r.ambiguous)

    def test_alias(self):
        cands = [cand("Microsoft Edge", 0, 0), cand("此电脑", 200, 0)]
        self.assertEqual(find_best("浏览器", cands).best.name, "Microsoft Edge")
        self.assertEqual(find_best("我的电脑", cands).best.name, "此电脑")

    def test_not_found(self):
        r = find_best("不存在的东西xyz", [cand("确定"), cand("取消", 200)])
        self.assertFalse(r.found)

    def test_ambiguous_same_name(self):
        cands = [cand("删除", 0, 0), cand("删除", 600, 400)]
        r = find_best("删除", cands)
        self.assertTrue(r.found)
        self.assertTrue(r.ambiguous)
        self.assertEqual(len(r.ranked), 2)

    def test_disabled_downweighted(self):
        cands = [cand("保存", 0, 0, enabled=False),
                 cand("保存", 300, 0, enabled=True)]
        r = find_best("保存", cands)
        self.assertEqual(r.best.x, 300)

    def test_button_beats_text(self):
        cands = [cand("确定", 0, 0, control_type="text"),
                 cand("确定", 300, 0, control_type="button",
                      patterns=["invoke"])]
        r = find_best("确定", cands)
        self.assertEqual(r.best.x, 300)

    def test_normalize(self):
        self.assertEqual(normalize("ＷｅＣｈａｔ 微信"), "wechat微信")
        self.assertEqual(normalize("确 定"), "确定")

    def test_dedupe(self):
        cands = [cand("微信", 0, 0, source="uia"),
                 cand("微信", 5, 5, source="ocr"),
                 cand("微信", 800, 600, source="ocr")]
        out = dedupe(cands)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].source, "uia")


class TestOcrMerge(unittest.TestCase):
    def test_merge_chinese_chars(self):
        words = [
            {"text": "确", "x": 100, "y": 200, "w": 20, "h": 20},
            {"text": "定", "x": 124, "y": 200, "w": 20, "h": 20},
            {"text": "取", "x": 300, "y": 200, "w": 20, "h": 20},
            {"text": "消", "x": 324, "y": 200, "w": 20, "h": 20},
        ]
        cands = merge_ocr_words(words)
        names = [c.name for c in cands]
        self.assertIn("确定", names)
        self.assertIn("取消", names)
        r = find_best("确定", cands)
        self.assertTrue(r.found)
        self.assertEqual(r.best.name, "确定")


if __name__ == "__main__":
    unittest.main()
