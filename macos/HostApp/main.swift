import AppKit
import Foundation

struct BotOption: Decodable {
    let slug: String
    let display: String
    let kind: String?
    let orca_target: String?

    var resolvedKind: String {
        let trimmed = (kind ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return trimmed.isEmpty ? "orca" : trimmed
    }

    var pickerLabel: String {
        "\(display) [\(resolvedKind)]"
    }
}

struct AttachmentEntry: Decodable {
    let rel_path: String
    let abs_path: String
    let size_bytes: Int?
    let size_human: String?
}

struct UnpackSummary: Decodable {
    let title: String
    let inbox_dir: String
    let transcript_files: [String]
    let transcript_line_count: Int
    let wechat_article_urls: [String]
    let xiaohongshu_urls: [String]?
    let other_urls: [String]
    let attachment_paths: [String]
    let attachments: [AttachmentEntry]?
    let preview_text: String
    let targets: [BotOption]?
    let default_target: String?
    let bots: [BotOption]?
    let bots_source: String?
    let bots_configured: Bool?
    let default_bot: String?
    let state_dir: String?
    let zero_popup: Bool?
}

private struct BotsCommandOutput: Decodable {
    let targets: [BotOption]?
    let default_target: String?
    let bots: [BotOption]?
    let source: String?
    let bots_configured: Bool?
    let default_bot: String?
    let state_dir: String?
    let zero_popup: Bool?
}

private struct DispatchResponse: Decodable {
    let ok: Bool?
    let target_kind: String?
    let mode: String?
    let chat_id: String?
    let bot_slug: String?
    let bot_display: String?
}

private struct SubprocessResult {
    let status: Int32
    let stdout: Data
    let stderr: Data
}

private enum L10n {
    static let isChinese: Bool = {
        guard let first = Locale.preferredLanguages.first?.lowercased() else { return false }
        return first.hasPrefix("zh")
    }()

    static var windowTitlePrefix: String { isChinese ? "微信转发 — " : "Send Share — " }
    static var sendToLabel: String { isChinese ? "发送至：" : "Send to:" }
    static var openInboxTitle: String { isChinese ? "打开收件夹" : "Open Inbox" }
    static var badgeTitle: String { isChinese ? "已解包微信转发内容" : "WeChat Share Unpacked" }
    static var promptHeader: String { isChinese ? "处理指令（可选）：" : "Instruction (optional):" }
    static var startNewChatTitle: String { isChinese ? "新建独立会话" : "Start new chat" }
    static var startNewChatTooltip: String {
        isChinese
            ? "（Orca 专属）勾选后强制新建独立工作子会话；不勾选则优先复用该 Bot 最近活跃的非 Home 工作子会话"
            : "(Orca targets) Force a new work sub-chat instead of reusing the latest active non-Home sub-chat"
    }
    static var promptPlaceholder: String {
        isChinese
            ? "输入附加指令（留空则使用默认总结模板）。按 ↩ 或 ⌘↩ 立即发送，⇧↩ 换行，Esc 取消"
            : "Optional note (leave empty for default template). Press ↩ or ⌘↩ to send, ⇧↩ for newline, Esc to cancel"
    }
    static var footerHint: String {
        isChinese ? "按 ↩ / ⌘↩ 立即发送，⌘1–⌘9 切换目标，Esc 取消" : "Press ↩ / ⌘↩ to send, ⌘1–⌘9 to switch target, Esc to cancel"
    }
    static var cancelButton: String { isChinese ? "取消 (Esc)" : "Cancel (Esc)" }
    static var sendingButton: String { isChinese ? "发送中..." : "Sending..." }
    static var sendFailedHint: String { isChinese ? "发送失败，请重试或按 Esc 取消" : "Send failed — retry or press Esc" }
    static var sendFailedAlertTitle: String { isChinese ? "转发投递失败" : "Failed to Dispatch Share" }
    static var okButton: String { isChinese ? "确定" : "OK" }
    static var closeButton: String { isChinese ? "关闭" : "Close" }

    static func sendButtonTitle(botDisplay: String) -> String {
        isChinese ? "发送给 \(botDisplay) (↩)" : "Send to \(botDisplay) (↩)"
    }

    static func sendingStatus(botDisplay: String) -> String {
        isChinese ? "正在发送给 \(botDisplay)..." : "Sending to \(botDisplay)..."
    }

    static func notificationTitle(botDisplay: String, targetKind: String = "orca") -> String {
        if targetKind == "inbox" {
            return isChinese ? "已存入收件箱并复制提示词" : "Saved to Inbox & Copied Prompt"
        }
        return isChinese ? "已发送至 \(botDisplay)" : "Sent to \(botDisplay)"
    }

    static func preservedInboxNote(inboxDir: String) -> String {
        isChinese
            ? "本地解包文件已安全保留在：\n\(inboxDir)"
            : "Unpacked files remain safely stored in:\n\(inboxDir)"
    }
}

private let kOrcaAppPath = "/Applications/Orca.app"
private let kLastBotDefaultsKey = "lastSelectedBotSlug"

private func resolveWxshareBinary() -> String {
    let env = ProcessInfo.processInfo.environment
    if let custom = env["WXSHARE_BIN"], !custom.isEmpty, FileManager.default.isExecutableFile(atPath: custom) {
        return custom
    }
    let candidates = [
        "\(NSHomeDirectory())/.local/bin/wxshare",
        "/opt/homebrew/bin/wxshare",
        "/usr/local/bin/wxshare",
    ]
    for path in candidates where FileManager.default.isExecutableFile(atPath: path) {
        return path
    }
    if let bundled = Bundle.main.object(forInfoDictionaryKey: "WXShareCLIPath") as? String,
       !bundled.isEmpty,
       FileManager.default.isExecutableFile(atPath: bundled) {
        return bundled
    }
    return "\(NSHomeDirectory())/.local/bin/wxshare"
}

private func isTemporaryStagingFile(_ path: String) -> Bool {
    if path.contains("/Library/Containers/") && path.contains("/Data/tmp/") {
        return true
    }
    let tmp = NSTemporaryDirectory()
    if !tmp.isEmpty && path.hasPrefix(tmp) {
        return true
    }
    if path.hasPrefix("/private/tmp/") || path.hasPrefix("/tmp/") {
        return true
    }
    return false
}

private func defaultStateDirPath(overridePath: String?) -> String {
    if let overridePath = overridePath, !overridePath.isEmpty {
        return (overridePath as NSString).expandingTildeInPath
    }
    let env = ProcessInfo.processInfo.environment
    if let envState = env["WXSHARE_STATE_DIR"], !envState.isEmpty {
        return (envState as NSString).expandingTildeInPath
    }
    return "\(NSHomeDirectory())/.local/share/wxshare"
}

private func readLastBotFromPrefsFile(stateDir: String?) -> String? {
    let dirPath = defaultStateDirPath(overridePath: stateDir)
    let prefsURL = URL(fileURLWithPath: dirPath).appendingPathComponent("prefs.json")
    guard let data = try? Data(contentsOf: prefsURL),
          let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let slug = obj["last_bot"] as? String,
          !slug.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        return nil
    }
    return slug.trimmingCharacters(in: .whitespacesAndNewlines)
}

private func saveLastBotPreference(slug: String, stateDir: String?) {
    UserDefaults.standard.set(slug, forKey: kLastBotDefaultsKey)
    let dirPath = defaultStateDirPath(overridePath: stateDir)
    let dirURL = URL(fileURLWithPath: dirPath, isDirectory: true)
    try? FileManager.default.createDirectory(at: dirURL, withIntermediateDirectories: true)
    try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: dirURL.path)

    let prefsURL = dirURL.appendingPathComponent("prefs.json")
    var dict: [String: Any] = [:]
    if let existingData = try? Data(contentsOf: prefsURL),
       let existingObj = try? JSONSerialization.jsonObject(with: existingData) as? [String: Any] {
        dict = existingObj
    }
    dict["last_bot"] = slug
    if let outData = try? JSONSerialization.data(withJSONObject: dict, options: [.prettyPrinted, .sortedKeys]) {
        try? outData.write(to: prefsURL, options: .atomic)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: prefsURL.path)
    }
}

private func resolveEnvZeroPopupDefault() -> Bool {
    let env = ProcessInfo.processInfo.environment
    guard let raw = env["WXSHARE_ZERO_POPUP"]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
          !raw.isEmpty else {
        return true
    }
    if ["0", "false", "no", "off"].contains(raw) {
        return false
    }
    return true
}

private func runSubprocess(executable: String, arguments: [String]) throws -> SubprocessResult {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: executable)
    proc.arguments = arguments

    let outPipe = Pipe()
    let errPipe = Pipe()
    proc.standardOutput = outPipe
    proc.standardError = errPipe

    try proc.run()

    var outData = Data()
    var errData = Data()
    let group = DispatchGroup()

    group.enter()
    DispatchQueue.global(qos: .userInitiated).async {
        outData = outPipe.fileHandleForReading.readDataToEndOfFile()
        group.leave()
    }

    group.enter()
    DispatchQueue.global(qos: .userInitiated).async {
        errData = errPipe.fileHandleForReading.readDataToEndOfFile()
        group.leave()
    }

    group.wait()
    proc.waitUntilExit()
    return SubprocessResult(status: proc.terminationStatus, stdout: outData, stderr: errData)
}

private func extractProcessErrorMessage(_ res: SubprocessResult) -> String {
    let errStr = String(data: res.stderr, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    if !errStr.isEmpty {
        return errStr
    }
    let outStr = String(data: res.stdout, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    if !outStr.isEmpty {
        return outStr
    }
    return L10n.isChinese ? "退出码 \(res.status)" : "exit code \(res.status)"
}

private func activateOrcaApplication(completion: @escaping () -> Void) {
    let orcaURL = URL(fileURLWithPath: kOrcaAppPath)
    guard FileManager.default.fileExists(atPath: orcaURL.path) else {
        completion()
        return
    }

    let config = NSWorkspace.OpenConfiguration()
    config.activates = true
    config.promptsUserIfNeeded = false

    var didFinish = false
    let finishOnce = {
        if !didFinish {
            didFinish = true
            completion()
        }
    }

    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
        finishOnce()
    }

    NSWorkspace.shared.openApplication(at: orcaURL, configuration: config) { _, _ in
        DispatchQueue.main.async {
            finishOnce()
        }
    }
}

private func discoverBotsFallbackFromFiles() -> (bots: [BotOption], configured: Bool) {
    let inboxFallback = BotOption(slug: "inbox", display: "Inbox Only", kind: "inbox", orca_target: nil)
    let candidates = [
        "\(NSHomeDirectory())/.config/wxclaw/bots.json",
        "\(NSHomeDirectory())/.local/share/wxclaw/bots.json",
        "\(NSHomeDirectory())/.config/wxshare/bots.json",
    ]
    for path in candidates where FileManager.default.fileExists(atPath: path) {
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            continue
        }
        let entriesMap = (root["bots"] as? [String: Any]) ?? root
        var parsed: [BotOption] = []
        for key in entriesMap.keys.sorted() where key != "replace_defaults" {
            guard let item = entriesMap[key] as? [String: Any] else { continue }
            if (item["wxshare"] as? Bool) == false || (item["enabled"] as? Bool) == false {
                continue
            }
            let display = (item["display"] as? String) ?? key
            let target = (item["orca_target"] as? String) ?? "bot:\(display)"
            parsed.append(BotOption(slug: key.lowercased(), display: display, kind: "orca", orca_target: target))
        }
        if !parsed.isEmpty {
            parsed.append(inboxFallback)
            return (parsed, true)
        }
    }
    return ([inboxFallback], true)
}

private func fetchBotsViaCLI(
    wxshareBin: String
) -> (bots: [BotOption], configured: Bool, defaultBot: String?, stateDir: String?, zeroPopup: Bool?) {
    if FileManager.default.isExecutableFile(atPath: wxshareBin) {
        for subcmd in [["target", "list", "--json"], ["bots", "--json"]] {
            if let res = try? runSubprocess(executable: wxshareBin, arguments: subcmd),
               res.status == 0,
               let decoded = try? JSONDecoder().decode(BotsCommandOutput.self, from: res.stdout) {
                let list = decoded.targets ?? decoded.bots ?? []
                if !list.isEmpty {
                    let configured = decoded.bots_configured ?? true
                    let defSlug = decoded.default_target ?? decoded.default_bot
                    return (list, configured, defSlug, decoded.state_dir, decoded.zero_popup)
                }
            }
        }
    }
    let fileFallback = discoverBotsFallbackFromFiles()
    return (fileFallback.bots, fileFallback.configured, nil, nil, nil)
}

private func selectInitialBotIndex(
    bots: [BotOption],
    summaryDefaultBot: String?,
    stateDir: String?
) -> Int {
    guard !bots.isEmpty else { return 0 }
    let candidates: [String?] = [
        readLastBotFromPrefsFile(stateDir: stateDir),
        UserDefaults.standard.string(forKey: kLastBotDefaultsKey),
        summaryDefaultBot,
    ]
    for cand in candidates {
        guard let slug = cand?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(), !slug.isEmpty else {
            continue
        }
        if let idx = bots.firstIndex(where: { $0.slug.lowercased() == slug }) {
            return idx
        }
    }
    return 0
}

private func resolveDirectTargetBot(
    bots: [BotOption],
    botsConfigured: Bool,
    summaryDefaultBot: String?,
    stateDir: String?
) -> BotOption? {
    guard botsConfigured, !bots.isEmpty else {
        return nil
    }
    let idx = selectInitialBotIndex(
        bots: bots,
        summaryDefaultBot: summaryDefaultBot,
        stateDir: stateDir
    )
    return bots[min(max(0, idx), bots.count - 1)]
}

private func postUserNotification(title: String, body: String) {
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
    proc.arguments = [
        "-e", "on run argv",
        "-e", "display notification (item 1 of argv) with title (item 2 of argv)",
        "-e", "end run",
        "--",
        body,
        title,
    ]
    proc.standardOutput = Pipe()
    proc.standardError = Pipe()
    try? proc.run()
    proc.waitUntilExit()
}

private func formatByteSize(_ bytes: Int64) -> String {
    if bytes < 1024 {
        return "\(max(0, bytes)) B"
    }
    let formatter = ByteCountFormatter()
    formatter.allowedUnits = [.useKB, .useMB, .useGB]
    formatter.countStyle = .file
    return formatter.string(fromByteCount: bytes)
}

private func buildAttachmentLine(from summary: UnpackSummary) -> String {
    var items: [(name: String, size: String)] = []
    if let structured = summary.attachments, !structured.isEmpty {
        for entry in structured {
            let name = URL(fileURLWithPath: entry.rel_path).lastPathComponent
            let size = (entry.size_human?.isEmpty == false)
                ? entry.size_human!
                : formatByteSize(Int64(entry.size_bytes ?? 0))
            items.append((name: name, size: size))
        }
    } else if !summary.attachment_paths.isEmpty {
        for rawPath in summary.attachment_paths {
            let name = URL(fileURLWithPath: rawPath).lastPathComponent
            let attrs = try? FileManager.default.attributesOfItem(atPath: rawPath)
            let bytes = (attrs?[.size] as? NSNumber)?.int64Value ?? 0
            items.append((name: name, size: formatByteSize(bytes)))
        }
    }

    if !items.isEmpty {
        let sep = L10n.isChinese ? "、" : ", "
        let shown = items.prefix(4).map { "\($0.name) (\($0.size))" }.joined(separator: sep)
        if items.count > 4 {
            return L10n.isChinese
                ? "附件清单：\(shown) 等共 \(items.count) 个文件"
                : "Attachments: \(shown) (+\(items.count - 4) more)"
        }
        return L10n.isChinese ? "附件清单：\(shown)" : "Attachments: \(shown)"
    }

    if !summary.transcript_files.isEmpty {
        let sep = L10n.isChinese ? "、" : ", "
        let names = summary.transcript_files.prefix(3).joined(separator: sep)
        let extra = summary.transcript_files.count > 3 ? " (+\(summary.transcript_files.count - 3))" : ""
        return L10n.isChinese ? "解包文件：\(names)\(extra)" : "Unpacked files: \(names)\(extra)"
    }

    return L10n.isChinese ? "附件清单：（无独立附件）" : "Attachments: (none)"
}

private func buildPreviewSnippet(from rawPreview: String) -> String {
    let rawLines = rawPreview.components(separatedBy: .newlines)
    var picked: [String] = []
    for line in rawLines {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            continue
        }
        if trimmed.hasPrefix("=== ") && trimmed.hasSuffix(" ===") {
            continue
        }
        let clipped = trimmed.count > 120 ? String(trimmed.prefix(119)) + "…" : trimmed
        picked.append(clipped)
        if picked.count >= 3 {
            break
        }
    }
    if picked.isEmpty {
        return L10n.isChinese
            ? "（本次转发不含文本正文，请查看上方链接或附件清单）"
            : "(No plain-text transcript — see extracted links or attachments above)"
    }
    return picked.joined(separator: "\n")
}

final class ComposeWindow: NSWindow {
    var onSend: (() -> Void)?
    var onEscape: (() -> Void)?
    var onSelectBotIndex: ((Int) -> Void)?

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if flags == .command && (event.charactersIgnoringModifiers == "\r" || event.keyCode == 36 || event.keyCode == 76) {
            onSend?()
            return true
        }
        if flags == .command,
           let chars = event.charactersIgnoringModifiers,
           chars.count == 1,
           let digit = Int(chars),
           (1...9).contains(digit) {
            onSelectBotIndex?(digit - 1)
            return true
        }
        if flags.isEmpty && event.keyCode == 53 {
            onEscape?()
            return true
        }
        return super.performKeyEquivalent(with: event)
    }

    override func cancelOperation(_ sender: Any?) {
        onEscape?()
    }
}

final class PromptTextView: NSTextView {
    var placeholderString: String = L10n.promptPlaceholder {
        didSet { needsDisplay = true }
    }
    var onSend: (() -> Void)?
    var onEscape: (() -> Void)?

    override func didChangeText() {
        super.didChangeText()
        needsDisplay = true
    }

    override func keyDown(with event: NSEvent) {
        let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        let isReturnKey = (event.keyCode == 36 || event.keyCode == 76 || event.charactersIgnoringModifiers == "\r")

        // Cmd+Return always sends immediately; unmodified Return sends immediately when not in CJK IME composition.
        if isReturnKey && flags == .command {
            onSend?()
            return
        }
        if isReturnKey && flags.isEmpty && !hasMarkedText() {
            onSend?()
            return
        }
        if isReturnKey && (flags == .shift || flags == .option) && !hasMarkedText() {
            insertNewlineIgnoringFieldEditor(nil)
            return
        }
        if flags.isEmpty && event.keyCode == 53 && !hasMarkedText() {
            onEscape?()
            return
        }
        super.keyDown(with: event)
    }

    override func doCommand(by selector: Selector) {
        if selector == #selector(NSResponder.cancelOperation(_:)) {
            onEscape?()
            return
        }
        super.doCommand(by: selector)
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        guard string.isEmpty, !placeholderString.isEmpty else { return }
        let inset = textContainerInset
        let padding = textContainer?.lineFragmentPadding ?? 5.0
        let rect = NSRect(
            x: inset.width + padding,
            y: inset.height,
            width: max(0, bounds.width - (inset.width + padding) * 2),
            height: max(0, bounds.height - inset.height * 2)
        )
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineSpacing = 3
        let attrs: [NSAttributedString.Key: Any] = [
            .font: font ?? NSFont.systemFont(ofSize: 13),
            .foregroundColor: NSColor.placeholderTextColor,
            .paragraphStyle: paragraph,
        ]
        (placeholderString as NSString).draw(
            with: rect,
            options: [.usesLineFragmentOrigin, .usesFontLeading],
            attributes: attrs
        )
    }
}

final class QuickSendController: NSObject, NSWindowDelegate {
    private let summary: UnpackSummary
    private let bots: [BotOption]
    private let stateDir: String?
    private var selectedIndex: Int
    private let window: ComposeWindow
    private let botSegment: NSSegmentedControl?
    private let botPopUp: NSPopUpButton?
    private let newChatCheckbox: NSButton
    private let promptScrollView: NSScrollView
    private let promptTextView: PromptTextView
    private let progressSpinner: NSProgressIndicator
    private let statusLabel: NSTextField
    private let sendButton: NSButton
    private let cancelButton: NSButton
    private let openFolderButton: NSButton
    private var isSending = false
    private var isClosingIntentionally = false

    init(
        summary: UnpackSummary,
        bots: [BotOption],
        defaultBot: String?,
        stateDir: String?,
        defaultNewChat: Bool = false
    ) {
        let nonEmptyBots = bots.isEmpty
            ? [BotOption(slug: "inbox", display: "Inbox Only", kind: "inbox", orca_target: nil)]
            : bots
        self.summary = summary
        self.bots = nonEmptyBots
        self.stateDir = stateDir
        self.selectedIndex = selectInitialBotIndex(
            bots: nonEmptyBots,
            summaryDefaultBot: defaultBot,
            stateDir: stateDir
        )
        self.window = ComposeWindow(
            contentRect: NSRect(x: 0, y: 0, width: 620, height: 398),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        if nonEmptyBots.count <= 3 {
            self.botSegment = NSSegmentedControl(
                labels: nonEmptyBots.map(\.pickerLabel),
                trackingMode: .selectOne,
                target: nil,
                action: nil
            )
            self.botPopUp = nil
        } else {
            self.botSegment = nil
            let popup = NSPopUpButton(frame: .zero, pullsDown: false)
            popup.addItems(withTitles: nonEmptyBots.map(\.pickerLabel))
            self.botPopUp = popup
        }
        self.newChatCheckbox = NSButton(checkboxWithTitle: L10n.startNewChatTitle, target: nil, action: nil)
        self.newChatCheckbox.state = defaultNewChat ? .on : .off
        self.promptScrollView = NSScrollView()
        self.promptTextView = PromptTextView()
        self.progressSpinner = NSProgressIndicator()
        self.statusLabel = NSTextField(labelWithString: L10n.footerHint)
        self.sendButton = NSButton(title: "Send", target: nil, action: nil)
        self.cancelButton = NSButton(title: L10n.cancelButton, target: nil, action: nil)
        self.openFolderButton = NSButton(title: L10n.openInboxTitle, target: nil, action: nil)
        super.init()
        setupUI()
    }

    var currentlySending: Bool { isSending }

    private var currentBot: BotOption {
        bots[min(max(0, selectedIndex), bots.count - 1)]
    }

    private func setupUI() {
        window.title = "\(L10n.windowTitlePrefix)\(summary.title)"
        window.hidesOnDeactivate = false
        window.level = .floating
        window.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary, .transient]
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.onSend = { [weak self] in self?.handleSend() }
        window.onEscape = { [weak self] in self?.handleCancel() }
        window.onSelectBotIndex = { [weak self] idx in
            guard let self = self, !self.isSending, idx >= 0, idx < self.bots.count else { return }
            self.selectedIndex = idx
            self.botSegment?.selectedSegment = idx
            self.botPopUp?.selectItem(at: idx)
            self.refreshSendButtonLabel()
        }

        let root = NSView(frame: NSRect(x: 0, y: 0, width: 620, height: 398))
        root.translatesAutoresizingMaskIntoConstraints = false
        window.contentView = root

        // 1. Top bar: Dynamic Bot selector + Open Inbox button
        let botLabel = NSTextField(labelWithString: L10n.sendToLabel)
        botLabel.font = NSFont.systemFont(ofSize: 13, weight: .medium)

        let pickerControl: NSView
        if let seg = botSegment {
            seg.segmentStyle = .rounded
            seg.selectedSegment = selectedIndex
            seg.target = self
            seg.action = #selector(handleSegmentChanged)
            pickerControl = seg
        } else if let popup = botPopUp {
            popup.selectItem(at: selectedIndex)
            popup.target = self
            popup.action = #selector(handlePopUpChanged)
            pickerControl = popup
        } else {
            pickerControl = NSView()
        }

        openFolderButton.bezelStyle = .rounded
        openFolderButton.controlSize = .small
        openFolderButton.font = NSFont.systemFont(ofSize: 12)
        openFolderButton.target = self
        openFolderButton.action = #selector(handleOpenFolder)

        let topSpacer = NSView()
        topSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let topRow = NSStackView(views: [botLabel, pickerControl, topSpacer, openFolderButton])
        topRow.orientation = .horizontal
        topRow.alignment = .centerY
        topRow.spacing = 10

        // 2. Unpacked payload summary card
        let cardBox = NSBox()
        cardBox.boxType = .custom
        cardBox.cornerRadius = 8
        cardBox.borderWidth = 1
        cardBox.borderColor = NSColor.separatorColor
        cardBox.fillColor = NSColor.controlBackgroundColor
        cardBox.contentViewMargins = NSSize(width: 12, height: 10)
        cardBox.translatesAutoresizingMaskIntoConstraints = false

        let badgeLabel = NSTextField(labelWithString: L10n.badgeTitle)
        badgeLabel.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
        badgeLabel.textColor = .controlAccentColor

        let titleLabel = NSTextField(labelWithString: summary.title)
        titleLabel.font = NSFont.systemFont(ofSize: 14, weight: .semibold)
        titleLabel.lineBreakMode = .byTruncatingTail
        titleLabel.maximumNumberOfLines = 1
        titleLabel.toolTip = summary.title

        let attachmentCount = summary.attachments?.count ?? summary.attachment_paths.count
        let xhsCount = summary.xiaohongshu_urls?.count ?? 0
        let statsText: String
        if L10n.isChinese {
            let tDesc = summary.transcript_files.isEmpty
                ? "0 份聊天记录"
                : "\(summary.transcript_files.count) 份文本（\(summary.transcript_line_count) 行）"
            let wxDesc = "\(summary.wechat_article_urls.count) 篇公众号链接"
            let xhsDesc = xhsCount == 0 ? "" : " · \(xhsCount) 条小红书链接"
            let othDesc = summary.other_urls.isEmpty ? "" : " · \(summary.other_urls.count) 条其他链接"
            statsText = "\(tDesc) · \(wxDesc)\(xhsDesc)\(othDesc) · \(attachmentCount) 个附件"
        } else {
            let tDesc = summary.transcript_files.isEmpty
                ? "0 transcripts"
                : "\(summary.transcript_files.count) transcript(s) (\(summary.transcript_line_count) lines)"
            let wxDesc = "\(summary.wechat_article_urls.count) WeChat URL(s)"
            let xhsDesc = xhsCount == 0 ? "" : " · \(xhsCount) XHS URL(s)"
            let othDesc = summary.other_urls.isEmpty ? "" : " · \(summary.other_urls.count) other URL(s)"
            statsText = "\(tDesc) · \(wxDesc)\(xhsDesc)\(othDesc) · \(attachmentCount) attachment(s)"
        }

        let statsLabel = NSTextField(labelWithString: statsText)
        statsLabel.font = NSFont.systemFont(ofSize: 12, weight: .regular)
        statsLabel.textColor = .secondaryLabelColor
        statsLabel.lineBreakMode = .byTruncatingTail

        let attachmentLineLabel = NSTextField(labelWithString: buildAttachmentLine(from: summary))
        attachmentLineLabel.font = NSFont.systemFont(ofSize: 12, weight: .regular)
        attachmentLineLabel.textColor = .secondaryLabelColor
        attachmentLineLabel.lineBreakMode = .byTruncatingMiddle
        attachmentLineLabel.maximumNumberOfLines = 2
        attachmentLineLabel.toolTip = summary.inbox_dir

        let divider = NSBox()
        divider.boxType = .separator

        let previewLabel = NSTextField(wrappingLabelWithString: buildPreviewSnippet(from: summary.preview_text))
        previewLabel.font = NSFont.systemFont(ofSize: 12)
        previewLabel.textColor = .labelColor
        previewLabel.maximumNumberOfLines = 3
        previewLabel.lineBreakMode = .byTruncatingTail
        previewLabel.cell?.truncatesLastVisibleLine = true

        let cardStack = NSStackView(views: [
            badgeLabel,
            titleLabel,
            statsLabel,
            attachmentLineLabel,
            divider,
            previewLabel,
        ])
        cardStack.orientation = .vertical
        cardStack.alignment = .leading
        cardStack.spacing = 5
        cardStack.translatesAutoresizingMaskIntoConstraints = false

        let cardContent = NSView()
        cardContent.translatesAutoresizingMaskIntoConstraints = false
        cardBox.contentView = cardContent
        cardContent.addSubview(cardStack)

        NSLayoutConstraint.activate([
            cardStack.leadingAnchor.constraint(equalTo: cardContent.leadingAnchor, constant: 12),
            cardStack.trailingAnchor.constraint(equalTo: cardContent.trailingAnchor, constant: -12),
            cardStack.topAnchor.constraint(equalTo: cardContent.topAnchor, constant: 10),
            cardStack.bottomAnchor.constraint(equalTo: cardContent.bottomAnchor, constant: -10),
            divider.widthAnchor.constraint(equalTo: cardStack.widthAnchor),
            titleLabel.widthAnchor.constraint(equalTo: cardStack.widthAnchor),
            statsLabel.widthAnchor.constraint(equalTo: cardStack.widthAnchor),
            attachmentLineLabel.widthAnchor.constraint(equalTo: cardStack.widthAnchor),
            previewLabel.widthAnchor.constraint(equalTo: cardStack.widthAnchor),
        ])

        // 3. Prompt input box + "Start new chat" toggle
        let promptHeader = NSTextField(labelWithString: L10n.promptHeader)
        promptHeader.font = NSFont.systemFont(ofSize: 13, weight: .medium)

        newChatCheckbox.font = NSFont.systemFont(ofSize: 12)
        newChatCheckbox.toolTip = L10n.startNewChatTooltip

        let promptHeaderSpacer = NSView()
        promptHeaderSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let promptHeaderRow = NSStackView(views: [promptHeader, promptHeaderSpacer, newChatCheckbox])
        promptHeaderRow.orientation = .horizontal
        promptHeaderRow.alignment = .centerY
        promptHeaderRow.spacing = 8

        promptScrollView.hasVerticalScroller = true
        promptScrollView.hasHorizontalScroller = false
        promptScrollView.autohidesScrollers = true
        promptScrollView.borderType = .bezelBorder
        promptScrollView.drawsBackground = true
        promptScrollView.backgroundColor = .textBackgroundColor
        promptScrollView.translatesAutoresizingMaskIntoConstraints = false

        promptTextView.isRichText = false
        promptTextView.importsGraphics = false
        promptTextView.allowsUndo = true
        promptTextView.isEditable = true
        promptTextView.isSelectable = true
        promptTextView.isAutomaticQuoteSubstitutionEnabled = false
        promptTextView.isAutomaticDashSubstitutionEnabled = false
        promptTextView.isAutomaticTextReplacementEnabled = false
        promptTextView.font = NSFont.systemFont(ofSize: 13)
        promptTextView.textColor = .textColor
        promptTextView.backgroundColor = .textBackgroundColor
        promptTextView.drawsBackground = true
        promptTextView.textContainerInset = NSSize(width: 6, height: 8)
        promptTextView.isVerticallyResizable = true
        promptTextView.isHorizontallyResizable = false
        promptTextView.autoresizingMask = [.width]
        promptTextView.textContainer?.widthTracksTextView = true
        promptTextView.textContainer?.containerSize = NSSize(width: 560, height: CGFloat.greatestFiniteMagnitude)
        promptTextView.placeholderString = L10n.promptPlaceholder
        promptTextView.onSend = { [weak self] in self?.handleSend() }
        promptTextView.onEscape = { [weak self] in self?.handleCancel() }
        promptScrollView.documentView = promptTextView

        let promptStack = NSStackView(views: [promptHeaderRow, promptScrollView])
        promptStack.orientation = .vertical
        promptStack.alignment = .leading
        promptStack.spacing = 6

        // 4. Bottom progress + action buttons
        progressSpinner.style = .spinning
        progressSpinner.controlSize = .small
        progressSpinner.isDisplayedWhenStopped = false
        progressSpinner.isHidden = true

        statusLabel.font = NSFont.systemFont(ofSize: 12)
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.lineBreakMode = .byTruncatingTail

        cancelButton.bezelStyle = .rounded
        cancelButton.keyEquivalent = "\u{1b}"
        cancelButton.target = self
        cancelButton.action = #selector(handleCancel)

        sendButton.bezelStyle = .rounded
        if #available(macOS 11.0, *) {
            sendButton.hasDestructiveAction = false
            sendButton.bezelColor = .controlAccentColor
        }
        sendButton.target = self
        sendButton.action = #selector(handleSend)
        refreshSendButtonLabel()

        let bottomSpacer = NSView()
        bottomSpacer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let buttonRow = NSStackView(views: [progressSpinner, statusLabel, bottomSpacer, cancelButton, sendButton])
        buttonRow.orientation = .horizontal
        buttonRow.alignment = .centerY
        buttonRow.spacing = 8

        let mainStack = NSStackView(views: [topRow, cardBox, promptStack, buttonRow])
        mainStack.orientation = .vertical
        mainStack.alignment = .leading
        mainStack.spacing = 14
        mainStack.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(mainStack)

        NSLayoutConstraint.activate([
            root.widthAnchor.constraint(equalToConstant: 620),
            mainStack.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 18),
            mainStack.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -18),
            mainStack.topAnchor.constraint(equalTo: root.topAnchor, constant: 16),
            mainStack.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -16),
            topRow.widthAnchor.constraint(equalTo: mainStack.widthAnchor),
            cardBox.widthAnchor.constraint(equalTo: mainStack.widthAnchor),
            promptStack.widthAnchor.constraint(equalTo: mainStack.widthAnchor),
            promptHeaderRow.widthAnchor.constraint(equalTo: promptStack.widthAnchor),
            promptScrollView.widthAnchor.constraint(equalTo: promptStack.widthAnchor),
            promptScrollView.heightAnchor.constraint(equalToConstant: 96),
            buttonRow.widthAnchor.constraint(equalTo: mainStack.widthAnchor),
        ])
    }

    @objc private func handleSegmentChanged() {
        guard let seg = botSegment, seg.selectedSegment >= 0, seg.selectedSegment < bots.count else { return }
        selectedIndex = seg.selectedSegment
        refreshSendButtonLabel()
    }

    @objc private func handlePopUpChanged() {
        guard let popup = botPopUp, popup.indexOfSelectedItem >= 0, popup.indexOfSelectedItem < bots.count else { return }
        selectedIndex = popup.indexOfSelectedItem
        refreshSendButtonLabel()
    }

    private func refreshSendButtonLabel() {
        if !isSending {
            sendButton.title = L10n.sendButtonTitle(botDisplay: currentBot.display)
            newChatCheckbox.isEnabled = (currentBot.resolvedKind == "orca")
        }
    }

    func show() {
        NSApp.setActivationPolicy(.regular)
        window.center()
        bringWindowToFrontAndFocus()

        for delay in [0.15, 0.35] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                guard let self = self, !self.isSending, !self.isClosingIntentionally else { return }
                self.bringWindowToFrontAndFocus()
            }
        }
    }

    private func bringWindowToFrontAndFocus() {
        NSApp.setActivationPolicy(.regular)
        window.makeKeyAndOrderFront(nil)
        window.orderFrontRegardless()
        NSApp.activate(ignoringOtherApps: true)
        NSRunningApplication.current.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
        window.makeFirstResponder(promptTextView)
    }

    func dismissForReplacement() {
        isClosingIntentionally = true
        window.close()
    }

    @objc private func handleOpenFolder() {
        NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: summary.inbox_dir)
    }

    @objc private func handleCancel() {
        guard !isSending else { return }
        isClosingIntentionally = true
        window.close()
        NSApp.terminate(nil)
    }

    func windowWillClose(_ notification: Notification) {
        if !isSending && !isClosingIntentionally {
            NSApp.terminate(nil)
        }
    }

    @objc private func handleSend() {
        guard !isSending else { return }
        isSending = true

        let chosenBot = currentBot
        let targetKind = chosenBot.resolvedKind
        let forceNewChat = (targetKind == "orca") && (newChatCheckbox.state == .on)
        saveLastBotPreference(slug: chosenBot.slug, stateDir: stateDir)

        let note = promptTextView.string.trimmingCharacters(in: .whitespacesAndNewlines)
        let wxshareBin = resolveWxshareBinary()
        let inboxDir = summary.inbox_dir
        let itemTitle = summary.title

        botSegment?.isEnabled = false
        botPopUp?.isEnabled = false
        newChatCheckbox.isEnabled = false
        promptTextView.isEditable = false
        openFolderButton.isEnabled = false
        cancelButton.isEnabled = false
        sendButton.isEnabled = false
        sendButton.title = L10n.sendingButton
        statusLabel.textColor = .controlAccentColor
        statusLabel.stringValue = L10n.sendingStatus(botDisplay: chosenBot.display)
        progressSpinner.isHidden = false
        progressSpinner.startAnimation(nil)

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var args = ["dispatch", "--inbox-dir", inboxDir, "--target", chosenBot.slug, "--no-notify", "--json"]
            if forceNewChat {
                args.append("--new-chat")
            }
            if !note.isEmpty {
                args.append(contentsOf: ["--note", note])
            }

            let res: SubprocessResult
            do {
                res = try runSubprocess(executable: wxshareBin, arguments: args)
            } catch {
                DispatchQueue.main.async {
                    self?.restoreWindowWithError("Unable to execute wxshare CLI (\(wxshareBin)): \(error.localizedDescription)")
                }
                return
            }

            if res.status == 0 {
                let decoded = try? JSONDecoder().decode(DispatchResponse.self, from: res.stdout)
                let effKind = decoded?.target_kind ?? targetKind
                postUserNotification(
                    title: L10n.notificationTitle(botDisplay: chosenBot.display, targetKind: effKind),
                    body: itemTitle
                )
                DispatchQueue.main.async {
                    self?.finishAndTerminate(focusOrca: effKind == "orca")
                }
            } else {
                let msg = extractProcessErrorMessage(res)
                DispatchQueue.main.async {
                    self?.restoreWindowWithError(msg)
                }
            }
        }
    }

    private func finishAndTerminate(focusOrca: Bool) {
        isClosingIntentionally = true
        window.orderOut(nil)
        if focusOrca {
            activateOrcaApplication {
                NSApp.terminate(nil)
            }
        } else {
            NSApp.terminate(nil)
        }
    }

    private func restoreWindowWithError(_ message: String) {
        isSending = false
        progressSpinner.stopAnimation(nil)
        progressSpinner.isHidden = true
        botSegment?.isEnabled = true
        botPopUp?.isEnabled = true
        newChatCheckbox.isEnabled = true
        promptTextView.isEditable = true
        openFolderButton.isEnabled = true
        cancelButton.isEnabled = true
        sendButton.isEnabled = true
        refreshSendButtonLabel()
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.stringValue = L10n.sendFailedHint

        bringWindowToFrontAndFocus()
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = L10n.sendFailedAlertTitle
        alert.informativeText = "\(message)\n\n\(L10n.preservedInboxNote(inboxDir: summary.inbox_dir))"
        alert.addButton(withTitle: L10n.okButton)
        alert.runModal()
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var activeController: QuickSendController?
    private var handledFiles = false
    private var idleTimer: DispatchWorkItem?
    private var inFlightDirectCount = 0
    private let launchTime = Date()
    private let launchModifierFlags = NSEvent.modifierFlags.intersection([.shift, .option])

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        installStandardEditMenu()

        // Allow passing file paths directly on CLI for local testing (`OrcaWeChatShare [--popup] [--popup-new-chat] [--new-chat] <file>`)
        let rawArgs = Array(CommandLine.arguments.dropFirst())
        let cliPaths = rawArgs.filter { !$0.hasPrefix("-") }
        if !cliPaths.isEmpty {
            handledFiles = true
            let urls = cliPaths.map { URL(fileURLWithPath: $0) }
            handleIncomingShare(urls: urls, cliFlags: Set(rawArgs.filter { $0.hasPrefix("--") }))
            return
        }

        let work = DispatchWorkItem { [weak self] in
            guard let self = self, !self.handledFiles else { return }
            self.presentReadyInfoAlert()
        }
        idleTimer = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4, execute: work)
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        guard !urls.isEmpty else { return }
        handledFiles = true
        idleTimer?.cancel()
        idleTimer = nil
        handleIncomingShare(urls: urls, cliFlags: [])
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        if inFlightDirectCount > 0 {
            return false
        }
        guard let active = activeController else { return false }
        return !active.currentlySending
    }

    private func activeShareModifiers(cliFlags: Set<String>) -> NSEvent.ModifierFlags {
        var flags = NSEvent.modifierFlags.intersection([.shift, .option])
        if Date().timeIntervalSince(launchTime) < 1.5 {
            flags.formUnion(launchModifierFlags)
        }
        if cliFlags.contains("--popup") {
            flags.insert(.shift)
        }
        if cliFlags.contains("--popup-new-chat") {
            flags.insert(.option)
        }
        return flags
    }

    private func handleIncomingShare(urls: [URL], cliFlags: Set<String>) {
        let modifiers = activeShareModifiers(cliFlags: cliFlags)
        let modifierHeld = !modifiers.isEmpty
        let defaultNewChat = modifiers.contains(.option) || cliFlags.contains("--new-chat")

        if modifierHeld {
            NSApp.setActivationPolicy(.regular)
        } else if activeController == nil {
            NSApp.setActivationPolicy(.accessory)
        }

        let wxshareBin = resolveWxshareBinary()
        let paths = urls.map(\.path)
        let allTemp = !paths.isEmpty && paths.allSatisfy { isTemporaryStagingFile($0) }

        var unpackArgs = ["unpack"] + paths + ["--json"]
        if allTemp {
            unpackArgs.append("--cleanup-source")
        }

        inFlightDirectCount += 1

        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let unpackRes: SubprocessResult
            do {
                unpackRes = try runSubprocess(executable: wxshareBin, arguments: unpackArgs)
            } catch {
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    self.inFlightDirectCount = max(0, self.inFlightDirectCount - 1)
                    self.presentFatalAlert(
                        title: L10n.isChinese ? "无法调用 wxshare CLI" : "Unable to Invoke wxshare CLI",
                        detail: L10n.isChinese
                            ? "请先安装 `wxshare` CLI（例如 `uv tool install wxshare`）。\n底层错误：\(error.localizedDescription)"
                            : "Install `wxshare` CLI first (e.g. `uv tool install wxshare`).\nUnderlying error: \(error.localizedDescription)"
                    )
                }
                return
            }

            guard unpackRes.status == 0 else {
                let errText = extractProcessErrorMessage(unpackRes)
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    self.inFlightDirectCount = max(0, self.inFlightDirectCount - 1)
                    self.presentFatalAlert(
                        title: L10n.isChinese ? "微信分享安全解包校验未通过" : "Share Unpack Security Check Failed",
                        detail: errText
                    )
                }
                return
            }

            let summary: UnpackSummary
            do {
                summary = try JSONDecoder().decode(UnpackSummary.self, from: unpackRes.stdout)
            } catch {
                let rawOut = String(data: unpackRes.stdout, encoding: .utf8) ?? ""
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    self.inFlightDirectCount = max(0, self.inFlightDirectCount - 1)
                    self.presentFatalAlert(
                        title: L10n.isChinese ? "解析收件摘要 JSON 失败" : "Failed to Parse Unpack Summary JSON",
                        detail: "\(error.localizedDescription)\n\(rawOut)"
                    )
                }
                return
            }

            let resolvedBots: [BotOption]
            let resolvedConfigured: Bool
            let resolvedDefault: String?
            let resolvedStateDir: String?
            let resolvedZeroPopup: Bool

            let embeddedList = summary.targets ?? summary.bots
            if let embedded = embeddedList, !embedded.isEmpty {
                resolvedBots = embedded
                resolvedConfigured = summary.bots_configured ?? true
                resolvedDefault = summary.default_target ?? summary.default_bot
                resolvedStateDir = summary.state_dir
                resolvedZeroPopup = summary.zero_popup ?? resolveEnvZeroPopupDefault()
            } else {
                let fallback = fetchBotsViaCLI(wxshareBin: wxshareBin)
                resolvedBots = fallback.bots
                resolvedConfigured = summary.bots_configured ?? fallback.configured
                resolvedDefault = summary.default_target ?? summary.default_bot ?? fallback.defaultBot
                resolvedStateDir = summary.state_dir ?? fallback.stateDir
                resolvedZeroPopup = summary.zero_popup ?? fallback.zeroPopup ?? resolveEnvZeroPopupDefault()
            }

            let directTarget = resolveDirectTargetBot(
                bots: resolvedBots,
                botsConfigured: resolvedConfigured,
                summaryDefaultBot: resolvedDefault,
                stateDir: resolvedStateDir
            )

            // Modifier-key / popup flow when Shift or Option is held, zero_popup = false, or no bots configured yet
            if modifierHeld || !resolvedZeroPopup || directTarget == nil {
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    self.inFlightDirectCount = max(0, self.inFlightDirectCount - 1)
                    self.activeController?.dismissForReplacement()
                    let controller = QuickSendController(
                        summary: summary,
                        bots: resolvedBots,
                        defaultBot: resolvedDefault,
                        stateDir: resolvedStateDir,
                        defaultNewChat: defaultNewChat
                    )
                    self.activeController = controller
                    controller.show()
                }
                return
            }

            // Default zero-popup direct dispatch flow (.accessory — Dock never bounces)
            let targetBot = directTarget!
            var dispatchArgs = [
                "dispatch",
                "--inbox-dir",
                summary.inbox_dir,
                "--target",
                targetBot.slug,
                "--no-notify",
                "--json",
            ]
            if defaultNewChat && targetBot.resolvedKind == "orca" {
                dispatchArgs.append("--new-chat")
            }

            let dispatchRes: SubprocessResult
            do {
                dispatchRes = try runSubprocess(executable: wxshareBin, arguments: dispatchArgs)
            } catch {
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    self.inFlightDirectCount = max(0, self.inFlightDirectCount - 1)
                    self.presentFatalAlert(
                        title: L10n.sendFailedAlertTitle,
                        detail: "Unable to execute wxshare dispatch (\(wxshareBin)): \(error.localizedDescription)\n\n\(L10n.preservedInboxNote(inboxDir: summary.inbox_dir))"
                    )
                }
                return
            }

            guard dispatchRes.status == 0 else {
                let errMsg = extractProcessErrorMessage(dispatchRes)
                DispatchQueue.main.async {
                    guard let self = self else { return }
                    self.inFlightDirectCount = max(0, self.inFlightDirectCount - 1)
                    self.presentFatalAlert(
                        title: L10n.sendFailedAlertTitle,
                        detail: "\(errMsg)\n\n\(L10n.preservedInboxNote(inboxDir: summary.inbox_dir))"
                    )
                }
                return
            }

            let decodedDispatch = try? JSONDecoder().decode(DispatchResponse.self, from: dispatchRes.stdout)
            let effKind = decodedDispatch?.target_kind ?? targetBot.resolvedKind
            let botDisplay = (decodedDispatch?.bot_display?.isEmpty == false)
                ? decodedDispatch!.bot_display!
                : targetBot.display
            postUserNotification(
                title: L10n.notificationTitle(botDisplay: botDisplay, targetKind: effKind),
                body: summary.title
            )

            DispatchQueue.main.async {
                guard let self = self else { return }
                self.inFlightDirectCount = max(0, self.inFlightDirectCount - 1)
                if effKind == "orca" {
                    activateOrcaApplication { [weak self] in
                        self?.terminateIfIdle()
                    }
                } else {
                    self.terminateIfIdle()
                }
            }
        }
    }

    private func terminateIfIdle() {
        if inFlightDirectCount == 0 && activeController == nil {
            NSApp.terminate(nil)
        }
    }

    private func presentReadyInfoAlert() {
        let wxshareBin = resolveWxshareBinary()
        let discovered = fetchBotsViaCLI(wxshareBin: wxshareBin)
        let botList = discovered.bots.isEmpty
            ? [BotOption(slug: "inbox", display: "Inbox Only", kind: "inbox", orca_target: nil)]
            : discovered.bots
        let botNames = botList.map(\.pickerLabel).joined(separator: " / ")

        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        NSRunningApplication.current.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
        let alert = NSAlert()
        alert.alertStyle = .informational
        if L10n.isChinese {
            alert.messageText = "OrcaWeChatShare 已就绪"
            alert.informativeText = """
            当前可用投递目标：\(botNames)

            使用方法（Mac 微信）：
            1. 在微信聊天中右键消息 →「多选」，勾选需要转发的消息；
            2. 点击底部「合并转发」→「转发到其他应用」（或直接分享任意链接/文件）；
            3. 选择「Send to Orca」，默认零弹窗直达上次选用（或默认）目标（Orca 活跃工作子会话、Claude Code / Codex 等 CLI Agent 或本地剪贴板收件箱）；
            4. 按住 ⇧ Shift 点击可呼出多智能体目标切换与指令弹窗；按住 ⌥ Option 点击可呼出弹窗并默认勾选「新建独立会话」。
            """
        } else {
            alert.messageText = "OrcaWeChatShare is Ready"
            alert.informativeText = """
            Available Share Targets: \(botNames)

            How to share from WeChat for Mac:
            1. Right-click a message in WeChat → Select Multiple, and pick messages to forward.
            2. Click Combined Forward → Share to Other Apps (or share any link/file).
            3. Choose "Send to Orca" — by default it dispatches with zero popup straight to your last-used / default target (Orca active sub-chat, Claude Code / Codex / Gemini CLI / Antigravity / OpenCode, or Clipboard Inbox).
            4. Hold ⇧ Shift while clicking to open the dynamic Target Picker & note popup; hold ⌥ Option to open the popup with "Start new chat" pre-checked.
            """
        }
        alert.addButton(withTitle: L10n.okButton)
        alert.runModal()
        terminateIfIdle()
    }

    private func presentFatalAlert(title: String, detail: String) {
        NSApp.setActivationPolicy(.regular)
        NSApp.activate(ignoringOtherApps: true)
        NSRunningApplication.current.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
        let alert = NSAlert()
        alert.alertStyle = .critical
        alert.messageText = title
        alert.informativeText = detail
        alert.addButton(withTitle: L10n.closeButton)
        alert.runModal()
        terminateIfIdle()
    }

    private func installStandardEditMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(
            withTitle: L10n.isChinese ? "关闭" : "Close",
            action: #selector(NSWindow.performClose(_:)),
            keyEquivalent: "w"
        )
        appMenu.addItem(
            withTitle: L10n.isChinese ? "退出 OrcaWeChatShare" : "Quit OrcaWeChatShare",
            action: #selector(NSApplication.terminate(_:)),
            keyEquivalent: "q"
        )
        appMenuItem.submenu = appMenu

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: L10n.isChinese ? "编辑" : "Edit")
        editMenu.addItem(withTitle: L10n.isChinese ? "撤销" : "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: L10n.isChinese ? "重做" : "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: L10n.isChinese ? "剪切" : "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: L10n.isChinese ? "拷贝" : "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: L10n.isChinese ? "粘贴" : "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: L10n.isChinese ? "全选" : "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu

        NSApp.mainMenu = mainMenu
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
