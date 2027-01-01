"""C5-step3+4 纯审批/页脚/抓屏辅助模块（仅标准库，无副作用）。

本模块不读写文件、不加锁、不启动子进程、不反向导入 hub/ui，也不在导入时绑定可变路径。
仅保留纯文本/正则/路径规范化与纯抓屏文本处理；真实发键、锁、subprocess、文件系统
存在性/符号链接解析均由 hub 的薄封装通过参数注入，保证零行为变更。
"""
from __future__ import annotations

import re

# ---------- ANSI / 抓屏纯文本 ----------

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SGR_RE = re.compile(r"\x1b\[([0-9;:]*)m")
_BOX_RULE_RE = re.compile(r"^\s*[─━╌╍═\-]{3,}\s*$")
_BOX_PROMPT_RE = re.compile(r"^\s*(?:❯|›|>)\s*(.*)$")
_UNRECOGNIZED_CMD_RE = re.compile(r"Unrecognized command", re.I)


def strip_ansi(s):
    return _ANSI_RE.sub("", str(s or ""))


def apply_sgr(style, seq):
    parts = seq.split(";") if seq else ["0"]
    vals = []
    for p in parts:
        try:
            vals.append(int(p) if p != "" else 0)
        except ValueError:
            vals.append(0)
    i = 0
    while i < len(vals):
        v = vals[i]
        if v == 0:
            style["dim"] = False
            style["fg"] = None
        elif v == 2:
            style["dim"] = True
        elif v == 22:
            style["dim"] = False
        elif v == 39:
            style["fg"] = None
        elif (30 <= v <= 37) or (90 <= v <= 97):
            style["fg"] = ("std", v)
        elif v == 38:
            if i + 2 < len(vals) and vals[i + 1] == 5:
                style["fg"] = ("256", vals[i + 2])
                i += 2
            elif i + 4 < len(vals) and vals[i + 1] == 2:
                style["fg"] = ("rgb", vals[i + 2], vals[i + 3], vals[i + 4])
                i += 4
        elif v == 48:  # 背景色跳过参数
            if i + 1 < len(vals):
                if vals[i + 1] == 5 and i + 2 < len(vals):
                    i += 2
                elif vals[i + 1] == 2 and i + 4 < len(vals):
                    i += 4
                else:
                    i += 1
        i += 1


def parse_ansi_lines(screen):
    """把带 ANSI 的屏幕解析为逐行 [(char, (dim, fg))]；颜色状态跨行延续。"""
    lines, cur = [], []
    style = {"dim": False, "fg": None}
    s = str(screen or "")
    i, n = 0, len(s)
    while i < n:
        if s[i] == "\x1b":
            m = _SGR_RE.match(s, i)
            if m:
                apply_sgr(style, m.group(1))
                i = m.end()
                continue
            m2 = _ANSI_RE.match(s, i)
            if m2:
                i = m2.end()
                continue
            i += 1
            continue
        if s[i] == "\n":
            lines.append(cur)
            cur = []
            i += 1
            continue
        if s[i] == "\r":
            i += 1
            continue
        cur.append((s[i], (style["dim"], style["fg"])))
        i += 1
    lines.append(cur)
    return lines


def style_is_gray_hint(style):
    """输入框字符是灰色/暗色提示（SGR 2、90、256 灰阶 232-250、相近偏暗 RGB）。"""
    dim, fg = style
    if dim:
        return True
    if not fg:
        return False  # 默认前景 = 正常文字
    kind = fg[0]
    if kind == "std":
        return fg[1] == 90
    if kind == "256":
        return 232 <= fg[1] <= 250
    if kind == "rgb":
        r, g, b = fg[1], fg[2], fg[3]
        mx, mn = max(r, g, b), min(r, g, b)
        return (mx - mn <= 24) and mx <= 200
    return False


def norm_box_text(s):
    """比对输入框文本时去掉全部空白和 ANSI（中文折行后不能因空格认不出）。"""
    return re.sub(r"\s+", "", strip_ansi(s))


def placeholder_line_count(c):
    m = re.search(r"\+\s*(\d+)\s*(?:lines?|行)", c, re.I)
    return int(m.group(1)) if m else None


def unrecognized_line(text):
    clean = strip_ansi(text or "")
    m = _UNRECOGNIZED_CMD_RE.search(clean)
    if not m:
        return ""
    line = clean[m.start():].splitlines()[0].strip()
    return line[:200] or "Unrecognized command"


_COMMAND_ERROR_LINE = re.compile(
    r"^\s{0,1}(?:[•●∷◦▪▸◆◇※·]\s*)?(?:Unrecognized\s+command|Unknown\s+command)\b", re.I)
_COMMAND_ERROR_ANY = re.compile(r"(?:Unrecognized\s+command|Unknown\s+command)\b", re.I)
_UNRECOGNIZED_CODE_HINT = re.compile(
    r"\bre\.(?:compile|I|IGNORECASE)\b|=\s*re\.|\bdef\s+\w+|\bimport\s+\w+|\bclass\s+\w+", re.I)


def command_error_line(text):
    clean = strip_ansi(text or "")
    m = _COMMAND_ERROR_ANY.search(clean)
    if not m:
        return ""
    return clean[m.start():].splitlines()[0].strip()[:200]


def command_error_near_input(text, message, find_input_region_fn=None):
    """只认斜杠命令在输入框上方新出现的命令行报错行。

    普通消息不做这项检查；斜杠命令只认输入框上方、开头允许一个项目符号、形如
    Unrecognized command / Unknown command、且含有本条命令名的行（源码、引用、工具输出不算）。
    """
    raw_msg = str(message or "").strip()
    if not raw_msg.startswith("/"):
        return ""
    cmd = raw_msg.split()[0]
    clean = strip_ansi(text or "")
    lines = clean.splitlines()
    if not cmd or not lines or find_input_region_fn is None:
        return ""
    try:
        region = find_input_region_fn(lines)
    except Exception:
        region = None
    if not region:
        return ""
    prompt_idx = region[0]
    if prompt_idx <= 0:
        return ""
    for i in range(prompt_idx - 1, -1, -1):
        line = lines[i]
        s = line.strip()
        if not s or is_box_rule_line(line):
            continue
        if not _COMMAND_ERROR_LINE.match(line):
            continue
        if len(line) - len(line.lstrip()) > 1:
            continue
        if _UNRECOGNIZED_CODE_HINT.search(s):
            continue
        prev = lines[i - 1] if i > 0 else ""
        if re.match(r"^\s*(?:[⏺⎿│┃]|```|~~~|>\s)", prev):
            continue
        if cmd.lower() not in s.lower():
            continue
        return command_error_line(s)
    return ""


def is_box_rule_line(line):
    s = (line or "").strip()
    if not s:
        return False
    if _BOX_RULE_RE.match(s):
        return True
    if re.match(r"^[─━╌╍═\-]{3,}.*[─━╌╍═\-]$", s):
        return len(re.findall(r"[─━╌╍═\-]", s)) >= 10
    return False


def is_bottom_status_line(line, after_prompt_ok=None):
    s = (line or "").strip()
    if not s:
        return True
    if is_box_rule_line(line):
        return True
    if after_prompt_ok is None:
        return False
    try:
        return bool(after_prompt_ok(line))
    except AttributeError:
        return False


def find_input_region(plain_lines, composer_span=None, after_prompt_ok=None):
    """只认屏幕最底部的活动输入框；返回 (prompt_idx, end_idx) 或 None。"""
    span = composer_span(plain_lines) if composer_span is not None else None
    if span:
        return span  # 正文多长、里面有没有横线都不影响
    n = len(plain_lines)
    # 1) 上下有横线框住的活动输入框（Claude / codex / ollama 真实界面）
    for i in range(n - 1, -1, -1):
        line = plain_lines[i]
        m = _BOX_PROMPT_RE.match(line)
        if not m or re.match(r"^\s*(?:❯|›|>)\s*\d+\.", line):
            continue
        k = i - 1
        while k >= 0 and not plain_lines[k].strip():
            k -= 1
        if k < 0 or not is_box_rule_line(plain_lines[k]):
            continue
        br = None
        for j in range(i + 1, min(n, i + 1 + 30)):
            if is_box_rule_line(plain_lines[j]):
                br = j
                break
        if br is None:
            continue
        after = [l for l in plain_lines[br + 1:] if l.strip()]
        if len(after) > 12:
            continue
        return i, br
    # 2) 无框线兜底：只认 ❯/› 且必须在底部状态行附近；> 开头历史引用一律不算
    for i in range(n - 1, -1, -1):
        line = plain_lines[i]
        m = _BOX_PROMPT_RE.match(line)
        if not m or re.match(r"^\s*(?:❯|›|>)\s*\d+\.", line):
            continue
        if line.lstrip().startswith(">"):
            continue
        j = i + 1
        while j < n:
            nxt = plain_lines[j]
            if is_box_rule_line(nxt) or _BOX_PROMPT_RE.match(nxt):
                break
            try:
                if after_prompt_ok is None:
                    raise AttributeError
                stop = after_prompt_ok(nxt)
            except AttributeError:
                stop = not nxt.strip()
            if stop:
                break
            j += 1
        if not all((not l.strip()) or is_bottom_status_line(l, after_prompt_ok)
                   for l in plain_lines[j:]):
            continue
        if len([l for l in plain_lines[i:] if l.strip()]) > 12:
            continue
        return i, j
    return None


def screen_input_details(screen, find_input_region_fn):
    """提取输入框：文本 + 每个字符的 (dim, fg) 样式；提示符本身不包含在 chars 中。"""
    parsed = parse_ansi_lines(screen)
    plain_lines = ["".join(ch for ch, _st in line) for line in parsed]
    region = find_input_region_fn(plain_lines)
    if not region:
        return None
    i, end = region
    line = plain_lines[i]
    m = _BOX_PROMPT_RE.match(line)
    if not m:
        return None
    parts = [m.group(1).strip()]
    start = m.start(1) if m.start(1) >= 0 else len(parsed[i])
    chars = list(parsed[i][start:])
    for j in range(i + 1, end):
        nxt = plain_lines[j]
        if nxt.strip():
            parts.append(nxt.strip())
            chars.extend(parsed[j])
    return {"text": " ".join(p for p in parts if p).strip(), "chars": chars}


def screen_input_text(screen, find_input_region_fn):
    """提取当前输入框文本（含换行折叠占位符；忽略编号选项框；自动去掉 ANSI）。"""
    d = screen_input_details(screen, find_input_region_fn)
    return None if d is None else d["text"]


def screen_input_visible_chars(screen, find_input_region_fn):
    d = screen_input_details(screen, find_input_region_fn)
    if d is None:
        return None
    return [(ch, st) for ch, st in d["chars"] if not ch.isspace()]


def screen_input_is_empty(screen, find_input_region_fn):
    vis = screen_input_visible_chars(screen, find_input_region_fn)
    if vis is None:
        return False
    return not vis or all(style_is_gray_hint(st) for _ch, st in vis)


def screen_input_has_content(screen, find_input_region_fn):
    vis = screen_input_visible_chars(screen, find_input_region_fn)
    if vis is None:
        return False
    return bool(vis) and not all(style_is_gray_hint(st) for _ch, st in vis)


def screen_has_blocking_dialog(screen, has_active_dialog, question_dialog, unread_dialog,
                               has_session_input, has_active_prompt_hint):
    if not screen:
        return False
    plain = strip_ansi(screen)
    if (has_active_dialog(plain) or question_dialog(plain) or unread_dialog(plain)):
        return True
    if has_session_input(plain):
        return False
    return bool(has_active_prompt_hint(plain))


def screen_ready_prompt(screen, screen_has_blocking_dialog_fn, has_busy_status,
                        screen_input_is_empty_fn, kind=None):
    if not screen or screen_has_blocking_dialog_fn(screen) or has_busy_status(strip_ansi(screen)):
        return False
    return screen_input_is_empty_fn(screen)


# ---------- 审批路径规范化 ----------

CRED_CMD = re.compile(
    r"\b(?:security|find-generic-password|dump-keychain|secret-tool|printenv)\b"
    r"|ANTHROPIC_(?:AUTH_TOKEN|API_KEY)|\.credentials\.json|\.ui_token"
    r"|(?:^|[/\s])env-[^/\s]+\.sh\b|\bkeychains?\b|\.local/share/keyrings(?:/|$)"
    r"|/\.ssh/|\bid_(?:rsa|ed25519|dsa)\b",
    re.I)

_LOCAL_URL = re.compile(
    r"(?i)https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/[^\s\"'`<>)]*)?")
_LOCAL_API = re.compile(
    r"(?i)(?:^|[=\s\"'(])(?:127\.0\.0\.1|localhost)(?::\d+)?\s*[\"']?/api/[^\s\"'`;,)]*")


def mask_local_urls(text):
    """把本机 URL/紧跟在 127.0.0.1|localhost 后的 /api 片段从路径判断里去掉。"""
    s = _LOCAL_URL.sub(" ", text or "")
    return _LOCAL_API.sub(" ", s)


def paths_in(text, prefixes=(), exists=None):
    """提取路径：支持引号包裹、已登记 cwd 前缀（含空格），最后兜底无空格绝对/家目录路径。

    exists 回调由调用方注入（用于判断含中文候选是否存在）；纯模块自身不碰文件系统。
    """
    s = mask_local_urls(text or "")
    out = []

    def add(p):
        p = (p or "").strip().rstrip(" .。，；;、")
        # 确认框里的中文说明（如“/命令替换需人工确认”）不是路径；不存在的含中文候选跳过
        if (any(ord(ch) > 127 for ch in p) and p.count("/") <= 1
                and not (exists(p) if callable(exists) else False)):
            return
        if p and "/" in p and p not in out:
            out.append(p)

    for q in re.findall(r"[\"'`]([^\"'`\n]{1,})[\"'`]", s):
        if q.startswith(("/", "~/", "./", "../")):
            add(q)
        else:
            # 引号里包着命令参数时，里面嵌着的绝对路径/家目录路径也不能漏看
            for p in re.findall(r"(?:~|/)[^\s'\"`，。；、)）]+", q):
                add(p)
        s = s.replace(q, " ")
    for pre in prefixes:
        if not pre:
            continue
        pre = str(pre).rstrip("/")
        i = s.find(pre)
        while i >= 0:
            rest = s[i:]
            # 有扩展名时截到扩展名，避免把路径后面的一句中文也吞进来
            fm = re.match(r"^(.+?\.[A-Za-z0-9]{1,10})(?=\s|$|[，。；、)）\"'<>])", rest)
            if fm:
                cand = fm.group(1)
            else:
                m = re.search(r"[\n，。；;、)）\"'<>]", rest)
                cand = rest[:m.start()] if m else rest
            cand = cand.strip().rstrip(" .。")
            if not cand:
                break
            add(cand)
            s = s.replace(cand, " ")  # 已按前缀提取，别让兜底正则再拆碎
            i = s.find(pre)
    for p in re.findall(r"(?:~|/)[^\s'\"`，。；、)）]+", s):
        add(p)
    return out


# ---------- 确认框页脚 ----------

_ASK_FOOTER_PIECES = (
    r"↑/↓(?:\s+to)?\s+navigate",
    r"←/→(?:\s+to)?\s*switch",
    r"tab(?:\s+to)?\s+amend",
    r"ctrl\+g\s+edit/expand(?:\s+command)?",
    r"ctrl\+g\s+to\s+edit\s+in\s+Vim",
    r"ctrl\+r\s+review",
    r"esc(?:\s+to)?\s+cancel",
    r"alt\+\[\s+agents",
    r"⚑\s*\d+\s+needs\s+you",
    r"\d+\s+needs\s+you",
    r"needs\s+you",
    r"ctrl\+x\s+r\s+to\s+report\s+unwanted\s+prompt",
    r"press\s+enter\s+to\s+confirm(?:\s+or\s+esc\s+to\s+cancel)?",
    r"enter\s+to\s+(?:confirm|select|submit)",
    r"space\s+to\s+toggle",
    r"auto",
    r"Gemini\s+Helium",
    r"(?:low|medium|high)",
)
_ASK_FOOTER_LINE = re.compile(
    r"^[ \t]*(?:" + "|".join(_ASK_FOOTER_PIECES) + r")"
    r"(?:(?:\s*·\s*|[ \t]+)(?:" + "|".join(_ASK_FOOTER_PIECES) + r"))*[ \t]*$",
    re.I,
)


def strip_ask_footer(text):
    """只从文本末尾向上剥离连续的纯 UI 页脚行；遇到第一条非页脚行立刻停止。
    仅用于路径提取，安全规则与返回原文仍用完整 text。"""
    lines = str(text or "").splitlines()
    while lines and _ASK_FOOTER_LINE.fullmatch(lines[-1]):
        lines.pop()
    return "\n".join(lines)


def under(p, prefix, resolve):
    """路径包含判断；符号链接解析由调用方注入 resolve 回调（原实现 Path.resolve）。"""
    try:
        pp = resolve(p)
        pf = resolve(prefix)
        return pp == pf or pf in pp.parents
    except OSError:
        return False
