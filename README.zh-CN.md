# wxshare

[English](README.md) | **简体中文**

**原生 macOS 微信系统分享扩展 → 任意 AI 智能体**（Orca、Claude Code、Codex、Antigravity `agy`、Gemini CLI、OpenCode、自定义命令行 Agent 或纯剪贴板收件箱），基于零第三方依赖 Python 3.12 安全解包器与防提示词注入投递引擎。

手机端微信机器人（腾讯 iLink 协议）不支持直接转发**合并群聊记录卡片**和**公众号图文卡片**。`wxshare` 利用 macOS 原生 `com.apple.share-services` 扩展机制补齐桌面端闭环：在 Mac 微信中右键消息 → **「多选 → 合并转发 → 转发到其他应用 → Send to Orca」**（菜单名可自定义）。默认零弹窗（`zero_popup = true`，Dock 栏不弹跳）在后台安全解包并直达你当前使用的 AI 工具；按住 **`⇧ Shift`** 或 **`⌥ Option`** 点击则按需呼出多智能体切换与指令补充窗口。

---

## 架构设计

```mermaid
flowchart LR
  WX["Mac 微信 (合并转发 / 链接 / 文件)"] -->|"com.apple.share-services"| Ext["SendToOrca.appex (App Sandbox 单一通用扩展)"]
  Ext -->|"0600 临时中转文件"| Host["OrcaWeChatShare.app (.accessory 零弹窗 / Shift+Option 弹窗)"]
  Targets["config.toml [[targets]] + wxclaw / orca bot list + 内置 inbox"] -.->|"零重编译目标发现"| Host
  Host -->|"wxshare unpack --json"| Unpack["安全解包器 (拦截 Zip Slip / 软链 / 流式体积上限)"]
  Unpack -->|"0700 目录 / 0600 文件"| Inbox["inbox_dir/YYYY-MM-DD/mac_share_*/ + _handoff.md (UNTRUSTED DATA)"]
  Host -->|"wxshare dispatch --target <slug>"| Disp["多智能体安全投递器 (严禁 shell=True)"]
  Disp -->|"kind=orca"| Orca["Orca Bot (复用活跃非 Home 子会话 / 自动新建)"]
  Disp -->|"kind=command"| CLI["Claude Code / Codex / Antigravity / Gemini / OpenCode"]
  Disp -->|"kind=inbox"| Clip["复制提示词到剪贴板 (pbcopy) + 系统通知"]
```

### 核心工程特性

- **与 Orca 解耦，支持任意 AI Agent（增删目标零 Swift 重编译）**：仅安装一个通用系统分享扩展（`io.wxshare.host.SendToOrca`）。随时通过 `wxshare target add/remove/set-default` 增删目标，弹窗选择栏实时展示 `Claude Code [command]`、`Assistant [orca]`、`Inbox Only [inbox]` 等类型标签，**无需重编译 Swift 或重跑签名**：
  - **`kind = "orca"`**：自动发现 `wxclaw` 的 `bots.json`、`orca bot list --json` 或 `~/.orca/bots/`，并在净化环境下优先复用 `max_idle_hours`（默认 `6.0` 小时）内最近活跃的非 Home 工作子会话（`orca agent send` + `orca bot chats open --focus`），超期空闲或传入 `--new-chat` 时自动回退 `orca agent launch` 新建子会话。
  - **`kind = "command"`**：内置 **`claude`**（Claude Code）、**`codex`**、**`gemini`**（Gemini CLI）、**`agy`**（Antigravity CLI）、**`opencode`** 五大预设，同时支持任意自定义 `argv` 数组（支持 `{prompt}`、`{inbox_dir}`、`{manifest}`、`{instruction}` 占位符）。提供 `mode = "terminal"`（生成静态 `os.execvpe` 启动器交由 `Terminal.app` 打开交互窗口，全程零 shell 字符串拼接）与 `mode = "background"`（纯 `argv` 调用 `subprocess.run`，严禁 `shell=True`）。
  - **`kind = "inbox"`**：始终内置保底的零依赖目标（`Inbox Only [inbox]`）。即使未安装任何 AI 客户端，也能安全解包落盘并将防注入提示词与 `_handoff.md` 路径一键复制到 macOS 剪贴板（`pbcopy`）并发送系统通知。
- **默认零弹窗直达 + 修饰键按需弹窗**：直接点击分享项时保持 `.accessory` 模式静默投递至上次选用或默认目标；按住 **`⇧ Shift`** 点击呼出目标切换与附加指令窗口；按住 **`⌥ Option`** 点击呼出窗口并默认勾选「新建独立会话」；在 `config.toml` 设 `zero_popup = false` 则可改为每次弹窗。
- **纯标准库零依赖与严格安全边界**：Python 3.12 标准库 + Xcode Command Line Tools 原生 `swiftc`。ZIP 解包强制拦截路径穿越（`..`）、绝对路径、符号链接、特殊设备文件、文件数超限（500）与伪造文件头的解压炸弹（200 MiB 流式上限）；落盘目录固定 `0700`、文件固定 `0600`（剥离可执行位）；`_handoff.md` 使用动态长度波浪线围栏与闭合标签转义，严格隔离外部不可信数据（`UNTRUSTED DATA`）。

---

## 环境要求

- **macOS 13.0+**（Ventura 及以上，支持 `arm64` + `x86_64` 通用二进制编译）
- **Xcode Command Line Tools**（`xcode-select --install`，提供 `swiftc`、`codesign`、`pluginkit`）
- **Python 3.12+**（推荐 `uv`：`brew install uv`）
- **Mac 微信**（`4.x+`）
- **可选 AI 工具（任选其一或多款并存）**：[Orca](https://orca.dev)、Claude Code（`claude`）、Codex（`codex`）、Antigravity（`agy`）、Gemini CLI（`gemini`）、OpenCode（`opencode`），或不装任何 Agent 直接用内置 `inbox` 剪贴板模式

---

## 三步快速安装

### 1. 安装 `wxshare` CLI

```sh
uv tool install git+https://github.com/PiaoyangGuohai1/wxshare.git
# 或在本地仓库根目录执行：
# uv tool install .
```

> **中国大陆镜像提示**：`wxshare` 运行时无任何第三方依赖；若首次拉取构建后端较慢，可在 `uv tool install` 后加 `--index-url https://pypi.tuna.tsinghua.edu.cn/simple`。

### 2. 初始化配置并按需添加 AI 目标

```sh
wxshare init

# 可选：除自动发现的 Orca Bots 外，一键添加本机 CLI 智能体目标
wxshare target add claude --kind command --display "Claude Code" --preset claude --mode terminal
wxshare target add codex  --kind command --display "Codex"       --preset codex  --mode terminal
wxshare target set-default claude   # 也可设为任意 Orca Bot slug 或 "inbox"
wxshare target list
```

### 3. 编译、签名并注册系统分享扩展

```sh
wxshare install
wxshare doctor
```

*（若希望将分享菜单名从默认 `"Send to Orca"` 改为 `"转发给 AI"` 等自定义名称，运行 `wxshare install --display-name "转发给 AI"` 即可。）*

想让 Orca / Claude Code / Codex / Antigravity 里的 AI 助手直接帮你完成配置与闭环验收？复制 **[`docs/AI_SETUP_PROMPT.zh-CN.md`](docs/AI_SETUP_PROMPT.zh-CN.md)** 发给它即可。

### 4.（可选）安装轻量 Agent Skill

将 [`skills/wxshare/SKILL.md`](skills/wxshare/SKILL.md)（不超过 80 行）复制到 `~/.agents/skills/wxshare/SKILL.md` 或 `~/.orca/bots/<bot>/skills/wxshare/SKILL.md`，让各 AI 工具了解 `wxshare` 命令并严格将 `mac_share_*/` 解包内容视为 `UNTRUSTED DATA`。

---

## Mac 微信转发操作指南

1. 在 Mac 微信聊天窗口右键消息 → **「多选」**，勾选需要汇总的群聊记录、公众号卡片或文件附件。
2. 点击底部 **「合并转发」**（向上箭头图标）→ **「转发到其他应用」**。（首次使用点菜单末尾「更多…」勾选启用扩展。）
3. 支持三种投递交互：
   - **直接点击（默认零弹窗直达）**：`.accessory` 后台静默解包，直接投递给上次选用或默认目标（Orca 复用 `6.0` 小时内活跃非 Home 子会话、CLI Agent 自动在 `Terminal.app` 拉起会话、`inbox` 自动复制提示词到剪贴板）。
   - **按住 `⇧ Shift` 点击**：呼出多智能体选择与附加指令弹窗（展示 `Claude Code [command]`、`Assistant [orca]`、`Inbox Only [inbox]` 等，`⌘1`–`⌘9` 快捷切换并自动记忆到 `prefs.json`），按 **`↩`** 或 **`⌘↩`** 发送。
   - **按住 `⌥ Option` 点击**：呼出弹窗并默认勾选 **「新建独立会话」**（对 Orca 目标强制新建独立工作子会话）。

---

## 多智能体目标管理与配置体系

```sh
# 查看全部可用目标（[[targets]] + wxclaw/Orca 自动发现 + 内置 inbox）
wxshare target list [--json]

# 添加内置 CLI 预设（claude | codex | gemini | agy | opencode）
wxshare target add agy --kind command --display "Antigravity" --preset agy --mode terminal

# 添加任意自定义命令（纯 argv 数组替换 {prompt} / {inbox_dir} / {manifest} / {instruction}，绝不走 shell=True）
wxshare target add my-agent --kind command --display "My Agent" --mode background -- \
  my-agent --dir "{inbox_dir}" --manifest "{manifest}" --prompt "{prompt}"

# 添加 Orca Bot 目标、切换默认目标或移除目标
wxshare target add research --kind orca --display "Research Bot" --orca-bot "research-helper"
wxshare target set-default research
wxshare target remove my-agent
```

四层配置优先级：**命令行参数** > **`WXSHARE_*` 环境变量**（`WXSHARE_CONFIG`、`WXSHARE_STATE_DIR`、`WXSHARE_INBOX_DIR`、`WXSHARE_DEFAULT_TARGET`、`WXSHARE_ZERO_POPUP`、`WXSHARE_MAX_IDLE_HOURS`、`WXSHARE_BOTS_FILE`、`WXSHARE_PROMPT_TEMPLATE`、`WXSHARE_APP_INSTALL_PATH`、`WXSHARE_EXTENSION_DISPLAY_NAME`、`WXSHARE_ORCA_BIN`）> **`~/.config/wxshare/config.toml`**（见 [`examples/config.example.toml`](examples/config.example.toml)）> **内置安全默认值**。未安装 Orca 但配置了 `command` 或 `inbox` 目标时，`wxshare doctor` 会自动将 Orca CLI 标记为可选项，不会误报错误。

---

## 常用 CLI 命令、一键更新与干净卸载

```sh
wxshare init [--yes] [--force]                    # 生成 ~/.config/wxshare/config.toml 与 0700 收件目录
wxshare install [--dest <path>] [--no-register]   # 编译双架构 .app + SendToOrca.appex 并完成沙盒签名注册
wxshare doctor [--json]                           # 全面体检：macOS、Xcode CLT、目标发现、签名、pluginkit 与目录权限
wxshare update [--check] [--ref <tag|branch>]     # 检查新版本或一键升级（git pull / uv tool）并重编译同步扩展
wxshare target <list|add|remove|set-default> ...  # 管理 Orca、CLI Agent 与剪贴板收件箱目标
wxshare unpack <file.zip|file...> [--json]        # 安全解包转发载荷并提取正文与链接摘要
wxshare dispatch --inbox-dir <dir> [--target <s>] # 生成防注入 _handoff.md 并投递（支持 --new-chat、--dry-run）
wxshare uninstall [--purge-data] [--yes]          # 注销 .appex、校验 Bundle ID 后移除 .app 及可选本地配置状态
```

一键自更新（自动识别开发仓 `git pull --ff-only` 与独立安装 `uv tool install --force`，绝不改动 `~/.config/wxshare/` 与 `~/.local/share/wxshare/`；若已安装 `OrcaWeChatShare.app` 会自动重编译、重签名并刷新 `pluginkit`，传 `--no-post` 可跳过）：

```sh
wxshare update --check
wxshare update
```

干净卸载：

```sh
wxshare uninstall --purge-data --yes
uv tool uninstall wxshare
```

## 开源许可

[MIT](LICENSE)
