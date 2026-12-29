# TmuxHub 桌面壳（Tauri v2）

这是一个很小的原生窗口壳：不打包前端、不复制 Electron，只打开本机 TmuxHub 面板
`http://127.0.0.1:8766/`。面板的 `X-UI-Token` 和一次性 WebSocket 票据机制保持不变。

## 安全边界

- 窗口默认加载 `http://127.0.0.1:8766/`，标题 `TmuxHub`，尺寸 `1360x860`，最小 `900x600`。
- 导航只允许固定面板端口 `127.0.0.1` / `localhost:8766`（`http`/`https`）以及内置的本地重试页；
  外站、任意其它端口、`file:`、`javascript:` 等一律拦下。
- 桌面壳从本机安装目录只读读取 `.ui_token`（优先 `TMUXHUB_ROOT`/`AGENTHUB_ROOT`，兼容
  `HUB_HOME` 与默认 `~/tmuxhub`/`~/agenthub`；拒绝符号链接和非法内容），只通过 URL
  `#token=` 片段注入固定面板源；凭据不会打印到日志、不会进入命令行参数，也不会发往非本机面板源。
- Rust 侧不注册 `invoke_handler`，没有自定义 IPC 命令；`withGlobalTauri` 关闭，capabilities 为空，
  前端页面拿不到提权通道。
- 启动时只读探测本机面板；服务不可达时窗口会显示中文“重试连接”提示页，启动
  `hub ui` / `local.tmuxhub-ui` 后点击即可重连。

## 前置

1. 已安装并启动 TmuxHub 面板（默认端口 8766）：
   - 命令行：`hub ui`（或 `hub web` 打开浏览器面板）；
   - macOS 后台服务：`launchctl print gui/$(id -u)/local.tmuxhub-ui` 可查看状态；
     需要时用 `launchctl kickstart -k gui/$(id -u)/local.tmuxhub-ui` 拉起；
   - Linux systemd：`systemctl --user status tmuxhub-ui` / `systemctl --user start tmuxhub-ui`。
2. Rust 工具链：`rustc` / `cargo` 1.77.2 以上（推荐通过 https://rustup.rs 安装）。
3. 系统依赖：
   - macOS：Xcode Command Line Tools（`xcode-select --install`）；
   - Linux（Debian/Ubuntu 示例）：`libwebkit2gtk-4.1-dev build-essential curl wget file libxdo-dev libssl-dev libayatana-appindicator3-dev librsvg2-dev`。
4. 如需使用 `cargo tauri` 命令：`cargo install tauri-cli --version '^2'`；只用 `cargo build` 也能生成可执行文件。

## 构建与运行

```bash
cd desktop/src-tauri
cargo check                 # 仅检查 Rust 类型/配置
cargo build                 # 调试版
cargo build --release       # 发布版
```

产物在 `target/debug/tmuxhub-desktop` 或 `target/release/tmuxhub-desktop`（macOS 也可加 `--bundles app`
用 `cargo tauri build` 打 `.app`；当前配置 `bundle.active=false`，默认只产出可执行文件）。

启动桌面壳前请确认本机面板已运行；如果终端打印“未检测到本机面板”，按上面的提示启动
`local.tmuxhub-ui` / `hub ui` 即可。若面板端口不是 8766，请同时调整
`desktop/src-tauri/tauri.conf.json` 里的 `frontendDist` 和窗口 `url`（以及 `src/lib.rs` 的
`DEFAULT_URL`），并确保 `ui.py` 监听在本机回环地址。
