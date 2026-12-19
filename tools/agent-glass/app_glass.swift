// Native canvas runtime. JSON geometry uses top-left screen/content coordinates.
import AppKit
import ApplicationServices
import CoreGraphics
import Foundation

func emit(_ object: Any) {
  guard let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
  else { return }
  FileHandle.standardOutput.write(data)
  FileHandle.standardOutput.write(Data([10]))
}
func rectJSON(_ r: CGRect) -> [String: Double] {
  ["x": r.minX, "y": r.minY, "width": r.width, "height": r.height]
}
func jsonRect(_ value: Any?) -> CGRect {
  let d = value as? [String: Any] ?? [:]
  func n(_ key: String) -> Double { (d[key] as? NSNumber)?.doubleValue ?? 0 }
  return CGRect(x: n("x"), y: n("y"), width: n("width"), height: n("height"))
}
func box(_ frame: CGRect, _ content: CGRect) -> [Int] {
  guard content.width > 0, content.height > 0 else { return [0, 0, 0, 0] }
  return [
    frame.minY / content.height, frame.minX / content.width,
    frame.maxY / content.height, frame.maxX / content.width,
  ].map { Int((min(1, max(0, $0)) * 1000).rounded()) }
}
func contentRect(_ window: CGRect, simulator: Bool, candidates: [CGRect]) -> CGRect {
  let valid = candidates.filter {
    $0.width >= 100 && $0.height >= 100 && window.contains($0)
      && $0.height < window.height && $0.minY > window.minY
  }
  if simulator, let viewport = valid.max(by: { $0.width * $0.height < $1.width * $1.height }) {
    return viewport
  }
  // AX can be unavailable before permission is granted. The fallback is explicit
  // in dump-ax's content_bounds_source and never presented as a measured viewport.
  let titlebar: CGFloat = simulator ? 38 : 0
  return CGRect(
    x: window.minX, y: window.minY + titlebar, width: window.width,
    height: max(0, window.height - titlebar))
}
func decode(_ line: String) throws -> [String: Any] {
  guard let data = line.data(using: .utf8),
    let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
    let type = object["type"] as? String,
    ["elements", "status", "history", "threads", "model_controls", "quit"].contains(type)
  else {
    throw NSError(
      domain: "canvas-glass", code: 1, userInfo: [NSLocalizedDescriptionKey: "Invalid HUD command"])
  }
  func invalid() -> NSError {
    NSError(
      domain: "canvas-glass", code: 1,
      userInfo: [NSLocalizedDescriptionKey: "Invalid payload for " + type])
  }
  switch type {
  case "elements":
    guard let items = object["items"] as? [[String: Any]] else { throw invalid() }
    for item in items {
      guard let frame = item["frame"] as? [String: NSNumber],
        ["x", "y", "width", "height"].allSatisfy({ frame[$0]?.doubleValue.isFinite == true }),
        frame["width"]!.doubleValue >= 0, frame["height"]!.doubleValue >= 0
      else { throw invalid() }
    }
  case "status":
    guard let state = object["state"] as? String,
      ["idle", "editing", "saved", "error"].contains(state)
    else { throw invalid() }
  case "model_controls":
    guard let model = object["model"] as? String,
      ["opus", "sonnet", "neon", "carbon", "astra", "sol"].contains(model),
      let harness = object["harness"] as? String,
      ["auto", "claude", "agy", "codex", "api"].contains(harness),
      let effort = object["effort"] as? String,
      ["low", "medium", "high", "xhigh", "max"].contains(effort)
    else { throw invalid() }
  case "history":
    guard let entries = object["entries"] as? [[String: Any]],
      entries.allSatisfy({ ($0["tx_id"] as? String)?.isEmpty == false && $0["summary"] is String })
    else { throw invalid() }
  default: break
  }
  return object
}
let arguments = Array(CommandLine.arguments.dropFirst())
func argument(_ key: String) -> String? {
  guard let index = arguments.firstIndex(of: key), index + 1 < arguments.count else { return nil }
  return arguments[index + 1]
}
func windows() -> [[String: Any]] {
  let rows =
    CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
    as? [[String: Any]] ?? []
  return rows.compactMap { row in
    guard (row[kCGWindowLayer as String] as? Int) == 0,
      let raw = row[kCGWindowBounds as String] as? [String: Any],
      let bounds = CGRect(dictionaryRepresentation: raw as CFDictionary), bounds.width >= 120,
      bounds.height >= 120
    else { return nil }
    let owner = row[kCGWindowOwnerName as String] as? String ?? ""
    let title = row[kCGWindowName as String] as? String ?? ""
    let pid = row[kCGWindowOwnerPID as String] as? Int ?? 0
    let id = row[kCGWindowNumber as String] as? Int ?? 0
    if let filter = argument("--app"),
      !owner.localizedCaseInsensitiveContains(filter)
        && !title.localizedCaseInsensitiveContains(filter)
    {
      return nil
    }
    if let filter = argument("--pid"), Int(filter) != pid { return nil }
    if let filter = argument("--window-id"), Int(filter) != id { return nil }
    return [
      "window_id": id, "pid": pid, "owner_name": owner, "title": title, "bounds": rectJSON(bounds),
    ]
  }
}
func attribute(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
  var value: CFTypeRef?
  guard AXUIElementCopyAttributeValue(element, key as CFString, &value) == .success else {
    return nil
  }
  return value
}
func axFrame(_ element: AXUIElement) -> CGRect {
  guard let position = attribute(element, kAXPositionAttribute),
    let size = attribute(element, kAXSizeAttribute),
    CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID()
  else { return .zero }
  var point = CGPoint.zero
  var dimensions = CGSize.zero
  guard AXValueGetValue(position as! AXValue, .cgPoint, &point),
    AXValueGetValue(size as! AXValue, .cgSize, &dimensions)
  else { return .zero }
  return CGRect(origin: point, size: dimensions)
}
func axText(_ element: AXUIElement, _ key: String) -> String {
  guard let value = attribute(element, key) else { return "" }
  if let string = value as? String { return string }
  if let number = value as? NSNumber { return number.stringValue }
  return ""
}
func hierarchy(_ target: [String: Any]) -> [String: Any] {
  let bounds = jsonRect(target["bounds"])
  let simulator = (target["owner_name"] as? String) == "Simulator"
  let trusted = AXIsProcessTrusted()
  var rows: [[String: Any]] = []
  var viewports: [CGRect] = []
  if trusted, let pid = target["pid"] as? Int {
    let app = AXUIElementCreateApplication(pid_t(pid))
    AXUIElementSetMessagingTimeout(app, 0.25)
    let candidates = attribute(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
    // Match the CG-selected window by geometry. Never silently inspect the first AX window.
    let matches = candidates.filter {
      let f = axFrame($0)
      return abs(f.minX - bounds.minX) < 2 && abs(f.minY - bounds.minY) < 2
        && abs(f.width - bounds.width) < 2 && abs(f.height - bounds.height) < 2
    }
    if matches.count == 1 {
      var visited: [CFHashCode: [AXUIElement]] = [:]
      func walk(_ node: AXUIElement, _ depth: Int, _ path: String) {
        guard depth <= 28, rows.count < 1500 else { return }
        let identity = CFHash(node)
        guard !(visited[identity] ?? []).contains(where: { CFEqual($0, node) }) else { return }
        visited[identity, default: []].append(node)
        let role = axText(node, kAXRoleAttribute)
        let subrole = axText(node, kAXSubroleAttribute)
        let title = axText(node, kAXTitleAttribute)
        let label = axText(node, kAXDescriptionAttribute)
        let identifier = axText(node, kAXIdentifierAttribute)
        let frame = axFrame(node)
        let signature = (title + " " + label + " " + identifier + " " + subrole).lowercased()
        if simulator && (role == "AXGroup" || role == "AXImage")
          && ["device", "display", "screen", "canvas"].contains(where: { signature.contains($0) })
        {
          viewports.append(frame)
        }
        rows.append([
          "id": path, "role": role, "subrole": subrole, "title": title,
          "label": label,
          "value": role == "AXTextField" && subrole == "AXSecureTextField"
            ? "" : axText(node, kAXValueAttribute),
          "identifier": identifier,
          "enabled": (attribute(node, kAXEnabledAttribute) as? Bool) ?? true,
          "interactive": [
            "AXButton", "AXCheckBox", "AXRadioButton", "AXTextField", "AXTextArea", "AXPopUpButton",
            "AXSlider", "AXLink",
          ].contains(role),
          "frame": rectJSON(frame),
        ])
        let children = attribute(node, kAXChildrenAttribute) as? [AXUIElement] ?? []
        for (index, child) in children.enumerated() {
          if rows.count >= 1500 { break }
          walk(child, depth + 1, "\(path).\(index)")
        }
      }
      walk(matches[0], 0, "0")
    }
  }
  let content = contentRect(bounds, simulator: simulator, candidates: viewports)
  rows = rows.map { row in
    var copy = row
    let frame = jsonRect(row["frame"])
    copy["frame"] = rectJSON(frame.offsetBy(dx: -content.minX, dy: -content.minY))
    return copy
  }
  return [
    "trusted": trusted, "window_bounds": rectJSON(bounds), "content_bounds": rectJSON(content),
    "content_bounds_source": simulator
      ? (viewports.isEmpty ? "titlebar_estimate" : "accessibility") : "window",
    "elements": rows, "truncated": rows.count >= 1500,
  ]
}

class CanvasPanel: NSPanel {
  override var canBecomeKey: Bool { true }
  override var canBecomeMain: Bool { false }
}
class CanvasView: NSView {
  weak var hud: HUD?
  var hover: [String: Any]?
  var start: CGPoint?
  var selection: CGRect?
  override var isFlipped: Bool { true }
  override var acceptsFirstResponder: Bool { true }
  override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
  override func updateTrackingAreas() {
    for area in trackingAreas { removeTrackingArea(area) }
    addTrackingArea(
      NSTrackingArea(
        rect: bounds, options: [.mouseMoved, .activeAlways, .inVisibleRect], owner: self))
    super.updateTrackingAreas()
  }
  func hit(_ point: CGPoint) -> [String: Any]? {
    hud?.elements.filter {
      jsonRect($0["frame"]).contains(point) && jsonRect($0["frame"]).width > 0
    }
    .min {
      jsonRect($0["frame"]).width * jsonRect($0["frame"]).height < jsonRect($1["frame"]).width
        * jsonRect($1["frame"]).height
    }
  }
  override func mouseMoved(with event: NSEvent) {
    hover = hit(convert(event.locationInWindow, from: nil))
    needsDisplay = true
  }
  override func mouseDown(with event: NSEvent) {
    start = convert(event.locationInWindow, from: nil)
  }
  override func mouseDragged(with event: NSEvent) {
    guard hud?.mode == "marquee", let start else { return }
    let p = convert(event.locationInWindow, from: nil)
    selection = CGRect(
      x: min(start.x, p.x), y: min(start.y, p.y), width: abs(p.x - start.x),
      height: abs(p.y - start.y))
    needsDisplay = true
  }
  override func mouseUp(with event: NSEvent) {
    let p = convert(event.locationInWindow, from: nil)
    let element = hit(p) ?? [:]
    let r = selection ?? jsonRect(element["frame"])
    hud?.annotation(point: p, selection: r, element: element)
    start = nil
    selection = nil
    needsDisplay = true
  }
  override func draw(_ dirtyRect: NSRect) {
    guard hud?.mode != "interact" else { return }
    NSColor.systemMint.setStroke()
    if let selection {
      let path = NSBezierPath(rect: selection)
      path.lineWidth = 2
      path.stroke()
    }
    if let hover {
      let f = jsonRect(hover["frame"])
      let path = NSBezierPath(roundedRect: f, xRadius: 4, yRadius: 4)
      path.lineWidth = 2
      path.stroke()
      let label =
        (hover["component_name"] as? String) ?? (hover["label"] as? String)
        ?? (hover["role"] as? String) ?? "Element"
      (label as NSString).draw(
        at: CGPoint(x: max(0, f.minX), y: max(0, f.minY - 20)),
        withAttributes: [
          .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .medium),
          .foregroundColor: NSColor.white, .backgroundColor: NSColor.black,
        ])
    }
  }
}

class HUD: NSObject, NSApplicationDelegate, NSTextFieldDelegate {
  var target: [String: Any]
  var elements: [[String: Any]] = []
  var history: [[String: Any]] = []
  var threads: [[String: Any]] = []
  var threadPanel: CanvasPanel?
  var challenge: NSButton?
  var replyThread: String?
  var mode = "interact"
  let overlay = CanvasPanel(
    contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
    defer: false)
  let dock = CanvasPanel(
    contentRect: .zero, styleMask: [.borderless], backing: .buffered, defer: false)
  let viewport = CanvasView()
  var promptPanel: CanvasPanel?
  var drawer: CanvasPanel?
  let status = NSTextField(labelWithString: "Idle")
  var historyButton: NSButton!
  var modeButtons: [NSButton] = []
  var input: NSTextField?
  var model: NSPopUpButton?
  var harness: NSPopUpButton?
  var effort: NSPopUpButton?
  var selectedModel = "opus"
  var selectedHarness = "auto"
  var selectedEffort = "high"
  var effortChosen = false
  let modelKeys = ["opus", "sonnet", "neon", "carbon", "astra", "sol"]
  let harnessKeys = ["auto", "claude", "agy", "codex", "api"]
  let effortKeys = ["low", "medium", "high", "xhigh", "max"]
  var pending: [String: Any]?
  var timer: Timer?
  var monitor: Any?
  var closed = false
  var content: CGRect = .zero
  var lastBounds: CGRect = .zero
  var inputBuffer = Data()
  var inputSource: DispatchSourceRead?
  init(_ target: [String: Any]) {
    self.target = target
    super.init()
  }
  func panel(_ panel: NSPanel, glass: Bool) {
    panel.isOpaque = false
    panel.backgroundColor = .clear
    panel.hasShadow = glass
    panel.level = .floating
    panel.hidesOnDeactivate = false
    panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
    panel.isReleasedWhenClosed = false
    if glass {
      let effect = NSVisualEffectView()
      effect.material = .hudWindow
      effect.blendingMode = .behindWindow
      effect.state = .active
      effect.wantsLayer = true
      effect.layer?.cornerRadius = 14
      effect.layer?.masksToBounds = true
      panel.contentView = effect
      panel.appearance = NSAppearance(named: .darkAqua)
    }
  }
  func button(_ title: String, _ action: Selector) -> NSButton {
    let b = NSButton(title: title, target: self, action: action)
    b.bezelStyle = .rounded
    b.controlSize = .small
    return b
  }
  func applicationDidFinishLaunching(_ notification: Notification) {
    panel(overlay, glass: false)
    panel(dock, glass: true)
    overlay.ignoresMouseEvents = true
    overlay.acceptsMouseMovedEvents = true
    overlay.contentView = viewport
    viewport.hud = self
    let stack = NSStackView()
    stack.orientation = .horizontal
    stack.spacing = 5
    for title in ["Interact", "Annotate", "Marquee"] {
      let b = button(title, #selector(changeMode(_:)))
      modeButtons.append(b)
      stack.addArrangedSubview(b)
    }
    modeButtons[0].state = .on
    stack.addArrangedSubview(button("Ask Screen ⌘K", #selector(askScreen)))
    historyButton = button("Changes (0)", #selector(toggleHistory))
    stack.addArrangedSubview(historyButton)
    stack.addArrangedSubview(button("Threads", #selector(toggleThreads)))
    status.font = .systemFont(ofSize: 11, weight: .medium)
    stack.addArrangedSubview(status)
    stack.addArrangedSubview(button("×", #selector(closeHUD)))
    dock.contentView?.addSubview(stack)
    stack.translatesAutoresizingMaskIntoConstraints = false
    NSLayoutConstraint.activate([
      stack.leadingAnchor.constraint(equalTo: dock.contentView!.leadingAnchor, constant: 10),
      stack.trailingAnchor.constraint(equalTo: dock.contentView!.trailingAnchor, constant: -10),
      stack.centerYAnchor.constraint(equalTo: dock.contentView!.centerYAnchor),
    ])
    refreshGeometry(force: true)
    overlay.orderFrontRegardless()
    dock.orderFrontRegardless()
    monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
      if event.modifierFlags.contains(.command) && event.charactersIgnoringModifiers == "k" {
        self?.askScreen()
        return nil
      }
      if event.keyCode == 53 {
        self?.cancelPrompt()
        return nil
      }
      return event
    }
    // Main-queue descriptor reads avoid blocking readLine and Swift concurrency captures.
    let source = DispatchSource.makeReadSource(fileDescriptor: STDIN_FILENO, queue: .main)
    source.setEventHandler { [weak self] in self?.readCommands() }
    source.resume()
    inputSource = source
    timer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
      self?.refreshGeometry(force: false)
    }
    emit(["kind": "ready", "target": target])
    emit(["kind": "request_elements"])
  }
  func readCommands() {
    var bytes = [UInt8](repeating: 0, count: 65536)
    let count = read(STDIN_FILENO, &bytes, bytes.count)
    if count <= 0 {
      closeHUD()
      return
    }
    inputBuffer.append(contentsOf: bytes.prefix(count))
    if inputBuffer.count > 16 * 1024 * 1024 {
      status.stringValue = "Error: command too large"
      closeHUD()
      return
    }
    while let newline = inputBuffer.firstIndex(of: 10) {
      let line = String(data: inputBuffer[..<newline], encoding: .utf8) ?? ""
      inputBuffer.removeSubrange(...newline)
      do { apply(try decode(line)) } catch { status.stringValue = "Error: invalid command" }
    }
  }
  func apply(_ command: [String: Any]) {
    switch command["type"] as? String {
    case "elements":
      elements = command["items"] as? [[String: Any]] ?? []
      viewport.needsDisplay = true
    case "status":
      let labels = ["idle": "Idle", "editing": "Editing…", "saved": "Saved ✓", "error": "Error"]
      status.stringValue = labels[command["state"] as? String ?? ""] ?? "Error"
      status.toolTip = command["message"] as? String
    case "history":
      history = command["entries"] as? [[String: Any]] ?? []
      historyButton.title = "Changes (\(history.count))"
      if drawer != nil {
        drawer?.close()
        drawer = nil
        toggleHistory()
      }
    case "threads":
      threads = command["items"] as? [[String: Any]] ?? []
      if !threads.contains(where: { $0["thread_id"] as? String == replyThread }) {
        replyThread = nil
      }
      if threadPanel != nil {
        threadPanel?.close()
        threadPanel = nil
        toggleThreads()
      }
    case "model_controls":
      selectedModel = command["model"] as? String ?? selectedModel
      selectedHarness = command["harness"] as? String ?? selectedHarness
      selectedEffort = command["effort"] as? String ?? selectedEffort
      effortChosen = command["effort_explicit"] as? Bool ?? false
    case "quit": closeHUD()
    default: break
    }
  }
  func cocoa(_ r: CGRect) -> CGRect {
    let top = NSScreen.screens.first?.frame.maxY ?? 0
    return CGRect(x: r.minX, y: top - r.maxY, width: r.width, height: r.height)
  }
  func refreshGeometry(force: Bool) {
    guard
      let current = windows().first(where: {
        ($0["window_id"] as? Int) == (target["window_id"] as? Int)
      })
    else {
      closeHUD()
      return
    }
    target = current
    let bounds = jsonRect(current["bounds"])
    if force || bounds != lastBounds {
      if force || bounds.size != lastBounds.size {
        let tree = hierarchy(current)
        content = jsonRect(tree["content_bounds"])
      } else {
        content = content.offsetBy(
          dx: bounds.minX - lastBounds.minX, dy: bounds.minY - lastBounds.minY)
      }
      lastBounds = bounds
      overlay.setFrame(cocoa(content), display: true)
      viewport.frame = CGRect(origin: .zero, size: content.size)
      dock.setFrame(
        cocoa(CGRect(x: bounds.midX - 310, y: bounds.maxY + 8, width: 620, height: 44)),
        display: true)
      positionAuxiliary()
      emit(["kind": "request_elements"])
    }
  }
  func positionAuxiliary() {
    let f = dock.frame
    if let promptPanel {
      promptPanel.setFrameOrigin(CGPoint(x: f.midX - promptPanel.frame.width / 2, y: f.maxY + 8))
    }
    drawer?.setFrameOrigin(CGPoint(x: overlay.frame.maxX + 8, y: max(0, overlay.frame.maxY - 320)))
  }
  @objc func changeMode(_ sender: NSButton) {
    mode = sender.title.lowercased()
    overlay.ignoresMouseEvents = mode == "interact"
    for b in modeButtons { b.state = b === sender ? .on : .off }
    viewport.hover = nil
    viewport.selection = nil
    viewport.needsDisplay = true
    cancelPrompt()
    // Giving focus back is essential: clicking the dock must not consume typing.
    if mode == "interact", let pid = target["pid"] as? Int {
      NSRunningApplication(processIdentifier: pid_t(pid))?.activate(options: [])
    }
    emit(["kind": "request_elements"])
  }
  func annotation(point: CGPoint, selection: CGRect, element: [String: Any]) {
    pending = [
      "kind": "annotation", "capture_mode": mode == "marquee" ? "marquee" : "click",
      "point": ["x": point.x, "y": point.y], "rect": rectJSON(selection), "element": element,
    ]
    openPrompt(page: false)
  }
  @objc func askScreen() {
    pending = nil
    openPrompt(page: true)
  }
  func openPrompt(page: Bool) {
    promptPanel?.close()
    let p = CanvasPanel(
      contentRect: CGRect(x: 0, y: 0, width: 620, height: 140), styleMask: [.borderless],
      backing: .buffered, defer: false)
    panel(p, glass: true)
    promptPanel = p
    let field = NSTextField(frame: CGRect(x: 14, y: 90, width: 592, height: 30))
    field.placeholderString =
      page ? "What should change on this screen?" : "Describe this precise change…"
    field.delegate = self
    field.target = self
    field.action = #selector(submitPrompt)
    p.contentView?.addSubview(field)
    input = field
    func control(_ title: String, _ labels: [String], _ keys: [String], _ value: String, _ x: CGFloat) -> NSPopUpButton {
      let label = NSTextField(labelWithString: title)
      label.frame = CGRect(x: x, y: 68, width: 180, height: 16)
      p.contentView?.addSubview(label)
      let picker = NSPopUpButton(frame: CGRect(x: x, y: 38, width: 185, height: 26))
      picker.addItems(withTitles: labels)
      picker.selectItem(at: keys.firstIndex(of: value) ?? 0)
      picker.setAccessibilityLabel(title)
      p.contentView?.addSubview(picker)
      return picker
    }
    harness = control("Harness", ["Auto", "Claude", "Agy", "Codex", "API"], harnessKeys, selectedHarness, 14)
    model = control("Model", ["Opus 5.5", "Sonnet 5.5", "Neon", "Carbon", "Astra", "Sol"], modelKeys, selectedModel, 214)
    effort = control("Effort", ["Low", "Med", "High", "XHigh", "Max"], effortKeys, selectedEffort, 414)
    model?.target = self
    model?.action = #selector(modelChanged)
    effort?.target = self
    effort?.action = #selector(effortChanged)
    let ask = NSButton(checkboxWithTitle: "Challenge / Ask", target: nil, action: nil)
    ask.frame = CGRect(x: 14, y: 10, width: 135, height: 26)
    ask.state = replyThread == nil ? .off : .on
    p.contentView?.addSubview(ask)
    challenge = ask
    let submit = button("Send ↵", #selector(submitPrompt))
    submit.frame = CGRect(x: 514, y: 10, width: 90, height: 26)
    p.contentView?.addSubview(submit)
    positionAuxiliary()
    p.makeKeyAndOrderFront(nil)
    NSApp.activate(ignoringOtherApps: true)
    p.makeFirstResponder(field)
  }
  @objc func modelChanged() {
    if !effortChosen {
      effort?.selectItem(at: model?.indexOfSelectedItem == 1 ? 1 : 2)
    }
  }
  @objc func effortChanged() { effortChosen = true }
  @objc func submitPrompt() {
    let text = input?.stringValue.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    guard !text.isEmpty else { return }
    selectedModel = modelKeys[model?.indexOfSelectedItem ?? 0]
    selectedHarness = harnessKeys[harness?.indexOfSelectedItem ?? 0]
    selectedEffort = effortKeys[effort?.indexOfSelectedItem ?? 2]
    var event = pending ?? ["kind": "page_prompt"]
    event["model"] = selectedModel
    event["harness"] = selectedHarness
    event["effort"] = selectedEffort
    if challenge?.state == .on {
      event["kind"] = "ask"
      event["prompt"] = text
      event["threadId"] = replyThread
    } else if pending != nil {
      event["note"] = text
    } else {
      event["prompt"] = text
    }
    emit(event)
    replyThread = nil
    cancelPrompt()
  }
  func cancelPrompt() {
    let wasOpen = promptPanel != nil
    promptPanel?.close()
    promptPanel = nil
    input = nil
    model = nil
    harness = nil
    effort = nil
    pending = nil
    if wasOpen && mode == "interact", let pid = target["pid"] as? Int {
      NSRunningApplication(processIdentifier: pid_t(pid))?.activate(options: [])
    }
  }
  @objc func toggleHistory() {
    if let drawer {
      drawer.close()
      self.drawer = nil
      return
    }
    let p = CanvasPanel(
      contentRect: CGRect(x: 0, y: 0, width: 300, height: 390), styleMask: [.borderless],
      backing: .buffered, defer: false)
    panel(p, glass: true)
    drawer = p
    for (index, action) in [GlassLifecycle.revertAll, .startOver, .lockBaseline].enumerated() {
      let control = button(action.title, #selector(sessionAction(_:)))
      control.identifier = NSUserInterfaceItemIdentifier(action.rawValue)
      control.frame = CGRect(x: 8, y: 360 - index * 24, width: 284, height: 24)
      p.contentView?.addSubview(control)
    }
    let scroll = NSScrollView(frame: CGRect(x: 8, y: 8, width: 284, height: 304))
    scroll.hasVerticalScroller = true
    scroll.drawsBackground = false
    let body = NSView(
      frame: CGRect(x: 0, y: 0, width: 266, height: max(304, CGFloat(history.count) * 58)))
    for (index, entry) in history.enumerated() {
      let y = body.frame.height - CGFloat(index + 1) * 58
      let title = NSTextField(wrappingLabelWithString: entry["summary"] as? String ?? "Change")
      title.frame = CGRect(x: 6, y: y + 18, width: 218, height: 38)
      title.font = .systemFont(ofSize: 12)
      title.toolTip =
        ((entry["files"] as? [String]) ?? []).joined(separator: "\n") + "\n"
        + (entry["timestamp"] as? String ?? "")
      body.addSubview(title)
      let undo = button("×", #selector(undoEntry(_:)))
      undo.identifier = NSUserInterfaceItemIdentifier(entry["tx_id"] as? String ?? "")
      undo.frame = CGRect(x: 232, y: y + 20, width: 28, height: 28)
      body.addSubview(undo)
    }
    if history.isEmpty {
      let empty = NSTextField(labelWithString: "No changes yet")
      empty.frame = CGRect(x: 12, y: 264, width: 220, height: 24)
      body.addSubview(empty)
    }
    scroll.documentView = body
    p.contentView?.addSubview(scroll)
    positionAuxiliary()
    p.orderFrontRegardless()
  }
  @objc func toggleThreads() {
    if let threadPanel {
      threadPanel.close()
      self.threadPanel = nil
      return
    }
    let p = CanvasPanel(
      contentRect: CGRect(x: dock.frame.minX, y: dock.frame.maxY + 8, width: 400, height: 440),
      styleMask: [.borderless], backing: .buffered, defer: false)
    panel(p, glass: true)
    threadPanel = p
    let scroll = NSScrollView(frame: CGRect(x: 8, y: 8, width: 384, height: 424))
    scroll.hasVerticalScroller = true
    let stack = NSStackView()
    stack.orientation = .vertical
    stack.alignment = .leading
    stack.spacing = 12
    let clear = button("Clear Threads", #selector(sessionAction(_:)))
    clear.identifier = NSUserInterfaceItemIdentifier(GlassLifecycle.clearThreads.rawValue)
    stack.addArrangedSubview(clear)
    for thread in threads {
      for turn in thread["turns"] as? [[String: Any]] ?? [] {
        let text =
          (turn["question"] as? String ?? "") + "\n" + (turn["answer"] as? String ?? "")
          + "\n" + ((turn["citations"] as? [String]) ?? []).joined(separator: " · ")
        let label = NSTextField(wrappingLabelWithString: text)
        label.widthAnchor.constraint(equalToConstant: 350).isActive = true
        stack.addArrangedSubview(label)
      }
      let reply = button("Reply", #selector(replyToThread(_:)))
      reply.identifier = NSUserInterfaceItemIdentifier(thread["thread_id"] as? String ?? "")
      stack.addArrangedSubview(reply)
      let apply = button("Apply as Edit", #selector(applyThread(_:)))
      apply.identifier = reply.identifier
      stack.addArrangedSubview(apply)
      let dismiss = button("×", #selector(dismissThread(_:)))
      dismiss.toolTip = "Dismiss thread"
      dismiss.setAccessibilityLabel("Dismiss thread")
      dismiss.identifier = reply.identifier
      stack.addArrangedSubview(dismiss)
    }
    if threads.isEmpty {
      stack.addArrangedSubview(NSTextField(labelWithString: "No discussions yet"))
    }
    stack.frame = CGRect(x: 0, y: 0, width: 364, height: max(424, stack.fittingSize.height))
    scroll.documentView = stack
    p.contentView?.addSubview(scroll)
    p.orderFrontRegardless()
  }
  @objc func replyToThread(_ sender: NSButton) {
    replyThread = sender.identifier?.rawValue
    pending = nil
    openPrompt(page: true)
  }
  @objc func applyThread(_ sender: NSButton) {
    emit(["kind": "apply_thread", "threadId": sender.identifier?.rawValue ?? "",
      "model": selectedModel, "harness": selectedHarness, "effort": selectedEffort])
  }
  @objc func sessionAction(_ sender: NSButton) {
    guard let action = GlassLifecycle(rawValue: sender.identifier?.rawValue ?? "") else { return }
    emit(action.event())
  }
  @objc func dismissThread(_ sender: NSButton) {
    guard let id = sender.identifier?.rawValue, !id.isEmpty else { return }
    emit(GlassLifecycle.deleteThread.event(threadID: id))
  }
  @objc func undoEntry(_ sender: NSButton) {
    guard let id = sender.identifier?.rawValue, !id.isEmpty else { return }
    emit(["kind": "undo_entry", "tx_id": id])
  }
  @objc func closeHUD() {
    guard !closed else { return }
    closed = true
    threadPanel?.close()
    timer?.invalidate()
    inputSource?.cancel()
    if let monitor { NSEvent.removeMonitor(monitor) }
    emit(["kind": "closed"])
    NSApp.terminate(nil)
  }
}

enum GlassLifecycle: String, CaseIterable {
  case deleteThread = "delete_thread"
  case clearThreads = "clear_threads"
  case revertAll = "revert_all"
  case startOver = "start_over"
  case lockBaseline = "lock_baseline"

  var title: String {
    switch self {
    case .deleteThread: return "Dismiss thread"
    case .clearThreads: return "Clear Threads"
    case .revertAll: return "Revert All"
    case .startOver: return "Revert & Start Over"
    case .lockBaseline: return "Lock Baseline"
    }
  }
  func event(threadID: String? = nil) -> [String: Any] {
    var result: [String: Any] = ["kind": rawValue]
    if let threadID { result["threadId"] = threadID }
    return result
  }
}

func selfTest() throws {
  func check(_ ok: Bool, _ message: String) throws {
    if !ok {
      throw NSError(domain: "self-test", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
    }
  }
  let window = CGRect(x: 100, y: 50, width: 400, height: 800)
  let viewport = CGRect(x: 110, y: 90, width: 380, height: 740)
  try check(contentRect(window, simulator: true, candidates: [viewport]) == viewport, "AX viewport")
  try check(contentRect(window, simulator: true, candidates: []).minY == 88, "titlebar offset")
  try check(contentRect(window, simulator: false, candidates: []) == window, "desktop bounds")
  try check(
    box(CGRect(x: 20, y: 10, width: 40, height: 20), CGRect(x: 0, y: 0, width: 100, height: 100))
      == [100, 200, 300, 600], "box order")
  try check(
    box(
      CGRect(x: -10, y: -10, width: 200, height: 200), CGRect(x: 0, y: 0, width: 100, height: 100))
      == [0, 0, 1000, 1000], "box clamp")
  let commands: [[String: Any]] = [
    ["type": "model_controls", "model": "astra", "harness": "codex", "effort": "xhigh"],
    ["type": "elements", "items": [["frame": rectJSON(viewport)]]],
    ["type": "status", "state": "editing"],
    ["type": "history", "entries": [["tx_id": "tx-1", "summary": "Changed spacing"]]],
    ["type": "quit"],
  ]
  for command in commands {
    let encoded = try JSONSerialization.data(withJSONObject: command)
    let decoded = try decode(String(data: encoded, encoding: .utf8)!)
    try check(decoded["type"] as? String == command["type"] as? String, "command decoding")
  }
  for bad in [
    "{\"type\":\"elements\"}", "{\"type\":\"status\",\"state\":\"unknown\"}",
    "{\"type\":\"history\",\"entries\":[{}]}",
  ] {
    var rejected = false
    do { _ = try decode(bad) } catch { rejected = true }
    try check(rejected, "malformed payload rejected")
  }
  var rejected = false
  do { _ = try decode("{\"type\":\"unknown\"}") } catch { rejected = true }
  try check(rejected, "invalid command rejected")
  for action in GlassLifecycle.allCases {
    let event = action.event(threadID: action == .deleteThread ? "thread-1" : nil)
    let encoded = try JSONSerialization.data(withJSONObject: event)
    let decoded = try JSONSerialization.jsonObject(with: encoded) as! [String: Any]
    try check(decoded["kind"] as? String == action.rawValue, "lifecycle event kind")
    try check((decoded["threadId"] as? String == "thread-1") == (action == .deleteThread), "thread identity")
  }
  let event: [String: Any] = [
    "kind": "annotation", "note": "line\nquote\"", "rect": rectJSON(viewport),
  ]
  let data = try JSONSerialization.data(withJSONObject: event)
  let decoded = try JSONSerialization.jsonObject(with: data) as! [String: Any]
  try check(decoded["note"] as? String == "line\nquote\"", "event encoding")
  emit(["ok": true])
}
do {
  if arguments.contains("--self-test") {
    try selfTest()
  } else if arguments.contains("--list-windows") {
    emit(windows())
  } else if arguments.contains("--dump-ax") || arguments.contains("--hud") {
    guard argument("--pid") != nil || argument("--app") != nil || argument("--window-id") != nil
    else {
      throw NSError(
        domain: "canvas-glass", code: 1,
        userInfo: [NSLocalizedDescriptionKey: "Target selector required"])
    }
    let matches = windows()
    guard matches.count == 1 else {
      throw NSError(
        domain: "canvas-glass", code: 1,
        userInfo: [NSLocalizedDescriptionKey: "Target must identify exactly one visible window"])
    }
    if arguments.contains("--dump-ax") {
      emit(hierarchy(matches[0]))
    } else {
      let app = NSApplication.shared
      app.setActivationPolicy(.accessory)
      let hud = HUD(matches[0])
      app.delegate = hud
      withExtendedLifetime(hud) { app.run() }
    }
  } else {
    throw NSError(
      domain: "canvas-glass", code: 1,
      userInfo: [NSLocalizedDescriptionKey: "Use --self-test, --list-windows, --dump-ax or --hud"])
  }
} catch {
  FileHandle.standardError.write(Data((error.localizedDescription + "\n").utf8))
  exit(1)
}
