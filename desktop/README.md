# TmuxHub 桌面壳（Tauri v2）

这是一个很小的原生窗口壳：不打包前端、不复制 Electron，只打开本机 TmuxHub 面板。
启动时先一次选定唯一可信安装根，再从同一个根配对读取 `.ui_port` 和 `.ui_token`
（`.ui_port` 缺失或损坏时回退 `8766`，此时不附带 token），加载
`http://127.0.0.1:<端口>/`。面板的 `X-UI-Token` 和一次性 WebSocket 票据机制保持不变。

## 安全边界

- 窗口启动时只选一个安装根（优先级：`TMUXHUB_ROOT` > `AGENTHUB_ROOT` > `HUB_HOME` >
  `~/tmuxhub`（有安装标记/文件时）> `~/agenthub`），不会跨根混用端口和 token。只读取该根的
  `.ui_port` 与 `.ui_token`：端口只接受 `1024–65535` 的纯数字，缺失、损坏、越界或符号链接
  一律回退 `8766`，且未确认同源 `.ui_port` 有效前不附带 `#token=`。文件读取使用 `O_NOFOLLOW`
  和长度上限，拒绝符号链接与超长内容。窗口标题 `TmuxHub`，尺寸 `1360x860`，最小 `900x600`。
- 导航只允许当前选中的 `http://127.0.0.1:<端口>/`（仅 `http`，不放行 `https` 或 `localhost`）
  以及内置的本地重试页；外站、任意其它端口、`file:`、`javascript:` 等一律拦下。
- token 只通过 URL `#token=` 片段注入同根确认过的本机面板源；凭据不会打印到日志、不会进入
  命令行参数，也不会发往非本机面板源。
- Rust 侧不注册 `invoke_handler`，没有自定义 IPC 命令；`withGlobalTauri` 关闭，capabilities 为空，
  前端页面拿不到提权通道。
- 启动时只读探测本机面板；服务不可达时窗口会显示中文“重试连接”提示页，启动
  `hub ui` / `local.tmuxhub-ui` 后点击即可重连。

## 前置

1. 已安装并启动 TmuxHub 面板（端口由安装脚本写入 `<安装根>/.ui_port`，新装默认 `8765`；文件缺失/损坏时桌面壳回退 `8766`）：
   - 命令行：`hub ui`（或 `hub web` 打开浏览器面板；两者都读取 `.ui_port`）；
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
`local.tmuxhub-ui` / `hub ui` 即可。桌面壳会自动在选定的同一安装根内配对读取 `.ui_port` 与
`.ui_token`，并连接对应的 `http://127.0.0.1:<端口>/`，无需手动修改 `tauri.conf.json` 或源码；
修改端口后重启面板和桌面壳即可。
