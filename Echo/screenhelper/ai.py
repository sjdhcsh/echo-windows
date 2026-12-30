"""可选 AI 接入：看屏与理解可分别用不同模型。默认关，不填 Key 不联网。

三个槽位都走 OpenAI 兼容的 /chat/completions 接口（用户 2026-12-29 定）：
- vision（看屏，第 2 项）：默认 GPT，收到缩小后的截图（隐私遮罩已涂黑）；
- plan（理解复杂指令、拆步骤，第 3 项）：默认 GPT；
- chat（其他：聊天、答问题、润色、翻译总结）：默认 DeepSeek。
Key 只存在本机 config_dir()/ai.json，不进日志、不外发给模型以外的地址。
"""
from __future__ import annotations

import base64
import io
import json
import os
import urllib.error
import urllib.request
from . import net

PRESETS = {
    "GPT": {
        "base_url": "https://api.openai.com/v1",
        # Terra 档主打视觉与电脑操作；模型名可在设置里改，测试按钮验通
        "vision_model": "gpt-6.1-terra",
        "plan_model": "gpt-6-luna",
        "chat_model": "gpt-6.1-terra",
    },
    "通义千问": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "vision_model": "qwen-vl-plus",
        "plan_model": "qwen-plus",
        "chat_model": "qwen-plus",
    },
    "DeepSeek": {
        "base_url": "https://api.deepseek.com/v1",
        "vision_model": "deepseek-chat",
        "plan_model": "deepseek-chat",
        "chat_model": "deepseek-chat",
    },
    "智谱GLM（免费）": {
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "vision_model": "glm-4.6v-flash",
        "plan_model": "glm-4.7-flash",
        "chat_model": "glm-4.7-flash",
    },
    # Gemini 走 Google 的 OpenAI 兼容接口；国内直连一般不通，
    # 需开加速器且为全局/系统代理模式（只代理浏览器的扩展不行）。
    "Gemini（免费层）": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "vision_model": "gemini-3.8-flash",
        "plan_model": "gemini-3.8-flash",
        "chat_model": "gemini-3.8-flash",
    },
    "自定义": {"base_url": "", "vision_model": "", "plan_model": "",
               "chat_model": ""},
}

SLOTS = ("vision", "plan", "chat")

_SLOT_DEFAULTS = {
    "vision": {"provider": "Gemini（免费层）", "model": "gemini-3.8-flash",
               "base_url": PRESETS["Gemini（免费层）"]["base_url"],
               "api_key": ""},
    "plan": {"provider": "Gemini（免费层）", "model": "gemini-3.8-flash",
             "base_url": PRESETS["Gemini（免费层）"]["base_url"],
             "api_key": ""},
    "chat": {"provider": "DeepSeek", "model": "deepseek-chat",
             "base_url": PRESETS["DeepSeek"]["base_url"], "api_key": ""},
}


def default_ai_config() -> dict:
    cfg = {"enabled": False}
    for slot in SLOTS:
        cfg[slot] = dict(_SLOT_DEFAULTS[slot])
    return cfg


def sanitize_ai_config(raw) -> dict:
    cfg = default_ai_config()
    if not isinstance(raw, dict):
        return cfg
    cfg["enabled"] = raw.get("enabled") is True
    for slot in SLOTS:
        src = raw.get(slot)
        if not isinstance(src, dict):
            continue
        for key in ("provider", "model", "base_url", "api_key"):
            if isinstance(src.get(key), str):
                cfg[slot][key] = src[key].strip()[:500]
    for slot in ("vision", "plan"):
        if (cfg[slot]["provider"] in ("通义千问", "GPT", "智谱GLM（免费）")
                and not cfg[slot]["api_key"]):
            cfg[slot] = dict(_SLOT_DEFAULTS[slot])
    return cfg


def load_ai_config(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return sanitize_ai_config(json.load(f))
    except Exception:
        return default_ai_config()


def save_ai_config(path: str, cfg: dict) -> None:
    cfg = sanitize_ai_config(cfg)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def slot_ready(cfg: dict, slot: str) -> bool:
    s = (cfg or {}).get(slot) or {}
    return bool(cfg.get("enabled") and s.get("api_key")
                and s.get("base_url") and s.get("model"))


def apply_preset(cfg: dict, slot: str, provider: str) -> dict:
    """切换服务商时填入默认接口与模型（Key 不动）。"""
    preset = PRESETS.get(provider)
    if preset is None:
        return cfg
    s = cfg[slot]
    s["provider"] = provider
    if preset["base_url"]:
        s["base_url"] = preset["base_url"]
    model = preset.get(slot + "_model") or preset.get("chat_model", "")
    if model:
        s["model"] = model
    return cfg


class AiError(Exception):
    pass


def chat_completion(slot_cfg: dict, messages: list, timeout: float = 60.0,
                    opener=None, max_tokens: int = 300,
                    usage_out: list | None = None) -> str:
    """发一次 /chat/completions，返回回复文本。失败抛 AiError（中文）。
    max_tokens 封顶输出（输出比输入贵，省钱关键）；usage_out 收集用量。"""
    base = (slot_cfg.get("base_url") or "").rstrip("/")
    if not base.startswith("https://"):
        raise AiError("接口地址不对，要以 https:// 开头。")
    body = json.dumps({"model": slot_cfg.get("model", ""),
                       "messages": messages,
                       "temperature": 0.2,
                       "max_tokens": max_tokens}).encode("utf-8")
    req = urllib.request.Request(
        base + "/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + (slot_cfg.get("api_key") or "")})
    open_fn = opener or net.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        hint = {401: "Key 不对或没开通", 402: "余额不足",
                429: "请求太频繁或额度用完"}.get(e.code, "")
        raise AiError(f"AI 接口返回 {e.code}" + (f"（{hint}）" if hint else "")
                      + "。") from e
    except Exception as e:
        hint = ""
        if "generativelanguage.googleapis.com" in base:
            hint = ("Gemini 要开加速器，并用全局或系统代理模式，"
                    "只代理浏览器的不行。")
        raise AiError("连不上 AI 接口（网络被拦或断开）。" + hint
                      + "检查网络后再试。") from e
    if usage_out is not None and isinstance(data.get("usage"), dict):
        usage_out.append(data["usage"])
    try:
        return str(data["choices"][0]["message"]["content"]).strip()
    except Exception as e:
        raise AiError("AI 回复格式不对，换个模型名再试。") from e


def image_to_data_url(img, max_width: int = 1024) -> str:
    """PIL 图片缩小后转 JPEG data URL，控制流量与费用。"""
    img = img.convert("RGB")
    if img.width > max_width:
        img = img.resize((max_width,
                          max(1, int(img.height * max_width / img.width))))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return "data:image/jpeg;base64," + base64.b64encode(
        buf.getvalue()).decode("ascii")


def parse_ai_decision(text: str) -> dict:
    """解析理解模型返回的 JSON：{"command": "..."} 或 {"answer": "..."}。
    解析失败时整段当回答。"""
    raw = (text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(raw[start:end + 1])
            if isinstance(data, dict):
                command = str(data.get("command") or "").strip()
                answer = str(data.get("answer") or "").strip()
                if command or answer:
                    return {"command": command, "answer": answer}
        except Exception:
            pass
    return {"command": "", "answer": raw}
