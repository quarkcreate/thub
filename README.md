English | [简体中文](README.zh-CN.md)

# THub

Run a small team of AI coding agents on your own computer: one web panel plus one command, `hub`.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/thub-dark.png">
  <img alt="THub Workbench Preview (Light / Dark)" src="docs/screenshots/thub-light.png" width="100%">
</picture>

<details>
<summary>View both Light and Dark themes</summary>

![THub Light Mode](docs/screenshots/thub-light.png)
![THub Dark Mode](docs/screenshots/thub-dark.png)

</details>

You tell the **Lead** what you want. The Lead splits it into tasks, assigns them to **Workers**, reviews the results and reports back to you. Every agent runs in its own [tmux](https://github.com/tmux/tmux) window (tmux keeps terminal programs running in the background), so you can look in at any time.

## Why use it

1. **Beginner friendly**: one command to install, an interface in 7 languages (Chinese, English, Japanese, Korean, German, French and Spanish), and a few clicks in the web panel to create a project and add agents.
2. **Simple interface**: one web panel shows every session: who is working, who is waiting for you, and how much of your usage limit is left. You can answer Claude's permission prompts right in the panel. File paths shown in the terminal are clickable: open the file, reveal it in Finder, or copy the path.
3. **Many sessions, coordinated**: hand the work to the Lead, who assigns tasks to several agents, reviews the results and reports back. You can mix Claude Code, Codex, ollama, DeepSeek, Kimi and others.
4. **Low memory use**: the core is tmux plus a small web page, with an optional lightweight macOS Tauri shell that reuses the system WKWebView (not Electron and not a bundled browser). In our measurements, the two background programs (the panel and the Courier) use about 90 MB together, and tmux with 12 sessions about 100 MB (not counting the memory used by each provider's own command-line tool).
5. **Close it without losing anything**: sessions run in tmux, so they keep going when you close the browser or terminal, and you can pick up where you left off after a restart.
6. **Stays on your computer**: no tmuxhub account and none of our servers in between. It connects directly to the model providers you choose, and API keys are stored in the system keychain or keyring.
7. **Free and open source** under the MIT license.

## What's new

See [CHANGELOG.md](CHANGELOG.md) for what's new in v1.5–v1.7 and later releases (including the embedded terminal, shortcuts, quota display and the desktop app).

## Before you start

You need at least one model source: Claude Code (official sign-in), ollama, an API key for DeepSeek, Kimi, Zhipu GLM or Qwen, or the agy or Codex command-line tool. The easiest way is to install and sign in to [Claude Code](https://docs.claude.com/en/docs/claude-code/overview), or to run [ollama](https://ollama.com) on your computer.

| System | What you need |
|---|---|
| Mac (DMG, macOS 13 or later) | Python and tmux are bundled with the app; Homebrew and developer tools are not required; model tools such as Claude Code must be installed separately |
| Mac (command-line install) | [Homebrew](https://brew.sh); `tmux`, `python3` and `git` (the installer can install them for you); iTerm2 is optional |
| Linux | `tmux` 3.0 or later, `python3` 3.10 or later, `git`, `curl`; to store API keys, also a system keyring and `secret-tool` |
| Windows | Windows 11, or Windows 10 with updates from 2021 or later. Only WSL2 (Linux inside Windows) is supported; tmuxhub does not run directly on Windows |

## Install

### Mac (recommended: download the DMG)

Download the macOS `.dmg` from [GitHub Releases](https://github.com/quarkcreate/thub/releases/latest) (macOS 13 or later).

1. Open the downloaded `.dmg` and drag **THub** into Applications.
2. Double-click THub in Applications. A window opens right away showing “Preparing THub”; the first launch sets up the local panel in the background and then goes straight to the interface.
3. If macOS says THub cannot be opened because the developer cannot be verified, click Done, then open **System Settings → Privacy & Security**, scroll to Security, click **Open Anyway** next to THub and confirm. After that THub opens normally.
4. Homebrew and developer tools are not required: Python and tmux are bundled with the app, and the first launch copies them into `~/tmuxhub/bin/`.
5. If initialization fails, the window shows the end of the install log and a Retry button; clicking it initializes again, with no terminal command needed.

You still need at least one model source: Claude Code (official sign-in), local ollama, an API key for DeepSeek, Kimi, Zhipu GLM or Qwen, or the agy or Codex command-line tool. Model tools such as Claude Code need to be installed and signed in separately; THub does not install them for you. DeepSeek, Kimi, Zhipu GLM and Qwen API keys also run through the Claude Code command-line tool, so install Claude Code as well as pasting a key; using third-party API keys does not require a Claude subscription. When it is missing, the guide and Quick connect show the install command with a copy button.

On first entry the Get started guide opens: choose a name for the project (a default name is prefilled) and an available model. When no provider is ready yet, the first step is the primary Connect a model button; after you connect one, the guide returns automatically with that provider selected and your entries kept; if it does not return automatically, click Back to the guide in the list. When providers are available, a secondary Connect another model button is still available (a signed-in Claude or local ollama works right away; paste third-party API keys in Quick connect). Then click Create and start. When it finishes, THub opens the project page with the Lead selected and the cursor already in the input box, so you can say what you want done.

THub installs the panel into `~/tmuxhub` and registers the background services; afterwards `hub web` from a terminal reaches the same panel even without opening the app.

### Command-line install (Mac / Linux / WSL2)

Use the command-line install if you prefer to manage the background services yourself, or if you are on Linux or WSL2. The command is the same on all three systems:

```bash
/bin/sh -c "$(curl -fsSL https://raw.githubusercontent.com/quarkcreate/thub/main/bootstrap.sh)"
```

If you would rather not run a script straight from the web, download it and read it first:

```bash
curl -fsSL -o bootstrap.sh https://raw.githubusercontent.com/quarkcreate/thub/main/bootstrap.sh
less bootstrap.sh
sh bootstrap.sh
```

It downloads the source to `~/tmuxhub-src` (at the latest version tag), installs into `~/tmuxhub` and links the `hub` command into `~/.local/bin`. When it finishes, open a new terminal and run `hub web` to open the panel.

Common options: `--yes` (do not ask), `--no-iterm` (do not install iTerm2 on a Mac), `--src <directory>`, `--ref <tag or commit>`.

If you download the source yourself, put it in `~/tmuxhub-src`, not in `~/tmuxhub` (that is the install directory), then run `sh bootstrap.sh` there.

On a Mac with the command-line install:

1. Open Terminal. If Homebrew is not installed, the script prints its official install command; run it yourself, then try again.
2. Run the install command above. Missing components are listed first and installed only after you agree.
3. The installer registers 3 launchd background services (the panel, the Courier, and starting your sessions at login), then opens the panel.

macOS may ask for permission to control iTerm. You need to allow that yourself.

### Linux

1. Run the install command above. If components are missing, the script **only prints** the `apt` or `dnf` command and never runs `sudo` for you. Install them, then run it again.
2. If `systemd --user` is available, tmuxhub is registered as user services and can start at login. To keep sessions running after you log out, run `loginctl enable-linger <username>` once yourself (the script only suggests it).
3. Without systemd, ordinary background processes are used. They **do not start at login**: after a restart, run `hub ui` and `hub deliverd --all` yourself.

API keys are stored in the system keyring (`secret-tool`). Machines without a graphical desktop usually have no keyring; use a signed-in Claude Code or local ollama there.

### Windows (WSL2)

1. Right-click the Start button → Terminal (Admin), then run `wsl --install -d Ubuntu`. Restart if you are asked to. Then create a username (lowercase English letters) and a password in the Ubuntu window. Nothing appears on screen while you type the password; that is normal.
2. **Type all the following commands in the Ubuntu window**, not in Windows Terminal's own shell. Right-click in the black window to paste.
3. Run `systemctl --user is-system-running`. Both `running` and `degraded` are fine.
4. Install the dependencies:
   ```bash
   sudo apt-get update
   sudo apt-get install -y tmux python3 git curl
   tmux -V            # needs 3.0 or later
   python3 --version  # needs 3.10 or later
   ```
5. Install Claude Code inside Ubuntu and sign in (even if it is already installed on Windows):
   ```bash
   curl -fsSL https://claude.ai/install.sh | bash
   ```
   **Close the Ubuntu window and open it again from the Start menu.** Run `which claude` (the path should start with `/home/`; if it starts with `/mnt/c/`, it is the wrong one), then run `claude`, follow the steps to sign in, and type `/exit` to leave.
6. Run the install command above. You should see `Registered with systemd --user (panel + Courier/Watchdog)` and, at the end, `Installation finished. Next steps:`. If it suggests running `loginctl enable-linger …`, run that command once as shown.
7. Close the Ubuntu window, open it again and run `hub web`. The panel opens in your Windows browser.

Notes:

- **Keep one Ubuntu window open; minimized is fine.** After you close them all, Windows soon stops the whole of Ubuntu, and the panel and sessions stop with it. After restarting the computer, open Ubuntu and wait half a minute before you run `hub web`.
- WSL has no system keyring by default, so API keys cannot be stored. Use a signed-in Claude Code or local ollama.
- `hub doctor` may report that `notify-send` is missing (no system notifications). That is normal and does not affect anything else.

## First use

1. Open THub (the DMG version sets up the panel automatically on first launch). If you installed from the command line, run `hub web`. It opens the panel with this computer's token. If you open the address directly, you are asked to go through `hub web`.
2. The first time, the Get started guide opens: give the project a name and choose a model to begin. A default project name and working directory are filled in automatically; when no provider is ready yet, the first step is the primary Connect a model button, and after connecting the guide returns automatically with that provider selected and your entries kept; when providers exist, a secondary Connect another model button remains. A signed-in Claude and local ollama can be selected right away; for other providers, paste an API key (this also needs the Claude Code command-line tool installed, but does not require a Claude subscription). If it does not return automatically, click Back to the guide in the list.
3. After the project is created, THub opens the project page with the Lead selected and the cursor in the bottom input box. Just say what you want done (the placeholder gives an example, such as building a budgeting web app).
4. When an agent needs your permission for something, the panel shows that it is waiting for you. **Read the command before you allow it.**

To create more projects later, click + New project on the home page and fill in the form; team templates and creating the directory automatically are under More options. To add providers, open More at the top right → Quick connect. If you pick a provider that is not connected yet in New agent, click Go to Quick connect there.

## Language

The panel supports 7 languages: Chinese, English, Japanese, Korean, German, French and Spanish. It follows your browser's language the first time and remembers it. You can change it in Settings. Commands follow the language saved when THub was installed:

```bash
hub config set lang en      # English
hub config set lang zh      # Chinese
hub config set lang ko      # Korean (also: ja, de, fr, es)
hub config set lang auto    # commands follow the system, the panel follows the browser
```

Installs upgraded from a version before 1.4.0 stay in Chinese until you change this.

## Key ideas

- **Project**: a goal plus a working directory, with its own tmux session `hub-<project>`.
- **Lead**: one per project; splits up the work, assigns it and reviews it.
- **Worker**: any other agent working in the project.
- **Chief**: optional; watches all your projects for you. Off by default; turn it on from the home page.
- **Courier**: a background program that delivers each message when its recipient is idle.
- **Watchdog**: reminds the Lead about work that is stuck or waiting for review.

## Common commands

```bash
hub web                          # open the panel
hub ui                           # run the panel service in the foreground
hub ls                           # sessions in this project and whether they are running
hub status --all                 # status of all projects
hub up [name]                    # start or resume sessions
hub attach                       # view sessions in tmux (Ctrl-b w switches windows)
hub send <name> "text"           # send a message to a session
hub task ls                      # task board
hub project new <name> --workdir <directory> [--mkdir] [--up]
hub provider ls                  # status of model providers
hub doctor                       # check for problems
hub version
```

`hub -p <project> ...` selects a project for one command. See `hub --help` for the full list.

### Choose the browser for the panel

```bash
hub web --browser Safari         # use Safari just this once
hub config set browser Safari    # always use Safari
hub config set browser default   # go back to the system default browser
```

You can choose `Safari`, `Chrome`, `Edge`, `Firefox`, `Opera` or `Arc`. If the name is unknown or the browser is not installed, you are told so and shown the available ones; another browser is never used silently. You can also choose it in the panel's Settings. If the browser you chose says the token has expired, go back to the system default browser and run `hub web` again.

## Where your data is

| What | Where |
|---|---|
| Everything | `~/tmuxhub` (change it with the environment variable `TMUXHUB_ROOT`) |
| Tasks, messages and logs of each project | `~/tmuxhub/projects/<project>/` |
| API keys | macOS Keychain / Linux system keyring; never written to logs or settings files |
| Panel token | `~/tmuxhub/.ui_token`; do not send it to anyone |

Temporary files go to the system's temporary directory. **Backups are off by default.**

Agents can write temporary files in `/tmp` without a prompt. To add other directories, list them in `~/tmuxhub/hooks.local.json`. **The file counts only if an administrator put it there** (owner root, mode 0644), so agents cannot widen the scope themselves. Replace the directory below with yours and run the whole command:

```bash
sudo sh -c 'echo "{\"temp_dirs\": [\"/your/temp/directory\"]}" > ~root/hooks.local.json &&
  install -o root -g wheel -m 0644 ~root/hooks.local.json "$1"' sh ~/tmuxhub/hooks.local.json   # on Linux, use root instead of wheel
```

Only absolute paths count. Paths that are too broad, such as the root or home directory, are ignored; `hub doctor` explains why and how to fix it.

## Moving from the old name, agenthub

This tool used to be called agenthub. Existing installs in `~/agenthub` upgrade and work as before (wherever this page says `~/tmuxhub`, read `~/agenthub`), and you do not have to change anything. To switch to the new name:

```bash
hub migrate-home --dry-run    # only list the steps; nothing is changed
hub migrate-home              # do it
```

It makes a backup first, then renames the whole directory and the background services. Running sessions do not need to be restarted, and the old path remains as a link that still works.

If any step fails, everything is put back automatically. If the power goes out or the process is killed halfway, run `hub migrate-home` again and it first restores the original state. The backup is in `~/tmuxhub-backup-<time>`. It contains your data (but not the token); delete it yourself once everything works.

Some internal names, such as the keychain service `agenthub` and the provider directories `~/.claude-agenthub-*`, keep the old name. This does not affect how tmuxhub works.

## Security

- The panel listens only on this computer (`127.0.0.1`), and every request is checked for the token. Do not forward the port to the internet.
- Agents can run commands on your computer. Confirming on your behalf is only an aid: check deletions, pushes and anything that needs higher privileges yourself before you agree.
- Editing files inside a project's working directory is allowed by default (you can turn this off in Settings).
- The confirmation rules are an extra layer of protection, **not system-level isolation**: an agent that can run scripts as the same system user may still be able to read files on this computer. If that worries you, use a separate system account or a virtual machine.
- Balance checks send a key only to that provider's official domain.

## Troubleshooting

- **The panel does not open**: in the DMG app, click Retry in the window first; it initializes again. If that still fails, run `hub doctor`. The port is recorded in `~/tmuxhub/.ui_port`; the panel installer/`hub ui` default is 8765, while the desktop shell reads the same `.ui_port` (checks `~/agenthub/.ui_port` too) and falls back to 8766 only when the file is missing or invalid.
- **Messages stay queued**: check first whether the recipient has been started. If the top of the panel says that messages are not being delivered, click that notice to recover. If the recipient is busy, the message waits until it is idle.
- **A new directory asks whether you trust it**: this is a Claude Code safety prompt. Choose to trust the folder in the panel.
- **An external drive cannot be read on a Mac**: go to System Settings → Privacy & Security → Full Disk Access and allow your terminal and python, or use a directory on the internal drive.
- Logs are in `~/tmuxhub/log/`.

## Stop or uninstall

Stop the background services first. On a Mac:

```bash
for n in local.tmuxhub local.tmuxhub-ui local.tmuxhub-deliverd \
         local.agenthub local.agenthub-ui local.agenthub-deliverd; do   # the last three are the names used by old installs
  launchctl unload ~/Library/LaunchAgents/$n.plist 2>/dev/null || true
  rm -f ~/Library/LaunchAgents/$n.plist
done
```

On Linux with `systemd --user`:

```bash
for n in tmuxhub tmuxhub-ui tmuxhub-deliverd agenthub agenthub-ui agenthub-deliverd; do   # the last three are the names used by old installs
  systemctl --user disable --now $n.service 2>/dev/null || true
  rm -f ~/.config/systemd/user/$n.service
done
systemctl --user daemon-reload
```

Without systemd: look up the process IDs in `~/tmuxhub/run/*.pid`, make sure their command lines point to this install, then `kill` them.

Then:

```bash
tmux list-sessions | grep '^hub-'        # for each one: tmux kill-session -t hub-<project>
readlink ~/.local/bin/hub                # make sure it points to ~/tmuxhub/hub before you delete it
rm -f ~/.local/bin/hub
```

If the installer added a line marked `# tmuxhub` (`# agenthub` in older versions) to `~/.zprofile`, `~/.bashrc` or `~/.profile`, delete that line. Delete the data directory `~/tmuxhub` yourself once you are sure you no longer need it. You can delete API keys from the system keychain or keyring under the service name `agenthub`.

## Contributing

```bash
export HUB_TEST_BASE=/tmp/agenthub-tmp   # required on a Mac; tests write and delete only in this directory
sh run_tests.sh
```

The tests use a fake keyring, fake network requests and fake command-line tools, and need no network connection. Browser tests need Chrome and node, and are skipped without them.

## Backup and restore drill

Important configuration and history live in `~/tmuxhub/` (including `projects.json`, `config.json`, `projects/<project>/tasks.json` and `state/task_snapshots/`, not counting API keys in the keychain). Back up locally before upgrades:

```bash
tar -czf ~/tmuxhub-backup-$(date +%Y%m%d).tar.gz \
  -C ~ tmuxhub/config.json tmuxhub/projects.json tmuxhub/projects
```

Restore drill (unpack to a temporary directory to check first; do not overwrite a running install):

```bash
mkdir -p /tmp/thub-restore-check
tar -xzf ~/tmuxhub-backup-YYYYMMDD.tar.gz -C /tmp/thub-restore-check
python3 -c 'import json,pathlib; print(len(json.loads(pathlib.Path("/tmp/thub-restore-check/tmuxhub/projects.json").read_text())))'
```

## License

[MIT](LICENSE)
