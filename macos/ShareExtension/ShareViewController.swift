import AppKit
import Foundation
import UniformTypeIdentifiers

private let kDefaultHostBundleId = "io.wxshare.host"
private let kDefaultHostAppPath = "/Applications/OrcaWeChatShare.app"
private let kStagingPrefix = "wxshare"

@objc(ShareViewController)
final class ShareViewController: NSViewController {
    private var activeContext: NSExtensionContext?
    private var hasStartedHandling = false
    private var hasCompletedRequest = false
    private var watchdogWorkItem: DispatchWorkItem?

    override func loadView() {
        self.view = NSView(frame: NSRect(x: 0, y: 0, width: 1, height: 1))
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        if let ctx = self.extensionContext {
            DispatchQueue.main.async { [weak self] in
                self?.startHandlingIfNeeded(with: ctx)
            }
        }
    }

    override func beginRequest(with context: NSExtensionContext) {
        super.beginRequest(with: context)
        self.activeContext = context
        DispatchQueue.main.async { [weak self] in
            self?.startHandlingIfNeeded(with: context)
        }
    }

    private func startHandlingIfNeeded(with context: NSExtensionContext) {
        guard !hasStartedHandling else { return }
        hasStartedHandling = true
        activeContext = context

        let watchdog = DispatchWorkItem { [weak self] in
            self?.completeExtensionRequest()
        }
        watchdogWorkItem = watchdog
        DispatchQueue.main.asyncAfter(deadline: .now() + 8.0, execute: watchdog)

        let extItems = context.inputItems.compactMap { $0 as? NSExtensionItem }
        guard !extItems.isEmpty else {
            completeExtensionRequest()
            return
        }

        let shortId = String(UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased().prefix(8))
        let group = DispatchGroup()
        let lock = NSLock()
        var stagedURLs: [URL] = []

        func appendStaged(_ url: URL) {
            lock.lock()
            stagedURLs.append(url)
            lock.unlock()
        }

        var providerCount = 0
        for (itemIdx, extItem) in extItems.enumerated() {
            let itemTitle = (extItem.attributedTitle?.string ?? extItem.attributedContentText?.string ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let attachments = extItem.attachments ?? []

            for (attIdx, provider) in attachments.enumerated() {
                providerCount += 1
                let tag = "\(shortId)\(itemIdx)\(attIdx)"
                group.enter()
                resolveAttachment(provider: provider, itemTitle: itemTitle, tag: tag) { url in
                    if let url = url {
                        appendStaged(url)
                    }
                    group.leave()
                }
            }

            if attachments.isEmpty, !itemTitle.isEmpty {
                if let textURL = writeTempText(itemTitle, tag: "\(shortId)\(itemIdx)txt", fileName: "shared_text.txt") {
                    appendStaged(textURL)
                }
            }
        }

        if providerCount == 0 {
            finishAndLaunchHost(stagedURLs: stagedURLs)
            return
        }

        group.notify(queue: .main) { [weak self] in
            self?.finishAndLaunchHost(stagedURLs: stagedURLs)
        }
    }

    private func resolveAttachment(
        provider: NSItemProvider,
        itemTitle: String,
        tag: String,
        completion: @escaping (URL?) -> Void
    ) {
        let registered = provider.registeredTypeIdentifiers

        // 1. Priority: ZIP archive (macOS WeChat merged chat history forward)
        let zipCandidates = ["public.zip-archive", "com.pkware.zip-archive", UTType.zip.identifier]
        if let zipType = firstMatchingType(in: registered, candidates: zipCandidates, provider: provider) {
            provider.loadItem(forTypeIdentifier: zipType, options: nil) { [weak self] item, _ in
                guard let self = self else {
                    completion(nil)
                    return
                }
                if let srcURL = self.extractURL(from: item), srcURL.isFileURL {
                    completion(self.copySecurityScopedFile(srcURL, tag: tag, fallbackName: "wechat-chat-history.zip"))
                    return
                }
                if let data = item as? Data, !data.isEmpty {
                    let name = self.sanitizedFileName(provider.suggestedName, fallback: "wechat-chat-history.zip", ensureExt: ".zip")
                    completion(self.writeTempData(data, tag: tag, fileName: name))
                    return
                }
                self.fallbackFileRepresentation(
                    provider: provider,
                    typeIdentifier: zipType,
                    tag: tag,
                    fallbackName: "wechat-chat-history.zip",
                    completion: completion
                )
            }
            return
        }

        // 2. Local file URL (shared PDF, image, Office doc, archive, etc.)
        if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { [weak self] item, _ in
                guard let self = self else {
                    completion(nil)
                    return
                }
                if let srcURL = self.extractURL(from: item), srcURL.isFileURL {
                    completion(self.copySecurityScopedFile(srcURL, tag: tag, fallbackName: "shared_file"))
                    return
                }
                self.fallbackFileRepresentation(
                    provider: provider,
                    typeIdentifier: UTType.fileURL.identifier,
                    tag: tag,
                    fallbackName: "shared_file",
                    completion: completion
                )
            }
            return
        }

        // 3. Web URL (shared Official Account link / browser page)
        if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            provider.loadItem(forTypeIdentifier: UTType.url.identifier, options: nil) { [weak self] item, _ in
                guard let self = self else {
                    completion(nil)
                    return
                }
                if let resolvedURL = self.extractURL(from: item) {
                    if resolvedURL.isFileURL {
                        completion(self.copySecurityScopedFile(resolvedURL, tag: tag, fallbackName: "shared_file"))
                    } else {
                        var lines = ["[InternetShortcut]", "URL=\(resolvedURL.absoluteString)"]
                        if !itemTitle.isEmpty {
                            let oneLineTitle = itemTitle
                                .replacingOccurrences(of: "\n", with: " ")
                                .replacingOccurrences(of: "\r", with: " ")
                            lines.append("Title=\(oneLineTitle)")
                        }
                        let body = lines.joined(separator: "\n") + "\n"
                        completion(self.writeTempText(body, tag: tag, fileName: "shared_link.url"))
                    }
                    return
                }
                completion(nil)
            }
            return
        }

        // 4. Plain text
        if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            provider.loadItem(forTypeIdentifier: UTType.plainText.identifier, options: nil) { [weak self] item, _ in
                guard let self = self else {
                    completion(nil)
                    return
                }
                if let u = self.extractURL(from: item), u.isFileURL {
                    completion(self.copySecurityScopedFile(u, tag: tag, fallbackName: "shared_text.txt"))
                    return
                }
                if let str = self.extractString(from: item), !str.isEmpty {
                    completion(self.writeTempText(str, tag: tag, fileName: "shared_text.txt"))
                    return
                }
                completion(nil)
            }
            return
        }

        // 5. Generic in-memory image or data item
        let fallbackType = registered.first ?? UTType.data.identifier
        fallbackFileRepresentation(
            provider: provider,
            typeIdentifier: fallbackType,
            tag: tag,
            fallbackName: "shared_attachment",
            completion: completion
        )
    }

    private func firstMatchingType(in registered: [String], candidates: [String], provider: NSItemProvider) -> String? {
        for cand in candidates where registered.contains(cand) {
            return cand
        }
        for cand in candidates where provider.hasItemConformingToTypeIdentifier(cand) {
            return cand
        }
        return nil
    }

    private func extractURL(from item: NSSecureCoding?) -> URL? {
        if let url = item as? URL {
            return url
        }
        if let nsurl = item as? NSURL {
            return nsurl as URL
        }
        if let data = item as? Data {
            if let u = URL(dataRepresentation: data, relativeTo: nil) {
                return u
            }
            if let s = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
               let u = URL(string: s) {
                return u
            }
        }
        if let s = item as? String {
            let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.hasPrefix("/") {
                return URL(fileURLWithPath: trimmed)
            }
            return URL(string: trimmed)
        }
        return nil
    }

    private func extractString(from item: NSSecureCoding?) -> String? {
        if let s = item as? String {
            return s
        }
        if let ns = item as? NSString {
            return ns as String
        }
        if let attr = item as? NSAttributedString {
            return attr.string
        }
        if let data = item as? Data {
            return String(data: data, encoding: .utf8)
        }
        return nil
    }

    private func fallbackFileRepresentation(
        provider: NSItemProvider,
        typeIdentifier: String,
        tag: String,
        fallbackName: String,
        completion: @escaping (URL?) -> Void
    ) {
        provider.loadFileRepresentation(forTypeIdentifier: typeIdentifier) { [weak self] tempURL, _ in
            guard let self = self else {
                completion(nil)
                return
            }
            if let tempURL = tempURL {
                completion(self.copySecurityScopedFile(tempURL, tag: tag, fallbackName: fallbackName))
                return
            }
            provider.loadDataRepresentation(forTypeIdentifier: typeIdentifier) { [weak self] data, _ in
                guard let self = self, let data = data, !data.isEmpty else {
                    completion(nil)
                    return
                }
                let ext = UTType(typeIdentifier)?.preferredFilenameExtension.map { ".\($0)" } ?? ""
                let name = self.sanitizedFileName(
                    provider.suggestedName,
                    fallback: fallbackName + ext,
                    ensureExt: ext.isEmpty ? nil : ext
                )
                completion(self.writeTempData(data, tag: tag, fileName: name))
            }
        }
    }

    private func copySecurityScopedFile(_ srcURL: URL, tag: String, fallbackName: String) -> URL? {
        let scoped = srcURL.startAccessingSecurityScopedResource()
        defer {
            if scoped {
                srcURL.stopAccessingSecurityScopedResource()
            }
        }
        let cleanName = sanitizedFileName(srcURL.lastPathComponent, fallback: fallbackName, ensureExt: nil)
        let destURL = stagedDestinationURL(tag: tag, fileName: cleanName)
        do {
            try? FileManager.default.removeItem(at: destURL)
            try FileManager.default.copyItem(at: srcURL, to: destURL)
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: destURL.path)
            return destURL
        } catch {
            if let data = try? Data(contentsOf: srcURL), !data.isEmpty {
                return writeTempData(data, tag: tag, fileName: cleanName)
            }
            return nil
        }
    }

    private func writeTempText(_ text: String, tag: String, fileName: String) -> URL? {
        guard let data = text.data(using: .utf8) else { return nil }
        return writeTempData(data, tag: tag, fileName: fileName)
    }

    private func writeTempData(_ data: Data, tag: String, fileName: String) -> URL? {
        let destURL = stagedDestinationURL(tag: tag, fileName: fileName)
        do {
            try data.write(to: destURL, options: .atomic)
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: destURL.path)
            return destURL
        } catch {
            return nil
        }
    }

    private func stagedDestinationURL(tag: String, fileName: String) -> URL {
        let tmpDir = FileManager.default.temporaryDirectory
        try? FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        return tmpDir.appendingPathComponent("\(kStagingPrefix)-\(tag)__\(fileName)")
    }

    private func sanitizedFileName(_ raw: String?, fallback: String, ensureExt: String?) -> String {
        let trimmed = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let base = trimmed
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "\\", with: "_")
            .replacingOccurrences(of: "\0", with: "")
        var result = base.isEmpty || base == "." || base == ".." ? fallback : base
        if let ext = ensureExt, !result.lowercased().hasSuffix(ext.lowercased()) {
            result += ext
        }
        return result
    }

    private func resolveHostAppURL() -> URL {
        // 1. Enclosing `<Host>.app` bundle (`<Host>.app/Contents/PlugIns/SendToOrca.appex`)
        let enclosingURL = Bundle.main.bundleURL
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
        if enclosingURL.pathExtension == "app",
           FileManager.default.fileExists(atPath: enclosingURL.path) {
            return enclosingURL
        }

        // 2. Host bundle identifier from Info.plist
        let hostBundleId = (Bundle.main.object(forInfoDictionaryKey: "WXShareHostBundleIdentifier") as? String)
            ?? kDefaultHostBundleId
        if let registeredURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: hostBundleId) {
            return registeredURL
        }

        // 3. Configured fallback path from Info.plist
        let fallbackPath = (Bundle.main.object(forInfoDictionaryKey: "WXShareHostAppPath") as? String)
            ?? kDefaultHostAppPath
        return URL(fileURLWithPath: fallbackPath)
    }

    private func finishAndLaunchHost(stagedURLs: [URL]) {
        guard !stagedURLs.isEmpty else {
            completeExtensionRequest()
            return
        }
        let hostAppURL = resolveHostAppURL()
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        config.promptsUserIfNeeded = false

        NSWorkspace.shared.open(stagedURLs, withApplicationAt: hostAppURL, configuration: config) { [weak self] _, _ in
            DispatchQueue.main.async {
                self?.completeExtensionRequest()
            }
        }
    }

    private func completeExtensionRequest() {
        guard !hasCompletedRequest else { return }
        hasCompletedRequest = true
        watchdogWorkItem?.cancel()
        watchdogWorkItem = nil
        let ctx = activeContext ?? self.extensionContext
        activeContext = nil
        ctx?.completeRequest(returningItems: [], completionHandler: nil)
    }
}
