"""v2.5.1 终端复制修复：共用 ptyCopyText、copy 事件拦截、紧凑选字模式开关。"""
import json
import subprocess
import unittest
from pathlib import Path

import util

ROOT = util.ROOT
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


class TermCopyTest(unittest.TestCase):
    def test_copy_helper_success_fallback_failure_and_focus(self):
        block = HTML[HTML.index("async function ptyCopyText(sel, term)"):HTML.index("function ptyCopySelectionEvent")]
        js = r"""
const toasts = [];
const tr = s => String(s);
function toast(m) { toasts.push(String(m)); }
const nav = {clipboard: null};
Object.defineProperty(globalThis, "navigator", {value: nav, configurable: true, writable: true});
let execCalls = [], execResult = true, appended = [], removed = [], created = 0, selected = 0, ta = null;
const body = {
  appendChild(el) { appended.push(el); el.parentNode = body; },
  removeChild(el) { removed.push(el); el.parentNode = null; }
};
globalThis.document = {
  body,
  documentElement: body,
  createElement(tag) {
    created++;
    ta = {tag, value: "", style: {}, attrs: {}, parentNode: null,
      setAttribute(k, v) { this.attrs[k] = String(v); },
      focus() {}, select() { selected++; }};
    return ta;
  },
  execCommand(cmd) { execCalls.push(cmd); return execResult; }
};
function reset() { toasts.length = 0; execCalls = []; appended = []; removed = []; created = 0; selected = 0; ta = null; }
let focusCount = 0;
const term = {focus() { focusCount++; }};
""" + block + r"""
const writeCalls = [];
async function run() {
  const out = {};
  // 1) clipboard 成功：不走 fallback，成功 toast，恢复焦点
  reset(); focusCount = 0; writeCalls.length = 0;
  nav.clipboard = {writeText(s) { writeCalls.push(s); return Promise.resolve(); }};
  out.resolve = {ret: await ptyCopyText("hello", term), writeCalls: writeCalls.slice(),
    execCalls: execCalls.slice(), toasts: toasts.slice(), focus: focusCount, created, removed: removed.length};
  // 2) clipboard reject -> 离屏 textarea + execCommand 回退成功
  reset(); focusCount = 0; writeCalls.length = 0; execResult = true;
  nav.clipboard = {writeText(s) { writeCalls.push(s); return Promise.reject(new Error("denied")); }};
  out.rejectFallback = {ret: await ptyCopyText("fallback text", term), writeCalls: writeCalls.slice(),
    execCalls: execCalls.slice(), toasts: toasts.slice(), focus: focusCount,
    created, appended: appended.length, removed: removed.length,
    value: ta && ta.value, readonly: ta && ta.attrs.readonly, position: ta && ta.style.position,
    left: ta && ta.style.left, selected};
  // 3) clipboard 不可用 -> 回退成功
  reset(); focusCount = 0; writeCalls.length = 0; execResult = true;
  nav.clipboard = null;
  out.noApi = {ret: await ptyCopyText("no api", term), execCalls: execCalls.slice(),
    toasts: toasts.slice(), focus: focusCount, removed: removed.length};
  // 4) 两路都失败 -> 仅失败 toast，仍恢复焦点
  reset(); focusCount = 0; writeCalls.length = 0; execResult = false;
  nav.clipboard = {writeText(s) { writeCalls.push(s); return Promise.reject(new Error("denied")); }};
  out.bothFail = {ret: await ptyCopyText("fail", term), writeCalls: writeCalls.slice(),
    execCalls: execCalls.slice(), toasts: toasts.slice(), focus: focusCount, removed: removed.length};
  // 5) 同步抛错也回退
  reset(); focusCount = 0; execResult = true;
  nav.clipboard = {writeText() { throw new Error("sync"); }};
  out.syncThrow = {ret: await ptyCopyText("sync", term), execCalls: execCalls.slice(),
    toasts: toasts.slice(), focus: focusCount};
  // 6) 空选区直接返回
  reset(); focusCount = 0;
  nav.clipboard = {writeText() { writeCalls.push("bad"); return Promise.resolve(); }};
  out.empty = {ret: await ptyCopyText("", term), toasts: toasts.slice(), focus: focusCount};
  console.log(JSON.stringify(out));
}
run().catch(e => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["resolve"], {"ret": True, "writeCalls": ["hello"], "execCalls": [], "toasts": ["已复制"],
                                        "focus": 1, "created": 0, "removed": 0})
        rf = o["rejectFallback"]
        self.assertTrue(rf["ret"])
        self.assertEqual(rf["writeCalls"], ["fallback text"])
        self.assertEqual(rf["execCalls"], ["copy"])
        self.assertEqual(rf["toasts"], ["已复制"])
        self.assertEqual(rf["focus"], 1)
        self.assertEqual((rf["created"], rf["appended"], rf["removed"]), (1, 1, 1))
        self.assertEqual(rf["value"], "fallback text")
        self.assertEqual(rf["readonly"], "")
        self.assertEqual((rf["position"], rf["left"], rf["selected"]), ("fixed", "-9999px", 1))
        self.assertEqual(o["noApi"], {"ret": True, "execCalls": ["copy"], "toasts": ["已复制"], "focus": 1, "removed": 1})
        self.assertEqual(o["bothFail"], {"ret": False, "writeCalls": ["fail"], "execCalls": ["copy"],
                                         "toasts": ["复制失败，请手动选择"], "focus": 1, "removed": 1})
        self.assertEqual(o["syncThrow"], {"ret": True, "execCalls": ["copy"], "toasts": ["已复制"], "focus": 1})
        self.assertEqual(o["empty"], {"ret": False, "toasts": [], "focus": 0})
        # 两个 keydown 入口都复用共享实现，不再各自复制一份
        main_kd = HTML[HTML.index("function ptyHostKeydown(e, home)"):HTML.index("function ptyInitHosts()")]
        split_kd = HTML[HTML.index("function sptyHostKeydown(e)"):HTML.index("function sptyHostPaste(e)")]
        self.assertIn("ptyCopyText(sel, ptyTerm);", main_kd)
        self.assertIn("ptyCopyText(sel, sptyTerm);", split_kd)
        self.assertNotIn("navigator.clipboard", main_kd)
        self.assertNotIn("navigator.clipboard", split_kd)

    def test_copy_event_interception_main_and_split_hosts(self):
        # copy 事件拦截行为：有选区时写 clipboardData + preventDefault，无选区不拦截
        block = HTML[HTML.index("function ptyCopySelectionEvent(e, term)"):HTML.index("let ptySelectMode = false;")]
        js = r"""
let ptyTerm = {sel: "main-selection", getSelection() { return this.sel; }};
function tr(s) { return s; }
""" + block + r"""
const out = {};
function ev() {
  const data = {};
  return {data, prevented: false,
    clipboardData: {setData(t, v) { data[t] = v; }},
    preventDefault() { this.prevented = true; }};
}
const e1 = ev();
out.main = {ret: ptyHostCopy(e1, false), data: e1.data, prevented: e1.prevented};
const e2 = ev();
ptyTerm.sel = "";
out.empty = {ret: ptyHostCopy(e2, false), data: e2.data, prevented: e2.prevented};
const e3 = ev();
const splitTerm = {getSelection() { return "split-selection"; }};
out.split = {ret: ptyCopySelectionEvent(e3, splitTerm), data: e3.data, prevented: e3.prevented};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(o["main"], {"ret": True, "data": {"text/plain": "main-selection"}, "prevented": True})
        self.assertEqual(o["empty"], {"ret": False, "data": {}, "prevented": False})
        self.assertEqual(o["split"], {"ret": True, "data": {"text/plain": "split-selection"}, "prevented": True})
        # 主终端双宿主与 splitTermHost 均绑定 copy 拦截；split 清理时一并移除
        init_hosts = HTML[HTML.index("function ptyInitHosts()"):HTML.index("function showNoToken()")]
        self.assertIn("[false, true].forEach(home =>", init_hosts)
        self.assertIn('host.addEventListener("copy", e => ptyHostCopy(e, home), true);', init_hosts)
        self.assertIn('host.addEventListener("mousedown", e => ptyApplySelectMode(e), true);', init_hosts)
        spty_create = HTML[HTML.index("function sptyCreateTerminal(seq, cols, rows)"):HTML.index("function sptyOnMessage(seq, data)")]
        self.assertIn('host.addEventListener("copy", onCopy, true);', spty_create)
        self.assertIn('host.addEventListener("mousedown", onMousedown, true);', spty_create)
        self.assertIn('{host, type: "copy", fn: onCopy}', spty_create)
        self.assertIn('{host, type: "mousedown", fn: onMousedown}', spty_create)
        self.assertIn('e.clipboardData.setData("text/plain", sel)', HTML)
        self.assertIn("e.preventDefault();", HTML[HTML.index("function ptyCopySelectionEvent"):HTML.index("function ptyHostCopy")])

    def test_select_mode_toggle_and_mouse_modifier_override(self):
        # 按钮存在且紧凑，沿用 #keys 现有 aria-pressed 高亮
        keys = HTML[HTML.index('<div id="keys">'):HTML.index('<div id="keys">') + 1400]
        self.assertIn('id="ptySelectModeBtn"', keys)
        self.assertIn('onclick="toggleTermSelectMode()"', keys)
        self.assertIn('aria-pressed="false"', keys)
        self.assertIn(">选字</button>", keys)
        self.assertIn("function toggleTermSelectMode(force)", HTML)
        self.assertIn("function ptyApplySelectMode(e)", HTML)
        block = HTML[HTML.index("let ptySelectMode = false;"):HTML.index("function ptyHostPaste(e, home)")]
        js = r"""
const attrs = {}, classes = new Set();
const btn = {setAttribute(k, v) { attrs[k] = String(v); },
  classList: {toggle(c, on) { if (on) classes.add(c); else classes.delete(c); }, contains(c) { return classes.has(c); }}};
function $(id) { return id === "ptySelectModeBtn" ? btn : null; }
let PLATFORM = "mac";
function platformIsMac(p) { return p === "mac"; }
const nav = {platform: "MacIntel", userAgent: ""};
Object.defineProperty(globalThis, "navigator", {value: nav, configurable: true, writable: true});
""" + block + r"""
const out = {};
function mkEv(type, button) { return {type, button, altKey: false, shiftKey: false}; }
// 默认关闭：不改写事件
out.defaultOff = ptyApplySelectMode(mkEv("mousedown", 0));
out.defaultState = ptySelectMode;
// 开启：Mac 普通左键 mousedown 强制 altKey（xterm macOptionClickForcesSelection 路径）
toggleTermSelectMode();
out.onState = ptySelectMode;
out.buttonOn = {pressed: attrs["aria-pressed"], on: classes.has("on")};
const macEv = mkEv("mousedown", 0);
out.macApply = ptyApplySelectMode(macEv);
out.macFlags = {altKey: macEv.altKey, shiftKey: macEv.shiftKey};
// 滚轮不受影响，历史滚动仍交给 tmux/xterm
const wheelEv = {type: "wheel", button: 0, deltaY: -120, altKey: false, shiftKey: false, prevented: false,
  preventDefault() { this.prevented = true; }};
out.wheel = {ret: ptyApplySelectMode(wheelEv), altKey: wheelEv.altKey, shiftKey: wheelEv.shiftKey, prevented: wheelEv.prevented};
// 右键不改写
const rightEv = mkEv("mousedown", 2);
out.right = {ret: ptyApplySelectMode(rightEv), altKey: rightEv.altKey, shiftKey: rightEv.shiftKey};
// 非 Mac 走 shiftKey 强制选择路径
nav.platform = "Linux x86_64"; nav.userAgent = "";
const linuxEv = mkEv("mousedown", 0);
out.linuxApply = ptyApplySelectMode(linuxEv);
out.linuxFlags = {altKey: linuxEv.altKey, shiftKey: linuxEv.shiftKey};
// 关闭后恢复不改写
toggleTermSelectMode(false);
out.offAgain = ptySelectMode;
const offEv = mkEv("mousedown", 0);
out.offApply = ptyApplySelectMode(offEv);
out.offFlags = {altKey: offEv.altKey, shiftKey: offEv.shiftKey};
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        o = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertFalse(o["defaultOff"])
        self.assertFalse(o["defaultState"])
        self.assertTrue(o["onState"])
        self.assertEqual(o["buttonOn"], {"pressed": "true", "on": True})
        self.assertTrue(o["macApply"])
        self.assertEqual(o["macFlags"], {"altKey": True, "shiftKey": False})
        self.assertEqual(o["wheel"], {"ret": False, "altKey": False, "shiftKey": False, "prevented": False})
        self.assertEqual(o["right"], {"ret": False, "altKey": False, "shiftKey": False})
        self.assertTrue(o["linuxApply"])
        self.assertEqual(o["linuxFlags"], {"altKey": False, "shiftKey": True})
        self.assertFalse(o["offAgain"])
        self.assertFalse(o["offApply"])
        self.assertEqual(o["offFlags"], {"altKey": False, "shiftKey": False})


if __name__ == "__main__":
    unittest.main()
