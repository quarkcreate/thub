use std::env;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicU8, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tauri::{http, Manager, WebviewUrl, WebviewWindowBuilder};

const DEFAULT_PANEL_PORT: u16 = 8766;
const MIN_PANEL_PORT: u16 = 1024;
const MAX_PANEL_PORT: u16 = 65535;
const RETRY_SCHEME: &str = "tmuxhub-retry";
const RETRY_URL: &str = "tmuxhub-retry://localhost/";
const DEFAULT_WINDOW_WIDTH: f64 = 1360.0;
const DEFAULT_WINDOW_HEIGHT: f64 = 860.0;
const MIN_WINDOW_WIDTH: f64 = 900.0;
const MIN_WINDOW_HEIGHT: f64 = 600.0;

const RETRY_HTML: &str = r##"<!doctype html>
<html lang="{{LANG}}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; font: 15px/1.7 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif;
         display: flex; min-height: 100vh; align-items: center; justify-content: center; }
  main { max-width: 640px; width: 100%; padding: 32px; box-sizing: border-box; }
  h1 { font-size: 20px; margin: 0 0 12px; }
  code, pre { padding: 2px 6px; border-radius: 6px; background: rgba(127,127,127,.14); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  pre { padding: 10px 12px; overflow-x: auto; font-size: 13px; white-space: pre-wrap; word-break: break-word; }
  .row { display: flex; gap: 10px; margin-top: 14px; flex-wrap: wrap; }
  button { padding: 8px 18px; font-size: 14px; border-radius: 8px; border: 1px solid rgba(127,127,127,.35); background: transparent; cursor: pointer; }
  button.primary { background: #1d63e0; color: #fff; border-color: #1d63e0; }
  .muted { opacity: .75; font-size: 13px; margin-top: 10px; }
  .spinner { width: 18px; height: 18px; margin-right: 8px; display: inline-block; vertical-align: -3px;
             border: 2px solid rgba(127,127,127,.35); border-top-color: #1d63e0; border-radius: 50%; animation: spin .9s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
<main>
  <h1>{{TITLE}}</h1>
  <p>{{DESC}}</p>
  {{EXTRA}}
  <div class="row">{{BUTTONS}}</div>
  <p id="status" class="muted">{{NOTE}}</p>
</main>
<script>
(function () {
  function fragToken() {
    var m = /^#token=([A-Za-z0-9]+)$/.exec(window.location.hash || "");
    return m ? "#token=" + m[1] : "";
  }
  var copyBtn = document.getElementById("copy");
  if (copyBtn) copyBtn.addEventListener("click", function () {
    var el = document.getElementById("cmd");
    var txt = el ? (el.textContent || "") : "";
    var st = document.getElementById("status");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(function () {
        if (st) st.textContent = document.documentElement.lang === "en" ? "Copied. Then click Retry." : "已复制命令。完成后点“重试连接”。";
      }).catch(function () { if (st) st.textContent = document.documentElement.lang === "en" ? "Select the command above and copy it manually." : "请手动选中上方命令复制。"; });
    } else if (st) {
      st.textContent = document.documentElement.lang === "en" ? "Select the command above and copy it manually." : "请手动选中上方命令复制。";
    }
  });
  var retryBtn = document.getElementById("retry");
  if (retryBtn) retryBtn.addEventListener("click", function () {
    window.location.href = "tmuxhub-retry://localhost/retry" + fragToken();
  });
  var upgradeBtn = document.getElementById("upgrade");
  if (upgradeBtn) upgradeBtn.addEventListener("click", function () {
    window.location.href = "tmuxhub-retry://localhost/upgrade" + fragToken();
  });
  var keepBtn = document.getElementById("keep");
  if (keepBtn) keepBtn.addEventListener("click", function () {
    window.location.href = "tmuxhub-retry://localhost/keep" + fragToken();
  });
})();
</script>
</body>
</html>
"##;

fn html_escape(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;").replace('"', "&quot;")
}

fn locale_prefers_english(value: &str) -> Option<bool> {
    let v = value.trim().to_ascii_lowercase();
    if v.is_empty() || v == "c" || v.starts_with("c.") || v == "posix" || v.starts_with("posix.") {
        return None;
    }
    Some(!v.starts_with("zh"))
}

fn system_prefers_english() -> bool {
    for key in ["LC_ALL", "LC_MESSAGES", "LANG"] {
        if let Ok(v) = env::var(key) {
            if let Some(en) = locale_prefers_english(&v) {
                return en;
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(out) = Command::new("/usr/bin/defaults")
            .args(["read", "-g", "AppleLanguages"])
            .output()
        {
            if let Some(en) = apple_languages_prefer_english(&String::from_utf8_lossy(&out.stdout)) {
                return en;
            }
        }
    }
    false
}

/// 取 AppleLanguages 列表里的第一项（系统首选语言）判断，不能因为列表里还列了中文就判成中文。
fn apple_languages_prefer_english(output: &str) -> Option<bool> {
    for part in output.split(|c| c == ',' || c == '\n') {
        let tok = part.trim_matches(|c: char| c.is_whitespace() || matches!(c, '(' | ')' | '"' | ','));
        if tok.is_empty() || !tok.chars().next().map(|c| c.is_ascii_alphabetic()).unwrap_or(false) {
            continue;
        }
        if let Some(en) = locale_prefers_english(tok) {
            return Some(en);
        }
    }
    None
}

/// Redact likely secrets from install log tails before putting them in the local failure page.
/// 带引号的值（包括引号里的空格）只替换引号内内容；未加引号的值一直脱敏到行尾，避免带空格的值漏出。
fn redact_value_after(line: &str, marker: &str) -> String {
    let mut s = line.to_string();
    let mut search = 0usize;
    while let Some(rel) = s[search..].find(marker) {
        let start = search + rel + marker.len();
        if start >= s.len() {
            break;
        }
        let len = s.len();
        let first = s.as_bytes()[start];
        if first == b'"' || first == b'\'' {
            let quote = first;
            let mut close = start + 1;
            while close < len && s.as_bytes()[close] != quote {
                close += 1;
            }
            if close > start + 1 && &s[start + 1..close] != "***" {
                s.replace_range(start + 1..close, "***");
                search = start + 4;
            } else {
                search = close + 1;
            }
            if close >= len {
                break;
            }
            if search >= s.len() {
                break;
            }
            continue;
        }
        s.replace_range(start..s.len(), "***");
        break;
    }
    s
}

fn redact_log_text(text: &str) -> String {
    let mut lines: Vec<String> = Vec::new();
    for raw in text.lines() {
        let mut line = raw.replace('\r', "");
        for marker in [
            "ANTHROPIC_AUTH_TOKEN=", "ANTHROPIC_API_KEY=", "AUTH_TOKEN=", "API_KEY=",
            "api_key=", "SECRET=", "secret=", "PASSWORD=", "password=", "TOKEN=", "token=",
            "#token=", "Bearer ", "Authorization: ",
        ] {
            line = redact_value_after(&line, marker);
        }
        lines.push(line.trim_end().to_string());
    }
    if lines.len() > 12 {
        lines = lines[lines.len() - 12..].to_vec();
    }
    let joined = lines.join("\n");
    let count = joined.chars().count();
    if count > 2000 {
        joined.chars().skip(count - 2000).collect()
    } else {
        joined
    }
}

#[derive(Clone)]
enum BootPhase {
    Preparing,
    Working { step: String },
    Upgrade { current: String, available: String, blocked: Option<String> },
    Failed { detail: String, log_tail: String },
    Ready { target: PanelTarget },
}

fn boot_page_html(phase: &BootPhase, en: bool) -> String {
    let lang = if en { "en" } else { "zh-CN" };
    let (title, desc, extra, buttons, note): (String, String, String, String, String) = match phase {
        BootPhase::Preparing => {
            if en {
                ("Preparing THub".into(), "Checking the local panel…".into(),
                 String::new(), String::new(),
                 "Preparing THub. macOS may ask whether “python3” or “zsh” can run in the background; that is THub’s local panel and background services — please allow it.".into())
            } else {
                ("正在准备 THub".into(), "正在检查本机面板…".into(),
                 String::new(), String::new(),
                 "正在准备 THub。macOS 可能提示“python3”或“zsh”可在后台运行：那是 THub 的本机面板和后台服务，请选择允许。".into())
            }
        }
        BootPhase::Working { step } => {
            let desc = html_escape(step);
            if en {
                ("Preparing THub".into(), desc, String::new(), String::new(),
                 "macOS may ask whether “python3” or “zsh” can run in the background; that is THub’s local panel and background services — please allow it.".into())
            } else {
                ("正在准备 THub".into(), desc, String::new(), String::new(),
                 "macOS 可能提示“python3”或“zsh”可在后台运行：那是 THub 的本机面板和后台服务，请选择允许。".into())
            }
        }
        BootPhase::Upgrade { current, available, blocked } => {
            let desc = if en {
                format!("New version available: {} → {}. Running sessions are not affected.", current, available)
            } else {
                format!("发现新版本 {} → {}。正在运行的会话不受影响。", current, available)
            };
            let mut buttons = String::new();
            if blocked.is_none() {
                buttons.push_str("<button id=\"upgrade\" type=\"button\" class=\"primary\">");
                buttons.push_str(if en { "Upgrade and open" } else { "升级并打开" });
                buttons.push_str("</button>");
            }
            buttons.push_str("<button id=\"keep\" type=\"button\">");
            buttons.push_str(if en { "Use old version for now" } else { "这次先用旧版" });
            buttons.push_str("</button>");
            let note = match blocked {
                Some(reason) => html_escape(reason),
                None => if en {
                    "Upgrading replaces only program files; projects, settings, sessions and keys are kept.".into()
                } else {
                    "升级只替换程序文件，项目、设置、会话和密钥都会保留。".into()
                },
            };
            (if en { "Update available".into() } else { "发现新版本".into() }, desc, String::new(),
             buttons, note)
        }
        BootPhase::Failed { detail, log_tail } => {
            let log_html = if log_tail.trim().is_empty() {
                String::new()
            } else if en {
                format!("<h2 style=\"font-size:14px;margin:16px 0 6px\">End of install log</h2><pre id=\"log\">{}</pre>",
                        html_escape(log_tail))
            } else {
                format!("<h2 style=\"font-size:14px;margin:16px 0 6px\">安装日志末尾</h2><pre id=\"log\">{}</pre>",
                        html_escape(log_tail))
            };
            if en {
                ("THub could not finish starting".into(), html_escape(detail),
                 log_html,
                 "<button id=\"retry\" type=\"button\" class=\"primary\">Retry</button>".into(),
                 "Click Retry to initialize again. No terminal command is required.".into())
            } else {
                ("THub 初始化失败".into(), html_escape(detail),
                 log_html,
                 "<button id=\"retry\" type=\"button\" class=\"primary\">重试连接</button>".into(),
                 "点“重试连接”会重新初始化，不需要在终端运行命令。".into())
            }
        }
        BootPhase::Ready { target } => {
            let desc = format!("<code>http://127.0.0.1:{}/</code>", target.port);
            if en {
                ("Opening THub".into(), desc, String::new(), String::new(), "Opening the local panel…".into())
            } else {
                ("正在打开 THub".into(), desc, String::new(), String::new(), "正在打开本机面板…".into())
            }
        }
    };
    RETRY_HTML
        .replace("{{LANG}}", lang)
        .replace("{{TITLE}}", &html_escape(&title))
        .replace("{{DESC}}", &desc)
        .replace("{{EXTRA}}", &extra)
        .replace("{{BUTTONS}}", &buttons)
        .replace("{{NOTE}}", &html_escape(&note))
}

#[allow(dead_code)]
fn retry_html_with_context(port: u16, _missing: &[&str], detail: Option<&str>) -> String {
    let en = system_prefers_english();
    let detail = detail
        .map(|d| d.to_string())
        .unwrap_or_else(|| if en {
            format!("The local panel http://127.0.0.1:{}/ is not responding.", port)
        } else {
            format!("本机面板 http://127.0.0.1:{}/ 当前没有响应。", port)
        });
    boot_page_html(&BootPhase::Failed { detail, log_tail: String::new() }, en)
}

#[allow(dead_code)]
fn retry_html(port: u16) -> String {
    let en = system_prefers_english();
    let detail = if en {
        format!("The local panel http://127.0.0.1:{}/ is not responding.", port)
    } else {
        format!("本机面板 http://127.0.0.1:{}/ 当前没有响应。", port)
    };
    boot_page_html(&BootPhase::Failed { detail, log_tail: String::new() }, en)
}

fn valid_panel_port(port: u16) -> bool {
    (MIN_PANEL_PORT..=MAX_PANEL_PORT).contains(&port)
}

fn parse_panel_port(text: &str) -> Option<u16> {
    let s = text.trim();
    if s.is_empty() || s.len() > 5 || !s.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let port: u16 = s.parse().ok()?;
    if valid_panel_port(port) { Some(port) } else { None }
}

#[cfg(unix)]
fn open_nofollow(path: &Path) -> std::io::Result<fs::File> {
    use std::os::unix::fs::OpenOptionsExt;
    let mut opts = fs::OpenOptions::new();
    opts.read(true);
    #[cfg(target_os = "macos")]
    const O_NOFOLLOW: i32 = 0x0100;
    #[cfg(all(unix, not(target_os = "macos")))]
    const O_NOFOLLOW: i32 = 0o400000;
    opts.custom_flags(O_NOFOLLOW);
    opts.open(path)
}

#[cfg(not(unix))]
fn open_nofollow(path: &Path) -> std::io::Result<fs::File> {
    let meta = fs::symlink_metadata(path)?;
    if !meta.file_type().is_file() {
        return Err(std::io::Error::new(std::io::ErrorKind::InvalidInput, "not a regular file"));
    }
    fs::File::open(path)
}

/// 限读普通文本文件：O_NOFOLLOW 防链接竞态，打开后按 fd 元数据与读取上限再校验。
fn read_bounded_text(path: &Path, limit: u64) -> Option<String> {
    let file = open_nofollow(path).ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file() {
        return None;
    }
    let mut buf = Vec::new();
    file.take(limit + 1).read_to_end(&mut buf).ok()?;
    if buf.len() as u64 > limit {
        return None;
    }
    String::from_utf8(buf).ok()
}

fn read_port_file(path: &Path) -> Option<u16> {
    read_bounded_text(path, 64).and_then(|s| parse_panel_port(&s))
}

fn root_looks_like_install(path: &Path) -> bool {
    is_install_dir(path)
        || fs::symlink_metadata(path.join(".ui_port")).map(|m| m.file_type().is_file()).unwrap_or(false)
        || fs::symlink_metadata(path.join(".ui_token")).map(|m| m.file_type().is_file()).unwrap_or(false)
}

/// 启动时一次选定唯一可信安装根，后续 .ui_port 与 .ui_token 只在同一根内配对读取。
fn select_install_root() -> Option<PathBuf> {
    for key in ["TMUXHUB_ROOT", "AGENTHUB_ROOT"] {
        if let Ok(v) = env::var(key) {
            let v = v.trim();
            if !v.is_empty() {
                return Some(PathBuf::from(v));
            }
        }
    }
    if let Ok(v) = env::var("HUB_HOME") {
        let v = v.trim();
        if !v.is_empty() {
            return Some(PathBuf::from(v));
        }
    }
    let home = env::var_os("HOME")
        .or_else(|| env::var_os("USERPROFILE"))
        .map(PathBuf::from)?;
    let new = home.join("tmuxhub");
    let old = home.join("agenthub");
    if root_looks_like_install(&new) {
        return Some(new);
    }
    if root_looks_like_install(&old) {
        return Some(old);
    }
    Some(new)
}

#[derive(Clone)]
struct PanelTarget {
    #[allow(dead_code)]
    root: Option<PathBuf>,
    port: u16,
    port_ok: bool,
    token: Option<String>,
}

impl PanelTarget {
    /// 只有同根 .ui_port 已确认有效时才附带 token；回退 8766 或跨根缺失时绝不带 token。
    fn token_for_origin(&self) -> Option<&str> {
        if self.port_ok { self.token.as_deref() } else { None }
    }
}

fn load_panel_target_from_root(root: Option<&Path>) -> PanelTarget {
    let port = root.and_then(|r| read_port_file(&r.join(".ui_port")));
    let port_ok = port.is_some();
    let port = port.unwrap_or(DEFAULT_PANEL_PORT);
    let token = if port_ok {
        root.and_then(|r| read_token_file(&r.join(".ui_token")))
    } else {
        None
    };
    PanelTarget { root: root.map(Path::to_path_buf), port, port_ok, token }
}

fn load_panel_target() -> PanelTarget {
    let root = select_install_root();
    load_panel_target_from_root(root.as_deref())
}

/// 本机面板只允许 http://127.0.0.1:<动态选中的合法端口>，不再放行 https 或 localhost。
fn is_allowed_panel_url(url: &tauri::Url, panel_port: u16) -> bool {
    let scheme_ok = url.scheme() == "http";
    let host_ok = url.host_str() == Some("127.0.0.1");
    let port_ok = valid_panel_port(panel_port) && url.port() == Some(panel_port);
    let no_userinfo = url.username().is_empty() && url.password().is_none();
    scheme_ok && host_ok && port_ok && no_userinfo
}

/// 仅放行本应用内置的“服务不可达”重试页（固定 scheme、host、根路径，无端口/查询参数）。
fn is_allowed_retry_url(url: &tauri::Url) -> bool {
    url.scheme() == RETRY_SCHEME
        && url.host_str() == Some("localhost")
        && url.port().is_none()
        && matches!(url.path(), "/" | "/retry" | "/upgrade" | "/keep")
        && url.query().is_none()
        && url.username().is_empty()
        && url.password().is_none()
}

fn allowed_navigation(url: &tauri::Url, panel_port: u16) -> bool {
    is_allowed_panel_url(url, panel_port) || is_allowed_retry_url(url)
}

fn valid_token(tok: &str) -> bool {
    !tok.is_empty()
        && tok.len() <= 128
        && tok.bytes().all(|b| b.is_ascii_alphanumeric())
}

/// 凭据只以 #token= fragment 附在固定面板源上（fragment 不进入 HTTP 请求或日志）。
fn panel_url_with_token(panel_port: u16, token: Option<&str>) -> tauri::Url {
    let port = if valid_panel_port(panel_port) { panel_port } else { DEFAULT_PANEL_PORT };
    let mut url = tauri::Url::parse(&format!("http://127.0.0.1:{}/", port)).expect("panel URL");
    if let Some(tok) = token {
        if valid_token(tok) && is_allowed_panel_url(&url, port) {
            url.set_fragment(Some(&format!("token={}", tok)));
        }
    }
    url
}

/// 服务不可达时加载内置重试页；token 仍只放在本地自定义协议的 fragment 里，由重试页带到固定面板源。
fn retry_url_with_token(token: Option<&str>) -> tauri::Url {
    let mut url = tauri::Url::parse(RETRY_URL).expect("static retry URL");
    if let Some(tok) = token {
        if valid_token(tok) && is_allowed_retry_url(&url) {
            url.set_fragment(Some(&format!("token={}", tok)));
        }
    }
    url
}

#[allow(dead_code)]
fn launch_url(panel_port: u16, reachable: bool, token: Option<&str>) -> WebviewUrl {
    if reachable {
        WebviewUrl::External(panel_url_with_token(panel_port, token))
    } else {
        WebviewUrl::CustomProtocol(retry_url_with_token(token))
    }
}

fn is_install_dir(path: &Path) -> bool {
    ["projects.json", "config.json", "agents.json"]
        .iter()
        .any(|m| path.join(m).is_file())
}

/// 只读取普通文件、拒绝符号链接/超长/非法字符；凭据绝不打印或进命令行参数。
fn read_token_file(path: &Path) -> Option<String> {
    let text = read_bounded_text(path, 4096)?;
    let tok = text.trim();
    if valid_token(tok) {
        Some(tok.to_string())
    } else {
        None
    }
}

/// 确认 127.0.0.1:<port> 上真的是 THub 面板（HTTP 200 且首页带 THub 标题），不是别的程序占着端口。
fn response_is_thub(data: &[u8]) -> bool {
    let text = String::from_utf8_lossy(data);
    let split = text.find("\r\n\r\n").map(|i| (&text[..i], &text[i + 4..]))
        .or_else(|| text.find("\n\n").map(|i| (&text[..i], &text[i + 2..])));
    let (head, body) = match split {
        Some(v) => v,
        None => return false,
    };
    let status = head.lines().next().unwrap_or("");
    if !status.starts_with("HTTP/") || !status.contains(" 200") {
        return false;
    }
    body.to_ascii_lowercase().contains("<title>thub</title>")
}

fn panel_reachable(panel_port: u16) -> bool {
    let port = if valid_panel_port(panel_port) { panel_port } else { DEFAULT_PANEL_PORT };
    let addr: Option<SocketAddr> = format!("127.0.0.1:{}", port).parse().ok();
    let addr = match addr {
        Some(a) => a,
        None => return false,
    };
    let mut stream = match TcpStream::connect_timeout(&addr, Duration::from_millis(300)) {
        Ok(s) => s,
        Err(_) => return false,
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(800)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(300)));
    let req = format!("GET / HTTP/1.0\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n", port);
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                buf.extend_from_slice(&chunk[..n]);
                if buf.len() >= 128 * 1024 {
                    break;
                }
            }
            Err(ref e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
    response_is_thub(&buf)
}

const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

fn sha256(data: &[u8]) -> [u8; 32] {
    let mut h: [u32; 8] = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                           0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut msg = data.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());
    for chunk in msg.chunks(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([chunk[i * 4], chunk[i * 4 + 1], chunk[i * 4 + 2], chunk[i * 4 + 3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let (mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh) =
            (h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7]);
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = hh.wrapping_add(s1).wrapping_add(ch).wrapping_add(SHA256_K[i]).wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g; g = f; f = e; e = d.wrapping_add(t1);
            d = c; c = b; b = a; a = t1.wrapping_add(t2);
        }
        h[0] = h[0].wrapping_add(a); h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c); h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e); h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g); h[7] = h[7].wrapping_add(hh);
    }
    let mut out = [0u8; 32];
    for (i, v) in h.iter().enumerate() {
        out[i * 4..i * 4 + 4].copy_from_slice(&v.to_be_bytes());
    }
    out
}

fn hmac_sha256(key: &[u8], msg: &[u8]) -> [u8; 32] {
    let mut k = [0u8; 64];
    if key.len() > 64 {
        k[..32].copy_from_slice(&sha256(key));
    } else {
        k[..key.len()].copy_from_slice(key);
    }
    let mut ipad = [0u8; 64];
    let mut opad = [0u8; 64];
    for i in 0..64 {
        ipad[i] = k[i] ^ 0x36;
        opad[i] = k[i] ^ 0x5c;
    }
    let mut inner = Vec::with_capacity(64 + msg.len());
    inner.extend_from_slice(&ipad);
    inner.extend_from_slice(msg);
    let ih = sha256(&inner);
    let mut outer = Vec::with_capacity(96);
    outer.extend_from_slice(&opad);
    outer.extend_from_slice(&ih);
    sha256(&outer)
}

fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push(HEX[(b >> 4) as usize] as char);
        s.push(HEX[(b & 0x0f) as usize] as char);
    }
    s
}

fn random_nonce_hex() -> String {
    let mut buf = [0u8; 16];
    if let Ok(mut f) = fs::File::open("/dev/urandom") {
        if f.read_exact(&mut buf).is_ok() {
            return hex_encode(&buf);
        }
    }
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    hex_encode(&sha256(format!("{}-{}", std::process::id(), nanos).as_bytes())[..16])
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum PanelIdentity {
    Verified,
    Legacy,
    Invalid,
    Down,
}

fn verify_handshake_body(status: u16, body: &str, nonce: &str, token: Option<&str>) -> PanelIdentity {
    if status == 0 {
        return PanelIdentity::Down;
    }
    if status == 403 || status == 404 || status == 405 {
        return PanelIdentity::Legacy;
    }
    if status != 200 {
        return PanelIdentity::Invalid;
    }
    let value: serde_json::Value = match serde_json::from_str(body) {
        Ok(v) => v,
        Err(_) => return PanelIdentity::Legacy,
    };
    let got = match value.get("hmac").and_then(|x| x.as_str()) {
        Some(s) if !s.is_empty() => s,
        _ => return PanelIdentity::Legacy,
    };
    let tok = match token {
        Some(t) if !t.is_empty() => t,
        _ => return PanelIdentity::Invalid,
    };
    let expected = hex_encode(&hmac_sha256(tok.as_bytes(), nonce.as_bytes()));
    let same = got.len() == expected.len()
        && got.bytes().zip(expected.bytes()).fold(0u8, |acc, (a, b)| acc | (a ^ b)) == 0;
    if same { PanelIdentity::Verified } else { PanelIdentity::Invalid }
}

fn handshake_version_from_body(body: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(body).ok()?;
    let v = value.get("version")?.as_str()?.trim();
    if v.is_empty() || v.len() > 32 || parse_version(v).is_none() {
        return None;
    }
    Some(v.to_string())
}

fn panel_identity_with_version(panel_port: u16, token: Option<&str>) -> (PanelIdentity, Option<String>) {
    let port = if valid_panel_port(panel_port) { panel_port } else { DEFAULT_PANEL_PORT };
    let addr: SocketAddr = match format!("127.0.0.1:{}", port).parse() {
        Ok(a) => a,
        Err(_) => return (PanelIdentity::Down, None),
    };
    let mut stream = match TcpStream::connect_timeout(&addr, Duration::from_millis(300)) {
        Ok(s) => s,
        Err(_) => return (PanelIdentity::Down, None),
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(800)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(300)));
    let nonce = random_nonce_hex();
    let req = format!("GET /api/handshake?nonce={} HTTP/1.0\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n",
                      nonce, port);
    if stream.write_all(req.as_bytes()).is_err() {
        return (PanelIdentity::Down, None);
    }
    let mut buf = Vec::new();
    let mut chunk = [0u8; 4096];
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                buf.extend_from_slice(&chunk[..n]);
                if buf.len() >= 64 * 1024 {
                    break;
                }
            }
            Err(ref e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
    let text = String::from_utf8_lossy(&buf);
    let (head, body) = match text.find("\r\n\r\n").map(|i| (&text[..i], &text[i + 4..]))
        .or_else(|| text.find("\n\n").map(|i| (&text[..i], &text[i + 2..]))) {
        Some(v) => v,
        None => return (PanelIdentity::Down, None),
    };
    let status = head.lines().next().and_then(|l| l.split_whitespace().nth(1))
        .and_then(|s| s.parse::<u16>().ok()).unwrap_or(0);
    let ident = verify_handshake_body(status, body, &nonce, token);
    let ver = if ident == PanelIdentity::Verified { handshake_version_from_body(body) } else { None };
    (ident, ver)
}

fn panel_identity(panel_port: u16, token: Option<&str>) -> PanelIdentity {
    panel_identity_with_version(panel_port, token).0
}

#[derive(Debug, Clone, PartialEq)]
enum PanelDownAction {
    Install,
    StartExisting { reason: String },
}

fn panel_down_action(bundled_version: Option<&str>, installed_version: Option<&str>,
                     root: Option<&Path>, en: bool) -> PanelDownAction {
    if let Some(root) = root {
        if let Some(reason) = upgrade_block_reason(root, en) {
            return PanelDownAction::StartExisting { reason };
        }
        if let (Some(bv), Some(iv)) = (bundled_version, installed_version) {
            if compare_versions(bv, iv) == std::cmp::Ordering::Less {
                return PanelDownAction::StartExisting {
                    reason: if en {
                        "The installed version is newer than this app. Please download the newer THub app.".into()
                    } else {
                        "已装的版本比这个 App 新，请下载新版 App。".into()
                    },
                };
            }
        }
    }
    PanelDownAction::Install
}

/// 只启动已有后台服务，不覆盖安装文件。
fn start_existing_services(_root: &Path) -> bool {
    #[cfg(target_os = "macos")]
    {
        let uid = Command::new("/usr/bin/id").arg("-u").stdin(Stdio::null()).output()
            .ok().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
        let home = env::var_os("HOME").map(PathBuf::from);
        let mut started = false;
        for label in ["local.tmuxhub-ui", "local.agenthub-ui",
                      "local.tmuxhub-deliverd", "local.agenthub-deliverd"] {
            let target = if uid.is_empty() { format!("gui/{}", label) } else { format!("gui/{}/{}", uid, label) };
            let kicked = Command::new("/bin/launchctl").args(["kickstart", "-k", &target])
                .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status()
                .map(|s| s.success()).unwrap_or(false);
            if kicked {
                started = true;
                continue;
            }
            if let Some(h) = home.as_ref() {
                let plist = h.join("Library").join("LaunchAgents").join(format!("{}.plist", label));
                if plist.is_file() {
                    let loaded = Command::new("/bin/launchctl").arg("load").arg(&plist)
                        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status()
                        .map(|s| s.success()).unwrap_or(false);
                    if loaded { started = true; }
                }
            }
        }
        started
    }
    #[cfg(not(target_os = "macos"))]
    {
        let mut started = false;
        for unit in ["tmuxhub-ui.service", "agenthub-ui.service", "tmuxhub-deliverd.service"] {
            if Command::new("systemctl").args(["--user", "restart", unit])
                .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status()
                .map(|s| s.success()).unwrap_or(false)
            {
                started = true;
            }
        }
        started
    }
}

fn command_is_root_ui(cmdline: &str, root: &Path) -> bool {
    // 按整行命令匹配完整的 <安装目录>/ui.py（含真实路径），支持路径带空格；其后只能是行尾或空白
    let mut candidates = vec![root.join("ui.py")];
    if let Ok(cr) = fs::canonicalize(root) {
        let c = cr.join("ui.py");
        if !candidates.contains(&c) {
            candidates.push(c);
        }
    }
    for cand in candidates {
        let needle = cand.to_string_lossy();
        if needle.is_empty() {
            continue;
        }
        let mut from = 0usize;
        while let Some(rel) = cmdline[from..].find(needle.as_ref()) {
            let pos = from + rel;
            let end = pos + needle.len();
            let before_ok = pos == 0
                || cmdline[..pos].chars().next_back()
                    .map(|c| c.is_whitespace() || c == '"' || c == '\'' || c == '=')
                    .unwrap_or(true);
            let after_ok = cmdline[end..].chars().next().map(|c| c.is_whitespace()).unwrap_or(true);
            if before_ok && after_ok {
                return true;
            }
            from = pos + 1;
        }
    }
    false
}

fn listener_pids(port: u16) -> Vec<u32> {
    let lsof = if Path::new("/usr/sbin/lsof").is_file() { "/usr/sbin/lsof" } else { "lsof" };
    let arg = format!("-iTCP:{}", port);
    let out = match Command::new(lsof)
        .args(["-nP", arg.as_str(), "-sTCP:LISTEN", "-Fp"])
        .stdin(Stdio::null()).output()
    {
        Ok(o) => o,
        Err(_) => return Vec::new(),
    };
    String::from_utf8_lossy(&out.stdout).lines()
        .filter_map(|l| l.strip_prefix('p').and_then(|s| s.trim().parse::<u32>().ok()))
        .collect()
}

fn listener_is_root_ui(port: u16, root: &Path) -> bool {
    for pid in listener_pids(port) {
        if let Ok(out) = Command::new("/bin/ps")
            .args(["-ww", "-p", &pid.to_string(), "-o", "command="])
            .stdin(Stdio::null()).output()
        {
            if command_is_root_ui(&String::from_utf8_lossy(&out.stdout), root) {
                return true;
            }
        }
    }
    false
}

/// 把窗口放进主屏可用区域（逻辑像素）：小屏不超出屏幕，太小的屏幕连最小尺寸也一起收窄。
#[derive(Debug, Clone, Copy, PartialEq)]
struct WindowFit {
    width: f64,
    height: f64,
    min_width: f64,
    min_height: f64,
    x: f64,
    y: f64,
}

fn fit_window_to_work_area(work_x: f64, work_y: f64, work_w: f64, work_h: f64,
                           pref_w: f64, pref_h: f64, min_w: f64, min_h: f64) -> WindowFit {
    let positive = |v: f64, fallback: f64| if v.is_finite() && v > 0.0 { v } else { fallback };
    let ww = positive(work_w, DEFAULT_WINDOW_WIDTH);
    let wh = positive(work_h, DEFAULT_WINDOW_HEIGHT);
    let pw = positive(pref_w, DEFAULT_WINDOW_WIDTH);
    let ph = positive(pref_h, DEFAULT_WINDOW_HEIGHT);
    let mw = positive(min_w, MIN_WINDOW_WIDTH).min(pw);
    let mh = positive(min_h, MIN_WINDOW_HEIGHT).min(ph);
    let min_width = mw.min(ww);
    let min_height = mh.min(wh);
    let width = pw.min(ww).max(min_width);
    let height = ph.min(wh).max(min_height);
    let wx = if work_x.is_finite() { work_x } else { 0.0 };
    let wy = if work_y.is_finite() { work_y } else { 0.0 };
    let x = (wx + (ww - width) / 2.0).clamp(wx, wx + ww - width);
    let y = (wy + (wh - height) / 2.0).clamp(wy, wy + wh - height);
    WindowFit { width, height, min_width, min_height, x, y }
}

fn panel_hint(panel_port: u16) {
    eprintln!(
        "[THub] 未检测到本机面板 http://127.0.0.1:{}/，窗口中会显示可重试提示；请重新打开 THub 或启动 `local.tmuxhub-ui` 后台服务。",
        panel_port
    );
    eprintln!(
        "[THub] macOS: launchctl print gui/$(id -u)/local.tmuxhub-ui；Linux: systemctl --user status tmuxhub-ui"
    );
}

fn bundled_bin_dir() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?;
    let contents = exe.parent()?.parent()?;
    let bin = contents.join("Resources").join("bin");
    if bin.is_dir() { Some(bin) } else { None }
}

fn expanded_path() -> String {
    let base = env::var("PATH").unwrap_or_default();
    let mut parts: Vec<String> = Vec::new();
    if !base.is_empty() {
        parts.push(base.clone());
    }
    for extra in ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"] {
        if !base.split(':').any(|p| p == extra) {
            parts.push(extra.to_string());
        }
    }
    if let Some(bb) = bundled_bin_dir() {
        parts.push(bb.to_string_lossy().to_string());
    }
    parts.join(":")
}

/// 查找内置在 THub.app/Contents/Resources/runtime 中的轻量运行时。
fn bundled_runtime_dir() -> Option<PathBuf> {
    let exe = env::current_exe().ok()?;
    let contents = exe.parent()?.parent()?;
    let rt = contents.join("Resources").join("runtime");
    if rt.join("install.sh").is_file() {
        Some(rt)
    } else {
        None
    }
}

struct BootShared {
    state: Mutex<BootPhase>,
    booting: AtomicBool,
    port: AtomicU16,
    choice: AtomicU8,
    english: bool,
}

impl BootShared {
    fn new(port: u16, english: bool) -> Arc<Self> {
        Arc::new(Self {
            state: Mutex::new(BootPhase::Preparing),
            booting: AtomicBool::new(false),
            port: AtomicU16::new(if valid_panel_port(port) { port } else { DEFAULT_PANEL_PORT }),
            choice: AtomicU8::new(0),
            english,
        })
    }

    fn set_phase(&self, phase: BootPhase) {
        let mut guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        *guard = phase;
    }

    fn snapshot(&self) -> (BootPhase, bool) {
        let guard = self.state.lock().unwrap_or_else(|e| e.into_inner());
        (guard.clone(), self.english)
    }
}

struct BootFailure {
    detail: String,
    log_tail: String,
}

enum BootOutcome {
    Ready(PanelTarget),
    Upgrade { current: String, available: String, blocked: Option<String> },
    Failed { detail: String, log_tail: String },
}

fn parse_version(s: &str) -> Option<Vec<u64>> {
    let v = s.trim().trim_start_matches('v');
    if v.is_empty() {
        return None;
    }
    let mut out = Vec::new();
    for part in v.split('.') {
        if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        out.push(part.parse::<u64>().ok()?);
    }
    Some(out)
}

/// 按数字比较版本号；无法解析时当作相同（不提示升级，绝不降级）。
fn compare_versions(a: &str, b: &str) -> std::cmp::Ordering {
    let (av, bv) = match (parse_version(a), parse_version(b)) {
        (Some(av), Some(bv)) => (av, bv),
        _ => return std::cmp::Ordering::Equal,
    };
    let n = av.len().max(bv.len());
    for i in 0..n {
        let x = av.get(i).copied().unwrap_or(0);
        let y = bv.get(i).copied().unwrap_or(0);
        if x != y {
            return x.cmp(&y);
        }
    }
    std::cmp::Ordering::Equal
}

fn read_version_at(root: &Path) -> Option<String> {
    let text = fs::read_to_string(root.join("VERSION")).ok()?;
    let v = text.trim();
    if v.is_empty() || v.len() > 32 || parse_version(v).is_none() {
        return None;
    }
    Some(v.to_string())
}

fn upgrade_block_reason(root: &Path, en: bool) -> Option<String> {
    if fs::symlink_metadata(root).map(|m| m.file_type().is_symlink()).unwrap_or(false) {
        return Some(if en {
            "The install directory is a symlink; THub will not overwrite it automatically. Update it manually.".into()
        } else {
            "安装目录是软链接，不会自动覆盖；请手动更新。".into()
        });
    }
    if root.join(".git").exists() {
        return Some(if en {
            "The install directory looks like a development checkout (.git); THub will not overwrite it automatically.".into()
        } else {
            "安装目录是开发仓库（含 .git），不会自动覆盖；请手动更新。".into()
        });
    }
    None
}

fn read_log_tail_text(path: &Path) -> String {
    let data = fs::read(path).unwrap_or_default();
    let take_from = data.len().saturating_sub(256 * 1024);
    let text = String::from_utf8_lossy(&data[take_from..]);
    redact_log_text(&text)
}

/// 安装日志只给当前用户读：创建时即 0600，不依赖 umask。
fn open_private_log(path: &Path) -> std::io::Result<fs::File> {
    let mut opts = OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    opts.open(path)
}

fn boot_step_messages(key: &str) -> (&'static str, &'static str) {
    match key {
        "stage" => ("正在准备 THub 程序文件…", "Preparing THub files…"),
        "runtime" => ("正在安装内置运行组件…", "Installing bundled runtime…"),
        "commit" => ("正在更新安装文件…", "Updating installed files…"),
        "init" => ("正在初始化项目和设置…", "Initializing projects and settings…"),
        "services" => ("正在启动后台服务…", "Starting background services…"),
        "done" => ("正在等待面板启动…", "Waiting for the panel to start…"),
        _ => ("正在准备 THub…", "Preparing THub…"),
    }
}

fn last_install_step(path: &Path) -> Option<String> {
    let data = fs::read(path).ok()?;
    let from = data.len().saturating_sub(32 * 1024);
    let text = String::from_utf8_lossy(&data[from..]);
    let mut found = None;
    for line in text.lines() {
        if let Some(key) = line.trim().strip_prefix("[thub-step] ") {
            if !key.is_empty() {
                found = Some(key.trim().to_string());
            }
        }
    }
    found
}

/// 运行内置 install.sh，同时把 stdout/stderr 写入临时日志；超时 120 秒。
#[allow(dead_code)]
fn run_install_with_log(runtime_dir: &Path, timeout: Duration, en: bool) -> Result<String, BootFailure> {
    run_install_with_log_progress(runtime_dir, timeout, en, &mut |_| {})
}

fn run_install_with_log_progress(
    runtime_dir: &Path,
    timeout: Duration,
    en: bool,
    progress: &mut dyn FnMut(&str),
) -> Result<String, BootFailure> {
    let installer = runtime_dir.join("install.sh");
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let log_path = env::temp_dir().join(format!("thub-install-{}-{}.log", std::process::id(), nanos));
    let log_out = open_private_log(&log_path).map_err(|e| BootFailure {
        detail: if en { format!("Cannot create install log: {}", e) } else { format!("无法创建安装日志：{}", e) },
        log_tail: String::new(),
    })?;
    let log_err = log_out.try_clone().ok();
    let mut cmd = Command::new("/bin/sh");
    cmd.arg(&installer)
        .arg("--skip-open")
        .current_dir(runtime_dir)
        .env("PATH", expanded_path())
        .env("HUB_INSTALL_PROGRESS", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::from(log_out));
    if let Some(errf) = log_err {
        cmd.stderr(Stdio::from(errf));
    } else {
        cmd.stderr(Stdio::null());
    }
    let mut child = cmd.spawn().map_err(|e| BootFailure {
        detail: if en { format!("Could not start the bundled installer: {}", e) } else { format!("无法启动内置安装脚本：{}", e) },
        log_tail: String::new(),
    })?;
    let deadline = Instant::now() + timeout;
    let mut status = None;
    let mut timed_out = false;
    let mut last_step: Option<String> = None;
    loop {
        match child.try_wait() {
            Ok(Some(st)) => { status = Some(st); break; }
            Ok(None) => {
                if let Some(step) = last_install_step(&log_path) {
                    if last_step.as_deref() != Some(step.as_str()) {
                        last_step = Some(step.clone());
                        progress(&step);
                    }
                }
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    timed_out = true;
                    break;
                }
                std::thread::sleep(Duration::from_millis(80));
            }
            Err(e) => {
                let tail = read_log_tail_text(&log_path);
                let _ = fs::remove_file(&log_path);
                return Err(BootFailure {
                    detail: if en { format!("Waiting for the installer failed: {}", e) } else { format!("等待自动初始化失败：{}", e) },
                    log_tail: tail,
                });
            }
        }
    }
    let log_tail = read_log_tail_text(&log_path);
    let _ = fs::remove_file(&log_path);
    if timed_out {
        return Err(BootFailure {
            detail: if en {
                format!("Automatic setup timed out after {}s. Click Retry to try again.", timeout.as_secs().max(1))
            } else {
                format!("自动初始化超时（{} 秒）。点“重试连接”会重新初始化。", timeout.as_secs().max(1))
            },
            log_tail,
        });
    }
    if let Some(st) = status {
        if !st.success() {
            return Err(BootFailure {
                detail: install_exit_failure_detail(st.code(), en),
                log_tail,
            });
        }
    }
    Ok(log_tail)
}

fn install_exit_failure_detail(code: Option<i32>, en: bool) -> String {
    match code {
        Some(n) => if en {
            format!("The bundled installer exited with code {}. Click Retry to initialize again.", n)
        } else {
            format!("内置初始化脚本退出码 {}。点“重试连接”可重新初始化。", n)
        },
        None => if en {
            "The bundled installer was interrupted by the system. Click Retry to initialize again.".to_string()
        } else {
            "内置初始化脚本被系统中断。点“重试连接”可重新初始化。".to_string()
        },
    }
}

fn set_working_phase<R: tauri::Runtime>(app: &tauri::AppHandle<R>, shared: &BootShared, zh: &str, en: &str) {
    let step = if shared.english { en } else { zh };
    shared.set_phase(BootPhase::Working { step: step.to_string() });
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.reload();
    }
}

/// 老面板（不支持握手）遇到磁盘版本 >= App 内置版本：磁盘已是支持握手的新版，必须重启服务核对版本，
/// 不能直接把旧面板当成就绪（第一次和重试都不行）。
fn legacy_panel_requires_restart(bundled_version: Option<&str>, disk_version: Option<&str>) -> bool {
    match (bundled_version, disk_version) {
        (Some(b), Some(d)) => compare_versions(d, b) != std::cmp::Ordering::Less,
        _ => false,
    }
}

/// 磁盘上的安装版本已是新版、但正在运行的旧进程还停在旧版本：只需重启后台服务，不用重装。
fn should_restart_services(disk_version: Option<&str>, running_version: Option<&str>) -> bool {
    match (disk_version, running_version) {
        (Some(d), Some(r)) => compare_versions(d, r) == std::cmp::Ordering::Greater,
        _ => false,
    }
}

fn newer_version_prompt(root: Option<&Path>, bundled_version: Option<&str>, en: bool) -> Option<BootOutcome> {
    let root = root?;
    let bv = bundled_version?;
    let iv = read_version_at(root)?;
    if compare_versions(bv, &iv) == std::cmp::Ordering::Greater {
        return Some(BootOutcome::Upgrade {
            current: iv,
            available: bv.to_string(),
            blocked: upgrade_block_reason(root, en),
        });
    }
    None
}

fn boot_sequence<R: tauri::Runtime>(app: &tauri::AppHandle<R>, shared: &BootShared) -> BootOutcome {
    let en = shared.english;
    let mut target = load_panel_target();
    shared.port.store(if valid_panel_port(target.port) { target.port } else { DEFAULT_PANEL_PORT }, Ordering::SeqCst);
    let rt_opt = bundled_runtime_dir();
    let bundled_version = rt_opt.as_ref().and_then(|rt| read_version_at(rt));
    let choice = shared.choice.load(Ordering::SeqCst);
    let root_opt = target.root.clone().or_else(select_install_root);
    if choice == 2 {
        // 用户选择先用旧版：必须确认监听进程就是安装目录下的 ui.py 才交出令牌
        if let Some(root) = root_opt.as_ref() {
            if listener_is_root_ui(target.port, root) {
                return BootOutcome::Ready(target);
            }
        }
        return BootOutcome::Failed {
            detail: if en {
                "Could not confirm the listening panel is this install's ui.py; the token was not handed over. Click Retry or upgrade.".to_string()
            } else {
                "无法确认监听进程就是安装目录下的 ui.py，没有交出令牌；请重试或升级。".to_string()
            },
            log_tail: String::new(),
        };
    }
    if choice != 1 && panel_reachable(target.port) {
        let (ident, running_version) = panel_identity_with_version(target.port, target.token.as_deref());
        match ident {
            PanelIdentity::Verified => {
                if let Some(out) = newer_version_prompt(root_opt.as_deref(), bundled_version.as_deref(), en) {
                    return out;
                }
                let disk_version = root_opt.as_ref().and_then(|r| read_version_at(r));
                if should_restart_services(disk_version.as_deref(), running_version.as_deref()) {
                    let root = match root_opt.as_ref() {
                        Some(r) => r,
                        None => return BootOutcome::Ready(target),
                    };
                    let expected = disk_version.unwrap_or_default();
                    if !start_existing_services(root) {
                        return BootOutcome::Failed {
                            detail: if en {
                                format!("The installed version is {} but the running panel is still {}. Could not restart the background services.", expected, running_version.as_deref().unwrap_or("?"))
                            } else {
                                format!("已安装的版本是 {}，但运行中的后台还是 {}，且无法重启后台服务。", expected, running_version.as_deref().unwrap_or("?"))
                            },
                            log_tail: String::new(),
                        };
                    }
                    let wait_end = Instant::now() + Duration::from_secs(PANEL_WAIT_SECS);
                    loop {
                        target = load_panel_target();
                        shared.port.store(if valid_panel_port(target.port) { target.port } else { DEFAULT_PANEL_PORT }, Ordering::SeqCst);
                        if panel_reachable(target.port) {
                            let (id2, ver2) = panel_identity_with_version(target.port, target.token.as_deref());
                            if id2 == PanelIdentity::Verified && ver2.as_deref() == Some(expected.as_str()) {
                                return BootOutcome::Ready(target);
                            }
                        }
                        if Instant::now() >= wait_end {
                            return BootOutcome::Failed {
                                detail: if en {
                                    format!("Restarted background services, but the panel is still not version {}. The old process may not have exited yet. Click Retry.", expected)
                                } else {
                                    format!("已尝试重启后台服务，但面板仍不是版本 {}，旧进程可能还没退出。点“重试连接”重试。", expected)
                                },
                                log_tail: String::new(),
                            };
                        }
                        std::thread::sleep(Duration::from_millis(250));
                    }
                }
                return BootOutcome::Ready(target);
            }
            PanelIdentity::Invalid => {
                return BootOutcome::Failed {
                    detail: if en {
                        "Panel identity check failed; the token was not handed over.".to_string()
                    } else {
                        "面板身份校验失败，没有交出令牌。".to_string()
                    },
                    log_tail: String::new(),
                };
            }
            PanelIdentity::Legacy => {
                if let Some(out) = newer_version_prompt(root_opt.as_deref(), bundled_version.as_deref(), en) {
                    return out;
                }
                let disk_version = root_opt.as_ref().and_then(|r| read_version_at(r));
                if legacy_panel_requires_restart(bundled_version.as_deref(), disk_version.as_deref()) {
                    let root = match root_opt.as_ref() {
                        Some(r) => r,
                        None => return BootOutcome::Ready(target),
                    };
                    let expected = disk_version.unwrap_or_default();
                    if !start_existing_services(root) {
                        return BootOutcome::Failed {
                            detail: if en {
                                format!("The installed files are version {} but the running panel is an old process without handshake support. Could not restart the background services; close the old panel process or restart the local panel service, then click Retry.", expected)
                            } else {
                                format!("安装目录已是新版本 {}，但运行中的老面板不支持握手（旧进程），且无法重启后台服务。请关闭旧面板进程，或重新启动本机面板服务后点“重试连接”。", expected)
                            },
                            log_tail: String::new(),
                        };
                    }
                    let wait_end = Instant::now() + Duration::from_secs(PANEL_WAIT_SECS);
                    loop {
                        target = load_panel_target();
                        shared.port.store(if valid_panel_port(target.port) { target.port } else { DEFAULT_PANEL_PORT }, Ordering::SeqCst);
                        if panel_reachable(target.port) {
                            let (id2, ver2) = panel_identity_with_version(target.port, target.token.as_deref());
                            if id2 == PanelIdentity::Verified && ver2.as_deref() == Some(expected.as_str()) {
                                return BootOutcome::Ready(target);
                            }
                        }
                        if Instant::now() >= wait_end {
                            return BootOutcome::Failed {
                                detail: if en {
                                    format!("The installed files are version {} but the running panel is still the old process without handshake support after restarting services. Close the old panel process or restart the local panel service, then click Retry.", expected)
                                } else {
                                    format!("安装目录已是新版本 {}，但重启后台服务后运行中的仍是老面板（不支持握手的旧进程）。请关闭旧面板进程，或重新启动本机面板服务后点“重试连接”。", expected)
                                },
                                log_tail: String::new(),
                            };
                        }
                        std::thread::sleep(Duration::from_millis(250));
                    }
                }
                if let Some(root) = root_opt.as_ref() {
                    if listener_is_root_ui(target.port, root) {
                        return BootOutcome::Ready(target);
                    }
                }
                return BootOutcome::Failed {
                    detail: if en {
                        "The old panel does not support identity verification, and the listening process could not be confirmed as this install's ui.py; the token was not handed over. Close the old panel process or restart the local panel service, then click Retry.".to_string()
                    } else {
                        "老面板不支持身份校验，且无法确认监听进程是安装目录下的 ui.py，没有交出令牌。请关闭旧面板进程，或重新启动本机面板服务后点“重试连接”。".to_string()
                    },
                    log_tail: String::new(),
                };
            }
            PanelIdentity::Down => {}
        }
    }
    if choice != 1 {
        let installed_version = root_opt.as_ref().and_then(|r| read_version_at(r));
        if let PanelDownAction::StartExisting { reason } =
            panel_down_action(bundled_version.as_deref(), installed_version.as_deref(), root_opt.as_deref(), en)
        {
            let root = match root_opt.as_ref() {
                Some(r) => r,
                None => {
                    return BootOutcome::Failed { detail: reason, log_tail: String::new() };
                }
            };
            let fail_detail = if en {
                format!("{} Could not start the existing background services.", reason)
            } else {
                format!("{}已有后台服务没能启动。", reason)
            };
            if !start_existing_services(root) {
                return BootOutcome::Failed { detail: fail_detail, log_tail: String::new() };
            }
            let wait_end = Instant::now() + Duration::from_secs(PANEL_WAIT_SECS);
            loop {
                target = load_panel_target();
                shared.port.store(if valid_panel_port(target.port) { target.port } else { DEFAULT_PANEL_PORT }, Ordering::SeqCst);
                if panel_reachable(target.port) {
                    match panel_identity(target.port, target.token.as_deref()) {
                        PanelIdentity::Verified => return BootOutcome::Ready(target),
                        PanelIdentity::Legacy if listener_is_root_ui(target.port, root) => return BootOutcome::Ready(target),
                        PanelIdentity::Invalid => {
                            return BootOutcome::Failed { detail: fail_detail, log_tail: String::new() };
                        }
                        _ => {}
                    }
                }
                if Instant::now() >= wait_end {
                    return BootOutcome::Failed { detail: fail_detail, log_tail: String::new() };
                }
                std::thread::sleep(Duration::from_millis(250));
            }
        }
    }
    let rt = match rt_opt {
        Some(rt) => rt,
        None => {
            return BootOutcome::Failed {
                detail: if en {
                    "The bundled runtime was not found and the local panel is not running.".to_string()
                } else {
                    "没有找到内置运行时，本机面板也没有在运行。".to_string()
                },
                log_tail: String::new(),
            };
        }
    };
    let deadline = Instant::now() + Duration::from_secs(INSTALL_TIMEOUT_SECS);
    // App 已自带 Python 和 tmux，直接跑初始化脚本；绝不检查/安装苹果命令行工具。
    let remaining = deadline.saturating_duration_since(Instant::now());
    let (zh0, en0) = boot_step_messages("stage");
    set_working_phase(app, shared, zh0, en0);
    let install_tail = match run_install_with_log_progress(&rt, remaining, en, &mut |key| {
        let (zh, en_msg) = boot_step_messages(key);
        set_working_phase(app, shared, zh, en_msg);
    }) {
        Ok(tail) => tail,
        Err(f) => return BootOutcome::Failed { detail: f.detail, log_tail: f.log_tail },
    };
    let (zh_done, en_done) = boot_step_messages("done");
    set_working_phase(app, shared, zh_done, en_done);
    let wait_end = Instant::now() + Duration::from_secs(PANEL_WAIT_SECS);
    let mut last_running_version: Option<String> = None;
    loop {
        target = load_panel_target();
        shared.port.store(if valid_panel_port(target.port) { target.port } else { DEFAULT_PANEL_PORT }, Ordering::SeqCst);
        if panel_reachable(target.port) {
            let (ident, running_ver) = panel_identity_with_version(target.port, target.token.as_deref());
            if ident == PanelIdentity::Verified {
                match bundled_version.as_deref() {
                    None => return BootOutcome::Ready(target),
                    Some(bv) => match running_ver.as_deref() {
                        Some(rv) if compare_versions(rv, bv) == std::cmp::Ordering::Equal => {
                            return BootOutcome::Ready(target);
                        }
                        Some(rv) => last_running_version = Some(rv.to_string()),
                        None => last_running_version = Some("unknown".to_string()),
                    },
                }
            }
        }
        if Instant::now() >= wait_end {
            let detail = match last_running_version.as_deref() {
                Some(rv) if en => format!(
                    "Setup finished, but the connected panel is still version {} instead of {}. The old process may not have exited yet. Click Retry.",
                    rv, bundled_version.as_deref().unwrap_or("?")
                ),
                Some(rv) => format!(
                    "初始化已完成，但连上的后台版本仍是 {}（应为 {}），旧进程可能还没退出。点“重试连接”重新初始化。",
                    rv, bundled_version.as_deref().unwrap_or("?")
                ),
                None if en => "Setup finished, but the local panel did not start responding in time. Click Retry.".to_string(),
                None => "初始化已完成，但本机面板还没有响应。点“重试连接”重新初始化。".to_string(),
            };
            return BootOutcome::Failed { detail, log_tail: install_tail };
        }
        std::thread::sleep(Duration::from_millis(250));
    }
}

fn start_boot<R: tauri::Runtime>(app: tauri::AppHandle<R>, shared: Arc<BootShared>) {
    if shared.booting.swap(true, Ordering::SeqCst) {
        return;
    }
    shared.set_phase(BootPhase::Preparing);
    std::thread::spawn(move || {
        let outcome = boot_sequence(&app, &shared);
        match outcome {
            BootOutcome::Ready(target) => {
                shared.port.store(if valid_panel_port(target.port) { target.port } else { DEFAULT_PANEL_PORT }, Ordering::SeqCst);
                shared.set_phase(BootPhase::Ready { target: target.clone() });
                if let Some(win) = app.get_webview_window("main") {
                    let url = panel_url_with_token(target.port, target.token_for_origin());
                    let _ = win.navigate(url);
                }
            }
            BootOutcome::Upgrade { current, available, blocked } => {
                shared.set_phase(BootPhase::Upgrade { current, available, blocked });
                if let Some(win) = app.get_webview_window("main") {
                    let _ = win.reload();
                }
            }
            BootOutcome::Failed { detail, log_tail } => {
                shared.set_phase(BootPhase::Failed { detail, log_tail });
                // 失败页必须主动刷新：之前只改状态，窗口会一直停在“正在准备 THub”
                if let Some(win) = app.get_webview_window("main") {
                    let _ = win.reload();
                }
            }
        }
        shared.booting.store(false, Ordering::SeqCst);
    });
}

const INSTALL_TIMEOUT_SECS: u64 = 120;
const PANEL_WAIT_SECS: u64 = 6;
const BOOT_RETRY_PATH: &str = "/retry";
const BOOT_UPGRADE_PATH: &str = "/upgrade";
const BOOT_KEEP_PATH: &str = "/keep";

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let initial_target = load_panel_target();
    let initial_port = if valid_panel_port(initial_target.port) { initial_target.port } else { DEFAULT_PANEL_PORT };
    let initial_token = initial_target.token_for_origin().map(|s| s.to_string());
    let en = system_prefers_english();
    let shared = BootShared::new(initial_port, en);
    let proto_shared = shared.clone();
    let nav_shared = shared.clone();
    tauri::Builder::default()
        .register_uri_scheme_protocol(RETRY_SCHEME, move |ctx, request| {
            let path = request.uri().path();
            if path == BOOT_RETRY_PATH {
                proto_shared.choice.store(0, Ordering::SeqCst);
                start_boot(ctx.app_handle().clone(), proto_shared.clone());
            } else if path == BOOT_UPGRADE_PATH {
                proto_shared.choice.store(1, Ordering::SeqCst);
                start_boot(ctx.app_handle().clone(), proto_shared.clone());
            } else if path == BOOT_KEEP_PATH {
                proto_shared.choice.store(2, Ordering::SeqCst);
                start_boot(ctx.app_handle().clone(), proto_shared.clone());
            }
            let (phase, english) = proto_shared.snapshot();
            let html = boot_page_html(&phase, english);
            http::Response::builder()
                .status(200)
                .header("Content-Type", "text/html; charset=utf-8")
                .header("Cache-Control", "no-store")
                .body(html.into_bytes())
                .expect("static boot response")
        })
        .setup(move |app| {
            panel_hint(initial_port);
            let mut config = app
                .config()
                .app
                .windows
                .first()
                .cloned()
                .ok_or("tauri.conf.json 缺少 main 窗口配置")?;
            config.url = WebviewUrl::CustomProtocol(retry_url_with_token(initial_token.as_deref()));
            // 窗口放进主屏可用区域：1024×768 这类小屏不能超出屏幕（含最小尺寸约束）
            if let Ok(Some(monitor)) = app.primary_monitor() {
                let sf = monitor.scale_factor();
                let sf = if sf.is_finite() && sf > 0.0 { sf } else { 1.0 };
                let area = monitor.work_area();
                let fit = fit_window_to_work_area(
                    area.position.x as f64 / sf,
                    area.position.y as f64 / sf,
                    area.size.width as f64 / sf,
                    area.size.height as f64 / sf,
                    config.width,
                    config.height,
                    config.min_width.unwrap_or(MIN_WINDOW_WIDTH),
                    config.min_height.unwrap_or(MIN_WINDOW_HEIGHT),
                );
                config.width = fit.width;
                config.height = fit.height;
                config.min_width = Some(fit.min_width);
                config.min_height = Some(fit.min_height);
                config.x = Some(fit.x);
                config.y = Some(fit.y);
                config.center = false;
            }
            // 原生 macOS 菜单栏（THub/Quit Cmd+Q、Edit Copy/Paste/Cut/SelectAll、Window Minimize/Close）
            #[cfg(target_os = "macos")]
            {
                if let Ok(menu) = tauri::menu::Menu::default(app.handle()) {
                    let _ = app.set_menu(menu);
                }
            }
            // 只放行 http://127.0.0.1:<当前面板端口> 与内置启动/重试页；
            // 不注册任何自定义命令，不暴露 IPC 提权通道。
            WebviewWindowBuilder::from_config(app.handle(), &config)?
                .on_navigation(move |url| {
                    let port = nav_shared.port.load(Ordering::SeqCst);
                    allowed_navigation(url, if valid_panel_port(port) { port } else { initial_port })
                })
                .build()?;
            start_boot(app.handle().clone(), shared.clone());
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running THub desktop shell");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn navigation_is_limited_to_http_loopback_selected_panel_port() {
        for ok in [
            "http://127.0.0.1:8766/",
            "http://127.0.0.1:8766/static/xterm/xterm.js",
            "tmuxhub-retry://localhost/",
            "tmuxhub-retry://localhost/#token=abc123",
        ] {
            let u: tauri::Url = ok.parse().unwrap();
            assert!(allowed_navigation(&u, 8766), "{ok} should be allowed");
        }
        for bad in [
            "https://example.com/",
            "http://127.0.0.1.evil.example:8766/",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://192.168.1.5:8766/",
            "http://127.0.0.1:9999/",
            "http://localhost:8766/",
            "http://localhost:8767/",
            "https://127.0.0.1:8766/",
            "https://localhost:8766/",
            "http://127.0.0.1/",
            "https://127.0.0.1.evil.example:8766/",
            "http://user:pass@127.0.0.1:8766/",
            "tmuxhub-retry://localhost/other",
            "tmuxhub-retry://localhost/?x=1",
        ] {
            let u: tauri::Url = bad.parse().unwrap();
            assert!(!allowed_navigation(&u, 8766), "{bad} should be blocked");
        }
        // 动态端口：8765 面板只放行 http://127.0.0.1:8765
        let u8765: tauri::Url = "http://127.0.0.1:8765/".parse().unwrap();
        assert!(allowed_navigation(&u8765, 8765));
        assert!(!allowed_navigation(&u8765, 8766));
        let u8766: tauri::Url = "http://127.0.0.1:8766/".parse().unwrap();
        assert!(!allowed_navigation(&u8766, 8765));
        assert!(!is_allowed_panel_url(&u8765, 80));
        assert!(!is_allowed_panel_url(&u8765, 8765 + 1));
    }

    #[test]
    fn panel_port_file_parsing_bounds_and_single_root_token_pairing() {
        assert_eq!(parse_panel_port("8765\n"), Some(8765));
        assert_eq!(parse_panel_port(" 1024 "), Some(1024));
        assert_eq!(parse_panel_port("65535"), Some(65535));
        for bad in ["", "abc", "80", "1023", "65536", "-1", "8765x", "0", "8766 1", "000000"] {
            assert_eq!(parse_panel_port(bad), None, "{bad:?}");
        }
        use std::time::{SystemTime, UNIX_EPOCH};
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("tmuxhub-port-test-{}-{nanos}", std::process::id()));
        let other = dir.join("other-root");
        fs::create_dir_all(&other).unwrap();
        // 缺失 .ui_port → 8766；即使同根有 .ui_token，端口未确认也不附带 token
        fs::write(dir.join(".ui_token"), "tokroota\n").unwrap();
        let t0 = load_panel_target_from_root(Some(&dir));
        assert_eq!(t0.port, 8766);
        assert!(!t0.port_ok);
        assert_eq!(t0.token_for_origin(), None);
        // 同根有效 .ui_port + .ui_token → 成对使用
        fs::write(dir.join(".ui_port"), "8765\n").unwrap();
        let t1 = load_panel_target_from_root(Some(&dir));
        assert_eq!(t1.port, 8765);
        assert!(t1.port_ok);
        assert_eq!(t1.token_for_origin(), Some("tokroota"));
        match launch_url(t1.port, true, t1.token_for_origin()) {
            WebviewUrl::External(u) => assert_eq!(u.as_str(), "http://127.0.0.1:8765/#token=tokroota"),
            _ => panic!("expected selected panel origin"),
        }
        // 跨根绝不相混：dir 只有端口、other 只有 token
        fs::remove_file(dir.join(".ui_token")).unwrap();
        fs::write(other.join(".ui_token"), "tokrootb\n").unwrap();
        let ta = load_panel_target_from_root(Some(&dir));
        assert_eq!(ta.token_for_origin(), None);
        let tb = load_panel_target_from_root(Some(&other));
        assert_eq!(tb.port, 8766);
        assert!(!tb.port_ok);
        assert_eq!(tb.token_for_origin(), None);
        // 损坏/越界 → 回退 8766 且不附 token
        fs::write(dir.join(".ui_token"), "tokroota\n").unwrap();
        for bad in ["abc\n", "80\n", "65536\n", "-5\n"] {
            fs::write(dir.join(".ui_port"), bad).unwrap();
            let t = load_panel_target_from_root(Some(&dir));
            assert_eq!(t.port, 8766, "{bad:?}");
            assert!(!t.port_ok);
            assert_eq!(t.token_for_origin(), None);
        }
        #[cfg(unix)]
        {
            let link = dir.join(".ui_port.link");
            std::os::unix::fs::symlink(other.join(".ui_port"), &link).unwrap();
            let link_root = dir.join("linkroot");
            fs::create_dir_all(&link_root).unwrap();
            std::os::unix::fs::symlink(&link, link_root.join(".ui_port")).unwrap();
            let t = load_panel_target_from_root(Some(&link_root));
            assert_eq!(t.port, 8766);
            assert!(!t.port_ok);
            let tok_link = dir.join(".ui_token.link");
            std::os::unix::fs::symlink(other.join(".ui_token"), &tok_link).unwrap();
            fs::remove_file(link_root.join(".ui_port")).unwrap();
            fs::write(link_root.join(".ui_port"), "8777\n").unwrap();
            std::os::unix::fs::symlink(&tok_link, link_root.join(".ui_token")).unwrap();
            let t2 = load_panel_target_from_root(Some(&link_root));
            assert_eq!(t2.port, 8777);
            assert_eq!(t2.token_for_origin(), None);
        }
        assert!(retry_html(8765).contains("http://127.0.0.1:8765/"));
        assert!(!retry_html(8765).contains("127.0.0.1:8766"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn token_is_injected_only_as_fragment_on_selected_panel_origin() {
        let u = panel_url_with_token(8766, Some("deadbeef01234567"));
        assert_eq!(u.scheme(), "http");
        assert_eq!(u.host_str(), Some("127.0.0.1"));
        assert_eq!(u.port(), Some(8766));
        assert_eq!(u.path(), "/");
        assert_eq!(u.query(), None);
        assert_eq!(u.fragment(), Some("token=deadbeef01234567"));
        assert_eq!(u.as_str(), "http://127.0.0.1:8766/#token=deadbeef01234567");

        let no_token = panel_url_with_token(8766, Some("bad token/evil"));
        assert_eq!(no_token.fragment(), None);
        assert_eq!(no_token.as_str(), "http://127.0.0.1:8766/");

        // 端口动态：8765 面板的 token 只注入 127.0.0.1:8765
        let dynamic = panel_url_with_token(8765, Some("deadbeef01234567"));
        assert_eq!(dynamic.as_str(), "http://127.0.0.1:8765/#token=deadbeef01234567");

        let retry = retry_url_with_token(Some("deadbeef01234567"));
        assert_eq!(retry.scheme(), "tmuxhub-retry");
        assert_eq!(retry.host_str(), Some("localhost"));
        assert_eq!(retry.fragment(), Some("token=deadbeef01234567"));
        match launch_url(8766, false, Some("deadbeef01234567")) {
            WebviewUrl::CustomProtocol(u) => assert_eq!(u.scheme(), "tmuxhub-retry"),
            _ => panic!("unreachable panel should load local retry page"),
        }
        match launch_url(8765, true, Some("deadbeef01234567")) {
            WebviewUrl::External(u) => {
                assert_eq!(u.as_str(), "http://127.0.0.1:8765/#token=deadbeef01234567")
            }
            _ => panic!("reachable panel should load selected panel origin"),
        }
    }

    #[test]
    fn token_file_read_is_bounded_and_rejects_symlinks_and_bad_values() {
        use std::time::{SystemTime, UNIX_EPOCH};
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("tmuxhub-token-test-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let good = dir.join(".ui_token");
        fs::write(&good, "deadbeef01234567\n").unwrap();
        assert_eq!(read_token_file(&good).as_deref(), Some("deadbeef01234567"));

        let bad = dir.join("bad");
        fs::write(&bad, "bad token\n").unwrap();
        assert_eq!(read_token_file(&bad), None);

        let big = dir.join("big");
        fs::write(&big, "a".repeat(5000)).unwrap();
        assert_eq!(read_token_file(&big), None);

        #[cfg(unix)]
        {
            let link = dir.join("link");
            std::os::unix::fs::symlink(&good, &link).unwrap();
            assert_eq!(read_token_file(&link), None);
        }
        let _ = fs::remove_dir_all(&dir);
    }
    #[test]
    fn boot_page_is_localized_and_failure_shows_redacted_log_with_retry_path() {
        let zh = boot_page_html(&BootPhase::Preparing, false);
        assert!(zh.contains("正在准备 THub"));
        assert!(!zh.contains(concat!("hub", " ", "ui")));
        let en = boot_page_html(&BootPhase::Preparing, true);
        assert!(en.contains("Preparing THub"));
        assert!(en.contains("lang=\"en\""));
        assert!(!zh.contains("xcode"));
        assert!(!en.contains("xcode"));
        let log = redact_log_text("line1\nTOKEN=secret123456\nAPI_KEY=sk-abcdef\nlast line");
        assert!(!log.contains("secret123456"), "{log}");
        assert!(!log.contains("sk-abcdef"), "{log}");
        assert!(log.contains("last line"));
        let fail = boot_page_html(&BootPhase::Failed {
            detail: "安装失败".to_string(),
            log_tail: log,
        }, false);
        assert!(fail.contains("重试连接"));
        assert!(fail.contains("tmuxhub-retry://localhost/retry"));
        assert!(!fail.contains(concat!("hub", " ", "ui")));
        let fail_en = boot_page_html(&BootPhase::Failed {
            detail: "failed".to_string(),
            log_tail: "tail".to_string(),
        }, true);
        assert!(fail_en.contains("Retry"));
        assert!(fail_en.contains("End of install log"));
    }

    #[test]
    fn timeout_is_120s_and_locale_detection_and_retry_route() {
        assert_eq!(INSTALL_TIMEOUT_SECS, 120);
        assert_eq!(locale_prefers_english("zh_CN.UTF-8"), Some(false));
        assert_eq!(locale_prefers_english("en_US.UTF-8"), Some(true));
        assert_eq!(locale_prefers_english("C.UTF-8"), None);
        let retry: tauri::Url = "tmuxhub-retry://localhost/retry#token=abc".parse().unwrap();
        assert!(allowed_navigation(&retry, 8766));
        assert!(is_allowed_retry_url(&retry));
        let other: tauri::Url = "tmuxhub-retry://localhost/other".parse().unwrap();
        assert!(!is_allowed_retry_url(&other));
        assert_eq!(apple_languages_prefer_english("(\n    \"en-US\",\n    \"zh-Hans-CN\"\n)"), Some(true));
        assert_eq!(apple_languages_prefer_english("(\n    \"zh-Hans-CN\",\n    \"en-US\"\n)"), Some(false));
        assert_eq!(apple_languages_prefer_english("(\"en-US\", \"zh-Hans\")"), Some(true));
        assert_eq!(apple_languages_prefer_english("()"), None);
    }

    #[test]
    fn window_fit_stays_within_small_monitor_work_area() {
        let small = fit_window_to_work_area(0.0, 0.0, 1024.0, 768.0, 1360.0, 860.0, 900.0, 600.0);
        assert_eq!(small.width, 1024.0);
        assert_eq!(small.height, 768.0);
        assert_eq!(small.x, 0.0);
        assert_eq!(small.y, 0.0);
        assert!(small.min_width <= 1024.0 && small.min_height <= 768.0);
        assert!(small.x >= 0.0 && small.x + small.width <= 1024.0);
        assert!(small.y >= 0.0 && small.y + small.height <= 768.0);
        // 菜单栏占掉一部分的可用区域、非零起点
        let area = fit_window_to_work_area(0.0, 25.0, 1024.0, 743.0, 1360.0, 860.0, 900.0, 600.0);
        assert!(area.x >= 0.0 && area.x + area.width <= 1024.0);
        assert!(area.y >= 25.0 && area.y + area.height <= 768.0);
        // 大屏保留默认尺寸并居中
        let big = fit_window_to_work_area(0.0, 25.0, 1920.0, 1055.0, 1360.0, 860.0, 900.0, 600.0);
        assert_eq!(big.width, 1360.0);
        assert_eq!(big.height, 860.0);
        assert!(big.x >= 0.0 && big.y >= 25.0);
        assert!(big.x + big.width <= 1920.0 && big.y + big.height <= 1080.0);
        // 比最小窗口还小的屏幕：尺寸/最小尺寸都不能超出可用区域
        let tiny = fit_window_to_work_area(0.0, 0.0, 800.0, 480.0, 1360.0, 860.0, 900.0, 600.0);
        assert_eq!(tiny.width, 800.0);
        assert_eq!(tiny.height, 480.0);
        assert!(tiny.min_width <= 800.0 && tiny.min_height <= 480.0);
    }

    #[test]
    fn panel_reachable_requires_real_thub_html_not_just_an_open_port() {
        use std::net::TcpListener;
        fn serve_once(response: &'static [u8]) -> u16 {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let port = listener.local_addr().unwrap().port();
            std::thread::spawn(move || {
                if let Ok((mut sock, _)) = listener.accept() {
                    let _ = sock.write_all(response);
                }
            });
            port
        }
        let thub = serve_once(b"HTTP/1.0 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<!doctype html><html><head><title>THub</title></head></html>");
        assert!(panel_reachable(thub));
        let other = serve_once(b"HTTP/1.0 200 OK\r\nContent-Type: text/html\r\n\r\n<html><title>Other App</title></html>");
        assert!(!panel_reachable(other), "open port with non-THub page must not be treated as panel");
        let notfound = serve_once(b"HTTP/1.0 404 Not Found\r\n\r\n<title>THub</title>");
        assert!(!panel_reachable(notfound));
        let garbage = serve_once(b"not an http response <title>THub</title>");
        assert!(!panel_reachable(garbage));
        let closed = {
            let l = TcpListener::bind("127.0.0.1:0").unwrap();
            l.local_addr().unwrap().port()
        };
        assert!(!panel_reachable(closed), "closed port should not be reachable");
    }

    #[test]
    fn failing_install_script_returns_error_with_redacted_log_tail() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("tmuxhub-fail-install-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("install.sh"),
            "#!/bin/sh\necho 'install boom line'\necho 'TOKEN=secret123456' >&2\nexit 7\n",
        )
        .unwrap();
        let err = run_install_with_log(&dir, Duration::from_secs(10), false)
            .expect_err("failing install.sh must return BootFailure");
        assert!(err.detail.contains("7"), "{}", err.detail);
        assert!(err.log_tail.contains("install boom line"), "{}", err.log_tail);
        assert!(!err.log_tail.contains("secret123456"), "{}", err.log_tail);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn install_log_is_private_and_redacts_quoted_and_spaced_secrets() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("tmuxhub-log-mode-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let log = dir.join("install.log");
        let f = open_private_log(&log).unwrap();
        drop(f);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&log).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600, "安装日志权限必须是 0600，实际 {:o}", mode);
        }
        let log_text = redact_log_text(
            "TOKEN=\"abc def ghi\"\nAPI_KEY='quoted secret value'\nAuthorization: Bearer sk-live-secret-token\nPASSWORD=unquoted value with spaces\nok line",
        );
        for leaked in ["abc def ghi", "quoted secret value", "sk-live-secret-token", "unquoted value with spaces"] {
            assert!(!log_text.contains(leaked), "leaked {leaked:?} in {log_text:?}");
        }
        assert!(log_text.contains("TOKEN=\"***\""), "{log_text}");
        assert!(log_text.contains("ok line"), "{log_text}");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn boot_working_page_shows_progress_step_and_parses_install_markers() {
        let zh = boot_page_html(&BootPhase::Working { step: "正在安装内置运行组件…".into() }, false);
        assert!(zh.contains("正在准备 THub"));
        assert!(zh.contains("正在安装内置运行组件…"));
        assert!(zh.contains("python3") && zh.contains("zsh") && zh.contains("允许"));
        let en = boot_page_html(&BootPhase::Working { step: "Installing bundled runtime…".into() }, true);
        assert!(en.contains("Preparing THub"));
        assert!(en.contains("Installing bundled runtime…"));
        assert!(en.contains("background") && en.contains("allow"));
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let path = env::temp_dir().join(format!("tmuxhub-progress-{}-{nanos}.log", std::process::id()));
        fs::write(&path, "boot noise\n[thub-step] stage\nmore noise\n[thub-step] runtime\n").unwrap();
        assert_eq!(last_install_step(&path).as_deref(), Some("runtime"));
        let _ = fs::remove_file(&path);
        for key in ["stage", "runtime", "commit", "init", "services", "done"] {
            let (z, e) = boot_step_messages(key);
            assert!(!z.is_empty() && !e.is_empty(), "{}", key);
        }
    }

    #[test]
    fn new_version_detection_compares_numbers_and_prompt_offers_upgrade_or_keep() {
        assert_eq!(compare_versions("2.15.10", "2.15.2"), std::cmp::Ordering::Greater);
        assert_eq!(compare_versions("2.16.0", "2.15.99"), std::cmp::Ordering::Greater);
        assert_eq!(compare_versions("2.15.2", "2.15.2"), std::cmp::Ordering::Equal);
        assert_eq!(compare_versions("2.14.9", "2.15.2"), std::cmp::Ordering::Less);
        assert_eq!(compare_versions("v2.15.3", "2.15.2"), std::cmp::Ordering::Greater);
        assert_eq!(compare_versions("bad", "2.15.2"), std::cmp::Ordering::Equal);
        let zh = boot_page_html(&BootPhase::Upgrade {
            current: "2.15.2".into(), available: "2.15.3".into(), blocked: None,
        }, false);
        for want in ["发现新版本 2.15.2 → 2.15.3", "升级并打开", "这次先用旧版", "正在运行的会话不受影响"] {
            assert!(zh.contains(want), "missing {want}");
        }
        let blocked = boot_page_html(&BootPhase::Upgrade {
            current: "2.15.2".into(), available: "2.15.3".into(), blocked: Some("开发仓库".into()),
        }, false);
        assert!(blocked.contains("开发仓库"));
        assert!(!blocked.contains("id=\"upgrade\""));
        assert!(blocked.contains("id=\"keep\""));
        let up: tauri::Url = "tmuxhub-retry://localhost/upgrade#token=abc".parse().unwrap();
        assert!(allowed_navigation(&up, 8766));
        let keep: tauri::Url = "tmuxhub-retry://localhost/keep".parse().unwrap();
        assert!(allowed_navigation(&keep, 8766));
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        let dir = env::temp_dir().join(format!("tmuxhub-ver-test-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("VERSION"), "2.15.2\n").unwrap();
        assert_eq!(read_version_at(&dir).as_deref(), Some("2.15.2"));
        assert!(upgrade_block_reason(&dir, false).is_none());
        fs::create_dir_all(dir.join(".git")).unwrap();
        assert!(upgrade_block_reason(&dir, false).is_some());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn panel_handshake_hmac_and_old_panel_process_check() {
        assert_eq!(hex_encode(&sha256(b"abc")),
                   "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert_eq!(hex_encode(&hmac_sha256(b"Jefe", b"what do ya want for nothing?")),
                   "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843");
        let token = "deadbeef01234567";
        let nonce = "0123456789abcdef";
        let mac = hex_encode(&hmac_sha256(token.as_bytes(), nonce.as_bytes()));
        let body = format!("{{\"hmac\":\"{}\"}}", mac);
        assert_eq!(verify_handshake_body(200, &body, nonce, Some(token)), PanelIdentity::Verified);
        let bad = "{\"hmac\":\"0000000000000000000000000000000000000000000000000000000000000000\"}";
        assert_eq!(verify_handshake_body(200, bad, nonce, Some(token)), PanelIdentity::Invalid);
        assert_eq!(verify_handshake_body(403, "", nonce, Some(token)), PanelIdentity::Legacy);
        assert_eq!(verify_handshake_body(404, "", nonce, Some(token)), PanelIdentity::Legacy);
        assert_eq!(verify_handshake_body(200, "<html><title>THub</title></html>", nonce, Some(token)), PanelIdentity::Legacy);
        assert_eq!(verify_handshake_body(200, &body, nonce, None), PanelIdentity::Invalid);
        let root = Path::new("/tmp/example-root");
        assert!(command_is_root_ui("/root/python/bin/python3 /tmp/example-root/ui.py", root));
        assert!(command_is_root_ui("/opt/python/bin/python3 /tmp/example-root/ui.py --x", root));
        assert!(!command_is_root_ui("/opt/python/bin/python3 /tmp/other-root/ui.py", root));
        assert!(!command_is_root_ui("/bin/zsh -c hub up", root));
        let ver_body = format!("{{\"hmac\":\"{}\",\"version\":\"2.15.9\"}}", mac);
        assert_eq!(handshake_version_from_body(&ver_body).as_deref(), Some("2.15.9"));
    }

    #[test]
    fn root_ui_detection_handles_spaces_and_similar_prefixes() {
        let spaced = Path::new("/Users/me/thub space");
        assert!(command_is_root_ui("/opt/python/bin/python3 /Users/me/thub space/ui.py", spaced));
        assert!(command_is_root_ui("/opt/python/bin/python3 /Users/me/thub space/ui.py --port 8766", spaced));
        assert!(!command_is_root_ui("/opt/python/bin/python3 /Users/me/thub space2/ui.py", spaced));
        assert!(!command_is_root_ui("/opt/python/bin/python3 /Users/me/thub space/ui.py.bak", spaced));
        assert!(!command_is_root_ui("/opt/python/bin/python3 /old/Users/me/thub space/ui.py", spaced));
        let thub = Path::new("/tmp/thub");
        assert!(command_is_root_ui("/opt/python/bin/python3 /tmp/thub/ui.py", thub));
        assert!(!command_is_root_ui("/opt/python/bin/python3 /tmp/thub2/ui.py", thub));
        assert!(!command_is_root_ui("/opt/python/bin/python3 /tmp/thub/ui.py.bak", thub));
        // 软链接安装目录：命令里写真实路径也能认出
        #[cfg(unix)]
        {
            let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
            let base = env::temp_dir().join(format!("tmuxhub-y3-{}-{nanos}", std::process::id()));
            let real = base.join("real root");
            let link = base.join("link-root");
            fs::create_dir_all(&real).unwrap();
            std::os::unix::fs::symlink(&real, &link).unwrap();
            let real_canon = fs::canonicalize(&real).unwrap();
            let real_cmd = format!("/opt/python/bin/python3 {}/ui.py", real_canon.to_string_lossy());
            assert!(command_is_root_ui(&real_cmd, &link));
            let _ = fs::remove_dir_all(&base);
        }
    }

    #[test]
    fn panel_down_does_not_downgrade_or_overwrite_dev_repo() {
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        let dir = env::temp_dir().join(format!("tmuxhub-v6-test-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("VERSION"), "2.15.3\n").unwrap();
        let act = panel_down_action(Some("2.15.2"), Some("2.15.3"), Some(&dir), false);
        match act {
            PanelDownAction::StartExisting { reason } => {
                assert!(reason.contains("已装的版本比这个 App 新"), "{reason}");
                assert!(reason.contains("下载新版 App"), "{reason}");
            }
            _ => panic!("installed newer must not install"),
        }
        let en = panel_down_action(Some("2.15.2"), Some("2.15.3"), Some(&dir), true);
        match en {
            PanelDownAction::StartExisting { reason } => assert!(reason.contains("newer THub app")),
            _ => panic!("expected start existing"),
        }
        assert_eq!(panel_down_action(Some("2.15.2"), Some("2.15.2"), Some(&dir), false), PanelDownAction::Install);
        assert_eq!(panel_down_action(Some("2.15.2"), Some("2.15.1"), Some(&dir), false), PanelDownAction::Install);
        assert_eq!(panel_down_action(Some("2.15.2"), None, Some(&dir), false), PanelDownAction::Install);
        fs::create_dir_all(dir.join(".git")).unwrap();
        match panel_down_action(Some("2.15.2"), Some("2.15.2"), Some(&dir), false) {
            PanelDownAction::StartExisting { reason } => assert!(reason.contains("开发仓库"), "{reason}"),
            _ => panic!("dev repo must not be overwritten"),
        }
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn verified_panel_with_newer_bundled_version_still_prompts_upgrade() {
        let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        let dir = env::temp_dir().join(format!("tmuxhub-w1-test-{}-{nanos}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("VERSION"), "2.16.0\n").unwrap();
        match newer_version_prompt(Some(&dir), Some("2.17.0"), false) {
            Some(BootOutcome::Upgrade { current, available, .. }) => {
                assert_eq!(current, "2.16.0");
                assert_eq!(available, "2.17.0");
            }
            _ => panic!("verified panel must still prompt when bundled version is newer"),
        }
        assert!(newer_version_prompt(Some(&dir), Some("2.16.0"), false).is_none());
        assert!(newer_version_prompt(Some(&dir), Some("2.15.9"), false).is_none());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn verified_panel_disk_newer_than_running_restarts_services_without_reinstall() {
        assert!(should_restart_services(Some("2.16.0"), Some("2.15.0")));
        assert!(should_restart_services(Some("2.16.10"), Some("2.16.2")));
        assert!(!should_restart_services(Some("2.16.0"), Some("2.16.0")));
        assert!(!should_restart_services(Some("2.15.0"), Some("2.16.0")));
        assert!(!should_restart_services(Some("2.16.0"), None));
        assert!(!should_restart_services(None, Some("2.15.0")));
    }

    #[test]
    fn legacy_panel_with_disk_new_or_equal_must_restart_not_open() {
        assert!(legacy_panel_requires_restart(Some("2.16.0"), Some("2.16.0")));
        assert!(legacy_panel_requires_restart(Some("2.16.0"), Some("2.17.0")));
        assert!(!legacy_panel_requires_restart(Some("2.16.0"), Some("2.15.9")));
        assert!(!legacy_panel_requires_restart(Some("2.16.0"), None));
        assert!(!legacy_panel_requires_restart(None, Some("2.16.0")));
    }

    #[test]
    fn install_failure_detail_shows_code_or_system_interruption_without_debug_option() {
        let zh_some = install_exit_failure_detail(Some(1), false);
        assert_eq!(zh_some, "内置初始化脚本退出码 1。点“重试连接”可重新初始化。");
        assert!(!zh_some.contains("Some("));
        let en_some = install_exit_failure_detail(Some(7), true);
        assert_eq!(en_some, "The bundled installer exited with code 7. Click Retry to initialize again.");
        assert!(!en_some.contains("Some("));
        let zh_none = install_exit_failure_detail(None, false);
        assert!(zh_none.contains("被系统中断"), "{}", zh_none);
        assert!(!zh_none.contains("None"));
        let en_none = install_exit_failure_detail(None, true);
        assert!(en_none.contains("interrupted by the system"), "{}", en_none);
        assert!(!en_none.contains("None"));
    }

}
