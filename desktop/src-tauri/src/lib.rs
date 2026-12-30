use std::env;
use std::fs;
use std::io::Read;
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::time::Duration;

use tauri::{http, WebviewUrl, WebviewWindowBuilder};

const DEFAULT_PANEL_PORT: u16 = 8766;
const MIN_PANEL_PORT: u16 = 1024;
const MAX_PANEL_PORT: u16 = 65535;
const RETRY_SCHEME: &str = "tmuxhub-retry";
const RETRY_URL: &str = "tmuxhub-retry://localhost/";

const RETRY_HTML: &str = r##"<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>THub 面板未启动</title>
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; font: 15px/1.7 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         display: flex; min-height: 100vh; align-items: center; justify-content: center; }
  main { max-width: 560px; padding: 32px; }
  h1 { font-size: 20px; margin: 0 0 12px; }
  code { padding: 1px 5px; border-radius: 4px; background: rgba(127,127,127,.16); }
  button { margin-top: 12px; padding: 8px 20px; font-size: 15px; cursor: pointer; }
  .muted { opacity: .75; font-size: 13px; }
</style>
</head>
<body>
<main>
  <h1>THub 本机面板暂时连不上</h1>
  <p>本机面板地址 <code>http://127.0.0.1:{{PORT}}/</code> 当前没有响应。</p>
  <p>请先在终端运行 <code>hub ui</code>，或启动本机 <code>local.tmuxhub-ui</code> 后台服务，然后点击“重试连接”。</p>
  <button id="retry" type="button">重试连接</button>
  <p id="status" class="muted"></p>
</main>
<script>
(function () {
  var m = /^#token=([A-Za-z0-9]+)$/.exec(window.location.hash || "");
  var frag = m ? "#token=" + m[1] : "";
  document.getElementById("retry").addEventListener("click", function () {
    document.getElementById("status").textContent = "正在重新连接本机面板…";
    window.location.href = "http://127.0.0.1:{{PORT}}/" + frag;
  });
})();
</script>
</body>
</html>
"##;

fn retry_html(port: u16) -> String {
    RETRY_HTML.replace("{{PORT}}", &port.to_string())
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
        && url.path() == "/"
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

fn panel_reachable(panel_port: u16) -> bool {
    let port = if valid_panel_port(panel_port) { panel_port } else { DEFAULT_PANEL_PORT };
    let addr: Option<SocketAddr> = format!("127.0.0.1:{}", port).parse().ok();
    addr.and_then(|a| TcpStream::connect_timeout(&a, Duration::from_millis(300)).ok())
        .is_some()
}

fn panel_hint(panel_port: u16) {
    eprintln!(
        "[THub] 未检测到本机面板 http://127.0.0.1:{}/，窗口中会显示可重试提示；请先运行 `hub ui` 或启动 `local.tmuxhub-ui` 后台服务。",
        panel_port
    );
    eprintln!(
        "[THub] macOS: launchctl print gui/$(id -u)/local.tmuxhub-ui；Linux: systemctl --user status tmuxhub-ui"
    );
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let target = load_panel_target();
    let panel_port = target.port;
    tauri::Builder::default()
        .register_uri_scheme_protocol(RETRY_SCHEME, move |_ctx, _request| {
            let html = retry_html(panel_port);
            http::Response::builder()
                .status(200)
                .header("Content-Type", "text/html; charset=utf-8")
                .header("Cache-Control", "no-store")
                .body(html.into_bytes())
                .expect("static retry response")
        })
        .setup(move |app| {
            let reachable = panel_reachable(target.port);
            let token = target.token_for_origin();
            if !reachable {
                panel_hint(target.port);
            }
            let mut config = app
                .config()
                .app
                .windows
                .first()
                .cloned()
                .ok_or("tauri.conf.json 缺少 main 窗口配置")?;
            config.url = launch_url(target.port, reachable, token);
            // 原生 macOS 菜单栏（THub/Quit Cmd+Q、Edit Copy/Paste/Cut/SelectAll、Window Minimize/Close）
            #[cfg(target_os = "macos")]
            {
                if let Ok(menu) = tauri::menu::Menu::default(app.handle()) {
                    let _ = app.set_menu(menu);
                }
            }
            // 只放行 http://127.0.0.1:<.ui_port 选中的端口> 与内置重试页；
            // 不注册任何自定义命令，不暴露 IPC 提权通道。
            WebviewWindowBuilder::from_config(app.handle(), &config)?
                .on_navigation(move |url| allowed_navigation(url, panel_port))
                .build()?;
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
}
