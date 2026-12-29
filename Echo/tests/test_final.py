"""最后一轮查漏测试：系统/媒体/浏览器/文件高频入口与稳定性修复。"""
import datetime
import os
import tempfile
import unittest
import zipfile

from screenhelper import commands as C
from screenhelper import extras as ex
from screenhelper import voice as V
from screenhelper import wininput as W


class TestSystemCommands(unittest.TestCase):
    def test_media_and_volume(self):
        cases = {"调大音量": "volume_up", "音量小一点": "volume_down",
                 "静音": "mute", "播放暂停": "play_pause",
                 "暂停播放": "play_pause", "下一首": "next_track",
                 "上一首": "prev_track", "停止播放": "stop_media"}
        for text, op in cases.items():
            cmd = C.parse_command(text)
            self.assertEqual((cmd.action, cmd.extra.get("op")),
                             (C.SYSTEM, op), text)
        # 暂停本身仍是多步任务暂停，不能被媒体抢走
        self.assertEqual(C.parse_command("暂停").action, C.PAUSE_TASK)

    def test_system_entries(self):
        cases = {"打开开始菜单": "start_menu", "打开通知": "notifications",
                 "打开快速设置": "quick_settings",
                 "截图工具": "screenshot_tool",
                 "切换输入法": "input_method", "锁屏": "lock",
                 "清空回收站": "empty_recycle",
                 "把鼠标移到中间": "mouse_center",
                 "屏幕亮一点": "brightness_up"}
        for text, op in cases.items():
            cmd = C.parse_command(text)
            self.assertEqual((cmd.action, cmd.extra.get("op")),
                             (C.SYSTEM, op), text)

    def test_launch_known_apps(self):
        for text, app in {"打开任务管理器": "task_manager",
                          "打开记事本": "notepad",
                          "打开计算器": "calculator",
                          "打开回收站": "recycle_bin",
                          "打开文件资源管理器": "explorer",
                          "打开设置": "settings"}.items():
            cmd = C.parse_command(text)
            self.assertEqual(cmd.extra.get("app"), app, text)
        # 点击设置仍是点屏幕上的设置按钮
        cmd = C.parse_command("点击设置")
        self.assertEqual((cmd.action, cmd.target), (C.CLICK, "设置"))

    def test_mode_toggles_and_repeat(self):
        self.assertEqual(C.parse_command("只找不点").extra,
                         {"op": "only_find", "on": True})
        self.assertEqual(C.parse_command("可以点击了").extra,
                         {"op": "only_find", "on": False})
        self.assertEqual(
            C.parse_command("改成唤醒词模式").extra.get("mode"), "wake")
        self.assertEqual(
            C.parse_command("改成按住说话模式").extra.get("mode"), "ptt")
        self.assertEqual(C.parse_command("再来一次").action, C.REPEAT_LAST)
        self.assertEqual(C.parse_command("点错了").extra.get("op"),
                         "mistake")

    def test_time_date_text(self):
        now = datetime.datetime(2026, 12, 29, 9, 5)  # 周二
        self.assertEqual(ex.now_text("time_query", now), "现在是 9 点 05 分。")
        self.assertIn("星期二", ex.now_text("date_query", now))
        self.assertEqual(C.parse_command("现在几点").extra.get("op"),
                         "time_query")


class TestKeysAndBrowser(unittest.TestCase):
    def test_function_and_combo_keys(self):
        cmd = C.parse_command("按F5")
        self.assertEqual((cmd.action, cmd.key_name), (C.KEY, "f5"))
        cmd = C.parse_command("按Ctrl加C")
        self.assertEqual(cmd.extra, {"mods": [0x11], "vk": 0x43})
        cmd = C.parse_command("按Ctrl加Shift加Esc")
        self.assertEqual(cmd.extra, {"mods": [0x11, 0x10], "vk": 0x1B})
        cmd = C.parse_command("按Win加D")
        self.assertEqual(cmd.extra, {"mods": [0x5B], "vk": 0x44})
        self.assertIsNone(C.parse_key_combo("ctrl+不存在的键"))
        self.assertIsNone(C.parse_key_combo("ctrl"))
        self.assertEqual(C.parse_command("保存文件").key_name, "保存")
        self.assertEqual(C.parse_command("全屏").key_name, "f11")

    def test_browser_tabs_and_url(self):
        cases = {"恢复关闭的标签": "restore_tab",
                 "切换到下一个标签": "next_tab",
                 "切换到上一个标签": "prev_tab",
                 "地址栏": "address_bar", "复制当前网址": "copy_url",
                 "恢复页面缩放": "zoom_reset"}
        for text, op in cases.items():
            cmd = C.parse_command(text)
            self.assertEqual((cmd.action, cmd.extra.get("op")),
                             (C.BROWSER, op), text)
        # 切到微信窗口仍是切窗口
        cmd = C.parse_command("切到微信窗口")
        self.assertEqual(cmd.extra.get("op"), "switch_to")

    def test_scroll_edges(self):
        cmd = C.parse_command("滚到底部")
        self.assertEqual((cmd.action, cmd.extra.get("edge")),
                         (C.SCROLL, "bottom"))
        cmd = C.parse_command("回到顶部")
        self.assertEqual(cmd.extra.get("edge"), "top")

    def test_window_close_app(self):
        cmd = C.parse_command("关闭当前应用")
        self.assertEqual((cmd.action, cmd.extra.get("op")),
                         (C.WINDOW, "close"))
        cmd = C.parse_command("最小化所有窗口")
        self.assertEqual(cmd.extra.get("op"), "minimize_all")


class TestFileZip(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(C.parse_command("压缩文件报告").extra.get("op"),
                         "compress_file")
        self.assertEqual(C.parse_command("把报告压缩").target, "报告")
        self.assertEqual(C.parse_command("解压文件备份").extra.get("op"),
                         "extract_file")
        cmd = C.parse_command("在下载新建文件夹资料")
        self.assertEqual((cmd.target, cmd.extra.get("dest_folder")),
                         ("资料", "下载"))
        cmd = C.parse_command("新建文件夹周报")
        self.assertEqual(cmd.extra.get("dest_folder"), "桌面")

    def test_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "报告.docx")
            open(src, "w").close()
            plan = ex.plan_file_op("compress_file", src)
            self.assertTrue(plan["ok"])
            self.assertFalse(plan["needs_confirm"])
            open(plan["dest"], "w").close()
            self.assertTrue(
                ex.plan_file_op("compress_file", src)["needs_confirm"])
            plan = ex.plan_file_op("extract_file",
                                   os.path.join(tmp, "备份.rar"))
            self.assertFalse(plan["ok"])   # rar 明确说清限制
            self.assertIn("zip", plan["error"])

    def test_make_and_safe_extract(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "报告.txt")
            with open(src, "w", encoding="utf-8") as f:
                f.write("你好")
            dest = os.path.join(tmp, "报告.zip")
            ex.make_zip(src, dest)
            out = os.path.join(tmp, "解压")
            self.assertEqual(ex.safe_extract_zip(dest, out), 1)
            with open(os.path.join(out, "报告.txt"),
                      encoding="utf-8") as f:
                self.assertEqual(f.read(), "你好")

    def test_extract_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            evil = os.path.join(tmp, "evil.zip")
            with zipfile.ZipFile(evil, "w") as z:
                z.writestr("../逃出去.txt", "x")
                z.writestr("正常.txt", "y")
            out = os.path.join(tmp, "out")
            with self.assertRaises(ValueError):
                ex.safe_extract_zip(evil, out)
            # 全量校验先行：一个文件都不写
            self.assertFalse(os.path.exists(os.path.join(tmp, "逃出去.txt")))
            self.assertFalse(os.path.exists(out))

    def test_extract_rejects_too_many(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "many.zip")
            with zipfile.ZipFile(path, "w") as z:
                for i in range(5):
                    z.writestr(f"{i}.txt", "x")
            with self.assertRaises(ValueError):
                ex.safe_extract_zip(path, os.path.join(tmp, "o"),
                                    max_files=3)


class TestStability(unittest.TestCase):
    def test_verb_only_not_misparsed(self):
        for text in ("点击", "双击", "输入", "搜索", "标记"):
            cmd = C.parse_command(text)
            self.assertEqual(cmd.action, C.UNKNOWN, text)
            self.assertTrue(cmd.extra.get("missing_target"), text)

    def test_long_target_capped(self):
        cmd = C.parse_command("点击" + "长" * 500)
        self.assertLessEqual(len(cmd.target), 120)

    def test_low_confidence_new_actions_rejected(self):
        for text in ("锁屏", "清空回收站", "再来一次", "复制当前网址"):
            decision, _ = V.confidence_decision(
                C.parse_command(text), 0.30)
            self.assertEqual(decision, "reject", text)
        decision, _ = V.confidence_decision(C.parse_command("锁屏"), 0.90)
        self.assertEqual(decision, "run")


class _FakeFn:
    pass


class _FakeDll:
    def __getattr__(self, name):
        fn = _FakeFn()
        setattr(self, name, fn)
        return fn


class TestWin32Signatures(unittest.TestCase):
    def test_pointer_functions_declared(self):
        # 64 位下不声明类型，ctypes 会把句柄/指针截断成 32 位 int，
        # GlobalLock 指针截断会让剪贴板读写崩溃。
        import ctypes
        u, k, a = _FakeDll(), _FakeDll(), _FakeDll()
        W._declare_signatures(u, k, a)
        for fn in (k.GlobalAlloc, k.GlobalLock, u.GetClipboardData,
                   u.SetClipboardData, u.GetForegroundWindow,
                   u.FindWindowW, u.MonitorFromWindow, k.OpenProcess,
                   k.CreateMutexW):
            self.assertIs(fn.restype, ctypes.c_void_p)
            self.assertTrue(hasattr(fn, 'argtypes'))
        self.assertEqual(k.GlobalLock.argtypes, [ctypes.c_void_p])



class TestFinalQaFixes(unittest.TestCase):
    """08:00 交付前查漏：换行防误发、图片封顶、截图不覆盖。"""

    def test_type_plan_newline_not_bare_enter(self):
        plan = W.type_plan("你好\n世界")
        self.assertEqual([k for k, _v, _n in plan],
                         ["char", "char", "newline", "char", "char"])
        # \r\n 合并成一次换行但消耗 2 字，typed 计数与原文对齐
        plan = W.type_plan("a\r\nb\rc")
        self.assertEqual(plan, [("char", "a", 1), ("newline", None, 2),
                                ("char", "b", 1), ("newline", None, 1),
                                ("char", "c", 1)])
        self.assertEqual(sum(n for _k, _v, n in plan), len("a\r\nb\rc"))

    def test_type_plan_tab_and_emoji(self):
        plan = W.type_plan("a\tb\U0001F600")
        self.assertEqual([k for k, _v, _n in plan],
                         ["char", "tab", "char", "char"])
        self.assertEqual(W.type_plan(""), [])

    def test_pin_render_size_capped(self):
        # 大图滚轮放大到 4 倍也不能生成几万像素位图
        w, h = ex.pin_render_size(8000, 6000, 4.0)
        self.assertLessEqual(w, 2400)
        self.assertLessEqual(h, 1800)
        self.assertEqual(ex.pin_render_size(400, 300, 1.0), (400, 300))
        w, h = ex.pin_render_size(0, 0, 1.0)
        self.assertGreaterEqual(min(w, h), 40)

    def test_unique_path_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = os.path.join(d, "截图-20261229-080000.png")
            self.assertEqual(ex.unique_path(p1), p1)
            open(p1, "w").close()
            p2 = ex.unique_path(p1)
            self.assertTrue(p2.endswith("-2.png"))
            open(p2, "w").close()
            self.assertTrue(ex.unique_path(p1).endswith("-3.png"))


if __name__ == "__main__":
    unittest.main()
