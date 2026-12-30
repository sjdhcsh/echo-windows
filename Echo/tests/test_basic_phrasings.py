"""基本命令的常见说法：用户随口怎么说都得懂，不能等试出来才补。"""
import unittest

from screenhelper import commands as C


class BasicPhrasingsTest(unittest.TestCase):
    def test_examples_we_tell_user(self):
        # 程序自己提示过的说法必须能解析（查天气/擦掉标记曾漏）
        self.assertEqual(C.parse_command("查天气").action, C.BROWSER)
        self.assertEqual(C.parse_command("查天气").text, "天气")
        self.assertEqual(C.parse_command("擦掉标记").action, C.CLEAR_MARKS)
        self.assertEqual(C.parse_command("画一只恐龙").action, C.DRAW)

    def test_weather_variants(self):
        for text, query in (("今天天气怎么样", "今天天气"),
                            ("明天天气怎么样", "明天天气"),
                            ("天气怎么样", "天气"),
                            ("查一下天气", "天气")):
            cmd = C.parse_command(text)
            self.assertEqual((cmd.action, cmd.text), (C.BROWSER, query), text)

    def test_screenshot_synonyms(self):
        for text in ("截图", "截屏", "截个屏", "屏幕截图"):
            self.assertEqual(C.parse_command(text).action, C.SCREENSHOT, text)

    def test_file_manager(self):
        for text in ("打开文件管理器", "打开文件资源管理器", "打开文件夹"):
            cmd = C.parse_command(text)
            self.assertEqual(cmd.extra.get("app"), "explorer", text)

    def test_browser_tabs_and_back(self):
        self.assertEqual(C.parse_command("新建标签页").extra["op"],
                         "new_tab")
        self.assertEqual(C.parse_command("关闭标签页").extra["op"],
                         "close_tab")
        self.assertEqual(C.parse_command("返回").extra["op"], "back")

    def test_scroll_edges(self):
        self.assertEqual(C.parse_command("回到底部").extra["edge"],
                         "bottom")
        self.assertEqual(C.parse_command("回到顶部").extra["edge"], "top")

    def test_engine_search(self):
        cmd = C.parse_command("百度搜索猫")
        self.assertEqual((cmd.action, cmd.text), (C.BROWSER, "猫"))

    def test_open_phrasings(self):
        for text in ("打开微信", "点开微信", "把微信打开", "微信打开",
                     "我想打开微信", "打开一下微信", "帮我打开微信"):
            cmd = C.parse_command(text)
            self.assertEqual((cmd.action, cmd.target),
                             (C.OPEN, "微信"), text)

    def test_press_is_click_but_keys_stay_keys(self):
        cmd = C.parse_command("按微信")
        self.assertEqual((cmd.action, cmd.target), (C.CLICK, "微信"))
        self.assertEqual(C.parse_command("按回车").action, C.KEY)
        self.assertEqual(C.parse_command("点击打开").action, C.CLICK)


if __name__ == "__main__":
    unittest.main()


class TestV31Phrasings(unittest.TestCase):
    def test_window_and_clear(self):
        from screenhelper.commands import parse_command
        self.assertEqual(parse_command("回桌面").extra["op"], "desktop")
        self.assertEqual(parse_command("关闭这个窗口").extra["op"], "close")
        c = parse_command("最小化微信")
        self.assertEqual((c.extra["op"], c.target), ("min_app", "微信"))
        self.assertEqual(parse_command("擦掉").action, "clear_marks")
        self.assertEqual(parse_command("发送").action, "send_text")
        self.assertEqual(parse_command("回车").action, "key")

    def test_common_needs(self):
        from screenhelper.commands import parse_command
        for phrase in ("查一下快递", "我的快递到哪了", "我想听周杰伦",
                       "来首歌", "导航到公司", "红烧肉的做法",
                       "美元汇率", "hello是什么意思", "一加一等于几",
                       "附近有什么好吃的", "我想吃火锅"):
            c = parse_command(phrase)
            self.assertEqual(c.action, "browser", phrase)
            self.assertEqual(c.extra.get("op"), "url", phrase)

    def test_drawings_colored(self):
        from screenhelper.extras import DRAWINGS
        for name in ("恐龙", "猫", "爱心", "太阳", "火箭"):
            self.assertTrue(all(isinstance(s, tuple) for s in DRAWINGS[name]),
                            name)
