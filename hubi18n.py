"""中英双语文字。

原则：程序只看中文那份做判断，英文只用来显示。所以两种语言下的判断必然一样。
- 代码里写中文原文：t("已登记 {}", name)。英文放在 lang/en.json，键就是中文原文。
- t() 的结果是中文字符串，同时带着英文（.en）。拼接、截取会丢掉英文，这时显示中文，不会显示错话。
- 面板后台调用 hub 时用双份输出（HUB_LANG=both），读回来仍是“中文 + .en”。
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

_CATALOG = None
# both 只给面板直接起的这一个进程用；马上从环境里拿掉，免得传给它拉起的 tmux、会话和投递器
_LANG = "both" if os.environ.get("HUB_LANG") == "both" else None
if _LANG:
    del os.environ["HUB_LANG"]
# 双份输出的记号：私用区字符，正常文字里不会有；外来文字里的先去掉，免得冒充
_A, _B, _C = "\ue0a1", "\ue0a2", "\ue0a3"
_MARKS = re.compile(f"[{_A}{_B}{_C}]")


class Text(str):
    """中文字符串，另带英文 .en。"""
    en = ""

    def __new__(cls, zh, en=""):
        s = super().__new__(cls, zh)
        s.en = en or str(zh)
        return s

    # 常用的拼接、修剪、替换、按行拆、截前段保住英文；其余操作得到普通中文
    def __add__(self, other):
        return Text(str(self) + str(other), self.en + english(other)) if isinstance(other, str) else NotImplemented

    def __radd__(self, other):
        return Text(str(other) + str(self), english(other) + self.en) if isinstance(other, str) else NotImplemented

    def strip(self, *a):
        return Text(str(self).strip(*a), self.en.strip(*a))

    def rstrip(self, *a):
        return Text(str(self).rstrip(*a), self.en.rstrip(*a))

    def replace(self, old, new, *n):  # 两份都替换：抹掉密钥这类替换不能漏掉英文那份
        return Text(str(self).replace(old, new, *n), self.en.replace(english(old), english(new), *n))

    def splitlines(self, *a):
        zh, en = str(self).splitlines(*a), self.en.splitlines(*a)
        return [Text(z, e) for z, e in zip(zh, en)] if len(zh) == len(en) else zh

    def __getitem__(self, k):
        zh = str(self)[k]
        if isinstance(k, slice) and k.step is None and not k.start and (k.stop is None or k.stop > 0):
            return Text(zh, self.en if len(zh) == len(self) else self.en[:k.stop * 2])
        return zh

    def format(self, *a, **kw):
        return Text(str(self).format(*a, **kw), self.en.format(*(english(x) if isinstance(x, str) else x for x in a), **kw))

    def __str__(self):  # 去掉英文，只剩中文
        return str.__str__(self)


def english(s):
    return getattr(s, "en", None) or str(s)


def _catalog_path(code="en"):
    return Path(__file__).resolve().parent / "lang" / f"{code}.json"


LANG_LABELS = {
    "zh": "中文 (Chinese)",
    "en": "English",
    "ja": "日本語",
    "ko": "한국어",
    "de": "Deutsch",
    "fr": "Français",
    "es": "Español",
}
_CATALOGS = {}


def available_langs():
    """扫描 lang/*.json 动态发现可用语言，始终保留 zh。"""
    found = {"zh"}
    lang_dir = Path(__file__).resolve().parent / "lang"
    try:
        for p in lang_dir.glob("*.json"):
            code = p.stem.lower()
            if re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", code):
                found.add(code)
    except OSError:
        pass
    ordered = [c for c in ("zh", "en", "ja", "ko", "de", "fr", "es") if c in found]
    ordered.extend(sorted(found - set(ordered)))
    return ordered


def lang_choices():
    return [{"code": c, "label": LANG_LABELS.get(c, c)} for c in available_langs()]


def catalog(code="en"):
    global _CATALOG
    code = (code or "en").lower()
    if code == "zh":
        return {}
    if code == "en" and _CATALOG is not None:
        return _CATALOG
    if code in _CATALOGS:
        return _CATALOGS[code]
    try:
        data = json.loads(_catalog_path(code).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}  # 对照表坏了就回退英文/中文，不能连命令都用不了
    _CATALOGS[code] = data
    if code == "en":
        _CATALOG = data
    return data


# 只有标点的句子不进对照表，直接换成英文标点
_PUNCT = str.maketrans({"，": ", ", "、": ", ", "；": "; ", "：": ": ", "。": ". ", "（": " (", "）": ")", "！": "! ",
                        "？": "? ", "【": "[", "】": "]", "「": '"', "」": '"', "“": '"', "”": '"', "　": " "})
HAN = re.compile("[\u4e00-\u9fff]")


def _english_of(zh):
    return catalog().get(zh) or (zh if HAN.search(zh) else zh.translate(_PUNCT))


# 数据文件里存的固定值（任务状态、系统发件人、大总管标题）：数据永远是中文，显示英文时才换
STORED = ("待办", "已分配", "进行中", "受阻", "待验收", "完成", "我", "终端", "看门狗", "系统", "投递器", "大总管", "统一调度所有项目")


def _arg(a):
    if isinstance(a, Text):
        return a.en
    return catalog().get(a, a) if isinstance(a, str) and a in STORED else a


def t(zh, *args):
    """zh 是写死的中文原文，变量用 {} 占位。变量不参与翻译，除非它自己就是 t() 的结果。"""
    if not args:
        return Text(zh, _english_of(zh))
    try:
        en = _english_of(zh).format(*(_arg(a) for a in args))
    except (IndexError, KeyError, ValueError):
        en = ""  # 对照表写错了：显示中文，不能让命令出错
    return Text(zh.format(*args), en)


def known(s):
    """数据文件（providers.json 等）里的固定说明：有英文就带上。"""
    return Text(s, catalog().get(s) or s)


def join(sep, parts):
    parts = list(parts)
    return Text(sep.join(parts), _english_of(sep).join(english(p) for p in parts))


def pairs(obj, which="both"):
    """给 JSON 用：both 时每个双语值旁边多一项 键_en；en 时直接换成英文。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out[k] = pairs(v, which)
            if which == "both" and isinstance(v, Text) and v.en != str(v):
                out[f"{k}_en"] = v.en
        return out
    if isinstance(obj, (list, tuple)):
        return [pairs(x, which) for x in obj]
    if isinstance(obj, Text):
        return obj.en if which == "en" else str(obj)
    return obj


def unpairs(obj):
    """pairs() 的反向：把 键 和 键_en 合回一句。"""
    if isinstance(obj, dict):
        return {k: Text(v, obj[f"{k}_en"]) if isinstance(v, str) and isinstance(obj.get(f"{k}_en"), str) else unpairs(v)
                for k, v in obj.items() if not (k.endswith("_en") and isinstance(obj.get(k[:-3]), str))}
    return [unpairs(x) for x in obj] if isinstance(obj, list) else obj


def dumps(obj, **kw):
    """打印给人或给面板的 JSON。"""
    return json.dumps(pairs(obj, lang()), ensure_ascii=False, **kw)


def loads(raw):
    return unpairs(json.loads(raw))


def say(*parts, **kw):
    """代替 print：按语言挑一份。"""
    print(*(show(p) if isinstance(p, str) else p for p in parts), **kw)




def _lang_from_locale(loc):
    s = str(loc or "").strip().lower()
    if not s:
        return None
    avail = set(available_langs())
    prefix = re.split(r"[-_.]", s)[0]
    if prefix in avail:
        return prefix
    return "zh" if prefix == "zh" else "en"


def system_lang():
    """系统语言在已安装语言包内就用对应语言，否则用英文。"""
    for k in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = os.environ.get(k) or ""
        if v and v.split(".")[0] not in ("C", "POSIX"):
            return _lang_from_locale(v) or "en"
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True,
                                 timeout=3).stdout
            m = re.search(r"[A-Za-z]{2,3}(?:-[A-Za-z]+)*", out)
            if m:
                return _lang_from_locale(m.group(0)) or "en"
        except (OSError, subprocess.SubprocessError):
            pass
    return "en"


def configured():
    """hub 启动时换成读 config.json 的 lang。"""
    return ""


def lang():
    """HUB_LANG > 设置 > 系统语言。both 是面板后台专用。"""
    global _LANG
    if _LANG is None:
        avail = set(available_langs())
        env = (os.environ.get("HUB_LANG") or "").strip().lower()
        if env != "both" and env not in avail:
            try:
                env = str(configured() or "").strip().lower()
            except Exception:  # 设置坏了也得能说话
                env = ""
        _LANG = env if (env == "both" or env in avail) else system_lang()
    return _LANG


def out_lang():
    """写给会话、任务备注和系统通知的语言（写下去就定了，不能是双份）：HUB_LANG > 设置 > 系统。"""
    avail = set(available_langs())
    env = next((v.strip().lower() for v in map(os.environ.get, ("HUB_LANG", "HUB_OUT_LANG")) if v and v.strip().lower() in avail), "")
    if not env:
        try:
            env = str(configured() or "").strip().lower()
        except Exception:
            env = ""
    return env if env in avail else system_lang()


def out(s):
    """定稿成一种语言的普通字符串。"""
    which = out_lang()
    return str(s) if which == "zh" else show(s, which)


# 贴进会话时的发件人。数据里永远是中文；英文名都带空格，会话名不许有空格，所以没有会话能冒充
SENDERS_EN = {"我": "the user", "看门狗": "the Watchdog", "系统": "the System", "投递器": "the Courier",
              "用户（终端）": "the user (terminal)", "来源未核实": "unverified source"}
RELAYED = "（代发）"
RELAYED_EN = " (relayed)"


def sender_en(sender):
    s, tail = str(sender or ""), ""
    if s.endswith(RELAYED):
        s, tail = s[:-len(RELAYED)], RELAYED_EN
    head, slash, base = s.rpartition("/")
    return head + slash + SENDERS_EN.get(base, base) + tail


def show(s, which=None):
    """按语言取要显示的那份；非 zh/en 语言先查对应 lang/*.json，缺 key 回退英文。"""
    which = (which or lang()).lower()
    if which == "both":
        en = getattr(s, "en", None)
        zh = _MARKS.sub("", str(s))
        return zh if en is None or en == str(s) else f"{_A}{zh}{_B}{_MARKS.sub('', en)}{_C}"
    if which == "zh":
        return str(s)
    if which == "en":
        return english(s)
    cat = catalog(which)
    key = str(s)
    if key in cat and cat[key]:
        return cat[key]
    return english(s)


def unpack(raw):
    """读回双份输出。记号不成对就原样去掉记号，当普通中文。"""
    pat = re.compile(f"{_A}([^{_A}{_B}{_C}]*){_B}([^{_A}{_B}{_C}]*){_C}")
    return Text(_MARKS.sub("", pat.sub(r"\1", raw)), _MARKS.sub("", pat.sub(r"\2", raw)))
