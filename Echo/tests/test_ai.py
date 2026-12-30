import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from screenhelper import ai


class TestAiConfig(unittest.TestCase):
    def test_default_off_and_not_ready(self):
        cfg = ai.default_ai_config()
        self.assertFalse(cfg["enabled"])
        self.assertFalse(ai.slot_ready(cfg, "chat"))
        self.assertFalse(ai.slot_ready(cfg, "vision"))
        # 用户分工：看屏+拆步骤 GPT，其他 DeepSeek
        self.assertEqual(cfg["vision"]["provider"], "Gemini（免费层）")
        self.assertEqual(cfg["plan"]["provider"], "Gemini（免费层）")
        self.assertEqual(cfg["chat"]["provider"], "DeepSeek")

    def test_sanitize_and_roundtrip(self):
        cfg = ai.sanitize_ai_config(
            {"enabled": True, "chat": {"api_key": " k ", "model": "m",
                                       "base_url": "https://x/v1",
                                       "provider": "自定义"}})
        self.assertTrue(ai.slot_ready(cfg, "chat"))
        self.assertFalse(ai.slot_ready(cfg, "vision"))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ai.json")
            ai.save_ai_config(path, cfg)
            self.assertEqual(ai.load_ai_config(path)["chat"]["api_key"], "k")

    def test_preset_keeps_key(self):
        cfg = ai.default_ai_config()
        cfg["vision"]["api_key"] = "secret"
        ai.apply_preset(cfg, "vision", "DeepSeek")
        self.assertEqual(cfg["vision"]["api_key"], "secret")
        self.assertIn("deepseek", cfg["vision"]["base_url"])


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class TestAiCall(unittest.TestCase):
    def test_chat_completion_and_decision(self):
        seen = {}

        def opener(req, timeout=0):
            seen["url"] = req.full_url
            seen["auth"] = req.headers.get("Authorization")
            return _Resp(json.dumps({"choices": [{"message": {
                "content": '{"command": "点击微信"}'}}]}).encode())

        slot = {"base_url": "https://api.example.com/v1", "model": "m",
                "api_key": "k"}
        reply = ai.chat_completion(slot, [{"role": "user", "content": "hi"}],
                                   opener=opener)
        self.assertEqual(seen["url"],
                         "https://api.example.com/v1/chat/completions")
        self.assertEqual(seen["auth"], "Bearer k")
        self.assertEqual(ai.parse_ai_decision(reply)["command"], "点击微信")

    def test_gemini_preset_and_proxy_hint(self):
        cfg = ai.default_ai_config()
        ai.apply_preset(cfg, "vision", "Gemini（免费层）")
        self.assertEqual(
            cfg["vision"]["base_url"],
            "https://generativelanguage.googleapis.com/v1beta/openai")
        self.assertEqual(cfg["vision"]["model"], "gemini-3.8-flash")

        def opener(req, timeout=0):
            raise OSError("timed out")

        slot = dict(cfg["vision"], api_key="k")
        with self.assertRaises(ai.AiError) as ctx:
            ai.chat_completion(slot, [], opener=opener)
        self.assertIn("全局或系统代理", str(ctx.exception))

    def test_plain_answer_and_bad_url(self):
        self.assertEqual(ai.parse_ai_decision("你好")["answer"], "你好")
        with self.assertRaises(ai.AiError):
            ai.chat_completion({"base_url": "http://x", "model": "m",
                                "api_key": "k"}, [])


if __name__ == "__main__":
    unittest.main()
