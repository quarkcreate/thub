use std::env;
use std::fs;
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::time::Duration;

use tauri::{http, WebviewUrl, WebviewWindowBuilder};

const PANEL_PORT: u16 = 8766;
const PANEL_ORIGIN: &str = "http://127.0.0.1:8766/";
const RETRY_SCHEME: &str = "tmuxhub-retry";
const RETRY_URL: &str = "tmuxhub-retry://localhost/";

const RETRY_HTML: &str = r##"<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TmuxHub 面板未启动</title>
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
  <h1>TmuxHub 本机面板暂时连不上</h1>
  <p>固定面板地址 <code>http://127.0.0.1:8766/</code> 当前没有响应。</p>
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
    window.location.href = "http://127.0.0.1:8766/" + frag;
  });
})();
</script>
</body>
</html>
"##;

/// 固定本机面板源与端口，不做任意端口或外站导航。
fn is_allowed_panel_url(url: &tauri::Url) -> bool {
    let scheme_ok = matches!(url.scheme(), "http" | "https");
    let host_ok = matches!(url.host_str(), Some("127.0.0.1") | Some("localhost"));
    let port_ok = url.port() == Some(PANEL_PORT);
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

fn allowed_navigation(url: &tauri::Url) -> bool {
    is_allowed_panel_url(url) || is_allowed_retry_url(url)
}

fn valid_token(tok: &str) -> bool {
    !tok.is_empty()
        && tok.len() <= 128
        && tok.bytes().all(|b| b.is_ascii_alphanumeric())
}

/// 凭据只以 #token= fragment 附在固定面板源上（fragment 不进入 HTTP 请求或日志）。
fn panel_url_with_token(token: Option<&str>) -> tauri::Url {
    let mut url = tauri::Url::parse(PANEL_ORIGIN).expect("static panel URL");
    if let Some(tok) = token {
        if valid_token(tok) && is_allowed_panel_url(&url) {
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

fn launch_url(reachable: bool, token: Option<&str>) -> WebviewUrl {
    if reachable {
        WebviewUrl::External(panel_url_with_token(token))
    } else {
        WebviewUrl::CustomProtocol(retry_url_with_token(token))
    }
}

fn is_install_dir(path: &Path) -> bool {
    ["projects.json", "config.json", "agents.json"]
        .iter()
        .any(|m| path.join(m).is_file())
}

fn token_candidates() -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = Vec::new();
    let mut explicit = false;
    for key in ["TMUXHUB_ROOT", "AGENTHUB_ROOT"] {
        if let Ok(v) = env::var(key) {
            let v = v.trim();
            if !v.is_empty() {
                explicit = true;
                let p = PathBuf::from(v).join(".ui_token");
                if !out.contains(&p) {
                    out.push(p);
                }
            }
        }
    }
    if explicit {
        return out;
    }
    if let Ok(v) = env::var("HUB_HOME") {
        let v = v.trim();
        if !v.is_empty() {
            let p = PathBuf::from(v).join(".ui_token");
            if !out.contains(&p) {
                out.push(p);
            }
        }
    }
    let home = env::var_os("HOME")
        .or_else(|| env::var_os("USERPROFILE"))
        .map(PathBuf::from);
    if let Some(home) = home {
        let new = home.join("tmuxhub");
        let old = home.join("agenthub");
        let default_root = if is_install_dir(&new) {
            new
        } else if is_install_dir(&old) {
            old
        } else {
            new
        };
        let p = default_root.join(".ui_token");
        if !out.contains(&p) {
            out.push(p);
        }
    }
    out
}

/// 只读取普通文件、拒绝符号链接/超长/非法字符；凭据绝不打印或进命令行参数。
fn read_token_file(path: &Path) -> Option<String> {
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.file_type().is_file() || meta.len() > 4096 {
        return None;
    }
    let bytes = fs::read(path).ok()?;
    let text = String::from_utf8(bytes).ok()?;
    let tok = text.trim();
    if valid_token(tok) {
        Some(tok.to_string())
    } else {
        None
    }
}

fn read_panel_token() -> Option<String> {
    for path in token_candidates() {
        if let Some(tok) = read_token_file(&path) {
            return Some(tok);
        }
    }
    None
}

fn panel_reachable() -> bool {
    let addr: Option<SocketAddr> = PANEL_ORIGIN
        .trim_start_matches("http://")
        .trim_end_matches('/')
        .parse()
        .ok();
    addr.and_then(|a| TcpStream::connect_timeout(&a, Duration::from_millis(300)).ok())
        .is_some()
}

fn panel_hint() {
    eprintln!(
        "[TmuxHub] 未检测到本机面板 {}，窗口中会显示可重试提示；请先运行 `hub ui` 或启动 `local.tmuxhub-ui` 后台服务。",
        PANEL_ORIGIN
    );
    eprintln!(
        "[TmuxHub] macOS: launchctl print gui/$(id -u)/local.tmuxhub-ui；Linux: systemctl --user status tmuxhub-ui"
    );
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .register_uri_scheme_protocol(RETRY_SCHEME, |_ctx, _request| {
            http::Response::builder()
                .status(200)
                .header("Content-Type", "text/html; charset=utf-8")
                .header("Cache-Control", "no-store")
                .body(RETRY_HTML.as_bytes().to_vec())
                .expect("static retry response")
        })
        .setup(|app| {
            let reachable = panel_reachable();
            let token = read_panel_token();
            if !reachable {
                panel_hint();
            }
            let mut config = app
                .config()
                .app
                .windows
                .first()
                .cloned()
                .ok_or("tauri.conf.json 缺少 main 窗口配置")?;
            config.url = launch_url(reachable, token.as_deref());
            // 原生 macOS 菜单栏（TmuxHub/Quit Cmd+Q、Edit Copy/Paste/Cut/SelectAll、Window Minimize/Close）
            #[cfg(target_os = "macos")]
            {
                if let Ok(menu) = tauri::menu::Menu::default(app.handle()) {
                    let _ = app.set_menu(menu);
                }
            }
            // 只放行固定本机面板源（127.0.0.1/localhost:8766）与内置重试页；
            // 不注册任何自定义命令，不暴露 IPC 提权通道。
            WebviewWindowBuilder::from_config(app.handle(), &config)?
                .on_navigation(|url| allowed_navigation(url))
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running TmuxHub desktop shell");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn navigation_is_limited_to_fixed_local_panel_port() {
        for ok in [
            "http://127.0.0.1:8766/",
            "http://127.0.0.1:8766/static/xterm/xterm.js",
            "http://localhost:8766/",
            "https://localhost:8766/",
            "tmuxhub-retry://localhost/",
            "tmuxhub-retry://localhost/#token=abc123",
        ] {
            let u: tauri::Url = ok.parse().unwrap();
            assert!(allowed_navigation(&u), "{ok} should be allowed");
        }
        for bad in [
            "https://example.com/",
            "http://127.0.0.1.evil.example:8766/",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://192.168.1.5:8766/",
            "http://127.0.0.1:9999/",
            "http://localhost:8767/",
            "http://127.0.0.1/",
            "https://127.0.0.1.evil.example:8766/",
            "http://user:pass@127.0.0.1:8766/",
            "tmuxhub-retry://localhost/other",
            "tmuxhub-retry://localhost/?x=1",
        ] {
            let u: tauri::Url = bad.parse().unwrap();
            assert!(!allowed_navigation(&u), "{bad} should be blocked");
        }
    }

    #[test]
    fn token_is_injected_only_as_fragment_on_fixed_panel_origin() {
        let u = panel_url_with_token(Some("deadbeef01234567"));
        assert_eq!(u.scheme(), "http");
        assert_eq!(u.host_str(), Some("127.0.0.1"));
        assert_eq!(u.port(), Some(8766));
        assert_eq!(u.path(), "/");
        assert_eq!(u.query(), None);
        assert_eq!(u.fragment(), Some("token=deadbeef01234567"));
        assert_eq!(u.as_str(), "http://127.0.0.1:8766/#token=deadbeef01234567");

        let no_token = panel_url_with_token(Some("bad token/evil"));
        assert_eq!(no_token.fragment(), None);
        assert_eq!(no_token.as_str(), "http://127.0.0.1:8766/");

        let retry = retry_url_with_token(Some("deadbeef01234567"));
        assert_eq!(retry.scheme(), "tmuxhub-retry");
        assert_eq!(retry.host_str(), Some("localhost"));
        assert_eq!(retry.fragment(), Some("token=deadbeef01234567"));
        match launch_url(false, Some("deadbeef01234567")) {
            WebviewUrl::CustomProtocol(u) => assert_eq!(u.scheme(), "tmuxhub-retry"),
            _ => panic!("unreachable panel should load local retry page"),
        }
        match launch_url(true, Some("deadbeef01234567")) {
            WebviewUrl::External(u) => {
                assert_eq!(u.as_str(), "http://127.0.0.1:8766/#token=deadbeef01234567")
            }
            _ => panic!("reachable panel should load fixed panel origin"),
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
