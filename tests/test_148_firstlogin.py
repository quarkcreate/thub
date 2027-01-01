"""#148 首次登录卡点：界面输入框不被自动大写/纠错、登录文案与首次使用引导的源码/纯逻辑断言。"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "ui.html").read_text(encoding="utf-8")


def _tag(html, ident):
    m = re.search(r'<(?:input|textarea)\b[^>]*\bid="' + re.escape(ident) + r'"[^>]*>', html)
    return m.group(0) if m else ""


class N3InputsTest(unittest.TestCase):
    def test_identifier_and_path_inputs_disable_autocap_correct_spell(self):
        ids = ["loginCodeInput", "labelInput", "aName", "aBase", "aModel", "aCwd", "tDepends", "tOut", "tModel",
               "cOut", "cDepends", "wizName", "wizWorkdir", "wizModel", "cfgBackup", "cfgTmp", "cfgRules",
               "pName", "pWorkdir", "mModel", "keyVal", "autoRuleId", "cmdPaletteInput", "termSearchInput"]
        for ident in ids:
            tag = _tag(HTML, ident)
            self.assertTrue(tag, ident)
            self.assertIn('autocapitalize="off"', tag, ident)
            self.assertIn('autocorrect="off"', tag, ident)
            self.assertIn('spellcheck="false"', tag, ident)
        for dyn in ('<input data-qcmd type="text" readonly autocapitalize="off" autocorrect="off" spellcheck="false"',
                    '<input class="wb-tree-q" type="search" autocapitalize="off" autocorrect="off" spellcheck="false"',
                    '<input data-keyid="${esc(i.id)}" type="password" autocapitalize="off" autocorrect="off" spellcheck="false"'):
            self.assertIn(dyn, HTML)

    def test_prose_and_all_other_text_inputs_disable_autocap_correct_spell(self):
        for ident in ["hqInput", "input", "splitInput", "tTitle", "cText", "pGoal", "rvCommentText"]:
            tag = _tag(HTML, ident) if ident != "rvCommentText" else ""
            if ident == "rvCommentText":
                tag = HTML[HTML.index('id="rvCommentText"'):]
                tag = tag[:tag.index(">") + 1]
            self.assertTrue(tag, ident)
            self.assertIn('autocapitalize="off"', tag, ident)
            self.assertIn('autocorrect="off"', tag, ident)
            self.assertIn('spellcheck="false"', tag, ident)

    def test_login_code_enter_submits(self):
        tag = _tag(HTML, "loginCodeInput")
        self.assertIn("onkeydown=", tag)
        self.assertIn("event.key==='Enter'", tag)
        self.assertIn("submitLoginCode()", tag)


class N4LoginWordingTest(unittest.TestCase):
    def test_claude_hint_replaces_terminal_login_and_translations_synced(self):
        self.assertIn('tr("已登录 Claude 账号，可以直接用")', HTML)
        self.assertIn('tr("点“接入模型”登录")', HTML)
        self.assertIn("QMAP.claude", HTML)
        # 未登录时给可点的登录入口，按钮名与引导文案一致
        self.assertIn('id="mConnectBtn"', HTML)
        self.assertIn('onclick="openQuick()">接入模型</button>', HTML)
        self.assertNotIn("claudeOff", HTML)
        self.assertGreaterEqual(HTML.count('const cq = p.id === "claude" && typeof QMAP !== "undefined" && QMAP ? QMAP.claude : null;'), 2)
        self.assertGreaterEqual(HTML.count('const cState = !cq ? "" : ((cq.logged_in || cq.available) ? "in" : "out");'), 2)
        self.assertIn('if (mc) mc.style.display = (p.id === "claude" && cState === "out") ? "" : "none";', HTML)
        self.assertIn('cState === "in" ? tr("已登录 Claude 账号，可以直接用") : cState === "out" ? tr("点“接入模型”登录") : ""', HTML)
        oa = HTML[HTML.index("async function openAgent()"):HTML.index("function curProvider()")]
        self.assertNotIn("await refreshQuickMap();", oa)
        self.assertIn("QMAP = {}; QREC = \"\";", oa)
        self.assertIn('const mcb = $("mConnectBtn"); if (mcb) mcb.style.display = "none";', oa)
        self.assertLess(oa.index("await loadProviders();"), oa.index("fillProvider();"))
        self.assertLess(oa.index("fillProvider();"), oa.index("refreshAgentQuick(epoch);"))
        hint = HTML[HTML.index("function updateAgentClaudeHint("):HTML.index("// 快速接入关闭后")]
        self.assertIn('$("mConnectBtn")', hint)
        self.assertIn('$("mhint")', hint)
        self.assertNotIn("aProvider", hint)
        self.assertNotIn("aModelSel", hint)
        self.assertNotIn("modelSelectFillEls", hint)
        rq = HTML[HTML.index("async function refreshAgentQuick("):HTML.index("function usableProviders()")]
        self.assertIn("mySeq !== quickMapSeq", rq)
        self.assertIn("epoch !== agentDialogEpoch", rq)
        self.assertIn('!($("dAgent") && $("dAgent").open)', rq)
        self.assertIn("applyQuickMap(qr);", rq)
        self.assertIn("updateAgentClaudeHint();", rq)
        self.assertNotIn("fillProvider", rq)
        self.assertNotIn("连接模型", HTML)
        for fn in ("en", "ja", "ko", "de", "fr", "es"):
            data = json.loads((ROOT / "lang" / f"{fn}.json").read_text(encoding="utf-8"))
            self.assertTrue(data.get("已登录 Claude 账号，可以直接用"), fn)
            self.assertEqual(data.get("点“接入模型”登录"), {
                "en": "Click “Connect a model” to sign in",
                "ja": "「モデルを接続」を押してログインしてください",
                "ko": "“모델 연결”을 눌러 로그인하세요",
                "de": "Klicke auf „Modell verbinden“, um dich anzumelden",
                "fr": "Cliquez sur « Connecter un modèle » pour vous connecter",
                "es": "Haz clic en «Conectar un modelo» para iniciar sesión",
            }[fn], fn)
            self.assertEqual(data.get("接入模型"), {
                "en": "Connect a model", "ja": "モデルを接続", "ko": "모델 연결",
                "de": "Modell verbinden", "fr": "Connecter un modèle", "es": "Conectar un modelo",
            }[fn], fn)
            self.assertNotIn("点“连接模型”登录", data, fn)
        self.assertNotIn("先在终端运行一次 claude 登录", HTML)


class N1OnboardPanelTest(unittest.TestCase):
    def test_guided_screens_and_queue_wording_sources(self):
        for fn in ("onboardKindOfState", "onboardScreenEntry", "onboardContinue", "onboardBannerRender", "onboardGuideHtml"):
            self.assertIn("function " + fn, HTML)
        self.assertIn('data-kind="${esc(kind)}" onclick="onboardContinue(this)"', HTML)
        self.assertIn('act: "onboard_continue", project, name, kind', HTML)
        self.assertIn('tr("Claude Code 第一次使用，还差几步")', HTML)
        self.assertIn('tr("用默认主题继续")', HTML)
        self.assertIn('tr("我看过了，继续")', HTML)
        self.assertIn('tr("{} 条消息已排队，设置完成后会自动发出", a.undelivered.count)', HTML)
        self.assertIn("onboardKindOf(CUR_PROJECT, a, false)", HTML)
        self.assertIn("onboardActive(CUR_PROJECT, a.name, a, false)", HTML)
        self.assertIn("onboardActive(hqProj, boss.name || hqBossName(), boss, true)", HTML)
        # 不得自动信任/改 ~/.claude.json
        self.assertNotIn(".claude.json", HTML)
        keys = ["Claude Code 第一次使用，还差几步", "现在停在主题选择：选一个文字样式就能继续。点下面按钮会用默认主题。",
                "用默认主题继续", "现在停在安全说明。请看完下面的说明，再点“我看过了，继续”。", "我看过了，继续",
                "这一步已经变了，请刷新后再试", "设置完成后会自动发出", "{} 条消息已排队，设置完成后会自动发出"]
        for fn in ("en", "ja", "ko", "de", "fr", "es"):
            data = json.loads((ROOT / "lang" / f"{fn}.json").read_text(encoding="utf-8"))
            for k in keys:
                self.assertTrue(data.get(k), f"{fn}: {k}")


class K1K2K3ReworkTest(unittest.TestCase):
    def test_k1_banner_pending_rendering_is_content_stable(self):
        self.assertIn("function setStable(el, html)", HTML)
        helper = HTML[HTML.index("function setStable(el, html)"):HTML.index("function onboardKindOfState")]
        self.assertIn("_stableSig", helper)
        self.assertIn("el.firstChild", helper)
        ob = HTML[HTML.index("function onboardBannerRender("):HTML.index("async function onboardContinue(")]
        self.assertIn("setStable(b,", ob)
        dh = HTML[HTML.index("function drawHead()"):HTML.index("async function toggleQuotaClock()")]
        self.assertNotIn("b.innerHTML =", dh)
        self.assertIn("setStable(b,", dh)
        hq = HTML[HTML.index("function renderHqBanner()"):HTML.index("async function askKey(")]
        self.assertNotIn("b.innerHTML =", hq)
        self.assertIn("setStable(b,", hq)
        rp = HTML[HTML.index("function renderPending(items)"):HTML.index("let pendingPick = null;")]
        self.assertIn("setStable(box,", rp)
        self.assertNotIn("box.innerHTML = items", rp)
        # 允许/信任确认条和待确认卡片都走稳定渲染，按下和松开之间刷新不会换掉按钮
        self.assertIn('data-act="approve"', dh)
        self.assertIn("actNamed(this)", dh)

    def test_k2_undelivered_tab_short_and_full_sentence_in_guide(self):
        um = HTML[HTML.index("function undeliveredMark(a)"):HTML.index("function agentSub(a)")]
        self.assertIn('tr("{} 条未送达", u.count)', um)
        self.assertNotIn('tr("设置完成后会自动发出")', um)
        guide = HTML[HTML.index("function onboardGuideHtml("):HTML.index("function onboardBannerRender(")]
        self.assertIn('tr("{} 条消息已排队，设置完成后会自动发出", a.undelivered.count)', guide)
        for fn in ("en", "ja", "ko", "de", "fr", "es"):
            data = json.loads((ROOT / "lang" / f"{fn}.json").read_text(encoding="utf-8"))
            self.assertTrue(data.get("{} 条未送达"), fn)
            self.assertTrue(data.get("{} 条消息已排队，设置完成后会自动发出"), fn)

    def test_k3_security_display_extracts_current_screen_and_does_not_fold(self):
        disp = HTML[HTML.index("function onboardDisplayText("):HTML.index("function onboardActive(")]
        self.assertIn("lines.findLastIndex(l => /^\\s*Security notes:?\\s*$/.test(l))", disp)
        self.assertIn("Security notes:?", disp)
        self.assertIn("replace(/^[ \\t]+/, \"\")", disp)
        guide = HTML[HTML.index("function onboardGuideHtml("):HTML.index("function onboardBannerRender(")]
        self.assertIn('class="askbox onboardask" data-no-fold="1" style="max-height:36vh"', guide)
        obs = HTML[HTML.index("function shorten() {"):HTML.index("new MutationObserver(shorten)")]
        self.assertIn('if (pre.dataset.noFold === "1") continue;', obs)


class G1G2G5ReworkTest(unittest.TestCase):
    """#414 返工 G1/G2/G5 的源码约束（真实行为由 accept_148_firstlogin.js 浏览器测试覆盖）。"""

    @staticmethod
    def _fn(name):
        m = re.search(r'(?:async )?function ' + re.escape(name) + r'\b[\s\S]*?\n}', HTML)
        return m.group(0) if m else ""

    def test_g1_display_full_screen_and_no_frontend_screen_compare(self):
        disp = self._fn("onboardDisplayText")
        self.assertTrue(disp)
        self.assertIn("Security notes:?", disp)
        self.assertIn('lines.slice(start).join("\\n")', disp)
        self.assertNotIn("ask_text", disp)
        trim = self._fn("onboardTrim")
        self.assertIn('while (a.length && !a[0].trim()) a.shift()', trim)
        self.assertIn('while (a.length && !a[a.length - 1].trim()) a.pop()', trim)
        cont = self._fn("onboardContinue")
        self.assertTrue(cont)
        self.assertNotIn("/api/screen", cont)
        self.assertNotIn("ask_text", cont)
        self.assertIn("/api/state?project=", cont)
        self.assertIn('act: "onboard_continue", project, name, kind', cont)

    def test_g2_hide_immediately_and_guard_double_click(self):
        self.assertIn("const ONBOARD_SCREENS = {}, ONBOARD_DONE = {}, ONBOARD_BUSY = {}", HTML)
        self.assertIn("const ONBOARD_HIDE_MS = 6000;", HTML)
        cont = self._fn("onboardContinue")
        self.assertIn("if (ONBOARD_BUSY[key]) return;", cont)
        self.assertIn("ONBOARD_BUSY[key] = kind; btn.disabled = true;", cont)
        self.assertIn("ONBOARD_DONE[key] = {kind, at: Date.now()};", cont)
        self.assertIn('b.style.display = "none"; setStable(b, "")', cont)
        self.assertLess(cont.index("ONBOARD_DONE[key] = {kind, at: Date.now()};"), cont.index("await refresh()"))
        self.assertIn("}, ONBOARD_HIDE_MS);", cont)
        active = self._fn("onboardActive")
        self.assertIn("done.kind !== kind || Date.now() - done.at >= ONBOARD_HIDE_MS", active)
        self.assertIn('return ONBOARD_DONE[key] ? "" : kind;', active)

    def test_g5_onboard_banner_has_no_allow_deny_actions(self):
        guide = self._fn("onboardGuideHtml")
        self.assertTrue(guide)
        for word in ("允许", "拒绝", "askrawallow", "data-act"):
            self.assertNotIn(word, guide)
        # 项目页引导分支必须排在 st=ask 确认框之前，避免同时出现允许/拒绝
        draw = self._fn("drawHead")
        self.assertIn('onboardBannerRender(b, false, CUR_PROJECT', draw)
        self.assertLess(draw.index("onboardBannerRender(b, false, CUR_PROJECT"), draw.index('else if (a.st === "ask")'))
        hq = self._fn("renderHqBanner")
        self.assertLess(hq.index("onboardBannerRender(b, true"), hq.index("const a = hqAskState();"))



if __name__ == "__main__":
    unittest.main()
