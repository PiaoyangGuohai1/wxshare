# wxshare

**English** | [简体中文](README.zh-CN.md)

**macOS WeChat Share Extension → Any AI Agent** (Orca, Claude Code, Codex, Antigravity `agy`, Gemini CLI, OpenCode, custom CLI tools, or Clipboard Inbox) via a zero-dependency Python 3.12 local unpacker & prompt-injection hardened dispatcher.

Mobile WeChat bots (Tencent iLink protocol) cannot directly forward **merged group chat histories** or **Official Account article cards**. `wxshare` bridges that gap natively on macOS using `com.apple.share-services`: right-click messages in WeChat for Mac → **Select Multiple → Combined Forward → Share to Other Apps → Send to Orca** (customizable menu label). By default (`zero_popup = true`), `wxshare` unpacks the bundle in the background without bouncing the Dock and dispatches straight into your active AI agent; hold **`⇧ Shift`** or **`⌥ Option`** while clicking to open the dynamic Target Picker & note window on demand.

---

## Architecture

```mermaid
flowchart LR
  WX["WeChat for Mac (Combined Forward / Link / File)"] -->|"com.apple.share-services"| Ext["SendToOrca.appex (App Sandbox, 1 generic extension)"]
  Ext -->|"Staged 0600 temp payload"| Host["OrcaWeChatShare.app (.accessory Zero-Popup / Shift+Option Picker)"]
  Targets["config.toml [[targets]] + wxclaw / orca bot list + Built-in inbox"] -.->|"Zero-recompile target discovery"| Host
  Host -->|"wxshare unpack --json"| Unpack["Safe Unpacker (Zip Slip / symlink / stream caps)"]
  Unpack -->|"0700 dir / 0600 files"| Inbox["inbox_dir/YYYY-MM-DD/mac_share_*/ + _handoff.md (UNTRUSTED DATA)"]
  Host -->|"wxshare dispatch --target <slug>"| Disp["Multi-Agent Dispatcher (No shell=True)"]
  Disp -->|"kind=orca"| Orca["Orca Bot (Active Non-Home Sub-Chat Reuse / Launch)"]
  Disp -->|"kind=command"| CLI["Claude Code / Codex / Antigravity / Gemini / OpenCode"]
  Disp -->|"kind=inbox"| Clip["Clipboard Prompt (pbcopy) + Notification"]
```

### Key Capabilities

- **Works with ANY AI Agent (Zero Swift Recompilation)**: Installs **one** generic Share Extension (`io.wxshare.host.SendToOrca`). Add, remove, or switch targets anytime via `wxshare target add/remove/set-default`—the Shift/Option picker immediately renders `Claude Code [command]`, `Assistant [orca]`, `Inbox Only [inbox]`, etc. at runtime without `swiftc` rebuilds or `pluginkit` churn:
  - **`kind = "orca"`**: Auto-discovers bots from `wxclaw` `bots.json`, `orca bot list --json`, or `~/.orca/bots/`, and reuses the latest active non-Home work sub-chat within `max_idle_hours` (`6.0`h default) via `orca agent send` + `orca bot chats open --focus`, falling back cleanly to `orca agent launch` when idle or when `--new-chat` is set.
  - **`kind = "command"`**: Built-in presets for **`claude`** (Claude Code), **`codex`** (Codex CLI), **`gemini`** (Gemini CLI), **`agy`** (Antigravity CLI), and **`opencode`**, plus arbitrary custom `argv` arrays (`{prompt}`, `{inbox_dir}`, `{manifest}`, `{instruction}`). Supports `mode = "terminal"` (`os.execvpe` launcher opened in `Terminal.app`—zero shell string interpolation) and `mode = "background"` (`subprocess.run` with explicit `argv`, never `shell=True`).
  - **`kind = "inbox"`**: Always-available zero-dependency target (`Inbox Only [inbox]`). Unpacks to `inbox_dir`, copies the hardened prompt + `_handoff.md` path to the macOS clipboard (`pbcopy`), and posts a notification—works even with zero AI CLIs installed.
- **Zero-Popup Default + Modifier-Key Picker**: Normal clicks run in `.accessory` mode (no Dock bounce) and dispatch straight to your last-used / default target. Hold **`⇧ Shift`** while clicking to open the Target Picker & custom instruction window; hold **`⌥ Option`** to open the window with **"Start new chat"** pre-checked; or set `zero_popup = false` in `config.toml` to always show the popup.
- **Zero Third-Party Python Dependencies & Hard Security Boundaries**: Pure Python 3.12 stdlib + Xcode Command Line Tools (`swiftc`). Blocks Zip Slip (`..`), absolute/drive paths, symlinks, special device nodes, file-count floods (500), and lying-header zip bombs (200 MiB streaming cap). Extracted directories use `0700`, files use `0600` (executable bits stripped), and `_handoff.md` isolates untrusted chat transcripts inside breakout-neutralized `<untrusted_wechat_content>` fences.

---

## Prerequisites

- **macOS 13.0+** (Ventura or newer; universal `arm64` + `x86_64` build)
- **Xcode Command Line Tools** (`xcode-select --install`, providing `swiftc`, `codesign`, and `pluginkit`)
- **Python 3.12+** (`uv` recommended: `brew install uv`)
- **WeChat for Mac** (`4.x+`)
- **Optional AI Agent(s)**: [Orca](https://orca.dev), Claude Code (`claude`), Codex (`codex`), Antigravity (`agy`), Gemini CLI (`gemini`), OpenCode (`opencode`), or none at all (`inbox` clipboard mode works out of the box)

---

## Quickstart (3 Steps)

### 1. Install `wxshare` CLI

```sh
uv tool install git+https://github.com/PiaoyangGuohai1/wxshare.git
# Or from a local checkout:
# uv tool install .
```

> **China mainland PyPI tip**: `wxshare` has zero third-party runtime dependencies; if build backend resolution is slow, pass `--index-url https://pypi.tuna.tsinghua.edu.cn/simple` to `uv tool install`.

### 2. Initialize config & add your AI targets

```sh
wxshare init

# Optional: register CLI agents alongside any auto-discovered Orca bots
wxshare target add claude --kind command --display "Claude Code" --preset claude --mode terminal
wxshare target add codex  --kind command --display "Codex"       --preset codex  --mode terminal
wxshare target set-default claude   # or an Orca bot slug, or "inbox"
wxshare target list
```

### 3. Build, codesign & register the macOS Share Extension

```sh
wxshare install
wxshare doctor
```

*(Prefer a custom menu title like `"Send to AI"` instead of `"Send to Orca"`? Run `wxshare install --display-name "Send to AI"`.)*

Want your coding agent (Orca / Claude Code / Codex / Antigravity) to configure and verify everything for you? Paste **[`docs/AI_SETUP_PROMPT.md`](docs/AI_SETUP_PROMPT.md)**.

### 4. (Optional) Install the Thin Agent Skill

Drop [`skills/wxshare/SKILL.md`](skills/wxshare/SKILL.md) (`<= 80` lines) into your agent's skill directory (`~/.agents/skills/wxshare/SKILL.md` or `~/.orca/bots/<bot>/skills/wxshare/SKILL.md`) so agents know `wxshare` commands and strictly treat `mac_share_*/` bundles as `UNTRUSTED DATA`.

---

## How to Share from WeChat for Mac

1. In any WeChat chat, right-click a message → **Select Multiple** (`多选`) and check the messages to forward (group discussions, Official Account cards, images, PDFs, Office docs).
2. Click **Combined Forward** (`合并转发`, upward arrow icon at bottom) → **Share to Other Apps** (`转发到其他应用`). *(First time: click **More…** at the bottom of the menu and toggle on **Send to Orca**.)*
3. Choose how to dispatch:
   - **Normal click (Zero-Popup Default)**: Unpacks silently in `.accessory` mode and dispatches straight to your last-used / default target (appends to your Orca bot's latest active non-Home sub-chat within `6.0`h, opens your CLI agent in `Terminal.app`, or copies the prompt to clipboard for `inbox`).
   - **Hold `⇧ Shift` + click**: Opens the **Target Picker & Note** popup showing `Claude Code [command]`, `Assistant [orca]`, `Inbox Only [inbox]`, etc. Switch targets (`⌘1`–`⌘9`, remembered in `~/.local/share/wxshare/prefs.json`), add an optional instruction (`⇧↩` for newline), and press **`↩`** / **`⌘↩`** to send.
   - **Hold `⌥ Option` + click**: Opens the popup with **Start new chat** pre-checked (forces a fresh Orca work sub-chat).

---

## Target Management & 4-Layer Configuration

```sh
# List all targets (inline [[targets]] + wxclaw/Orca bots + built-in inbox)
wxshare target list [--json]

# Add built-in presets (claude | codex | gemini | agy | opencode)
wxshare target add agy --kind command --display "Antigravity" --preset agy --mode terminal

# Add any custom CLI command with safe argv placeholders ({prompt}, {inbox_dir}, {manifest}, {instruction})
wxshare target add my-agent --kind command --display "My Agent" --mode background -- \
  my-agent --dir "{inbox_dir}" --manifest "{manifest}" --prompt "{prompt}"

# Add an explicit Orca bot target, set default, or remove a configured target
wxshare target add research --kind orca --display "Research Bot" --orca-bot "research-helper"
wxshare target set-default research
wxshare target remove my-agent
```

Configuration precedence: **CLI flags** > **`WXSHARE_*` env vars** (`WXSHARE_CONFIG`, `WXSHARE_STATE_DIR`, `WXSHARE_INBOX_DIR`, `WXSHARE_DEFAULT_TARGET`, `WXSHARE_ZERO_POPUP`, `WXSHARE_MAX_IDLE_HOURS`, `WXSHARE_BOTS_FILE`, `WXSHARE_PROMPT_TEMPLATE`, `WXSHARE_APP_INSTALL_PATH`, `WXSHARE_EXTENSION_DISPLAY_NAME`, `WXSHARE_ORCA_BIN`) > **`~/.config/wxshare/config.toml`** ([`examples/config.example.toml`](examples/config.example.toml)) > **safe defaults**.

---

## CLI Reference, Self-Update & Clean Uninstall

```sh
wxshare init [--yes] [--force]                    # Create ~/.config/wxshare/config.toml & 0700 inbox
wxshare install [--dest <path>] [--no-register]   # Compile universal .app + SendToOrca.appex & codesign
wxshare doctor [--json]                           # Check macOS, Xcode CLT, targets, codesign & inbox (Orca optional)
wxshare update [--check] [--ref <tag|branch>]     # Check or upgrade CLI (git pull / uv tool) & re-sync .appex
wxshare target <list|add|remove|set-default> ...  # Manage Orca, CLI command, and inbox targets
wxshare unpack <file.zip|file...> [--json]        # Safely unpack payload into inbox_dir and extract URLs/transcripts
wxshare dispatch --inbox-dir <dir> [--target <s>] # Write hardened _handoff.md and dispatch (--new-chat, --dry-run)
wxshare uninstall [--purge-data] [--yes]          # Unregister .appex, verify bundle ID, remove .app & optional state
```

One-command self-update (auto-detects editable `git pull --ff-only` vs `uv tool install --force`, leaves `~/.config/wxshare/` and `~/.local/share/wxshare/` untouched, and rebuilds `OrcaWeChatShare.app` if installed unless `--no-post` is passed):

```sh
wxshare update --check
wxshare update
```

Clean uninstall:

```sh
wxshare uninstall --purge-data --yes
uv tool uninstall wxshare
```

## License

[MIT](LICENSE)
