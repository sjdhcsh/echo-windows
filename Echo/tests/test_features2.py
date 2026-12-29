"""02:00 轮次：打字预览/发送分离、标记形状标签、放大镜、隐私遮罩、
任务队列、复制标注的命令解析与核心逻辑测试。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenhelper import commands as C
from screenhelper import extras as ex
from screenhelper.matching import Candidate


class TestTypingPreview(unittest.TestCase):
    def test_preview_command(self):
        cmd = C.parse_command("预览输入这是一段要先看的文字")
        self.assertEqual(cmd.action, C.TYPE_TEXT)
        self.assertTrue(cmd.extra.get("preview"))
        self.assertEqual(cmd.text, "这是一段要先看的文字")

    def test_send_separate(self):
        for s in ("发送消息", "发出去", "发送这段"):
            self.assertEqual(C.parse_command(s).action, C.SEND_TEXT, s)
        # 发送常用语仍是插入常用语，不是发送
        self.assertEqual(C.parse_command("发送常用语问候").action, C.PHRASE)

    def test_needs_preview(self):
        self.assertFalse(ex.needs_preview("短文本"))
        self.assertTrue(ex.needs_preview("长" * 81))
        self.assertTrue(ex.needs_preview("短", force=True))

    def test_preview_hides_sensitive(self):
        out = ex.preview_of("我的密码是 abcdef")
        self.assertIn("不展示原文", out)
        self.assertNotIn("abcdef", out)

    def test_edit_commands(self):
        self.assertEqual(C.parse_command("复制选中").key_name, "复制")
        self.assertEqual(C.parse_command("全选文字").key_name, "全选")
        self.assertEqual(C.parse_command("删除选中").key_name, "删除")
        self.assertEqual(C.parse_command("重做").key_name, "重做")

    def test_preview_not_split(self):
        self.assertEqual(len(C.split_sequence("预览输入你好，然后点击发送")), 1)
        self.assertEqual(len(C.split_sequence("加入队列点击微信")), 1)


class TestMarks(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(C.parse_command("用箭头标记保存").extra["shape"],
                         "arrow")
        self.assertEqual(C.parse_command("画圈标记确定").extra["shape"],
                         "circle")
        self.assertEqual(C.parse_command("画框标记确定").extra["shape"],
                         "rect")
        self.assertEqual(C.parse_command("圈出确定").extra["shape"], "circle")

    def test_label(self):
        cmd = C.parse_command("标记保存标签第一步")
        self.assertEqual(cmd.target, "保存")
        self.assertEqual(cmd.extra["label"], "第一步")

    def test_copy_annotated(self):
        self.assertEqual(C.parse_command("复制标注截图").action,
                         C.COPY_ANNOTATED)


class TestMagnifierPrivacyQueue(unittest.TestCase):
    def test_magnifier_parse(self):
        self.assertEqual(C.parse_command("放大镜").action, C.MAGNIFIER)
        cmd = C.parse_command("放大镜看确定")
        self.assertEqual((cmd.action, cmd.target), (C.MAGNIFIER, "确定"))
        # 放大页面仍是页面缩放
        self.assertEqual(C.parse_command("放大页面").action, C.ZOOM)

    def test_magnifier_rect_clamped_negative(self):
        bounds = (-1920, 0, 1920, 1080)
        box = ex.magnifier_rect(-1900, 20, bounds)
        self.assertGreaterEqual(box[0], -1920)
        self.assertGreaterEqual(box[1], 0)
        self.assertEqual(box[2] - box[0], 440)
        box2 = ex.magnifier_rect(1910, 1070, bounds)
        self.assertLessEqual(box2[2], 1920)
        self.assertLessEqual(box2[3], 1080)

    def test_privacy_parse_and_targets(self):
        self.assertEqual(C.parse_command("隐私遮罩").extra["op"], "on")
        self.assertEqual(C.parse_command("关闭隐私遮罩").extra["op"], "off")
        cands = [Candidate("密码", 0, 0, 100, 30),
                 Candidate("确定", 0, 40, 80, 30),
                 Candidate("验证码", 0, 80, 100, 30),
                 Candidate("13800138000", 0, 120, 100, 30)]
        names = [c.name for c in ex.privacy_targets(cands)]
        self.assertIn("密码", names)
        self.assertIn("验证码", names)
        self.assertNotIn("确定", names)

    def test_queue_parse(self):
        cmd = C.parse_command("加入队列点击微信")
        self.assertEqual((cmd.action, cmd.extra["op"], cmd.text),
                         (C.TASK_QUEUE, "add", "点击微信"))
        self.assertEqual(C.parse_command("查看队列").extra["op"], "list")
        self.assertEqual(C.parse_command("执行队列").extra["op"], "run")
        self.assertEqual(C.parse_command("清空队列").extra["op"], "clear")

    def test_queue_logic(self):
        q = ex.TaskQueue()
        self.assertTrue(q.add("点击微信").startswith("已加入"))
        self.assertIn("敏感", q.add("输入密码123456"))
        self.assertEqual(len(q.items), 1)
        self.assertEqual(q.describe(), ["第1条：点击微信"])
        self.assertEqual(q.clear(), 1)
        for i in range(ex.TaskQueue.MAX):
            q.add(f"命令{i}")
        self.assertIn("已满", q.add("再来一条"))


if __name__ == "__main__":
    unittest.main()
