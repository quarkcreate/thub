#!/usr/bin/env python3
"""C5-step5a 纯消息投递决策模块（仅标准库，无副作用）。

本模块不读写文件、不加锁、不启动子进程、不反向导入 hub/ui，也不在导入时绑定可变路径。
所有需要外部状态/身份的判断都由调用方注入，hub 中保留原函数签名的薄封装，保证零行为变更。
"""
from __future__ import annotations

import re

DEFAULT_CONFIRM_SEC = 30.0
DEFAULT_MAX_TRIES = 3

# 与 hub 原实现完全一致：直接斜杠命令 /name 或 /name args（不含换行/回车）
_SLASH_MESSAGE_RE = re.compile(r"/[A-Za-z][A-Za-z0-9:_.-]*(?:\s.*)?")


def decide(entry, status, now, found, confirm_sec=DEFAULT_CONFIRM_SEC,
           max_tries=DEFAULT_MAX_TRIES):
    """单条排队消息这一轮该做什么：send / delivered / failed / wait / skip。"""
    if entry.get("status") != "queued":
        return "skip"
    sent = entry.get("sent_ts")
    if not sent:
        # 从未发送过：绝不可能“已送达”，即使屏幕上恰好已有相同文本
        return "send" if status == "idle" else "wait"
    if found:
        return "delivered"
    if entry.get("input_pending") or entry.get("enter_stuck"):
        return "wait"  # 回车后仍留在输入框：不记送达，也不再粘一遍
    try:
        since = max(float(sent), float(entry.get("sending_recovered_at") or 0))
    except (TypeError, ValueError):
        since = float(sent or 0)
    if now - since < confirm_sec:
        return "wait"
    if entry.get("tries", 0) >= max_tries:
        return "failed"
    return "send" if status == "idle" else "wait"


def marker(entry):
    return "#" + entry["id"][:6]  # 送达确认用唯一短码，避免重复文本误判


def direct_slash_message(entry, is_user_message):
    """是否为本 panel 用户直接发出的单行斜杠命令；is_user_message 可为谓词或布尔值。"""
    verified = is_user_message(entry) if callable(is_user_message) else bool(is_user_message)
    if not verified:
        return False
    text = str(entry.get("text") or "")
    return ("\n" not in text and "\r" not in text
            and _SLASH_MESSAGE_RE.fullmatch(text) is not None)


def marker_outside_input(screen, entry, strip_ansi, find_input_region):
    """短码出现在输入框以外（已进会话记录）才算送出；还停在框里的不算。认不出输入框返回 None。"""
    plain = strip_ansi(screen).splitlines()
    area = find_input_region(plain)
    return None if area is None else marker(entry) in "\n".join(
        plain[:area[0]] + plain[area[1]:])
