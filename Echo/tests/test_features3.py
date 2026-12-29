"""03:30 轮次核心逻辑测试：条件等待、接手暂停、文件管理、虚拟桌面、
切窗口、表格提取、图片 OCR 拼行、播报静音、权限向导。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenhelper import commands as C
from screenhelper import extras as E
from screenhelper import voice as V
from screenhelper.matching import Candidate


def cand(name, x=0, y=0):
    return Candidate(name, x, y, 80, 30, "uia", "button")


class TestParseNew(unittest.TestCase):
    def test_wait_for(self):
        c = C.parse_command("等确定出现")
        self.assertEqual((c.action, c.target, c.extra["op"]),
                         (C.WAIT_FOR, "确定", "appear"))
        c = C.parse_command("等加载消失")
        self.assertEqual(c.extra["op"], "disappear")
        c = C.parse_command("等确定出现再点确定")
        self.assertEqual(c.extra["then_target"], "确定")
        c = C.parse_command("等待保存出现最多60秒")
        self.assertEqual(c.amount, 60)
        c = C.parse_command("等确定出现最多999秒")
        self.assertEqual(c.amount, 120)  # 上限防无限等

    def test_pause_resume(self):
        self.assertEqual(C.parse_command("暂停").action, C.PAUSE_TASK)
        self.assertEqual(C.parse_command("暂停一下").action, C.PAUSE_TASK)
        self.assertEqual(C.parse_command("继续").action, C.RESUME_TASK)
        self.assertEqual(C.parse_command("继续执行").action, C.RESUME_TASK)
        # 停止仍是紧急停止，不被暂停混淆
        self.assertEqual(C.parse_command("停止").action, C.STOP)
        self.assertEqual(C.parse_command("停一下").action, C.STOP)

    def test_file_manage(self):
        c = C.parse_command("把文件报告复制到桌面")
        self.assertEqual((c.action, c.target, c.extra["op"],
                          c.extra["dest_folder"]),
                         (C.FILE_OP, "报告", "copy_file", "桌面"))
        c = C.parse_command("复制文件报告到下载文件夹")
        self.assertEqual((c.extra["op"], c.extra["dest_folder"]),
                         ("copy_file", "下载"))
        c = C.parse_command("把文件报告移动到文档")
        self.assertEqual(c.extra["op"], "move_file")
        c = C.parse_command("把文件报告重命名为周报")
        self.assertEqual((c.extra["op"], c.extra["new_name"]),
                         ("rename_file", "周报"))
        c = C.parse_command("删除文件报告")
        self.assertEqual(c.extra["op"], "delete_file")
        # 拖拽不受文件管理解析影响
        self.assertEqual(C.parse_command("把文件拖到回收站").action, C.DRAG)

    def test_window_desktop_switch(self):
        self.assertEqual(C.parse_command("下一个桌面").extra["op"],
                         "next_desktop")
        self.assertEqual(C.parse_command("新建桌面").extra["op"],
                         "new_desktop")
        self.assertEqual(C.parse_command("关闭当前桌面").extra["op"],
                         "close_desktop")
        c = C.parse_command("切到微信窗口")
        self.assertEqual((c.extra["op"], c.target), ("switch_to", "微信"))
        c = C.parse_command("切换到记事本")
        self.assertEqual((c.extra["op"], c.target), ("switch_to", "记事本"))
        self.assertEqual(C.parse_command("切换窗口").extra["op"], "switch")

    def test_misc_new(self):
        self.assertEqual(C.parse_command("提取表格").action, C.EXTRACT_TABLE)
        self.assertEqual(C.parse_command("提取图片文字").action, C.IMAGE_OCR)
        self.assertEqual(C.parse_command("开启播报").extra["op"], "on")
        self.assertEqual(C.parse_command("别播报了").extra["op"], "off")
        self.assertEqual(C.parse_command("权限向导").action,
                         C.PERMISSION_WIZARD)
        self.assertEqual(C.parse_command("收起成状态条").extra["op"], "show")
        self.assertEqual(C.parse_command("展开助手").extra["op"], "hide")


class TestWaitAndTakeover(unittest.TestCase):
    def test_wait_condition(self):
        cands = [cand("确定"), cand("取消", 100)]
        self.assertTrue(E.wait_condition_met("确定", cands, "appear"))
        self.assertFalse(E.wait_condition_met("保存", cands, "appear"))
        self.assertTrue(E.wait_condition_met("保存", cands, "disappear"))
        self.assertFalse(E.wait_condition_met("确定", cands, "disappear"))

    def test_takeover(self):
        d = E.TakeoverDetector()
        self.assertFalse(d.user_took_over((500, 500)))  # 无基线不误判
        d.note_own_position((100, 100))
        self.assertFalse(d.user_took_over((120, 110)))  # 小抖动不算接手
        self.assertTrue(d.user_took_over((300, 100)))   # 明显移动算接手


class TestTableAndOcrText(unittest.TestCase):
    def test_extract_table(self):
        cands = [cand("姓名", 0, 0), cand("年龄", 200, 2),
                 cand("小明", 0, 40), cand("18", 200, 41),
                 cand("小红", 0, 80), cand("20", 200, 79),
                 cand("孤零零标题", 0, 200)]
        tsv = E.extract_table(cands)
        self.assertEqual(tsv.splitlines()[0], "姓名\t年龄")
        self.assertIn("小明\t18", tsv)
        self.assertNotIn("孤零零标题", tsv)

    def test_no_table(self):
        self.assertEqual(E.extract_table([cand("确定"), cand("取消", 0, 100)]),
                         "")

    def test_ocr_words_to_text(self):
        words = [
            {"text": "你", "x": 0, "y": 0, "w": 20, "h": 20},
            {"text": "好", "x": 22, "y": 0, "w": 20, "h": 20},
            {"text": "hello", "x": 0, "y": 40, "w": 50, "h": 20},
            {"text": "world", "x": 60, "y": 40, "w": 50, "h": 20},
        ]
        self.assertEqual(E.ocr_words_to_text(words), "你好\nhello world")


class TestFilePlan(unittest.TestCase):
    def test_copy_no_confirm_move_confirm(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "报告.docx")
            open(src, "w").close()
            dest = os.path.join(d, "桌面")
            os.makedirs(dest)
            plan = E.plan_file_op("copy_file", src, dest)
            self.assertTrue(plan["ok"] and not plan["needs_confirm"])
            plan = E.plan_file_op("move_file", src, dest)
            self.assertTrue(plan["needs_confirm"])  # 移动要确认
            # 覆盖同名要确认
            open(os.path.join(dest, "报告.docx"), "w").close()
            plan = E.plan_file_op("copy_file", src, dest)
            self.assertTrue(plan["needs_confirm"])
            self.assertIn("覆盖", plan["desc"])
            # 已在目标文件夹
            plan = E.plan_file_op("copy_file", src, d)
            self.assertFalse(plan["ok"])

    def test_rename_and_delete(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "报告.docx")
            open(src, "w").close()
            plan = E.plan_file_op("rename_file", src, new_name="周报")
            self.assertTrue(plan["dest"].endswith("周报.docx"))  # 保留扩展名
            plan = E.plan_file_op("rename_file", src, new_name="../周报")
            self.assertNotIn("..", os.path.basename(plan["dest"]))
            self.assertFalse(E.plan_file_op(
                "rename_file", src, new_name="报告.docx")["ok"])
            plan = E.plan_file_op("delete_file", src)
            self.assertTrue(plan["needs_confirm"])
            self.assertIn("回收站", plan["desc"])

    def test_safe_new_name(self):
        self.assertEqual(E.safe_new_name('a/b:c*?', "x.txt"), "abc.txt")
        self.assertEqual(E.safe_new_name("", "x.txt"), "")


class TestVoiceMuteAndPermissions(unittest.TestCase):
    def test_speaking_mute_stop_pause_pass(self):
        gate = V.VoiceGate()
        gate.note_speaking(5, now=1000.0)
        ok, _t, why = gate.check("点击确定", now=1001.0)
        self.assertFalse(ok)
        self.assertEqual(why, "speaking")
        self.assertTrue(gate.check("停止", now=1001.0)[0])
        self.assertTrue(gate.check("暂停", now=1001.0)[0])
        self.assertTrue(gate.check("点击确定", now=1010.0)[0])

    def test_permission_checklist(self):
        lines = E.permission_checklist(True, False, False)
        text = "\n".join(lines)
        for kw in ("麦克风", "中文语音识别", "中文 OCR", "管理员",
                   "不要默认管理员", "SmartScreen"):
            self.assertIn(kw, text)


if __name__ == "__main__":
    unittest.main()
