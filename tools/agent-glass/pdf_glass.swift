// Native PDF adapter. Point rectangles use top-left crop-box coordinates.
// replace_rect_text is a visible vector cover, NOT secure content redaction.
import AppKit
import CoreGraphics
import Foundation
import PDFKit
import Quartz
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
  // Embedded metadata travels with the PDF and the Core binary-artifact journal.
  // Rehydrate only invisible editorial records; never re-draw already baked ink.
  let keywords = doc.documentAttributes?[PDFDocumentAttribute.keywordsAttribute] as? [String] ?? []
  for keyword in keywords where keyword.hasPrefix(editorialMarker) {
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
func writePDF(_ pages: [PDFPage], to path: String, attributes: [AnyHashable: Any] = [:]) throws {
  try require(!pages.isEmpty, "Cannot write an empty PDF")
  let output = URL(fileURLWithPath: path)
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
  var keywords = (attributes[PDFDocumentAttribute.keywordsAttribute] as? [String] ?? []).filter {
    !$0.hasPrefix(editorialMarker)
  }
  let records = pages.map(editorialRecords)
  if records.contains(where: { !$0.isEmpty }) {
    keywords.append(
      editorialMarker + (try JSONSerialization.data(withJSONObject: records)).base64EncodedString())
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
    cg.endPDFPage()
  }
  cg.closePDF()
  try require(
    try openPDF(temporary.path).pageCount == pages.count, "Vector PDF verification failed")
  try Data(contentsOf: temporary).write(to: output, options: .atomic)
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
        lines.append(line)
      }
    }
    let margin = min(72.0, b.height * 0.1)
    let bodyWords = lines.reduce(0) { acc, line in
      let y = (line["y"] as? CGFloat) ?? 0
      let h = (line["height"] as? CGFloat) ?? 0
      guard y >= margin && (y + h) <= (b.height - margin) else { return acc }
      let text = (line["text"] as? String) ?? ""
      return acc + text.split(whereSeparator: \.isWhitespace).count
    }
    var usedOCR = false
    if bodyWords < 15 {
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
    for replacement in replacements {
      guard let r = try? parsedRect(replacement, page: page) else { continue }
      lines.removeAll { line in
        guard let rect = try? parsedRect(line, page: page) else { return false }
        return r.contains(CGPoint(x: rect.midX, y: rect.midY))
      }
      var line = rectData(r, page)
      line["text"] = replacement["text"] ?? ""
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
func background(_ op: [String: Any], page: PDFPage, rect: CGRect) throws -> NSColor {
  let value = op["background"] as? String ?? "auto"
  if value != "auto" { return try color(value) }
  let bitmap = try raster(page, scale: 1, crop: nil)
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
func foregroundInk(_ page: PDFPage, rect: CGRect, fill: NSColor) throws -> NSColor {
  let bitmap = try raster(page, scale: 2, crop: rect)
  let base = luminance(fill)
  var samples = [(CGFloat, NSColor)]()
  // Keep thin glyph strokes at 2x; reject the surrounding fill by luminance.
  for y in 1..<max(1, bitmap.pixelsHigh - 1) {
    for x in 1..<max(1, bitmap.pixelsWide - 1) {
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
func replaceText(_ page: PDFPage, op: [String: Any]) throws -> PDFPage {
  try require(page.rotation == 0, "Rotated-page replacement requires source reflow")
  let r = try parsedRect(op, page: page)
  let b = page.bounds(for: .cropBox)
  guard let text = op["text"] as? String else { throw Failure("Replacement text required") }
  let selection = page.selection(for: pdfRect(r, page))
  let attributed = selection?.attributedString
  let attrs =
    (attributed?.length ?? 0) > 0 ? attributed?.attributes(at: 0, effectiveRange: nil) : nil
  let original = attrs?[.font] as? NSFont
  let size =
    op["font_size"] as? Double
    ?? Double(original?.pointSize ?? inferredSize(page, rect: r, selection: selection))
  try require(size.isFinite && size > 0 && size <= 200, "Invalid font size")
  let fontName = op["font_family"] as? String ?? original?.fontName ?? "Helvetica"
  guard let baseFont = NSFont(name: fontName, size: size) else {
    throw Failure("Font unavailable: \(fontName)")
  }
  let fit =
    op["single_line"] as? Bool == true ? "single_line" : (op["fit_mode"] as? String ?? "auto")
  try require(["auto", "single_line", "wrap"].contains(fit), "Invalid fit_mode")
  try require(
    fit != "single_line" || text.rangeOfCharacter(from: .newlines) == nil,
    "Single-line replacement contains a newline")
  let paragraph = NSMutableParagraphStyle()
  switch op["alignment"] as? String ?? "left" {
  case "left": paragraph.alignment = .left
  case "right": paragraph.alignment = .right
  case "center": paragraph.alignment = .center
  case "justified": paragraph.alignment = .justified
  default: throw Failure("Invalid alignment")
  }
  paragraph.lineBreakMode = fit == "single_line" ? .byClipping : .byWordWrapping
  let fill = try background(op, page: page, rect: r)
  let inkValue = op["color"] as? String ?? "auto"
  let ink =
    try inkValue == "auto"
    ? (attrs?[.foregroundColor] as? NSColor ?? foregroundInk(page, rect: r, fill: fill))
    : color(inkValue)
  let options: NSString.DrawingOptions = [.usesLineFragmentOrigin, .usesFontLeading]
  let floor =
    fit == "single_line" ? min(size, 5.5) : (fit == "auto" ? min(size, max(6, size * 0.7)) : size)
  var fitted: NSAttributedString?
  var fittedSize = size
  var fittedKern = 0.0
  while true {
    var font = NSFontManager.shared.convert(baseFont, toSize: fittedSize)
    if op["bold"] as? Bool == true {
      font = NSFontManager.shared.convert(font, toHaveTrait: .boldFontMask)
    }
    for kern in (fit == "single_line" ? [0.0, -0.1, -0.2, -0.3] : [0.0]) {
      let candidate = NSAttributedString(
        string: text,
        attributes: [
          .font: font, .foregroundColor: ink, .paragraphStyle: paragraph, .kern: kern,
        ])
      let measured = candidate.boundingRect(
        with: CGSize(
          width: fit == "single_line" ? .greatestFiniteMagnitude : r.width,
          height: .greatestFiniteMagnitude), options: options)
      // A long unbreakable token must also fit; boundingRect can report the container width.
      let widestToken =
        text.split(whereSeparator: \.isWhitespace).map {
          NSAttributedString(string: String($0), attributes: [.font: font, .kern: kern]).size()
            .width
        }.max() ?? 0
      if measured.height <= r.height && measured.width <= r.width && widestToken <= r.width {
        fitted = candidate
        fittedKern = kern
        break
      }
    }
    if fitted != nil || fittedSize <= floor { break }
    fittedSize = max(floor, fittedSize - 0.25)
  }
  guard let string = fitted else {
    throw Failure("Replacement overflows rectangle; use source reflow or enlarge selection")
  }
  let data = NSMutableData()
  var media = CGRect(origin: .zero, size: b.size)
  guard let consumer = CGDataConsumer(data: data),
    let cg = CGContext(consumer: consumer, mediaBox: &media, nil)
  else { throw Failure("Cannot create PDF context") }
  guard let pageRef = page.pageRef else { throw Failure("Missing vector page reference") }
  cg.beginPDFPage(nil)
  cg.saveGState()
  cg.translateBy(x: -b.minX, y: -b.minY)
  cg.drawPDFPage(pageRef)
  cg.restoreGState()
  cg.setFillColor(fill.cgColor)
  cg.fill(CGRect(x: r.minX, y: b.height - r.maxY, width: r.width, height: r.height))
  NSGraphicsContext.saveGraphicsState()
  NSGraphicsContext.current = NSGraphicsContext(cgContext: cg, flipped: false)
  string.draw(
    with: CGRect(x: r.minX, y: b.height - r.maxY, width: r.width, height: r.height),
    options: [.usesLineFragmentOrigin, .usesFontLeading])
  NSGraphicsContext.restoreGraphicsState()
  cg.endPDFPage()
  cg.closePDF()
  guard let result = PDFDocument(data: data as Data)?.page(at: 0) else {
    throw Failure("Cannot reopen vector result")
  }
  // Store active editorial copy explicitly: readers must not mistake underlying
  // covered text for the active replacement. This annotation is not rendered.
  for annotation in page.annotations {
    if annotation.userName == "Glass editorial replacement"
      && annotation.bounds.intersects(pdfRect(r, page))
    {
      continue
    }
    if let copy = annotation.copy() as? PDFAnnotation {
      copy.bounds = annotation.bounds.offsetBy(dx: -b.minX, dy: -b.minY)
      result.addAnnotation(copy)
    }
  }
  let rgb = ink.usingColorSpace(.deviceRGB) ?? ink
  let metadata: [String: Any] = [
    "text": text, "rect_pt": rectData(r, page), "security_redaction": false,
    "method": "cover_and_redraw", "fit_mode": fit, "font_size": fittedSize,
    "font_family": baseFont.fontName, "kerning": fittedKern,
    "color_rgb": [rgb.redComponent, rgb.greenComponent, rgb.blueComponent],
  ]
  try addEditorialRecord(metadata, to: result)
  return result
}
func mutate(_ doc: PDFDocument, operations: [[String: Any]]) throws -> PDFDocument {
  for op in operations {
    switch op["type"] as? String {
    case "replace_rect_text":
      let number = op["page"] as? Int ?? 0
      let replacement = try replaceText(pageAt(doc, number), op: op)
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
func fixture() throws -> PDFDocument {
  let data = NSMutableData()
  var media = CGRect(x: 0, y: 0, width: 612, height: 792)
  guard let consumer = CGDataConsumer(data: data),
    let cg = CGContext(consumer: consumer, mediaBox: &media, nil)
  else { throw Failure("Fixture context") }
  for i in 1...3 {
    cg.beginPDFPage(nil)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(cgContext: cg, flipped: false)
    NSAttributedString(
      string: "Section \(i)\nRevenue $1,200\nMargin 25 percent",
      attributes: [.font: NSFont(name: "Helvetica", size: 16)!]
    ).draw(in: CGRect(x: 40, y: 620, width: 500, height: 120))
    NSGraphicsContext.restoreGraphicsState()
    cg.endPDFPage()
  }
  cg.closePDF()
  guard let doc = PDFDocument(data: data as Data) else { throw Failure("Fixture decode") }
  return doc
}
func selfTest() throws {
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
  emit(["ok": true])
}

// UI protocol: stdin accepts reload_pdf, status, threads and changes. Thread rows
// carry id, page, rect_pt, text, and references [{page, rect_pt}]. All actions echo IDs.
class FlippedClipView: NSClipView {
  override var isFlipped: Bool { true }
}
class GlassOverlay: NSView {
  weak var owner: MarqueePDFView?
  override func hitTest(_ point: NSPoint) -> NSView? { nil }
  override func draw(_ dirtyRect: NSRect) { owner?.drawAnchors() }
}
class MarqueePDFView: PDFView {
  let overlay = GlassOverlay()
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
  var marquee = false
  var anchor: NSPoint?
  var selectionRect: NSRect?
  var selected: ((PDFPage, CGRect) -> Void)?
  var badges: [[String: Any]] = []
  override func mouseDown(with event: NSEvent) {
    if marquee || event.modifierFlags.contains(.option) {
      clearSelection()
      anchor = convert(event.locationInWindow, from: nil)
      selectionRect = nil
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
    guard anchor != nil else {
      super.mouseUp(with: event)
      return
    }
    anchor = nil
    guard let r = selectionRect else { return }
    if let page = page(for: CGPoint(x: r.midX, y: r.midY), nearest: false) {
      let clipped = convert(r, to: page).intersection(page.bounds(for: .cropBox))
      if !clipped.isEmpty { selected?(page, topRect(clipped, page)) }
    }
  }
  func drawAnchors() {
    if let r = selectionRect {
      NSColor.systemTeal.withAlphaComponent(0.18).setFill()
      r.fill()
      NSColor.systemTeal.setStroke()
      NSBezierPath(rect: r).stroke()
    }
    for badge in badges {
      guard let n = badge["page"] as? Int, let doc = document, let page = try? pageAt(doc, n),
        let r = try? parsedRect(badge, page: page)
      else { continue }
      let box = convert(pdfRect(r, page), from: page)
      NSAttributedString(
        string: "💬 #\(badge["id"] ?? "")",
        attributes: [
          .font: NSFont.systemFont(ofSize: 12), .foregroundColor: NSColor.labelColor,
          .backgroundColor: NSColor.controlBackgroundColor,
        ]
      ).draw(at: NSPoint(x: box.maxX + 4, y: box.maxY - 18))
    }
  }
}
class GlassController: NSObject, NSApplicationDelegate, NSWindowDelegate {
  let path: String
  let startPage: Int
  let pdf = MarqueePDFView(), window = NSWindow(), thumbnail = PDFThumbnailView()
  let prompt = NSTextField(), status = NSTextField(labelWithString: "Idle"), model = NSPopUpButton()
  let harness = NSPopUpButton(), effort = NSPopUpButton()
  let selectionLabel = NSTextField(labelWithString: "No selection")
  let pointer = NSSegmentedControl(
    labels: ["Text", "Box"], trackingMode: .selectOne, target: nil, action: nil)
  let defaults: [String: Any]
  let mode = NSSegmentedControl(
    labels: ["Read / Select", "Challenge", "Edit"], trackingMode: .selectOne, target: nil,
    action: nil)
  let tabs = NSTabView(), threadStack = NSStackView(), changeStack = NSStackView()
  var chosen: [String: Any] = [:]
  var actions: [String: () -> Void] = [:]
  init(path: String, page: Int, defaults: [String: Any] = [:]) {
    self.path = path
    startPage = page
    self.defaults = defaults
  }
  func button(_ title: String, action: @escaping () -> Void) -> NSButton {
    let b = NSButton(title: title, target: self, action: #selector(clicked(_:)))
    let id = UUID().uuidString
    b.identifier = NSUserInterfaceItemIdentifier(id)
    actions[id] = action
    return b
  }
  @objc func clicked(_ sender: NSButton) {
    if let id = sender.identifier?.rawValue { actions[id]?() }
  }
  @objc func changedMode() {
    prompt.placeholderString = "Select text or drag a box, then ask or edit"
  }
  @objc func changedPointer() { pdf.marquee = pointer.selectedSegment == 1 }
  private func modelFamily(_ key: String) -> String {
    switch key {
    case "opus", "sonnet": return "claude"
    case "neon", "carbon": return "agy"
    case "astra", "sol": return "codex"
    default: return ""
    }
  }
  @objc func changedHarness() {
    let h = harness.selectedItem?.representedObject as? String ?? "auto"
    let m = model.selectedItem?.representedObject as? String ?? "opus"
    guard ["claude", "agy", "codex"].contains(h), modelFamily(m) != h else { return }
    let flagship = ["claude": "Opus 5.5", "agy": "Neon", "codex": "Astra"][h] ?? "Opus 5.5"
    model.selectItem(withTitle: flagship)
  }
  @objc func changedModel() {
    let h = harness.selectedItem?.representedObject as? String ?? "auto"
    let m = model.selectedItem?.representedObject as? String ?? "opus"
    guard ["claude", "agy", "codex"].contains(h), modelFamily(m) != h else { return }
    harness.selectItem(at: 0)
  }
  @objc func changedPage() {
    guard let page = pdf.currentPage else { return }
    let b = page.bounds(for: .cropBox)
    let margin = min(72.0, page.bounds(for: .cropBox).height * 0.1)
    let body = CGRect(x: b.minX, y: b.minY + margin, width: b.width, height: b.height - 2 * margin)
    let count = cleanLineText(page.selection(for: body)?.string ?? "").split(
      whereSeparator: \.isWhitespace
    ).count
    pointer.selectedSegment = count < 15 ? 1 : 0
    changedPointer()
  }
  func updateSelectionLabel() {
    guard let page = chosen["page"] as? Int else {
      selectionLabel.stringValue = "No selection"
      return
    }
    let quote = (chosen["quote"] as? String ?? "").split(whereSeparator: \.isWhitespace).joined(
      separator: " ")
    selectionLabel.stringValue =
      "p. \(page) · \(quote.isEmpty ? "Box selection" : String(quote.prefix(90)))"
    selectionLabel.toolTip = quote
  }
  @objc func changedSelection() {
    guard let selection = pdf.currentSelection, let page = selection.pages.first,
      let doc = pdf.document, !(selection.string ?? "").isEmpty
    else {
      chosen = [:]
      updateSelectionLabel()
      return
    }
    chosen = [
      "page": doc.index(for: page) + 1,
      "rect_pt": rectData(topRect(selection.bounds(for: page), page), page),
      "quote": selection.string ?? "",
    ]
    pdf.selectionRect = nil
    pdf.refreshOverlay()
    updateSelectionLabel()
  }
  func clearChosen() {
    pdf.clearSelection()
    pdf.selectionRect = nil
    pdf.refreshOverlay()
    chosen = [:]
    updateSelectionLabel()
  }
  func configuredAction(_ event: [String: Any]) -> [String: Any] {
    var result = event
    result["harness"] = harness.selectedItem?.representedObject as? String ?? "auto"
    result["model"] = model.titleOfSelectedItem ?? "Opus 5.5"
    result["effort"] = effort.selectedItem?.representedObject as? String ?? "high"
    return result
  }
  func configure(_ message: [String: Any]) throws {
    var changes = [(NSPopUpButton, NSMenuItem)]()
    for (key, popup) in [("harness", harness), ("model", model), ("effort", effort)] {
      guard let value = message[key] as? String else { continue }
      guard
        let item = popup.itemArray.first(where: {
          $0.title.caseInsensitiveCompare(value) == .orderedSame
            || ($0.representedObject as? String)?.caseInsensitiveCompare(value) == .orderedSame
        })
      else { throw Failure("Unsupported \(key): \(value)") }
      changes.append((popup, item))
    }
    for (popup, item) in changes { popup.select(item) }
  }
  @objc func sendPrompt() {
    let text = prompt.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !text.isEmpty else { return }
    var event = chosen
    if let selection = pdf.currentSelection, let page = selection.pages.first,
      let doc = pdf.document
    {
      event = [
        "page": doc.index(for: page) + 1,
        "rect_pt": rectData(topRect(selection.bounds(for: page), page), page),
        "quote": selection.string ?? "",
      ]
    }
    event["type"] =
      event["page"] == nil
      ? "doc_prompt" : (mode.selectedSegment == 2 ? "edit_selection" : "ask_selection")
    event["prompt"] = text
    emit(configuredAction(event))
    status.stringValue = "Thinking…"
    prompt.stringValue = ""
  }
  func applicationDidFinishLaunching(_ notification: Notification) {
    do {
      pdf.document = try openPDF(path)
      pdf.go(to: try pageAt(pdf.document!, startPage))
    } catch {
      emit(["type": "error", "error": "\(error)"])
      NSApp.terminate(nil)
      return
    }
    window.setContentSize(NSSize(width: 1280, height: 850))
    window.title = "Glass · \(URL(fileURLWithPath:path).lastPathComponent)"
    window.styleMask = [.titled, .closable, .resizable, .miniaturizable, .fullSizeContentView]
    window.titlebarAppearsTransparent = true
    window.delegate = self
    let root = NSStackView()
    root.orientation = .vertical
    root.spacing = 0
    root.translatesAutoresizingMaskIntoConstraints = false
    window.contentView = root
    let split = NSSplitView()
    split.isVertical = true
    split.dividerStyle = .thin
    thumbnail.pdfView = pdf
    thumbnail.thumbnailSize = NSSize(width: 85, height: 110)
    thumbnail.widthAnchor.constraint(equalToConstant: 110).isActive = true
    pdf.autoScales = true
    pdf.displayMode = .singlePageContinuous
    pdf.displayDirection = .vertical
    pdf.wantsLayer = true
    pdf.installOverlay()
    pdf.selected = { [weak self] page, r in
      guard let self, let doc = self.pdf.document else { return }
      self.chosen = [
        "page": doc.index(for: page) + 1, "rect_pt": rectData(r, page),
        "quote": selectedQuote(page, rect: r),
      ]
      self.updateSelectionLabel()
      self.window.makeFirstResponder(self.prompt)
    }
    NotificationCenter.default.addObserver(
      self, selector: #selector(changedSelection), name: .PDFViewSelectionChanged, object: pdf)
    NotificationCenter.default.addObserver(
      self, selector: #selector(changedPage), name: .PDFViewPageChanged, object: pdf)
    split.addArrangedSubview(thumbnail)
    split.addArrangedSubview(pdf)
    tabs.widthAnchor.constraint(greaterThanOrEqualToConstant: 300).isActive = true
    for (title, stack) in [("Threads", threadStack), ("Changes", changeStack)] {
      stack.orientation = .vertical
      stack.alignment = .leading
      stack.spacing = 12
      stack.edgeInsets = NSEdgeInsets(top: 16, left: 12, bottom: 16, right: 12)
      let scroll = NSScrollView()
      scroll.contentView = FlippedClipView()
      scroll.hasVerticalScroller = true
      scroll.documentView = stack
      stack.translatesAutoresizingMaskIntoConstraints = false
      stack.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor).isActive = true
      let item = NSTabViewItem(identifier: title)
      item.label = title
      item.view = scroll
      tabs.addTabViewItem(item)
    }
    split.addArrangedSubview(tabs)
    root.addArrangedSubview(split)
    let dock = NSVisualEffectView()
    dock.material = .hudWindow
    dock.appearance = NSAppearance(named: .darkAqua)
    dock.blendingMode = .withinWindow
    let controls = NSStackView()
    controls.orientation = .vertical
    controls.alignment = .leading
    controls.spacing = 8
    controls.translatesAutoresizingMaskIntoConstraints = false
    mode.selectedSegment = 0
    mode.target = self
    mode.action = #selector(changedMode)
    pointer.target = self
    pointer.action = #selector(changedPointer)
    harness.target = self
    harness.action = #selector(changedHarness)
    model.target = self
    model.action = #selector(changedModel)
    for (title, id) in [
      ("Auto (OAuth)", "auto"), ("Claude", "claude"), ("Antigravity", "agy"),
      ("Codex", "codex"), ("Direct API", "api"),
    ] {
      harness.addItem(withTitle: title)
      harness.lastItem?.representedObject = id
    }
    model.addItems(withTitles: ["Opus 5.5", "Sonnet 5.5", "Neon", "Carbon", "Astra", "Sol"])
    for item in model.itemArray {
      item.representedObject = item.title.components(separatedBy: " ").first?.lowercased()
    }
    harness.target = self
    harness.action = #selector(changedHarness)
    model.target = self
    model.action = #selector(changedModel)
    for (title, id) in [
      ("Low", "low"), ("Med", "medium"), ("High", "high"), ("XHigh", "xhigh"), ("Max", "max"),
    ] {
      effort.addItem(withTitle: title)
      effort.lastItem?.representedObject = id
    }
    effort.selectItem(withTitle: "High")
    do { try configure(defaults) } catch {
      emit(["type": "error", "error": "\(error)"])
      NSApp.terminate(nil)
      return
    }
    changedPage()
    prompt.target = self
    prompt.action = #selector(sendPrompt)
    prompt.placeholderString = "Ask this document"
    prompt.widthAnchor.constraint(greaterThanOrEqualToConstant: 180).isActive = true
    let ask = button("Ask Doc ⌘K") { [weak self] in
      self?.clearChosen()
      self?.window.makeFirstResponder(self?.prompt)
    }
    ask.keyEquivalent = "k"
    ask.keyEquivalentModifierMask = .command
    let toolbar = NSStackView()
    let entry = NSStackView()
    let selectionRow = NSStackView()
    for row in [toolbar, entry, selectionRow] {
      row.spacing = 8
      controls.addArrangedSubview(row)
    }
    for view in [
      button("▥") { [weak self] in
        guard let self else { return }
        self.thumbnail.isHidden.toggle()
      }, mode, pointer, ask, NSTextField(labelWithString: "Harness"), harness,
      NSTextField(labelWithString: "Model"), model, NSTextField(labelWithString: "Effort"), effort,
    ] { toolbar.addArrangedSubview(view) }
    for view in [prompt, button("Send") { [weak self] in self?.sendPrompt() }, status] {
      entry.addArrangedSubview(view)
    }
    selectionLabel.lineBreakMode = .byTruncatingTail
    selectionRow.addArrangedSubview(selectionLabel)
    selectionRow.addArrangedSubview(button("Clear ×") { [weak self] in self?.clearChosen() })
    entry.widthAnchor.constraint(equalTo: controls.widthAnchor).isActive = true
    selectionRow.widthAnchor.constraint(equalTo: controls.widthAnchor).isActive = true
    prompt.setContentHuggingPriority(.defaultLow, for: .horizontal)
    dock.addSubview(controls)
    NSLayoutConstraint.activate([
      controls.leadingAnchor.constraint(equalTo: dock.leadingAnchor, constant: 12),
      controls.trailingAnchor.constraint(equalTo: dock.trailingAnchor, constant: -12),
      controls.topAnchor.constraint(equalTo: dock.topAnchor, constant: 14),
      controls.bottomAnchor.constraint(equalTo: dock.bottomAnchor, constant: -14),
    ])
    root.addArrangedSubview(dock)
    split.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true
    dock.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true
    window.center()
    window.makeKeyAndOrderFront(nil)
    NSApp.activate(ignoringOtherApps: true)
    emit(["type": "ready", "path": path, "page_count": pdf.document!.pageCount])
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
  func jump(_ row: [String: Any]) {
    guard let n = row["page"] as? Int, let doc = pdf.document, let page = try? pageAt(doc, n) else {
      return
    }
    if let r = try? parsedRect(row, page: page) {
      pdf.go(
        to: PDFDestination(
          page: page, at: CGPoint(x: pdfRect(r, page).minX, y: pdfRect(r, page).maxY)))
    } else {
      pdf.go(to: page)
    }
  }
  func receive(_ message: [String: Any]) {
    do {
      switch message["type"] as? String {
      case "config": try configure(message)
      case "reload_pdf":
        guard let path = message["path"] as? String else { throw Failure("reload path required") }
        let doc = try openPDF(path)
        let old = pdf.document
        let page = pdf.currentPage
        let destination = pdf.currentDestination
        let index = page.flatMap { old?.index(for: $0) } ?? 0
        let scale = pdf.scaleFactor
        let auto = pdf.autoScales
        pdf.document = doc
        if message["preserve_scroll"] as? Bool ?? true,
          let target = doc.page(at: min(index, doc.pageCount - 1))
        {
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
        clearChosen()
        changedPage()
        status.stringValue = "Saved ✓"
        emit(["type": "reloaded", "path": path])
      case "status": status.stringValue = message["text"] as? String ?? "Idle"
      case "threads", "changes":
        let isThread = message["type"] as? String == "threads"
        let stack = isThread ? threadStack : changeStack
        for view in stack.arrangedSubviews {
          stack.removeArrangedSubview(view)
          view.removeFromSuperview()
        }
        let rows = message["items"] as? [[String: Any]] ?? []
        if isThread {
          pdf.badges = rows
          pdf.refreshOverlay()
          if let selectedThread = chosen["thread_id"] as? String,
            !rows.contains(where: { $0["id"] as? String == selectedThread })
          {
            clearChosen()
          }
        }
        if !rows.isEmpty {
          let actions: [(String, String)] = isThread
            ? [("Clear Threads", "clear_threads")]
            : [("Revert All", "revert_all"), ("Revert & Start Over", "start_over"),
              ("Lock Baseline", "lock_baseline")]
          let toolbar = NSStackView()
          toolbar.spacing = 4
          for (title, kind) in actions {
            let action = button(title) { emit(["type": kind]) }
            action.controlSize = .mini
            action.font = NSFont.systemFont(ofSize: 10)
            toolbar.addArrangedSubview(action)
          }
          stack.addArrangedSubview(toolbar)
        } else if !isThread {
          let empty = NSTextField(wrappingLabelWithString: "No active uncommitted changes")
          empty.font = NSFont.systemFont(ofSize: 12)
          empty.textColor = .secondaryLabelColor
          stack.addArrangedSubview(empty)
        }
        for (idx, row) in rows.enumerated() {
          if isThread {
            let pageNum = row["page"] as? Int
            let q = (row["question"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let prefix = pageNum.map { "p. \($0) · " } ?? ""
            let qLabel = NSTextField(wrappingLabelWithString: "\(prefix)\(q.isEmpty ? "Thread" : q)")
            qLabel.font = NSFont.systemFont(ofSize: 12, weight: .semibold)
            qLabel.textColor = .secondaryLabelColor
            qLabel.widthAnchor.constraint(lessThanOrEqualToConstant: 250).isActive = true
            let dismiss = button("×") {
              emit(["type": "dismiss_thread", "thread_id": row["id"] ?? ""])
            }
            dismiss.controlSize = .small
            dismiss.toolTip = "Dismiss thread"
            let header = NSStackView(views: [qLabel, dismiss])
            header.alignment = .top
            header.spacing = 6
            stack.addArrangedSubview(header)
          }
          let label = NSTextField(
            wrappingLabelWithString: row["text"] as? String ?? row["summary"] as? String ?? "")
          label.font = NSFont.systemFont(ofSize: 12.5)
          label.widthAnchor.constraint(lessThanOrEqualToConstant: 280).isActive = true
          stack.addArrangedSubview(label)
          if isThread {
            var seenPages = Set<Int>()
            var uniqueRefs = [(Int, [String: Any])]()
            for ref in row["references"] as? [[String: Any]] ?? [row] {
              if let n = ref["page"] as? Int, seenPages.insert(n).inserted {
                uniqueRefs.append((n, ref))
              }
            }
            uniqueRefs.sort { $0.0 < $1.0 }
            var chunk = [NSView]()
            for (n, ref) in uniqueRefs {
              let pill = button("p. \(n)") { [weak self] in self?.jump(ref) }
              pill.controlSize = .small
              chunk.append(pill)
              if chunk.count == 4 {
                let rStack = NSStackView(views: chunk)
                rStack.spacing = 6
                stack.addArrangedSubview(rStack)
                chunk.removeAll()
              }
            }
            if !chunk.isEmpty {
              let rStack = NSStackView(views: chunk)
              rStack.spacing = 6
              stack.addArrangedSubview(rStack)
            }
            let replyBtn = button("Reply") { [weak self] in
              self?.pdf.clearSelection()
              self?.chosen = row
              self?.chosen["thread_id"] = row["id"]
              self?.updateSelectionLabel()
              self?.mode.selectedSegment = 1
              self?.changedMode()
              self?.window.makeFirstResponder(self?.prompt)
            }
            let applyBtn = button("Apply as Edit →") { [weak self] in
              guard let self else { return }
              emit(
                self.configuredAction(["type": "promote_thread", "thread_id": row["id"] ?? ""]))
            }
            let actionsRow = NSStackView(views: [replyBtn, applyBtn])
            actionsRow.spacing = 8
            stack.addArrangedSubview(actionsRow)
          } else {
            stack.addArrangedSubview(
              button("× Undo this change") {
                emit(["type": "undo_entry", "entry_id": row["id"] ?? ""])
              })
          }
          if idx + 1 < rows.count {
            let sep = NSBox()
            sep.boxType = .separator
            sep.widthAnchor.constraint(equalToConstant: 276).isActive = true
            stack.addArrangedSubview(sep)
          }
        }
        if let docView = stack.superview {
          docView.scroll(NSPoint(x: 0, y: 0))
        }
      default: throw Failure("Unknown stdin message")
      }
    } catch { emit(["type": "error", "error": "\(error)"]) }
  }
  func windowWillClose(_ notification: Notification) {
    emit(["type": "closed"])
    NSApp.terminate(nil)
  }
  deinit { NotificationCenter.default.removeObserver(self) }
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
    try selfTest()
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
        "harness": option("--harness") ?? "auto", "model": option("--model") ?? "Opus 5.5",
        "effort": option("--effort") ?? "high",
      ])
    let app = NSApplication.shared
    app.setActivationPolicy(.regular)
    app.delegate = controller
    app.run()
  } else {
    throw Failure(
      "Usage: pdf-glass --self-test | --inspect PDF [--pages CSV] | --render PDF --page N --out PNG [--scale 2] [--crop x,y,w,h] | --mutate PDF --ops-json JSON --out PDF | --merge-pdfs OUT IN... | --slice-pdf PDF --pages CSV --out PDF | --ui PDF [--page N] [--harness NAME] [--model NAME] [--effort NAME]"
    )
  }
} catch {
  emit(["ok": false, "error": "\(error)"])
  exit(1)
}
