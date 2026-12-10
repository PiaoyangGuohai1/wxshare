# wxshare

**English** | [简体中文](README.zh-CN.md)

**macOS WeChat Share Extension + Mobile Cloud Drop → Any AI Agent** (**[Orca](https://github.com/stablyai/orca) recommended as the best long-term Personal Agent backend**, or zero-dependency direct dispatch to Claude Code, Codex, Antigravity `agy`, Gemini CLI, OpenCode, custom CLI tools, or Clipboard Inbox) via a zero-dependency Python 3.12 local unpacker & prompt-injection hardened dispatcher.

Mobile WeChat bots (Tencent iLink protocol) cannot directly forward **merged group chat histories** or **Official Account article cards**. `wxshare` closes both desktop and mobile gaps:
- **Desktop (WeChat for Mac)**: Right-click messages → **Select Multiple → Combined Forward → Share to Other Apps → Send to AI** (customizable menu label). By default (`zero_popup = true`), `wxshare` unpacks in `.accessory` mode (no Dock bounce) and dispatches straight to your active AI target; hold **`⇧ Shift`** or **`⌥ Option`** while clicking to open the Target Picker & note window on demand.
- **Mobile (iPhone / Android WeChat)**: Export merged chat histories (`聊天记录_YYYYMMDD_HHMMSS.zip`) or files to an iCloud Drive / Baidu Netdisk Sync / Syncthing folder and run `wxshare intake` (on demand by asking your AI, or zero-idle-RAM via macOS `launchd` `WatchPaths`).

### Platform × Prerequisites

| Workflow | Platform | Required | Optional |
|---|---|---|---|
| **Desktop Share Menu** (`wxshare install`) | macOS 13.0+ (`arm64` / `x86_64`) | Python 3.12+, Xcode CLT (`xcode-select --install`), WeChat for Mac `4.x+` | Orca, `claude`, `codex`, `agy`, `gemini`, `opencode` (`inbox` clipboard mode needs zero agents) |
| **Mobile Cloud Drop** (`wxshare intake`) | macOS / Linux | Python 3.12+, any synced folder (iCloud Drive, Syncthing, Baidu Netdisk) | `launchd` `WatchPaths` ([`io.wxshare.intake.plist.example`](examples/io.wxshare.intake.plist.example)) + 2-step iOS Shortcut |
| **CLI Unpack & Retention** (`unpack`, `inbox prune`) | macOS / Linux | Python 3.12+ stdlib only (no Swift compiler required) | [`wxkit`](https://github.com/PiaoyangGuohai1/wxkit), [`xhskit`](https://github.com/PiaoyangGuohai1/xhskit) |

---

## Architecture

```mermaid
flowchart LR
  WX["WeChat for Mac (Combined Forward / Link / File)"] -->|"com.apple.share-services"| Ext["SendToOrca.appex (App Sandbox, 1 generic extension)"]
  Ext -->|"Staged 0600 temp payload"| Host["OrcaWeChatShare.app (.accessory Zero-Popup / Shift+Option Picker)"]
  Mob["iPhone / Android WeChat (聊天记录_*.zip)"] -->|"iCloud / Syncthing Drop Folder"| Intake["wxshare intake (skips .icloud / .part / dotfiles)"]
  Targets["config.toml [[targets]] + wxclaw / orca bot list + Built-in inbox"] -.->|"Zero-recompile target discovery"| Host
  Host -->|"wxshare unpack --json"| Unpack["Safe Unpacker (Zip Slip / symlink / 200 MiB stream cap)"]
  Intake -->|"Same unpack engine"| Unpack
  Unpack -->|"0700 dir / 0600 files"| Inbox["inbox_dir/YYYY-MM-DD/{mac_share,mobile_drop}_*/ + _handoff.md"]
  Host -->|"wxshare dispatch --target <slug>"| Disp["Multi-Agent Dispatcher (No shell=True)"]
  Intake -.->|"--dispatch (optional)"| Disp
  Disp -->|"kind=orca"| Orca["Orca Bot (Active Non-Home Sub-Chat Reuse / Launch)"]
  Disp -->|"kind=command"| CLI["Claude Code / Codex / Antigravity / Gemini / OpenCode"]
  Disp -->|"kind=inbox"| Clip["Clipboard Prompt (pbcopy) + Notification"]
```

### Key Capabilities

- **Works with ANY AI Agent (Zero Swift Recompilation)**: Installs **one** generic Share Extension (`io.wxshare.host.SendToOrca`, default menu title `"Send to AI"`). Add, remove, or switch targets anytime via `wxshare target add/remove/set-default`—the Shift/Option picker immediately renders `Claude Code [command]`, `Assistant [orca]`, `Inbox Only [inbox]`, etc. without `swiftc` rebuilds or `pluginkit` churn:
  - **`kind = "orca"` *(Recommended best setup for a Personal Agent)***: Auto-discovers bots from `wxclaw` `bots.json`, `orca bot list --json`, or `~/.orca/bots/`, and reuses the latest active non-Home work sub-chat within `max_idle_hours` (`6.0`h default) via `orca agent send` + `orca bot chats open --focus`, falling back cleanly to `orca agent launch` when idle or when `--new-chat` is set. Pairing with [Orca](https://github.com/stablyai/orca) and [`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw) reuses your signed-in `claude` / `codex` / `agy` subscriptions with zero API keys while adding structured `SOUL.md` / `MEMORY.md` personal memory, multi-topic isolation, and desktop board continuity.
  - **`kind = "command"`**: Built-in presets for **`claude`** (Claude Code), **`codex`** (Codex CLI), **`gemini`** (Gemini CLI), **`agy`** (Antigravity CLI), and **`opencode`**, plus arbitrary custom `argv` arrays (`{prompt}`, `{inbox_dir}`, `{manifest}`, `{instruction}`). Supports `mode = "terminal"` (`os.execvpe` launcher opened in `Terminal.app`—zero shell string interpolation) and `mode = "background"` (`subprocess.run` with explicit `argv`, never `shell=True`).
  - **`kind = "inbox"`**: Always-available zero-dependency target (`Inbox Only [inbox]`). Unpacks to `inbox_dir`, copies the hardened prompt + `_handoff.md` path to the macOS clipboard (`pbcopy`), and posts a notification.
- **URL Classification & Companion Suite Hints**: Separates WeChat Official Account articles (`mp.weixin.qq.com`), Xiaohongshu links (`xiaohongshu.com`, `xhslink.com`, `xhslink.cn`, `rednote.com`), and other URLs in `_summary.json` and `_handoff.md`. When [`wxkit`](https://github.com/PiaoyangGuohai1/wxkit) or [`xhskit`](https://github.com/PiaoyangGuohai1/xhskit) is detected on `PATH` / `~/.local/bin`, `_handoff.md` appends concise 1–3 line local tool hints (`wxkit fetch --save`, `xhskit fetch --save` before `xsec_token` expires, `xhskit ocr`) without auto-fetching URLs inside `wxshare`.
- **Zero Third-Party Python Dependencies, Hard Security & Retention Hygiene**: Pure Python 3.12 stdlib + Xcode CLT. Blocks Zip Slip (`..`), absolute/drive paths, symlinks, special device nodes, file-count floods (500), and lying-header zip bombs (200 MiB streaming cap). Extracted directories use `0700`, files use `0600` (executable bits stripped), `_handoff.md` isolates untrusted transcripts inside breakout-neutralized `<untrusted_wechat_content>` fences, and `wxshare inbox prune` cleans up aged shares from `inbox_dir`.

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
# If Orca is installed (recommended best setup), all Orca bots are auto-discovered out of the box.
# Optional — register standalone CLI agents when running without Orca (or alongside it):
wxshare target add claude --kind command --display "Claude Code" --preset claude --mode terminal
wxshare target add codex  --kind command --display "Codex"       --preset codex  --mode terminal
wxshare target set-default <your-orca-bot-or-claude>   # or "inbox"
wxshare target list
```

### 3. Build, codesign & register the macOS Share Extension

```sh
wxshare install
wxshare doctor
```

*(Default Share menu label is `"Send to AI"`, while bundle IDs stay `io.wxshare.host.SendToOrca` for seamless upgrades. Pass `wxshare install --display-name "Send to Orca"` to customize.)*

Want your coding agent (Orca / Claude Code / Codex / Antigravity) to configure and verify everything for you? Paste **[`docs/AI_SETUP_PROMPT.md`](docs/AI_SETUP_PROMPT.md)**.

### 4. (Optional) Install the Thin Agent Skill

Drop [`skills/wxshare/SKILL.md`](skills/wxshare/SKILL.md) (`<= 80` lines) into `~/.agents/skills/wxshare/SKILL.md` (or `~/.orca/bots/<bot>/skills/wxshare/SKILL.md`) so agents know `wxshare` commands (including `wxshare intake` for mobile drops) and strictly treat `inbox_dir` bundles as `UNTRUSTED DATA`.

---

## Desktop & Mobile Workflows

### Desktop: Share from WeChat for Mac

1. Right-click a message → **Select Multiple** (`多选`) and check messages to forward (group discussions, Official Account cards, Xiaohongshu links, images, PDFs, Office docs).
2. Click **Combined Forward** (`合并转发`, upward arrow icon at bottom) → **Share to Other Apps** (`转发到其他应用`). *(First time: click **More…** and toggle on **Send to AI**.)*
3. Choose how to dispatch:
   - **Normal click (Zero-Popup Default)**: Unpacks silently in `.accessory` mode and dispatches straight to your last-used / default target.
   - **Hold `⇧ Shift` + click**: Opens the **Target Picker & Note** popup (`⌘1`–`⌘9` switches targets, `⇧↩` inserts newline, `↩` / `⌘↩` sends).
   - **Hold `⌥ Option` + click**: Opens the popup with **Start new chat** pre-checked (forces a fresh Orca work sub-chat).

### Mobile: Cloud / iCloud Drop-Folder Intake (`wxshare intake`)

iPhone and Android WeChat can export merged chat records as `聊天记录_YYYYMMDD_HHMMSS.zip` via the system Share Sheet. Set `drop_dir = "~/Library/Mobile Documents/com~apple~CloudDocs/WeChatDrops"` in `~/.config/wxshare/config.toml` (or pass the path directly):

- **Zero-daemon ("Drop + Ask Your AI")**: Save the zip from your phone to `iCloud Drive/WeChatDrops`, then tell your desktop AI *"process the chat zip I just dropped"*. Your agent runs `wxshare intake --json`, which safely unpacks into `inbox_dir/YYYY-MM-DD/mobile_drop_<HHMMSS>_<id>/`, generates `_handoff.md`, ignores `.icloud` / `.part` / `.tmp` / dotfiles, and moves the processed zip into `_source/` so it is never re-processed.
- **Zero-idle-RAM automatic intake (`launchd` `WatchPaths`)**: Install [`examples/io.wxshare.intake.plist.example`](examples/io.wxshare.intake.plist.example) so macOS `launchd` wakes `wxshare intake` only when files land in `WeChatDrops` (`0` RAM when idle; add `--dispatch --target <slug>` to auto-route to an agent).
- **2-Step iOS Shortcut tip**: In iOS **Shortcuts**, create a shortcut with: (1) **Receive Any input from Share Sheet**, (2) **Save File** to `iCloud Drive/WeChatDrops` (*Ask Where to Save* off). Exporting from iPhone WeChat then takes one tap.

---

## CLI Reference, Retention Hygiene, Update & Uninstall

```sh
wxshare init [--yes] [--force]                    # Create ~/.config/wxshare/config.toml & 0700 inbox
wxshare install [--dest <path>] [--no-register]   # Compile universal .app + SendToOrca.appex & codesign
wxshare doctor [--json]                           # Check macOS, Xcode CLT, targets, codesign & inbox count/size
wxshare update [--check] [--ref <tag|branch>]     # Check or upgrade CLI (git pull / uv tool) & re-sync .appex
wxshare target <list|add|remove|set-default> ...  # Manage Orca, CLI command, and inbox targets
wxshare intake [drop_dir] [--dispatch] [--target <s>] [--instruction "<text>"] [--keep-source] [--json]
wxshare inbox prune [--older-than 30d] [--dry-run] [--yes] [--json]  # Prune old shares inside inbox_dir
wxshare unpack <file.zip|file...> [--json]        # Safely unpack payload into inbox_dir and classify URLs
wxshare dispatch --inbox-dir <dir> [--target <s>] # Write hardened _handoff.md and dispatch (--new-chat, --dry-run)
wxshare uninstall [--purge-data] [--yes]          # Unregister .appex, verify bundle ID, remove .app & optional state
```

Privacy & disk retention (`mac_share_*` and `mobile_drop_*` share one `inbox_dir` lifecycle):

```sh
wxshare inbox prune --older-than 30d --dry-run    # Preview aged share directories & reclaimable space
wxshare inbox prune --older-than 30d --yes        # Delete unpacked shares older than 30d (supports <N>d / <N>h)
```

One-command self-update & clean uninstall:

```sh
wxshare update --check && wxshare update
wxshare uninstall --purge-data --yes && uv tool uninstall wxshare
```

---

## Companion Open-Source Suite

| Project | Role |
|---|---|
| **[`wxshare`](https://github.com/PiaoyangGuohai1/wxshare)** | macOS WeChat Share Extension + mobile cloud-drop unpacker & multi-agent dispatcher (this repo) |
| **[`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw)** | Two-way mobile WeChat iLink bridge with quote-to-approve hard gates & shared `bots.json` |
| **[`wxkit`](https://github.com/PiaoyangGuohai1/wxkit)** | WeChat Official Account (`mp.weixin.qq.com`) clean Markdown archiver & local SQLite FTS5 search |
| **[`xhskit`](https://github.com/PiaoyangGuohai1/xhskit)** | Xiaohongshu (`xiaohongshu.com` / `xhslink.com`) note archiver & native Apple Vision long-image OCR |

## License

[MIT](LICENSE)
