import AppKit
import Foundation

struct IconSpec {
    let name: String
    let topColor: NSColor
    let bottomColor: NSColor
    let glyph: String
}

func renderIconPNG(spec: IconSpec, pixelSize: Int, to url: URL) throws {
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: pixelSize,
        pixelsHigh: pixelSize,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        throw NSError(domain: "IconGen", code: 1)
    }

    NSGraphicsContext.saveGraphicsState()
    defer { NSGraphicsContext.restoreGraphicsState() }

    guard let ctx = NSGraphicsContext(bitmapImageRep: rep) else {
        throw NSError(domain: "IconGen", code: 2)
    }
    NSGraphicsContext.current = ctx

    let s = CGFloat(pixelSize)
    let inset = s * 0.08
    let rect = NSRect(x: inset, y: inset, width: s - inset * 2, height: s - inset * 2)
    let radius = rect.width * 0.225
    let path = NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)

    let gradient = NSGradient(starting: spec.topColor, ending: spec.bottomColor)
    gradient?.draw(in: path, angle: -90)

    let fontSize = rect.width * (spec.glyph.count > 1 ? 0.40 : 0.52)
    let font = NSFont.systemFont(ofSize: fontSize, weight: .bold)
    let paragraph = NSMutableParagraphStyle()
    paragraph.alignment = .center

    let attrs: [NSAttributedString.Key: Any] = [
        .font: font,
        .foregroundColor: NSColor.white,
        .paragraphStyle: paragraph,
    ]
    let attrStr = NSAttributedString(string: spec.glyph, attributes: attrs)
    let textSize = attrStr.size()
    let textRect = NSRect(
        x: rect.minX,
        y: rect.midY - textSize.height / 2.0,
        width: rect.width,
        height: textSize.height
    )
    attrStr.draw(in: textRect)

    guard let pngData = rep.representation(using: .png, properties: [:]) else {
        throw NSError(domain: "IconGen", code: 3)
    }
    try pngData.write(to: url)
}

let outDir = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ".")
let specs: [IconSpec] = [
    IconSpec(
        name: "HostIcon",
        topColor: NSColor(calibratedRed: 0.16, green: 0.45, blue: 0.92, alpha: 1.0),
        bottomColor: NSColor(calibratedRed: 0.09, green: 0.25, blue: 0.68, alpha: 1.0),
        glyph: "WX"
    ),
    IconSpec(
        name: "ExtIcon",
        topColor: NSColor(calibratedRed: 0.11, green: 0.72, blue: 0.56, alpha: 1.0),
        bottomColor: NSColor(calibratedRed: 0.05, green: 0.48, blue: 0.39, alpha: 1.0),
        glyph: "↗"
    ),
]

let pointSizes = [16, 32, 128, 256, 512]
for spec in specs {
    let iconsetDir = outDir.appendingPathComponent("\(spec.name).iconset", isDirectory: true)
    try? FileManager.default.removeItem(at: iconsetDir)
    try FileManager.default.createDirectory(at: iconsetDir, withIntermediateDirectories: true)
    for pt in pointSizes {
        try renderIconPNG(spec: spec, pixelSize: pt, to: iconsetDir.appendingPathComponent("icon_\(pt)x\(pt).png"))
        try renderIconPNG(spec: spec, pixelSize: pt * 2, to: iconsetDir.appendingPathComponent("icon_\(pt)x\(pt)@2x.png"))
    }
    let icnsURL = outDir.appendingPathComponent("\(spec.name).icns")
    try? FileManager.default.removeItem(at: icnsURL)
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
    proc.arguments = ["-c", "icns", iconsetDir.path, "-o", icnsURL.path]
    try proc.run()
    proc.waitUntilExit()
    try? FileManager.default.removeItem(at: iconsetDir)
    if proc.terminationStatus != 0 {
        fputs("iconutil failed for \(spec.name)\n", stderr)
        exit(1)
    }
}
