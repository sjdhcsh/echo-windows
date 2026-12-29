"""扩展功能测试：打字/标记/图片命令、窗口/浏览器/文件、剪贴板/记忆/宏/定时。"""
import datetime
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenhelper import commands as C
from screenhelper import extras as E
from screenhelper.matching import Candidate


def cand(name, x=0, y=0):
    return Candidate(name=name, x=x, y=y, w=80, h=30, source="uia",
                     control_type="button")


class TestExtendedParse(unittest.TestCase):
    def test_typing(self):
        self.assertEqual(C.parse_command("听写你好").action, C.DICTATE)
        self.assertEqual(C.parse_command("删除上一句").action, C.DELETE_LAST)
        self.assertEqual(C.parse_command("撤销上次输入").action, C.UNDO_TYPE)
        c = C.parse_command("保存常用语问候为你好呀")
        self.assertEqual((c.action, c.target, c.text), (C.PHRASE, "问候", "你好呀"))
        self.assertEqual(C.parse_command("插入常用语问候").extra["op"], "insert")

    def test_mark_teach_drag(self):
        self.assertEqual(C.parse_command("标记确定").action, C.MARK)
        c = C.parse_command("圈出所有删除")
        self.assertTrue(c.extra["all"])
        self.assertEqual(C.parse_command("教我点保存").action, C.TEACH)
        self.assertEqual(C.parse_command("下一步").action, C.NEXT_STEP)
        c = C.parse_command("把报告拖到回收站")
        self.assertEqual((c.action, c.target, c.extra["dest"]),
                         (C.DRAG, "报告", "回收站"))
        self.assertEqual(C.parse_command("中键链接").action, C.MIDDLE_CLICK)
        self.assertEqual(C.parse_command("长按按钮").action, C.LONG_PRESS)
        self.assertEqual(C.parse_command("悬停在头像上").target, "头像")
        c = C.parse_command("数一下有几个确定")
        self.assertEqual(c.action, C.FIND_ALL)
        self.assertTrue(c.extra["count"])

    def test_image_window_browser_file(self):
        self.assertEqual(C.parse_command("放图片").action, C.IMAGE_PIN)
        self.assertEqual(C.parse_command("粘贴图片").action, C.IMAGE_PASTE)
        self.assertEqual(C.parse_command("截图钉住").action, C.SCREENSHOT_PIN)
        self.assertEqual(C.parse_command("保存标注截图").action,
                         C.SAVE_ANNOTATED)
        self.assertEqual(C.parse_command("最小化窗口").extra["op"], "min")
        self.assertEqual(C.parse_command("靠左分屏").extra["op"], "left")
        self.assertEqual(C.parse_command("显示桌面").extra["op"], "desktop")
        c = C.parse_command("搜索天气")
        self.assertEqual((c.action, c.text), (C.BROWSER, "天气"))
        self.assertEqual(C.parse_command("搜索文件报告").action, C.FILE_OP)
        self.assertEqual(C.parse_command("打开下载文件夹").extra["op"],
                         "open_folder")
        self.assertEqual(C.parse_command("新标签").extra["op"], "new_tab")
        self.assertEqual(C.parse_command("刷新页面").extra["op"], "reload")
        # 刷新（重新识别）与刷新页面（浏览器）不能混
        self.assertEqual(C.parse_command("刷新").action, C.REFRESH)

    def test_memory_macro_timer(self):
        c = C.parse_command("记住小绿就是微信")
        self.assertEqual((c.action, c.target, c.text), (C.ALIAS, "小绿", "微信"))
        self.assertEqual(C.parse_command("开始录制宏晨间").extra["op"], "start")
        self.assertEqual(C.parse_command("运行宏晨间").extra["op"], "run")
        self.assertEqual(C.parse_command("5分钟后提醒我喝水").action, C.TIMER)
        c = C.parse_command("粘贴第2条")
        self.assertEqual((c.action, c.index), (C.CLIPBOARD, 1))
        self.assertEqual(C.parse_command("放大页面").action, C.ZOOM)
        self.assertEqual(C.parse_command("向左滚动").action, C.HSCROLL)
        self.assertEqual(C.parse_command("等3秒").amount, 3)
        self.assertEqual(C.parse_command("帮助").action, C.HELP)
        self.assertEqual(C.parse_command("自检").action, C.DIAGNOSTICS)
        self.assertEqual(C.parse_command("提取文字").action, C.EXTRACT_TEXT)
        self.assertEqual(C.parse_command("朗读").action, C.READ_ALOUD)

    def test_no_regression(self):
        self.assertEqual(C.parse_command("点击微信").action, C.CLICK)
        self.assertEqual(C.parse_command("撤销").action, C.KEY)
        self.assertEqual(C.parse_command("搜索框").action, C.CLICK)
        self.assertEqual(C.split_sequence("打开微信，然后点击文件传输助手"),
                         ["打开微信", "点击文件传输助手"])
        # 听写/常用语不拆多步
        self.assertEqual(len(C.split_sequence("听写然后就这样")), 1)


class TestExtrasLogic(unittest.TestCase):
    def test_dictation(self):
        self.assertEqual(E.dictation_to_text("你好逗号世界句号"), "你好，世界。")
        self.assertEqual(E.dictation_to_text("第一行换行第二行"), "第一行\n第二行")
        self.assertEqual(E.last_sentence_len("你好。世界。"), 3)
        self.assertEqual(E.last_sentence_len("没有标点"), 4)

    def test_phrase_template_and_sensitive(self):
        store = E.PhraseStore()
        self.assertIn("已保存", store.save("问候", "今天是{日期} {星期}"))
        out = store.render("问候", datetime.datetime(2026, 12, 29, 9, 0))
        self.assertIn("2026年12月29日", out)
        self.assertIn("不保存", store.save("坏", "密码是123456"))
        self.assertIsNone(store.render("不存在"))

    def test_clipboard_history(self):
        h = E.ClipboardHistory()
        self.assertTrue(h.add_text("第一条"))
        self.assertTrue(h.add_text("第二条"))
        self.assertFalse(h.add_text("验证码是 123456"))
        self.assertEqual(h.get(1)["value"], "第二条")
        self.assertEqual(h.get(2)["value"], "第一条")
        h.add_text("第一条")  # 去重并置顶
        self.assertEqual(h.get(1)["value"], "第一条")
        self.assertEqual(len(h.items), 2)

    def test_alias_and_store(self):
        a = E.AliasMemory()
        self.assertIn("记住了", a.remember("小绿", "微信"))
        self.assertEqual(a.resolve("小绿"), "微信")
        self.assertEqual(a.resolve("别的"), "别的")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "memory.json")
            store = E.JsonStore(path)
            store.data["aliases"] = a.data
            self.assertTrue(store.save())
            self.assertEqual(E.JsonStore(path).data["aliases"], {"小绿": "微信"})

    def test_macro(self):
        book = E.MacroBook()
        book.start("晨间")
        book.record("打开微信")
        book.record("点击文件传输助手")
        self.assertIn("已保存", book.stop())
        self.assertEqual(book.steps_for("晨间"),
                         ["打开微信", "点击文件传输助手"])
        self.assertIsNone(book.steps_for("不存在"))

    def test_reminder_parse(self):
        now = datetime.datetime(2026, 12, 29, 1, 30).timestamp()
        due, text = E.parse_reminder("5分钟后提醒我喝水", now)
        self.assertEqual((due - now, text), (300, "喝水"))
        due, text = E.parse_reminder("两小时后提醒我开会", now)
        self.assertEqual(due - now, 7200)
        due, text = E.parse_reminder("9点提醒我交作业", now)
        self.assertEqual(datetime.datetime.fromtimestamp(due).hour, 9)
        self.assertEqual(text, "交作业")
        due, _ = E.parse_reminder("明天9点半提醒我起床", now)
        dt = datetime.datetime.fromtimestamp(due)
        self.assertEqual((dt.day, dt.hour, dt.minute), (30, 9, 30))
        self.assertIsNone(E.parse_reminder("提醒我一下", now))
        book = E.ReminderBook()
        book.add(now - 1, "到点了")
        self.assertEqual(len(book.due_now(now)), 1)
        self.assertEqual(book.items, [])

    def test_extract_find_all_summary(self):
        cands = [cand("确定", 0, 100), cand("取消", 200, 100),
                 cand("确定", 0, 300), cand("标题", 0, 0)]
        text = E.extract_text(cands)
        self.assertTrue(text.startswith("标题"))
        self.assertEqual(len(E.find_all("确定", cands)), 2)
        summary = E.extractive_summary(
            "这是一个比较长的句子用来测试摘要功能。短句。另一个足够长的句子继续测试。")
        self.assertIn("摘要", summary)

    def test_url_and_files(self):
        self.assertEqual(E.url_or_search("bilibili.com"),
                         "https://bilibili.com")
        self.assertIn("bing.com/search", E.url_or_search("天气 游戏"))
        paths = ["/x/季度报告.docx", "/x/报告.pdf", "/x/照片.jpg"]
        self.assertEqual(E.match_files("报告", paths)[0], "/x/报告.pdf")

    def test_sensitive(self):
        self.assertTrue(E.is_sensitive("我的密码是 abc"))
        self.assertTrue(E.is_sensitive("sk-" + "a" * 24))
        self.assertFalse(E.is_sensitive("今天天气不错"))
        self.assertIn("隐藏", E.redact("验证码 123456"))


if __name__ == "__main__":
    unittest.main()


class WebImageCommandTest(unittest.TestCase):
    def test_search_phrases(self):
        for text, q in [("找一张猫的图片", "猫"), ("给我看奶蛙的图片", "奶蛙"),
                        ("图片：长城", "长城"), ("猫的图片", "猫"),
                        ("搜索一下熊猫图", "熊猫"), ("我想看大海的照片", "大海")]:
            c = C.parse_command(text)
            self.assertEqual(c.action, C.IMAGE_SEARCH, text)
            self.assertEqual(c.text, q, text)

    def test_next_prev_and_local_pin_unchanged(self):
        self.assertEqual(C.parse_command("下一张").action, C.IMAGE_NEXT)
        self.assertEqual(C.parse_command("上一张").extra.get("op"), "prev")
        self.assertEqual(C.parse_command("放图片").action, C.IMAGE_PIN)
        self.assertEqual(C.parse_command("搜索天气").action, C.BROWSER)


class FindAppShortcutTest(unittest.TestCase):
    def test_exact_match_wins(self):
        from screenhelper.extras import find_app_shortcut
        with tempfile.TemporaryDirectory() as d:
            for name in ("微信.lnk", "微信开发者工具.lnk", "记事本.txt"):
                open(os.path.join(d, name), "w").close()
            self.assertTrue(
                find_app_shortcut("微信", [d]).endswith("微信.lnk"))
            self.assertEqual(find_app_shortcut("不存在的应用", [d]), "")
            self.assertEqual(find_app_shortcut("", [d]), "")
