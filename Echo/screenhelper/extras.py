"""高频扩展功能的纯逻辑：听写标点、常用语、剪贴板历史、别名记忆、
定时提醒、语义宏、提取文字、找全部、网址/文件匹配、安全过滤。
不依赖 Windows，可跨平台测试；敏感内容（密码/验证码/Key）不保存。"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import time

# ---------------- 安全过滤 ----------------
_SENSITIVE_PATTERNS = [
    re.compile(r"(密码|验证码|口令|密钥|api[\s_-]?key|access[\s_-]?token|"
               r"secret|password|passwd)", re.I),
    re.compile(r"\b(sk|pk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),          # 长随机串疑似令牌
    re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),        # 身份证号
    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),           # 银行卡号
]


def is_sensitive(text: str) -> bool:
    s = text or ""
    return any(p.search(s) for p in _SENSITIVE_PATTERNS)


def redact(text: str, limit: int = 60) -> str:
    s = (text or "").replace("\n", " ")
    if is_sensitive(s):
        return "（敏感内容，已隐藏）"
    return s[:limit] + ("…" if len(s) > limit else "")


# ---------------- 听写标点 ----------------
_DICTATION = [
    ("新段落", "\n\n"), ("换一行", "\n"), ("换行", "\n"), ("回车", "\n"),
    ("句号", "。"), ("逗号", "，"), ("问号", "？"), ("感叹号", "！"),
    ("冒号", "："), ("分号", "；"), ("顿号", "、"),
    ("左括号", "（"), ("右括号", "）"), ("左引号", "“"), ("右引号", "”"),
    ("省略号", "……"), ("破折号", "——"), ("空格", " "),
]


def dictation_to_text(spoken: str) -> str:
    """把听写里说出的标点名转成标点：你好逗号世界句号 -> 你好，世界。"""
    s = (spoken or "").strip()
    for word, mark in _DICTATION:
        s = s.replace(word, mark)
    return s


def last_sentence_len(text: str) -> int:
    """最后一句的长度（删除上一句时要退格的次数）。"""
    s = text or ""
    if not s:
        return 0
    # 去掉句尾标点后再找上一句边界
    core = s.rstrip("。！？!?；;\n")
    if not core:
        return len(s)
    idx = max(core.rfind(c) for c in "。！？!?；;\n")
    return len(s) - (idx + 1)


# ---------------- 常用语 / 模板 ----------------
class PhraseStore:
    """常用语：名字 -> 文本，支持 {日期}{时间}{星期} 变量。"""

    def __init__(self, data: dict | None = None):
        self.data = dict(data or {})

    def save(self, name: str, text: str) -> str:
        name, text = (name or "").strip(), (text or "").strip()
        if not name or not text:
            return "常用语名字和内容都不能为空。"
        if is_sensitive(text) or is_sensitive(name):
            return "内容疑似含密码/验证码/Key，不保存。"
        self.data[name] = text
        return f"已保存常用语「{name}」。"

    def render(self, name: str, now: _dt.datetime | None = None):
        text = self.data.get((name or "").strip())
        if text is None:
            # 模糊找：名字互含
            for k, v in self.data.items():
                if name in k or k in name:
                    text = v
                    break
        if text is None:
            return None
        now = now or _dt.datetime.now()
        week = "一二三四五六日"[now.weekday()]
        return (text.replace("{日期}", now.strftime("%Y年%m月%d日"))
                    .replace("{时间}", now.strftime("%H:%M"))
                    .replace("{星期}", "星期" + week))

    def names(self) -> list:
        return sorted(self.data)


# ---------------- 剪贴板历史 ----------------
class ClipboardHistory:
    MAX = 20

    def __init__(self):
        self.items: list = []   # 最新在前：{"kind": "text"/"image", "value": str}

    def add_text(self, text: str) -> bool:
        s = (text or "").strip()
        if not s or is_sensitive(s):
            return False
        self.items = [i for i in self.items
                      if not (i["kind"] == "text" and i["value"] == s)]
        self.items.insert(0, {"kind": "text", "value": s})
        del self.items[self.MAX:]
        return True

    def add_image(self, path: str) -> bool:
        if not path:
            return False
        self.items = [i for i in self.items
                      if not (i["kind"] == "image" and i["value"] == path)]
        self.items.insert(0, {"kind": "image", "value": path})
        del self.items[self.MAX:]
        return True

    def get(self, index1: int):
        """第 N 条（1 起，最新是第 1 条）。"""
        if 1 <= index1 <= len(self.items):
            return self.items[index1 - 1]
        return None

    def clear(self):
        self.items = []

    def describe(self) -> list:
        out = []
        for i, item in enumerate(self.items, 1):
            if item["kind"] == "image":
                out.append(f"第{i}条：图片 {os.path.basename(item['value'])}")
            else:
                out.append(f"第{i}条：{redact(item['value'], 40)}")
        return out


# ---------------- 别名 / 纠错记忆 ----------------
class AliasMemory:
    """用户纠正记忆：记住「小绿」就是「微信」；下次说小绿直接找微信。
    不保存敏感词。"""

    def __init__(self, data: dict | None = None):
        self.data = dict(data or {})

    def remember(self, spoken: str, actual: str) -> str:
        spoken, actual = (spoken or "").strip(), (actual or "").strip()
        if not spoken or not actual:
            return "要记住的说法和实际名字都不能为空。"
        if is_sensitive(spoken) or is_sensitive(actual):
            return "疑似敏感内容，不保存。"
        self.data[spoken] = actual
        return f"记住了：以后说「{spoken}」就是找「{actual}」。"

    def resolve(self, target: str) -> str:
        return self.data.get((target or "").strip(), target)

    def forget(self, spoken: str) -> bool:
        return self.data.pop((spoken or "").strip(), None) is not None


# ---------------- 持久化（常用语+别名+宏） ----------------
class JsonStore:
    def __init__(self, path: str):
        self.path = path
        self.data = {"phrases": {}, "aliases": {}, "macros": {}}
        try:
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            for k in self.data:
                if isinstance(loaded.get(k), dict):
                    self.data[k] = loaded[k]
        except Exception:
            pass

    def save(self) -> bool:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            return True
        except Exception:
            return False

    def clear_all(self):
        self.data = {"phrases": {}, "aliases": {}, "macros": {}}
        self.save()


# ---------------- 语义宏 ----------------
class MacroBook:
    """语义宏：记录命令文本（控件名而非坐标），重放时逐步重扫。"""

    def __init__(self, data: dict | None = None):
        self.data = {k: list(v) for k, v in (data or {}).items()}
        self.recording_name = ""
        self.recording_steps: list = []

    def start(self, name: str) -> str:
        self.recording_name = (name or "").strip() or "未命名宏"
        self.recording_steps = []
        return f"开始录制宏「{self.recording_name}」，正常下命令即可，说“停止录制”保存。"

    def record(self, step: str):
        if self.recording_name and step and not is_sensitive(step):
            if len(self.recording_steps) < 30:
                self.recording_steps.append(step)

    @property
    def recording(self) -> bool:
        return bool(self.recording_name)

    def stop(self) -> str:
        if not self.recording_name:
            return "现在没有在录制宏。"
        name, steps = self.recording_name, self.recording_steps
        self.recording_name, self.recording_steps = "", []
        if not steps:
            return f"宏「{name}」没有录到步骤，未保存。"
        self.data[name] = steps
        return f"宏「{name}」已保存，共 {len(steps)} 步。说“运行宏{name}”重放。"

    def steps_for(self, name: str):
        name = (name or "").strip()
        if name in self.data:
            return list(self.data[name])
        for k, v in self.data.items():
            if name and (name in k or k in name):
                return list(v)
        return None

    def names(self) -> list:
        return sorted(self.data)


# ---------------- 定时提醒 ----------------
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10, "半": 0.5}


def _num(token: str) -> float:
    token = (token or "").strip()
    if token.replace(".", "", 1).isdigit():
        return float(token)
    if token in _CN_NUM:
        return _CN_NUM[token]
    if token.startswith("十") and len(token) == 2:      # 十五
        return 10 + _CN_NUM.get(token[1], 0)
    if token.endswith("十") and len(token) == 2:        # 二十
        return _CN_NUM.get(token[0], 1) * 10
    if len(token) == 3 and token[1] == "十":            # 二十五
        return _CN_NUM.get(token[0], 1) * 10 + _CN_NUM.get(token[2], 0)
    return 0.0


def parse_reminder(text: str, now: float | None = None):
    """解析“5分钟后提醒我喝水 / 两小时后提醒开会 / 9点提醒我交作业 /
    明天9点半提醒我…”返回 (due_epoch, 提醒内容) 或 None。"""
    s = re.sub(r"\s+", "", text or "")
    now = time.time() if now is None else now
    m = re.search(r"(.+?)(秒|分钟|分|小时|钟头)后(?:提醒我?)?(.+)$", s)
    if m and ("提醒" in s or "叫我" in s):
        amount = _num(m.group(1).replace("提醒", ""))
        unit = {"秒": 1, "分钟": 60, "分": 60, "小时": 3600, "钟头": 3600}[m.group(2)]
        content = m.group(3).strip("，。")
        if amount > 0 and content:
            return now + amount * unit, content
    m = re.search(r"(明天|后天)?(?:早上|上午|中午|下午|晚上)?"
                  r"(\d{1,2}|[一二两三四五六七八九十]{1,3})点(半|\d{1,2}分?)?"
                  r"(?:提醒我?|叫我)(.+)$", s)
    if m:
        hour = int(_num(m.group(2)))
        minute = 30 if m.group(3) == "半" else (
            int(re.sub(r"\D", "", m.group(3))) if m.group(3) else 0)
        if any(w in s for w in ("下午", "晚上")) and hour < 12:
            hour += 12
        base = _dt.datetime.fromtimestamp(now)
        due = base.replace(hour=hour % 24, minute=minute, second=0,
                           microsecond=0)
        days = {"明天": 1, "后天": 2}.get(m.group(1) or "", 0)
        due += _dt.timedelta(days=days)
        if days == 0 and due.timestamp() <= now:
            due += _dt.timedelta(days=1)   # 今天已过则定到明天同一时刻
        content = m.group(4).strip("，。")
        if content:
            return due.timestamp(), content
    return None


class ReminderBook:
    def __init__(self):
        self.items: list = []   # {"due": epoch, "text": str}

    def add(self, due: float, text: str):
        self.items.append({"due": float(due), "text": text})
        self.items.sort(key=lambda i: i["due"])

    def due_now(self, now: float | None = None) -> list:
        now = time.time() if now is None else now
        ready = [i for i in self.items if i["due"] <= now]
        self.items = [i for i in self.items if i["due"] > now]
        return ready

    def describe(self) -> list:
        return [f"{_dt.datetime.fromtimestamp(i['due']).strftime('%m月%d日 %H:%M')}"
                f" 提醒：{i['text']}" for i in self.items]

    def clear(self) -> int:
        n = len(self.items)
        self.items = []
        return n


# ---------------- 提取文字 / 找全部 / 摘要 ----------------
def extract_text(candidates: list) -> str:
    """按阅读顺序（先上后下、同行左到右）拼出屏幕文字，去重。"""
    items = [c for c in candidates if (c.name or "").strip()]
    items.sort(key=lambda c: (round(c.y / 24), c.x))
    seen, lines = set(), []
    for c in items:
        name = c.name.strip()
        if name not in seen:
            seen.add(name)
            lines.append(name)
    return "\n".join(lines)


def find_all(target: str, candidates: list, threshold: float = 70.0) -> list:
    from .matching import score_candidate
    scored = [(score_candidate(target, c), c) for c in candidates]
    hits = [(s, c) for s, c in scored if s >= threshold]
    hits.sort(key=lambda p: (round(p[1].y / 24), p[1].x))
    return hits


def extractive_summary(text: str, max_sentences: int = 3) -> str:
    """本地抽取式摘要（不需要模型）：取信息量大的前几句。"""
    sents = [s.strip() for s in re.split(r"(?<=[。！？!?；;\n])", text or "")
             if len(s.strip()) >= 6]
    if not sents:
        return (text or "").strip()[:200]
    scored = sorted(enumerate(sents),
                    key=lambda p: -(len(p[1]) - p[0] * 4))
    chosen = sorted(scored[:max_sentences], key=lambda p: p[0])
    return "".join(s for _i, s in chosen)


# ---------------- 网址 / 搜索 / 文件 ----------------
_DOMAIN = re.compile(r"^[\w\-]+(\.[\w\-]+)+([/?#].*)?$")


def url_or_search(query: str) -> str:
    """像网址就补 https://，否则当搜索词（必应搜索，国内可达性较好）。"""
    q = (query or "").strip()
    if q.startswith(("http://", "https://")):
        return q
    if _DOMAIN.match(q) and " " not in q:
        return "https://" + q
    from urllib.parse import quote
    return "https://www.bing.com/search?q=" + quote(q)


COMMON_FOLDERS = {
    "桌面": "Desktop", "下载": "Downloads", "下载文件夹": "Downloads",
    "文档": "Documents", "我的文档": "Documents", "图片": "Pictures",
    "照片": "Pictures", "音乐": "Music", "视频": "Videos",
    "用户文件夹": "", "主文件夹": "",
}


def match_files(query: str, paths: list, limit: int = 8) -> list:
    """在路径列表里按文件名模糊匹配（纯逻辑，扫描在 wininput 侧）。"""
    q = re.sub(r"\s+", "", (query or "").lower())
    if not q:
        return []
    scored = []
    for p in paths:
        name = os.path.basename(p).lower()
        compact = re.sub(r"\s+", "", name)
        if q == compact or q == os.path.splitext(compact)[0]:
            score = 100
        elif compact.startswith(q):
            score = 90
        elif q in compact:
            score = 80 - min(20, len(compact) - len(q))
        else:
            continue
        scored.append((score, p))
    scored.sort(key=lambda t: (-t[0], len(t[1])))
    return [p for _s, p in scored[:limit]]


# ---------------- 长文本预览 / 放大镜 / 隐私遮罩 / 任务队列 ----------------
PREVIEW_THRESHOLD = 80   # 超过这个字数先预览确认再输入


def needs_preview(text: str, force: bool = False) -> bool:
    return bool(force) or len(text or "") > PREVIEW_THRESHOLD


def preview_of(text: str, limit: int = 200) -> str:
    """预览文本：敏感内容不展示原文，只报长度。"""
    s = text or ""
    if is_sensitive(s):
        return f"（疑似敏感内容，不展示原文，共 {len(s)} 字）"
    return s[:limit] + ("…" if len(s) > limit else "")


def magnifier_rect(cx: int, cy: int, bounds: tuple,
                   half_w: int = 220, half_h: int = 150) -> tuple:
    """放大镜取景框：以 (cx,cy) 为中心，夹在虚拟桌面 bounds 内（含负坐标）。"""
    left, top, right, bottom = bounds
    x0 = max(left, min(cx - half_w, right - half_w * 2))
    y0 = max(top, min(cy - half_h, bottom - half_h * 2))
    return (x0, y0, min(right, x0 + half_w * 2),
            min(bottom, y0 + half_h * 2))


def pin_render_size(width: int, height: int, scale: float,
                    max_w: int = 2400, max_h: int = 1800) -> tuple:
    """悬浮图片渲染尺寸：按 scale 缩放但封顶，避免对大图反复滚轮
    放大时生成几万像素的位图把程序卡死/吃光内存。"""
    w = max(1, int(width or 1))
    h = max(1, int(height or 1))
    scale = min(float(scale or 1.0), max_w / w, max_h / h)
    return (max(40, int(w * scale)), max(40, int(h * scale)))


def unique_path(path: str) -> str:
    """同名文件已存在时加 -2/-3 后缀，截图同秒连拍不互相覆盖。"""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    for n in range(2, 1000):
        cand = f"{root}-{n}{ext}"
        if not os.path.exists(cand):
            return cand
    return path


_PRIVACY_WORDS = ("密码", "口令", "验证码", "password", "passwd", "pin码",
                  "身份证", "银行卡", "密钥", "token", "secret")


def privacy_targets(candidates: list) -> list:
    """找出应遮罩的候选：密码/验证码等敏感框与敏感文本。"""
    out = []
    for c in candidates:
        name = (c.name or "")
        low = name.lower()
        if any(w in low for w in _PRIVACY_WORDS) or is_sensitive(name):
            out.append(c)
    return out


class TaskQueue:
    """任务队列：多条命令排队，逐条执行、失败停在当前条并保留剩余。"""

    MAX = 20

    def __init__(self):
        self.items: list = []

    def add(self, text: str) -> str:
        s = (text or "").strip()
        if not s:
            return "队列命令不能为空。"
        if is_sensitive(s):
            return "命令疑似含敏感内容，不加入队列。"
        if len(self.items) >= self.MAX:
            return f"队列已满（最多 {self.MAX} 条），先执行或清空。"
        self.items.append(s)
        return f"已加入队列（第 {len(self.items)} 条）：{s}"

    def describe(self) -> list:
        return [f"第{i}条：{t}" for i, t in enumerate(self.items, 1)]

    def clear(self) -> int:
        n = len(self.items)
        self.items = []
        return n


# ---------------- 条件等待 / 接手暂停 / 表格 / 文件管理 / 权限 ----------------
def wait_condition_met(target: str, candidates: list, op: str) -> bool:
    """条件等待判定：appear=目标已出现，disappear=目标已消失。"""
    from .matching import score_candidate
    found = any(score_candidate(target, c) >= 80 for c in candidates)
    return found if op == "appear" else not found


class TakeoverDetector:
    """用户接手检测：记录助手动作结束时指针位置，之后指针被明显移动
    （>阈值）视为用户接手，多步任务应暂停而不是抢鼠标。"""

    def __init__(self, threshold: int = 48):
        self.threshold = threshold
        self.baseline = None

    def note_own_position(self, pos):
        self.baseline = pos

    def user_took_over(self, pos) -> bool:
        if self.baseline is None or pos is None:
            return False
        return (abs(pos[0] - self.baseline[0]) > self.threshold
                or abs(pos[1] - self.baseline[1]) > self.threshold)


def ocr_words_to_text(words: list) -> str:
    """OCR 单词按行拼成文本（中文逐字不加空格，英文词间加空格）。"""
    items = [w for w in words if (w.get("text") or "").strip()]
    items.sort(key=lambda w: (w.get("y", 0), w.get("x", 0)))
    lines: list = []
    for w in items:
        cy = w.get("y", 0) + w.get("h", 0) / 2
        placed = False
        for line in lines:
            ly = line[0].get("y", 0) + line[0].get("h", 0) / 2
            if abs(ly - cy) <= max(line[0].get("h", 10), w.get("h", 10)) * 0.6:
                line.append(w)
                placed = True
                break
        if not placed:
            lines.append([w])
    out = []
    for line in lines:
        line.sort(key=lambda w: w.get("x", 0))
        text = ""
        for w in line:
            token = w["text"].strip()
            if text and token[:1].isascii() and text[-1:].isascii() \
                    and text[-1:].isalnum():
                text += " "
            text += token
        out.append(text)
    return "\n".join(out)


def extract_table(candidates: list, row_tol: int = 14) -> str:
    """把屏幕候选按行（y 接近）列（x 排序）拼成 TSV，可粘贴到 Excel。
    只保留至少两列的行；没有表格感时返回空串。"""
    items = [c for c in candidates if (c.name or "").strip()]
    items.sort(key=lambda c: (c.y, c.x))
    rows: list = []
    for c in items:
        placed = False
        for row in rows:
            if abs(row[0].y - c.y) <= row_tol:
                row.append(c)
                placed = True
                break
        if not placed:
            rows.append([c])
    lines = []
    for row in rows:
        cells = [c.name.strip() for c in sorted(row, key=lambda c: c.x)]
        # 同行去重保序
        seen, uniq = set(), []
        for cell in cells:
            if cell not in seen:
                seen.add(cell)
                uniq.append(cell)
        if len(uniq) >= 2:
            lines.append("\t".join(uniq))
    return "\n".join(lines) if len(lines) >= 2 else ""


_ILLEGAL_NAME = re.compile(r'[\\/:*?"<>|]')


def safe_new_name(new_name: str, old_path: str) -> str:
    """重命名新名字清洗：去路径分隔与非法字符；没写扩展名时保留原扩展名。"""
    name = _ILLEGAL_NAME.sub("", (new_name or "").strip()).strip(". ")
    if not name:
        return ""
    _root, ext = os.path.splitext(old_path or "")
    if ext and not os.path.splitext(name)[1]:
        name += ext
    return name


def plan_file_op(op: str, src: str, dest_dir: str = "",
                 new_name: str = "") -> dict:
    """规划文件复制/移动/重命名/删除（纯逻辑）：返回目标路径与是否需确认。
    覆盖已有文件、移动、删除一律需确认；复制到新位置不需确认。"""
    if not src:
        return {"ok": False, "error": "没找到源文件。"}
    if op == "delete_file":
        return {"ok": True, "dest": "", "needs_confirm": True,
                "desc": f"把「{os.path.basename(src)}」移到回收站"}
    if op == "compress_file":
        if src.lower().endswith(".zip"):
            return {"ok": False, "error": "这个文件已经是 zip 压缩包了。"}
        dest = os.path.splitext(src)[0] + ".zip"
        overwrite = os.path.exists(dest)
        return {"ok": True, "dest": dest, "needs_confirm": overwrite,
                "desc": f"把「{os.path.basename(src)}」压缩成 "
                        f"{os.path.basename(dest)}"
                        + ("（会覆盖同名压缩包）" if overwrite else "")}
    if op == "extract_file":
        if not src.lower().endswith(".zip"):
            return {"ok": False,
                    "error": "我只能直接解压 zip；rar/7z 请右键文件用"
                             "系统或解压软件打开，我可以帮你点菜单。"}
        dest = os.path.splitext(src)[0]
        exists = os.path.exists(dest)
        return {"ok": True, "dest": dest, "needs_confirm": exists,
                "desc": f"把「{os.path.basename(src)}」解压到文件夹 "
                        f"{os.path.basename(dest)}"
                        + ("（文件夹已存在，里面同名文件会被覆盖）"
                           if exists else "")}
    if op == "rename_file":
        name = safe_new_name(new_name, src)
        if not name:
            return {"ok": False, "error": "新名字不合法。"}
        dest = os.path.join(os.path.dirname(src), name)
        if os.path.normcase(dest) == os.path.normcase(src):
            return {"ok": False, "error": "新名字和原来一样。"}
        return {"ok": True, "dest": dest,
                "needs_confirm": os.path.exists(dest),
                "desc": f"把「{os.path.basename(src)}」重命名为「{name}」"
                        + ("（会覆盖同名文件）" if os.path.exists(dest) else "")}
    if op in ("copy_file", "move_file"):
        if not dest_dir:
            return {"ok": False, "error": "没说清复制/移动到哪个文件夹。"}
        dest = os.path.join(dest_dir, os.path.basename(src))
        if os.path.normcase(os.path.abspath(dest)) == \
                os.path.normcase(os.path.abspath(src)):
            return {"ok": False, "error": "文件已经在这个文件夹里了。"}
        overwrite = os.path.exists(dest)
        verb = "复制" if op == "copy_file" else "移动"
        return {"ok": True, "dest": dest,
                "needs_confirm": overwrite or op == "move_file",
                "desc": f"把「{os.path.basename(src)}」{verb}到 {dest_dir}"
                        + ("（会覆盖同名文件）" if overwrite else "")}
    return {"ok": False, "error": f"未知文件操作：{op}"}


def make_zip(src: str, dest: str) -> str:
    """把单个文件压成 zip（只存文件名，不带本机目录结构）。"""
    import zipfile
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(src, arcname=os.path.basename(src))
    return dest


def safe_extract_zip(src: str, dest_dir: str,
                     max_files: int = 2000,
                     max_total_bytes: int = 2 * 1024 ** 3) -> int:
    """安全解压 zip：拒绝绝对路径/.. 穿越/符号链接式条目，限制文件数与
    总大小（防压缩包炸弹）。返回解出的文件数；不安全时抛 ValueError
    且不写任何文件（先全量校验再解压）。"""
    import zipfile
    with zipfile.ZipFile(src) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > max_files:
            raise ValueError(f"压缩包里有 {len(infos)} 个文件，太多了，"
                             "请手动解压确认。")
        if sum(i.file_size for i in infos) > max_total_bytes:
            raise ValueError("压缩包解压后超过 2GB，请手动解压确认。")
        base = os.path.abspath(dest_dir)
        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ValueError("压缩包里有绝对路径条目，已拒绝解压。")
            target = os.path.abspath(os.path.join(base, name))
            if target != base and not target.startswith(base + os.sep):
                raise ValueError("压缩包里有跳出目标文件夹的条目，"
                                 "已拒绝解压。")
            # Unix 符号链接条目（external_attr 高位文件类型 0o120000）
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("压缩包里有符号链接条目，已拒绝解压。")
        os.makedirs(base, exist_ok=True)
        for info in infos:
            target = os.path.abspath(
                os.path.join(base, info.filename.replace("\\", "/")))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as f_in, open(target, "wb") as f_out:
                while True:
                    chunk = f_in.read(1024 * 256)
                    if not chunk:
                        break
                    f_out.write(chunk)
        return len(infos)


def now_text(kind: str, now: _dt.datetime | None = None) -> str:
    """报时/报日期文本（纯逻辑）。"""
    now = now or _dt.datetime.now()
    if kind == "date_query":
        week = "一二三四五六日"[now.weekday()]
        return (f"今天是 {now.year} 年 {now.month} 月 {now.day} 日，"
                f"星期{week}。")
    return f"现在是 {now.hour} 点 {now.minute:02d} 分。"


def permission_checklist(is_windows: bool, speech_running: bool,
                         own_elevated: bool) -> list:
    """首次权限向导清单（纯逻辑）：逐项说明用途、怎么开、开了能多做什么。
    不默认索要管理员权限。"""
    items = [
        ("麦克风", "听中文语音命令",
         "设置 → 隐私和安全性 → 麦克风，允许桌面应用访问，并选对麦克风",
         "能说话下命令；不开只能打字命令"),
        ("中文语音识别", "把中文语音转成命令",
         "设置 → 时间和语言 → 语言和区域，给中文添加语音识别组件",
         "语音命令可用；缺失时自动降级文字命令"),
        ("中文 OCR", "读屏幕上控件没暴露的文字（网页、图标标签）",
         "同上，给中文添加 OCR/光学字符识别组件",
         "找文字更全；缺失时仍可用控件识别"),
        ("文件访问", "找文件、复制/移动/重命名常用文件夹里的文件",
         "无需开关；只在桌面/下载/文档/图片等常用文件夹里操作",
         "删除/覆盖/移动都会先让你确认"),
        ("网络", "仅可选的云端功能才需要（默认本地模式不用）",
         "本地模式不联网、不上传截图",
         "不开启也不影响本地功能"),
        ("开机自启", "开机自动常驻（可选，默认关）",
         "需要时把启动脚本的快捷方式放进 shell:startup",
         "不用每次手动启动"),
        ("管理员权限", "只在要操作管理员窗口时才需要",
         "右键启动脚本选“以管理员身份运行”（不要默认管理员）",
         "UAC 弹窗和锁屏仍不能操作，这是系统限制"),
        ("SmartScreen 提示", "未签名程序首次运行可能被拦",
         "确认来源无误后点“更多信息 → 仍要运行”，不要关杀毒软件",
         "之后正常启动"),
    ]
    lines = ["权限向导（逐项说明，不用全开）："]
    for name, use, how, gain in items:
        lines.append(f"· {name}：{use}。开启：{how}。{gain}。")
    if is_windows:
        lines.append(f"当前状态：语音{'运行中' if speech_running else '未启动'}；"
                     f"本程序{'已是' if own_elevated else '不是'}管理员权限。")
    else:
        lines.append("当前不是 Windows，权限项请在 Windows 电脑上看。")
    return lines


HELP_TEXT = (
    "我能做的事（直接说或打字）：\n"
    "看屏点击：点击微信 / 左上角的确定 / 双击文件 / 右键图标 / 中键链接 / "
    "长按按钮 / 把文件拖到回收站 / 悬停在头像上 / 找全部确定 / 数一下有几个确定\n"
    "滚动缩放：向下滚动 / 向左滚动 / 放大页面 / 缩小页面\n"
    "打字：输入你好 / 听写今天天气不错句号 / 删除上一句 / 撤销上次输入 / "
    "插入常用语问候 / 保存常用语问候为你好呀 / 预览输入长文本（先看再确认）/ "
    "发送消息（与输入分开，需确认）/ 复制选中 / 全选文字\n"
    "标记教学：标记确定 / 用箭头标记保存 / 画圈标记确定 / 标记保存标签第一步 / "
    "圈出所有删除 / 清除标记 / 教我点保存，然后说下一步 / 保存标注截图 / "
    "复制标注截图 / 放大镜 / 放大镜看确定 / 隐私遮罩 / 关闭隐私遮罩\n"
    "图片：找一张猫的图片（上网找图钉出来）/ 下一张 / 放图片（选本地图）/ "
    "截图钉住 / 粘贴图片 / 关闭图片\n"
    "任务队列：加入队列点击微信 / 查看队列 / 执行队列 / 清空队列\n"
    "窗口浏览器：最小化窗口 / 靠左分屏 / 切换窗口 / 切到微信窗口 / 显示桌面 / "
    "下一个桌面 / 新建桌面 / 打开网址bilibili.com / 搜索天气 / 新标签 / 后退 / 刷新页面\n"
    "文件：打开下载文件夹 / 找文件报告 / 打开文件报告 / 把文件报告复制到桌面 / "
    "把文件报告移动到文档 / 把文件报告重命名为周报 / 删除文件报告（进回收站）\n"
    "等待与暂停：等确定出现再点确定 / 等加载消失 / 暂停 / 继续（多步任务中途"
    "你动鼠标我会先停下等你说继续）\n"
    "提取：提取表格（粘贴到 Excel）/ 提取图片文字\n"
    "播报与界面：开启播报 / 关闭播报 / 收起成状态条 / 展开助手 / 权限向导\n"
    "剪贴板记忆：粘贴第2条 / 剪贴板历史 / 记住小绿就是微信 / 清空历史\n"
    "宏与定时：开始录制宏晨间 / 停止录制 / 运行宏晨间 / 5分钟后提醒我喝水\n"
    "读屏提取：提取文字 / 朗读 / 停止朗读 / 总结屏幕文字\n"
    "系统媒体：打开开始菜单 / 打开任务管理器 / 打开记事本 / 打开计算器 / "
    "打开设置 / 打开回收站 / 截图工具 / 切换输入法 / 调大音量 / 静音 / "
    "播放暂停 / 下一首 / 上一首 / 现在几点 / 今天星期几 / 锁屏（先确认）\n"
    "快捷键：按F5 / 按Ctrl加C / 按Win加D / 保存文件 / 另存为 / 新建文件 / "
    "全屏 / 退出全屏 / 滚到底部 / 回到顶部\n"
    "浏览器进阶：恢复关闭的标签 / 下一个标签 / 地址栏 / 复制当前网址\n"
    "文件进阶：压缩文件报告 / 解压文件备份 / 在桌面新建文件夹周报\n"
    "模式：只找不点 / 可以点击了 / 改成唤醒词模式 / 改成按住说话模式 / "
    "重复上一个命令 / 点错了\n"
    "安全：停止 / 取消 / 确认；删除发送付款等会先问你确认。"
)


def find_app_shortcut(name, roots):
    """在桌面/开始菜单快捷方式里按名字找应用，返回路径或空串。

    精确同名优先，其次名字包含目标的最短者。只认 .lnk。
    """
    import os as _os
    target = (name or "").strip().lower()
    if not target:
        return ""
    aliases = {"无畏契约": ("无畏契约", "valorant", "wegame"),
               "瓦": ("无畏契约", "valorant"),
               "英雄联盟": ("英雄联盟", "league of legends", "lol", "wegame"),
               "lol": ("英雄联盟", "league of legends"),
               "cs2": ("counter-strike 2", "cs2", "steam"),
               "csgo": ("counter-strike", "steam"),
               "原神": ("原神", "genshin"),
               "崩坏星穹铁道": ("崩坏：星穹铁道", "崩坏星穹铁道", "star rail"),
               "星穹铁道": ("崩坏：星穹铁道", "star rail"),
               "绝区零": ("绝区零", "zenless"),
               "微信": ("微信", "wechat"),
               "qq": ("qq", "腾讯qq"),
               "网易云": ("网易云音乐",),
               "b站": ("哔哩哔哩", "bilibili"),
               "steam": ("steam",),
               "wegame": ("wegame",)}
    targets = aliases.get(target, (target,))
    exact, partial = [], []
    for root in roots:
        if not root or not _os.path.isdir(root):
            continue
        for dirpath, _dirs, files in _os.walk(root):
            for fn in files:
                if not fn.lower().endswith(".lnk"):
                    continue
                stem = fn[:-4].strip().lower()
                if stem in targets:
                    exact.append(_os.path.join(dirpath, fn))
                elif any(t in stem for t in targets):
                    # 加速器/卸载/官网等不是本体，除非用户说的就是它
                    if any(k in stem and k not in target for k in
                           ("加速器", "卸载", "uninstall", "官网", "论坛",
                            "客服", "修复", "助手")):
                        continue
                    partial.append(_os.path.join(dirpath, fn))
    if exact:
        return sorted(exact, key=len)[0]
    if partial:
        return sorted(partial, key=len)[0]
    return ""


KNOWN_SITES = {
    "抖音": "https://www.douyin.com",
    "快手": "https://www.kuaishou.com",
    "哔哩哔哩": "https://www.bilibili.com",
    "b站": "https://www.bilibili.com",
    "B站": "https://www.bilibili.com",
    "微博": "https://weibo.com",
    "知乎": "https://www.zhihu.com",
    "小红书": "https://www.xiaohongshu.com",
    "淘宝": "https://www.taobao.com",
    "京东": "https://www.jd.com",
    "拼多多": "https://www.pinduoduo.com",
    "网易云音乐": "https://music.163.com",
    "qq音乐": "https://y.qq.com",
    "QQ音乐": "https://y.qq.com",
    "优酷": "https://www.youku.com",
    "爱奇艺": "https://www.iqiyi.com",
    "腾讯视频": "https://v.qq.com",
    "芒果tv": "https://www.mgtv.com",
    "百度": "https://www.baidu.com",
    "豆瓣": "https://www.douban.com",
    "贴吧": "https://tieba.baidu.com",
    "github": "https://github.com",
    "GitHub": "https://github.com",
    "youtube": "https://www.youtube.com",
    "油管": "https://www.youtube.com",
}


def known_site_url(name):
    return KNOWN_SITES.get((name or "").strip())


# 在屏幕上画简笔画：每幅是若干笔，每笔是 0-100 坐标点列
DRAWINGS = {
    "恐龙": [
        [(15, 70), (25, 45), (45, 35), (65, 30), (78, 18), (88, 16),
         (90, 26), (80, 30), (82, 40), (75, 55), (78, 78), (70, 78),
         (65, 62), (50, 65), (48, 80), (40, 80), (38, 63), (25, 75),
         (15, 70)],
        [(82, 22), (83, 22)],
        [(45, 35), (48, 25), (55, 33), (58, 23), (64, 30)],
    ],
    "猫": [
        [(30, 35), (28, 18), (42, 28), (58, 28), (72, 18), (70, 35),
         (75, 55), (65, 75), (35, 75), (25, 55), (30, 35)],
        [(40, 48), (41, 48)], [(60, 48), (61, 48)],
        [(45, 62), (50, 66), (55, 62)],
        [(20, 55), (35, 58)], [(80, 55), (65, 58)],
    ],
    "爱心": [
        [(50, 82), (22, 55), (18, 35), (30, 22), (45, 25), (50, 35),
         (55, 25), (70, 22), (82, 35), (78, 55), (50, 82)],
    ],
    "星星": [
        [(50, 12), (60, 40), (90, 40), (66, 58), (75, 88), (50, 70),
         (25, 88), (34, 58), (10, 40), (40, 40), (50, 12)],
    ],
    "房子": [
        [(25, 85), (25, 45), (75, 45), (75, 85), (25, 85)],
        [(15, 48), (50, 18), (85, 48)],
        [(43, 85), (43, 62), (57, 62), (57, 85)],
        [(60, 30), (60, 18), (70, 18), (70, 38)],
    ],
    "太阳": [
        [(50, 28), (66, 34), (72, 50), (66, 66), (50, 72), (34, 66),
         (28, 50), (34, 34), (50, 28)],
        [(50, 8), (50, 18)], [(50, 82), (50, 92)],
        [(8, 50), (18, 50)], [(82, 50), (92, 50)],
        [(20, 20), (27, 27)], [(80, 20), (73, 27)],
        [(20, 80), (27, 73)], [(80, 80), (73, 73)],
    ],
    "鱼": [
        [(12, 50), (35, 28), (65, 28), (85, 50), (65, 72), (35, 72),
         (12, 50)],
        [(85, 50), (95, 35), (95, 65), (85, 50)],
        [(28, 45), (29, 45)],
        [(45, 35), (42, 50), (45, 65)],
    ],
    "奶蛙": [
        # 黄色梨形身体
        ("#f7c948", [(50, 18), (66, 26), (76, 48), (78, 68), (68, 86),
                      (32, 86), (22, 68), (24, 48), (34, 26), (50, 18)]),
        # 头顶两个绿色圆眼睛
        ("#22c55e", [(34, 16), (38, 10), (44, 12), (45, 18), (40, 22),
                      (34, 20), (34, 16)]),
        ("#22c55e", [(56, 16), (60, 10), (66, 12), (67, 18), (62, 22),
                      (56, 20), (56, 16)]),
        ("#14532d", [(39, 16), (40, 16)]),
        ("#14532d", [(61, 16), (62, 16)]),
        # 细微笑线
        ("#7c4a12", [(42, 36), (50, 40), (58, 36)]),
        # 奶白色大肚子
        ("#fff7e0", [(50, 50), (63, 56), (66, 70), (58, 84), (42, 84),
                      (34, 70), (37, 56), (50, 50)]),
        # 小手小脚（深棕色末端）
        ("#7c4a12", [(25, 58), (16, 66), (20, 70)]),
        ("#7c4a12", [(75, 58), (84, 66), (80, 70)]),
        ("#7c4a12", [(36, 86), (32, 93), (42, 93)]),
        ("#7c4a12", [(64, 86), (68, 93), (58, 93)]),
    ],
    "花": [
        [(50, 55), (50, 90)],
        [(50, 72), (35, 65), (32, 78), (50, 80)],
        [(50, 18), (60, 30), (50, 42), (40, 30), (50, 18)],
        [(28, 30), (42, 32), (40, 45), (28, 42), (28, 30)],
        [(72, 30), (58, 32), (60, 45), (72, 42), (72, 30)],
    ],
    "火箭": [
        [(50, 8), (65, 35), (65, 65), (35, 65), (35, 35), (50, 8)],
        [(35, 55), (20, 78), (35, 78)],
        [(65, 55), (80, 78), (65, 78)],
        [(42, 78), (50, 95), (58, 78)],
        [(50, 32), (56, 40), (50, 48), (44, 40), (50, 32)],
    ],
    "树": [
        [(46, 90), (46, 60), (54, 60), (54, 90)],
        [(50, 12), (72, 42), (60, 42), (78, 62), (22, 62), (40, 42),
         (28, 42), (50, 12)],
    ],
    "汽车": [
        [(12, 68), (12, 55), (30, 52), (40, 35), (65, 35), (78, 52),
         (88, 55), (88, 68)],
        [(12, 68), (88, 68)],
        [(28, 68), (28, 78), (40, 78), (40, 68)],
        [(62, 68), (62, 78), (74, 78), (74, 68)],
    ],
}
_DRAWING_COLORS = {"恐龙": "#22c55e", "猫": "#f59e0b", "爱心": "#ef4444",
                   "星星": "#eab308", "房子": "#38bdf8", "太阳": "#f97316",
                   "鱼": "#06b6d4", "花": "#ec4899", "火箭": "#a78bfa",
                   "树": "#16a34a", "汽车": "#60a5fa"}
for _name, _color in _DRAWING_COLORS.items():
    DRAWINGS[_name] = [(_color, _stroke) for _stroke in DRAWINGS[_name]]
DRAWINGS["小猫"] = DRAWINGS["猫"]
DRAWINGS["心"] = DRAWINGS["爱心"]
DRAWINGS["五角星"] = DRAWINGS["星星"]
