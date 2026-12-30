"""中文命令解析：把语音/文字命令变成结构化动作。纯逻辑，可跨平台测试。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 动作常量
CLICK = "click"
DOUBLE_CLICK = "double_click"
RIGHT_CLICK = "right_click"
OPEN = "open"
FIND = "find"
SCROLL = "scroll"
TYPE_TEXT = "type_text"
KEY = "key"
STOP = "stop"
CONFIRM = "confirm"
REFRESH = "refresh"
SELECT_INDEX = "select_index"
UNKNOWN = "unknown"
# 扩展动作（打字增强/标记/图片/窗口/浏览器/文件/剪贴板/记忆/宏/定时）
MIDDLE_CLICK = "middle_click"
LONG_PRESS = "long_press"
HOVER = "hover"
DRAG = "drag"                    # target -> extra["dest"]
MARK = "mark"                    # 标记一个；extra["all"]=True 标记全部
CLEAR_MARKS = "clear_marks"
TEACH = "teach"
NEXT_STEP = "next_step"
IMAGE_PIN = "image_pin"          # 放图片悬浮（text=路径，可空=选文件）
IMAGE_SEARCH = "image_search"    # 上网找图片放出来（text=关键词）
IMAGE_NEXT = "image_next"        # 网上图片下一张/上一张（extra["op"]=next/prev）
IMAGE_PASTE = "image_paste"
IMAGE_CLOSE = "image_close"
SCREENSHOT_PIN = "screenshot_pin"
SAVE_ANNOTATED = "save_annotated"
SCREENSHOT = "screenshot"
EXTRACT_TEXT = "extract_text"
READ_ALOUD = "read_aloud"
STOP_READ = "stop_read"
SUMMARIZE = "summarize"
FIND_ALL = "find_all"            # extra["count"]=True 时只报数量
WINDOW = "window"                # extra["op"]=min/max/left/right/close/switch/desktop/restore
BROWSER = "browser"              # extra["op"]=url/search/new_tab/close_tab/back/forward/reload/bookmark/find
FILE_OP = "file_op"              # extra["op"]=open_folder/find_file/open_file
CLIPBOARD = "clipboard"          # extra["op"]=paste_n/history/clear
PHRASE = "phrase"                # extra["op"]=save/insert/list
ALIAS = "alias"                  # extra["op"]=remember/forget
MACRO = "macro"                  # extra["op"]=start/stop/run/list
TIMER = "timer"                  # extra["op"]=set/list/clear
DICTATE = "dictate"
DELETE_LAST = "delete_last"
UNDO_TYPE = "undo_type"
ZOOM = "zoom"                    # direction +1 放大 -1 缩小
HSCROLL = "hscroll"              # direction +1 向右 -1 向左
WAIT = "wait"
DIAGNOSTICS = "diagnostics"
HELP = "help"
CLEAR_HISTORY = "clear_history"
DRAW = "draw"                    # 在屏幕上画简笔画（target=画什么）
MAGNIFIER = "magnifier"          # 放大镜：target 可空（鼠标处/最后标记）
PRIVACY_MASK = "privacy_mask"    # extra["op"]=on/off
TASK_QUEUE = "task_queue"        # extra["op"]=add/list/run/clear
SEND_TEXT = "send_text"          # 输入与发送分开：发送需二次确认
COPY_ANNOTATED = "copy_annotated"
WAIT_FOR = "wait_for"            # 条件等待：extra["op"]=appear/disappear
PAUSE_TASK = "pause_task"        # 暂停多步/队列/宏（保留剩余步骤）
RESUME_TASK = "resume_task"      # 继续被暂停的任务
EXTRACT_TABLE = "extract_table"  # 按行列提取屏幕表格/列表为 TSV
IMAGE_OCR = "image_ocr"          # 提取图片（最近钉图/截图）里的文字
SPEAK_TOGGLE = "speak_toggle"    # extra["op"]=on/off 语音播报反馈
PERMISSION_WIZARD = "permission_wizard"
MINI_BAR = "mini_bar"            # extra["op"]=show/hide 迷你状态条
SYSTEM = "system"                # 系统/媒体/常用应用：extra["op"]=...
REPEAT_LAST = "repeat_last"      # 重复上一个命令（危险命令不重复）

# 常用按键名 -> Windows 虚拟键码
KEY_MAP = {
    "回车": 0x0D, "确认键": 0x0D, "enter": 0x0D,
    "空格": 0x20, "space": 0x20,
    "删除": 0x2E, "delete": 0x2E, "退格": 0x08, "backspace": 0x08,
    "退出键": 0x1B, "esc": 0x1B, "escape": 0x1B,
    "制表": 0x09, "tab": 0x09,
    "上": 0x26, "上方向": 0x26, "下": 0x28, "下方向": 0x28,
    "左": 0x25, "左方向": 0x25, "右": 0x27, "右方向": 0x27,
    "主页": 0x24, "home": 0x24, "结尾": 0x23, "end": 0x23,
    "上一页": 0x21, "pageup": 0x21, "下一页": 0x22, "pagedown": 0x22,
    "复制": None, "粘贴": None, "剪切": None, "全选": None, "撤销": None,
    "win": 0x5B, "win键": 0x5B, "菜单键": 0x5D, "插入": 0x2D,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},   # F1..F12
}
# 组合键：名称 -> (修饰键 VK 列表, 主键 VK)
COMBO_MAP = {
    "复制": ([0x11], 0x43), "粘贴": ([0x11], 0x56), "剪切": ([0x11], 0x58),
    "全选": ([0x11], 0x41), "撤销": ([0x11], 0x5A), "保存": ([0x11], 0x53),
    "查找键": ([0x11], 0x46), "重做": ([0x11], 0x59),
    "新建": ([0x11], 0x4E), "打印": ([0x11], 0x50),
    "加粗": ([0x11], 0x42), "斜体": ([0x11], 0x49),
}

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# 高风险目标词：点击前需要二次确认
RISK_WORDS = ("删除", "发送", "付款", "支付", "转账", "覆盖", "退出", "关机",
              "重启", "卸载", "格式化", "清空", "注销", "购买", "下单", "确认支付",
              "清空回收站", "永久删除", "解除绑定", "恢复出厂", "重置", "同意并继续")

# 位置词 -> 归一化位置（用于重名目标消歧）
POSITION_WORDS = [
    ("左上角", "top-left"), ("右上角", "top-right"),
    ("左下角", "bottom-left"), ("右下角", "bottom-right"),
    ("左上", "top-left"), ("右上", "top-right"),
    ("左下", "bottom-left"), ("右下", "bottom-right"),
    ("正中间", "center"), ("中间", "center"), ("中央", "center"),
    ("最上面", "top"), ("最下面", "bottom"), ("最左边", "left"),
    ("最右边", "right"), ("上面", "top"), ("下面", "bottom"),
    ("左边", "left"), ("右边", "right"), ("上方", "top"),
    ("下方", "bottom"), ("左侧", "left"), ("右侧", "right"),
    ("顶部", "top"), ("底部", "bottom"),
]

# 语音常听错的命令动词（同音/近音）-> 正确动词。只修句首，避免误伤目标名。
_VERB_FIXES = [
    ("电机", "点击"), ("点机", "点击"), ("典击", "点击"), ("点几", "点击"),
    ("双机", "双击"), ("霜击", "双击"), ("又见", "右键"), ("右建", "右键"),
    ("右健", "右键"), ("大开", "打开"), ("打卡", "打开"), ("查造", "查找"),
    ("找造", "查找"), ("庭止", "停止"), ("听只", "停止"), ("停子", "停止"),
    ("却认", "确认"), ("确人", "确认"), ("向下棍动", "向下滚动"),
    ("向上棍动", "向上滚动"), ("向下滚洞", "向下滚动"),
    ("书入", "输入"), ("输如", "输入"),
]

# 口语填充词（句首），去掉不影响命令
_FILLERS = ("请帮我", "麻烦你", "麻烦", "帮我", "请你", "请", "给我", "劳驾",
            "我想", "我要", "那个", "就是", "嗯", "啊", "喂")


@dataclass
class Command:
    action: str
    target: str = ""
    text: str = ""
    key_name: str = ""
    amount: int = 3          # 滚动格数
    direction: int = -1      # 滚动方向：-1 向下，+1 向上
    index: int = -1          # select_index 时的序号（0 起）
    position: str = ""       # top-left/top-right/.../center，位置词消歧
    raw: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def needs_target(self) -> bool:
        return self.action in (CLICK, DOUBLE_CLICK, RIGHT_CLICK, OPEN, FIND,
                               MIDDLE_CLICK, LONG_PRESS, HOVER, MARK, TEACH,
                               FIND_ALL, DRAG)


def is_risky(target: str) -> bool:
    return any(w in (target or "") for w in RISK_WORDS)


# 极高风险：不可逆或涉及钱/系统。需要连说两次“确认”才执行，
# 第一次确认只复述目标，防止语音误听一次就点下去。
EXTREME_RISK_WORDS = ("付款", "支付", "转账", "格式化", "清空回收站",
                      "永久删除", "恢复出厂", "关机", "重启", "注销",
                      "卸载", "解除绑定", "确认支付", "立即购买",
                      "提交订单", "删除账号", "注销账号")


def is_extreme_risk(target: str) -> bool:
    return any(w in (target or "") for w in EXTREME_RISK_WORDS)


def risk_tier(target: str) -> int:
    """0 普通 / 1 高风险（确认一次）/ 2 极高风险（确认两次）。"""
    if is_extreme_risk(target):
        return 2
    if is_risky(target):
        return 1
    return 0


def _clean(s: str) -> str:
    s = (s or "").strip()
    s = s.strip("，。！？、,.!?;；:：\"'“”‘’")
    return s.strip()


def extract_position(s: str) -> tuple:
    """从目标短语里抽出位置词，返回 (剩余目标, 位置)。如 左上角的确定 -> (确定, top-left)。"""
    text = s or ""
    for word, pos in POSITION_WORDS:
        for pat in (word + "的", word + "那个", word + "这个", word):
            if text.startswith(pat) and len(text) > len(pat):
                return _clean(text[len(pat):]), pos
            if text.endswith("的" + word) and len(text) > len(word) + 1:
                return _clean(text[: -(len(word) + 1)]), pos
    return text, ""


def correct_verbs(compact: str) -> str:
    """修正句首命令动词的同音误识别；目标名里的同音字不动（靠匹配层同音键）。"""
    for wrong, right in _VERB_FIXES:
        if compact.startswith(wrong):
            return right + compact[len(wrong):]
    return compact


def _strip_fillers(compact: str) -> str:
    changed = True
    while changed:
        changed = False
        for f in _FILLERS:
            # “请/啊”等单字只在后面还剩至少 2 字时才剥，避免把目标剥没
            if compact.startswith(f) and len(compact) - len(f) >= 2:
                compact = compact[len(f):]
                changed = True
                break
    return compact


def _strip_target(s: str) -> str:
    s = _clean(s)
    # 去掉尾部口语后缀
    s = re.sub(r"(这个|那个)?(按钮|图标|选项|菜单|链接|一下|吧|呀|啊)$", "", s)
    s = re.sub(r"^(那个|这个)", "", s)
    return _clean(s)[:120]   # 目标名不可能这么长，防异常长输入拖慢匹配


_MOD_KEYS = {"ctrl": 0x11, "control": 0x11, "控制": 0x11,
             "shift": 0x10, "上档": 0x10, "alt": 0x12,
             "win": 0x5B, "windows": 0x5B}
_MAIN_KEYS = {**{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
              **{c: ord(c) for c in "0123456789"},
              **{f"f{i}": 0x6F + i for i in range(1, 13)},
              "esc": 0x1B, "tab": 0x09, "enter": 0x0D, "回车": 0x0D,
              "空格": 0x20, "space": 0x20, "退格": 0x08, "删除": 0x2E,
              "左": 0x25, "上": 0x26, "右": 0x27, "下": 0x28,
              "home": 0x24, "end": 0x23}


def parse_key_combo(body: str):
    """解析组合键写法：ctrl+c / Ctrl加Shift加Esc / win加d。
    返回 (修饰键VK列表, 主键VK, 显示名) 或 None。纯逻辑可测。"""
    parts = [p for p in re.split(r"\+|加", (body or "").lower()) if p]
    if len(parts) < 2:
        return None
    mods, seen = [], set()
    for p in parts[:-1]:
        vk = _MOD_KEYS.get(p)
        if vk is None or vk in seen:
            return None
        seen.add(vk)
        mods.append(vk)
    main = _MAIN_KEYS.get(parts[-1])
    if main is None:
        return None
    label = "+".join(parts[:-1] + [parts[-1].upper()
                                    if len(parts[-1]) == 1 else parts[-1]])
    return mods, main, label


def split_sequence(raw: str) -> list:
    """把多步命令拆成单步：打开微信，然后点击文件传输助手。
    输入文字命令不拆（文本里可能含连接词）。拆不出多步时返回 [raw]。"""
    text = _clean(raw)
    if not text or re.match(r"^(输入|打字|写上|键入|听写|预览输入|加入队列|保存常用语|记住|.*提醒我)", text):
        return [raw] if text else []
    parts = re.split(r"(?:然后|接着|之后|再然后|，再|,再|；|;|，然后)", text)
    parts = [_clean(p) for p in parts]
    parts = [re.sub(r"^再(?=(点击|点|打开|双击|右键|查找|向下|向上|按|输入))", "", p)
             for p in parts]
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return [raw]
    # 每一步都必须能解析成明确命令（裸目标也算），否则不拆，避免误拆目标名
    if all(parse_command(p).action != UNKNOWN for p in parts):
        return parts[:6]  # 单次最多 6 步，防误触发连环点击
    return [raw]


def _parse_amount(s: str, default: int = 3) -> int:
    m = re.search(r"(\d+)", s)
    if m:
        return max(1, min(30, int(m.group(1))))
    for ch, v in _CN_NUM.items():
        if ch in s:
            return v
    if "一点" in s or "小" in s:
        return 1
    if "多" in s or "大" in s or "到底" in s:
        return 10
    return default


def parse_command(raw: str) -> Command:
    """解析一句中文命令。无法识别时把整句当作点击目标（语音场景最常见）。"""
    text = _clean(raw)
    if not text:
        return Command(UNKNOWN, raw=raw)
    compact = re.sub(r"\s+", "", text)
    compact = correct_verbs(_strip_fillers(compact))
    # 输入类命令保留原文：把句首填充词从原文里也剥掉
    for f in _FILLERS:
        if text.startswith(f) and len(text) - len(f) >= 2:
            text = text[len(f):].lstrip()
            break
    low = compact.lower()

    # 紧急停止 / 取消
    if compact in ("停止", "停", "取消", "别点了", "不要点了", "停下", "住手",
                   "紧急停止", "停一下", "别动", "不要动", "停停停", "算了",
                   "不用了", "取消操作"):
        return Command(STOP, raw=raw)
    if compact in ("确认", "确定执行", "是的确认", "确认执行", "就确认",
                   "确认点击", "对确认"):
        return Command(CONFIRM, raw=raw)
    if compact in ("重新识别", "刷新", "再看一下", "重新看", "扫描", "立即识别",
                   "再识别一次", "重新扫描"):
        return Command(REFRESH, raw=raw)
    # 只有动词、没说目标：不能把“点击”拆成点“击”乱点，明确报没听清目标
    if compact in ("点击", "点", "点一下", "双击", "右键", "中键", "长按",
                   "查找", "找", "标记", "圈出", "教我点", "输入", "打字",
                   "听写", "搜索", "按", "加入队列", "预览输入"):
        return Command(UNKNOWN, raw=raw, extra={"missing_target": True})

    # 第N个（重名候选选择）
    m = re.fullmatch(r"第([一二两三四五六七八九十\d]+)个?", compact)
    if m:
        token = m.group(1)
        idx = int(token) if token.isdigit() else _CN_NUM.get(token, 1)
        return Command(SELECT_INDEX, index=max(0, idx - 1), raw=raw)

    # ---- 扩展命令（顺序在通用点击/滚动之前，避免被误拆） ----
    ext = _parse_extended(text, compact, raw)
    if ext is not None:
        return ext

    # 滚动到头/到底
    if compact in ("滚到底部", "滚动到底部", "翻到底部", "到最下面",
                   "滚到最下面", "页面底部", "回到底部", "到底部",
                   "回到最下面"):
        return Command(SCROLL, direction=-1, amount=30, raw=raw,
                       extra={"edge": "bottom"})
    if compact in ("回到顶部", "滚到顶部", "滚动到顶部", "翻到顶部",
                   "到最上面", "滚到最上面", "页面顶部", "回到最上面",
                   "回顶部"):
        return Command(SCROLL, direction=1, amount=30, raw=raw,
                       extra={"edge": "top"})
    # 滚动
    if re.search(r"(向下|往下|下翻|下滑|向下滚|往下滚|往下滑|翻到下面)", compact):
        return Command(SCROLL, direction=-1, amount=_parse_amount(compact), raw=raw)
    if re.search(r"(向上|往上|上翻|上滑|向上滚|往上滚|往上滑|翻到上面)", compact):
        return Command(SCROLL, direction=1, amount=_parse_amount(compact), raw=raw)
    if compact in ("滚动", "滚一下"):
        return Command(SCROLL, direction=-1, amount=3, raw=raw)

    # 输入文字：输入xxx / 打字xxx / 写上xxx（保留原文大小写与空格）
    m = re.match(r"^(输入|打字|写上|键入)[:：]?\s*(.+)$", text)
    if m:
        return Command(TYPE_TEXT, text=m.group(2).strip(), raw=raw)

    # 按键：按回车 / 按一下空格 / 按F5 / 按Ctrl加C / 按Win加D / 复制 / 粘贴
    m = re.match(r"^按(一下)?(.+?)(键)?$", compact)
    if m:
        name = m.group(2).lower()
        combo = parse_key_combo(name)
        if combo:
            mods, vk, label = combo
            return Command(KEY, key_name=label, raw=raw,
                           extra={"mods": mods, "vk": vk})
        if name in KEY_MAP or name in COMBO_MAP:
            return Command(KEY, key_name=name, raw=raw)
    if low in COMBO_MAP:
        return Command(KEY, key_name=low, raw=raw)

    # 带目标的动作（顺序：双击/右键在点击之前判断）
    patterns = [
        (DOUBLE_CLICK, r"^(双击|点两下|连点两下)(.+)$"),
        (RIGHT_CLICK, r"^(右键点击|右键点|右键|点右键)(.+)$"),
        (FIND, r"^(只找|查找|找一下|找到|找找|找)(.+)$"),
        (OPEN, r"^(?:打开|启动|运行|开启|点开)(?:一下)?(.+)$"),
        (CLICK, r"^(点击|点一下|点|选择|选|按一下|按下|按|进入)(.+)$"),
    ]
    for action, pat in patterns:
        m = re.match(pat, compact)
        if m:
            target, position = extract_position(
                _strip_target(m.group(m.lastindex)))
            target = _strip_target(target)
            if target:
                return Command(action, target=target, position=position,
                               raw=raw)

    # 裸目标：整句当作要点击的东西
    target, position = extract_position(_strip_target(compact))
    target = _strip_target(target)
    if target:
        return Command(CLICK, target=target, position=position, raw=raw,
                       extra={"bare": True})
    return Command(UNKNOWN, raw=raw)


def _parse_extended(text: str, compact: str, raw: str):
    """扩展命令解析；不匹配返回 None，交给通用解析。"""
    def C(action, **kw):
        return Command(action, raw=raw, **kw)

    if compact in ("帮助", "你能做什么", "有什么功能", "你会什么", "使用帮助"):
        return C(HELP)
    if compact in ("自检", "诊断", "自检一下", "检查一下自己", "诊断报告"):
        return C(DIAGNOSTICS)
    if compact in ("权限向导", "检查权限", "需要什么权限", "权限检查",
                   "首次设置", "设置向导"):
        return C(PERMISSION_WIZARD)
    if compact in ("暂停", "暂停一下", "先暂停", "暂停任务", "先停一下手头"):
        return C(PAUSE_TASK)
    if compact in ("继续", "继续执行", "接着做", "继续任务", "恢复执行"):
        return C(RESUME_TASK)
    if compact in ("开启播报", "打开播报", "开启语音播报", "打开语音播报",
                   "播报结果"):
        return C(SPEAK_TOGGLE, extra={"op": "on"})
    if compact in ("关闭播报", "别播报了", "不要播报", "关闭语音播报"):
        return C(SPEAK_TOGGLE, extra={"op": "off"})
    if compact in ("迷你状态条", "收起成状态条", "收起窗口", "收起助手",
                   "变成小条"):
        return C(MINI_BAR, extra={"op": "show"})
    if compact in ("展开助手", "展开窗口", "恢复助手窗口", "打开助手窗口"):
        return C(MINI_BAR, extra={"op": "hide"})
    # ---- 系统 / 媒体 / 常用应用 / 模式切换（高频，顺序靠前防误解析） ----
    if compact in ("重复上一个命令", "重复上一条命令", "再来一次",
                   "再做一次", "重复刚才的命令"):
        return C(REPEAT_LAST)
    if compact in ("点错了", "点错啦", "刚才点错了"):
        return C(SYSTEM, extra={"op": "mistake"})
    if compact in ("现在几点", "几点了", "现在时间", "报时"):
        return C(SYSTEM, extra={"op": "time_query"})
    if compact in ("今天几号", "今天星期几", "今天日期", "今天是几号"):
        return C(SYSTEM, extra={"op": "date_query"})
    if compact in ("只找不点", "开启只找不点", "打开只找不点模式",
                   "只找不点模式"):
        return C(SYSTEM, extra={"op": "only_find", "on": True})
    if compact in ("可以点击了", "关闭只找不点", "退出只找不点",
                   "恢复点击", "正常点击模式"):
        return C(SYSTEM, extra={"op": "only_find", "on": False})
    if compact in ("开启持续识别", "打开持续识别"):
        return C(SYSTEM, extra={"op": "continuous", "on": True})
    if compact in ("关闭持续识别", "停止持续识别"):
        return C(SYSTEM, extra={"op": "continuous", "on": False})
    _voice_modes = {"改成常开模式": "always", "常开模式": "always",
                    "改成唤醒词模式": "wake", "唤醒词模式": "wake",
                    "改成按住说话模式": "ptt", "按住说话模式": "ptt",
                    "改成按键说话模式": "ptt", "按键说话模式": "ptt"}
    if compact in _voice_modes:
        return C(SYSTEM, extra={"op": "voice_mode",
                                "mode": _voice_modes[compact]})
    if re.search(r"(调大音量|音量调大|声音大一点|音量大一点|大声一点|"
                 r"把音量调大)", compact):
        amount = 2 if "一点" in compact else 10 if "很多" in compact else 5
        return C(SYSTEM, amount=amount, extra={"op": "volume_up"})
    if re.search(r"(调小音量|音量调小|声音小一点|音量小一点|小声一点|"
                 r"把音量调小)", compact):
        amount = 2 if "一点" in compact else 10 if "很多" in compact else 5
        return C(SYSTEM, amount=amount, extra={"op": "volume_down"})
    if compact in ("静音", "取消静音", "关闭声音", "打开声音"):
        return C(SYSTEM, extra={"op": "mute"})
    if compact in ("播放暂停", "暂停播放", "继续播放", "播放", "暂停音乐",
                   "继续放歌", "放歌暂停"):
        return C(SYSTEM, extra={"op": "play_pause"})
    if compact in ("下一首", "下一曲", "切歌", "换一首"):
        return C(SYSTEM, extra={"op": "next_track"})
    if compact in ("上一首", "上一曲"):
        return C(SYSTEM, extra={"op": "prev_track"})
    if compact in ("停止播放", "停止音乐"):
        return C(SYSTEM, extra={"op": "stop_media"})
    if compact in ("快进", "往后快进"):
        return C(SYSTEM, extra={"op": "seek_forward"})
    if compact in ("快退", "往前快退", "倒退一点"):
        return C(SYSTEM, extra={"op": "seek_back"})
    if compact in ("屏幕亮一点", "调亮屏幕", "亮度调高", "把屏幕调亮"):
        return C(SYSTEM, extra={"op": "brightness_up"})
    if compact in ("屏幕暗一点", "调暗屏幕", "亮度调低", "把屏幕调暗"):
        return C(SYSTEM, extra={"op": "brightness_down"})
    if compact in ("打开开始菜单", "开始菜单", "打开开始"):
        return C(SYSTEM, extra={"op": "start_menu"})
    if compact in ("打开通知", "通知中心", "查看通知", "打开通知中心"):
        return C(SYSTEM, extra={"op": "notifications"})
    if compact in ("打开快速设置", "快速设置", "打开控制中心"):
        return C(SYSTEM, extra={"op": "quick_settings"})
    if compact in ("截图工具", "打开截图工具", "区域截图", "框选截图"):
        return C(SYSTEM, extra={"op": "screenshot_tool"})
    if compact in ("切换输入法", "换输入法", "中英文切换"):
        return C(SYSTEM, extra={"op": "input_method"})
    if compact in ("把鼠标移到中间", "鼠标移到屏幕中间", "鼠标回中间"):
        return C(SYSTEM, extra={"op": "mouse_center"})
    if compact in ("锁屏", "锁定电脑", "锁定屏幕"):
        return C(SYSTEM, extra={"op": "lock"})
    if compact in ("清空回收站", "倒空回收站"):
        return C(SYSTEM, extra={"op": "empty_recycle"})
    if compact in ("全屏", "进入全屏", "退出全屏", "取消全屏"):
        return C(KEY, key_name="f11")
    if compact in ("保存文件", "保存一下", "保存当前文件"):
        return C(KEY, key_name="保存")
    if compact in ("另存为", "文件另存为"):
        return C(KEY, key_name="另存为",
                 extra={"mods": [0x11, 0x10], "vk": 0x53})
    if compact in ("新建文件", "新建一个文件", "新建文档"):
        return C(KEY, key_name="新建")
    if compact in ("打开文件对话框",):
        return C(KEY, key_name="打开文件",
                 extra={"mods": [0x11], "vk": 0x4F})
    _system_apps = {
        "打开任务管理器": "task_manager", "任务管理器": "task_manager",
        "打开记事本": "notepad", "打开计算器": "calculator",
        "打开画图": "paint", "打开控制面板": "control_panel",
        "打开系统设置": "settings", "打开回收站": "recycle_bin",
        "打开文件资源管理器": "explorer", "打开资源管理器": "explorer",
        "打开文件管理器": "explorer", "文件管理器": "explorer",
        "打开文件夹": "explorer",
        "打开此电脑": "explorer", "打开我的电脑": "explorer",
        "打开浏览器": "browser",
    }
    if compact in _system_apps:
        return C(SYSTEM, extra={"op": "launch",
                                "app": _system_apps[compact]})
    # 打开设置：优先系统设置（屏幕上真有“设置”按钮时说“点击设置”）
    if compact == "打开设置":
        return C(SYSTEM, extra={"op": "launch", "app": "settings"})
    # 标签切换要在“切到X窗口”规则之前（否则被当成切窗口）
    if compact in ("下一个标签", "切换到下一个标签", "下一个标签页"):
        return C(BROWSER, extra={"op": "next_tab"})
    if compact in ("上一个标签", "切换到上一个标签", "上一个标签页"):
        return C(BROWSER, extra={"op": "prev_tab"})
    if compact in ("提取表格", "复制表格", "把表格复制下来", "提取列表",
                   "复制这个表格"):
        return C(EXTRACT_TABLE)
    if compact in ("提取图片文字", "识别图片文字", "图片里的文字",
                   "读图片文字", "把图片文字复制下来"):
        return C(IMAGE_OCR)
    # 条件等待：等确定出现 / 等加载消失 / 等确定出现再点确定（可带最多N秒）
    m = re.match(r"^(?:等|等待)(.+?)(出现|消失)(?:再(?:点|点击)(.+?))?"
                 r"(?:最多(\d+)秒)?$", compact)
    if m and m.group(1) not in ("一下",):
        timeout = int(m.group(4)) if m.group(4) else 30
        extra = {"op": "appear" if m.group(2) == "出现" else "disappear"}
        if m.group(3):
            extra["then_target"] = _strip_target(m.group(3))
        return C(WAIT_FOR, target=_strip_target(m.group(1)),
                 amount=max(3, min(120, timeout)), extra=extra)
    m = re.match(r"^(?:等|等待)(.+?)加载(?:完成|完)(?:再(?:点|点击)(.+))?$",
                 compact)
    if m:
        extra = {"op": "disappear"}
        if m.group(2):
            extra["then_target"] = _strip_target(m.group(2))
        return C(WAIT_FOR, target=_strip_target(m.group(1) + "加载"),
                 amount=30, extra=extra)
    if compact in ("清除标记", "去掉标记", "清除所有标记", "取消标记",
                   "擦掉标记", "擦掉所有标记", "把标记擦掉", "擦标记",
                   "擦掉", "擦掉画", "把画擦掉", "清除画"):
        return C(CLEAR_MARKS)
    if compact in ("下一步", "继续下一步", "然后呢"):
        return C(NEXT_STEP)
    if compact in ("停止朗读", "别读了", "不要读了"):
        return C(STOP_READ)
    if compact in ("删除上一句", "删掉上一句", "删除刚才那句", "删掉刚才那句",
                   "删掉刚才说的", "删除上一行"):
        return C(DELETE_LAST)
    # 发送与输入分开：输入只打字，发送单独确认（防误发）
    if compact in ("发送消息", "发出去", "发送这段", "把这段发出去",
                   "发送刚才输入的", "发送", "把这句话发出去", "发消息"):
        return C(SEND_TEXT)
    # 长文本预览：先看再确认输入
    m = re.match(r"^(?:预览输入|先预览)[:：]?\s*(.+)$", text)
    if m:
        return C(TYPE_TEXT, text=m.group(1).strip(),
                 extra={"preview": True})
    # 编辑命令补齐
    edit_ops = {"复制选中": "复制", "粘贴进来": "粘贴", "剪切选中": "剪切",
                "选中全部": "全选", "全选文字": "全选", "重做": "重做",
                "删除选中": "删除", "删掉选中": "删除"}
    if compact in edit_ops:
        return C(KEY, key_name=edit_ops[compact])
    # 放大镜 / 隐私遮罩 / 任务队列 / 复制标注
    if compact in ("放大镜", "放大这里", "放大鼠标处", "放大标记",
                   "放大看看", "放大这一块"):
        return C(MAGNIFIER)
    m = re.match(r"^放大镜看(.+)$", compact)
    if m:
        return C(MAGNIFIER, target=_strip_target(m.group(1)))
    if compact in ("隐私遮罩", "遮住密码", "遮住密码框", "遮住敏感内容",
                   "开启隐私遮罩"):
        return C(PRIVACY_MASK, extra={"op": "on"})
    if compact in ("关闭隐私遮罩", "去掉遮罩", "取消遮罩"):
        return C(PRIVACY_MASK, extra={"op": "off"})
    if compact in ("复制标注截图", "把标注复制下来", "复制标注图"):
        return C(COPY_ANNOTATED)
    m = re.match(r"^加入队列[:：]?\s*(.+)$", text)
    if m:
        return C(TASK_QUEUE, text=m.group(1).strip(), extra={"op": "add"})
    if compact in ("查看队列", "队列里有什么", "任务队列"):
        return C(TASK_QUEUE, extra={"op": "list"})
    if compact in ("执行队列", "开始执行队列", "运行队列"):
        return C(TASK_QUEUE, extra={"op": "run"})
    if compact in ("清空队列", "取消队列"):
        return C(TASK_QUEUE, extra={"op": "clear"})
    if compact in ("撤销上次输入", "撤销刚才输入", "删掉刚才输入的",
                   "撤销刚才打的"):
        return C(UNDO_TYPE)
    m = re.match(r"^听写[:：]?\s*(.+)$", text)
    if m:
        return C(DICTATE, text=m.group(1).strip())
    # 常用语
    m = re.match(r"^(?:保存|记住)常用语(.+?)(?:为|是|内容是)[:：]?(.+)$", text)
    if m:
        return C(PHRASE, target=m.group(1).strip(), text=m.group(2).strip(),
                 extra={"op": "save"})
    m = re.match(r"^(?:插入|用|发送)?常用语(.+)$", compact)
    if m and compact not in ("常用语列表",):
        return C(PHRASE, target=m.group(1), extra={"op": "insert"})
    if compact in ("常用语列表", "有哪些常用语", "常用语有哪些"):
        return C(PHRASE, extra={"op": "list"})
    # 别名记忆
    m = re.match(r"^记住(.+?)(?:就是|是指|指的是)(.+)$", compact)
    if m:
        return C(ALIAS, target=m.group(1), text=m.group(2),
                 extra={"op": "remember"})
    m = re.match(r"^以后(?:说)?(.+?)(?:就)?(?:指|是)(.+)$", compact)
    if m:
        return C(ALIAS, target=m.group(1), text=m.group(2),
                 extra={"op": "remember"})
    m = re.match(r"^(?:忘掉|忘记)(.+)$", compact)
    if m:
        return C(ALIAS, target=m.group(1), extra={"op": "forget"})
    # 宏
    m = re.match(r"^(?:开始)?录制宏(.+)$", compact)
    if m:
        return C(MACRO, target=m.group(1), extra={"op": "start"})
    if compact in ("停止录制", "录制完成", "结束录制"):
        return C(MACRO, extra={"op": "stop"})
    m = re.match(r"^(?:运行|执行|播放)宏(.+)$", compact)
    if m:
        return C(MACRO, target=m.group(1), extra={"op": "run"})
    if compact in ("宏列表", "有哪些宏"):
        return C(MACRO, extra={"op": "list"})
    # 定时提醒
    if compact in ("提醒列表", "有哪些提醒", "查看提醒"):
        return C(TIMER, extra={"op": "list"})
    if compact in ("取消所有提醒", "清空提醒", "取消提醒"):
        return C(TIMER, extra={"op": "clear"})
    if "提醒" in compact and re.search(r"(后|点).{0,4}提醒|提醒我", compact):
        return C(TIMER, text=raw, extra={"op": "set"})
    # 剪贴板 / 历史
    m = re.fullmatch(r"粘贴第([一二两三四五六七八九十\d]+)条", compact)
    if m:
        token = m.group(1)
        idx = int(token) if token.isdigit() else _CN_NUM.get(token, 1)
        return C(CLIPBOARD, index=max(0, idx - 1), extra={"op": "paste_n"})
    if compact in ("剪贴板历史", "复制历史", "查看剪贴板"):
        return C(CLIPBOARD, extra={"op": "history"})
    if compact in ("清空剪贴板历史", "清空复制历史"):
        return C(CLIPBOARD, extra={"op": "clear"})
    if compact in ("清空历史", "清空记忆", "清除所有记忆"):
        return C(CLEAR_HISTORY)
    # 窗口管理
    window_ops = {
        "最小化窗口": "min", "最小化": "min", "最大化窗口": "max",
        "最大化": "max", "还原窗口": "restore", "靠左分屏": "left",
        "窗口靠左": "left", "靠右分屏": "right", "窗口靠右": "right",
        "左分屏": "left", "右分屏": "right", "关闭窗口": "close",
        "关掉窗口": "close", "切换窗口": "switch", "下一个窗口": "switch",
        "显示桌面": "desktop", "回到桌面": "desktop", "回桌面": "desktop",
        "关闭这个窗口": "close", "关掉这个窗口": "close",
        "关闭当前窗口": "close",
        "下一个桌面": "next_desktop", "切换到下一个桌面": "next_desktop",
        "上一个桌面": "prev_desktop", "切换到上一个桌面": "prev_desktop",
        "新建桌面": "new_desktop", "新建虚拟桌面": "new_desktop",
        "关闭当前桌面": "close_desktop", "任务视图": "task_view",
        "把窗口移到另一个屏幕": "move_screen",
        "窗口移到副屏": "move_screen", "窗口移到主屏": "move_screen",
        "关闭当前应用": "close", "关闭这个软件": "close",
        "关掉这个软件": "close", "关闭当前软件": "close",
        "最小化所有窗口": "minimize_all", "全部最小化": "minimize_all",
        "恢复所有窗口": "restore_all",
    }
    if compact in window_ops:
        return C(WINDOW, extra={"op": window_ops[compact]})
    m = re.match(r"^(最小化|最大化)(.+?)(?:窗口)?$", compact)
    if m and m.group(2) not in ("所有", "全部"):
        return C(WINDOW, target=_strip_target(m.group(2)),
                 extra={"op": "min_app" if m.group(1) == "最小化" else "max_app"})
    # 切到指定窗口：切到微信窗口 / 切换到记事本
    m = re.match(r"^(?:切到|切换到)(.+?)(?:窗口)?$", compact)
    if m and m.group(1) not in ("下一个桌面", "上一个桌面"):
        return C(WINDOW, target=_strip_target(m.group(1)),
                 extra={"op": "switch_to"})
    # 宾语前置：把微信打开 / 微信打开
    m = re.match(r"^把(.+?)(?:打开|点开|启动)$", compact)
    if m and m.group(1) not in ("这个", "那个"):
        return C(OPEN, target=_strip_target(m.group(1)))
    m = re.match(r"^(.{1,20}?)打开$", compact)
    if m and not compact.startswith(("打开", "点开", "把", "点击", "点",
                                     "选择", "选", "按", "进入", "双击",
                                     "右键", "查找", "找", "标记", "圈出",
                                     "框出", "教我", "只找")) \
            and not any(w in m.group(1) for w in
                        ("点击", "关闭", "关掉", "输入", "搜索", "查找")):
        return C(OPEN, target=_strip_target(m.group(1)))
    # 在屏幕上画画：画一只恐龙 / 画个爱心
    m = re.match(r"^(?:给我|帮我|请)?画(?:一只|一个|个|一幅|幅)?(.+?)(?:吧|呀|啊)?$", compact)
    if m and not m.group(1).startswith(("框", "圈", "箭头")) \
            and "标记" not in m.group(1):
        return C(DRAW, target=_strip_target(m.group(1)))
    # 关闭指定应用：关闭微信 / 关掉记事本（窗口/标签等已在上面处理）
    m = re.match(r"^(?:关闭|关掉)(.+?)(?:窗口|软件|应用)?$", compact)
    if m and m.group(1) not in ("当前", "这个", "图片", "隐私遮罩", "播报", "标签", "当前标签", "这个标签", "标签页", "当前标签页", "这个标签页"):
        return C(WINDOW, target=_strip_target(m.group(1)),
                 extra={"op": "close_app"})
    # 常用需求：没装对应软件就开网页版/搜索，不放弃
    import urllib.parse as _up
    def _web(url):
        return C(BROWSER, text=url, extra={"op": "url"})
    def _search(q):
        return _web("https://cn.bing.com/search?q=" + _up.quote(q))
    m = re.match(r"^(?:我要|我想|帮我)?看(.+?)(?:的)?(?:视频|电影|电视剧|动漫|直播)?$", compact)
    if compact in ("看视频", "看电影", "看电视剧", "看动漫", "看直播", "我要看视频"):
        return _web("https://www.bilibili.com")
    if m and ("视频" in compact or "电影" in compact or "电视剧" in compact
              or "动漫" in compact) and m.group(1) not in ("", "一", "点"):
        return _web("https://search.bilibili.com/all?keyword="
                    + _up.quote(m.group(1)))
    if compact in ("看新闻", "新闻", "今日新闻", "热点新闻"):
        return _web("https://news.baidu.com")
    if compact in ("查快递", "快递", "我的快递", "快递到哪了",
                   "查一下快递", "我的快递到哪了", "快递查一下", "查查快递"):
        return _web("https://www.kuaidi100.com")
    m = re.match(r"^翻译[:：]?(.+)$", text)
    if m:
        return _web("https://fanyi.baidu.com/#en/zh/"
                    + _up.quote(m.group(1).strip()))
    if compact in ("订外卖", "点外卖", "外卖", "饿了", "我要吃饭",
                   "附近有什么好吃的", "附近好吃的", "有什么好吃的"):
        return _web("https://www.meituan.com")
    m = re.match(r"^(?:导航去|导航到|去|怎么去)(.+)$", compact)
    if m and compact.startswith("导航"):
        return _web("https://ditu.amap.com/search?query="
                    + _up.quote(m.group(1)))
    if compact in ("地图", "打开地图", "导航"):
        return _web("https://ditu.amap.com")
    if compact in ("买东西", "购物", "网上购物"):
        return _web("https://www.taobao.com")
    m = re.match(r"^(?:买|购买)(.+)$", compact)
    if m and len(m.group(1)) <= 12:
        return _web("https://s.taobao.com/search?q=" + _up.quote(m.group(1)))
    if compact in ("看小说", "小说"):
        return _web("https://www.qidian.com")
    m = re.match(r"^(?:看|读)小说(.+)$", compact)
    if m:
        return _search(m.group(1) + " 小说")
    if compact in ("听小说", "听书"):
        return _web("https://www.ximalaya.com")
    m = re.match(r"^(?:查)?菜谱[:：]?(.+)?$", compact)
    if compact.startswith("菜谱") or compact.startswith("查菜谱"):
        return _search(((m.group(1) or "") + " 菜谱做法").strip())
    m = re.match(r"^怎么做(.+)$", compact)
    if m:
        return _search(m.group(1) + " 做法")
    if compact in ("查汇率", "汇率", "查一下汇率"):
        return _search("汇率")
    if compact in ("记事本", "打开记事本", "写笔记", "记笔记"):
        return C(SYSTEM, extra={"op": "launch", "app": "notepad"})
    if compact in ("调亮一点", "亮一点"):
        return C(SYSTEM, extra={"op": "brightness_up"})
    if compact in ("调暗一点", "暗一点"):
        return C(SYSTEM, extra={"op": "brightness_down"})
    m = re.match(r"^(?:想吃|吃)(.+)$", compact)
    if m and len(m.group(1)) <= 10:
        return _search("附近 " + m.group(1))
    m = re.match(r"^(.+?)的做法$", compact)
    if m:
        return _search(m.group(1) + " 做法")
    m = re.match(r"^(.+?)汇率$", compact)
    if m:
        return _search(compact)
    m = re.match(r"^(.+?)是什么意思$", compact)
    if m:
        return _web("https://fanyi.baidu.com/#en/zh/" + _up.quote(m.group(1)))
    if re.match(r"^[一二三四五六七八九十百千万亿点0-9]+[加减乘除][一二三四五六七八九十百千万亿点0-9]+等于几$", compact):
        return _search(compact)
    if compact in ("打车", "叫车", "叫出租车", "打出租车"):
        return _web("https://ditu.amap.com")
    if compact in ("订酒店", "订机票", "买机票", "机票", "酒店"):
        return _search(compact)
    if compact == "重命名":
        return C(KEY, key_name="f2")
    if compact in ("回车", "按一下回车", "敲回车"):
        return C(KEY, key_name="回车")
    # 听歌：电脑没装音乐软件也开网页版
    m = re.match(r"^(?:我要|我想|帮我)?(?:听|放|播放|来)(?:一?首|点)?(.+?)?(?:的)?歌(?:曲)?$", compact)
    if m or compact in ("听歌", "放歌", "播放音乐", "听音乐", "我要听歌"):
        who = (m.group(1) if m else "") or ""
        if who in ("", "一", "点"):
            return C(BROWSER, text="https://music.163.com", extra={"op": "url"})
        import urllib.parse
        return C(BROWSER, text="https://music.163.com/#/search/m/?s="
                 + urllib.parse.quote(who), extra={"op": "url"})
    m = re.match(r"^听(.+)$", compact)
    if m and "小说" not in compact and "书" not in compact:
        return C(BROWSER, text="https://music.163.com/#/search/m/?s="
                 + _up.quote(m.group(1)), extra={"op": "url"})
    # 小游戏：电脑上没有就开网页小游戏
    m = re.match(r"^(?:我要|我想|帮我)?(?:玩|打)(?:一?个|一?把|点)?(.+?)?(?:小)?游戏$", compact)
    if m or compact in ("小游戏", "玩游戏", "打游戏", "我要玩小游戏"):
        name = (m.group(1) if m else "") or ""
        if name in ("", "一", "点", "小"):
            return C(BROWSER, text="https://www.4399.com", extra={"op": "url"})
        import urllib.parse
        return C(BROWSER, text="https://so2.4399.com/search/search.php?k="
                 + urllib.parse.quote(name), extra={"op": "url"})
    m = re.match(r"^(?:我要|我想|帮我)?玩(.+)$", compact)
    if m and len(m.group(1)) <= 8:
        import urllib.parse
        return C(BROWSER, text="https://so2.4399.com/search/search.php?k="
                 + urllib.parse.quote(m.group(1)), extra={"op": "url"})
    # 浏览器
    m = re.match(r"^打开网址[:：]?(.+)$", text)
    if m:
        return C(BROWSER, text=m.group(1).strip(), extra={"op": "url"})
    if compact in ("新标签", "新建标签", "打开新标签", "新开一个标签",
                   "新建标签页", "打开新标签页", "新开标签页", "新标签页"):
        return C(BROWSER, extra={"op": "new_tab"})
    if compact in ("关闭标签", "关掉这个标签", "关闭当前标签",
                   "关闭标签页", "关掉标签页", "关闭当前标签页",
                   "关掉这个标签页"):
        return C(BROWSER, extra={"op": "close_tab"})
    if compact in ("后退", "页面后退", "返回上一页", "浏览器后退",
                   "返回", "回到上一页"):
        return C(BROWSER, extra={"op": "back"})
    if compact in ("前进", "页面前进", "浏览器前进"):
        return C(BROWSER, extra={"op": "forward"})
    if compact in ("刷新页面", "刷新一下页面", "重新加载页面"):
        return C(BROWSER, extra={"op": "reload"})
    if compact in ("收藏这个页面", "加入收藏", "收藏页面"):
        return C(BROWSER, extra={"op": "bookmark"})
    if compact in ("恢复关闭的标签", "恢复刚关闭的标签", "重新打开关闭的标签",
                   "恢复标签页"):
        return C(BROWSER, extra={"op": "restore_tab"})
    if compact in ("下一个标签", "切换到下一个标签", "下一个标签页"):
        return C(BROWSER, extra={"op": "next_tab"})
    if compact in ("上一个标签", "切换到上一个标签", "上一个标签页"):
        return C(BROWSER, extra={"op": "prev_tab"})
    if compact in ("地址栏", "打开地址栏", "选中地址栏", "输入网址"):
        return C(BROWSER, extra={"op": "address_bar"})
    if compact in ("复制当前网址", "复制网址", "复制链接地址"):
        return C(BROWSER, extra={"op": "copy_url"})
    if compact in ("恢复页面缩放", "页面实际大小", "缩放恢复默认"):
        return C(BROWSER, extra={"op": "zoom_reset"})
    # 查天气：面板/AI 示例里就这么写，必须能直接懂（开浏览器搜）
    m = re.match(r"^(?:查一下|查|看看|看一下)?(今天|明天|后天)?天气"
                 r"(?:怎么样|如何)?$", compact)
    if m:
        return C(BROWSER, text=(m.group(1) or "") + "天气",
                 extra={"op": "search"})
    # 用搜索引擎搜：百度搜索猫 / 用百度搜猫
    m = re.match(r"^(?:用)?(?:百度|谷歌|必应|搜狗)(?:搜索|搜)(.+)$", compact)
    if m:
        return C(BROWSER, text=m.group(1), extra={"op": "search"})
    m = re.match(r"^(?:在页面里找|页面查找|查找页面文字)(.+)$", compact)
    if m:
        return C(BROWSER, target=m.group(1), extra={"op": "find"})
    m = re.match(r"^(?:搜索|搜)(?:一下|一)?(?:张|个)?(.+?)(?:的)?"
                 r"(?:图片|照片|图)$", compact)
    if m:
        return C(IMAGE_SEARCH, text=m.group(1).strip("的 "))
    m = re.match(r"^搜索(.+)$", compact)
    if m and m.group(1) not in ("框",) and not m.group(1).startswith("文件"):
        return C(BROWSER, text=m.group(1), extra={"op": "search"})
    # 文件
    m = re.match(r"^打开(桌面|下载|文档|图片|音乐|视频|我的文档|用户)文件夹?$",
                 compact)
    if m:
        return C(FILE_OP, target=m.group(1), extra={"op": "open_folder"})
    m = re.match(r"^(?:找文件|搜索文件|查找文件)(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1), extra={"op": "find_file"})
    m = re.match(r"^打开文件(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1), extra={"op": "open_file"})
    # 文件管理：复制/移动到常用文件夹、重命名、删到回收站（覆盖/删除要确认）
    _folder = r"(桌面|下载|文档|图片|音乐|视频)"
    m = re.match(r"^(?:把)?(?:文件)?(.+?)(复制|拷贝)到" + _folder + r"(?:文件夹)?$",
                 compact)
    if m:
        return C(FILE_OP, target=m.group(1),
                 extra={"op": "copy_file", "dest_folder": m.group(3)})
    m = re.match(r"^(?:复制|拷贝)文件(.+?)到" + _folder + r"(?:文件夹)?$",
                 compact)
    if m:
        return C(FILE_OP, target=m.group(1),
                 extra={"op": "copy_file", "dest_folder": m.group(2)})
    m = re.match(r"^(?:把)?(?:文件)?(.+?)(移动|挪)到" + _folder + r"(?:文件夹)?$",
                 compact)
    if m:
        return C(FILE_OP, target=m.group(1),
                 extra={"op": "move_file", "dest_folder": m.group(3)})
    m = re.match(r"^移动文件(.+?)到" + _folder + r"(?:文件夹)?$", compact)
    if m:
        return C(FILE_OP, target=m.group(1),
                 extra={"op": "move_file", "dest_folder": m.group(2)})
    m = re.match(r"^(?:把)?(?:文件)?(.+?)重命名为(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1),
                 extra={"op": "rename_file", "new_name": m.group(2)})
    m = re.match(r"^重命名文件(.+?)为(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1),
                 extra={"op": "rename_file", "new_name": m.group(2)})
    m = re.match(r"^(?:删除|删掉)文件(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1), extra={"op": "delete_file"})
    # 压缩 / 解压（zip 本地处理；覆盖先确认，解压防路径穿越）
    m = re.match(r"^(?:把)?(?:文件)?(.+?)压缩(?:成zip|成压缩包)?$", compact)
    if m and not compact.startswith("压缩文件"):
        return C(FILE_OP, target=m.group(1), extra={"op": "compress_file"})
    m = re.match(r"^压缩文件(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1), extra={"op": "compress_file"})
    m = re.match(r"^(?:把)?(?:文件)?(.+?)解压(?:出来)?$", compact)
    if m and not compact.startswith("解压文件"):
        return C(FILE_OP, target=m.group(1), extra={"op": "extract_file"})
    m = re.match(r"^解压文件(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1), extra={"op": "extract_file"})
    # 新建文件夹：在桌面新建文件夹周报 / 新建文件夹周报（默认桌面）
    m = re.match(r"^在(桌面|下载|文档|图片|音乐|视频)(?:里)?新建文件夹(.+)$",
                 compact)
    if m:
        return C(FILE_OP, target=m.group(2),
                 extra={"op": "new_folder", "dest_folder": m.group(1)})
    m = re.match(r"^新建文件夹(.+)$", compact)
    if m:
        return C(FILE_OP, target=m.group(1),
                 extra={"op": "new_folder", "dest_folder": "桌面"})
    # 图片 / 截图
    if compact in ("关闭图片", "收起图片", "去掉图片"):
        return C(IMAGE_CLOSE)
    if compact in ("粘贴图片", "把图片粘贴进来", "插入图片"):
        return C(IMAGE_PASTE)
    if compact in ("截图钉住", "钉住截图", "把截图钉住", "截图贴图"):
        return C(SCREENSHOT_PIN)
    if compact in ("保存标注截图", "保存标记截图", "把标注保存下来"):
        return C(SAVE_ANNOTATED)
    if compact in ("截图保存", "截个图", "保存截图", "截图", "截屏",
                   "截个屏", "屏幕截图"):
        return C(SCREENSHOT)
    # 上网找图片：找一张猫的图片 / 给我看奶蛙的图片 / 图片：猫 / 下一张
    if compact in ("下一张", "换一张", "下一张图片", "换个图片"):
        return C(IMAGE_NEXT, extra={"op": "next"})
    if compact in ("上一张", "上一张图片"):
        return C(IMAGE_NEXT, extra={"op": "prev"})
    m = re.match(r"^(?:图片|照片)[:：](.+)$", text)
    if m:
        return C(IMAGE_SEARCH, text=m.group(1).strip())
    m = re.match(r"^(?:我想看|我要看|给我看|看|找|搜|搜索|查找|放|显示)"
                 r"(?:一下|一)?(?:张|个)?(.+?)(?:的)?(?:图片|照片|图)"
                 r"(?:给我看|看看)?$", compact)
    if m and m.group(1).strip("的 "):
        return C(IMAGE_SEARCH, text=m.group(1).strip("的 "))
    m = re.match(r"^(.+?)的(?:图片|照片|图)$", compact)
    if m and len(m.group(1)) <= 30:
        return C(IMAGE_SEARCH, text=m.group(1).strip())
    m = re.match(r"^(?:放图片|钉图片|把图片放上来|显示图片)(.*)$", text)
    if m:
        return C(IMAGE_PIN, text=m.group(1).strip(" ：:"))
    # 读屏 / 提取 / 总结
    if compact in ("提取文字", "复制屏幕文字", "把屏幕文字复制下来",
                   "提取屏幕文字", "复制这些文字"):
        return C(EXTRACT_TEXT)
    if compact in ("总结屏幕文字", "总结一下屏幕", "概括屏幕内容"):
        return C(SUMMARIZE)
    if compact in ("朗读", "读一下", "读一下屏幕", "朗读屏幕",
                   "朗读选中文字", "读给我听"):
        return C(READ_ALOUD)
    # 找全部 / 计数 / 标记全部
    m = re.match(r"^(?:数一下|数数)?有几个(.+)$", compact)
    if m:
        return C(FIND_ALL, target=_strip_target(m.group(1)),
                 extra={"count": True})
    m = re.match(r"^(?:标记全部|圈出所有|框出所有|标记所有)(.+)$", compact)
    if m:
        return C(MARK, target=_strip_target(m.group(1)), extra={"all": True})
    m = re.match(r"^(?:找全部|查找全部|找出所有)(.+)$", compact)
    if m:
        return C(FIND_ALL, target=_strip_target(m.group(1)))
    # 教学 / 标记单个
    m = re.match(r"^(?:教我(?:怎么)?点|教学模式点?|教我)(.+)$", compact)
    if m:
        return C(TEACH, target=_strip_target(m.group(1)))
    # 指定形状/标签标记：用箭头标记保存 / 画圈标记确定 / 标记保存标签第一步
    m = re.match(r"^(?:用)?(箭头|圆圈|画圈|方框|画框)标记(.+)$", compact)
    if m:
        shape = {"箭头": "arrow", "圆圈": "circle", "画圈": "circle",
                 "方框": "rect", "画框": "rect"}[m.group(1)]
        target, position = extract_position(_strip_target(m.group(2)))
        return C(MARK, target=_strip_target(target), position=position,
                 extra={"shape": shape})
    m = re.match(r"^(?:标记|圈出|框出|标出)(.+)$", compact)
    if m:
        body = m.group(1)
        label = ""
        lm = re.match(r"^(.+?)(?:标签|写上|标注为)(.+)$", body)
        if lm:
            body, label = lm.group(1), lm.group(2)
        target, position = extract_position(_strip_target(body))
        extra = {"label": label} if label else {}
        if compact.startswith("圈出"):
            extra["shape"] = "circle"
        return C(MARK, target=_strip_target(target), position=position,
                 extra=extra)
    # 拖拽
    m = re.match(r"^(?:把|将)(.+?)拖到(.+)$", compact)
    if m:
        return C(DRAG, target=_strip_target(m.group(1)),
                 extra={"dest": _strip_target(m.group(2))})
    m = re.match(r"^拖拽(.+?)到(.+)$", compact)
    if m:
        return C(DRAG, target=_strip_target(m.group(1)),
                 extra={"dest": _strip_target(m.group(2))})
    # 中键 / 长按 / 悬停
    m = re.match(r"^(?:用)?中键(?:点击|点)?(.+)$", compact)
    if m:
        return C(MIDDLE_CLICK, target=_strip_target(m.group(1)))
    m = re.match(r"^长按(.+)$", compact)
    if m:
        return C(LONG_PRESS, target=_strip_target(m.group(1)))
    m = re.match(r"^(?:悬停在|把鼠标放到|鼠标悬停在?)(.+?)(?:上)?$", compact)
    if m:
        return C(HOVER, target=_strip_target(m.group(1)))
    # 缩放 / 横向滚动 / 等待
    if re.match(r"^(放大页面|放大一点|放大|页面放大)", compact):
        return C(ZOOM, direction=1, amount=_parse_amount(compact, 2))
    if re.match(r"^(缩小页面|缩小一点|缩小|页面缩小)", compact):
        return C(ZOOM, direction=-1, amount=_parse_amount(compact, 2))
    if re.search(r"(向左滚动|往左滚|向左滑)", compact):
        return C(HSCROLL, direction=-1, amount=_parse_amount(compact))
    if re.search(r"(向右滚动|往右滚|向右滑)", compact):
        return C(HSCROLL, direction=1, amount=_parse_amount(compact))
    m = re.fullmatch(r"(?:等|等待)([一二两三四五六七八九十\d]+)秒", compact)
    if m:
        token = m.group(1)
        secs = int(token) if token.isdigit() else _CN_NUM.get(token, 1)
        return C(WAIT, amount=max(1, min(30, secs)))
    return None
