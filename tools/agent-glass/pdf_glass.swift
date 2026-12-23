// Native PDF adapter. Point rectangles use top-left crop-box coordinates.
// replace_rect_text is a visible vector cover, NOT secure content redaction.
import AppKit
import CoreGraphics
import Foundation
import PDFKit
import Quartz
import UniformTypeIdentifiers
import Vision

struct Failure: Error, CustomStringConvertible {
  let description: String
  init(_ s: String) { description = s }
}
func emit(_ value: [String: Any]) {
  if let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) {
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data([10]))
  }
}
func require(_ condition: Bool, _ message: String) throws {
  if !condition { throw Failure(message) }
}
let editorialMarker = "Glass editorial replacement:"
let editorialPageMarker = "urn:agent-do:glass-editorial:"
func editorialRecords(_ page: PDFPage) -> [[String: Any]] {
  page.annotations.compactMap { annotation in
    guard annotation.userName == "Glass editorial replacement", let content = annotation.contents,
      let data = content.data(using: .utf8)
    else { return nil }
    return try? JSONSerialization.jsonObject(with: data) as? [String: Any]
  }
}
func addEditorialRecord(_ record: [String: Any], to page: PDFPage) throws {
  let r = try parsedRect(record, page: page)
  let annotation = PDFAnnotation(bounds: pdfRect(r, page), forType: .text, withProperties: nil)
  annotation.userName = "Glass editorial replacement"
  annotation.contents = String(
    data: try JSONSerialization.data(withJSONObject: record), encoding: .utf8)
  annotation.shouldDisplay = false
  annotation.shouldPrint = false
  page.addAnnotation(annotation)
}
func openPDF(_ path: String) throws -> PDFDocument {
  guard let doc = PDFDocument(url: URL(fileURLWithPath: path)), !doc.isLocked, doc.pageCount > 0
  else { throw Failure("Cannot read unlocked PDF: \(path)") }
  // Page-local carriers survive lossless splitting, merging and reordering.
  // Remove transport links in memory, then rehydrate the invisible records.
  var hasPageRecords = false
  for i in 0..<doc.pageCount {
    guard let page = doc.page(at: i) else { throw Failure("Missing editorial page") }
    for annotation in page.annotations {
      guard let url = annotation.url?.absoluteString, url.hasPrefix(editorialPageMarker) else {
        continue
      }
      guard let data = Data(base64Encoded: String(url.dropFirst(editorialPageMarker.count))),
        let records = try JSONSerialization.jsonObject(with: data) as? [[String: Any]]
      else { throw Failure("Invalid Glass page editorial metadata") }
      hasPageRecords = true
      page.removeAnnotation(annotation)
      for record in records { try addEditorialRecord(record, to: page) }
    }
  }
  // Existing documents remain readable; new writes use page-local carriers.
  // Never re-draw already baked ink while rehydrating either representation.
  let keywords = doc.documentAttributes?[PDFDocumentAttribute.keywordsAttribute] as? [String] ?? []
  for keyword in keywords where !hasPageRecords && keyword.hasPrefix(editorialMarker) {
    guard let data = Data(base64Encoded: String(keyword.dropFirst(editorialMarker.count))),
      let rows = try JSONSerialization.jsonObject(with: data) as? [[[String: Any]]],
      rows.count == doc.pageCount
    else { throw Failure("Invalid Glass editorial metadata") }
    for (i, records) in rows.enumerated() {
      guard let page = doc.page(at: i) else { throw Failure("Missing editorial page") }
      for record in records { try addEditorialRecord(record, to: page) }
    }
  }
  return doc
}
func boxData(_ rect: CGRect) -> CFData {
  var box = rect
  return withUnsafeBytes(of: &box) { Data($0) as CFData }
}
// Glass finds a moved document's history through this attribute (glass_core.GLASS_DOC_ID_XATTR).
let glassIDAttribute = "com.agentdo.glass.id"
func glassID(_ path: String) -> Data? {
  let size = getxattr(path, glassIDAttribute, nil, 0, 0, 0)
  guard size > 0 else { return nil }
  var value = Data(count: size)
  let read = value.withUnsafeMutableBytes {
    getxattr(path, glassIDAttribute, $0.baseAddress, size, 0, 0)
  }
  return read == size ? value : nil
}
func stampGlassID(_ id: Data, on path: String) throws {
  let result = id.withUnsafeBytes {
    setxattr(path, glassIDAttribute, $0.baseAddress, id.count, 0, 0)
  }
  try require(result == 0, "Cannot preserve the Glass document ID on \(path)")
}
// The replacement is a new inode, so identity and permissions must move onto it first.
func replaceFile(_ output: URL, with temporary: URL) throws {
  if let id = glassID(output.path) { try stampGlassID(id, on: temporary.path) }
  if let mode = try? FileManager.default.attributesOfItem(atPath: output.path)[.posixPermissions] {
    try FileManager.default.setAttributes([.posixPermissions: mode], ofItemAtPath: temporary.path)
  }
  try require(rename(temporary.path, output.path) == 0, "Cannot replace \(output.path)")
}
func writePDF(_ pages: [PDFPage], to path: String, attributes: [AnyHashable: Any] = [:]) throws {
  try require(!pages.isEmpty, "Cannot write an empty PDF")
  let output = URL(fileURLWithPath: path).resolvingSymlinksInPath()
  let temporary = output.deletingLastPathComponent().appendingPathComponent(
    ".glass-\(UUID().uuidString).pdf")
  defer { try? FileManager.default.removeItem(at: temporary) }
  var info: [CFString: Any] = [:]
  for (key, native) in [
    (PDFDocumentAttribute.titleAttribute, kCGPDFContextTitle),
    (.authorAttribute, kCGPDFContextAuthor), (.subjectAttribute, kCGPDFContextSubject),
    (.creatorAttribute, kCGPDFContextCreator),
  ] {
    if let value = attributes[key] as? String { info[native] = value }
  }
  let keywords = (attributes[PDFDocumentAttribute.keywordsAttribute] as? [String] ?? []).filter {
    !$0.hasPrefix(editorialMarker)
  }
  info[kCGPDFContextKeywords] = keywords
  guard let cg = CGContext(temporary as CFURL, mediaBox: nil, info as CFDictionary) else {
    throw Failure("Cannot create vector PDF writer")
  }
  for page in pages {
    guard let ref = page.pageRef else { throw Failure("Missing vector page reference") }
    let media = ref.getBoxRect(.mediaBox)
    let rotated = abs(page.rotation % 180) == 90
    let target = rotated ? CGRect(x: 0, y: 0, width: media.height, height: media.width) : media
    let transform =
      page.rotation == 0
      ? CGAffineTransform.identity
      : ref.getDrawingTransform(
        .mediaBox, rect: target, rotate: 0, preserveAspectRatio: true)
    var boxes: [CFString: Any] = [kCGPDFContextMediaBox: boxData(target)]
    for (key, box) in [
      (kCGPDFContextCropBox, CGPDFBox.cropBox), (kCGPDFContextBleedBox, .bleedBox),
      (kCGPDFContextTrimBox, .trimBox), (kCGPDFContextArtBox, .artBox),
    ] {
      boxes[key] = boxData(ref.getBoxRect(box).applying(transform))
    }
    cg.beginPDFPage(boxes as CFDictionary)
    cg.saveGState()
    cg.concatenate(transform)
    cg.drawPDFPage(ref)
    // Draw annotations individually; PDFPage.draw can rasterize the entire page.
    for annotation in page.annotations where annotation.shouldDisplay {
      annotation.draw(with: .mediaBox, in: cg)
    }
    cg.restoreGState()
    let records = editorialRecords(page)
    if !records.isEmpty {
      let encoded = try JSONSerialization.data(withJSONObject: records).base64EncodedString()
      guard let url = URL(string: editorialPageMarker + encoded) else {
        throw Failure("Cannot encode Glass page editorial metadata")
      }
      cg.setURL(url as CFURL, for: CGRect(x: 0, y: 0, width: 0.001, height: 0.001))
    }
    cg.endPDFPage()
  }
  cg.closePDF()
  try require(
    try openPDF(temporary.path).pageCount == pages.count, "Vector PDF verification failed")
  try replaceFile(output, with: temporary)
}
func pageAt(_ doc: PDFDocument, _ number: Int) throws -> PDFPage {
  guard number > 0, let page = doc.page(at: number - 1) else {
    throw Failure("Page out of range: \(number)")
  }
  return page
}
func topRect(_ rect: CGRect, _ page: PDFPage) -> CGRect {
  let b = page.bounds(for: .cropBox)
  return CGRect(
    x: rect.minX - b.minX, y: b.maxY - rect.maxY, width: rect.width, height: rect.height)
}
func pdfRect(_ rect: CGRect, _ page: PDFPage) -> CGRect {
  let b = page.bounds(for: .cropBox)
  return CGRect(
    x: b.minX + rect.minX, y: b.maxY - rect.maxY, width: rect.width, height: rect.height)
}
func rectData(_ r: CGRect, _ page: PDFPage) -> [String: Any] {
  let b = page.bounds(for: .cropBox)
  return [
    "x": r.minX, "y": r.minY, "width": r.width, "height": r.height,
    "box_2d": [
      r.minY / b.height * 1000, r.minX / b.width * 1000,
      r.maxY / b.height * 1000, r.maxX / b.width * 1000,
    ].map { min(1000, max(0, $0)) },
  ]
}
func parsedRect(_ op: [String: Any], page: PDFPage) throws -> CGRect {
  let src = op["rect_pt"] as? [String: Any] ?? op
  guard let x = (src["x"] as? NSNumber)?.doubleValue, let y = (src["y"] as? NSNumber)?.doubleValue,
    let w = (src["width"] as? NSNumber)?.doubleValue,
    let h = (src["height"] as? NSNumber)?.doubleValue
  else { throw Failure("Expected x,y,width,height in points") }
  let r = CGRect(x: x, y: y, width: w, height: h)
  let b = page.bounds(for: .cropBox)
  try require(
    [x, y, w, h].allSatisfy { $0.isFinite } && w > 0 && h > 0 && x >= 0 && y >= 0
      && r.maxX <= b.width && r.maxY <= b.height, "Rectangle outside crop box")
  return r
}
func cleanLineText(_ text: String) -> String {
  text.replacingOccurrences(of: "\u{fffc}", with: "")
    .trimmingCharacters(in: .whitespacesAndNewlines)
}
func visionLines(_ page: PDFPage, crop: CGRect?) -> [[String: Any]] {
  let b = page.bounds(for: .cropBox)
  let region = crop ?? CGRect(origin: .zero, size: b.size)
  guard region.width >= 8, region.height >= 8,
    let bitmap = try? raster(page, scale: 2.0, crop: crop),
    let cg = bitmap.cgImage
  else { return [] }
  let request = VNRecognizeTextRequest()
  request.recognitionLevel = .fast
  request.usesLanguageCorrection = true
  guard (try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([request])) != nil else {
    return []
  }
  var out = [[String: Any]]()
  for obs in request.results ?? [] {
    guard let top = obs.topCandidates(1).first else { continue }
    let text = cleanLineText(top.string)
    guard !text.isEmpty else { continue }
    let box = obs.boundingBox
    let r = CGRect(
      x: region.minX + box.minX * region.width,
      y: region.minY + (1.0 - box.maxY) * region.height,
      width: box.width * region.width,
      height: box.height * region.height
    )
    var line = rectData(r, page)
    line["text"] = text
    line["ocr"] = true
    out.append(line)
  }
  return out
}
func selectedQuote(_ page: PDFPage, rect r: CGRect) -> String {
  let direct = cleanLineText(page.selection(for: pdfRect(r, page))?.string ?? "")
  if !direct.isEmpty { return direct }
  let ocr = visionLines(page, crop: r)
    .sorted { ($0["y"] as? CGFloat ?? 0) < ($1["y"] as? CGFloat ?? 0) }
    .compactMap { $0["text"] as? String }
  return ocr.joined(separator: "\n")
}
// Below this many body words a page is treated as artwork: inspection adds OCR lines, and a
// drag that starts away from any character draws a box.
let lowTextWords = 15
func bodyMargin(_ page: PDFPage) -> CGFloat { min(72, page.bounds(for: .cropBox).height * 0.1) }
func bodyWordCount(_ page: PDFPage) -> Int {
  let body = page.bounds(for: .cropBox).insetBy(dx: 0, dy: bodyMargin(page))
  return cleanLineText(page.selection(for: body)?.string ?? "")
    .split(whereSeparator: \.isWhitespace).count
}
func rgbHex(_ ink: NSColor) -> String {
  let c = ink.usingColorSpace(.sRGB) ?? ink.usingColorSpace(.deviceRGB) ?? ink
  return String(
    format: "#%02X%02X%02X", Int((c.redComponent * 255).rounded()),
    Int((c.greenComponent * 255).rounded()), Int((c.blueComponent * 255).rounded()))
}
func fontIsBold(_ font: NSFont) -> Bool {
  NSFontManager.shared.traits(of: font).contains(.boldFontMask)
    || ["bold", "semibold", "black", "heavy"].contains { font.fontName.lowercased().contains($0) }
}
func markerToken(_ text: String) -> String? {
  guard let first = text.split(whereSeparator: \.isWhitespace).first, first.count <= 6 else {
    return nil
  }
  let token = String(first)
  if ["•", "-", "–", "*", "◦", "▪"].contains(token)
    || token.range(
      of: #"^(?:\d{1,3}[.)]?|\([a-zA-Z0-9]{1,3}\)|[a-zA-Z][.)])$"#,
      options: .regularExpression) != nil
  {
    return token
  }
  return nil
}
func typography(_ input: NSAttributedString?) -> [String: Any] {
  guard let input, input.length > 0 else { return [:] }
  let raw = input.string as NSString
  let trim = raw.rangeOfCharacter(from: .whitespacesAndNewlines.inverted)
  guard trim.location != NSNotFound else { return [:] }
  let end = raw.rangeOfCharacter(from: .whitespacesAndNewlines.inverted, options: .backwards)
  let attributed = input.attributedSubstring(
    from: NSRange(location: trim.location, length: NSMaxRange(end) - trim.location))
  let text = attributed.string as NSString
  let prefix = markerToken(text as String)
  let prefixLength = (prefix as NSString?)?.length ?? 0
  var runs = [(NSRange, NSFont, NSColor)]()
  attributed.enumerateAttributes(in: NSRange(location: 0, length: attributed.length)) {
    attrs, range, _ in
    if let font = attrs[.font] as? NSFont {
      runs.append((range, font, attrs[.foregroundColor] as? NSColor ?? .black))
    }
  }
  guard !runs.isEmpty else { return ["styled_text": text as String] }
  func key(_ font: NSFont, _ ink: NSColor) -> String {
    "\(font.fontName)|\(font.pointSize)|\(rgbHex(ink))"
  }
  var weights = [String: Int]()
  for (range, font, ink) in runs {
    let start = max(range.location, prefixLength)
    guard NSMaxRange(range) > start else { continue }
    let fragment = text.substring(with: NSRange(location: start, length: NSMaxRange(range) - start))
    weights[key(font, ink), default: 0] += fragment.filter { !$0.isWhitespace }.count
  }
  let dominant = weights.keys.sorted().max { weights[$0, default: 0] < weights[$1, default: 0] }
  let body = runs.first { key($0.1, $0.2) == dominant } ?? runs[0]
  var result: [String: Any] = [
    "font_family": body.1.fontName, "font_size": body.1.pointSize, "color": rgbHex(body.2),
    "bold": fontIsBold(body.1),
    "italic": NSFontManager.shared.traits(of: body.1).contains(.italicFontMask),
    "whole_line_bold": runs.allSatisfy { fontIsBold($0.1) },
    "runs": runs.map { range, font, ink in
      [
        "text": text.substring(with: range), "font_family": font.fontName,
        "font_size": font.pointSize, "color": rgbHex(ink), "bold": fontIsBold(font),
        "italic": NSFontManager.shared.traits(of: font).contains(.italicFontMask),
      ] as [String: Any]
    },
  ]
  if let prefix, text.length > prefixLength + 1 {
    let lead = runs[0]
    let advanceRange = NSRange(location: 0, length: min(text.length, prefixLength + 1))
    result["prefix_advance_pt"] = attributed.attributedSubstring(from: advanceRange).size().width
    if key(lead.1, lead.2) != key(body.1, body.2) {
      result["prefix_text"] = prefix
      result["prefix_font"] = lead.1.fontName
      result["prefix_size"] = lead.1.pointSize
      result["prefix_color"] = rgbHex(lead.2)
    }
  }
  let styled = NSMutableString(string: text as String)
  if !fontIsBold(body.1) {
    let bold = runs.filter { fontIsBold($0.1) && $0.0.location >= prefixLength && $0.0.length > 0 }
    if let first = bold.first {
      result["bold_font"] = first.1.fontName
      result["bold_color"] = rgbHex(first.2)
    }
    for (range, _, _) in bold.reversed() {
      let fragment = text.substring(with: range)
      let trimmed = fragment.trimmingCharacters(in: .whitespacesAndNewlines)
      guard !trimmed.isEmpty else { continue }
      let local = (fragment as NSString).range(of: trimmed)
      styled.insert("**", at: range.location + NSMaxRange(local))
      styled.insert("**", at: range.location + local.location)
    }
  }
  result["styled_text"] = styled as String
  return result
}
func bodyStyle(_ metadata: [String: Any]) -> [String: Any] {
  var style = metadata.filter {
    ["font_family", "font_size", "color", "bold", "italic"].contains($0.key)
  }
  if let prefix = metadata["prefix_text"] {
    style["prefix"] = [
      "text": prefix, "font_family": metadata["prefix_font"] ?? "Helvetica",
      "font_size": metadata["prefix_size"] ?? 10, "color": metadata["prefix_color"] ?? "#000000",
      "advance_pt": metadata["prefix_advance_pt"] ?? 0,
    ]
  }
  if let font = metadata["bold_font"] {
    style["inline_bold"] = ["font_family": font, "color": metadata["bold_color"] ?? "#000000"]
  }
  return style
}
func inspect(_ doc: PDFDocument, pages: [Int]) throws -> [String: Any] {
  var rows = [[String: Any]]()
  for number in pages {
    let page = try pageAt(doc, number)
    let b = page.bounds(for: .cropBox)
    var lines = [[String: Any]]()
    var seen = Set<String>()
    for i in 0..<page.numberOfCharacters {
      let char = page.characterBounds(at: i)
      guard !char.isEmpty,
        let selection = page.selectionForLine(at: CGPoint(x: char.midX, y: char.midY)),
        let rawText = selection.string
      else { continue }
      let text = cleanLineText(rawText)
      guard !text.isEmpty else { continue }
      let r = topRect(selection.bounds(for: page), page)
      let key = "\(r.minX),\(r.minY),\(text)"
      if seen.insert(key).inserted {
        var line = rectData(r, page)
        line["text"] = text
        line.merge(typography(selection.attributedString)) { _, new in new }
        line["native_attributed"] = selection.attributedString
        lines.append(line)
      }
    }
    // PDFKit may return a separately typeset marker as its own physical line.
    // Join only a marker-only fragment with its adjacent same-baseline body.
    lines.sort {
      let a = ($0["y"] as! CGFloat)
      let b = ($1["y"] as! CGFloat)
      return abs(a - b) > 1 ? a < b : ($0["x"] as! CGFloat) < ($1["x"] as! CGFloat)
    }
    var joined = [[String: Any]]()
    var cursor = 0
    while cursor < lines.count {
      var line = lines[cursor]
      cursor += 1
      if cursor < lines.count, let token = line["text"] as? String, markerToken(token) == token,
        let lead = line["native_attributed"] as? NSAttributedString,
        let body = lines[cursor]["native_attributed"] as? NSAttributedString
      {
        let r = try parsedRect(line, page: page)
        let next = try parsedRect(lines[cursor], page: page)
        let gap = next.minX - r.maxX
        if abs(r.midY - next.midY) < max(r.height, next.height) * 0.3 && gap >= 0 && gap <= 36 {
          let copy = NSMutableAttributedString(attributedString: lead)
          copy.append(
            NSAttributedString(
              string: " ", attributes: lead.attributes(at: lead.length - 1, effectiveRange: nil)))
          copy.append(body)
          line = rectData(r.union(next), page)
          line["text"] = token + " " + cleanLineText(body.string)
          line.merge(typography(copy)) { _, new in new }
          line["prefix_advance_pt"] = next.minX - r.minX
          cursor += 1
        }
      }
      line.removeValue(forKey: "native_attributed")
      joined.append(line)
    }
    lines = joined
    let margin = bodyMargin(page)
    let bodyWords = lines.reduce(0) { acc, line in
      let y = (line["y"] as? CGFloat) ?? 0
      let h = (line["height"] as? CGFloat) ?? 0
      guard y >= margin && (y + h) <= (b.height - margin) else { return acc }
      let text = (line["text"] as? String) ?? ""
      return acc + text.split(whereSeparator: \.isWhitespace).count
    }
    var usedOCR = false
    if bodyWords < lowTextWords {
      let nativeRects: [CGRect] = lines.compactMap {
        try? parsedRect($0, page: page).insetBy(dx: -4, dy: -3)
      }
      for ocrLine in visionLines(page, crop: nil) {
        guard let r = try? parsedRect(ocrLine, page: page) else { continue }
        let mid = CGPoint(x: r.midX, y: r.midY)
        if nativeRects.contains(where: { $0.contains(mid) }) { continue }
        lines.append(ocrLine)
        usedOCR = true
      }
    }
    let replacements = editorialRecords(page)
    let masks = replacements.flatMap { record -> [CGRect] in
      let boxes = (record["covered_rects"] as? [[String: Any]] ?? []) + [record]
      return boxes.compactMap { try? parsedRect($0, page: page) }
    }
    lines.removeAll { line in
      guard let rect = try? parsedRect(line, page: page) else { return false }
      return masks.contains { $0.contains(CGPoint(x: rect.midX, y: rect.midY)) }
    }
    for replacement in replacements {
      guard let r = try? parsedRect(replacement, page: page) else { continue }
      var line = rectData(r, page)
      line.merge(replacement) { _, new in new }
      line["text"] = replacement["text"] ?? ""
      line["styled_text"] = replacement["styled_text"] ?? replacement["text"] ?? ""
      line["editorial_block"] = true
      if let style = replacement["style"] as? [String: Any] {
        line.merge(style.filter { !["prefix", "inline_bold"].contains($0.key) }) { _, new in new }
        if let prefix = style["prefix"] as? [String: Any] {
          line["prefix_text"] = prefix["text"]
          line["prefix_font"] = prefix["font_family"]
          line["prefix_size"] = prefix["font_size"]
          line["prefix_color"] = prefix["color"]
          line["prefix_advance_pt"] = prefix["advance_pt"]
        }
        if let bold = style["inline_bold"] as? [String: Any] {
          line["bold_font"] = bold["font_family"]
          line["bold_color"] = bold["color"]
        }
      }
      lines.append(line)
    }
    lines.sort { ($0["y"] as! CGFloat) < ($1["y"] as! CGFloat) }
    let nativeText = cleanLineText(page.string ?? "")
    let mergedText = lines.compactMap { $0["text"] as? String }.joined(separator: "\n")
    rows.append([
      "page": number, "width_pt": b.width, "height_pt": b.height, "rotation": page.rotation,
      "ocr": usedOCR,
      "text": (replacements.isEmpty && !usedOCR) ? nativeText : mergedText,
      "raw_text": nativeText, "lines": lines, "replacements": replacements,
    ])
  }
  let attrs = doc.documentAttributes ?? [:]
  return [
    "page_count": doc.pageCount, "title": attrs[PDFDocumentAttribute.titleAttribute] ?? "",
    "legacy_editorial_metadata": (attrs[PDFDocumentAttribute.keywordsAttribute] as? [String] ?? [])
      .contains(where: { $0.hasPrefix(editorialMarker) }),
    "creator": attrs[PDFDocumentAttribute.creatorAttribute] ?? "",
    "producer": attrs[PDFDocumentAttribute.producerAttribute] ?? "", "pages": rows,
  ]
}
func raster(_ page: PDFPage, scale: Double, crop: CGRect?) throws -> NSBitmapImageRep {
  let b = page.bounds(for: .cropBox)
  let r = crop ?? CGRect(origin: .zero, size: b.size)
  try require(
    scale.isFinite && scale > 0 && scale <= 8 && r.width * scale <= 20000
      && r.height * scale <= 20000 && r.width * r.height * scale * scale <= 40_000_000,
    "Unsafe render dimensions")
  let w = Int(ceil(r.width * scale))
  let h = Int(ceil(r.height * scale))
  guard
    let bitmap = NSBitmapImageRep(
      bitmapDataPlanes: nil, pixelsWide: w, pixelsHigh: h, bitsPerSample: 8, samplesPerPixel: 4,
      hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0),
    let context = NSGraphicsContext(bitmapImageRep: bitmap)
  else { throw Failure("Cannot allocate bitmap") }
  NSGraphicsContext.saveGraphicsState()
  NSGraphicsContext.current = context
  let cg = context.cgContext
  cg.setFillColor(NSColor.white.cgColor)
  cg.fill(CGRect(x: 0, y: 0, width: w, height: h))
  cg.scaleBy(x: scale, y: scale)
  let clip = pdfRect(r, page)
  cg.translateBy(x: -clip.minX, y: -clip.minY)
  page.draw(with: .cropBox, to: cg)
  NSGraphicsContext.restoreGraphicsState()
  return bitmap
}
func render(_ page: PDFPage, out: String, scale: Double, crop: CGRect?) throws {
  guard
    let data = try raster(page, scale: scale, crop: crop).representation(
      using: .png, properties: [:])
  else { throw Failure("PNG encoding failed") }
  try data.write(to: URL(fileURLWithPath: out), options: .atomic)
}
func color(_ value: String) throws -> NSColor {
  try require(value.count == 7 && value.hasPrefix("#"), "Expected #RRGGBB color")
  guard let n = UInt32(value.dropFirst(), radix: 16) else { throw Failure("Invalid color") }
  return NSColor(
    srgbRed: CGFloat((n >> 16) & 255) / 255, green: CGFloat((n >> 8) & 255) / 255,
    blue: CGFloat(n & 255) / 255, alpha: 1)
}
func background(_ op: [String: Any], page: PDFPage, rect: CGRect, bitmap: NSBitmapImageRep) throws
  -> NSColor
{
  let value = op["background"] as? String ?? "auto"
  if value != "auto" { return try color(value) }
  // Sample just outside the selected region, avoiding its covered text.
  let points = [
    (rect.minX - 1, rect.minY - 1), (rect.maxX + 1, rect.minY - 1), (rect.minX - 1, rect.maxY + 1),
    (rect.maxX + 1, rect.maxY + 1),
  ]
  let colors = points.compactMap { x, y in
    bitmap.colorAt(
      x: min(bitmap.pixelsWide - 1, max(0, Int(x))), y: min(bitmap.pixelsHigh - 1, max(0, Int(y))))?
      .usingColorSpace(.deviceRGB)
  }
  guard !colors.isEmpty else { throw Failure("Cannot sample background") }
  return NSColor(
    srgbRed: colors.map(\.redComponent).reduce(0, +) / CGFloat(colors.count),
    green: colors.map(\.greenComponent).reduce(0, +) / CGFloat(colors.count),
    blue: colors.map(\.blueComponent).reduce(0, +) / CGFloat(colors.count), alpha: 1)
}
func luminance(_ color: NSColor) -> CGFloat {
  let rgb = color.usingColorSpace(.deviceRGB) ?? color
  func linear(_ c: CGFloat) -> CGFloat { c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4) }
  return 0.2126 * linear(rgb.redComponent) + 0.7152 * linear(rgb.greenComponent) + 0.0722
    * linear(rgb.blueComponent)
}
func foregroundInk(_ page: PDFPage, rect: CGRect, fill: NSColor, bitmap: NSBitmapImageRep) throws
  -> NSColor
{
  let base = luminance(fill)
  var samples = [(CGFloat, NSColor)]()
  // Reject the surrounding fill by luminance.
  for y in max(0, Int(rect.minY))..<min(bitmap.pixelsHigh, Int(ceil(rect.maxY))) {
    for x in max(0, Int(rect.minX))..<min(bitmap.pixelsWide, Int(ceil(rect.maxX))) {
      guard let pixel = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else { continue }
      let distance = abs(luminance(pixel) - base)
      if distance > 0.12 { samples.append((distance, pixel)) }
    }
  }
  guard let furthest = samples.map({ $0.0 }).max(), furthest >= 0.2 else {
    return base < 0.35 ? .white : try color("#111827")
  }
  // Average the foreground end of the two modes, excluding antialiasing blends.
  let ink = samples.filter { $0.0 >= furthest * 0.85 }.map { $0.1 }
  let count = CGFloat(ink.count)
  return NSColor(
    srgbRed: ink.map(\.redComponent).reduce(0, +) / count,
    green: ink.map(\.greenComponent).reduce(0, +) / count,
    blue: ink.map(\.blueComponent).reduce(0, +) / count, alpha: 1)
}
func inferredSize(_ page: PDFPage, rect: CGRect, selection: PDFSelection?) -> CGFloat {
  var heights = (selection?.selectionsByLine() ?? []).map { $0.bounds(for: page).height }
    .filter { $0.isFinite && $0 > 0 && $0 <= rect.height }
  if heights.isEmpty {
    heights = visionLines(page, crop: rect).compactMap {
      ($0["height"] as? NSNumber).map { CGFloat($0.doubleValue) }
    }
  }
  heights.sort()
  let mid = heights.count / 2
  let median =
    heights.isEmpty
    ? rect.height : (heights.count % 2 == 0 ? (heights[mid - 1] + heights[mid]) / 2 : heights[mid])
  return min(72, max(7, median * 0.82))
}
func resolveFont(_ requested: String?, original: NSFont?, size: CGFloat) throws -> NSFont {
  if let explicit = requested {
    let clean = explicit.replacingOccurrences(
      of: "^[A-Z]{6}\\+", with: "", options: .regularExpression)
    if let font = NSFont(name: explicit, size: size) ?? NSFont(name: clean, size: size) {
      return font
    }
    throw Failure("Font unavailable: \(explicit)")
  }
  if let orig = original {
    let clean = orig.fontName.replacingOccurrences(
      of: "^[A-Z]{6}\\+", with: "", options: .regularExpression)
    if let font = NSFont(name: orig.fontName, size: size) ?? NSFont(name: clean, size: size) {
      return font
    }
    return NSFontManager.shared.convert(orig, toSize: size)
  }
  return NSFont(name: "Helvetica", size: size) ?? NSFont.systemFont(ofSize: size)
}
func clampedHorizontalSpan(
  _ page: PDFPage, erase: CGRect, target: CGRect, fill: NSColor, bitmap: NSBitmapImageRep
) -> CGFloat {
  guard target.maxX > erase.maxX + 1 else {
    return target.width
  }
  let base = luminance(fill)
  let midY = min(bitmap.pixelsHigh - 1, max(0, Int(erase.midY.rounded())))
  let topY = min(bitmap.pixelsHigh - 1, max(0, Int((erase.minY + 1).rounded())))
  let botY = min(bitmap.pixelsHigh - 1, max(0, Int((erase.maxY - 1).rounded())))
  var limitMaxX = target.maxX
  let startX = max(0, Int(ceil(erase.maxX)) + 2)
  let endX = min(bitmap.pixelsWide - 1, Int(floor(target.maxX)))
  if startX <= endX {
    for x in startX...endX {
      let samples = [topY, midY, botY].compactMap {
        bitmap.colorAt(x: x, y: $0)?.usingColorSpace(.deviceRGB)
      }
      if samples.contains(where: { abs(luminance($0) - base) > 0.14 }) {
        limitMaxX = max(erase.maxX, CGFloat(x - 3))
        break
      }
    }
  }
  return max(erase.width, limitMaxX - target.minX)
}
// Each plan is measured against the pristine page. No composition occurs until
// all edits and column moves have passed geometry and background checks.
struct TextPlan {
  var op: [String: Any]
  var erase: CGRect
  var rect: CGRect
  var style: [String: Any]
  var size: CGFloat
  var fill: NSColor
  var fit: String
  var text: String
  var string: NSAttributedString?
  var fittedSize: CGFloat = 0
  var kern: CGFloat = 0
}
func plainAndBold(_ text: String) -> (String, [NSRange]) {
  let source = text as NSString
  var plain = ""
  var ranges = [NSRange]()
  var cursor = 0
  while cursor < source.length {
    let start = source.range(
      of: "**", range: NSRange(location: cursor, length: source.length - cursor))
    if start.location == NSNotFound {
      plain += source.substring(from: cursor)
      break
    }
    let content = NSMaxRange(start)
    let end = source.range(
      of: "**", range: NSRange(location: content, length: source.length - content))
    if end.location == NSNotFound {
      plain += source.substring(from: cursor)
      break
    }
    plain += source.substring(with: NSRange(location: cursor, length: start.location - cursor))
    let fragment = source.substring(
      with: NSRange(location: content, length: end.location - content))
    ranges.append(
      NSRange(location: (plain as NSString).length, length: (fragment as NSString).length))
    plain += fragment
    cursor = NSMaxRange(end)
  }
  return (plain, ranges)
}
func replacementString(_ plan: TextPlan, size: CGFloat, kern: CGFloat = 0) throws
  -> NSAttributedString
{
  let style = plan.style
  let originalSize = (style["font_size"] as? NSNumber)?.doubleValue ?? plan.size
  let ratio = size / max(1, originalSize)
  var font = try resolveFont(
    plan.op["font_family"] as? String ?? style["font_family"] as? String,
    original: nil, size: size)
  for (key, trait) in [("bold", NSFontTraitMask.boldFontMask), ("italic", .italicFontMask)] {
    if (plan.op[key] as? Bool ?? style[key] as? Bool) == true {
      font = NSFontManager.shared.convert(font, toHaveTrait: trait)
    }
  }
  let ink = try color(
    plan.op["color"] as? String == "auto"
      ? (style["color"] as? String ?? "#111827")
      : (plan.op["color"] as? String ?? style["color"] as? String ?? "#111827"))
  let paragraph = NSMutableParagraphStyle()
  switch plan.op["alignment"] as? String ?? "left" {
  case "left": paragraph.alignment = .left
  case "right": paragraph.alignment = .right
  case "center": paragraph.alignment = .center
  case "justified": paragraph.alignment = .justified
  default: throw Failure("Invalid alignment")
  }
  paragraph.lineBreakMode = plan.fit == "single_line" ? .byClipping : .byWordWrapping
  paragraph.firstLineHeadIndent = (plan.op["first_line_indent_pt"] as? Double ?? 0) * ratio
  paragraph.headIndent = (plan.op["hanging_indent_pt"] as? Double ?? 0) * ratio
  var lineFonts = [font]
  let (plain, boldRanges) = plainAndBold(plan.text)
  let result = NSMutableAttributedString(
    string: plain,
    attributes: [
      .font: font, .foregroundColor: ink, .paragraphStyle: paragraph, .kern: kern,
    ])
  if let prefix = style["prefix"] as? [String: Any], let token = markerToken(plain),
    token == prefix["text"] as? String
      || (markerToken(prefix["text"] as? String ?? "") != nil
        && token.first?.isNumber == true)
  {
    let prefixFont = try resolveFont(
      prefix["font_family"] as? String, original: font,
      size: ((prefix["font_size"] as? NSNumber)?.doubleValue ?? originalSize) * ratio)
    lineFonts.append(prefixFont)
    result.addAttributes(
      [.font: prefixFont, .foregroundColor: try color(prefix["color"] as? String ?? rgbHex(ink))],
      range: NSRange(location: 0, length: (token as NSString).length))
    let end = (token as NSString).length
    if let advance = (prefix["advance_pt"] as? NSNumber)?.doubleValue, advance > 0,
      end < result.length,
      (plain as NSString).substring(with: NSRange(location: end, length: 1)) == " "
    {
      let width = result.attributedSubstring(from: NSRange(location: 0, length: end + 1)).size()
        .width
      result.addAttribute(
        .kern, value: kern + advance * ratio - width, range: NSRange(location: end, length: 1))
    }
  }
  let boldStyle = style["inline_bold"] as? [String: Any] ?? [:]
  let boldFont =
    try (boldStyle["font_family"] as? String).map {
      try resolveFont($0, original: nil, size: size)
    } ?? NSFontManager.shared.convert(font, toHaveTrait: .boldFontMask)
  for range in boldRanges {
    result.addAttributes(
      [.font: boldFont, .foregroundColor: try color(boldStyle["color"] as? String ?? rgbHex(ink))],
      range: range)
  }
  if !boldRanges.isEmpty { lineFonts.append(boldFont) }
  if let step = plan.op["line_step_pt"] as? Double, step > 0 {
    let singleLineHeight =
      lineFonts.map {
        measuredText(
          NSAttributedString(string: "Ag", attributes: [.font: $0]), width: 0, single: true
        )
        .height
      }.max() ?? 0
    paragraph.lineSpacing = max(0, step * ratio - singleLineHeight)
    result.addAttribute(
      .paragraphStyle, value: paragraph, range: NSRange(location: 0, length: result.length))
  }
  return result
}
let textDrawingOptions: NSString.DrawingOptions = [.usesLineFragmentOrigin, .usesFontLeading]
func measuredText(_ text: NSAttributedString, width: CGFloat, single: Bool) -> CGRect {
  text.boundingRect(
    with: CGSize(
      width: single ? .greatestFiniteMagnitude : width,
      height: .greatestFiniteMagnitude), options: textDrawingOptions)
}
// PDFKit indexes typographic glyph boxes; AppKit draws line-fragment boxes.
// Keep block fitting, flow and drawing in the former coordinate system, using
// the actual laid-out runs to convert to the latter only when drawing.
func blockTextBounds(_ text: NSAttributedString, width: CGFloat, single: Bool) -> CGRect {
  let measured = measuredText(text, width: width, single: single)
  guard text.length > 0 else { return measured }
  let storage = NSTextStorage(attributedString: text)
  let layout = NSLayoutManager()
  let container = NSTextContainer(
    containerSize: CGSize(
      width: single ? .greatestFiniteMagnitude : width, height: .greatestFiniteMagnitude))
  container.lineFragmentPadding = 0
  layout.usesFontLeading = true
  layout.addTextContainer(container)
  storage.addLayoutManager(layout)
  layout.ensureLayout(for: container)
  var top = CGFloat.greatestFiniteMagnitude
  var bottom: CGFloat = 0
  layout.enumerateLineFragments(forGlyphRange: layout.glyphRange(for: container)) {
    fragment, _, _, glyphs, _ in
    let characters = layout.characterRange(forGlyphRange: glyphs, actualGlyphRange: nil)
    text.enumerateAttribute(.font, in: characters) { value, range, _ in
      guard let font = value as? NSFont else { return }
      let glyph = layout.glyphIndexForCharacter(at: range.location)
      let baseline = fragment.minY + layout.location(forGlyphAt: glyph).y
      top = min(top, baseline - font.ascender)
      bottom = max(bottom, baseline - font.descender)
    }
  }
  return CGRect(x: measured.minX, y: top, width: measured.width, height: bottom - top)
}
func textPlan(_ page: PDFPage, op: [String: Any], bitmap: NSBitmapImageRep) throws -> TextPlan {
  let raw = try parsedRect(op, page: page)
  let erase =
    try (op["erase_rect_pt"] as? [String: Any]).map { try parsedRect($0, page: page) } ?? raw
  guard var text = op["text"] as? String else { throw Failure("Replacement text required") }
  if op["block_id"] != nil { text = text.replacingOccurrences(of: "\n", with: " ") }
  let selection = page.selection(for: pdfRect(erase, page))
  var style = op["style"] as? [String: Any] ?? bodyStyle(typography(selection?.attributedString))
  let size =
    op["font_size"] as? Double ?? (style["font_size"] as? NSNumber)?.doubleValue
    ?? Double(inferredSize(page, rect: erase, selection: selection))
  try require(size.isFinite && size > 0 && size <= 200, "Invalid font size")
  let fill = try background(op, page: page, rect: erase, bitmap: bitmap)
  if style["color"] == nil {
    style["color"] = rgbHex(try foregroundInk(page, rect: erase, fill: fill, bitmap: bitmap))
  }
  if style["font_size"] == nil { style["font_size"] = size }
  let fit = op["single_line"] as? Bool == true ? "single_line" : op["fit_mode"] as? String ?? "auto"
  try require(["auto", "single_line", "wrap"].contains(fit), "Invalid fit_mode")
  try require(
    fit != "single_line" || text.rangeOfCharacter(from: .newlines) == nil,
    "Single-line replacement contains a newline")
  var rect = raw
  if op["erase_rect_pt"] != nil {
    rect.size.width = clampedHorizontalSpan(
      page, erase: erase, target: raw, fill: fill, bitmap: bitmap)
    if op["block_id"] == nil {
      let font = try resolveFont(
        op["font_family"] as? String ?? style["font_family"] as? String, original: nil, size: size)
      rect.size.height = max(
        rect.height, ceil(font.ascender - font.descender + max(0, font.leading)) + 1)
    }
  }
  return TextPlan(
    op: op, erase: erase, rect: rect, style: style, size: size, fill: fill, fit: fit, text: text)
}
func fitText(_ plan: inout TextPlan) throws {
  let floor =
    plan.fit == "single_line"
    ? min(plan.size, 5.5)
    : (plan.fit == "auto" ? min(plan.size, max(6, plan.size * 0.65)) : plan.size)
  var size = plan.size
  while true {
    for kern: CGFloat in (plan.fit == "single_line" ? [0, -0.1, -0.2, -0.3] : [0]) {
      let candidate = try replacementString(plan, size: size, kern: kern)
      let measure = plan.op["block_id"] == nil ? measuredText : blockTextBounds
      let measured = measure(
        candidate, plan.rect.width, plan.fit == "single_line")
      let ns = candidate.string as NSString
      var widest: CGFloat = 0
      for match in try NSRegularExpression(pattern: #"\S+"#).matches(
        in: candidate.string, range: NSRange(location: 0, length: ns.length))
      {
        widest = max(widest, candidate.attributedSubstring(from: match.range).size().width)
      }
      if measured.height <= plan.rect.height + 0.01 && measured.width <= plan.rect.width + 0.01
        && widest <= plan.rect.width
      {
        plan.string = candidate
        plan.fittedSize = size
        plan.kern = kern
        return
      }
    }
    if size <= floor { break }
    size = max(floor, size - 0.25)
  }
  throw Failure("Replacement overflows rectangle; use source reflow or enlarge selection")
}
func uniformColumn(_ plans: [TextPlan], bottom: CGFloat, bitmap: NSBitmapImageRep) -> Bool {
  guard let first = plans.first else { return false }
  let left = plans.map { $0.rect.minX }.min()!
  let right = plans.map { $0.rect.maxX }.max()!
  let excluded = plans.map { $0.erase.insetBy(dx: -1.5, dy: -1.5) }
  let reference = first.fill.usingColorSpace(.deviceRGB)!
  for y in max(0, Int(first.erase.minY))..<min(bitmap.pixelsHigh, Int(ceil(bottom))) {
    for x in max(0, Int(left))..<min(bitmap.pixelsWide, Int(ceil(right))) {
      if excluded.contains(where: { $0.contains(CGPoint(x: x, y: y)) }) { continue }
      guard let c = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else { return false }
      if max(
        abs(c.redComponent - reference.redComponent),
        abs(c.greenComponent - reference.greenComponent),
        abs(c.blueComponent - reference.blueComponent)) > 0.12
      {
        return false
      }
    }
  }
  return true
}
func replacePageText(_ page: PDFPage, ops: [[String: Any]]) throws -> PDFPage {
  try require(page.rotation == 0, "Rotated-page replacement requires source reflow")
  let bitmap = try raster(page, scale: 1, crop: nil)
  var plans = try ops.map { try textPlan(page, op: $0, bitmap: bitmap) }
  let identifiers = ops.compactMap { $0["block_id"] as? String }
  try require(
    Set(identifiers).count == identifiers.count, "A block may be replaced only once per page batch")
  let columns = Set(ops.compactMap { $0["column_id"] as? String })
  for column in columns.sorted() {
    let edits = plans.filter { $0.op["column_id"] as? String == column }
    guard let blocks = edits.first?.op["column_blocks"] as? [[String: Any]], !blocks.isEmpty else {
      continue
    }
    var flow = [TextPlan]()
    for block in blocks {
      if let edit = edits.first(where: {
        $0.op["block_id"] as? String == block["block_id"] as? String
      }) {
        flow.append(edit)
      } else {
        var op = block
        op["rect_pt"] = block["layout_rect_pt"]
        op["text"] = block["styled_text"] ?? block["text"]
        op["type"] = "replace_rect_text"
        flow.append(try textPlan(page, op: op, bitmap: bitmap))
      }
    }
    flow.sort { $0.erase.minY < $1.erase.minY }
    var delta: CGFloat = 0
    var growth = [CGFloat]()
    for plan in flow {
      let candidate = try replacementString(plan, size: plan.size)
      let measured = blockTextBounds(
        candidate, width: plan.rect.width, single: plan.fit == "single_line")
      let extra =
        plan.fit == "single_line" || measured.height <= plan.rect.height + 0.01
        ? 0 : measured.height - plan.rect.height
      growth.append(extra)
      delta += extra
    }
    guard delta > 0, let last = flow.last,
      let freeBottom = last.op["column_free_bottom_pt"] as? Double,
      max(last.erase.maxY, last.rect.maxY) + delta <= freeBottom,
      let firstGrowth = growth.firstIndex(where: { $0 > 0 }),
      uniformColumn(
        Array(flow[firstGrowth...]), bottom: max(last.erase.maxY, last.rect.maxY) + delta,
        bitmap: bitmap)
    else { continue }
    var shift: CGFloat = 0
    var moved = [TextPlan]()
    for (index, var plan) in flow.enumerated() {
      let edited = identifiers.contains(plan.op["block_id"] as? String ?? "")
      plan.rect.origin.y += shift
      plan.rect.size.height += growth[index]
      if edited || shift > 0 || growth[index] > 0 { moved.append(plan) }
      shift += growth[index]
    }
    plans.removeAll { $0.op["column_id"] as? String == column }
    plans += moved
  }
  for index in plans.indices {
    if plans[index].op["block_id"] != nil && plans[index].fit != "single_line" {
      plans[index].fit = "auto"
    }
    try fitText(&plans[index])
  }
  let b = page.bounds(for: .cropBox)
  let data = NSMutableData()
  var media = CGRect(origin: .zero, size: b.size)
  guard let consumer = CGDataConsumer(data: data),
    let cg = CGContext(consumer: consumer, mediaBox: &media, nil),
    let pageRef = page.pageRef
  else { throw Failure("Cannot create vector page context") }
  cg.beginPDFPage(nil)
  cg.saveGState()
  cg.translateBy(x: -b.minX, y: -b.minY)
  cg.drawPDFPage(pageRef)
  cg.restoreGState()
  // Erase every old location before drawing any new one: a follower's old
  // rectangle may overlap the newly expanded paragraph above it.
  for plan in plans {
    cg.setFillColor(plan.fill.cgColor)
    let cover =
      plan.op["erase_rect_pt"] != nil ? plan.erase.insetBy(dx: -0.5, dy: -0.75) : plan.erase
    cg.fill(
      CGRect(x: cover.minX, y: b.height - cover.maxY, width: cover.width, height: cover.height))
  }
  NSGraphicsContext.saveGraphicsState()
  NSGraphicsContext.current = NSGraphicsContext(cgContext: cg, flipped: false)
  for plan in plans {
    var r = plan.rect
    if plan.op["block_id"] != nil {
      let bounds = blockTextBounds(
        plan.string!, width: r.width, single: plan.fit == "single_line")
      r.origin.y -= bounds.minY
      r.size.height = max(
        r.height,
        measuredText(plan.string!, width: r.width, single: plan.fit == "single_line").height)
    }
    if plan.op["block_id"] == nil && plan.op["erase_rect_pt"] != nil
      && plan.erase.height <= plan.size * 1.4
    {
      let height =
        ceil(measuredText(plan.string!, width: r.width, single: plan.fit == "single_line").height)
        + 1
      r.origin.y = max(0, plan.erase.midY - height / 2)
      r.size.height = height
    }
    plan.string!.draw(
      with: CGRect(x: r.minX, y: b.height - r.maxY, width: r.width, height: r.height),
      options: textDrawingOptions)
  }
  NSGraphicsContext.restoreGraphicsState()
  cg.endPDFPage()
  cg.closePDF()
  guard let result = PDFDocument(data: data as Data)?.page(at: 0) else {
    throw Failure("Cannot reopen vector result")
  }
  for annotation in page.annotations {
    if annotation.userName == "Glass editorial replacement"
      && plans.contains(where: { annotation.bounds.intersects(pdfRect($0.erase, page)) })
    {
      continue
    }
    if let copy = annotation.copy() as? PDFAnnotation {
      copy.bounds = annotation.bounds.offsetBy(dx: -b.minX, dy: -b.minY)
      result.addAnnotation(copy)
    }
  }
  for plan in plans {
    let ratio = plan.fittedSize / ((plan.style["font_size"] as? NSNumber)?.doubleValue ?? plan.size)
    var style = plan.style
    let attributes = typography(plan.string)
    style["font_size"] = plan.fittedSize
    if let font = plan.op["font_family"] { style["font_family"] = font }
    for key in ["bold", "italic", "color"] {
      if let value = plan.op[key], value as? String != "auto" { style[key] = value }
    }
    if var prefix = style["prefix"] as? [String: Any] {
      prefix["font_size"] = ((prefix["font_size"] as? NSNumber)?.doubleValue ?? plan.size) * ratio
      if let advance = (prefix["advance_pt"] as? NSNumber)?.doubleValue {
        prefix["advance_pt"] = advance * ratio
      }
      if let token = markerToken(plan.string!.string) { prefix["text"] = token }
      style["prefix"] = prefix
    }
    var covered = [rectData(plan.erase, page)]
    for old in editorialRecords(page) {
      if let r = try? parsedRect(old, page: page), r.intersects(plan.erase) {
        covered += old["covered_rects"] as? [[String: Any]] ?? [rectData(r, page)]
      }
    }
    var metadata: [String: Any] = [
      "text": plan.string!.string, "styled_text": plan.text, "style": style,
      "rect_pt": rectData(plan.rect, page), "security_redaction": false,
      "method": "cover_and_redraw",
      "fit_mode": plan.fit, "font_size": plan.fittedSize,
      "font_family": attributes["font_family"] ?? "Helvetica", "kerning": plan.kern,
      "color_rgb": try [
        color(style["color"] as? String ?? "#000000").redComponent,
        color(style["color"] as? String ?? "#000000").greenComponent,
        color(style["color"] as? String ?? "#000000").blueComponent,
      ],
      "composition_passes": 1, "covered_rects": covered,
    ]
    for key in ["first_line_indent_pt", "hanging_indent_pt", "line_step_pt"] {
      if let value = plan.op[key] as? Double { metadata[key] = value * ratio }
    }
    try addEditorialRecord(metadata, to: result)
  }
  return result
}
func mutate(_ doc: PDFDocument, operations: [[String: Any]]) throws -> PDFDocument {
  var cursor = 0
  while cursor < operations.count {
    let op = operations[cursor]
    cursor += 1
    switch op["type"] as? String {
    case "replace_rect_text":
      let number = op["page"] as? Int ?? 0
      var batch = [op]
      while cursor < operations.count
        && operations[cursor]["type"] as? String == "replace_rect_text"
        && operations[cursor]["page"] as? Int == number
      {
        batch.append(operations[cursor])
        cursor += 1
      }
      let replacement = try replacePageText(pageAt(doc, number), ops: batch)
      doc.removePage(at: number - 1)
      doc.insert(replacement, at: number - 1)
    case "add_highlight", "add_callout":
      let page = try pageAt(doc, op["page"] as? Int ?? 0)
      let r = try parsedRect(op, page: page)
      let highlight = op["type"] as? String == "add_highlight"
      let note = PDFAnnotation(
        bounds: pdfRect(r, page), forType: highlight ? .highlight : .text, withProperties: nil)
      note.color = try color(op["color"] as? String ?? "#FFE080")
      note.contents = op["text"] as? String ?? ""
      page.addAnnotation(note)
    case "delete_pages":
      guard let pages = op["pages"] as? [Int], !pages.isEmpty else {
        throw Failure("pages required")
      }
      try require(Set(pages).count < doc.pageCount, "Cannot delete every page")
      for p in pages { _ = try pageAt(doc, p) }
      for p in Set(pages).sorted(by: >) { doc.removePage(at: p - 1) }
    case "reorder_pages":
      guard let order = op["pages"] as? [Int], order.sorted() == Array(1...doc.pageCount) else {
        throw Failure("Reorder must be a complete page permutation")
      }
      let pages = try order.map { try pageAt(doc, $0) }
      while doc.pageCount > 0 { doc.removePage(at: 0) }
      for page in pages { doc.insert(page, at: doc.pageCount) }
    default: throw Failure("Unsupported mutation")
    }
  }
  return doc
}
func fixture(
  _ pages: [String] = (1...3).map { "Section \($0)\nRevenue $1,200\nMargin 25 percent" }
) throws -> PDFDocument {
  let data = NSMutableData()
  var media = CGRect(x: 0, y: 0, width: 612, height: 792)
  guard let consumer = CGDataConsumer(data: data),
    let cg = CGContext(consumer: consumer, mediaBox: &media, nil)
  else { throw Failure("Fixture context") }
  for text in pages {
    cg.beginPDFPage(nil)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(cgContext: cg, flipped: false)
    NSAttributedString(
      string: text,
      attributes: [.font: NSFont(name: "Helvetica", size: 16)!]
    ).draw(in: CGRect(x: 40, y: 620, width: 500, height: 120))
    NSGraphicsContext.restoreGraphicsState()
    cg.endPDFPage()
  }
  cg.closePDF()
  guard let doc = PDFDocument(data: data as Data) else { throw Failure("Fixture decode") }
  return doc
}
@MainActor func selfTest() throws {
  let doc = try fixture()
  let page = try pageAt(doc, 1)
  try require(doc.pageCount == 3 && (page.string ?? "").contains("Revenue"), "Extraction failed")
  let r = CGRect(x: 12, y: 30, width: 200, height: 60)
  try require(topRect(pdfRect(r, page), page) == r, "Coordinate roundtrip failed")
  let png = try raster(page, scale: 2, crop: r).representation(using: .png, properties: [:])
  try require(png?.prefix(8) == Data([137, 80, 78, 71, 13, 10, 26, 10]), "PNG failed")
  let result = try mutate(
    doc,
    operations: [
      [
        "type": "replace_rect_text", "page": 1, "x": 40.0, "y": 300.0, "width": 300.0,
        "height": 100.0, "text": "Updated $2,400", "background": "#FFFFFF",
        "font_size": 16.0,
      ]
    ])
  try require(
    (result.page(at: 0)?.string ?? "").contains("Updated $2,400"), "Replacement not selectable")
  try surfaceSelfTest()
  var report: [String: Any] = [
    "ok": true, "progress_visual": try progressVisualSelfTest(),
    "light_background": try lightBackgroundSelfTest(),
  ]
  if let path = option("--blade-state") {
    // Lets the engine's own tests prove that its live state still decodes and renders here.
    let data = try Data(contentsOf: URL(fileURLWithPath: path))
    guard let message = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
      throw Failure("Blade state must be an object")
    }
    let blade = CompanionBlade()
    try blade.update(BladeState(message))
    report["model"] = blade.modelPill.title
    report["brand"] = blade.masthead.brand.stringValue
    report["chat_title"] = blade.tabs.label(forSegment: 0)
    report["new_thread"] = blade.newChat.title
    report["target"] = blade.selectionLabel.stringValue
    for (tab, stack) in [("chat", blade.chatStack), ("history", blade.historyStack)] {
      report[tab] = descendants(stack, NSTextField.self).map(\.stringValue)
      report[tab + "_actions"] = descendants(stack, ActionButton.self).map(\.title)
    }
    report["history_title"] = blade.tabs.label(forSegment: 1)
  }
  emit(report)
}

// UI protocol v2. stdout: ready{protocol: 2}, then one event per action. stdin: blade_state
// replaces the whole blade, reload_pdf swaps the document, status ends the oldest pending action.

/// The one model pill: a model, plus an effort and a route that only its menu shows.
struct ModelControls {
  typealias Choice = (title: String, id: String)
  static let models: [(title: String, id: String, route: String)] = [
    ("Neon", "neon", "agy"), ("Carbon", "carbon", "agy"),
    ("Opus 5.5", "opus", "claude"), ("Sonnet 5.5", "sonnet", "claude"),
    ("Astra", "astra", "codex"), ("Sol", "sol", "codex"),
  ]
  static let efforts: [Choice] = [
    ("Auto", "auto"), ("Low", "low"), ("Med", "medium"), ("High", "high"), ("XHigh", "xhigh"),
    ("Max", "max"),
  ]
  static let routes: [Choice] = [
    ("Auto (OAuth)", "auto"), ("Claude", "claude"), ("Antigravity", "agy"), ("Codex", "codex"),
    ("Direct API", "api"),
  ]
  private(set) var model = "neon"
  private(set) var effort = "auto"
  private(set) var route = "auto"
  private var home: String { Self.models.first { $0.id == model }?.route ?? "" }
  var title: String { Self.models.first { $0.id == model }?.title ?? model }
  var payload: [String: Any] { ["model": model, "effort": effort, "harness": route] }

  /// Accepts ids or titles, and changes nothing unless every supplied value is known.
  mutating func configure(_ message: [String: Any]) throws {
    func resolve(_ key: String, _ choices: [Choice], _ current: String) throws -> String {
      guard let value = message[key] as? String else { return current }
      guard
        let match = choices.first(where: {
          $0.id.caseInsensitiveCompare(value) == .orderedSame
            || $0.title.caseInsensitiveCompare(value) == .orderedSame
        })
      else { throw Failure("Unsupported \(key): \(value)") }
      return match.id
    }
    let next = (
      try resolve("model", Self.models.map { ($0.title, $0.id) }, model),
      try resolve("effort", Self.efforts, effort), try resolve("harness", Self.routes, route)
    )
    (model, effort, route) = next
  }
  mutating func pick(_ kind: String, _ id: String) {
    switch kind {
    case "model":
      model = id
      // A pinned CLI only runs its own models; any other choice returns the route to Auto.
      if !["auto", "api", home].contains(route) { route = "auto" }
    case "effort": effort = id
    default:
      route = id
      if !["auto", "api", home].contains(id),
        let flagship = Self.models.first(where: { $0.route == id })
      {
        model = flagship.id
      }
    }
  }
  @MainActor func menu(target: AnyObject, action: Selector) -> NSMenu {
    let menu = NSMenu()
    func add(_ kind: String, _ choices: [Choice], selected: String, to menu: NSMenu) {
      for choice in choices {
        let item = menu.addItem(withTitle: choice.title, action: action, keyEquivalent: "")
        item.target = target
        item.representedObject = [kind, choice.id]
        item.state = choice.id == selected ? .on : .off
      }
    }
    add("model", Self.models.map { ($0.title, $0.id) }, selected: model, to: menu)
    menu.addItem(.separator())
    for (title, kind, choices, selected) in [
      ("Effort", "effort", Self.efforts, effort), ("Route", "harness", Self.routes, route),
    ] {
      let submenu = NSMenu(title: title)
      add(kind, choices, selected: selected, to: submenu)
      menu.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = submenu
    }
    return menu
  }
}

/// What the next prompt is about: PDF text, a drawn box, or an earlier conversation.
struct Selection {
  enum Source { case text, box, reply }
  var source: Source
  var page: Int?
  var rect: [String: Any]?
  var quote = ""
  var threadID: String?
  init(_ source: Source, page: Int?, rect: [String: Any]?, quote: String, threadID: String? = nil) {
    self.source = source
    self.page = page
    self.rect = rect
    self.quote = quote
    self.threadID = threadID
  }
  var payload: [String: Any] {
    var event: [String: Any] = [:]
    event["page"] = page
    event["rect_pt"] = rect
    if page != nil, !quote.isEmpty { event["quote"] = quote }
    event["thread_id"] = threadID
    return event
  }
  private var area: String? {
    guard let width = rect?["width"] as? NSNumber, let height = rect?["height"] as? NSNumber
    else { return nil }
    return String(format: "Area (%.0f×%.0f pt)", width.doubleValue, height.doubleValue)
  }
  var label: String {
    let words = quote.split(whereSeparator: \.isWhitespace).joined(separator: " ")
    let detail = words.isEmpty ? area : "“\(words.prefix(90))”"
    let place = [page.map { "Page \($0)" } ?? "Whole PDF", detail].compactMap { $0 }
      .joined(separator: " · ")
    return source == .reply ? "Reply · \(place)" : place
  }
}
struct Citation: Equatable {
  let page: Int
  let end: Int?
  var title: String { end.map { "pp. \(page)–\($0)" } ?? "p. \(page)" }
}
/// Page references in reading order of the PDF, written as [p. 3] or [pp. 3-5].
func citations(in text: String) -> [Citation] {
  let pattern = #"\[(?:pp?\.|[Pp]ages?)\s*([1-9]\d*)(?:\s*[-–]\s*([1-9]\d*))?\]"#
  guard let regex = try? NSRegularExpression(pattern: pattern) else { return [] }
  let source = text as NSString
  var found = [Citation]()
  for match in regex.matches(in: text, range: NSRange(location: 0, length: source.length)) {
    guard let page = Int(source.substring(with: match.range(at: 1))) else { continue }
    let last = match.range(at: 2)
    let end = last.location == NSNotFound ? nil : Int(source.substring(with: last))
    if let end, end < page { continue }
    let citation = Citation(page: page, end: end == page ? nil : end)
    if !found.contains(citation) { found.append(citation) }
  }
  return found.sorted { ($0.page, $0.end ?? $0.page) < ($1.page, $1.end ?? $1.page) }
}
func displayTime(_ value: String) -> String {
  let parser = ISO8601DateFormatter()
  var date = parser.date(from: value)
  if date == nil {
    parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    date = parser.date(from: value)
  }
  guard let date else { return value }
  let formatter = DateFormatter()
  formatter.dateStyle = Calendar.current.isDateInToday(date) ? .none : .medium
  formatter.timeStyle = .short
  return formatter.string(from: date)
}

struct ChatTurn {
  let threadID: String
  let turnIndex: Int
  let question: String
  let answer: String
  let mechanics: String
  let mechanicsOpen: Bool
  let suggestedEdit: String?
  let anchor: Selection
  let citations: [Citation]
  let open: Bool
  var latest = false
}
struct EditEntry {
  let id: String
  let summary: String
  let page: Int?
  let createdAt: String
  let canUndo: Bool
  var title: String { page.map { "\(summary) · p. \($0)" } ?? summary }
}
struct CheckpointEntry {
  let id: String
  let number: Int
  let label: String
  let createdAt: String
}
enum ChatItem {
  case turn(ChatTurn)
  case receipt(EditEntry)
}
struct BladeState {
  var chat: [ChatItem] = []
  var activeEditCount = 0
  var edits: [EditEntry] = []
  var checkpoints: [CheckpointEntry] = []
  var originalAvailable = false
  var originalIsCurrent = false
  var passive = false
  var canExport = true
  var controls: [String: Any] = [:]
  var historyTitle: String { activeEditCount > 0 ? "History (\(activeEditCount))" : "History" }
  init() {}
  init(_ message: [String: Any]) throws {
    func rows(_ key: String) throws -> [[String: Any]] {
      guard let rows = message[key] as? [[String: Any]] else {
        throw Failure("blade_state requires \(key)")
      }
      return rows
    }
    func string(_ row: [String: Any], _ key: String) throws -> String {
      guard let value = row[key] as? String else { throw Failure("blade_state requires \(key)") }
      return value
    }
    func edit(_ row: [String: Any], canUndo: Bool) throws -> EditEntry {
      let label = row["anchor_label"] as? String ?? ""
      let page = label.range(of: #"^p\d+"#, options: .regularExpression)
        .flatMap { Int(label[$0].dropFirst()) }
      return EditEntry(
        id: try string(row, "tx_id"), summary: try string(row, "summary"), page: page,
        createdAt: try string(row, "created_at"), canUndo: canUndo)
    }
    guard let count = message["active_edit_count"] as? Int else {
      throw Failure("blade_state requires active_edit_count")
    }
    activeEditCount = count
    var lastTurn: [String: Int] = [:]
    for row in try rows("chat_items") {
      switch row["kind"] as? String {
      case "thread":
        guard let turn = (row["turns"] as? [[String: Any]])?.first else {
          throw Failure("Thread item requires a turn")
        }
        let anchor = (row["anchor"] as? [String: Any])?["locator"] as? [String: Any] ?? [:]
        // The CLI records rectangles as [x, y, width, height]; the page UI records an object.
        let list = (anchor["rect_pt"] as? [NSNumber]).flatMap { $0.count == 4 ? $0 : nil }
        let rect =
          list.map { ["x": $0[0], "y": $0[1], "width": $0[2], "height": $0[3]] as [String: Any] }
          ?? anchor["rect_pt"] as? [String: Any]
        let id = try string(row, "thread_id")
        let answer = try string(turn, "answer")
        let suggestion = (turn["suggested_edit"] as? String)?
          .trimmingCharacters(in: .whitespacesAndNewlines)
        // Stored citations are text from the model or parsed {label, locator} records.
        let cited = (turn["citations"] as? [Any] ?? []).compactMap {
          $0 as? String ?? ($0 as? [String: Any])?["label"] as? String
        }
        lastTurn[id] = chat.count
        chat.append(
          .turn(
            ChatTurn(
              threadID: id, turnIndex: row["turn_index"] as? Int ?? 0,
              question: try string(turn, "question"), answer: answer,
              mechanics: (turn["mechanics"] as? String ?? "").trimmingCharacters(
                in: .whitespacesAndNewlines),
              mechanicsOpen: turn["mechanics_open"] as? Bool ?? false,
              suggestedEdit: suggestion?.isEmpty == false ? suggestion : nil,
              anchor: Selection(
                .reply, page: anchor["page"] as? Int, rect: rect,
                quote: anchor["quote"] as? String ?? "", threadID: id),
              citations: citations(
                in: ([answer] + cited.map { $0.hasPrefix("[") ? $0 : "[\($0)]" }).joined(
                  separator: " ")),
              open: row["status"] as? String == "open")))
      case "edit_receipt":
        chat.append(.receipt(try edit(row, canUndo: row["can_undo"] as? Bool ?? false)))
      default: throw Failure("Unknown chat item")
      }
    }
    for index in lastTurn.values {
      if case .turn(var turn) = chat[index] {
        turn.latest = true
        chat[index] = .turn(turn)
      }
    }
    edits = try rows("transactions").filter { $0["status"] as? String == "active" }
      .map { try edit($0, canUndo: true) }
    checkpoints = try rows("checkpoints").map { row in
      guard let number = row["number"] as? Int else { throw Failure("Checkpoint requires number") }
      return CheckpointEntry(
        id: try string(row, "checkpoint_id"), number: number, label: try string(row, "label"),
        createdAt: try string(row, "created_at"))
    }
    let original = message["original"] as? [String: Any] ?? [:]
    originalAvailable = original["available"] as? Bool ?? false
    originalIsCurrent = original["is_current"] as? Bool ?? false
    let capabilities = message["capabilities"] as? [String: Any] ?? [:]
    passive = capabilities["passive"] as? Bool ?? false
    canExport = capabilities["can_export"] as? Bool ?? true
    controls = message["model_controls"] as? [String: Any] ?? [:]
  }
}

class FlippedClipView: NSClipView {
  override var isFlipped: Bool { true }
}
/// Blade colors are fixed because the blade is always dark, whatever the system appearance.
enum Ink {
  static let text = NSColor(white: 1, alpha: 0.92)
  static let quiet = NSColor(white: 1, alpha: 0.68)
  static let line = NSColor(white: 1, alpha: 0.16)
  static let scrim = hex("#081324").withAlphaComponent(0.50)
  static let bubble = hex("#0F2442").withAlphaComponent(0.78)
  static let receipt = hex("#0A2922").withAlphaComponent(0.80)
  static let receiptLine = hex("#34D399").withAlphaComponent(0.36)
  static let history = hex("#0C1A2B").withAlphaComponent(0.76)
  static let target = hex("#0C2542").withAlphaComponent(0.90)
  static let entry = hex("#050C17").withAlphaComponent(0.72)
  static let answer = hex("#091628").withAlphaComponent(0.78)
  static let footer = hex("#081426").withAlphaComponent(0.76)
  static let placeholder = NSColor(white: 1, alpha: 0.56)
  static let green = hex("#86EFAC")
  static let gold = NSColor(srgbRed: 0.96, green: 0.78, blue: 0.36, alpha: 1)
  static let red = NSColor(srgbRed: 1, green: 0.62, blue: 0.58, alpha: 1)
  static let sky = hex("#38BDF8")
  static let skyLine = hex("#7DD3FC")
  static let slate = hex("#94A3B8")
  static let sapphire = hex("#09172A")
  static let sapphireLight = hex("#102A4C")
  private static func hex(_ value: String) -> NSColor { try! color(value) }
}
final class ActionButton: NSButton {
  private var handler: () -> Void = {}
  convenience init(
    _ title: String, quiet: Bool = false, tip: String? = nil, handler: @escaping () -> Void
  ) {
    self.init(title: title, target: nil, action: nil)
    self.handler = handler
    target = self
    action = #selector(fire)
    controlSize = .small
    font = .systemFont(ofSize: 11, weight: quiet ? .regular : .medium)
    toolTip = tip
    if quiet {
      isBordered = false
      contentTintColor = Ink.quiet
    } else {
      bezelStyle = .rounded
    }
    setContentCompressionResistancePriority(.required, for: .horizontal)
  }
  convenience init(symbol: String, label: String, tip: String, handler: @escaping () -> Void) {
    self.init("", quiet: true, tip: tip, handler: handler)
    image = NSImage(systemSymbolName: symbol, accessibilityDescription: label)
    imagePosition = .imageOnly
    setAccessibilityLabel(label)
    widthAnchor.constraint(greaterThanOrEqualToConstant: 24).isActive = true
    heightAnchor.constraint(greaterThanOrEqualToConstant: 24).isActive = true
  }
  @objc private func fire() { handler() }
}
/// Wraps while typing and grows to about six lines, then scrolls inside the field.
final class ComposerField: NSTextField {
  override var intrinsicContentSize: NSSize {
    let bounds = NSRect(x: 0, y: 0, width: preferredMaxLayoutWidth, height: 10_000)
    let height = cell?.cellSize(forBounds: bounds).height ?? 17
    return NSSize(width: NSView.noIntrinsicMetric, height: min(100, max(17, height)))
  }
}
/// The brand bar: sapphire glass, lit along its top edge. It is slightly translucent, so the
/// blade's material still shows through.
final class Masthead: NSView {
  static let height: CGFloat = 46
  let brand = NSTextField(labelWithString: "")
  init(trailing: NSView) {
    super.init(frame: .zero)
    let name = NSMutableAttributedString(
      string: "agent-do ",
      attributes: [
        .font: NSFont.systemFont(ofSize: 11.5, weight: .medium), .foregroundColor: Ink.slate,
      ])
    name.append(
      NSAttributedString(
        string: "glass",
        attributes: [
          .font: NSFont.systemFont(ofSize: 13, weight: .bold), .foregroundColor: Ink.sky,
        ]))
    brand.attributedStringValue = name
    let mark = NSImageView()
    mark.image = NSImage(
      systemSymbolName: "square.stack.3d.up.fill", accessibilityDescription: nil)
    mark.symbolConfiguration = .init(pointSize: 15, weight: .medium)
    mark.contentTintColor = Ink.sky
    mark.setAccessibilityElement(false)
    for view in [mark, brand, trailing] {
      view.translatesAutoresizingMaskIntoConstraints = false
      addSubview(view)
      view.centerYAnchor.constraint(equalTo: centerYAnchor).isActive = true
    }
    NSLayoutConstraint.activate([
      heightAnchor.constraint(equalToConstant: Self.height),
      mark.leadingAnchor.constraint(equalTo: leadingAnchor, constant: CompanionBlade.inset),
      brand.leadingAnchor.constraint(equalTo: mark.trailingAnchor, constant: 7),
      trailing.leadingAnchor.constraint(greaterThanOrEqualTo: brand.trailingAnchor, constant: 8),
      trailing.trailingAnchor.constraint(
        equalTo: trailingAnchor, constant: -CompanionBlade.inset),
    ])
  }
  required init?(coder: NSCoder) { nil }
  override func draw(_ dirtyRect: NSRect) {
    NSGradient(
      starting: Ink.sapphire.withAlphaComponent(0.92),
      ending: Ink.sapphireLight.withAlphaComponent(0.92))?.draw(in: bounds, angle: -90)
    Ink.sky.withAlphaComponent(0.45).setFill()
    NSRect(x: 0, y: bounds.maxY - 1, width: bounds.width, height: 1).fill(using: .sourceOver)
    Ink.skyLine.withAlphaComponent(0.18).setFill()
    NSRect(x: 0, y: 0, width: bounds.width, height: 1).fill(using: .sourceOver)
  }
}
/// One node of the version tree. Rows touch, so their lines join into a single rail.
final class RailNode: NSView {
  let symbol: String
  let color: NSColor
  let first: Bool
  let last: Bool
  init(_ symbol: String, _ color: NSColor, first: Bool, last: Bool) {
    (self.symbol, self.color, self.first, self.last) = (symbol, color, first, last)
    super.init(frame: .zero)
    setAccessibilityElement(false)
  }
  required init?(coder: NSCoder) { nil }
  override var isFlipped: Bool { true }
  override func draw(_ dirtyRect: NSRect) {
    let glyph = NSAttributedString(
      string: symbol, attributes: [.font: NSFont.systemFont(ofSize: 13), .foregroundColor: color])
    let size = glyph.size()
    let top: CGFloat = 9
    Ink.line.setFill()
    if !first { NSRect(x: bounds.midX - 0.5, y: 0, width: 1, height: top - 1).fill() }
    if !last {
      let start = top + size.height + 1
      NSRect(x: bounds.midX - 0.5, y: start, width: 1, height: max(0, bounds.height - start)).fill()
    }
    glyph.draw(at: NSPoint(x: bounds.midX - size.width / 2, y: top))
  }
}

/// Public progress from the pipe. The thought field is a short user-facing status caption.
struct TurnProgress {
  struct Step {
    let id: String
    let label: String
    let state: String
  }
  var active: Bool
  let elapsed: TimeInterval
  let bossMode: Bool
  let bossName: String
  let bossHP: Double
  let sceneFamily: String
  let sceneCompletion: String
  let backdropAsset: String
  let actorAsset: String
  let moteAsset: String
  let propAsset: String
  let gaugeMode: String

  static func battleProp(_ name: String) -> String {
    for kind in ["Hydra", "Wyrm", "Lich", "Specter"] where name.contains(kind) {
      return "boss-" + kind.lowercased()
    }
    return "boss-golem"
  }
  let thought: String
  var steps: [Step]
  var failed: Bool { steps.contains { $0.state == "failed" } }

  init(_ message: [String: Any]) throws {
    guard let active = message["active"] as? Bool,
      let milliseconds = message["elapsed_ms"] as? Int, milliseconds >= 0,
      let boss = message["boss_mode"] as? Bool,
      let name = message["boss_name"] as? String,
      let hp = message["boss_hp"] as? Double, hp.isFinite,
      let thought = message["thought"] as? String,
      let rows = message["steps"] as? [[String: Any]], !rows.isEmpty
    else { throw Failure("Invalid progress payload") }
    var ids = Set<String>()
    steps = try rows.map { row in
      guard let id = row["id"] as? String, !id.isEmpty, ids.insert(id).inserted,
        let label = row["label"] as? String, !label.isEmpty,
        let state = row["state"] as? String,
        ["done", "active", "pending", "failed"].contains(state)
      else { throw Failure("Invalid progress step") }
      return Step(id: id, label: label, state: state)
    }
    self.active = active
    elapsed = Double(milliseconds) / 1000
    bossMode = boss
    bossName = name
    bossHP = min(1, max(0, hp))
    sceneFamily = message["scene_family"] as? String ?? "battle"
    sceneCompletion = message["scene_completion"] as? String ?? "VICTORY!"
    backdropAsset = message["backdrop_asset"] as? String ?? "arena-bg"
    actorAsset = message["actor_asset"] as? String ?? "prism-hero"
    moteAsset = message["mote_asset"] as? String ?? "prism-slash"
    propAsset = message["prop_asset"] as? String ?? Self.battleProp(name)
    gaugeMode = message["gauge_mode"] as? String ?? "drain"
    guard ["discovery", "craft", "battle"].contains(sceneFamily),
      ["fill", "drain"].contains(gaugeMode)
    else { throw Failure("Invalid progress scene") }
    self.thought = String(
      thought.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ").prefix(240))
  }
  static var optimistic: TurnProgress {
    try! TurnProgress([
      "active": true, "elapsed_ms": 0, "boss_mode": false, "boss_name": "", "boss_hp": 1.0,
      "thought": "",
      "steps": [
        ["id": "locate", "label": "Reading selection and context", "state": "active"],
        ["id": "think", "label": "Analyzing request", "state": "pending"],
      ],
    ])
  }
}

/// The bundled sprite strips are decoded once, then cropped and drawn without interpolation.
final class BossBattleView: NSView {
  static let spriteDirectory: URL = {
    if let path = ProcessInfo.processInfo.environment["AGENT_DO_GLASS_SPRITES_DIR"] {
      return URL(fileURLWithPath: path)
    }
    return URL(fileURLWithPath: #filePath).deletingLastPathComponent()
      .appendingPathComponent("assets/sprites")
  }()
  static let assetNames: [String] = {
    let url = spriteDirectory.appendingPathComponent("sprites.json")
    guard let data = try? Data(contentsOf: url),
      let manifest = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
      let assets = manifest["assets"] as? [String: [String: Any]], !assets.isEmpty,
      assets.keys.allSatisfy({
        !$0.isEmpty && !$0.contains("/") && !$0.contains("\\") && !$0.contains("\0")
      })
    else {
      emit(["ok": false, "error": "Missing or malformed sprite manifest: \(url.path)"])
      exit(1)
    }
    return assets.keys.sorted()
  }()
  static let sprites: [String: CGImage] = {
    var images = [String: CGImage]()
    for name in assetNames {
      let url = spriteDirectory.appendingPathComponent(name + ".png")
      if let source = CGImageSourceCreateWithURL(url as CFURL, nil),
        let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
      {
        images[name] = image
      }
    }
    return images
  }()
  private(set) var bossName = ""
  private(set) var hp = 1.0
  private(set) var victory = false
  private var recoilUntil = -Double.infinity
  var phase = 0.0 { didSet { needsDisplay = true } }
  var reduceMotion: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
  override var isFlipped: Bool { true }
  private(set) var sceneFamily = "battle"
  private(set) var sceneCompletion = "VICTORY!"
  private(set) var backdropAsset = "arena-bg"
  private(set) var actorAsset = "prism-hero"
  private(set) var moteAsset = "prism-slash"
  private(set) var propAsset = "boss-golem"
  private(set) var gaugeMode = "drain"
  var fills: Bool { gaugeMode == "fill" }
  var propOpacity: CGFloat { victory && !fills ? 0.28 : 1 }
  var caption: String { victory ? sceneCompletion : bossName.uppercased() }
  func update(_ progress: TurnProgress, victory: Bool = false) {
    let sameScene = progress.bossName == bossName && progress.propAsset == propAsset
    if sameScene && progress.gaugeMode == "drain" && progress.bossHP < hp {
      recoilUntil = phase + 2
    }
    if !sameScene { recoilUntil = -Double.infinity }
    bossName = progress.bossName
    sceneFamily = progress.sceneFamily
    sceneCompletion = progress.sceneCompletion
    backdropAsset = progress.backdropAsset
    actorAsset = progress.actorAsset
    moteAsset = progress.moteAsset
    propAsset = progress.propAsset
    gaugeMode = progress.gaugeMode
    hp = victory ? (fills ? 1 : 0) : progress.bossHP
    self.victory = victory
    setAccessibilityElement(true)
    setAccessibilityLabel(victory ? "\(sceneCompletion) \(bossName)" : bossName)
    setAccessibilityValue("\(Int(hp * 100)) percent \(fills ? "complete" : "remaining")")
    needsDisplay = true
  }
  // phase advances at eight ticks per second; each attack occupies four frames.
  func animation(reduced: Bool) -> (hero: Int, boss: Int, travel: Double?, hit: Bool) {
    if victory { return (3, 3, nil, false) }
    if reduced { return (0, 0, nil, false) }
    let beat = max(0, phase).truncatingRemainder(dividingBy: 4)
    let travel: Double? = beat >= 2 ? (beat - 2) / 2 : nil
    let hit = !fills && (phase < recoilUntil || (travel ?? 0) > 0.78)
    let propFrame = fills ? Int(max(0, phase)) % 3 : (hit ? 3 : [0, 1, 0, 2][Int(beat)])
    return ([0, 0, 1, 2][Int(beat)], propFrame, travel, hit)
  }
  override func draw(_ dirtyRect: NSRect) {
    guard let context = NSGraphicsContext.current?.cgContext else { return }
    context.saveGState()
    defer { context.restoreGState() }
    context.interpolationQuality = .none
    context.setShouldAntialias(false)
    NSGraphicsContext.current?.imageInterpolation = .none
    NSBezierPath(roundedRect: bounds, xRadius: 7, yRadius: 7).addClip()
    (try! color("#060E1C")).setFill()
    bounds.fill()
    // CoreGraphics images need a local vertical flip inside this flipped AppKit view.
    func image(_ image: CGImage, in rect: CGRect, alpha: CGFloat = 1, flash: CGFloat = 0) {
      context.saveGState()
      context.setAlpha(alpha)
      context.translateBy(x: rect.minX, y: rect.maxY)
      context.scaleBy(x: 1, y: -1)
      let target = CGRect(origin: .zero, size: rect.size)
      context.draw(image, in: target)
      if flash > 0 {
        context.clip(to: target, mask: image)
        context.setBlendMode(.plusLighter)
        context.setFillColor(Ink.skyLine.withAlphaComponent(flash).cgColor)
        context.fill(target)
      }
      context.restoreGState()
    }
    func sprite(
      _ name: String, frame: Int, in rect: CGRect, alpha: CGFloat = 1,
      flash: CGFloat = 0, glow: Bool = false
    ) {
      guard let strip = Self.sprites[name],
        let tile = strip.cropping(to: CGRect(x: frame * 64, y: 0, width: 64, height: 64))
      else { return }
      context.saveGState()
      if glow {
        context.setBlendMode(.plusLighter)
        context.setShadow(offset: .zero, blur: 3, color: Ink.sky.withAlphaComponent(0.5).cgColor)
      }
      image(tile, in: rect, alpha: alpha, flash: flash)
      context.restoreGState()
    }
    if let background = Self.sprites[backdropAsset] {
      let scale = max(
        bounds.width / CGFloat(background.width), bounds.height / CGFloat(background.height))
      let size = CGSize(
        width: CGFloat(background.width) * scale, height: CGFloat(background.height) * scale)
      image(
        background,
        in: CGRect(
          x: (bounds.width - size.width) / 2,
          y: (bounds.height - size.height) / 2, width: size.width, height: size.height))
    }
    let pose = animation(reduced: reduceMotion)
    sprite(
      actorAsset, frame: pose.hero,
      in: CGRect(x: 12, y: bounds.height - 50, width: 48, height: 48))
    if let travel = pose.travel {
      sprite(
        moteAsset, frame: min(3, Int(travel * 4)),
        in: CGRect(
          x: 52 + CGFloat(travel) * max(0, bounds.width - 126),
          y: bounds.height - 40, width: 34, height: 34), glow: true)
    }
    let radiance: CGFloat =
      fills
      ? (victory ? 0.25 : reduceMotion ? 0 : CGFloat(sin((pose.travel ?? 0) * .pi)) * 0.22)
      : (pose.hit ? 0.65 : 0)
    sprite(
      propAsset, frame: pose.boss,
      in: CGRect(
        x: bounds.width - 62 + (pose.hit ? 2 : 0),
        y: bounds.height - 52 + (victory && !fills ? 4 : 0), width: 50, height: 50),
      alpha: propOpacity,
      flash: radiance,
      glow: fills && victory)
    let hud = CGRect(x: 64, y: 4, width: max(0, bounds.width - 128), height: 25)
    (try! color("#060E1C")).withAlphaComponent(0.85).setFill()
    NSBezierPath(roundedRect: hud, xRadius: 3, yRadius: 3).fill()
    (caption as NSString).draw(
      in: hud.insetBy(dx: 4, dy: 1),
      withAttributes: [
        .font: NSFont.monospacedSystemFont(ofSize: 9.5, weight: .bold),
        .foregroundColor: victory ? Ink.skyLine : Ink.text,
      ])
    let rail = CGRect(x: hud.minX + 4, y: 20, width: hud.width - 8, height: 5)
    (try! color("#060E1C")).setFill()
    rail.fill()
    context.saveGState()
    let gaugeColor = fills && sceneFamily == "craft" ? Ink.gold : Ink.sky
    if victory && fills {
      context.setShadow(offset: .zero, blur: 4, color: gaugeColor.cgColor)
    }
    gaugeColor.setFill()
    CGRect(x: rail.minX, y: rail.minY, width: rail.width * hp, height: 5).fill()
    context.restoreGState()
    Ink.skyLine.setFill()
    CGRect(x: rail.minX, y: rail.minY, width: rail.width * hp, height: 1).fill()
    (try! color("#060E1C")).setFill()
    for x in stride(from: rail.minX, to: rail.maxX, by: 8) {
      CGRect(x: x, y: rail.minY, width: 1, height: rail.height).fill()
    }
    context.setShouldAntialias(true)
    context.setShadow(offset: .zero, blur: 2, color: Ink.sky.withAlphaComponent(0.25).cgColor)
    Ink.sky.withAlphaComponent(0.35).setStroke()
    NSBezierPath(roundedRect: bounds.insetBy(dx: 0.5, dy: 0.5), xRadius: 7, yRadius: 7).stroke()
  }
}

/// A stable card updated in place, with one window-scoped clock for spinner, time and arena.
final class ProgressCard: NSStackView {
  let boss = BossBattleView()
  let elapsed = NSTextField(labelWithString: "0.0s")
  let checklist = NSStackView()
  let thought = NSTextField(wrappingLabelWithString: "")
  private(set) var progress: TurnProgress
  private(set) var victoryUntil: TimeInterval?
  var onFinish: () -> Void = {}
  private var observedAt: TimeInterval
  private var timer: Timer?
  private var stepIndicators = [NSTextField]()
  private let frames = Array("⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
  private static var now: TimeInterval { ProcessInfo.processInfo.systemUptime }

  init(_ progress: TurnProgress) {
    self.progress = progress
    observedAt = Self.now
    super.init(frame: .zero)
    orientation = .vertical
    alignment = .leading
    spacing = 7
    edgeInsets = NSEdgeInsets(top: 10, left: 10, bottom: 10, right: 10)
    wantsLayer = true
    layer?.backgroundColor = (try! color("#0B192E")).withAlphaComponent(0.82).cgColor
    layer?.borderColor = (try! color("#1E3A5F")).cgColor
    layer?.borderWidth = 1
    layer?.cornerRadius = 8
    let width = CompanionBlade.content - 20
    widthAnchor.constraint(equalToConstant: CompanionBlade.content).isActive = true
    boss.widthAnchor.constraint(equalToConstant: width).isActive = true
    boss.heightAnchor.constraint(equalToConstant: 68).isActive = true
    addArrangedSubview(boss)
    elapsed.font = .monospacedDigitSystemFont(ofSize: 10, weight: .medium)
    elapsed.textColor = Ink.skyLine
    elapsed.setContentCompressionResistancePriority(.required, for: .horizontal)
    elapsed.setContentHuggingPriority(.required, for: .horizontal)
    checklist.widthAnchor.constraint(equalToConstant: width).isActive = true
    checklist.orientation = .vertical
    checklist.alignment = .leading
    checklist.spacing = 4
    addArrangedSubview(checklist)
    thought.font = .systemFont(ofSize: 11)
    thought.textColor = Ink.slate
    thought.maximumNumberOfLines = 2
    thought.cell?.truncatesLastVisibleLine = true
    thought.preferredMaxLayoutWidth = width
    thought.widthAnchor.constraint(equalToConstant: width).isActive = true
    addArrangedSubview(thought)
    update(progress)
  }
  required init?(coder: NSCoder) { nil }
  deinit { timer?.invalidate() }
  override func viewDidMoveToWindow() {
    super.viewDidMoveToWindow()
    timer?.invalidate()
    timer = nil
    guard window != nil else { return }
    let clock = Timer(timeInterval: 0.12, repeats: true) { [weak self] _ in
      MainActor.assumeIsolated { self?.advance(at: Self.now) }
    }
    timer = clock
    RunLoop.main.add(clock, forMode: .common)
  }
  func update(_ next: TurnProgress) {
    progress = next
    observedAt = Self.now
    victoryUntil = nil
    boss.isHidden = !next.bossMode
    boss.update(next)
    let detail = next.thought.trimmingCharacters(in: .whitespacesAndNewlines)
    thought.stringValue = detail
    thought.toolTip = detail
    thought.isHidden = detail.isEmpty || next.steps.contains { $0.label == detail }
    elapsed.removeFromSuperview()
    for view in checklist.arrangedSubviews { view.removeFromSuperview() }
    stepIndicators = []
    let timedStep =
      next.steps.firstIndex { $0.state == "active" }
      ?? next.steps.lastIndex { $0.state == "done" }
    elapsed.textColor = next.active ? Ink.skyLine : Ink.slate
    for (index, step) in next.steps.enumerated() {
      let mark = NSTextField(
        labelWithString:
          step.state == "done"
          ? "✓" : step.state == "active" ? "⠋" : step.state == "failed" ? "✕" : "○")
      mark.textColor =
        step.state == "failed"
        ? .systemRed
        : step.state == "pending" ? Ink.quiet : Ink.sky
      mark.font = .monospacedSystemFont(ofSize: 11, weight: .medium)
      mark.widthAnchor.constraint(equalToConstant: 15).isActive = true
      mark.setAccessibilityLabel(step.state)
      let label = NSTextField(wrappingLabelWithString: step.label)
      label.font = .systemFont(ofSize: 11, weight: step.state == "active" ? .semibold : .regular)
      label.textColor =
        step.state == "active"
        ? Ink.text : Ink.quiet
      label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
      let spacer = NSView()
      spacer.widthAnchor.constraint(equalToConstant: 0).isActive = true
      let row = NSStackView(views: [mark, label, spacer])
      row.spacing = 5
      row.distribution = .fill
      row.alignment = .top
      row.widthAnchor.constraint(equalToConstant: CompanionBlade.content - 20).isActive = true
      if index == timedStep { row.addArrangedSubview(elapsed) }
      checklist.addArrangedSubview(row)
      if step.state == "active" { stepIndicators.append(mark) }
    }
    advance(at: observedAt)
  }
  func finish(success: Bool, terminal: TurnProgress? = nil) {
    guard victoryUntil == nil else { return }
    let encounteredBoss = !boss.isHidden || terminal?.bossMode == true
    if let terminal { update(terminal) }
    guard success, encounteredBoss else {
      stop()
      onFinish()
      return
    }
    var completed = progress
    completed.active = false
    completed.steps = completed.steps.map { .init(id: $0.id, label: $0.label, state: "done") }
    update(completed)
    boss.isHidden = false
    boss.update(completed, victory: true)
    victoryUntil = Self.now + 1.25
    needsDisplay = true
  }
  func stop() {
    timer?.invalidate()
    timer = nil
  }
  func advance(at now: TimeInterval) {
    if let deadline = victoryUntil {
      if now >= deadline {
        stop()
        onFinish()
      }
      return
    }
    let seconds = progress.elapsed + (progress.active ? max(0, now - observedAt) : 0)
    elapsed.stringValue = String(format: "%.1fs", seconds)
    let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    let frame = reduced ? "•" : String(frames[Int(seconds / 0.12) % frames.count])
    for mark in stepIndicators { mark.stringValue = frame }
    boss.phase = reduced ? 0 : seconds * 8
  }
}

/// Render the actual view tree offscreen at Retina scale, without creating an application or window.
@MainActor func progressVisualSelfTest() throws -> [String: Any] {
  func fields(_ view: NSView) -> [NSTextField] { descendants(view, NSTextField.self) }
  func bitmap(_ view: NSView) throws -> NSBitmapImageRep {
    view.layoutSubtreeIfNeeded()
    let size = view.fittingSize
    view.frame = CGRect(origin: .zero, size: size)
    view.layoutSubtreeIfNeeded()
    guard
      let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)
    else { throw Failure("Cannot allocate progress preview") }
    rep.size = size
    view.cacheDisplay(in: view.bounds, to: rep)
    return rep
  }
  var payload: [String: Any] = [
    "active": true, "elapsed_ms": 14200, "boss_mode": true,
    "boss_name": "Line-Wrap Hydra", "boss_hp": 0.55,
    "thought": "Tightening the Brief 00 hero heading to fit cleanly on one line.",
    "steps": [
      ["id": "locate", "label": "Locking target and layout", "state": "done"],
      ["id": "think", "label": "Neon drafting response", "state": "active"],
      ["id": "verify", "label": "Verifying and typesetting", "state": "pending"],
      ["id": "publish", "label": "Saving checkpoint", "state": "pending"],
    ],
  ]
  let card = ProgressCard(try TurnProgress(payload))
  let rep = try bitmap(card)
  for stepRow in card.checklist.arrangedSubviews {
    let label = fields(stepRow)[1]
    try require(
      label.frame.width > 100 && label.frame.height > 0,
      "Every checklist label must remain visible: \(label.stringValue), \(label.frame)")
  }
  let row = card.checklist.arrangedSubviews[1]
  try require(
    fields(card).filter { $0.stringValue == "Neon drafting response" }.count == 1
      && card.elapsed.superview === row && card.arrangedSubviews.count == 3,
    "The active label must appear only once, with its timer inside the checklist row")
  try require(
    card.elapsed.stringValue == "14.2s" && card.boss.frame.height == 68,
    "Preview time or arena height changed")
  try require(
    abs(card.elapsed.alignmentRect(forFrame: card.elapsed.frame).maxX - row.bounds.width) < 1,
    "Elapsed time must align with the row trailing edge: \(card.elapsed.frame) in \(row.bounds)")
  var assetSizes = [String: [Int]]()
  for name in BossBattleView.assetNames {
    guard let image = BossBattleView.sprites[name], image.width > 0, image.height > 0 else {
      throw Failure("Missing or invalid sprite asset: \(name)")
    }
    assetSizes[name] = [image.width, image.height]
  }
  // Check pixels in the arena itself, not just checklist text or the surrounding card.
  let arenaRep = NSBitmapImageRep(
    bitmapDataPlanes: nil, pixelsWide: 544, pixelsHigh: 136,
    bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
    colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
  arenaRep.size = card.boss.bounds.size
  card.boss.cacheDisplay(in: card.boss.bounds, to: arenaRep)
  var colors = Set<UInt32>()
  if let bytes = arenaRep.bitmapData {
    for y in 0..<arenaRep.pixelsHigh {
      for x in 0..<arenaRep.pixelsWide {
        let p = bytes + y * arenaRep.bytesPerRow + x * 4
        colors.insert(UInt32(p[0]) << 16 | UInt32(p[1]) << 8 | UInt32(p[2]))
      }
    }
  }
  try require(colors.count > 100, "Arena pixels are uniform or sprites were not rendered")
  if let path = ProcessInfo.processInfo.environment["AGENT_DO_GLASS_BOSS_PREVIEW_PNG"] {
    guard let png = rep.representation(using: .png, properties: [:]) else {
      throw Failure("Cannot encode progress preview")
    }
    try png.write(to: URL(fileURLWithPath: path), options: .atomic)
  }
  for detail in ["", "   \n  ", "Neon drafting response", "Saving checkpoint"] {
    payload["thought"] = detail
    card.update(try TurnProgress(payload))
    try require(card.thought.isHidden, "Empty or repeated stage caption must collapse")
  }
  payload["steps"] = [
    [
      "id": "long",
      "label": String(repeating: "A longer stage label that wraps cleanly. ", count: 3),
      "state": "active",
    ]
  ]
  card.update(try TurnProgress(payload))
  _ = try bitmap(card)
  let longRow = card.checklist.arrangedSubviews[0]
  let label = fields(longRow)[1]
  try require(
    label.frame.height > 20 && label.frame.maxX < card.elapsed.frame.minX
      && longRow.frame.width == CompanionBlade.content - 20,
    "Long stage labels must wrap before the trailing timer")
  payload["active"] = false
  payload["steps"] = [
    ["id": "done", "label": "Completed stage", "state": "done"],
    ["id": "failed", "label": "Failed stage", "state": "failed"],
  ]
  card.update(try TurnProgress(payload))
  try require(
    card.elapsed.superview === card.checklist.arrangedSubviews[0]
      && fields(card.checklist.arrangedSubviews[1])[0].stringValue == "✕"
      && fields(card.checklist.arrangedSubviews[1])[0].textColor == .systemRed,
    "Terminal time must live on the last completed row and failures must show a red cross")
  card.advance(at: ProcessInfo.processInfo.systemUptime + 100)
  try require(card.elapsed.stringValue == "14.2s", "Terminal elapsed time must stop")
  let arena = card.boss
  for (name, asset) in [
    ("Hydra", "hydra"), ("Wyrm", "wyrm"), ("Lich", "lich"),
    ("Specter", "specter"), ("Unknown", "golem"),
  ] {
    payload["boss_name"] = name
    payload["boss_hp"] = 1.0
    arena.update(try TurnProgress(payload))
    try require(arena.propAsset == "boss-" + asset, "Wrong monster strip")
  }
  for (phase, frame) in [(0.0, 0), (1.0, 0), (2.0, 1), (3.0, 2)] {
    arena.phase = phase
    try require(arena.animation(reduced: false).hero == frame, "Wrong hero choreography")
  }
  var combatRenders = Set<Data>()
  for phase in [0.0, 2.5, 3.8] {
    arena.phase = phase
    arena.cacheDisplay(in: arena.bounds, to: arenaRep)
    combatRenders.insert(arenaRep.representation(using: .png, properties: [:])!)
  }
  try require(
    combatRenders.count == (arena.reduceMotion ? 1 : 3),
    "Combat pixels must animate unless Reduce Motion freezes them")
  arena.phase = 3.8
  try require(arena.animation(reduced: false).hit, "Slash impact must trigger recoil")
  arena.phase = 4
  payload["boss_hp"] = 0.5
  arena.update(try TurnProgress(payload))
  try require(arena.animation(reduced: false).boss == 3, "HP damage must trigger recoil")
  arena.phase = 7
  try require(!arena.animation(reduced: false).hit, "Damage recoil must expire")
  let still = arena.animation(reduced: true)
  try require(
    still.hero == 0 && still.boss == 0 && still.travel == nil && !still.hit,
    "Reduce Motion must hold idle frames with no moving projectile or flash")
  card.finish(success: true)
  try require(
    card.elapsed.superview === card.checklist.arrangedSubviews.last,
    "Victory timer must move to the last completed row")
  arena.cacheDisplay(in: arena.bounds, to: arenaRep)
  try require(
    !combatRenders.contains(arenaRep.representation(using: .png, properties: [:])!),
    "Victory must render distinct pixels")
  let victory = arena.animation(reduced: true)
  try require(
    victory.hero == 3 && victory.boss == 3 && victory.travel == nil,
    "Victory must hold the final frames even with Reduce Motion")
  // Exercise every producer scene through the same view and terminal path used by the pipe.
  let manifestURL = BossBattleView.spriteDirectory.appendingPathComponent("sprites.json")
  let manifest =
    try JSONSerialization.jsonObject(with: Data(contentsOf: manifestURL)) as! [String: Any]
  let scenes = manifest["processes"] as! [String: [String: String]]
  try require(scenes.count == 13, "Expected all 13 process scenes")
  try require(
    (manifest["reading_scenes"] as? [String: Any])?.count == 13,
    "Expected all 13 reading scenes")
  try require(
    Set(BossBattleView.sprites.keys) == Set((manifest["assets"] as! [String: Any]).keys),
    "Every manifest asset must decode")
  var sceneResults = [String: [String: Any]]()
  var scenePixels = Set<Data>()
  for (key, scene) in scenes.sorted(by: { $0.key < $1.key }) {
    var scenePayload: [String: Any] = [
      "active": true, "elapsed_ms": 14200, "boss_mode": true,
      "boss_name": scene["title"]!, "boss_hp": 0.55, "thought": "",
      "steps": [["id": "work", "label": "Working", "state": "active"]],
    ]
    for (wire, source) in [
      ("scene_family", "family"), ("scene_completion", "completion"),
      ("backdrop_asset", "backdrop"), ("actor_asset", "actor"),
      ("mote_asset", "mote"), ("prop_asset", "prop"), ("gauge_mode", "gauge_mode"),
    ] { scenePayload[wire] = scene[source] }
    let progress = try TurnProgress(scenePayload)
    card.update(progress)
    arena.phase = 2.5
    arena.cacheDisplay(in: arena.bounds, to: arenaRep)
    let activePNG = arenaRep.representation(using: .png, properties: [:])!
    scenePixels.insert(activePNG)
    let fill = scene["gauge_mode"] == "fill"
    try require(arena.hp == 0.55 && arena.propOpacity == 1, "Active scene gauge or opacity lost")
    if fill {
      for (phase, frame) in [(0.0, 0), (1.0, 1), (2.0, 2), (3.0, 0)] {
        arena.phase = phase
        let pose = arena.animation(reduced: false)
        try require(pose.boss == frame && !pose.hit, "Fill props must cycle without recoil")
      }
    }
    // A terminal payload may report zero HP for historical reasons. Completion owns the endpoint.
    scenePayload["active"] = false
    scenePayload["boss_mode"] = false
    scenePayload["boss_hp"] = 0.0
    card.finish(success: true, terminal: try TurnProgress(scenePayload))
    let pose = arena.animation(reduced: true)
    try require(
      arena.victory && !arena.isHidden && arena.hp == (fill ? 1 : 0)
        && arena.propOpacity == (fill ? 1 : 0.28)
        && pose.hero == 3 && pose.boss == 3 && pose.travel == nil
        && arena.caption == scene["completion"],
      "Wrong completion pose, gauge, opacity or caption for \(key)")
    arena.cacheDisplay(in: arena.bounds, to: arenaRep)
    let completedPNG = arenaRep.representation(using: .png, properties: [:])!
    try require(activePNG != completedPNG, "Completion must change scene pixels: \(key)")
    sceneResults[key] = [
      "family": arena.sceneFamily, "backdrop": arena.backdropAsset, "actor": arena.actorAsset,
      "mote": arena.moteAsset, "prop": arena.propAsset, "gauge_mode": arena.gaugeMode,
      "completion": arena.caption, "gauge": arena.hp, "prop_opacity": arena.propOpacity,
      "actor_frame": pose.hero, "prop_frame": pose.boss,
    ]
    if let path = ProcessInfo.processInfo.environment["AGENT_DO_GLASS_BOSS_PREVIEW_PNG"] {
      let base = URL(fileURLWithPath: path).deletingPathExtension().path
      try activePNG.write(to: URL(fileURLWithPath: "\(base)-\(key)-active.png"), options: .atomic)
      try completedPNG.write(
        to: URL(fileURLWithPath: "\(base)-\(key)-complete.png"), options: .atomic)
    }
    card.advance(at: card.victoryUntil! + 1)
  }
  try require(scenePixels.count == 13, "Every scene must render distinct artwork")
  let fallback = TurnProgress.optimistic
  try require(
    fallback.sceneFamily == "battle" && fallback.sceneCompletion == "VICTORY!"
      && fallback.backdropAsset == "arena-bg" && fallback.actorAsset == "prism-hero"
      && fallback.moteAsset == "prism-slash" && fallback.propAsset == "boss-golem"
      && fallback.gaugeMode == "drain",
    "Legacy payloads must retain Battle defaults")
  return [
    "scenes": sceneResults, "distinct_scene_renders": scenePixels.count,
    "optimistic_labels": fallback.steps.map(\.label),
    "assets": assetSizes, "arena_colors": colors.count,
    "preview_pixels": [rep.pixelsWide, rep.pixelsHigh], "active_label_count": 1,
    "timer_in_active_row": true, "timer_in_terminal_row": true,
  ]
}

/// Test the actual content layers against white, the brightest possible glass backdrop.
/// AppKit's window-server blur is deliberately absent: the white plate reaches the scrim unattenuated.
@MainActor func lightBackgroundSelfTest() throws -> [String: Any] {
  func rgba(_ color: NSColor) throws -> [Double] {
    guard let rgb = color.usingColorSpace(.sRGB) else { throw Failure("Non-RGB blade color") }
    return [rgb.redComponent, rgb.greenComponent, rgb.blueComponent, rgb.alphaComponent]
      .map(Double.init)
  }
  func over(_ foreground: [Double], _ background: [Double]) -> [Double] {
    (0..<3).map { foreground[$0] * foreground[3] + background[$0] * (1 - foreground[3]) }
      + [1]
  }
  func luminance(_ rgb: [Double]) -> Double {
    let linear = rgb.prefix(3).map { $0 <= 0.04045 ? $0 / 12.92 : pow(($0 + 0.055) / 1.055, 2.4) }
    return zip(linear, [0.2126, 0.7152, 0.0722]).map(*).reduce(0, +)
  }
  func fill(_ view: NSView) throws -> [Double] {
    guard let color = view.layer?.backgroundColor else { throw Failure("Missing dark-core fill") }
    return try rgba(NSColor(cgColor: color)!)
  }
  let blade = CompanionBlade()
  blade.pageCount = 3
  blade.frame = NSRect(x: 0, y: 0, width: CompanionBlade.width, height: 850)
  blade.layoutSubtreeIfNeeded()
  try require(
    blade.material == .hudWindow && blade.blendingMode == .behindWindow
      && blade.state == .active && blade.appearance?.name == .darkAqua
      && blade.subviews.first === blade.scrim && blade.scrim.frame == blade.bounds,
    "Dark scrim must cover the live glass beneath its content")
  let panel = over(try fill(blade.scrim), [1, 1, 1, 1])
  let darkPanel = over(try fill(blade.scrim), [0, 0, 0, 1])
  let deltaLuminance = luminance(panel) - luminance(darkPanel)
  try require(deltaLuminance >= 0.06, "Open glass must transmit visible backdrop light")
  var samples = [String: [String: Any]]()
  func check(_ name: String, _ field: NSTextField, minimum: Double, ink: NSColor? = nil) throws {
    var ancestors = [NSView]()
    var next = field.superview
    while let view = next, view !== blade {
      ancestors.append(view)
      next = view.superview
    }
    try require(next === blade, "Contrast sample is outside the blade: \(name)")
    var background = panel
    for view in ancestors.reversed() where view.layer?.backgroundColor != nil {
      background = over(try fill(view), background)
    }
    let foreground = try rgba(ink ?? field.textColor!)
    let text = over(foreground, background)
    let ratio =
      (max(luminance(text), luminance(background)) + 0.05)
      / (min(luminance(text), luminance(background)) + 0.05)
    try require(ratio >= minimum, "White-backdrop contrast \(name): \(ratio) < \(minimum)")
    samples[name] = [
      "foreground": foreground, "background": background, "contrast": ratio, "minimum": minimum,
    ]
  }
  func field(_ text: String, in view: NSView) throws -> NSTextField {
    guard let found = descendants(view, NSTextField.self).first(where: { $0.stringValue == text })
    else { throw Failure("Missing contrast fixture label: \(text)") }
    return found
  }
  let guide = blade.chatStack.arrangedSubviews[0]
  let guideField = descendants(guide, NSTextField.self)[0]
  try check("quick_start", guideField, minimum: 7)
  let guideAccent =
    guideField.attributedStringValue.attribute(
      .foregroundColor, at: 0, effectiveRange: nil) as! NSColor
  try check("quick_start_accent", guideField, minimum: 7, ink: guideAccent)
  try require(try fill(blade.strip) == rgba(Ink.answer), "Navigation needs its own smoked platter")
  blade.showTurnProgress(.optimistic)
  if let progress = blade.progressCard {
    for (index, field) in descendants(progress.checklist, NSTextField.self).enumerated() {
      try check("progress_\(index)", field, minimum: 4.5)
    }
  }
  blade.settle("Ready")
  var state = fixtureState()
  // Keep the complete fixture visible in one offscreen viewport, including both receipt states.
  state["chat_items"] = Array((state["chat_items"] as! [[String: Any]]).prefix(3))
  try blade.update(BladeState(state))
  blade.documentReloaded()
  blade.settle("Ready")
  blade.layoutSubtreeIfNeeded()
  try check("prompt", field("Why?", in: blade.chatStack), minimum: 7)
  try check(
    "answer", field("Growth [p. 3], [pp. 1-2] and [p. 9].", in: blade.chatStack), minimum: 7)
  for item in blade.shown.chat {
    if case .receipt(let edit) = item {
      let label = try field(
        "✎ \(edit.title)" + (edit.canUndo ? "" : " · Undone"), in: blade.chatStack)
      try check(edit.canUndo ? "receipt" : "undone", label, minimum: 7)
    }
  }
  try check("whole_pdf_hint", blade.selectionLabel, minimum: 5.5)
  try check("saved", field("Saved ✓", in: blade), minimum: 5.5)
  try require(
    blade.selectionLabel.isDescendant(of: blade.footerDock)
      && blade.composer.isDescendant(of: blade.footerDock)
      && blade.status.isDescendant(of: blade.footerDock)
      && blade.footerDock.frame.minX == CompanionBlade.inset
      && blade.footerDock.frame.width == CompanionBlade.content
      && blade.footerDock.layer?.cornerRadius == 12,
    "Footer controls and status must share the inset smoked-glass dock")
  try check("composer", blade.composer, minimum: 7)
  guard
    let placeholder = blade.composer.placeholderAttributedString?.attribute(
      .foregroundColor, at: 0, effectiveRange: nil) as? NSColor
  else { throw Failure("Composer placeholder must have an explicit color") }
  try check("placeholder", blade.composer, minimum: 4.5, ink: placeholder)
  for (index, label) in descendants(blade.historyStack, NSTextField.self).enumerated() {
    try check("history_\(index)", label, minimum: 7)
  }
  blade.selection = Selection(.text, page: 1, rect: nil, quote: "Revenue")
  try check("target", blade.selectionLabel, minimum: 7)
  blade.clearSelection()
  blade.layoutSubtreeIfNeeded()

  func bitmap(_ size: NSSize) throws -> NSBitmapImageRep {
    guard
      let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: Int(size.width * 2), pixelsHigh: Int(size.height * 2),
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)
    else { throw Failure("Cannot allocate white-backdrop preview") }
    // Assign the working color space before AppKit draws into this buffer.
    guard let srgb = rep.retagging(with: .sRGB) else {
      throw Failure("Cannot create sRGB blade snapshot")
    }
    srgb.size = size
    return srgb
  }
  guard
    let context = CGContext(
      data: nil, width: Int(blade.bounds.width * 2), height: Int(blade.bounds.height * 2),
      bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
  else {
    throw Failure("Cannot draw white-backdrop preview")
  }
  context.scaleBy(x: 2, y: 2)
  context.setFillColor(CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 1))
  context.fill(blade.bounds)
  // Render the production scrim and root in order, replacing only the unavailable behind-window
  // material with pure white. No application, window, or alternate UI implementation is created.
  for view in blade.subviews where !view.isHidden {
    let content = try bitmap(view.bounds.size)
    view.cacheDisplay(in: view.bounds, to: content)
    guard let image = content.cgImage else { throw Failure("Cannot snapshot blade content") }
    context.draw(image, in: view.frame)
  }
  guard let image = context.makeImage() else { throw Failure("Cannot composite blade preview") }
  let rep = NSBitmapImageRep(cgImage: image)
  rep.size = blade.bounds.size
  // Read the sRGB bytes directly. colorAt returns a calibrated NSColor even for a tagged
  // sRGB bitmap, and converting that color again would apply an incorrect second transform.
  var pixel = [UInt](repeating: 0, count: 4)
  rep.getPixel(&pixel, atX: 10, y: rep.pixelsHigh / 2)
  let panelPixel = pixel.map { Double($0) / 255 }
  try require(
    zip(panelPixel, panel).allSatisfy { abs($0 - $1) < 0.015 },
    "Rendered scrim did not composite over white: \(panelPixel), expected \(panel)")
  if let path = ProcessInfo.processInfo.environment["AGENT_DO_GLASS_LIGHT_BG_PREVIEW_PNG"] {
    guard let png = rep.representation(using: .png, properties: [:]) else {
      throw Failure("Cannot encode white-backdrop preview")
    }
    try png.write(to: URL(fileURLWithPath: path), options: .atomic)
  }
  return [
    "backing": [255, 255, 255], "panel": panel, "panel_pixel": panelPixel,
    "panel_luminance": luminance(panel), "dark_panel": darkPanel,
    "delta_luminance": deltaLuminance, "samples": samples,
    "preview_pixels": [rep.pixelsWide, rep.pixelsHigh],
  ]
}

/// Ask & Edit and History beside the page. It renders blade_state and sends events, and
/// reaches the PDF only through the closures its controller supplies.
final class CompanionBlade: NSVisualEffectView, NSTextFieldDelegate {
  static let width: CGFloat = 320
  static let inset: CGFloat = 14
  static let content = width - 2 * inset

  var send: ([String: Any]) -> Void = { _ in }
  var show: (Selection) -> Void = { _ in }
  var export: (_ sourceID: String, _ suffix: String) -> Void = { _, _ in }
  var releaseHighlight: () -> Void = {}
  var visiblePage: () -> Int? = { nil }
  var pageCount = 0

  private(set) var shown = BladeState()
  private var mechanicsToggles: [String: Bool] = [:]
  private(set) var controls = ModelControls()
  private var controlsPicked = false
  private var pending: [[String: Any]] = []
  private var asked: String?
  private var reloaded = false
  private(set) var progressCard: ProgressCard?
  var selection: Selection? { didSet { showSelection() } }

  let tabs = NSSegmentedControl(
    labels: ["Ask & Edit", "History"], trackingMode: .selectOne, target: nil, action: nil)
  let modelPill = NSButton(title: "", target: nil, action: nil)
  let composer = ComposerField()
  let status = NSTextField(wrappingLabelWithString: "")
  let selectionLabel = NSTextField(labelWithString: "")
  let chatStack = NSStackView()
  let historyStack = NSStackView()
  let scrim = NSView()
  private(set) lazy var newChat = ActionButton(
    "+ New", tip: "Start a fresh thread. Edits and checkpoints stay in History."
  ) { [weak self] in self?.startNewChat() }
  private(set) lazy var sendButton = ActionButton(
    symbol: "arrow.up.circle.fill", label: "Send", tip: "Send (Return)"
  ) { [weak self] in self?.sendPrompt() }
  private(set) lazy var saveCheckpoint = ActionButton(
    "+ Save Checkpoint", tip: "Keep this version so you can return to it"
  ) { [weak self] in self?.dispatch(["type": "save_checkpoint"]) }
  private(set) lazy var exportCopy = ActionButton(
    "Export Copy…", tip: "Save a separate PDF of the current version (⌘⇧S)"
  ) { [weak self] in self?.export("current", "Copy") }
  private(set) lazy var masthead = Masthead(trailing: modelPill)
  private(set) lazy var strip = spread([tabs], [newChat])
  private(set) lazy var clearTarget = ActionButton(
    symbol: "xmark", label: "Clear selection", tip: "Return to the whole PDF"
  ) { [weak self] in self?.clearSelection() }
  private let selectionPill = NSStackView()
  private let entry = NSView()
  private(set) var footerDock = NSStackView()
  private let chatView = NSStackView()
  private let historyView = NSStackView()

  init() {
    super.init(frame: .zero)
    material = .hudWindow
    blendingMode = .behindWindow
    state = .active
    appearance = NSAppearance(named: .darkAqua)
    build()
    showControls()
    showSelection()
    showTab()
    render()
  }
  required init?(coder: NSCoder) { nil }

  // MARK: Events

  func configure(_ message: [String: Any]) throws {
    try controls.configure(message)
    showControls()
  }
  func configured(_ event: [String: Any]) -> [String: Any] {
    event.merging(controls.payload) { _, control in control }
  }
  /// The host handles events in order and answers each with exactly one status.
  func dispatch(_ event: [String: Any]) {
    pending.append(event)
    if kind(event) == "interact" {
      showTurnProgress(.optimistic)
    }
    send(event)
    showProgress()
  }
  private func kind(_ event: [String: Any]?) -> String { event?["type"] as? String ?? "" }
  private func isPending(_ kinds: String...) -> Bool {
    pending.contains { kinds.contains(kind($0)) }
  }
  func sendPrompt() {
    let text = composer.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !text.isEmpty, asked == nil, !isPending("interact") else { return }
    var event = selection?.payload ?? [:]
    event["type"] = "interact"
    event["prompt"] = text
    if selection == nil, let page = visiblePage() { event["visible_page"] = page }
    asked = text
    composer.stringValue = ""
    composer.invalidateIntrinsicContentSize()
    dispatch(configured(event))
    renderChat(scrollToLatest: true)
  }
  func startNewChat() {
    clearSelection()
    dispatch(["type": "new_chat"])
    focusComposer()
  }
  func clearSelection() {
    selection = nil
    releaseHighlight()
  }
  func focusComposer() {
    tabs.selectedSegment = 0
    showTab()
    window?.makeFirstResponder(composer)
  }
  func update(_ next: BladeState) throws {
    if !controlsPicked { try configure(next.controls) }
    let grew = next.chat.count > shown.chat.count
    shown = next
    if kind(pending.first) == "interact" { asked = nil }
    if let id = selection?.threadID,
      !next.chat.contains(where: {
        if case .turn(let turn) = $0 { return turn.threadID == id && turn.open }
        return false
      })
    {
      clearSelection()
    }
    render(scrollToLatest: grew)
  }
  func documentReloaded() { reloaded = true }
  /// "Ready" completes the oldest pending event. Any other text is the reason it failed.
  func settle(_ text: String) {
    let event = pending.isEmpty ? nil : pending.removeFirst()
    if event == nil || kind(event) == "interact" {
      if text != "Ready", let card = progressCard {
        removeProgress(card)
      } else {
        progressCard?.finish(success: true)
      }
    }
    let changed = reloaded
    reloaded = false
    if text == "Ready" {
      switch kind(event) {
      case "save_checkpoint": status.stringValue = "Checkpoint saved ✓"
      case "export_copy":
        let path = event?["path"] as? String ?? ""
        status.stringValue = "Exported \(URL(fileURLWithPath: path).lastPathComponent) ✓"
      default: status.stringValue = changed ? "Saved ✓" : ""
      }
      status.textColor = Ink.quiet
      showProgress()
    } else {
      if kind(event) == "interact" {
        // The question was not recorded, so give the words back unless new ones were typed.
        if composer.stringValue.isEmpty { composer.stringValue = asked ?? "" }
        composer.invalidateIntrinsicContentSize()
        asked = nil
      }
      showProgress()
      status.stringValue = text
      status.textColor = Ink.red
      render()
    }
    status.toolTip = status.stringValue
  }
  func showTurnProgress(_ progress: TurnProgress) {
    if !progress.active {
      // The producer also emits a terminal payload for failed turns.
      if let card = progressCard {
        if progress.failed {
          removeProgress(card)
        } else {
          card.finish(success: true, terminal: progress)
        }
      }
      return
    }
    if let card = progressCard, card.victoryUntil == nil {
      card.update(progress)
      reveal(card)
    } else {
      if let old = progressCard { removeProgress(old) }
      let card = ProgressCard(progress)
      card.onFinish = { [weak self, weak card] in
        guard let self, let card else { return }
        self.removeProgress(card)
      }
      progressCard = card
      renderChat(scrollToLatest: true)
    }
  }
  private func removeProgress(_ card: ProgressCard) {
    card.stop()
    guard progressCard === card else { return }
    progressCard = nil
    renderChat(scrollToLatest: true)
  }
  private func showProgress() {
    if !pending.isEmpty {
      status.stringValue = isPending("interact") ? "Thinking…" : "Working…"
      status.textColor = Ink.quiet
    }
    sendButton.isEnabled = asked == nil && !isPending("interact")
    newChat.isEnabled = !isPending("new_chat")
    saveCheckpoint.isEnabled = !isPending("save_checkpoint")
  }
  @objc private func openModelMenu() {
    controls.menu(target: self, action: #selector(pickControl(_:))).popUp(
      positioning: nil, at: NSPoint(x: 0, y: modelPill.bounds.maxY + 4), in: modelPill)
  }
  @objc func pickControl(_ item: NSMenuItem) {
    guard let choice = item.representedObject as? [String], choice.count == 2 else { return }
    controlsPicked = true
    controls.pick(choice[0], choice[1])
    showControls()
  }
  func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
    guard selector == #selector(NSResponder.insertNewline(_:)) else { return false }
    sendPrompt()
    return true
  }
  func controlTextDidChange(_ notification: Notification) {
    composer.invalidateIntrinsicContentSize()
  }

  // MARK: Layout

  private func label(
    _ text: String, size: CGFloat = 12.5, weight: NSFont.Weight = .regular,
    color: NSColor = Ink.text, width: CGFloat, selectable: Bool = false
  ) -> NSTextField {
    let field = NSTextField(wrappingLabelWithString: text)
    field.font = .systemFont(ofSize: size, weight: weight)
    field.textColor = color
    field.isSelectable = selectable
    field.preferredMaxLayoutWidth = width
    field.widthAnchor.constraint(equalToConstant: width).isActive = true
    return field
  }
  private func row(_ views: [NSView], spacing: CGFloat = 8) -> NSStackView {
    let row = NSStackView(views: views)
    row.spacing = spacing
    return row
  }
  private func card(
    _ views: [NSView], width: CGFloat, fill: NSColor,
    border: NSColor = Ink.skyLine.withAlphaComponent(0.22)
  ) -> NSStackView {
    let card = NSStackView(views: views)
    card.orientation = .vertical
    card.alignment = .leading
    card.spacing = 6
    card.edgeInsets = NSEdgeInsets(top: 8, left: 10, bottom: 8, right: 10)
    card.wantsLayer = true
    card.layer?.backgroundColor = fill.cgColor
    card.layer?.borderWidth = 1
    card.layer?.borderColor = border.cgColor
    card.layer?.cornerRadius = 8
    card.widthAnchor.constraint(equalToConstant: width).isActive = true
    return card
  }
  private func spread(_ leading: [NSView], _ trailing: [NSView]) -> NSStackView {
    let bar = NSStackView()
    bar.setViews(leading, in: .leading)
    bar.setViews(trailing, in: .trailing)
    bar.widthAnchor.constraint(equalToConstant: Self.content).isActive = true
    return bar
  }
  private func scroller(_ stack: NSStackView, spacing: CGFloat) -> NSScrollView {
    stack.orientation = .vertical
    stack.alignment = .leading
    stack.spacing = spacing
    stack.edgeInsets = NSEdgeInsets(top: 4, left: Self.inset, bottom: 12, right: Self.inset)
    stack.translatesAutoresizingMaskIntoConstraints = false
    let scroll = NSScrollView()
    scroll.contentView = FlippedClipView()
    scroll.drawsBackground = false
    scroll.hasVerticalScroller = true
    scroll.scrollerStyle = .overlay
    scroll.autohidesScrollers = true
    scroll.documentView = stack
    NSLayoutConstraint.activate([
      stack.topAnchor.constraint(equalTo: scroll.contentView.topAnchor),
      stack.leadingAnchor.constraint(equalTo: scroll.contentView.leadingAnchor),
      stack.widthAnchor.constraint(equalToConstant: Self.width),
      scroll.widthAnchor.constraint(equalToConstant: Self.width),
    ])
    scroll.setContentHuggingPriority(.defaultLow, for: .vertical)
    return scroll
  }
  private func build() {
    tabs.selectedSegment = 0
    tabs.controlSize = .small
    tabs.font = .systemFont(ofSize: 11, weight: .medium)
    tabs.target = self
    tabs.action = #selector(showTab)
    modelPill.bezelStyle = .rounded
    modelPill.controlSize = .small
    modelPill.font = .systemFont(ofSize: 11, weight: .medium)
    modelPill.target = self
    modelPill.action = #selector(openModelMenu)
    modelPill.toolTip = "Model, effort and route"

    // The largest size at which the whole-PDF hint stays on one line.
    selectionLabel.font = .systemFont(ofSize: 10)
    selectionLabel.lineBreakMode = .byTruncatingTail
    selectionLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    selectionPill.setViews([selectionLabel], in: .leading)
    selectionPill.setViews([clearTarget], in: .trailing)
    selectionPill.edgeInsets = NSEdgeInsets(top: 1, left: 8, bottom: 1, right: 4)
    selectionPill.wantsLayer = true
    selectionPill.layer?.cornerRadius = 8
    selectionPill.layer?.borderWidth = 1
    // Fixed, so the composer stays put when the clear button comes and goes.
    selectionPill.heightAnchor.constraint(equalToConstant: 26).isActive = true
    selectionPill.widthAnchor.constraint(equalToConstant: Self.content - 16).isActive = true

    composer.isBordered = false
    composer.drawsBackground = false
    composer.focusRingType = .none
    composer.font = .systemFont(ofSize: 13)
    composer.textColor = Ink.text
    composer.lineBreakMode = .byWordWrapping
    composer.cell?.wraps = true
    composer.cell?.isScrollable = false
    composer.preferredMaxLayoutWidth = Self.content - 62
    composer.delegate = self
    composer.setAccessibilityLabel("Ask a question or describe a live edit")
    sendButton.contentTintColor = .controlAccentColor
    sendButton.symbolConfiguration = .init(pointSize: 18, weight: .regular)
    for view in [composer, sendButton] {
      view.translatesAutoresizingMaskIntoConstraints = false
      entry.addSubview(view)
    }
    NSLayoutConstraint.activate([
      composer.widthAnchor.constraint(equalToConstant: composer.preferredMaxLayoutWidth),
      composer.leadingAnchor.constraint(equalTo: entry.leadingAnchor, constant: 10),
      composer.topAnchor.constraint(equalTo: entry.topAnchor, constant: 9),
      composer.bottomAnchor.constraint(equalTo: entry.bottomAnchor, constant: -9),
      sendButton.trailingAnchor.constraint(equalTo: entry.trailingAnchor, constant: -6),
      sendButton.bottomAnchor.constraint(equalTo: entry.bottomAnchor, constant: -5),
    ])
    entry.wantsLayer = true
    entry.layer?.cornerRadius = 10
    entry.layer?.borderWidth = 1
    entry.layer?.backgroundColor = Ink.entry.cgColor
    entry.layer?.borderColor = NSColor(white: 1, alpha: 0.22).cgColor
    entry.widthAnchor.constraint(equalToConstant: Self.content - 16).isActive = true

    let historyActions = spread([saveCheckpoint, exportCopy], [])
    historyActions.wantsLayer = true
    historyActions.layer?.backgroundColor = Ink.history.cgColor
    historyActions.layer?.cornerRadius = 8
    for (view, parts) in [
      (chatView, [scroller(chatStack, spacing: 10)]),
      (
        historyView,
        [historyActions, scroller(historyStack, spacing: 0)]
      ),
    ] {
      view.setViews(parts, in: .top)
      view.orientation = .vertical
      view.spacing = 8
    }
    status.font = .systemFont(ofSize: 11)
    status.maximumNumberOfLines = 3
    status.cell?.truncatesLastVisibleLine = true
    status.preferredMaxLayoutWidth = Self.content - 16
    status.setAccessibilityLabel("Status")
    NSLayoutConstraint.activate([
      status.widthAnchor.constraint(equalToConstant: Self.content - 16),
      status.heightAnchor.constraint(greaterThanOrEqualToConstant: 15),
    ])
    // Navigation text also needs a local dark surface when the open sheet is over white.
    strip.wantsLayer = true
    strip.layer?.backgroundColor = Ink.answer.cgColor
    strip.layer?.cornerRadius = 8
    strip.heightAnchor.constraint(equalToConstant: 36).isActive = true
    footerDock = card(
      [selectionPill, entry, status], width: Self.content, fill: Ink.footer,
      border: Ink.skyLine.withAlphaComponent(0.16))
    footerDock.edgeInsets = NSEdgeInsets(top: 8, left: 8, bottom: 8, right: 8)
    footerDock.layer?.cornerRadius = 12
    let root = NSStackView(views: [masthead, strip, chatView, historyView, footerDock])
    root.orientation = .vertical
    root.spacing = 10
    root.setCustomSpacing(4, after: masthead)
    root.setCustomSpacing(4, after: strip)
    root.edgeInsets = NSEdgeInsets(top: 0, left: 0, bottom: 10, right: 0)
    root.translatesAutoresizingMaskIntoConstraints = false
    scrim.wantsLayer = true
    scrim.layer?.backgroundColor = Ink.scrim.cgColor
    scrim.translatesAutoresizingMaskIntoConstraints = false
    addSubview(scrim)
    let hairline = NSView()
    hairline.wantsLayer = true
    hairline.layer?.backgroundColor = Ink.skyLine.withAlphaComponent(0.20).cgColor
    hairline.translatesAutoresizingMaskIntoConstraints = false
    scrim.addSubview(hairline)
    addSubview(root)
    NSLayoutConstraint.activate([
      scrim.leadingAnchor.constraint(equalTo: leadingAnchor),
      scrim.trailingAnchor.constraint(equalTo: trailingAnchor),
      scrim.topAnchor.constraint(equalTo: topAnchor),
      scrim.bottomAnchor.constraint(equalTo: bottomAnchor),
      hairline.leadingAnchor.constraint(equalTo: scrim.leadingAnchor),
      hairline.topAnchor.constraint(equalTo: scrim.topAnchor),
      hairline.bottomAnchor.constraint(equalTo: scrim.bottomAnchor),
      hairline.widthAnchor.constraint(equalToConstant: 1),
      widthAnchor.constraint(equalToConstant: Self.width),
      masthead.widthAnchor.constraint(equalToConstant: Self.width),
      root.leadingAnchor.constraint(equalTo: leadingAnchor),
      root.trailingAnchor.constraint(equalTo: trailingAnchor),
      root.topAnchor.constraint(equalTo: topAnchor),
      root.bottomAnchor.constraint(equalTo: bottomAnchor),
    ])
  }
  @objc func showTab() {
    selectionPill.isHidden = tabs.selectedSegment != 0
    entry.isHidden = tabs.selectedSegment != 0
    chatView.isHidden = tabs.selectedSegment != 0
    newChat.isHidden = tabs.selectedSegment != 0
    historyView.isHidden = tabs.selectedSegment == 0
  }
  private func showControls() {
    modelPill.title = "\(controls.title) ⌄"
    modelPill.setAccessibilityLabel("Model: \(controls.title)")
  }
  private func showSelection() {
    let targeted = selection != nil
    clearTarget.isHidden = !targeted
    selectionLabel.stringValue =
      selection?.label ?? "Whole PDF · Highlight text or ⌥-drag an area to target"
    selectionLabel.toolTip = selection?.quote
    selectionLabel.textColor = targeted ? Ink.sky : Ink.quiet
    selectionPill.layer?.backgroundColor =
      targeted ? Ink.target.cgColor : nil
    selectionPill.layer?.borderColor =
      Ink.sky.withAlphaComponent(targeted ? 0.48 : 0).cgColor
  }

  // MARK: Rendering

  private func render(scrollToLatest: Bool = false) {
    tabs.setLabel(shown.historyTitle, forSegment: 1)
    composer.placeholderAttributedString = NSAttributedString(
      string: shown.passive ? "Ask a question…" : "Ask a question or describe a live edit…",
      attributes: [.foregroundColor: Ink.placeholder, .font: composer.font!])
    exportCopy.isHidden = !shown.canExport
    renderChat(scrollToLatest: scrollToLatest)
    renderHistory()
  }
  private func replace(_ stack: NSStackView, with views: [NSView]) {
    for view in stack.arrangedSubviews { view.removeFromSuperview() }
    for view in views { stack.addArrangedSubview(view) }
  }
  /// A row action that cannot fire twice; the next state or failure redraws it.
  private func verb(
    _ title: String, _ event: [String: Any], quiet: Bool = false,
    tip: String
  ) -> ActionButton {
    weak var made: ActionButton?
    let button = ActionButton(title, quiet: quiet, tip: tip) { [weak self] in
      guard let self else { return }
      made?.isEnabled = false
      self.dispatch(event)
    }
    made = button
    return button
  }
  private func bubble(_ question: String, about anchor: Selection?) -> NSView {
    let width = Self.content - 28
    var parts = [NSView]()
    if let anchor, anchor.page != nil {
      let place = Selection(.text, page: anchor.page, rect: anchor.rect, quote: anchor.quote)
      let link = ActionButton(place.label, quiet: true, tip: "Show on page") { [weak self] in
        self?.show(anchor)
      }
      link.lineBreakMode = .byTruncatingTail
      link.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
      link.widthAnchor.constraint(lessThanOrEqualToConstant: width - 20).isActive = true
      parts.append(link)
    }
    parts.append(label(question, weight: .medium, width: width - 20, selectable: true))
    return spread([], [card(parts, width: width, fill: Ink.bubble)])
  }
  private func views(for turn: ChatTurn) -> [NSView] {
    var answer: [NSView] = [label(turn.answer, width: Self.content - 20, selectable: true)]
    if !turn.mechanics.isEmpty {
      let key = "\(turn.threadID):\(turn.turnIndex)"
      let expanded = mechanicsToggles[key] ?? turn.mechanicsOpen
      let toggle = ActionButton(
        expanded ? "▾ How it works" : "▸ How it works", quiet: true,
        tip: expanded ? "Hide mechanics" : "Show mechanics"
      ) { [weak self] in
        guard let self else { return }
        self.mechanicsToggles[key] = !expanded
        self.renderChat(scrollToLatest: false)
      }
      toggle.setAccessibilityLabel("How it works")
      toggle.setAccessibilityValue(expanded ? "Expanded" : "Collapsed")
      answer.append(toggle)
      if expanded {
        answer.append(
          card(
            [
              label(turn.mechanics, width: Self.content - 40, selectable: true)
            ], width: Self.content - 20, fill: Ink.bubble))
      }
    }
    let pills = turn.citations.map { citation -> NSView in
      // A citation of the discussed page returns to the discussed region.
      let target =
        citation.page == turn.anchor.page
        ? turn.anchor : Selection(.text, page: citation.page, rect: nil, quote: "")
      let exists = citation.page <= pageCount
      let pill = ActionButton(
        citation.title,
        tip: exists ? "Go to page \(citation.page)" : "This PDF has \(pageCount) pages"
      ) { [weak self] in self?.show(target) }
      pill.isEnabled = exists
      return pill
    }
    for start in stride(from: 0, to: pills.count, by: 4) {
      answer.append(row(Array(pills[start..<min(start + 4, pills.count)]), spacing: 6))
    }
    var quiet = [NSView]()
    if turn.latest {
      if turn.open {
        quiet.append(
          ActionButton("Reply", quiet: true, tip: "Continue this conversation") { [weak self] in
            self?.releaseHighlight()
            self?.selection = turn.anchor
            self?.focusComposer()
          })
      }
      let dismiss = verb(
        "×", ["type": "dismiss_thread", "thread_id": turn.threadID], quiet: true,
        tip: "Dismiss this conversation")
      dismiss.setAccessibilityLabel("Dismiss this conversation")
      dismiss.widthAnchor.constraint(greaterThanOrEqualToConstant: 24).isActive = true
      quiet.append(dismiss)
    }
    if !quiet.isEmpty { answer.append(row(quiet)) }
    return [
      bubble(turn.question, about: turn.anchor),
      card(
        answer, width: Self.content, fill: Ink.answer,
        border: Ink.skyLine.withAlphaComponent(0.18)),
    ]
  }
  private func undo(_ edit: EditEntry) -> ActionButton {
    verb(
      "Undo", ["type": "undo_entry", "entry_id": edit.id], tip: "Undo only this edit")
  }
  private func quickStart() -> NSView {
    var steps = [
      (
        "Target",
        "Highlight text or ⌥-drag any area on the page (leave unselected for the whole PDF)."
      ),
      (
        "Ask",
        "Question claims, check numbers, or explain any section with clickable page citations."
      ),
    ]
    if !shown.passive {
      steps.append(
        (
          "Edit live",
          "Rewrite wording, fit text to one line, or restyle in place. Undo any edit in History."
        ))
    }
    let guide = card(
      steps.map { title, detail in
        let line = label("", color: Ink.text, width: Self.content - 20)
        let text = NSMutableAttributedString(
          string: "\(title): ",
          attributes: [
            .font: NSFont.systemFont(ofSize: 12, weight: .semibold), .foregroundColor: Ink.skyLine,
          ])
        text.append(
          NSAttributedString(
            string: detail,
            attributes: [.font: NSFont.systemFont(ofSize: 12), .foregroundColor: Ink.text]))
        line.attributedStringValue = text
        return line
      }, width: Self.content, fill: Ink.sapphire.withAlphaComponent(0.78))
    guide.spacing = 10
    return guide
  }
  private func renderChat(scrollToLatest: Bool) {
    var views = [NSView]()
    var latest: NSView?
    for item in shown.chat {
      switch item {
      case .turn(let turn):
        let added = self.views(for: turn)
        latest = added.first
        views += added
      case .receipt(let edit):
        let undoable = edit.canUndo && !shown.passive
        let text = label(
          "✎ \(edit.title)" + (edit.canUndo ? "" : " · Undone"), size: 12, weight: .medium,
          color: edit.canUndo ? Ink.green : Ink.text, width: Self.content - (undoable ? 82 : 20))
        let line = row(undoable ? [text, undo(edit)] : [text])
        let receipt = card(
          [line], width: Self.content,
          fill: edit.canUndo ? Ink.receipt : Ink.history,
          border: edit.canUndo ? Ink.receiptLine : Ink.line)
        latest = receipt
        views.append(receipt)
      }
    }
    if let asked {
      let waiting = bubble(asked, about: selection)
      latest = waiting
      views.append(waiting)
    }
    if let progressCard {
      views.append(progressCard)
      latest = progressCard
    }
    if views.isEmpty { views = [quickStart()] }
    replace(chatStack, with: views)
    if scrollToLatest, let latest { reveal(latest) }
  }
  private func reveal(_ view: NSView) {
    guard let clip = chatStack.superview as? NSClipView else { return }
    layoutSubtreeIfNeeded()
    let top = clip.convert(view.bounds, from: view).minY - 4
    let end = max(0, chatStack.frame.height - clip.bounds.height)
    clip.scroll(to: NSPoint(x: 0, y: min(max(0, top), end)))
    clip.enclosingScrollView?.reflectScrolledClipView(clip)
  }
  private func node(
    _ symbol: String, _ color: NSColor, _ views: [NSView], first: Bool, last: Bool,
    highlighted: Bool = false
  ) -> NSView {
    let column = card(
      views, width: Self.content - 26,
      fill: Ink.history, border: highlighted ? Ink.gold.withAlphaComponent(0.36) : Ink.line)
    let rail = RailNode(symbol, color, first: first, last: last)
    rail.widthAnchor.constraint(equalToConstant: 20).isActive = true
    let line = NSView()
    for view in [rail, column] {
      view.translatesAutoresizingMaskIntoConstraints = false
      line.addSubview(view)
    }
    NSLayoutConstraint.activate([
      line.widthAnchor.constraint(equalToConstant: Self.content),
      rail.leadingAnchor.constraint(equalTo: line.leadingAnchor),
      rail.topAnchor.constraint(equalTo: line.topAnchor),
      rail.bottomAnchor.constraint(equalTo: line.bottomAnchor),
      column.trailingAnchor.constraint(equalTo: line.trailingAnchor),
      column.topAnchor.constraint(equalTo: line.topAnchor, constant: 1),
      column.bottomAnchor.constraint(equalTo: line.bottomAnchor, constant: -5),
    ])
    return line
  }
  /// Newest first: active edits and checkpoints as they happened, then the file before Glass.
  private func renderHistory() {
    enum Entry {
      case edit(EditEntry)
      case checkpoint(CheckpointEntry)
      var createdAt: String {
        switch self {
        case .edit(let edit): return edit.createdAt
        case .checkpoint(let checkpoint): return checkpoint.createdAt
        }
      }
    }
    let entries = (shown.edits.map(Entry.edit) + shown.checkpoints.map(Entry.checkpoint))
      .sorted { $0.createdAt > $1.createdAt }
    let width = Self.content - 46
    var views = [NSView]()
    for (index, entry) in entries.enumerated() {
      let first = index == 0
      let last = index == entries.count - 1 && !shown.originalAvailable
      switch entry {
      case .edit(let edit):
        let text = label(edit.title, size: 12, width: width - (shown.passive ? 0 : 62))
        views.append(
          node(
            "●", Ink.green, [row(shown.passive ? [text] : [text, undo(edit)])],
            first: first, last: last))
      case .checkpoint(let checkpoint):
        let title =
          "Checkpoint \(checkpoint.number) · “\(checkpoint.label)” · "
          + displayTime(checkpoint.createdAt)
        views.append(
          node(
            "★", Ink.gold,
            [
              label(title, size: 12, weight: .medium, color: Ink.gold, width: width),
              versionActions(
                checkpoint.id, export: "Export…", suffix: "Checkpoint \(checkpoint.number)"),
            ], first: first, last: last, highlighted: true))
      }
    }
    if shown.originalAvailable {
      views.append(
        node(
          "◎", Ink.text,
          [
            label("Original (Before Glass)", size: 12, weight: .medium, width: width),
            versionActions(
              "original", export: "Export Original…", suffix: "Original",
              current: shown.originalIsCurrent),
          ], first: entries.isEmpty, last: true))
    }
    if views.isEmpty {
      views = [
        card(
          [
            label(
              "No edits yet. Every edit appears here with its own Undo, and the original file is kept.",
              size: 12, color: Ink.quiet, width: Self.content - 20)
          ],
          width: Self.content, fill: Ink.history)
      ]
    }
    replace(historyStack, with: views)
  }
  private func versionActions(
    _ id: String, export title: String, suffix: String, current: Bool = false
  ) -> NSStackView {
    var actions = [NSView]()
    if !shown.passive {
      let revert = verb(
        current ? "Current" : "Revert", ["type": "revert_to", "target_id": id],
        tip: "Return the PDF to this version. Saved versions stay.")
      revert.isEnabled = !current
      actions.append(revert)
    }
    if shown.canExport {
      actions.append(
        ActionButton(title, quiet: true, tip: "Save this version as a separate PDF") {
          [weak self] in self?.export(id, suffix)
        })
    }
    return row(actions)
  }
}

// MARK: - Page

class GlassOverlay: NSView {
  weak var owner: MarqueePDFView?
  override func hitTest(_ point: NSPoint) -> NSView? { nil }
  override func draw(_ dirtyRect: NSRect) { owner?.drawAnchors() }
}
class MarqueePDFView: PDFView {
  enum Drag { case text, box }
  let overlay = GlassOverlay()
  private var anchor: NSPoint?
  private(set) var selectionRect: NSRect?
  /// The finished box, kept in page points so it stays on its content while scrolling.
  private(set) var region: (page: PDFPage, rect: CGRect)?
  var selected: ((PDFPage, CGRect) -> Void)?
  var deselected: (() -> Void)?
  var anchors: [Selection] = [] { didSet { refreshOverlay() } }

  func installOverlay() {
    overlay.owner = self
    overlay.frame = bounds
    overlay.autoresizingMask = [.width, .height]
    addSubview(overlay, positioned: .above, relativeTo: nil)
    NotificationCenter.default.addObserver(
      self, selector: #selector(refreshOverlay), name: NSView.boundsDidChangeNotification,
      object: nil)
    NotificationCenter.default.addObserver(
      self, selector: #selector(refreshOverlay), name: .PDFViewScaleChanged, object: self)
  }
  @objc func refreshOverlay() { overlay.needsDisplay = true }
  deinit { NotificationCenter.default.removeObserver(self) }

  /// Option always draws a box. Otherwise text wins wherever there is text to select, and a box
  /// starts only on artwork: a low-text page, away from any character, link or form field.
  func drag(at point: NSPoint, option: Bool) -> Drag {
    if option { return .box }
    guard let page = page(for: point, nearest: false) else { return .text }
    let spot = convert(point, to: page)
    let interactive = page.annotation(at: spot).map { $0.type == "Link" || $0.type == "Widget" }
    if interactive == true || page.characterIndex(at: spot) != NSNotFound { return .text }
    return bodyWordCount(page) < lowTextWords ? .box : .text
  }
  func clearRegion() {
    selectionRect = nil
    region = nil
    refreshOverlay()
  }
  override func mouseDown(with event: NSEvent) {
    let point = convert(event.locationInWindow, from: nil)
    if region != nil {
      clearRegion()
      deselected?()
    }
    if drag(at: point, option: event.modifierFlags.contains(.option)) == .box {
      clearSelection()
      anchor = point
    } else {
      super.mouseDown(with: event)
    }
  }
  override func mouseDragged(with event: NSEvent) {
    guard let start = anchor else {
      super.mouseDragged(with: event)
      return
    }
    let end = convert(event.locationInWindow, from: nil)
    selectionRect = CGRect(
      x: min(start.x, end.x), y: min(start.y, end.y), width: abs(end.x - start.x),
      height: abs(end.y - start.y))
    refreshOverlay()
  }
  override func mouseUp(with event: NSEvent) {
    guard let start = anchor else {
      super.mouseUp(with: event)
      return
    }
    anchor = nil
    let drawn = selectionRect
    clearRegion()
    // A few points of movement is a click, not a box.
    guard let drawn, drawn.width >= 4, drawn.height >= 4,
      let page = page(for: start, nearest: true)
    else { return }
    let clipped = convert(drawn, to: page).intersection(page.bounds(for: .cropBox))
    guard !clipped.isEmpty else { return }
    region = (page, clipped)
    refreshOverlay()
    selected?(page, topRect(clipped, page))
  }
  func drawAnchors() {
    if let r = selectionRect ?? region.map({ convert($0.rect, from: $0.page) }) {
      NSColor.systemTeal.withAlphaComponent(0.18).setFill()
      r.fill()
      NSColor.systemTeal.setStroke()
      NSBezierPath(rect: r).stroke()
    }
    for anchor in anchors {
      guard let n = anchor.page, let rect = anchor.rect, let doc = document,
        let page = try? pageAt(doc, n), let r = try? parsedRect(rect, page: page)
      else { continue }
      let box = convert(pdfRect(r, page), from: page)
      NSAttributedString(string: "💬", attributes: [.font: NSFont.systemFont(ofSize: 12)])
        .draw(at: NSPoint(x: box.maxX + 4, y: box.maxY - 18))
    }
  }
}

// MARK: - Window

class GlassController: NSObject, NSApplicationDelegate, NSWindowDelegate {
  let path: String
  let startPage: Int
  let defaults: [String: Any]
  let pdf = MarqueePDFView(), thumbnail = PDFThumbnailView(), blade = CompanionBlade()
  private var window: NSWindow?
  var send: ([String: Any]) -> Void = emit
  /// Asks where to save, given a suggested file name. Self-test replaces the native panel.
  lazy var chooseDestination: (String, @escaping (URL) -> Void) -> Void = {
    [weak self] name, done in
    guard let self, let window = self.window else { return }
    let panel = NSSavePanel()
    panel.nameFieldStringValue = name
    panel.directoryURL = URL(fileURLWithPath: self.path).deletingLastPathComponent()
    panel.allowedContentTypes = [.pdf]
    panel.beginSheetModal(for: window) { response in
      if response == .OK, let url = panel.url { done(url) }
    }
  }
  init(path: String, page: Int, defaults: [String: Any] = [:]) {
    self.path = path
    startPage = page
    self.defaults = defaults
  }

  func buildContent() throws -> NSView {
    let doc = try openPDF(path)
    pdf.document = doc
    try blade.configure(defaults)
    blade.pageCount = doc.pageCount
    blade.visiblePage = { [weak self] in
      guard let doc = self?.pdf.document, let page = self?.pdf.currentPage else { return nil }
      return doc.index(for: page) + 1
    }
    blade.send = { [weak self] in self?.send($0) }
    blade.show = { [weak self] in self?.jump($0) }
    blade.export = { [weak self] in self?.exportVersion($0, suffix: $1) }
    blade.releaseHighlight = { [weak self] in
      self?.pdf.clearSelection()
      self?.pdf.clearRegion()
    }
    pdf.autoScales = true
    pdf.displayMode = .singlePageContinuous
    pdf.displayDirection = .vertical
    pdf.wantsLayer = true
    pdf.installOverlay()
    pdf.selected = { [weak self] page, r in
      guard let self, let doc = self.pdf.document else { return }
      self.blade.selection = Selection(
        .box, page: doc.index(for: page) + 1, rect: rectData(r, page),
        quote: selectedQuote(page, rect: r))
      self.askAboutSelection()
    }
    pdf.deselected = { [weak self] in
      if self?.blade.selection?.source == .box { self?.blade.selection = nil }
    }
    NotificationCenter.default.addObserver(
      self, selector: #selector(changedSelection), name: .PDFViewSelectionChanged, object: pdf)
    thumbnail.pdfView = pdf
    thumbnail.thumbnailSize = NSSize(width: 85, height: 110)
    thumbnail.widthAnchor.constraint(equalToConstant: 110).isActive = true
    thumbnail.isHidden = true
    pdf.setContentHuggingPriority(.defaultLow, for: .horizontal)
    let root = NSStackView(views: [thumbnail, pdf, blade])
    root.spacing = 0
    root.distribution = .fill
    for view in root.arrangedSubviews {
      view.topAnchor.constraint(equalTo: root.topAnchor).isActive = true
      view.bottomAnchor.constraint(equalTo: root.bottomAnchor).isActive = true
    }
    pdf.go(to: try pageAt(doc, startPage))
    return root
  }
  func readyEvent() -> [String: Any] {
    ["type": "ready", "protocol": 2, "path": path, "page_count": blade.pageCount]
  }
  func mainMenu() -> NSMenu {
    let main = NSMenu()
    func add(_ title: String, _ items: [(String, Selector, String, NSEvent.ModifierFlags)]) {
      let menu = NSMenu(title: title)
      for (name, action, key, modifiers) in items {
        let item = menu.addItem(withTitle: name, action: action, keyEquivalent: key)
        item.keyEquivalentModifierMask = modifiers
        // Everything else belongs to the focused text, the window or the application.
        if responds(to: action) { item.target = self }
      }
      main.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = menu
    }
    add("Glass", [("Quit Glass", #selector(NSApplication.terminate(_:)), "q", .command)])
    add(
      "File",
      [
        ("Export Copy…", #selector(exportCurrent), "s", [.command, .shift]),
        ("Close", #selector(NSWindow.performClose(_:)), "w", .command),
      ])
    add(
      "Edit",
      [
        ("Undo", Selector(("undo:")), "z", .command),
        ("Redo", Selector(("redo:")), "z", [.command, .shift]),
        ("Cut", #selector(NSText.cut(_:)), "x", .command),
        ("Copy", #selector(NSText.copy(_:)), "c", .command),
        ("Paste", #selector(NSText.paste(_:)), "v", .command),
        ("Select All", #selector(NSText.selectAll(_:)), "a", .command),
      ])
    add(
      "View",
      [
        ("Ask Whole Document", #selector(askDocument), "k", .command),
        ("Show or Hide Page Thumbnails", #selector(toggleThumbnails), "s", [.command, .option]),
        ("Show or Hide Companion", #selector(toggleBlade), "\\", .command),
      ])
    return main
  }
  func buildWindow() throws -> NSWindow {
    let window = NSWindow(
      contentRect: NSRect(x: 0, y: 0, width: 1280, height: 850),
      styleMask: [.titled, .closable, .resizable, .miniaturizable], backing: .buffered,
      defer: false)
    window.isReleasedWhenClosed = false
    window.title = URL(fileURLWithPath: path).lastPathComponent
    window.contentMinSize = NSSize(width: 760, height: 480)
    window.delegate = self
    window.contentView = try buildContent()
    for (symbol, label, tip, side, action) in [
      (
        "sidebar.left", "Page thumbnails", "Page thumbnails (⌘⌥S)",
        NSLayoutConstraint.Attribute.leading, { [weak self] in self?.toggleThumbnails() }
      ),
      (
        "sidebar.right", "Companion", "Companion (⌘\\)", .trailing,
        { [weak self] in self?.toggleBlade() }
      ),
    ] as [(String, String, String, NSLayoutConstraint.Attribute, () -> Void)] {
      let button = ActionButton(symbol: symbol, label: label, tip: tip, handler: action)
      button.contentTintColor = .secondaryLabelColor
      button.frame = NSRect(x: 0, y: 0, width: 36, height: 28)
      let accessory = NSTitlebarAccessoryViewController()
      accessory.view = button
      accessory.layoutAttribute = side
      window.addTitlebarAccessoryViewController(accessory)
    }
    return window
  }
  func applicationDidFinishLaunching(_ notification: Notification) {
    let window: NSWindow
    do { window = try buildWindow() } catch {
      send(["type": "error", "error": "\(error)"])
      NSApp.terminate(nil)
      return
    }
    self.window = window
    NSApp.mainMenu = mainMenu()
    window.center()
    window.makeKeyAndOrderFront(nil)
    NSApp.activate(ignoringOtherApps: true)
    send(readyEvent())
    DispatchQueue.global().async { [weak self] in
      while let line = readLine() {
        if let data = line.data(using: .utf8),
          let message = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        {
          DispatchQueue.main.async { self?.receive(message) }
        }
      }
      DispatchQueue.main.async { NSApp.terminate(nil) }
    }
  }

  @objc func toggleThumbnails() { thumbnail.isHidden.toggle() }
  @objc func toggleBlade() { blade.isHidden.toggle() }
  @objc func exportCurrent() { exportVersion("current", suffix: "Copy") }
  @objc func askDocument() {
    blade.isHidden = false
    blade.clearSelection()
    blade.focusComposer()
  }
  private func askAboutSelection() {
    if !blade.isHidden { blade.focusComposer() }
  }
  @objc func changedSelection() {
    guard let selection = pdf.currentSelection, let page = selection.pages.first,
      let doc = pdf.document, let quote = selection.string, !quote.isEmpty
    else {
      // Boxes and replies clear the text highlight themselves and must outlive it.
      if blade.selection?.source == .text { blade.selection = nil }
      return
    }
    pdf.clearRegion()
    blade.selection = Selection(
      .text, page: doc.index(for: page) + 1,
      rect: rectData(topRect(selection.bounds(for: page), page), page), quote: quote)
  }
  func exportVersion(_ sourceID: String, suffix: String) {
    let stem = URL(fileURLWithPath: path).deletingPathExtension().lastPathComponent
    chooseDestination("\(stem) - \(suffix).pdf") { [weak self] url in
      self?.blade.dispatch(["type": "export_copy", "path": url.path, "source_id": sourceID])
    }
  }
  func jump(_ target: Selection) {
    guard let n = target.page, let doc = pdf.document, let page = try? pageAt(doc, n) else {
      return
    }
    glide {
      if let rect = target.rect, let r = try? parsedRect(rect, page: page) {
        let spot = pdfRect(r, page)
        self.pdf.go(to: PDFDestination(page: page, at: CGPoint(x: spot.minX, y: spot.maxY)))
      } else {
        self.pdf.go(to: page)
      }
    }
  }
  /// Scrolls to where `move` lands. The final `move` settles pages laid out along the way.
  private func glide(_ move: @escaping () -> Void) {
    guard pdf.window != nil, !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion,
      let clip = pdf.documentView?.enclosingScrollView?.contentView
    else { return move() }
    let start = clip.bounds.origin
    move()
    let end = clip.bounds.origin
    guard start != end else { return }
    clip.setBoundsOrigin(start)
    NSAnimationContext.runAnimationGroup(
      { context in
        context.duration = 0.25
        clip.animator().setBoundsOrigin(end)
      }, completionHandler: move)
  }
  func receive(_ message: [String: Any]) {
    do {
      switch message["type"] as? String {
      case "progress": try blade.showTurnProgress(TurnProgress(message))
      case "config": try blade.configure(message)
      case "reload_pdf":
        guard let path = message["path"] as? String else { throw Failure("reload path required") }
        try reload(path, preserveScroll: message["preserve_scroll"] as? Bool ?? true)
        send(["type": "reloaded", "path": path])
      case "blade_state":
        let state = try BladeState(message)
        try blade.update(state)
        pdf.anchors = state.chat.compactMap {
          if case .turn(let turn) = $0, turn.latest { return turn.anchor }
          return nil
        }
      case "status": blade.settle(message["text"] as? String ?? "Ready")
      default: throw Failure("Unknown stdin message")
      }
    } catch { send(["type": "error", "error": "\(error)"]) }
  }
  private func reload(_ path: String, preserveScroll: Bool) throws {
    let doc = try openPDF(path)
    let old = pdf.document
    let page = pdf.currentPage
    let destination = pdf.currentDestination
    let index = page.flatMap { old?.index(for: $0) } ?? 0
    let scale = pdf.scaleFactor
    let auto = pdf.autoScales
    // Page positions may have moved, so nothing selected on the old document still applies.
    blade.clearSelection()
    pdf.document = doc
    blade.pageCount = doc.pageCount
    if preserveScroll, let target = doc.page(at: min(index, doc.pageCount - 1)) {
      pdf.autoScales = false
      pdf.scaleFactor = scale
      pdf.layoutDocumentView()
      pdf.go(
        to: PDFDestination(
          page: target,
          at: destination?.point ?? CGPoint(x: 0, y: target.bounds(for: .cropBox).maxY)))
      if auto {
        pdf.autoScales = true
        pdf.scaleFactor = scale
      }
    }
    blade.documentReloaded()
  }
  func windowWillClose(_ notification: Notification) {
    send(["type": "closed"])
    NSApp.terminate(nil)
  }
  deinit { NotificationCenter.default.removeObserver(self) }
}

func fixtureState() -> [String: Any] {
  func thread(_ id: String, _ turn: Int, _ values: [String: Any], _ locator: [String: Any])
    -> [String: Any]
  {
    [
      "kind": "thread", "thread_id": id, "turn_index": turn, "status": "open",
      "anchor": ["locator": locator], "turns": [values], "created_at": "2026-01-01T09:00:00+00:00",
    ]
  }
  func edit(_ id: String, _ extra: [String: Any]) -> [String: Any] {
    [
      "tx_id": id, "summary": "Tightened table padding", "anchor_label": "p3",
      "created_at": "2026-01-01T09:05:00.123456+00:00",
    ].merging(extra) { $1 }
  }
  let region: [String: Any] = ["page": 2, "quote": "Revenue $1,200", "rect_pt": [40, 60, 200, 30]]
  return [
    "type": "blade_state",
    "chat_items": [
      thread(
        "t1", 0,
        [
          "question": "Why?", "answer": "Growth [p. 3], [pp. 1-2] and [p. 9].",
          "mechanics": "Revenue is quantity multiplied by price.", "mechanics_open": false,
          "citations": ["[p. 3]", ["label": "[p. 2]"]], "suggested_edit": NSNull(),
        ], region),
      ["kind": "edit_receipt", "can_undo": true].merging(edit("tx1", [:])) { $1 },
      ["kind": "edit_receipt", "can_undo": false].merging(edit("tx0", [:])) { $1 },
      thread(
        "t1", 1,
        [
          "question": "And margin?", "answer": "Held.", "citations": [String](),
          "mechanics": "Costs are subtracted from revenue.", "mechanics_open": true,
          "suggested_edit": "Say margin held.",
        ], region),
    ],
    "active_edit_count": 1,
    "transactions": [edit("tx0", ["status": "undone"]), edit("tx1", ["status": "active"])],
    "checkpoints": [
      [
        "checkpoint_id": "cp-1", "number": 1, "label": "Approved",
        "created_at": "2026-01-01T09:06:00+00:00",
      ]
    ],
    "original": ["available": true, "is_current": false],
    "capabilities": ["can_export": true, "passive": false],
    "model_controls": ["model": "sonnet", "harness": "auto", "effort": "medium"],
  ]
}
/// Stops at controls, whose own subviews are private to AppKit.
@MainActor func descendants<T: NSView>(_ view: NSView, _ type: T.Type) -> [T] {
  view.subviews.flatMap { child in
    if let match = child as? T { return [match] }
    return child is NSControl ? [] : descendants(child, type)
  }
}
/// Drives the real surface through its protocol. No window or application is ever created.
@MainActor func surfaceSelfTest() throws {
  let directory = FileManager.default.temporaryDirectory.appendingPathComponent(
    "glass-self-test-\(UUID().uuidString)")
  try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
  defer { try? FileManager.default.removeItem(at: directory) }
  let path = directory.appendingPathComponent("Plan.pdf").path
  let dense = String(repeating: "Revenue grew because pricing held through renewal. ", count: 6)
  let doc = try fixture([dense, "Section 2\nRevenue $1,200", "Section 3"])
  let pages = (0..<doc.pageCount).compactMap { doc.page(at: $0) }

  // Replacing a PDF keeps its Glass identity and permissions; a new PDF gains neither.
  try writePDF(pages, to: path)
  try require(glassID(path) == nil, "New PDF inherited an identity")
  let id = Data("0123456789abcdef0123456789abcdef".utf8)
  try stampGlassID(id, on: path)
  try FileManager.default.setAttributes([.posixPermissions: 0o640], ofItemAtPath: path)
  try writePDF(pages, to: path)
  let mode = try FileManager.default.attributesOfItem(atPath: path)[.posixPermissions] as? Int
  try require(glassID(path) == id && mode == 0o640, "PDF identity lost on replacement")

  let controller = GlassController(path: path, page: 1)
  let blade = controller.blade
  var events = [[String: Any]]()
  controller.send = { events.append($0) }
  let root = try controller.buildContent()
  root.frame = NSRect(x: 0, y: 0, width: 1280, height: 850)
  root.layoutSubtreeIfNeeded()
  func last() -> [String: Any] { events.last ?? [:] }
  func expect(_ expected: [String: Any], _ name: String) throws {
    try require(NSDictionary(dictionary: last()).isEqual(to: expected), "\(name): \(last())")
  }
  func finish(_ text: String = "Ready") { controller.receive(["type": "status", "text": text]) }
  func click(_ title: String, in view: NSView, _ index: Int = 0) throws {
    let found = descendants(view, ActionButton.self).filter { $0.title == title }
    try require(index < found.count, "Missing button \(title)")
    found[index].performClick(nil)
  }
  func text(_ view: NSView) -> [String] { descendants(view, NSTextField.self).map(\.stringValue) }
  try require(controller.readyEvent()["protocol"] as? Int == 2, "Ready must declare protocol 2")
  try require(
    blade.frame.width == CompanionBlade.width && controller.pdf.frame.maxX <= blade.frame.minX
      && controller.pdf.frame.height == root.frame.height,
    "Blade must sit beside a full-height page")
  let keys = controller.mainMenu().items.flatMap { $0.submenu?.items ?? [] }
  for (key, modifiers) in [
    ("k", NSEvent.ModifierFlags.command), ("\\", .command), ("s", [.command, .shift]),
    ("s", [.command, .option]),
  ] {
    try require(
      keys.contains {
        $0.keyEquivalent == key && $0.keyEquivalentModifierMask == modifiers
          && $0.target === controller
      }, "Missing shortcut \(key)")
  }

  // Before the first question: brand, default model, quick-start card and whole-PDF target.
  func guided() -> Bool {
    let shown = text(blade.chatStack)
    return shown.contains { $0.contains("⌥-drag any area") }
      && shown.contains { $0.hasPrefix("Edit live: ") }
  }
  let hint = "Whole PDF · Highlight text or ⌥-drag an area to target"
  func untargeted() -> Bool {
    blade.selectionLabel.stringValue == hint && blade.clearTarget.isHidden
      && !blade.selectionLabel.isHiddenOrHasHiddenAncestor
  }
  try require(
    blade.modelPill.title == "Neon ⌄"
      && NSDictionary(dictionary: blade.controls.payload).isEqual(to: [
        "model": "neon", "effort": "auto", "harness": "auto",
      ]), "Default model must be Neon with adaptive effort and Auto route")
  try require(
    blade.masthead.brand.stringValue == "agent-do glass"
      && blade.masthead.frame.width == CompanionBlade.width
      && blade.masthead.frame.maxY == blade.bounds.maxY
      && blade.modelPill.isDescendant(of: blade.masthead), "Brand masthead failed")
  try require(
    blade.tabs.label(forSegment: 0) == "Ask & Edit" && blade.newChat.title == "+ New"
      && blade.composer.placeholderAttributedString?.string
        == "Ask a question or describe a live edit…",
    "Navigation labels failed")
  try require(guided() && untargeted(), "An empty thread must show the guide and the target hint")
  try require(
    blade.selectionLabel.frame.width >= blade.selectionLabel.intrinsicContentSize.width,
    "The target hint must fit on one line")

  // blade_state
  controller.receive(fixtureState())
  try require(!guided(), "The guide must leave once a conversation exists")
  let state = blade.shown
  guard state.chat.count == 4, case .turn(let first) = state.chat[0],
    case .receipt(let receipt) = state.chat[1], case .turn(let second) = state.chat[3]
  else { throw Failure("Chat order lost") }
  try require(
    first.citations.map(\.title) == ["pp. 1–2", "p. 2", "p. 3", "p. 9"] && !first.latest
      && second.latest && second.suggestedEdit == "Say margin held.", "Turn decoding failed")
  try require(
    first.mechanics == "Revenue is quantity multiplied by price."
      && !first.mechanicsOpen && second.mechanicsOpen && first.turnIndex == 0
      && second.turnIndex == 1, "Mechanics decoding failed")
  func mechanicsButtons() -> [ActionButton] {
    descendants(blade.chatStack, ActionButton.self).filter { $0.title.contains("How it works") }
  }
  try require(
    mechanicsButtons().map(\.title) == ["▸ How it works", "▾ How it works"],
    "Mechanics initial disclosure states failed")
  mechanicsButtons()[0].performClick(nil)
  controller.receive(fixtureState())
  try require(
    mechanicsButtons().map(\.title) == ["▾ How it works", "▾ How it works"],
    "Mechanics expansion was lost on refresh")
  mechanicsButtons()[1].performClick(nil)
  controller.receive(fixtureState())
  try require(
    mechanicsButtons().map(\.title) == ["▾ How it works", "▸ How it works"],
    "Mechanics toggle state must be independent for each turn")
  var proseOnly = fixtureState()
  proseOnly["chat_items"] = (proseOnly["chat_items"] as! [[String: Any]]).map { item in
    var item = item
    if var turns = item["turns"] as? [[String: Any]] {
      turns[0]["mechanics"] = "  "
      item["turns"] = turns
    }
    return item
  }
  controller.receive(proseOnly)
  try require(mechanicsButtons().isEmpty, "Empty mechanics must not create a disclosure")
  controller.receive(fixtureState())
  try require(
    citations(in: "[Page 2] [Pages 3-4]").map(\.title) == ["p. 2", "pp. 3–4"],
    "Exact page locators must remain clickable")
  try require(
    first.anchor.rect?["width"] as? Int == 200 && receipt.page == 3 && receipt.canUndo
      && state.edits.map(\.id) == ["tx1"] && state.checkpoints.map(\.id) == ["cp-1"]
      && state.originalAvailable && !state.originalIsCurrent, "State decoding failed")
  try require(
    blade.tabs.label(forSegment: 1) == "History (1)" && BladeState().historyTitle == "History",
    "History count failed")
  try require(
    descendants(blade.chatStack, ActionButton.self).first { $0.title == "p. 9" }?.isEnabled
      == false, "A citation past the last page must not be clickable")
  for (tab, stack) in [(1, blade.historyStack), (0, blade.chatStack)] {
    blade.tabs.selectedSegment = tab
    blade.showTab()
    root.layoutSubtreeIfNeeded()
    let bar = blade.strip.arrangedSubviews.filter { !$0.isHidden }
    try require(
      bar == (tab == 0 ? [blade.tabs, blade.newChat] : [blade.tabs])
        && bar.allSatisfy {
          blade.strip.bounds.contains($0.frame)
            // AppKit rounds the fitting width up to a whole point.
            && $0.frame.width > $0.fittingSize.width - 1
        }, "Navigation strip must show its actions unclipped")
    let frames = stack.arrangedSubviews.map { $0.alignmentRect(forFrame: $0.frame) }
    try require(
      frames.allSatisfy {
        $0.minX == CompanionBlade.inset && $0.width == CompanionBlade.content && $0.height > 0
      }, "Blade rows must keep both margins: \(frames)")
  }
  let short = blade.composer.frame.height
  blade.composer.stringValue = String(repeating: "Shorten this paragraph. ", count: 5)
  blade.controlTextDidChange(Notification(name: NSControl.textDidChangeNotification))
  root.layoutSubtreeIfNeeded()
  try require(
    blade.composer.frame.height > short
      && blade.composer.superview!.frame.height == blade.composer.frame.height + 18,
    "Composer must grow with its text: short=\(short), composer=\(blade.composer.frame), entry=\(blade.composer.superview!.frame)"
  )
  blade.composer.stringValue = ""
  controller.receive(["type": "blade_state"])
  try require(last()["type"] as? String == "error" && blade.shown.chat.count == 4, "Bad state")

  // One pill holds the model, effort and route.
  let pill = blade.controls
  try require(
    blade.modelPill.title == "Sonnet 5.5 ⌄" && pill.payload["effort"] as? String == "medium",
    "Model controls not adopted")
  let menu = pill.menu(target: blade, action: #selector(CompanionBlade.pickControl(_:)))
  try require(
    menu.items.map(\.title) == [
      "Neon", "Carbon", "Opus 5.5", "Sonnet 5.5", "Astra", "Sol", "", "Effort", "Route",
    ] && menu.items.filter { $0.state == .on }.map(\.title) == ["Sonnet 5.5"]
      && menu.items[7].submenu?.items.map(\.title) == [
        "Auto", "Low", "Med", "High", "XHigh", "Max",
      ]
      && menu.items[8].submenu?.items.map(\.title) == [
        "Auto (OAuth)", "Claude", "Antigravity", "Codex", "Direct API",
      ], "Model menu failed")
  blade.pickControl(menu.items[8].submenu!.items[3])
  try require(
    blade.controls.payload["model"] as? String == "astra", "Route must select its flagship")
  blade.pickControl(menu.items[0])
  try require(
    blade.controls.payload["harness"] as? String == "auto"
      && blade.modelPill.title == "Neon ⌄", "Model must release an incompatible route")
  controller.receive(fixtureState())
  try require(blade.modelPill.title == "Neon ⌄", "State overwrote the chosen model")
  var strict = ModelControls()
  try require(
    (try? strict.configure(["effort": "low", "model": "unknown"])) == nil
      && strict.effort == "auto", "Invalid controls applied")
  let config: [String: Any] = ["model": "neon", "harness": "auto", "effort": "medium"]
  func with(_ event: [String: Any]) -> [String: Any] { event.merging(config) { $1 } }

  // Selection follows the pointer; there is no mode to set.
  let pdf = controller.pdf
  func spot(_ page: Int, _ x: CGFloat, _ y: CGFloat) throws -> NSPoint {
    pdf.convert(NSPoint(x: x, y: y), from: try pageAt(pdf.document!, page))
  }
  func character(_ page: Int) throws -> NSPoint {
    let box = try pageAt(pdf.document!, page).characterBounds(at: 0)
    return try spot(page, box.midX, box.midY)
  }
  for (point, option, mode, name) in [
    (try character(1), false, MarqueePDFView.Drag.text, "text"),
    (try spot(1, 300, 200), false, .text, "whitespace on a text page"),
    (try character(1), true, .box, "option over text"),
    (try character(2), false, .text, "text on a low-text page"),
    (try spot(2, 300, 200), false, .box, "artwork on a low-text page"),
  ] { try require(pdf.drag(at: point, option: option) == mode, "Drag over \(name) failed") }
  func drag(_ from: NSPoint, _ to: NSPoint) throws {
    for (type, point) in [
      (NSEvent.EventType.leftMouseDown, from), (.leftMouseDragged, to), (.leftMouseUp, to),
    ] {
      guard
        let event = NSEvent.mouseEvent(
          with: type, location: pdf.convert(point, to: nil), modifierFlags: .option, timestamp: 0,
          windowNumber: 0, context: nil, eventNumber: 0, clickCount: 1, pressure: 1)
      else { throw Failure("Cannot create a mouse event") }
      switch type {
      case .leftMouseDown: pdf.mouseDown(with: event)
      case .leftMouseDragged: pdf.mouseDragged(with: event)
      default: pdf.mouseUp(with: event)
      }
    }
  }
  try drag(try spot(2, 30, 620), try spot(2, 400, 745))
  try require(
    blade.selection?.source == .box && blade.selection?.page == 2
      && blade.selection?.quote.contains("Revenue") == true && pdf.region != nil, "Box failed")
  try require(
    !blade.clearTarget.isHidden && blade.selectionLabel.stringValue.hasPrefix("Page 2 · “"),
    "Target chip failed")
  blade.clearTarget.performClick(nil)
  try require(
    blade.selection == nil && pdf.region == nil && untargeted(),
    "Clearing the target must return to the whole PDF")
  try drag(try spot(2, 100, 100), try spot(2, 412, 144))
  try require(
    blade.selectionLabel.stringValue.hasPrefix("Page 2 · Area (")
      && blade.selection?.quote.isEmpty == true, "Area chip failed: \(blade.selectionLabel)")
  try drag(try spot(2, 30, 620), try spot(2, 31, 621))
  try require(blade.selection == nil && pdf.region == nil, "A click must clear the box")
  let page1 = try pageAt(pdf.document!, 1)
  pdf.setCurrentSelection(page1.selection(for: NSRange(location: 0, length: 7)), animate: false)
  try require(
    blade.selection?.label == "Page 1 · “Revenue”" && blade.selection?.source == .text,
    "Text selection failed")
  let picked = blade.selection!.payload

  // Chat events
  blade.composer.stringValue = "  What drives this?  "
  blade.sendPrompt()
  try expect(
    with(picked.merging(["type": "interact", "prompt": "What drives this?"]) { $1 }), "interact")
  try require(
    blade.status.stringValue == "Thinking…" && blade.composer.stringValue.isEmpty
      && text(blade.chatStack).contains("What drives this?"), "Pending question not shown")
  let count = events.count
  blade.composer.stringValue = "Second"
  blade.sendPrompt()
  try require(events.count == count, "A second question must wait for the first")
  blade.composer.stringValue = ""
  finish("Model unavailable")
  try require(
    blade.status.stringValue == "Model unavailable"
      && blade.composer.stringValue == "What drives this?", "A failed question must be returned")
  controller.askDocument()
  blade.sendPrompt()
  try expect(
    with(["type": "interact", "prompt": "What drives this?", "visible_page": blade.visiblePage()!]),
    "whole-document interact")
  controller.receive(["type": "reload_pdf", "path": path, "preserve_scroll": true])
  controller.receive(fixtureState())
  finish()
  try require(
    blade.status.stringValue == "Saved ✓" && !text(blade.chatStack).contains("What drives this?"),
    "Completed edit status failed")
  try click("Reply", in: blade.chatStack)
  try require(blade.selection?.label.hasPrefix("Reply · Page 2 · “Revenue") == true, "Reply label")
  blade.composer.stringValue = "Go on"
  blade.sendPrompt()
  try require(
    last()["thread_id"] as? String == "t1" && last()["page"] as? Int == 2
      && last()["type"] as? String == "interact", "Reply lost its conversation")
  controller.receive(fixtureState())
  finish()
  try require(
    descendants(blade.chatStack, ActionButton.self).filter { $0.title == "Reply" }.count == 1,
    "Only the latest turn carries conversation actions")
  try require(
    !descendants(blade.chatStack, ActionButton.self).contains { $0.title == "Apply Edit →" },
    "Legacy suggested edits must never render an unsolicited apply action")
  try click("×", in: blade.chatStack)
  try expect(["type": "dismiss_thread", "thread_id": "t1"], "dismiss_thread")
  finish()
  try click("Undo", in: blade.chatStack)
  try expect(["type": "undo_entry", "entry_id": "tx1"], "inline undo")
  let undone = events.count
  try click("Undo", in: blade.chatStack)
  try require(events.count == undone, "Undo must not fire twice")
  finish("Overlapping changes")
  blade.newChat.performClick(nil)
  try expect(["type": "new_chat"], "new_chat")
  try require(blade.selection == nil && !blade.newChat.isEnabled, "New thread kept its selection")
  var cleared = fixtureState()
  cleared["chat_items"] = [[String: Any]]()
  controller.receive(cleared)
  finish()
  try require(guided() && untargeted(), "A new thread must bring back the guide")
  blade.composer.stringValue = "Why?"
  blade.sendPrompt()
  try require(!guided(), "The guide must leave when a question is asked")
  controller.receive(fixtureState())
  finish()

  // History events
  blade.tabs.selectedSegment = 1
  blade.showTab()
  try require(
    text(blade.historyStack).last == "Original (Before Glass)"
      && text(blade.historyStack).first?.hasPrefix("Checkpoint 1 · “Approved” · ") == true
      && text(blade.historyStack).contains("Tightened table padding · p. 3"), "Version tree failed")
  try click("Undo", in: blade.historyStack)
  try expect(["type": "undo_entry", "entry_id": "tx1"], "history undo")
  finish()
  blade.saveCheckpoint.performClick(nil)
  try expect(["type": "save_checkpoint"], "save_checkpoint")
  finish()
  try click("Revert", in: blade.historyStack, 0)
  try expect(["type": "revert_to", "target_id": "cp-1"], "revert to checkpoint")
  finish()
  try click("Revert", in: blade.historyStack, 1)
  try expect(["type": "revert_to", "target_id": "original"], "revert to original")
  finish()
  var suggested = ""
  controller.chooseDestination = { name, done in
    suggested = name
    done(directory.appendingPathComponent(name))
  }
  for (name, source, run) in [
    ("Plan - Copy.pdf", "current", { blade.exportCopy.performClick(nil) }),
    ("Plan - Checkpoint 1.pdf", "cp-1", { try click("Export…", in: blade.historyStack) }),
    ("Plan - Original.pdf", "original", { try click("Export Original…", in: blade.historyStack) }),
  ] as [(String, String, () throws -> Void)] {
    try run()
    try expect(
      [
        "type": "export_copy", "source_id": source,
        "path": directory.appendingPathComponent(name).path,
      ], "export \(source)")
    try require(suggested == name, "Suggested export name failed: \(suggested)")
    finish()
    try require(blade.status.stringValue == "Exported \(name) ✓", "Export status failed")
  }
  var passive = fixtureState()
  passive["capabilities"] = ["can_export": true, "passive": true]
  passive["original"] = ["available": true, "is_current": true]
  controller.receive(passive)
  try require(
    !descendants(blade, ActionButton.self).contains {
      ["Undo", "Revert", "Apply Edit →"].contains($0.title)
    }, "Passive mode offered an edit")
  passive["capabilities"] = ["can_export": true, "passive": false]
  controller.receive(passive)
  try require(
    descendants(blade.historyStack, ActionButton.self).first { $0.title == "Current" }?.isEnabled
      == false, "Current original must not offer a revert")

  // Progress is exercised without a window or an application run loop.
  let progressController = GlassController(path: path, page: 1)
  let progressBlade = progressController.blade
  let progressRoot = try progressController.buildContent()
  progressRoot.frame = NSRect(x: 0, y: 0, width: 1280, height: 850)
  var progressEvents = [[String: Any]]()
  progressController.send = { progressEvents.append($0) }
  func tick(_ extra: [String: Any] = [:]) {
    var payload: [String: Any] = [
      "type": "progress", "active": true, "elapsed_ms": 4200, "boss_mode": false,
      "boss_name": "Line-Wrap Hydra", "boss_hp": 0.35,
      "thought": "Neon: Tightening Brief 00 hero heading to fit 457pt...",
      "steps": [
        ["id": "locate", "label": "Locking target and layout", "state": "done"],
        ["id": "think", "label": "Neon drafting response", "state": "active"],
        ["id": "verify", "label": "Verifying and typesetting", "state": "pending"],
        ["id": "publish", "label": "Saving checkpoint", "state": "pending"],
      ],
    ]
    payload.merge(extra) { _, next in next }
    progressController.receive(payload)
  }
  func submitProgress() {
    progressBlade.composer.stringValue = "Fit this heading"
    progressBlade.sendPrompt()
  }
  func settleProgress(_ status: String = "Ready") {
    progressController.receive(["type": "status", "text": status])
  }
  submitProgress()
  guard let optimistic = progressBlade.progressCard else {
    throw Failure("Missing optimistic progress")
  }
  try require(
    text(optimistic.checklist).contains("Reading selection and context")
      && text(optimistic.checklist).contains("Analyzing request")
      && optimistic.checklist.arrangedSubviews.count == 2 && optimistic.boss.isHidden
      && optimistic.thought.isHidden
      && progressBlade.chatStack.arrangedSubviews.last === optimistic,
    "Prompt must immediately append a neutral two-step card")
  tick()
  guard let normal = progressBlade.progressCard else { throw Failure("Missing normal progress") }
  try require(
    normal === optimistic && normal.boss.isHidden
      && text(normal.checklist).contains("Neon drafting response")
      && normal.elapsed.stringValue == "4.2s" && normal.checklist.arrangedSubviews.count == 4
      && text(normal.checklist).contains("✓") && text(normal.checklist).contains("○")
      && !normal.thought.isHidden && normal.thought.stringValue.contains("457pt"),
    "Normal progress did not update the stable checklist and public caption")
  progressRoot.layoutSubtreeIfNeeded()
  let compactHeight = normal.frame.height
  try require(
    normal.frame.width == CompanionBlade.content && compactHeight > 0,
    "Progress card did not lay out within the blade")
  let timeBefore = normal.elapsed.stringValue
  normal.advance(at: ProcessInfo.processInfo.systemUptime + 1)
  try require(
    normal.elapsed.stringValue != timeBefore, "Elapsed badge must advance between pipe ticks")
  tick(["thought": ""])
  try require(normal.thought.isHidden, "Empty caption must collapse")
  tick(["active": false])
  try require(
    progressBlade.progressCard == nil && normal.superview == nil,
    "Fast completion must remove progress immediately")
  progressController.receive(fixtureState())
  settleProgress()
  try require(
    progressBlade.progressCard == nil, "State/status must not recreate completed progress")

  submitProgress()
  tick(["boss_mode": true, "elapsed_ms": 12000])
  guard let encounter = progressBlade.progressCard else { throw Failure("Missing boss progress") }
  try require(
    !encounter.boss.isHidden && encounter.boss.bossName == "Line-Wrap Hydra"
      && encounter.boss.hp == 0.35 && !encounter.boss.victory,
    "Boss encounter did not expose the contextual monster and HP")
  progressRoot.layoutSubtreeIfNeeded()
  try require(
    encounter.boss.frame.height == 68 && encounter.frame.height >= compactHeight + 68,
    "The boss arena must add 68pt only during an encounter")
  // Exercise drawing of each contextual silhouette without opening a desktop surface.
  for name in ["Line-Wrap Hydra", "Slop Wyrm", "Formula Lich", "Drift Specter", "Layout Golem"] {
    encounter.boss.frame = NSRect(x: 0, y: 0, width: CompanionBlade.content - 20, height: 68)
    let bitmap = NSBitmapImageRep(
      bitmapDataPlanes: nil, pixelsWide: 272, pixelsHigh: 68,
      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
      colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
    tick(["boss_name": name, "boss_mode": true])
    encounter.boss.draw(encounter.boss.bounds)
    NSGraphicsContext.restoreGraphicsState()
    try require(bitmap.representation(using: .png, properties: [:]) != nil, "Arena render failed")
  }
  tick(["boss_mode": true])
  tick(["active": false, "boss_mode": true, "boss_hp": 0.0, "elapsed_ms": 16000])
  guard let deadline = encounter.victoryUntil else {
    throw Failure("Victory frame was not scheduled")
  }
  try require(
    abs(deadline - ProcessInfo.processInfo.systemUptime - 1.25) < 0.01,
    "Completion pose must hold for 1.25 seconds")
  try require(
    encounter.boss.victory && encounter.boss.hp == 0 && encounter.elapsed.stringValue == "16.0s"
      && !text(encounter.checklist).contains("○"),
    "Successful boss completion must show its victory frame")
  tick(["active": false, "boss_mode": true])
  progressController.receive(fixtureState())
  // A refreshed state must not admit another prompt before the final status arrives.
  let sentBefore = progressEvents.count
  progressBlade.composer.stringValue = "Too soon"
  progressBlade.sendPrompt()
  try require(progressEvents.count == sentBefore, "State refresh admitted an overlapping prompt")
  settleProgress()
  try require(
    progressBlade.progressCard === encounter && encounter.victoryUntil == deadline,
    "Duplicate completion or state/status reset the victory grace period")
  encounter.advance(at: deadline + 0.01)
  try require(
    progressBlade.progressCard == nil && encounter.superview == nil,
    "Boss completion failed to clear the progress card")

  submitProgress()
  tick(["boss_mode": true])
  let failedCard = progressBlade.progressCard!
  tick([
    "active": false, "boss_mode": true,
    "steps": [
      ["id": "think", "label": "Neon drafting response", "state": "failed"]
    ],
  ])
  try require(
    progressBlade.progressCard == nil && !failedCard.boss.victory,
    "Failed producer progress must never celebrate victory")
  settleProgress("Model unavailable")
  try require(
    progressBlade.composer.stringValue == "Fit this heading",
    "Progress failure lost the retry prompt")

  submitProgress()
  tick(["boss_mode": true])
  let statusFailure = progressBlade.progressCard!
  settleProgress("Connection lost")
  try require(
    progressBlade.progressCard == nil && !statusFailure.boss.victory,
    "Status-only failure left progress or claimed victory")
  submitProgress()
  progressController.receive(fixtureState())
  settleProgress()
  try require(
    progressBlade.progressCard == nil, "State/status-only completion left optimistic progress")

  submitProgress()
  tick(["boss_mode": true])
  let old = progressBlade.progressCard!
  tick(["active": false, "boss_mode": true])
  progressController.receive(fixtureState())
  settleProgress()
  submitProgress()
  let replacement = progressBlade.progressCard
  old.advance(at: ProcessInfo.processInfo.systemUptime + 1)
  try require(
    replacement != nil && replacement !== old && progressBlade.progressCard === replacement,
    "An old victory callback removed a newer turn")
  let errorsBefore = progressEvents.count
  tick(["steps": [["id": "bad", "label": "Bad", "state": "unknown"]]])
  try require(
    progressEvents.count == errorsBefore + 1
      && progressEvents.last?["type"] as? String == "error"
      && progressBlade.progressCard === replacement,
    "Malformed progress mutated the card instead of reporting an error")
  settleProgress("Stopped")
  try progressBlade.configure(["effort": "high"])
  var adaptive = fixtureState()
  adaptive["model_controls"] = ["model": "neon", "effort": "auto", "harness": "auto"]
  progressController.receive(adaptive)
  try require(
    progressBlade.controls.payload["effort"] as? String == "auto"
      && ModelControls.efforts.first?.id == "auto", "Adaptive effort did not sync from blade state")
}
let args = Array(CommandLine.arguments.dropFirst())
func option(_ name: String) -> String? {
  guard let i = args.firstIndex(of: name), i + 1 < args.count else { return nil }
  return args[i + 1]
}
func required(_ name: String) throws -> String {
  guard let value = option(name) else { throw Failure("Missing \(name)") }
  return value
}
do {
  if args.first == "--self-test" {
    try MainActor.assumeIsolated { try selfTest() }
  } else if args.first == "--inspect" {
    let doc = try openPDF(required("--inspect"))
    let pages =
      try option("--pages").map { value in
        try value.split(separator: ",").map { v -> Int in
          guard let n = Int(v) else { throw Failure("Invalid page CSV") }
          return n
        }
      } ?? Array(1...doc.pageCount)
    emit(try inspect(doc, pages: pages))
  } else if args.first == "--render" {
    let page = try pageAt(openPDF(required("--render")), Int(required("--page")) ?? 0)
    var crop: CGRect?
    if let value = option("--crop") {
      let values = value.split(separator: ",").compactMap { Double($0) }
      try require(values.count == 4, "Invalid crop")
      crop = try parsedRect(
        ["x": values[0], "y": values[1], "width": values[2], "height": values[3]], page: page)
    }
    try render(
      page, out: required("--out"), scale: Double(option("--scale") ?? "2") ?? 0, crop: crop)
    emit(["ok": true])
  } else if args.first == "--mutate" {
    let doc = try openPDF(required("--mutate"))
    let data = try Data(contentsOf: URL(fileURLWithPath: required("--ops-json")))
    guard let ops = try JSONSerialization.jsonObject(with: data) as? [[String: Any]] else {
      throw Failure("Operations must be an array")
    }
    let result = try mutate(doc, operations: ops)
    try writePDF(
      (0..<result.pageCount).compactMap { result.page(at: $0) },
      to: required("--out"), attributes: result.documentAttributes ?? [:])
    emit([
      "ok": true, "page_count": result.pageCount, "security_redaction": false,
      "method": "cover_and_redraw",
    ])
  } else if args.first == "--merge-pdfs" {
    try require(args.count >= 3, "Expected output PDF and input PDFs")
    let documents = try args.dropFirst(2).map(openPDF)
    let pages = documents.flatMap { doc in (0..<doc.pageCount).compactMap { doc.page(at: $0) } }
    try writePDF(pages, to: args[1], attributes: documents.first?.documentAttributes ?? [:])
    emit(["ok": true, "page_count": pages.count])
  } else if args.first == "--slice-pdf" {
    let doc = try openPDF(required("--slice-pdf"))
    let numbers = try required("--pages").split(separator: ",").map { value -> Int in
      guard let n = Int(value) else { throw Failure("Invalid page CSV") }
      return n
    }
    let pages = try numbers.map { try pageAt(doc, $0) }
    try writePDF(pages, to: required("--out"), attributes: doc.documentAttributes ?? [:])
    emit(["ok": true, "page_count": pages.count])
  } else if args.first == "--ui" {
    let controller = try GlassController(
      path: required("--ui"), page: Int(option("--page") ?? "1") ?? 1,
      defaults: [
        "harness": option("--harness") ?? "auto", "model": option("--model") ?? "Neon",
        "effort": option("--effort") ?? "auto",
      ])
    let app = NSApplication.shared
    app.setActivationPolicy(.regular)
    app.delegate = controller
    app.run()
  } else {
    throw Failure(
      "Usage: pdf-glass --self-test [--blade-state JSON] | --inspect PDF [--pages CSV] | --render PDF --page N --out PNG [--scale 2] [--crop x,y,w,h] | --mutate PDF --ops-json JSON --out PDF | --merge-pdfs OUT IN... | --slice-pdf PDF --pages CSV --out PDF | --ui PDF [--page N] [--harness NAME] [--model NAME] [--effort NAME]"
    )
  }
} catch {
  emit(["ok": false, "error": "\(error)"])
  exit(1)
}
