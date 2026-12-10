# wxshare

[English](README.md) | **简体中文**

**原生 macOS 微信系统分享扩展 + 手机云盘投递夹 → 任意 AI 智能体**（**最佳长期个人秘书方案推荐搭配 [Orca](https://github.com/stablyai/orca)**，亦支持零依赖直连 Claude Code、Codex、Antigravity `agy`、Gemini CLI、OpenCode、自定义命令行 Agent 或纯剪贴板收件箱），基于零第三方依赖 Python 3.12 安全解包器与防提示词注入投递引擎。

手机端微信机器人（腾讯 iLink 协议）不支持直接转发**合并群聊记录卡片**和**公众号图文卡片**。`wxshare` 同时打通桌面端与手机端闭环：
- **桌面端（Mac 微信）**：右键消息 → **「多选 → 合并转发 → 转发到其他应用 → Send to AI」**（菜单名可自定义）。默认零弹窗（`zero_popup = true`，`.accessory` 模式不弹跳 Dock）静默解包并直达当前 AI 工具；按住 **`⇧ Shift`** 或 **`⌥ Option`** 点击按需呼出多智能体切换与指令窗口。
- **手机端（iPhone / Android 微信）**：将导出的合并聊天记录（`聊天记录_YYYYMMDD_HHMMSS.zip`）或文件存入 iCloud Drive / 百度网盘同步夹 / Syncthing 目录，通过 `wxshare intake` 按需让 AI 读取或借助 macOS `launchd` `WatchPaths` 零常驻内存自动入库。

### 平台与环境要求一览（Platform × Prerequisites）

| 使用场景 | 系统平台 | 必需依赖 | 可选组件 |
|---|---|---|---|
| **Mac 微信系统分享菜单**（`wxshare install`） | macOS 13.0+（`arm64` / `x86_64`） | Python 3.12+、Xcode CLT（`xcode-select --install`）、Mac 微信 `4.x+` | Orca、`claude`、`codex`、`agy`、`gemini`、`opencode`（内置 `inbox` 剪贴板模式无需安装任何 Agent） |
| **手机云盘投递夹**（`wxshare intake`） | macOS / Linux | Python 3.12+、任意同步文件夹（iCloud Drive / Syncthing / 百度网盘） | `launchd` `WatchPaths`（[`io.wxshare.intake.plist.example`](examples/io.wxshare.intake.plist.example)）+ 两步 iOS 快捷指令 |
| **纯命令行解包与定期清理**（`unpack`、`inbox prune`） | macOS / Linux | 仅需 Python 3.12+ 标准库（无需 Swift 编译器） | [`wxkit`](https://github.com/PiaoyangGuohai1/wxkit)、[`xhskit`](https://github.com/PiaoyangGuohai1/xhskit) |

---

## 架构设计

```mermaid
flowchart LR
  WX["Mac 微信 (合并转发 / 链接 / 文件)"] -->|"com.apple.share-services"| Ext["SendToOrca.appex (App Sandbox 单一通用扩展)"]
  Ext -->|"0600 临时中转文件"| Host["OrcaWeChatShare.app (.accessory 零弹窗 / Shift+Option 弹窗)"]
  Mob["iPhone / Android 微信 (聊天记录_*.zip)"] -->|"iCloud / Syncthing 同步目录"| Intake["wxshare intake (自动跳过 .icloud / .part / 隐藏文件)"]
  Targets["config.toml [[targets]] + wxclaw / orca bot list + 内置 inbox"] -.->|"零重编译目标发现"| Host
  Host -->|"wxshare unpack --json"| Unpack["安全解包器 (拦截 Zip Slip / 软链 / 200 MiB 流式上限)"]
  Intake -->|"复用同一安全解包引擎"| Unpack
  Unpack -->|"0700 目录 / 0600 文件"| Inbox["inbox_dir/YYYY-MM-DD/{mac_share,mobile_drop}_*/ + _handoff.md"]
  Host -->|"wxshare dispatch --target <slug>"| Disp["多智能体安全投递器 (严禁 shell=True)"]
  Intake -.->|"--dispatch (可选自动投递)"| Disp
  Disp -->|"kind=orca"| Orca["Orca Bot (复用活跃非 Home 子会话 / 自动新建)"]
  Disp -->|"kind=command"| CLI["Claude Code / Codex / Antigravity / Gemini / OpenCode"]
  Disp -->|"kind=inbox"| Clip["复制提示词到剪贴板 (pbcopy) + 系统通知"]
```

### 核心工程特性

- **支持任意 AI Agent（增删目标零 Swift 重编译）**：仅安装一个通用系统分享扩展（`io.wxshare.host.SendToOrca`，默认菜单名 `"Send to AI"`，保持原有 Bundle ID 与已装环境 100% 兼容）。随时通过 `wxshare target add/remove/set-default` 增删目标，弹窗选择栏实时展示 `Claude Code [command]`、`Assistant [orca]`、`Inbox Only [inbox]`，**无需重编译 Swift 或重跑签名**：
  - **`kind = "orca"` *(最佳长期个人秘书方案)***：自动发现 `wxclaw` 的 `bots.json`、`orca bot list --json` 或 `~/.orca/bots/`，优先复用 `max_idle_hours`（默认 `6.0` 小时）内最近活跃的非 Home 工作子会话（`orca agent send` + `orca bot chats open --focus`），超期空闲或传入 `--new-chat` 时自动回退 `orca agent launch` 新建子会话。搭配 [Orca](https://github.com/stablyai/orca) 与 [`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw) 可在零 API Key 复用本机 `claude` / `codex` / `agy` 登录态的同时，获得单 CLI 原生缺失的 `SOUL.md` / `MEMORY.md` 长期个人记忆、多课题并行隔离与桌面看板无缝接力。
  - **`kind = "command"`**：内置 **`claude`**（Claude Code）、**`codex`**、**`gemini`**（Gemini CLI）、**`agy`**（Antigravity CLI）、**`opencode`** 五大预设及自定义 `argv` 数组（`{prompt}`、`{inbox_dir}`、`{manifest}`、`{instruction}`），支持 `mode = "terminal"`（静态 `os.execvpe` 启动器打开 `Terminal.app`）与 `mode = "background"`（纯 `argv` 调用 `subprocess.run`，绝不走 `shell=True`）。
  - **`kind = "inbox"`**：始终内置保底的零依赖目标（`Inbox Only [inbox]`），安全解包落盘并将提示词与 `_handoff.md` 路径复制到剪贴板（`pbcopy`）及发送系统通知。
- **链接精细分栏与本地配套工具路由提示**：在 `_summary.json` 与 `_handoff.md` 中将微信公众号链接（`mp.weixin.qq.com`）、小红书链接（`xiaohongshu.com`、`xhslink.com`、`xhslink.cn`、`rednote.com`）与其他普通网页链接独立分栏；仅当检测到本机已安装 [`wxkit`](https://github.com/PiaoyangGuohai1/wxkit) 或 [`xhskit`](https://github.com/PiaoyangGuohai1/xhskit) 时，在 `_handoff.md` 自动追加 1–3 行本地命令提示（公众号调 `wxkit fetch --save`、小红书趁 `xsec_token` 有效立即调 `xhskit fetch --save`、长图卡片调 `xhskit ocr`），`wxshare` 自身全程零网络请求。
- **纯标准库安全边界与隐私留存清理**：强制拦截路径穿越（`..`）、绝对路径、符号链接、特殊设备文件、文件数超限（500）与解压炸弹（200 MiB 流式上限）；落盘目录固定 `0700`、文件固定 `0600`（剥离可执行位）；`_handoff.md` 使用动态长度波浪线围栏隔离外部不可信数据（`UNTRUSTED DATA`）；支持 `wxshare inbox prune` 按天/小时清理过期隐私聊天目录。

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
# 若本机已安装 Orca（推荐最佳方案），wxshare 会开箱自动发现全部 Orca Bots，无需手动添加目标；
# 仅在直连独立命令行智能体时，按需添加以下 CLI 目标：
wxshare target add claude --kind command --display "Claude Code" --preset claude --mode terminal
wxshare target add codex  --kind command --display "Codex"       --preset codex  --mode terminal
wxshare target set-default <你的Orca-Bot名或claude>   # 也可设为 "inbox"
wxshare target list
```

### 3. 编译、签名并注册系统分享扩展

```sh
wxshare install
wxshare doctor
```

*（默认系统分享菜单名称为 `"Send to AI"`，底层 Bundle ID 保持 `io.wxshare.host.SendToOrca` 不变；如需自定义为 `"转发给 AI"` 或 `"Send to Orca"`，运行 `wxshare install --display-name "转发给 AI"` 即可。）*

想让 Orca / Claude Code / Codex / Antigravity 里的 AI 助手直接帮你完成配置与闭环验收？复制 **[`docs/AI_SETUP_PROMPT.zh-CN.md`](docs/AI_SETUP_PROMPT.zh-CN.md)** 发给它即可。

### 4.（可选）安装轻量 Agent Skill

将 [`skills/wxshare/SKILL.md`](skills/wxshare/SKILL.md)（不超过 80 行）复制到 `~/.agents/skills/wxshare/SKILL.md` 或 `~/.orca/bots/<bot>/skills/wxshare/SKILL.md`，让各 AI 工具掌握 `wxshare`（含手机云盘 `wxshare intake`）并严格将 `inbox_dir` 内容视为 `UNTRUSTED DATA`。

---

## 桌面端与手机端使用指南

### 桌面端：Mac 微信系统分享

1. 在 Mac 微信聊天窗口右键消息 → **「多选」**，勾选需要汇总的群聊记录、公众号卡片、小红书分享链接或文件附件。
2. 点击底部 **「合并转发」**（向上箭头图标）→ **「转发到其他应用」**。（首次使用点菜单末尾「更多…」勾选启用 **Send to AI**。）
3. 支持三种投递交互：
   - **直接点击（默认零弹窗直达）**：`.accessory` 后台静默解包，直接投递给上次选用或默认目标。
   - **按住 `⇧ Shift` 点击**：呼出多智能体选择与附加指令弹窗（`⌘1`–`⌘9` 切换目标，`⇧↩` 换行，`↩` / `⌘↩` 发送）。
   - **按住 `⌥ Option` 点击**：呼出弹窗并默认勾选 **「新建独立会话」**（对 Orca 目标强制新建独立工作子会话）。

### 手机端：iCloud / 云盘投递夹接入（`wxshare intake`）

iPhone 与 Android 微信支持将合并聊天记录通过系统分享导出为 `聊天记录_YYYYMMDD_HHMMSS.zip`。在 `~/.config/wxshare/config.toml` 配置 `drop_dir = "~/Library/Mobile Documents/com~apple~CloudDocs/WeChatDrops"`（或命令行直接传入目录）：

- **零守护进程模式（「丢进网盘 + 让 AI 处理」）**：手机端将 zip 存到 `iCloud Drive/WeChatDrops` 后，直接对电脑端 AI 说「帮我处理刚从手机丢进来的聊天记录包」。Agent 调用 `wxshare intake --json` 复用同一套防穿越解包引擎落盘至 `inbox_dir/YYYY-MM-DD/mobile_drop_<HHMMSS>_<id>/` 并生成 `_handoff.md`，自动跳过 `.icloud` / `.part` / `.tmp` 等未同步完占位文件，并将已处理的源文件移入该包 `_source/` 目录防止重复处理。
- **零空闲内存自动入库（`launchd` `WatchPaths`）**：参考 [`examples/io.wxshare.intake.plist.example`](examples/io.wxshare.intake.plist.example) 配置 macOS 原生目录监听，平时 `0` 内存占用，仅在同步目录有新文件落盘时触发 `wxshare intake`（加 `--dispatch --target <slug>` 可自动唤醒指定 Agent）。
- **两步 iOS 快捷指令技巧**：在 iPhone「快捷指令」新建指令：① **从共享表单接收「任意」输入** → ② **存储文件**至 `iCloud Drive/WeChatDrops`（关闭「询问存储位置」）。此后在手机微信点分享即可一键送达电脑收件流。

---

## 常用 CLI 命令、隐私清理、一键更新与干净卸载

```sh
wxshare init [--yes] [--force]                    # 生成 ~/.config/wxshare/config.toml 与 0700 收件目录
wxshare install [--dest <path>] [--no-register]   # 编译双架构 .app + SendToOrca.appex 并完成沙盒签名注册
wxshare doctor [--json]                           # 全面体检：macOS、Xcode CLT、目标发现、签名与收件箱包数/体积
wxshare update [--check] [--ref <tag|branch>]     # 检查新版本或一键升级（git pull / uv tool）并重编译同步扩展
wxshare target <list|add|remove|set-default> ...  # 管理 Orca、CLI Agent 与剪贴板收件箱目标
wxshare intake [drop_dir] [--dispatch] [--target <s>] [--instruction "<文本>"] [--keep-source] [--json]
wxshare inbox prune [--older-than 30d] [--dry-run] [--yes] [--json]  # 清理 inbox_dir 下过期解包目录
wxshare unpack <file.zip|file...> [--json]        # 安全解包转发载荷并分类提取公众号/小红书/其他链接
wxshare dispatch --inbox-dir <dir> [--target <s>] # 生成防注入 _handoff.md 并投递（支持 --new-chat、--dry-run）
wxshare uninstall [--purge-data] [--yes]          # 注销 .appex、校验 Bundle ID 后移除 .app 及可选本地配置状态
```

定期清理他人私聊记录与附件（桌面 `mac_share_*` 与手机 `mobile_drop_*` 共用同一生命周期，绝不触碰 `inbox_dir` 之外任何路径）：

```sh
wxshare inbox prune --older-than 30d --dry-run    # 预览超期解包目录与可释放磁盘空间
wxshare inbox prune --older-than 30d --yes        # 清理超过 30 天的解包目录（支持 <N>d / <N>h）
```

一键自更新与干净卸载：

```sh
wxshare update --check && wxshare update
wxshare uninstall --purge-data --yes && uv tool uninstall wxshare
```

---

## 配套开源工具矩阵

| 项目 | 定位 |
|---|---|
| **[`wxshare`](https://github.com/PiaoyangGuohai1/wxshare)** | Mac 微信原生系统分享扩展 + 手机云盘投递夹安全解包与多智能体投递器（本仓库） |
| **[`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw)** | 手机端微信 iLink 双向对话通道（带引用卡片硬门禁审批与共用 `bots.json`） |
| **[`wxkit`](https://github.com/PiaoyangGuohai1/wxkit)** | 微信公众号（`mp.weixin.qq.com`）干净 Markdown 归档与本地 SQLite FTS5 全文检索 |
| **[`xhskit`](https://github.com/PiaoyangGuohai1/xhskit)** | 小红书（`xiaohongshu.com` / `xhslink.com`）图文归档与 macOS 原生 Apple Vision 长图 OCR |

## 开源许可

[MIT](LICENSE)
