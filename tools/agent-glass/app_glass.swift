// Native canvas runtime. JSON geometry uses top-left screen/content coordinates.
import AppKit
import ApplicationServices
import CoreGraphics
import Foundation
import ImageIO
import QuartzCore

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
func isSimulatorHost(_ ownerName: String) -> Bool {
  ["simulator", "device hub", "devicehub"].contains(ownerName.lowercased())
}
func isOSContentGroup(_ role: String, _ subrole: String, frame: CGRect, bounds: CGRect) -> Bool {
  role == "AXGroup" && subrole.lowercased().hasSuffix("oscontentgroup")
    && frame.width >= 100 && frame.height >= 100 && bounds.contains(frame)
}
func contentRect(_ window: CGRect, simulator: Bool, candidates: [CGRect]) -> CGRect {
  let valid = candidates.filter {
    $0.width >= 100 && $0.height >= 100 && window.contains($0)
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
func contentHierarchy(
  _ bounds: CGRect, simulator: Bool, rows: [[String: Any]], viewports: [CGRect],
  osContentGroups: [(path: String, frame: CGRect)]
) -> (frame: CGRect, elements: [[String: Any]], measured: Bool) {
  // Titlebar heuristics apply only to unnamed legacy viewports. An explicit OS
  // content group remains authoritative even when it touches a window edge.
  let candidates =
    osContentGroups.isEmpty
    ? viewports.filter { $0.height < bounds.height && $0.minY > bounds.minY }
    : osContentGroups.map(\.frame)
  let content = contentRect(bounds, simulator: simulator, candidates: candidates)
  let contentPath = osContentGroups.first(where: { $0.frame == content })?.path
  let elements = rows.filter { row in
    guard let path = contentPath else { return true }
    let id = row["id"] as? String ?? ""
    return id == path || id.hasPrefix(path + ".")
  }
  return (content, elements, simulator && candidates.contains(content))
}
func decode(_ line: String) throws -> [String: Any] {
  guard let data = line.data(using: .utf8),
    let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
    let type = object["type"] as? String,
    [
      "elements", "status", "blade_state", "progress", "tracking", "retarget", "host_selection",
      "quit",
    ].contains(type)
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
  case "tracking":
    guard let paused = object["paused"] as? NSNumber,
      CFGetTypeID(paused) == CFBooleanGetTypeID()
    else { throw invalid() }
  case "retarget":
    guard let target = object["target"] as? [String: Any],
      ["window_id", "pid"].allSatisfy({ key in
        guard let number = target[key] as? NSNumber else { return false }
        return CFGetTypeID(number) != CFBooleanGetTypeID() && target[key] is Int
      }), target["owner_name"] is String, target["title"] is String,
      let bounds = target["bounds"] as? [String: NSNumber],
      ["x", "y", "width", "height"].allSatisfy({ key in
        guard let number = bounds[key] else { return false }
        return CFGetTypeID(number) != CFBooleanGetTypeID()
          && number.doubleValue.isFinite
          && (!["width", "height"].contains(key) || number.doubleValue >= 0)
      })
    else { throw invalid() }
  case "host_selection":
    for (key, valid) in [
      ("label", object["label"] is String),
      ("locator", object["locator"] is [String: Any]),
    ] {
      guard object[key] == nil || object[key] is NSNull || valid else { throw invalid() }
    }
    guard object["target_hint"] == nil || object["target_hint"] is String else { throw invalid() }
  case "status":
    guard let state = object["state"] as? String,
      ["idle", "editing", "saved", "error"].contains(state)
    else { throw invalid() }
  case "progress":
    guard TurnProgress(object) != nil else { throw invalid() }
  case "blade_state":
    guard BladeState(object) != nil else { throw invalid() }
  default: break
  }
  return object
}
let arguments = Array(CommandLine.arguments.dropFirst())
func argument(_ key: String) -> String? {
  guard let index = arguments.firstIndex(of: key), index + 1 < arguments.count else { return nil }
  return arguments[index + 1]
}
func cocoa(_ r: CGRect) -> CGRect {
  let top = NSScreen.screens.first?.frame.maxY ?? 0
  return CGRect(x: r.minX, y: top - r.maxY, width: r.width, height: r.height)
}
func windows(matchingArguments: Bool = true) -> [[String: Any]] {
  let rows =
    CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
    as? [[String: Any]] ?? []
  let screens = NSScreen.screens.map { cocoa($0.visibleFrame) }
  var axWindowsByPID: [Int: [AXUIElement]] = [:]
  return rows.compactMap { row in
    guard (row[kCGWindowLayer as String] as? Int) == 0,
      let raw = row[kCGWindowBounds as String] as? [String: Any],
      let bounds = CGRect(dictionaryRepresentation: raw as CFDictionary), bounds.width >= 120,
      bounds.height >= 120
    else { return nil }
    let owner = row[kCGWindowOwnerName as String] as? String ?? ""
    var title = row[kCGWindowName as String] as? String ?? ""
    let pid = row[kCGWindowOwnerPID as String] as? Int ?? 0
    let id = row[kCGWindowNumber as String] as? Int ?? 0
    if title.isEmpty && isSimulatorHost(owner) && AXIsProcessTrusted() {
      if axWindowsByPID[pid] == nil {
        let app = AXUIElementCreateApplication(pid_t(pid))
        AXUIElementSetMessagingTimeout(app, 0.15)
        axWindowsByPID[pid] = attribute(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
      }
      let matches = axWindowsByPID[pid, default: []].filter {
        let frame = axFrame($0)
        return abs(frame.minX - bounds.minX) < 2 && abs(frame.minY - bounds.minY) < 2
          && abs(frame.width - bounds.width) < 2 && abs(frame.height - bounds.height) < 2
      }
      if matches.count == 1 { title = axText(matches[0], kAXTitleAttribute) }
    }
    if matchingArguments, let filter = argument("--app"),
      !owner.localizedCaseInsensitiveContains(filter)
        && !title.localizedCaseInsensitiveContains(filter)
    {
      return nil
    }
    if matchingArguments, let filter = argument("--pid"), Int(filter) != pid { return nil }
    if matchingArguments, let filter = argument("--window-id"), Int(filter) != id { return nil }
    return [
      "window_id": id, "pid": pid, "owner_name": owner, "title": title, "bounds": rectJSON(bounds),
      "screen_bounds": rectJSON(hostScreen(bounds, screens)),
    ]
  }
}

/// The all-Spaces table establishes existence, never compositing order.
func allLayerZeroWindowIDs() -> Set<Int> {
  let rows =
    CGWindowListCopyWindowInfo([.excludeDesktopElements], kCGNullWindowID)
    as? [[String: Any]] ?? []
  return Set(
    rows.compactMap { row in
      guard (row[kCGWindowLayer as String] as? Int) == 0,
        let raw = row[kCGWindowBounds as String] as? [String: Any],
        let bounds = CGRect(dictionaryRepresentation: raw as CFDictionary), bounds.width >= 120,
        bounds.height >= 120
      else { return nil }
      return row[kCGWindowNumber as String] as? Int
    })
}

enum HostApplicationState { case running, hidden, terminated }
enum HostAdherence: String {
  case visible, parked, closed

  /// WindowServer supplies front-to-back order. Only foreign windows before the host occlude it.
  static func occluded(
    _ target: [String: Any], in stack: [[String: Any]], blade: CGRect,
    ownPID: Int
  ) -> Bool {
    guard
      let index = stack.firstIndex(where: {
        ($0["window_id"] as? Int) == (target["window_id"] as? Int)
      })
    else { return false }
    let bounds = jsonRect(target["bounds"])
    return stack[..<index].contains { window in
      guard let pid = window["pid"] as? Int, pid != target["pid"] as? Int, pid != ownPID
      else { return false }
      let foreign = jsonRect(window["bounds"])
      let overlap = foreign.intersection(bounds)
      return foreign.intersects(blade)
        || (bounds.width * bounds.height > 0
          && overlap.width * overlap.height >= bounds.width * bounds.height * 0.5)
    }
  }

  static func resolve(
    onscreenTarget: [String: Any]?, isAliveOffscreen: Bool, application: HostApplicationState,
    onscreenStack: [[String: Any]], blade: CGRect, ownPID: Int, interacting: Bool,
    hostIsFrontmost: Bool = false
  ) -> HostAdherence {
    guard application != .terminated else { return .closed }
    guard let onscreenTarget else { return isAliveOffscreen ? .parked : .closed }
    guard application != .hidden else { return .parked }
    if interacting || hostIsFrontmost { return .visible }
    return occluded(onscreenTarget, in: onscreenStack, blade: blade, ownPID: ownPID)
      ? .parked : .visible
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
  let simulator = isSimulatorHost(target["owner_name"] as? String ?? "")
  let trusted = AXIsProcessTrusted()
  var rows: [[String: Any]] = []
  var viewports: [CGRect] = []
  var osContentGroups: [(path: String, frame: CGRect)] = []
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
        if simulator && isOSContentGroup(role, subrole, frame: frame, bounds: bounds) {
          osContentGroups.append((path, frame))
        }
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
  let truncated = rows.count >= 1500
  let scoped = contentHierarchy(
    bounds, simulator: simulator, rows: rows, viewports: viewports, osContentGroups: osContentGroups
  )
  let content = scoped.frame
  rows = scoped.elements.map { row in
    var copy = row
    let frame = jsonRect(row["frame"])
    copy["frame"] = rectJSON(frame.offsetBy(dx: -content.minX, dy: -content.minY))
    return copy
  }
  return [
    "trusted": trusted, "window_bounds": rectJSON(bounds), "content_bounds": rectJSON(content),
    "content_bounds_source": simulator
      ? (scoped.measured ? "accessibility" : "titlebar_estimate") : "window",
    "elements": rows, "truncated": truncated,
  ]
}

// MARK: - Blade model: pure functions, so --self-test covers them without a window.

enum Blade {
  static let width: CGFloat = 320
  static let gap: CGFloat = 8
  static let minHeight: CGFloat = 460
  static let handleWidth: CGFloat = 24
  static let inset: CGFloat = 12
  static let dragThreshold: CGFloat = 6
  static let mastheadHeight: CGFloat = 46
  static let navHeight: CGFloat = 36
  static let targetHint = "Whole view · Hold ⌥ to click or ⌥-drag an area"
  static let placeholder = "Ask a question or describe a live edit…"
  static let quickStart = [
    (
      "Target",
      "Hold ⌥ (or toggle ⊕) to click any element or ⌥-drag an area (leave empty for the whole view)."
    ),
    ("Ask", "Inspect layout, audit UX, or question copy in context."),
    (
      "Edit live",
      "Rewrite copy, restyle tokens, or restructure layout live in source code. Undo any edit in History."
    ),
  ]
}
/// The visible display area holding most of the target. All rects are top-left based.
func hostScreen(_ target: CGRect, _ screens: [CGRect]) -> CGRect {
  func overlap(_ screen: CGRect) -> CGFloat {
    let r = screen.intersection(target)
    return r.isNull ? 0 : r.width * r.height
  }
  return screens.max { overlap($0) < overlap($1) } ?? target
}
/// Docks outside the right bezel, or outside the left one when the right has no room.
/// The collapsed handle keeps the side the full blade would take, so it never jumps.
func bladeFrame(target: CGRect, screen: CGRect, collapsed: Bool) -> CGRect {
  let reach = Blade.width + Blade.gap
  let height = min(max(target.height, Blade.minHeight), screen.height)
  let y = max(screen.minY, min(target.minY, screen.maxY - height))
  let width = collapsed ? Blade.handleWidth : Blade.width
  let x =
    target.maxX + reach > screen.maxX
    ? max(screen.minX, target.minX - Blade.gap - width) : target.maxX + Blade.gap
  return CGRect(x: x, y: y, width: width, height: height)
}

struct ModelControls: Equatable {
  static let models = [
    ("neon", "Neon"), ("carbon", "Carbon"), ("opus", "Opus 5.5"),
    ("sonnet", "Sonnet 5.5"), ("astra", "Astra"), ("sol", "Sol"),
  ]
  static let efforts = [
    ("auto", "Auto"), ("low", "Low"), ("medium", "Medium"), ("high", "High"), ("xhigh", "XHigh"),
    ("max", "Max"),
  ]
  static let routes = [
    ("auto", "Auto"), ("claude", "Claude"), ("agy", "Agy"), ("codex", "Codex"), ("api", "API"),
  ]
  var model = "neon"
  var harness = "auto"
  var effort = "auto"
  var effortExplicit = false

  init() {}
  init?(_ value: Any?) {
    guard let d = value as? [String: Any],
      let model = d["model"] as? String, Self.models.contains(where: { $0.0 == model }),
      let harness = d["harness"] as? String, Self.routes.contains(where: { $0.0 == harness }),
      let effort = d["effort"] as? String, Self.efforts.contains(where: { $0.0 == effort })
    else { return nil }
    self.model = model
    self.harness = harness
    self.effort = effort
    effortExplicit = d["effort_explicit"] as? Bool ?? false
  }
  var pillTitle: String {
    (Self.models.first { $0.0 == model }?.1 ?? model) + " ⌄"
  }
  /// An effort the user never chose is null, so the router adapts it per request.
  var fields: [String: Any] {
    ["model": model, "harness": harness, "effort": effortExplicit ? effort : NSNull()]
  }
  /// `key` is "model:sonnet", "effort:max" or "route:codex".
  func choosing(_ key: String) -> ModelControls {
    let parts = key.split(separator: ":").map(String.init)
    guard parts.count == 2 else { return self }
    var next = self
    switch parts[0] {
    case "model": next.model = parts[1]
    case "effort":
      next.effort = parts[1]
      next.effortExplicit = true
    case "route": next.harness = parts[1]
    default: break
    }
    return next
  }
  func menu(target: AnyObject?, action: Selector?) -> NSMenu {
    func fill(_ menu: NSMenu, _ group: String, _ rows: [(String, String)], _ current: String) {
      for (key, title) in rows {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = target
        item.representedObject = group + ":" + key
        item.state = key == current ? .on : .off
        menu.addItem(item)
      }
    }
    let menu = NSMenu()
    fill(menu, "model", Self.models, model)
    menu.addItem(.separator())
    for (title, group, rows, current) in [
      ("Effort", "effort", Self.efforts, effort), ("Route", "route", Self.routes, harness),
    ] {
      let parent = NSMenuItem(title: title, action: nil, keyEquivalent: "")
      let submenu = NSMenu(title: title)
      fill(submenu, group, rows, current)
      parent.submenu = submenu
      menu.addItem(parent)
    }
    return menu
  }
}

struct Selection {
  var element: [String: Any]
  var rect: CGRect
  var isRegion: Bool
  var label: String {
    if isRegion { return "Region \(Int(rect.width))×\(Int(rect.height))" }
    for key in ["component_name", "label", "title", "identifier", "role"] {
      if let text = element[key] as? String, !text.isEmpty { return text }
    }
    return "Element"
  }
  var fields: [String: Any] {
    [
      "capture_mode": isRegion ? "marquee" : "click", "element": element, "rect": rectJSON(rect),
      "selectionLabel": label,
    ]
  }
}

/// Every event the blade writes to the coordinator.
enum BladeEvent {
  static func interact(
    _ prompt: String, controls: ModelControls, selection: Selection?, thread: String?,
    hostLocator: [String: Any]? = nil, hostLabel: String? = nil
  ) -> [String: Any] {
    var event = controls.fields
    event.merge(selection?.fields ?? [:]) { $1 }
    if selection == nil, let hostLocator {
      event["host_selection"] = hostLocator
      event["selectionLabel"] = hostLabel ?? ""
    }
    event["kind"] = "interact"
    event["prompt"] = prompt
    if let thread { event["threadId"] = thread }
    return event
  }
  static func applyThread(_ id: String, controls: ModelControls) -> [String: Any] {
    controls.fields.merging(["kind": "apply_thread", "threadId": id]) { $1 }
  }
  static func modelControls(_ controls: ModelControls) -> [String: Any] {
    controls.fields.merging(["kind": "model_controls"]) { $1 }
  }
  static func deleteThread(_ id: String) -> [String: Any] {
    ["kind": "delete_thread", "threadId": id]
  }
  static func undo(_ id: String) -> [String: Any] { ["kind": "undo_entry", "tx_id": id] }
  static func revert(_ id: String) -> [String: Any] { ["kind": "revert_to", "target_id": id] }
  static func navigateCitation(_ citation: String) -> [String: Any] {
    ["kind": "navigate_citation", "citation": citation]
  }
  static func exportCopy(_ path: String, sourceId: String = "current") -> [String: Any] {
    ["kind": "export_copy", "path": path, "source_id": sourceId]
  }
  static let clearHostSelection: [String: Any] = ["kind": "clear_host_selection"]
  static let newChat: [String: Any] = ["kind": "new_chat"]
  static let saveCheckpoint: [String: Any] = ["kind": "save_checkpoint"]
}

/// The decoded blade_state payload. The coordinator owns history; the blade renders it.
struct BladeState {
  var chat: [[String: Any]] = []
  var transactions: [[String: Any]] = []
  var checkpoints: [[String: Any]] = []
  var original: [String: Any] = [:]
  var activeEdits = 0
  var passive = false
  var controls = ModelControls()
  var targetHint: String?
  var quickStart = Blade.quickStart

  init() {}
  init?(_ d: [String: Any]) {
    func filled(_ row: [String: Any], _ keys: [String]) -> Bool {
      keys.allSatisfy { (row[$0] as? String)?.isEmpty == false }
    }
    guard let chat = d["chat_items"] as? [[String: Any]],
      chat.allSatisfy({
        switch $0["kind"] as? String {
        case "thread":
          guard filled($0, ["thread_id"]), let turns = $0["turns"] as? [[String: Any]] else {
            return false
          }
          return turns.allSatisfy { turn in
            (turn["mechanics"] == nil || turn["mechanics"] is NSNull || turn["mechanics"] is String)
              && (turn["mechanics_open"] == nil || turn["mechanics_open"] is NSNull
                || (turn["mechanics_open"] as? NSNumber).map {
                  CFGetTypeID($0) == CFBooleanGetTypeID()
                } == true)
          }
        case "edit_receipt": return filled($0, ["tx_id"]) && $0["summary"] is String
        default: return false
        }
      }),
      let transactions = d["transactions"] as? [[String: Any]],
      transactions.allSatisfy({ filled($0, ["tx_id", "status"]) && $0["summary"] is String }),
      let checkpoints = d["checkpoints"] as? [[String: Any]],
      checkpoints.allSatisfy({ filled($0, ["checkpoint_id"]) && $0["number"] is Int }),
      let original = d["original"] as? [String: Any],
      let activeEdits = d["active_edit_count"] as? Int,
      let controls = ModelControls(d["model_controls"])
    else { return nil }
    if let hint = d["target_hint"] {
      guard let hint = hint as? String else { return nil }
      targetHint = hint
    }
    if let guide = d["quick_start"] {
      guard let pairs = guide as? [[String]], pairs.allSatisfy({ $0.count == 2 }) else {
        return nil
      }
      quickStart = pairs.map { ($0[0], $0[1]) }
    }
    self.chat = chat
    self.transactions = transactions
    self.checkpoints = checkpoints
    self.original = original
    self.activeEdits = activeEdits
    self.controls = controls
    passive = (d["capabilities"] as? [String: Any])?["passive"] as? Bool ?? false
  }
  var historyTitle: String { activeEdits == 0 ? "History" : "History (\(activeEdits))" }
  /// Active edits and checkpoints, newest first. Original is anchored separately.
  var timeline: [[String: Any]] {
    (transactions.filter { $0["status"] as? String == "active" } + checkpoints).sorted {
      ($0["created_at"] as? String ?? "") > ($1["created_at"] as? String ?? "")
    }
  }
  /// Reply, dismiss and Apply act on a whole thread, so only its last turn carries them.
  func endsThread(_ index: Int) -> Bool {
    let id = chat[index]["thread_id"] as? String
    return !chat[(index + 1)...].contains { $0["thread_id"] as? String == id }
  }
}
func clockTime(_ iso: String?, timeZone: TimeZone = .current) -> String {
  let parser = ISO8601DateFormatter()
  parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
  let plain = ISO8601DateFormatter()
  guard let iso, let date = parser.date(from: iso) ?? plain.date(from: iso) else { return "" }
  let style = DateFormatter()
  style.locale = Locale(identifier: "en_US_POSIX")
  style.timeZone = timeZone
  style.dateFormat = "h:mm a"
  return style.string(from: date)
}

// MARK: - Panels and views

let selectionCyan = NSColor(srgbRed: 0.13, green: 0.83, blue: 0.93, alpha: 1)
let checkpointGold = NSColor(srgbRed: 0.98, green: 0.80, blue: 0.36, alpha: 1)
/// secondaryLabelColor nearly vanishes on the HUD material.
let mutedText = NSColor(srgbRed: 0.74, green: 0.78, blue: 0.84, alpha: 1)
/// The agent-do glass brand: cool cyan-blue on frosted sapphire navy.
let glassBlue = NSColor(srgbRed: 0x38 / 255, green: 0xBD / 255, blue: 0xF8 / 255, alpha: 1)
let iceSlate = NSColor(srgbRed: 0x94 / 255, green: 0xA3 / 255, blue: 0xB8 / 255, alpha: 1)
let deepNavy = NSColor(srgbRed: 0x09 / 255, green: 0x17 / 255, blue: 0x2A / 255, alpha: 1)
let sapphire = NSColor(srgbRed: 0x10 / 255, green: 0x2A / 255, blue: 0x4C / 255, alpha: 1)
let iceHairline = NSColor(srgbRed: 125 / 255, green: 211 / 255, blue: 252 / 255, alpha: 0.18)
let receiptGreen = NSColor(srgbRed: 134 / 255, green: 239 / 255, blue: 172 / 255, alpha: 1)
let panelScrim = NSColor(srgbRed: 8 / 255, green: 19 / 255, blue: 36 / 255, alpha: 0.50)
let answerFill = NSColor(srgbRed: 9 / 255, green: 22 / 255, blue: 40 / 255, alpha: 0.78)
let footerFill = NSColor(srgbRed: 8 / 255, green: 20 / 255, blue: 38 / 255, alpha: 0.76)
let promptFill = NSColor(srgbRed: 15 / 255, green: 34 / 255, blue: 61 / 255, alpha: 0.82)
let receiptFill = NSColor(srgbRed: 8 / 255, green: 34 / 255, blue: 28 / 255, alpha: 0.82)
let receiptBorder = NSColor(srgbRed: 52 / 255, green: 211 / 255, blue: 153 / 255, alpha: 0.36)
let checkpointFill = NSColor(srgbRed: 36 / 255, green: 27 / 255, blue: 11 / 255, alpha: 0.82)
let checkpointBorder = NSColor(srgbRed: 251 / 255, green: 191 / 255, blue: 36 / 255, alpha: 0.35)
let selectionFill = NSColor(srgbRed: 12 / 255, green: 37 / 255, blue: 66 / 255, alpha: 0.90)
let composerFill = NSColor(srgbRed: 6 / 255, green: 13 / 255, blue: 24 / 255, alpha: 0.88)

class CanvasPanel: NSPanel {
  override var canBecomeKey: Bool { true }
  override var canBecomeMain: Bool { false }
}
/// The brand bar: a sapphire gradient under a refractive highlight, closed by a hairline.
class Masthead: NSView {
  override var isFlipped: Bool { true }
  override func draw(_ dirtyRect: NSRect) {
    NSGradient(starting: deepNavy, ending: sapphire)?.draw(in: bounds, angle: 90)
    glassBlue.withAlphaComponent(0.45).setFill()
    CGRect(x: 0, y: 0, width: bounds.width, height: 1).fill(using: .sourceOver)
    iceHairline.setFill()
    CGRect(x: 0, y: bounds.maxY - 1, width: bounds.width, height: 1).fill(using: .sourceOver)
  }
}
/// Keeps short content at the top of a scroll view.
class FlippedClipView: NSClipView {
  override var isFlipped: Bool { true }
}
class CanvasView: NSView {
  weak var hud: HUD?
  var hover: [String: Any]?
  var start: CGPoint?
  var drag: CGRect?
  override var isFlipped: Bool { true }
  override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
  override func updateTrackingAreas() {
    for area in trackingAreas { removeTrackingArea(area) }
    addTrackingArea(
      NSTrackingArea(
        rect: bounds, options: [.mouseMoved, .activeAlways, .inVisibleRect], owner: self))
    super.updateTrackingAreas()
  }
  override func resetCursorRects() { addCursorRect(bounds, cursor: .crosshair) }
  func hit(_ point: CGPoint) -> [String: Any]? {
    hud?.elements.filter {
      jsonRect($0["frame"]).contains(point) && jsonRect($0["frame"]).width > 0
    }
    .min {
      jsonRect($0["frame"]).width * jsonRect($0["frame"]).height < jsonRect($1["frame"]).width
        * jsonRect($1["frame"]).height
    }
  }
  func clear() {
    hover = nil
    start = nil
    drag = nil
    needsDisplay = true
  }
  override func mouseMoved(with event: NSEvent) {
    guard hud?.pointingActive == true else { return }
    hover = hit(convert(event.locationInWindow, from: nil))
    needsDisplay = true
  }
  override func mouseDown(with event: NSEvent) {
    start = convert(event.locationInWindow, from: nil)
  }
  override func mouseDragged(with event: NSEvent) {
    guard let start else { return }
    let p = convert(event.locationInWindow, from: nil)
    let r = CGRect(
      x: min(start.x, p.x), y: min(start.y, p.y), width: abs(p.x - start.x),
      height: abs(p.y - start.y))
    if drag != nil || max(r.width, r.height) >= Blade.dragThreshold {
      hover = nil
      drag = r.intersection(bounds)
    }
    needsDisplay = true
  }
  override func mouseUp(with event: NSEvent) {
    let point = convert(event.locationInWindow, from: nil)
    let region = drag
    clear()
    if let region, !region.isNull {
      hud?.select(Selection(element: [:], rect: region, isRegion: true))
    } else if let element = hit(point) {
      hud?.select(
        Selection(element: element, rect: jsonRect(element["frame"]), isRegion: false))
    }
  }
  override func draw(_ dirtyRect: NSRect) {
    func outline(_ frame: CGRect, filled: Bool) {
      let path = NSBezierPath(roundedRect: frame.insetBy(dx: 1, dy: 1), xRadius: 4, yRadius: 4)
      path.lineWidth = 2
      if filled {
        selectionCyan.withAlphaComponent(0.10).setFill()
        path.fill()
      }
      selectionCyan.setStroke()
      path.stroke()
    }
    if let selection = hud?.selection { outline(selection.rect, filled: true) }
    if let drag { outline(drag, filled: true) }
    if let hover {
      let f = jsonRect(hover["frame"])
      outline(f, filled: false)
      let label = Selection(element: hover, rect: f, isRegion: false).label
      (" " + label + " " as NSString).draw(
        at: CGPoint(x: max(0, f.minX), y: max(0, f.minY - 20)),
        withAttributes: [
          .font: NSFont.systemFont(ofSize: 11, weight: .medium),
          .foregroundColor: NSColor.black, .backgroundColor: selectionCyan,
        ])
    }
  }
}
/// A button that carries what it does, so rows need no tags or lookup tables.
class ActionButton: NSButton {
  var perform: (() -> Void)?
  convenience init(_ title: String, color: NSColor? = nil, _ perform: @escaping () -> Void) {
    self.init(title: title, target: nil, action: #selector(run))
    target = self
    self.perform = perform
    bezelStyle = .rounded
    controlSize = .small
    font = .systemFont(ofSize: 11, weight: .medium)
    if let color {
      // A bordered button ignores contentTintColor for its title.
      attributedTitle = NSAttributedString(
        string: title, attributes: [.foregroundColor: color, .font: font!])
    }
    setContentHuggingPriority(.required, for: .horizontal)
    setContentCompressionResistancePriority(.required, for: .horizontal)
  }
  @objc func run() { perform?() }
  func labeled(_ text: String) -> ActionButton {
    toolTip = text
    setAccessibilityLabel(text)
    return self
  }
  func enabled(_ value: Bool) -> ActionButton {
    isEnabled = value
    return self
  }
}

/// AppKit reports one line for an editable field; the composer grows with what is typed.
class ComposerField: NSTextField {
  static let width = Blade.width - 2 * Blade.inset - 38
  override var intrinsicContentSize: NSSize {
    // Reading stringValue moves the field editor's live text into the cell first.
    _ = stringValue
    let line = super.intrinsicContentSize
    let wrapped = cell?.cellSize(
      forBounds: CGRect(x: 0, y: 0, width: Self.width, height: .greatestFiniteMagnitude))
    let ceiling = max(Blade.minHeight, window?.frame.height ?? 0) * 0.4
    return NSSize(
      width: NSView.noIntrinsicMetric,
      height: min(ceiling, max(22, line.height, wrapped?.height ?? 0)))
  }
}

struct TurnProgress {
  let active: Bool
  let failed: Bool
  let elapsed: Double
  let boss: Bool
  let name: String
  let hp: Double
  let thought: String
  let sceneFamily: String
  let sceneCompletion: String
  let backdropAsset: String
  let actorAsset: String
  let moteAsset: String
  let propAsset: String
  let gaugeMode: String
  let steps: [[String: String]]
  let received = ProcessInfo.processInfo.systemUptime

  init?(_ value: Any?) {
    guard let d = value as? [String: Any], let active = d["active"] as? Bool,
      let elapsed = d["elapsed_ms"] as? Double, elapsed.isFinite, elapsed >= 0,
      let boss = d["boss_mode"] as? Bool, let name = d["boss_name"] as? String,
      let hp = d["boss_hp"] as? Double, hp.isFinite, (0...1).contains(hp),
      let thought = d["thought"] as? String, let steps = d["steps"] as? [[String: String]],
      steps.allSatisfy({
        $0["id"] != nil && $0["label"] != nil
          && ["pending", "active", "done", "failed"].contains($0["state"] ?? "")
      })
    else { return nil }
    self.active = active
    self.failed = d["failed"] as? Bool == true || steps.contains { $0["state"] == "failed" }
    self.elapsed = elapsed
    self.boss = boss
    self.name = name
    self.hp = hp
    self.thought = String(
      thought.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ").prefix(240))
    self.steps = steps
    sceneFamily = d["scene_family"] as? String ?? "battle"
    sceneCompletion = d["scene_completion"] as? String ?? "VICTORY!"
    backdropAsset = d["backdrop_asset"] as? String ?? "arena-bg"
    actorAsset = d["actor_asset"] as? String ?? "prism-hero"
    moteAsset = d["mote_asset"] as? String ?? "prism-slash"
    propAsset =
      d["prop_asset"] as? String
      ?? ["hydra", "wyrm", "lich", "specter"].first {
        name.lowercased().contains($0)
      }.map { "boss-" + $0 } ?? "boss-golem"
    gaugeMode = d["gauge_mode"] as? String ?? "drain"
  }
  static var optimistic: TurnProgress {
    TurnProgress([
      "active": true, "elapsed_ms": 0.0, "boss_mode": false,
      "boss_name": "Layout Golem", "boss_hp": 1.0, "thought": "",
      "steps": [
        ["id": "locate", "label": "Reading selection and context", "state": "active"],
        ["id": "think", "label": "Analyzing request", "state": "pending"],
      ],
    ])!
  }
  var seconds: String {
    String(
      format: "%.1fs",
      (elapsed / 1000) + (active ? max(0, ProcessInfo.processInfo.systemUptime - received) : 0))
  }
}

final class BossBattleView: NSView {
  static let directory =
    ProcessInfo.processInfo.environment["AGENT_DO_GLASS_SPRITES_DIR"].map {
      URL(fileURLWithPath: $0)
    }
    ?? URL(fileURLWithPath: #filePath).deletingLastPathComponent()
    .appendingPathComponent("assets/sprites")
  static let spriteKeys: [String] = {
    let url = directory.appendingPathComponent("sprites.json")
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
    return Dictionary(
      uniqueKeysWithValues: spriteKeys.compactMap { key in
        guard
          let source = CGImageSourceCreateWithURL(
            directory.appendingPathComponent(key + ".png") as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
          image.width == (key.hasSuffix("-bg") ? 560 : 256),
          image.height == (key.hasSuffix("-bg") ? 112 : 64)
        else { return nil }
        return (key, image)
      })
  }()
  static let frames: [String: [CGImage]] = sprites.mapValues { image in
    guard image.width == 256 else { return [image] }
    return (0..<4).compactMap {
      image.cropping(to: CGRect(x: $0 * 64, y: 0, width: 64, height: 64))
    }
  }
  let name = NSTextField(labelWithString: "")
  private(set) var bossKey = "boss-golem"
  private(set) var backdropKey = "arena-bg"
  private(set) var actorKey = "prism-hero"
  private(set) var moteKey = "prism-slash"
  private(set) var filling = false
  private(set) var propAlpha: CGFloat = 1
  private(set) var recoil: CGFloat = 0
  private(set) var health = 1.0
  private(set) var heroFrame = 0
  private(set) var foeFrame = 0
  private(set) var slashFrame = 0
  private(set) var travel = 0.0
  private(set) var victory = false
  private var recoilUntil = 0.0

  override init(frame: NSRect) {
    super.init(frame: frame)
    wantsLayer = true
    layer?.cornerRadius = 6
    layer?.masksToBounds = true
    name.font = .monospacedSystemFont(ofSize: 9, weight: .bold)
    name.textColor = .init(calibratedRed: 0.72, green: 0.87, blue: 1, alpha: 1)
    addSubview(name)
    heightAnchor.constraint(equalToConstant: 68).isActive = true
  }
  required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
  override func layout() {
    super.layout()
    name.frame = CGRect(x: 8, y: bounds.height - 17, width: max(0, bounds.width - 16), height: 14)
  }
  func reset() {
    health = 1
    recoilUntil = 0
    victory = false
  }
  func update(_ progress: TurnProgress) {
    let key = progress.propAsset
    let sameScene = key == bossKey && filling == (progress.gaugeMode == "fill")
    filling = progress.gaugeMode == "fill"
    if !filling && sameScene && progress.hp < health {
      recoilUntil = ProcessInfo.processInfo.systemUptime + 0.36
    } else if filling || !sameScene {
      recoilUntil = 0
    }
    bossKey = key
    backdropKey = progress.backdropAsset
    actorKey = progress.actorAsset
    moteKey = progress.moteAsset
    victory =
      !progress.failed
      && (!progress.active || (filling ? progress.hp >= 1 : progress.hp <= 0)
        || (!progress.steps.isEmpty && progress.steps.allSatisfy { $0["state"] == "done" }))
    health = victory ? (filling ? 1 : 0) : progress.hp
    propAlpha = victory && !filling ? 0.28 : 1
    name.stringValue = victory ? progress.sceneCompletion : progress.name.uppercased()
    setAccessibilityLabel(
      progress.sceneFamily + ": " + progress.name
        + (victory ? ". " + progress.sceneCompletion : ". Working on your request."))
    tick()
  }
  func tick(
    now: Double = ProcessInfo.processInfo.systemUptime,
    reducedMotion: Bool = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
  ) {
    let phase = reducedMotion ? 0 : Int(now / 0.12)
    heroFrame = victory ? 3 : [0, 0, 1, 2][phase % 4]
    recoil = !filling && !victory && !reducedMotion && now < recoilUntil ? 3 : 0
    foeFrame = victory || recoil > 0 ? 3 : (filling ? phase % 3 : [0, 1, 0, 2][phase % 4])
    slashFrame = phase % 4
    travel = reducedMotion ? 0.5 : now.truncatingRemainder(dividingBy: 1.2) / 1.2
    needsDisplay = true
  }
  override func draw(_ dirtyRect: NSRect) {
    guard let context = NSGraphicsContext.current?.cgContext else { return }
    context.interpolationQuality = .none
    context.setShouldAntialias(false)
    NSColor(calibratedRed: 0.035, green: 0.11, blue: 0.21, alpha: 1).setFill()
    bounds.fill()
    func sprite(_ key: String, frame: Int, rect: CGRect, alpha: CGFloat = 1) {
      guard let frames = Self.frames[key], frames.indices.contains(frame) else { return }
      context.saveGState()
      context.setAlpha(alpha)
      context.draw(frames[frame], in: rect)
      context.restoreGState()
    }
    if let bg = Self.sprites[backdropKey] {
      let scale = max(bounds.width / 560, bounds.height / 112)
      context.draw(
        bg,
        in: CGRect(
          x: (bounds.width - 560 * scale) / 2,
          y: (bounds.height - 112 * scale) / 2, width: 560 * scale, height: 112 * scale))
    }
    sprite(actorKey, frame: heroFrame, rect: CGRect(x: 8, y: 4, width: 48, height: 48))
    if !victory {
      sprite(
        moteKey, frame: slashFrame,
        rect: CGRect(x: 48 + max(0, bounds.width - 138) * travel, y: 10, width: 34, height: 34))
    }
    sprite(
      bossKey, frame: foeFrame,
      rect: CGRect(x: bounds.width - 58 + recoil, y: 3, width: 50, height: 50), alpha: propAlpha)
    let width = max(0, bounds.width - 16)
    let cyan = NSColor(calibratedRed: 56 / 255, green: 189 / 255, blue: 248 / 255, alpha: 1)
    for index in 0..<20 {
      let segment = CGRect(
        x: 8 + CGFloat(index) * width / 20, y: 3,
        width: max(0, width / 20 - 2), height: 3)
      context.setFillColor(cyan.withAlphaComponent(0.18).cgColor)
      context.fill(segment)
      if Double(index) < health * 20 {
        context.saveGState()
        context.setShadow(offset: .zero, blur: 3, color: cyan.cgColor)
        context.setFillColor(cyan.cgColor)
        context.fill(segment)
        context.restoreGState()
      }
    }
  }
}

class HUD: NSObject, NSApplicationDelegate, NSTextFieldDelegate {
  var target: [String: Any]
  var trackingPaused = false
  var hostSelectionLabel: String?
  var hostSelectionLocator: [String: Any]?
  var customTargetHint: String?
  var emitEvent: ([String: Any]) -> Void = emit
  // Initial selectors discover the host; subsequent snapshots track the current target ID.
  var windowSnapshot: () -> [[String: Any]] = {
    windows(matchingArguments: false)
  }
  var aliveWindowIDs: () -> Set<Int> = { allLayerZeroWindowIDs() }
  var frontmostPID: () -> Int? = {
    NSWorkspace.shared.frontmostApplication.map { Int($0.processIdentifier) }
  }
  var hostApplication: (Int) -> HostApplicationState = { pid in
    guard let app = NSRunningApplication(processIdentifier: pid_t(pid)), !app.isTerminated else {
      return .terminated
    }
    return app.isHidden ? .hidden : .running
  }
  var adherence = HostAdherence.parked
  var mechanicsExpanded: [String: Bool] = [:]
  var workspaceObservers: [NSObjectProtocol] = []
  var keyObserver: NSObjectProtocol?
  var raisingHost = false
  var inspectTarget: ([String: Any]) -> [String: Any] = hierarchy
  var elements: [[String: Any]] = []
  var state = BladeState()
  var controls = ModelControls()
  var selection: Selection?
  var replyThread: String?
  var pendingPrompt: String?
  var pendingError: String?
  var progress: TurnProgress?
  var progressTimer: Timer?
  private(set) var progressCompletionUntil: TimeInterval?
  let progressTime = NSTextField(labelWithString: "")
  let bossBattle = BossBattleView(frame: .zero)
  var working = false
  var collapsed = false
  /// The ⊕ toggle; holding Option points for as long as it is down.
  var pointingLatched = false
  var pointingActive = false

  // Lazy: inspection does not create panels; the self-test never orders them onscreen.
  lazy var overlay = CanvasPanel(
    contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
    defer: false)
  // Nonactivating: the target app stays frontmost while the composer takes keystrokes.
  lazy var blade = CanvasPanel(
    contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
    defer: false)
  let viewport = CanvasView()
  let page = NSView()
  let tabs = NSSegmentedControl(
    labels: ["Ask & Edit", "History"], trackingMode: .selectOne, target: nil, action: nil)
  let composer = ComposerField()
  let status = NSTextField(labelWithString: "Ready")
  let stream = NSStackView()
  let scroll = NSScrollView()
  let footer = NSStackView()
  let chipRow = NSStackView()
  let chipLabel = NSTextField(labelWithString: "")
  var chipClear: ActionButton!
  var handle: ActionButton!
  var pill: ActionButton!
  var pointer: ActionButton!
  var send: ActionButton!
  var checkpointButton: ActionButton!
  var exportButton: ActionButton!
  var newChat: ActionButton!
  let originalRow = NSStackView()
  let composerRow = NSStackView()

  var timer: Timer?
  var monitors: [Any] = []
  var closed = false
  var content: CGRect = .zero
  var lastBounds: CGRect = .zero
  var inputBuffer = Data()
  var inputSource: DispatchSourceRead?
  init(_ target: [String: Any]) {
    self.target = target
    super.init()
  }
  var showsHistory: Bool { tabs.selectedSegment == 1 }
  var editable: Bool { !state.passive && !working }

  // MARK: Layout

  func panel(_ panel: NSPanel) {
    panel.isOpaque = false
    panel.backgroundColor = .clear
    panel.level = .floating
    panel.hidesOnDeactivate = false
    panel.collectionBehavior = [.fullScreenAuxiliary]
    panel.isReleasedWhenClosed = false
  }
  func row(_ views: [NSView], spacing: CGFloat = 6) -> NSStackView {
    let stack = NSStackView(views: views)
    stack.orientation = .horizontal
    stack.spacing = spacing
    return stack
  }
  func spacer() -> NSView {
    let view = NSView()
    view.setContentHuggingPriority(.init(1), for: .horizontal)
    return view
  }
  func brand() -> NSTextField {
    let lockup = NSMutableAttributedString(
      string: "agent-do ",
      attributes: [
        .font: NSFont.systemFont(ofSize: 11.5, weight: .medium), .foregroundColor: iceSlate,
      ])
    lockup.append(
      NSAttributedString(
        string: "glass",
        attributes: [
          .font: NSFont.systemFont(ofSize: 13, weight: .bold), .foregroundColor: glassBlue,
        ]))
    let label = NSTextField(labelWithAttributedString: lockup)
    label.setContentCompressionResistancePriority(.required, for: .horizontal)
    return label
  }
  func buildBlade() -> NSView {
    let glass = NSVisualEffectView()
    glass.material = .hudWindow
    glass.blendingMode = .behindWindow
    glass.state = .active
    glass.wantsLayer = true
    glass.layer?.cornerRadius = 14
    glass.layer?.masksToBounds = true
    glass.appearance = NSAppearance(named: .darkAqua)

    // Airy outer glass transmits light; text receives its own dark translucent platter.
    let scrim = NSView()
    scrim.identifier = NSUserInterfaceItemIdentifier("glass-scrim")
    scrim.wantsLayer = true
    scrim.layer?.backgroundColor = panelScrim.cgColor
    scrim.layer?.borderColor = iceHairline.withAlphaComponent(0.20).cgColor
    scrim.layer?.borderWidth = 1
    scrim.layer?.cornerRadius = 14
    scrim.translatesAutoresizingMaskIntoConstraints = false
    glass.addSubview(scrim)
    NSLayoutConstraint.activate([
      scrim.topAnchor.constraint(equalTo: glass.topAnchor),
      scrim.bottomAnchor.constraint(equalTo: glass.bottomAnchor),
      scrim.leadingAnchor.constraint(equalTo: glass.leadingAnchor),
      scrim.trailingAnchor.constraint(equalTo: glass.trailingAnchor),
    ])

    handle = ActionButton("‹") { [weak self] in self?.toggleCollapsed() }
      .labeled("Expand Glass (⌘\\)")
    handle.isBordered = false
    tabs.selectedSegment = 0
    tabs.controlSize = .small
    tabs.font = .systemFont(ofSize: 11, weight: .medium)
    tabs.selectedSegmentBezelColor = sapphire
    tabs.target = self
    tabs.action = #selector(render)
    pill = ActionButton(controls.pillTitle) { [weak self] in self?.openModelMenu() }
      .labeled("Model, effort and route")
    pill.bezelColor = sapphire
    newChat = ActionButton("+ New") { [weak self] in
      self?.replyThread = nil
      self?.pendingPrompt = nil
      emit(BladeEvent.newChat)
    }.labeled("Clear this conversation. Edits and checkpoints stay.")
    let collapse = ActionButton("›") { [weak self] in self?.toggleCollapsed() }
      .labeled("Collapse Glass (⌘\\)")
    let close = ActionButton("×") { [weak self] in self?.closeHUD() }.labeled("Close Glass")

    checkpointButton = ActionButton("+ Save") { emit(BladeEvent.saveCheckpoint) }
      .labeled("Save Checkpoint")
    exportButton = ActionButton("Export…") { [weak self] in self?.exportCopy() }
      .labeled("Export Copy…")
    stream.orientation = .vertical
    stream.alignment = .leading
    stream.spacing = 10
    stream.translatesAutoresizingMaskIntoConstraints = false
    scroll.contentView = FlippedClipView()
    scroll.drawsBackground = false
    scroll.contentView.drawsBackground = false
    scroll.hasVerticalScroller = true
    scroll.scrollerStyle = .overlay
    scroll.documentView = stream
    scroll.setContentHuggingPriority(.init(1), for: .vertical)

    chipLabel.font = .systemFont(ofSize: 11, weight: .medium)
    chipLabel.lineBreakMode = .byTruncatingTail
    chipLabel.setContentHuggingPriority(.init(1), for: .horizontal)
    chipLabel.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    chipRow.orientation = .horizontal
    chipRow.spacing = 4
    chipRow.addArrangedSubview(chipLabel)
    chipClear = ActionButton("×") { [weak self] in
      self?.clearTarget()
    }.labeled("Clear selection")
    chipClear.isBordered = false
    chipRow.addArrangedSubview(chipClear)
    chipRow.edgeInsets = NSEdgeInsets(top: 0, left: 8, bottom: 0, right: 8)
    chipRow.wantsLayer = true
    chipRow.layer?.cornerRadius = 7

    composer.setAccessibilityLabel(Blade.placeholder)
    composer.delegate = self
    composer.font = .systemFont(ofSize: 13)
    composer.isBordered = false
    composer.drawsBackground = false
    composer.focusRingType = .none
    composer.textColor = .white
    composer.placeholderAttributedString = NSAttributedString(
      string: Blade.placeholder, attributes: [.foregroundColor: mutedText])
    composer.cell?.wraps = true
    composer.cell?.isScrollable = false
    composer.usesSingleLineMode = false
    composer.lineBreakMode = .byWordWrapping
    composer.maximumNumberOfLines = 0
    composer.setContentHuggingPriority(.init(1), for: .horizontal)
    composer.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    composer.setContentCompressionResistancePriority(.required, for: .vertical)
    pointer = ActionButton("⊕") { [weak self] in
      guard let self else { return }
      self.pointingLatched.toggle()
      self.updatePointing()
    }.labeled("Point at an element or drag a region (hold Option)")
    pointer.setButtonType(.pushOnPushOff)
    send = ActionButton("↑") { [weak self] in self?.submit() }.labeled("Send (Return)")
    if let symbol = NSImage(
      systemSymbolName: "arrow.up.circle.fill", accessibilityDescription: "Send")
    {
      send.image = symbol
      send.title = ""
      send.imagePosition = .imageOnly
    }
    send.symbolConfiguration = .init(pointSize: 18, weight: .regular)
    send.isBordered = false
    send.contentTintColor = glassBlue
    composerRow.orientation = .horizontal
    composerRow.alignment = .centerY
    composerRow.spacing = 4
    composerRow.wantsLayer = true
    composerRow.layer?.backgroundColor = composerFill.cgColor
    composerRow.layer?.cornerRadius = 10
    composerRow.layer?.borderWidth = 1
    composerRow.layer?.borderColor = iceHairline.withAlphaComponent(0.32).cgColor
    composerRow.edgeInsets = NSEdgeInsets(top: 8, left: 10, bottom: 8, right: 6)
    composerRow.setContentCompressionResistancePriority(.required, for: .vertical)
    for view in [composer, send!] as [NSView] { composerRow.addArrangedSubview(view) }

    originalRow.orientation = .horizontal
    status.font = .systemFont(ofSize: 11)
    status.textColor = mutedText
    status.lineBreakMode = .byTruncatingTail
    status.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

    let mark = NSImageView()
    mark.image = NSImage(
      systemSymbolName: "square.stack.3d.up.fill", accessibilityDescription: nil)
    mark.contentTintColor = glassBlue
    for button in [collapse, close] { button.isBordered = false }
    let masthead = Masthead()
    let lockup = row([mark, brand(), spacer(), pill, collapse, close])
    lockup.setCustomSpacing(10, after: pill)
    lockup.setCustomSpacing(10, after: collapse)
    masthead.addSubview(lockup)
    let nav = row([tabs, spacer(), pointer, newChat, checkpointButton, exportButton], spacing: 4)

    footer.orientation = .vertical
    footer.alignment = .leading
    footer.spacing = 8
    footer.setContentCompressionResistancePriority(.required, for: .vertical)
    footer.edgeInsets = NSEdgeInsets(top: 8, left: 8, bottom: 8, right: 8)
    footer.wantsLayer = true
    footer.layer?.backgroundColor = footerFill.cgColor
    footer.layer?.cornerRadius = 8
    footer.layer?.borderColor = iceHairline.cgColor
    footer.layer?.borderWidth = 1
    for view in [originalRow, chipRow, composerRow, status] as [NSView] {
      footer.addArrangedSubview(view)
      view.widthAnchor.constraint(equalTo: footer.widthAnchor, constant: -16).isActive = true
    }
    nav.wantsLayer = true
    nav.layer?.backgroundColor = footerFill.cgColor
    nav.layer?.cornerRadius = 8
    let column = NSStackView(views: [nav, scroll, footer])
    column.orientation = .vertical
    column.alignment = .leading
    column.spacing = 8
    for view in [page, masthead, lockup, column, handle!] as [NSView] {
      view.translatesAutoresizingMaskIntoConstraints = false
    }
    page.addSubview(masthead)
    page.addSubview(column)
    glass.addSubview(page)
    glass.addSubview(handle)
    var rules = [
      page.topAnchor.constraint(equalTo: glass.topAnchor),
      page.bottomAnchor.constraint(equalTo: glass.bottomAnchor),
      page.leadingAnchor.constraint(equalTo: glass.leadingAnchor),
      // Fixed width: collapsing clips the page instead of squeezing it.
      page.widthAnchor.constraint(equalToConstant: Blade.width),
      masthead.topAnchor.constraint(equalTo: page.topAnchor),
      masthead.leadingAnchor.constraint(equalTo: page.leadingAnchor),
      masthead.trailingAnchor.constraint(equalTo: page.trailingAnchor),
      masthead.heightAnchor.constraint(equalToConstant: Blade.mastheadHeight),
      lockup.leadingAnchor.constraint(equalTo: masthead.leadingAnchor, constant: Blade.inset),
      lockup.trailingAnchor.constraint(equalTo: masthead.trailingAnchor, constant: -Blade.inset),
      lockup.centerYAnchor.constraint(equalTo: masthead.centerYAnchor),
      nav.heightAnchor.constraint(equalToConstant: Blade.navHeight),
      chipRow.heightAnchor.constraint(equalToConstant: 26),
      column.topAnchor.constraint(equalTo: masthead.bottomAnchor),
      column.bottomAnchor.constraint(equalTo: page.bottomAnchor, constant: -Blade.inset),
      column.leadingAnchor.constraint(equalTo: page.leadingAnchor, constant: Blade.inset),
      column.trailingAnchor.constraint(equalTo: page.trailingAnchor, constant: -Blade.inset),
      handle.centerXAnchor.constraint(equalTo: glass.centerXAnchor),
      handle.centerYAnchor.constraint(equalTo: glass.centerYAnchor),
      stream.topAnchor.constraint(equalTo: scroll.contentView.topAnchor),
      stream.leadingAnchor.constraint(equalTo: scroll.contentView.leadingAnchor),
      stream.trailingAnchor.constraint(equalTo: scroll.contentView.trailingAnchor),
    ]
    for view in column.arrangedSubviews {
      rules.append(view.widthAnchor.constraint(equalTo: column.widthAnchor))
    }
    NSLayoutConstraint.activate(rules)
    return glass
  }

  // MARK: Rendering

  func text(_ value: String, size: CGFloat = 12, color: NSColor = .white) -> NSTextField {
    let label = NSTextField(wrappingLabelWithString: value)
    label.font = .systemFont(ofSize: size)
    label.textColor = color
    label.isSelectable = false
    label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    return label
  }
  /// A full-width block in the stream; a tint turns it into a card.
  @discardableResult
  func add(_ views: [NSView], tint: NSColor? = nil) -> NSStackView {
    let block = NSStackView(views: views)
    block.orientation = .vertical
    block.alignment = .leading
    block.spacing = 4
    if let tint {
      block.wantsLayer = true
      block.layer?.cornerRadius = 8
      let fill =
        tint == answerFill
        ? answerFill
        : tint == receiptGreen ? receiptFill : tint == checkpointGold ? checkpointFill : promptFill
      let border =
        tint == receiptGreen
        ? receiptBorder
        : tint == checkpointGold ? checkpointBorder : iceHairline.withAlphaComponent(0.22)
      block.layer?.backgroundColor = fill.cgColor
      block.layer?.borderColor = border.cgColor
      block.layer?.borderWidth = 1
      block.edgeInsets = NSEdgeInsets(top: 8, left: 10, bottom: 8, right: 10)
    }
    stream.addArrangedSubview(block)
    block.widthAnchor.constraint(equalTo: stream.widthAnchor).isActive = true
    for view in views {
      view.trailingAnchor.constraint(
        lessThanOrEqualTo: block.trailingAnchor, constant: -block.edgeInsets.right
      ).isActive = true
    }
    return block
  }
  @objc func render() {
    let clip = scroll.contentView
    let atEnd = clip.bounds.maxY >= stream.frame.height - 1
    let offset = clip.bounds.origin
    for view in stream.arrangedSubviews { view.removeFromSuperview() }
    for view in originalRow.arrangedSubviews { view.removeFromSuperview() }
    tabs.setLabel(state.historyTitle, forSegment: 1)
    pill.title = controls.pillTitle
    newChat.isEnabled = !working
    newChat.isHidden = showsHistory
    pointer.isHidden = showsHistory
    checkpointButton.isHidden = !showsHistory
    checkpointButton.isEnabled = !working
    exportButton.isHidden = !showsHistory
    exportButton.isEnabled = !working
    originalRow.isHidden = !showsHistory
    composerRow.isHidden = showsHistory
    if showsHistory { renderHistory() } else { renderChat() }
    renderComposer()
    stream.layoutSubtreeIfNeeded()
    let bottom = max(0, stream.fittingSize.height - clip.bounds.height)
    clip.scroll(to: CGPoint(x: 0, y: !showsHistory && atEnd ? bottom : min(offset.y, bottom)))
    scroll.reflectScrolledClipView(clip)
  }
  func renderComposer() {
    let label =
      selection.map { "Selection: " + $0.label }
      ?? (replyThread != nil ? "Replying to this thread" : hostSelectionLabel)
    chipRow.isHidden = showsHistory
    chipRow.layer?.backgroundColor =
      label == nil ? nil : selectionFill.cgColor
    chipRow.layer?.borderColor = glassBlue.withAlphaComponent(0.48).cgColor
    chipRow.layer?.borderWidth = label == nil ? 0 : 1
    chipLabel.stringValue = label ?? customTargetHint ?? state.targetHint ?? Blade.targetHint
    chipLabel.textColor = label == nil ? mutedText : glassBlue
    chipLabel.toolTip = label
    chipClear.isHidden = label == nil
    send.isEnabled =
      !working && !composer.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
  }
  func renderChat() {
    for (index, item) in state.chat.enumerated() {
      if item["kind"] as? String == "edit_receipt" {
        renderReceipt(item)
        continue
      }
      let turn = (item["turns"] as? [[String: Any]])?.first ?? [:]
      let id = item["thread_id"] as? String ?? ""
      add([text(turn["question"] as? String ?? "")], tint: .white)
      let prose = text(turn["answer"] as? String ?? "")
      prose.isSelectable = true
      var answer: [NSView] = [prose]
      let mechanics = (turn["mechanics"] as? String ?? "").trimmingCharacters(
        in: .whitespacesAndNewlines)
      if !mechanics.isEmpty {
        let key = "\(id):\(item["turn_index"] as? Int ?? index)"
        let expanded = mechanicsExpanded[key] ?? (turn["mechanics_open"] as? Bool ?? false)
        let toggle = ActionButton(
          expanded ? "▾ How it works" : "▸ How it works", color: selectionCyan
        ) { [weak self] in
          self?.mechanicsExpanded[key] = !expanded
          self?.render()
        }.labeled("How it works")
        toggle.isBordered = false
        answer.append(toggle)
        if expanded {
          let detail = text(mechanics, size: 11, color: iceSlate)
          detail.isSelectable = true
          let inset = NSStackView(views: [detail])
          inset.orientation = .vertical
          inset.alignment = .leading
          inset.edgeInsets = NSEdgeInsets(top: 6, left: 8, bottom: 6, right: 8)
          inset.wantsLayer = true
          inset.layer?.backgroundColor = deepNavy.withAlphaComponent(0.72).cgColor
          inset.layer?.cornerRadius = 6
          inset.layer?.borderWidth = 1
          inset.layer?.borderColor = iceHairline.withAlphaComponent(0.18).cgColor
          detail.widthAnchor.constraint(equalTo: inset.widthAnchor, constant: -16).isActive = true
          answer.append(inset)
        }
      }
      // Wrap pills into rows; long citations truncate visually but retain their exact locator.
      let available = Blade.width - 2 * Blade.inset - 20
      var pills: [NSView] = []
      var used: CGFloat = 0
      for citation in turn["citations"] as? [String] ?? [] where !citation.isEmpty {
        let button = ActionButton(citation, color: glassBlue) { [weak self] in
          self?.emitEvent(BladeEvent.navigateCitation(citation))
        }.labeled(citation)
        button.lineBreakMode = .byTruncatingTail
        let width = min(available, button.fittingSize.width)
        if !pills.isEmpty && used + 6 + width > available {
          answer.append(row(pills))
          pills = []
          used = 0
        }
        button.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        button.widthAnchor.constraint(equalToConstant: width).isActive = true
        used += (pills.isEmpty ? 0 : 6) + width
        pills.append(button)
      }
      if !pills.isEmpty { answer.append(row(pills)) }
      if state.endsThread(index) {
        var actions: [NSView] = [
          ActionButton("Reply") { [weak self] in
            self?.replyThread = id
            self?.select(nil)
            self?.focusComposer()
          }
        ]
        actions.append(
          ActionButton("×") { emit(BladeEvent.deleteThread(id)) }.labeled("Dismiss thread"))
        answer.append(row(actions))
      }
      add(answer, tint: answerFill)
    }
    if let pendingPrompt {
      add([text(pendingPrompt)], tint: .white)
      if let pendingError {
        add(
          [
            text(
              pendingError, size: 11,
              color: NSColor(srgbRed: 253 / 255, green: 164 / 255, blue: 175 / 255, alpha: 1))
          ],
          tint: answerFill)
      }
    } else if state.chat.isEmpty && progress == nil {
      renderQuickStart()
    }
    renderProgress()
  }
  func beginProgress() {
    working = true
    setProgress(.optimistic)
  }
  func clearProgress() {
    progress = nil
    progressCompletionUntil = nil
    progressTimer?.invalidate()
    progressTimer = nil
  }
  func advanceProgress(now: TimeInterval = ProcessInfo.processInfo.systemUptime) {
    if let deadline = progressCompletionUntil, now >= deadline {
      clearProgress()
      render()
    }
  }
  func setProgress(_ next: TurnProgress?) {
    // State/status refreshes and duplicate terminal packets cannot shorten or
    // extend a completion pose. A new active turn cancels the old deadline.
    if progressCompletionUntil != nil && (next == nil || next?.active == false) {
      if next?.failed == true {
        clearProgress()
        render()
      }
      return
    }
    if progress == nil || next?.active == true && progress?.active == false {
      bossBattle.reset()
    }
    progressTimer?.invalidate()
    progressTimer = nil
    progressCompletionUntil = nil
    if let next, next.active || (next.boss && !next.failed) {
      progress = next
      if !next.active { progressCompletionUntil = ProcessInfo.processInfo.systemUptime + 1.25 }
      progressTimer = Timer.scheduledTimer(withTimeInterval: 0.12, repeats: true) { [weak self] _ in
        guard let self else { return }
        self.advanceProgress()
        guard let progress = self.progress else { return }
        self.progressTime.stringValue = progress.seconds
        if progress.boss { self.bossBattle.tick() }
      }
    } else {
      clearProgress()
    }
    render()
  }
  func renderProgress() {
    guard let progress else { return }
    progressTime.font = .monospacedDigitSystemFont(ofSize: 11, weight: .medium)
    progressTime.textColor = selectionCyan
    progressTime.stringValue = progress.seconds
    var views: [NSView] = []
    if progress.boss {
      bossBattle.update(progress)
      views.append(bossBattle)
    }
    let timedIndex =
      progress.steps.firstIndex { $0["state"] == "active" } ?? (progress.steps.count - 1)
    for (index, step) in progress.steps.enumerated() {
      let active = step["state"] == "active"
      let bullet: NSView
      if active {
        let spinner = NSProgressIndicator()
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.widthAnchor.constraint(equalToConstant: 12).isActive = true
        spinner.heightAnchor.constraint(equalToConstant: 12).isActive = true
        spinner.startAnimation(nil)
        bullet = spinner
      } else {
        bullet = text(step["state"] == "done" ? "✓" : "○", size: 11, color: selectionCyan)
      }
      var fields = [
        bullet, text(step["label"] ?? "", size: 11, color: active ? .white : mutedText),
      ]
      if index == timedIndex { fields += [spacer(), progressTime] }
      views.append(row(fields))
    }
    if !progress.thought.isEmpty
      && !progress.steps.contains(where: { $0["label"] == progress.thought })
    {
      views.append(
        text(
          progress.thought, size: 11,
          color: .init(calibratedRed: 0.70, green: 0.83, blue: 0.95, alpha: 1)))
    }
    let card = add(views, tint: glassBlue)
    for view in views where view is NSStackView || view === bossBattle {
      view.widthAnchor.constraint(equalTo: card.widthAnchor, constant: -20).isActive = true
    }
    card.layer?.borderColor = glassBlue.withAlphaComponent(0.45).cgColor
    card.layer?.borderWidth = 1
  }
  func renderQuickStart() {
    let card = add(
      state.quickStart.flatMap { title, detail in
        let heading = text(title, color: glassBlue)
        heading.font = .systemFont(ofSize: 12, weight: .semibold)
        return [heading, text(detail, color: mutedText)]
      }, tint: glassBlue)
    for detail in card.arrangedSubviews.enumerated() where detail.offset % 2 == 1 {
      card.setCustomSpacing(10, after: detail.element)
    }
    // At this inset "⌥-drag" wraps whole instead of splitting after its hyphen.
    card.edgeInsets = NSEdgeInsets(top: 10, left: 14, bottom: 12, right: 14)
    card.layer?.backgroundColor = deepNavy.withAlphaComponent(0.90).cgColor
    card.layer?.borderColor = iceHairline.withAlphaComponent(0.22).cgColor
    card.layer?.borderWidth = 1
  }
  func renderReceipt(_ item: [String: Any]) {
    let id = item["tx_id"] as? String ?? ""
    let summary = item["summary"] as? String ?? ""
    let asked = item["anchor_label"] as? String ?? ""
    var views: [NSView] = [text("✎ " + summary, color: receiptGreen)]
    if !asked.isEmpty, asked != summary {
      views.insert(text(asked, size: 11, color: mutedText), at: 0)
    }
    views.append(
      item["can_undo"] as? Bool == true
        ? ActionButton("Undo") { emit(BladeEvent.undo(id)) }.enabled(editable)
        : text("Undone", size: 11, color: mutedText))
    add(views, tint: receiptGreen)
  }
  func renderHistory() {
    for item in state.timeline {
      let time = clockTime(item["created_at"] as? String)
      if let id = item["checkpoint_id"] as? String {
        let title = ["★ Checkpoint \(item["number"] ?? "")", item["label"] as? String ?? "", time]
          .filter { !$0.isEmpty }.joined(separator: " · ")
        add(
          [
            text(title, color: checkpointGold),
            ActionButton("Revert") { emit(BladeEvent.revert(id)) }.enabled(editable),
          ], tint: checkpointGold)
      } else {
        let id = item["tx_id"] as? String ?? ""
        add(
          [
            text(item["summary"] as? String ?? ""),
            row([
              ActionButton("Undo") { emit(BladeEvent.undo(id)) }.enabled(editable),
              text(time, size: 10, color: mutedText),
            ]),
          ], tint: .white)
      }
    }
    if state.timeline.isEmpty {
      add([text("Edits and checkpoints appear here.", color: mutedText)], tint: answerFill)
    }
    let available = state.original["available"] as? Bool == true
    let current = state.original["is_current"] as? Bool == true
    originalRow.addArrangedSubview(text("◎ Original (Before Glass)"))
    originalRow.addArrangedSubview(spacer())
    originalRow.addArrangedSubview(
      ActionButton("Revert") { emit(BladeEvent.revert("original")) }
        .enabled(editable && available && !current))
  }

  // MARK: Pointing, focus and prompts

  func select(_ next: Selection?) {
    selection = next
    if next != nil {
      tabs.selectedSegment = 0
      if collapsed { toggleCollapsed() }
      // One selection per ⊕ press, then the app is interactive again.
      pointingLatched = false
    }
    updatePointing()
    render()
    viewport.needsDisplay = true
    returnFocus()
  }
  func updatePointing() {
    guard adherence == .visible else {
      clearTransientPointing()
      return
    }
    let flags = NSEvent.modifierFlags.intersection(.deviceIndependentFlagsMask)
    let mouse = NSEvent.mouseLocation
    let optionPoints = flags.subtracting(.capsLock) == .option && overlay.frame.contains(mouse)
    // Never let go mid-drag: releasing Option early still finishes the region.
    let active = pointingLatched || optionPoints || viewport.start != nil
    pointer.state = pointingLatched ? .on : .off
    guard active != pointingActive else { return }
    pointingActive = active
    overlay.ignoresMouseEvents = !active
    if active {
      emit(["kind": "request_elements"])
    } else {
      viewport.clear()
    }
  }
  var isTyping: Bool { blade.isKeyWindow && composer.currentEditor() != nil }
  var interactionActive: Bool { NSApp.isActive || isTyping || blade.attachedSheet != nil }
  func returnFocus() {
    guard !isTyping else { return }
    blade.makeFirstResponder(nil)
    if let pid = target["pid"] as? Int {
      NSRunningApplication(processIdentifier: pid_t(pid))?.activate(options: [])
    }
  }
  func focusComposer() {
    if collapsed { toggleCollapsed() }
    tabs.selectedSegment = 0
    render()
    raiseHostIfOccluded()
    blade.makeKeyAndOrderFront(nil)
    blade.makeFirstResponder(composer)
  }
  func askWholeScreen() {
    replyThread = nil
    selection = nil
    if hostSelectionLabel != nil || hostSelectionLocator != nil {
      hostSelectionLabel = nil
      hostSelectionLocator = nil
      emitEvent(BladeEvent.clearHostSelection)
    }
    viewport.needsDisplay = true
    focusComposer()
  }
  func submit() {
    let prompt = composer.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !prompt.isEmpty, !working else { return }
    emitEvent(
      BladeEvent.interact(
        prompt, controls: controls, selection: selection, thread: replyThread,
        hostLocator: hostSelectionLocator, hostLabel: hostSelectionLabel))
    composer.stringValue = ""
    composer.invalidateIntrinsicContentSize()
    pendingPrompt = prompt
    pendingError = nil
    working = true
    setProgress(.optimistic)
    replyThread = nil
    selection = nil
    viewport.needsDisplay = true
    render()
  }
  func controlTextDidChange(_ notification: Notification) {
    composer.invalidateIntrinsicContentSize()
    renderComposer()
  }
  func control(_ control: NSControl, textView: NSTextView, doCommandBy selector: Selector) -> Bool {
    if selector == #selector(NSResponder.insertNewline(_:)) {
      if NSEvent.modifierFlags.contains(.shift) {
        textView.insertNewlineIgnoringFieldEditor(nil)
      } else {
        submit()
      }
      return true
    }
    if selector == #selector(NSResponder.cancelOperation(_:)) {
      escape()
      return true
    }
    return false
  }
  func clearTarget() {
    if selection != nil || replyThread != nil {
      replyThread = nil
      select(nil)
    } else if hostSelectionLabel != nil {
      hostSelectionLabel = nil
      hostSelectionLocator = nil
      renderComposer()
      emitEvent(BladeEvent.clearHostSelection)
    }
  }
  func exportCopy() {
    guard !working else { return }
    let panel = NSSavePanel()
    panel.title = "Export Copy"
    panel.beginSheetModal(for: blade) { [weak self] response in
      if response == .OK, let url = panel.url {
        self?.emitEvent(BladeEvent.exportCopy(url.path))
      }
    }
  }
  func escape() {
    if pointingLatched {
      pointingLatched = false
      updatePointing()
    } else if selection != nil || replyThread != nil || hostSelectionLabel != nil {
      clearTarget()
    } else {
      blade.makeFirstResponder(nil)
      returnFocus()
    }
  }
  func openModelMenu() {
    controls.menu(target: self, action: #selector(chooseModel(_:))).popUp(
      positioning: nil, at: CGPoint(x: 0, y: pill.bounds.maxY + 4), in: pill)
  }
  @objc func chooseModel(_ sender: NSMenuItem) {
    guard let key = sender.representedObject as? String else { return }
    controls = controls.choosing(key)
    // The coordinator validates the pair and answers with the state it accepted.
    emit(BladeEvent.modelControls(controls))
    render()
  }
  func toggleCollapsed() {
    collapsed.toggle()
    page.isHidden = collapsed
    handle.isHidden = !collapsed
    dockBlade()
    if collapsed {
      blade.makeFirstResponder(nil)
      returnFocus()
    }
  }

  // MARK: Lifecycle and geometry

  func applicationDidFinishLaunching(_ notification: Notification) {
    panel(overlay)
    panel(blade)
    overlay.hasShadow = false
    overlay.ignoresMouseEvents = true
    overlay.acceptsMouseMovedEvents = true
    overlay.contentView = viewport
    viewport.hud = self
    // Buttons work without taking the keyboard from the app; only the composer needs it.
    blade.becomesKeyOnlyIfNeeded = true
    blade.hasShadow = true
    blade.contentView = buildBlade()
    handle.isHidden = true
    render()
    observeWorkspace()
    activateHost()
    refreshGeometry(force: true)
    guard !closed else { return }
    if let local = NSEvent.addLocalMonitorForEvents(
      matching: .keyDown, handler: { [weak self] in self?.shortcut($0) == true ? nil : $0 })
    {
      monitors.append(local)
    }
    if let global = NSEvent.addGlobalMonitorForEvents(
      matching: .keyDown, handler: { [weak self] in self?.targetShortcut($0) })
    {
      monitors.append(global)
    }
    // Main-queue descriptor reads avoid blocking readLine and Swift concurrency captures.
    let source = DispatchSource.makeReadSource(fileDescriptor: STDIN_FILENO, queue: .main)
    source.setEventHandler { [weak self] in self?.readCommands() }
    source.resume()
    inputSource = source
    timer = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
      self?.refreshGeometry(force: false)
      self?.updatePointing()
    }
    emit(["kind": "ready", "protocol": 2, "target": target])
    emit(["kind": "request_elements"])
  }
  func shortcut(_ event: NSEvent) -> Bool {
    let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
    if flags == .command, event.charactersIgnoringModifiers == "k" {
      askWholeScreen()
      return true
    }
    if flags == .command, event.charactersIgnoringModifiers == "\\" {
      toggleCollapsed()
      return true
    }
    if event.keyCode == 53, !isTyping {
      escape()
      return true
    }
    return false
  }
  /// Shortcuts typed in the target app. A global monitor cannot consume the key, so ⌘K is left
  /// to the Simulator, which uses it for its own software keyboard.
  func targetShortcut(_ event: NSEvent) {
    let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
    guard flags == .command,
      let front = NSWorkspace.shared.frontmostApplication?.processIdentifier,
      Int(front) == target["pid"] as? Int
    else { return }
    if event.charactersIgnoringModifiers == "\\" {
      toggleCollapsed()
    } else if event.charactersIgnoringModifiers == "k",
      !isSimulatorHost(target["owner_name"] as? String ?? "")
    {
      askWholeScreen()
    }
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
    case "tracking":
      trackingPaused = command["paused"] as? Bool ?? false
    case "retarget":
      guard let next = command["target"] as? [String: Any] else { return }
      target = next
      trackingPaused = false
      updateGeometry(force: true)
    case "host_selection":
      hostSelectionLabel = (command["label"] as? String).flatMap { $0.isEmpty ? nil : $0 }
      hostSelectionLocator = command["locator"] as? [String: Any]
      if let hint = command["target_hint"] as? String { customTargetHint = hint }
      renderComposer()
    case "elements":
      elements = command["items"] as? [[String: Any]] ?? []
      viewport.needsDisplay = true
    case "blade_state":
      guard let next = BladeState(command) else { return }
      state = next
      controls = next.controls
      if let value = command["progress"] { setProgress(TurnProgress(value)) }
      if !state.chat.contains(where: { $0["thread_id"] as? String == replyThread }) {
        replyThread = nil
      }
      render()
    case "progress": setProgress(TurnProgress(command))
    case "status": showStatus(command["state"] as? String ?? "", command["message"] as? String)
    case "quit": closeHUD()
    default: break
    }
  }
  func showStatus(_ kind: String, _ message: String?) {
    let detail = message ?? ""
    working = kind == "editing"
    if kind == "error" { clearProgress() } else if !working { setProgress(nil) }
    switch kind {
    case "editing": status.stringValue = detail.isEmpty ? "Working…" : detail
    case "saved": status.stringValue = detail.isEmpty ? "Saved ✓" : detail + " ✓"
    case "error":
      status.stringValue = "Error: " + detail
      pendingError = detail
    default: status.stringValue = detail.isEmpty ? "Ready" : detail
    }
    status.textColor = kind == "error" ? .systemRed : mutedText
    status.toolTip = message
    if kind == "saved" || kind == "idle" {
      pendingPrompt = nil
      pendingError = nil
    }
    render()
  }
  func dockBlade() {
    // cocoa() is its own inverse, so it also turns visible frames into top-left rects.
    let screen = hostScreen(lastBounds, NSScreen.screens.map { cocoa($0.visibleFrame) })
    blade.setFrame(
      cocoa(bladeFrame(target: lastBounds, screen: screen, collapsed: collapsed)), display: true)
    composer.invalidateIntrinsicContentSize()
  }
  func refreshGeometry(force: Bool) {
    guard !closed, !trackingPaused else { return }
    let onscreenStack = windowSnapshot()
    let current = onscreenStack.first { ($0["window_id"] as? Int) == (target["window_id"] as? Int) }
    let isAliveOffscreen =
      current == nil && aliveWindowIDs().contains(target["window_id"] as? Int ?? 0)
    let bounds = jsonRect(current?["bounds"] ?? target["bounds"])
    let screen = hostScreen(bounds, NSScreen.screens.map { cocoa($0.visibleFrame) })
    adherence = HostAdherence.resolve(
      onscreenTarget: current, isAliveOffscreen: isAliveOffscreen,
      application: hostApplication(target["pid"] as? Int ?? 0), onscreenStack: onscreenStack,
      blade: bladeFrame(target: bounds, screen: screen, collapsed: collapsed),
      ownPID: Int(ProcessInfo.processInfo.processIdentifier),
      interacting: interactionActive, hostIsFrontmost: frontmostPID() == (target["pid"] as? Int))
    switch adherence {
    case .closed:
      closeHUD()
    case .parked:
      if let current { target = current }
      clearTransientPointing()
      setPanelsVisible(false)
    case .visible:
      if let current { target = current }
      updateGeometry(force: force)
      setPanelsVisible(true)
    }
  }
  func clearTransientPointing() {
    pointingActive = false
    overlay.ignoresMouseEvents = true
    viewport.clear()
  }
  func setPanelsVisible(_ visible: Bool) {
    if visible {
      if !overlay.isVisible { overlay.orderFrontRegardless() }
      if !blade.isVisible { blade.orderFrontRegardless() }
    } else {
      if blade.isVisible { blade.orderOut(nil) }
      if overlay.isVisible { overlay.orderOut(nil) }
    }
  }
  func activateHost() {
    if let pid = target["pid"] as? Int {
      NSRunningApplication(processIdentifier: pid_t(pid))?.activate(options: [])
    }
  }
  func raiseHostIfOccluded() {
    guard !closed, !trackingPaused, !raisingHost else { return }
    let stack = windowSnapshot()
    guard
      let current = stack.first(where: {
        ($0["window_id"] as? Int) == (target["window_id"] as? Int)
      }),
      HostAdherence.occluded(
        current, in: stack, blade: cocoa(blade.frame),
        ownPID: Int(ProcessInfo.processInfo.processIdentifier))
    else { return }
    raisingHost = true
    let typing = isTyping
    activateHost()
    if typing {
      blade.makeKeyAndOrderFront(nil)
      blade.makeFirstResponder(composer)
    }
    raisingHost = false
  }
  func observeWorkspace() {
    let center = NSWorkspace.shared.notificationCenter
    for name in [
      NSWorkspace.didActivateApplicationNotification,
      NSWorkspace.didHideApplicationNotification, NSWorkspace.didUnhideApplicationNotification,
      NSWorkspace.activeSpaceDidChangeNotification,
    ] {
      workspaceObservers.append(
        center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
          self?.refreshGeometry(force: false)
        })
    }
    keyObserver = NotificationCenter.default.addObserver(
      forName: NSWindow.didBecomeKeyNotification,
      object: blade, queue: .main
    ) { [weak self] _ in self?.raiseHostIfOccluded() }
  }
  func removeObservers() {
    for observer in workspaceObservers {
      NSWorkspace.shared.notificationCenter.removeObserver(observer)
    }
    workspaceObservers.removeAll()
    if let keyObserver { NotificationCenter.default.removeObserver(keyObserver) }
    keyObserver = nil
  }
  func updateGeometry(force: Bool) {
    let bounds = jsonRect(target["bounds"])
    if force || bounds != lastBounds {
      if force || bounds.size != lastBounds.size {
        let tree = inspectTarget(target)
        content = jsonRect(tree["content_bounds"])
      } else {
        content = content.offsetBy(
          dx: bounds.minX - lastBounds.minX, dy: bounds.minY - lastBounds.minY)
      }
      lastBounds = bounds
      positionPanels()
      emitEvent(["kind": "request_elements"])
    }
  }
  func positionPanels() {
    overlay.setFrame(cocoa(content), display: true)
    viewport.frame = CGRect(origin: .zero, size: content.size)
    dockBlade()
  }
  func closeHUD() {
    guard !closed else { return }
    closed = true
    adherence = .closed
    removeObservers()
    timer?.invalidate()
    progressTimer?.invalidate()
    inputSource?.cancel()
    for monitor in monitors { NSEvent.removeMonitor(monitor) }
    emit(["kind": "closed"])
    NSApp.terminate(nil)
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
  for owner in ["Simulator", "Device Hub", "DeviceHub", "DEVICE HUB", "simulator"] {
    try check(isSimulatorHost(owner), "simulator host: " + owner)
  }
  try check(!isSimulatorHost("Finder"), "desktop host")
  let hub = CGRect(x: 100, y: 50, width: 1100, height: 800)
  let hubPhone = CGRect(x: 600, y: 140, width: 284.5, height: 618)
  let canvas = CGRect(x: 340, y: 90, width: 850, height: 740)
  for subrole in [
    "iOSContentGroup", "tvOSContentGroup", "watchOSContentGroup",
    "xrOSContentGroup", "visionOSContentGroup", "IOSCONTENTGROUP",
  ] {
    try check(isOSContentGroup("AXGroup", subrole, frame: hubPhone, bounds: hub), subrole)
  }
  try check(
    !isOSContentGroup("AXToolbar", "iOSContentGroup", frame: hubPhone, bounds: hub),
    "OS content requires group role")
  try check(
    !isOSContentGroup("AXGroup", "canvas.screen", frame: canvas, bounds: hub),
    "canvas is not authoritative OS content")
  try check(
    !isOSContentGroup("AXGroup", "iOSContentGroup", frame: .zero, bounds: hub),
    "reject empty OS content")
  try check(
    !isOSContentGroup("AXGroup", "iOSContentGroup", frame: hubPhone, bounds: window),
    "reject OS content outside selected window")
  let hubRows: [[String: Any]] = [
    ["id": "0.0", "identifier": "TableRow.Device.UDID"],
    ["id": "0.1", "role": "AXToolbar"],
    ["id": "0.2", "subrole": "iOSContentGroup"],
    ["id": "0.2.0", "role": "AXButton"],
    ["id": "0.20", "identifier": "com.apple.devicekit.actionbar.control.home"],
  ]
  let scoped = contentHierarchy(
    hub, simulator: true, rows: hubRows, viewports: [canvas],
    osContentGroups: [("0.2", hubPhone)])
  try check(scoped.frame == hubPhone && scoped.measured, "OS content outranks hub canvas")
  try check(
    scoped.elements.compactMap { $0["id"] as? String } == ["0.2", "0.2.0"],
    "exclude sidebar, toolbar and actionbar, including path-prefix siblings")
  let legacy = contentHierarchy(
    window, simulator: true, rows: hubRows, viewports: [viewport], osContentGroups: [])
  try check(legacy.frame == viewport && legacy.elements.count == hubRows.count, "legacy viewport")
  let edgeContent = contentHierarchy(
    hub, simulator: true, rows: hubRows, viewports: [canvas], osContentGroups: [("0.2", hub)])
  try check(
    edgeContent.frame == hub && edgeContent.elements.count == 2,
    "edge-aligned OS content still excludes host chrome")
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
  let state: [String: Any] = [
    "type": "blade_state", "active_edit_count": 1,
    "chat_items": [
      [
        "kind": "thread", "thread_id": "t1", "turn_index": 0,
        "turns": [["question": "Why?", "answer": "A"]],
      ],
      ["kind": "edit_receipt", "tx_id": "tx-1", "summary": "Tightened gap", "can_undo": true],
      [
        "kind": "thread", "thread_id": "t1", "turn_index": 1,
        "turns": [["question": "And?", "answer": "B", "suggested_edit": "Use 8pt"]],
      ],
    ],
    "transactions": [
      [
        "tx_id": "tx-1", "summary": "Tightened gap", "status": "active",
        "created_at": "2026-12-20T10:00:00+00:00",
      ],
      [
        "tx_id": "tx-0", "summary": "Old", "status": "undone",
        "created_at": "2026-12-20T09:00:00+00:00",
      ],
    ],
    "checkpoints": [
      [
        "checkpoint_id": "cp-1", "number": 1, "label": "Good",
        "created_at": "2026-12-20T11:00:00+00:00",
      ]
    ],
    "original": ["available": true, "is_current": false],
    "capabilities": ["passive": false],
    "model_controls": [
      "model": "sonnet", "harness": "auto", "effort": "medium", "effort_explicit": false,
    ],
  ]
  let documentTarget: [String: Any] = [
    "window_id": 42, "pid": 99, "owner_name": "Microsoft Excel", "title": "Budget.xlsx",
    "bounds": rectJSON(window),
  ]
  let hostLocator: [String: Any] = ["sheet": "Change Log", "range": "B4:F18"]
  let hostCommand: [String: Any] = [
    "type": "host_selection", "label": "Change Log · B4:F18", "locator": hostLocator,
    "target_hint": "Whole workbook",
  ]
  func commandJSON(_ command: [String: Any]) throws -> String {
    String(data: try JSONSerialization.data(withJSONObject: command), encoding: .utf8)!
  }
  let commands: [[String: Any]] = [
    ["type": "elements", "items": [["frame": rectJSON(viewport)]]],
    ["type": "status", "state": "editing"], state, ["type": "quit"],
    ["type": "tracking", "paused": true], ["type": "tracking", "paused": false],
    ["type": "retarget", "target": documentTarget], hostCommand,
    ["type": "host_selection"], ["type": "host_selection", "label": NSNull(), "locator": NSNull()],
  ]
  for command in commands {
    let encoded = try JSONSerialization.data(withJSONObject: command)
    let decoded = try decode(String(data: encoded, encoding: .utf8)!)
    try check(decoded["type"] as? String == command["type"] as? String, "command decoding")
  }
  for key in ["window_id", "pid", "owner_name", "title", "bounds"] {
    var target = documentTarget
    target.removeValue(forKey: key)
    try check(
      (try? decode(commandJSON(["type": "retarget", "target": target]))) == nil,
      "retarget requires " + key)
  }
  for (key, value) in [
    ("window_id", true as Any), ("pid", 1.5 as Any),
    ("owner_name", 12 as Any), ("title", NSNull() as Any),
  ] {
    var target = documentTarget
    target[key] = value
    try check(
      (try? decode(commandJSON(["type": "retarget", "target": target]))) == nil,
      "retarget rejects malformed " + key)
  }
  for key in ["x", "y", "width", "height"] {
    for value: Any
      in (["width", "height"].contains(key) ? [-1, true, "10", NSNull()] : [true, "10", NSNull()])
    {
      var target = documentTarget
      var bounds = rectJSON(window).mapValues { $0 as Any }
      bounds[key] = value
      target["bounds"] = bounds
      try check(
        (try? decode(commandJSON(["type": "retarget", "target": target]))) == nil,
        "retarget rejects malformed bounds " + key)
    }
  }
  let wire = try decode(
    String(data: try JSONSerialization.data(withJSONObject: state), encoding: .utf8)!)
  guard let blade = BladeState(wire) else {
    throw NSError(
      domain: "self-test", code: 1, userInfo: [NSLocalizedDescriptionKey: "blade state"])
  }
  try check(blade.historyTitle == "History (1)", "active edit count")
  try check(BladeState().historyTitle == "History", "empty history title")
  try check(
    blade.timeline.map { ($0["checkpoint_id"] ?? $0["tx_id"]) as? String } == ["cp-1", "tx-1"],
    "timeline is newest first without undone edits")
  try check(
    blade.chat.indices.map { blade.endsThread($0) } == [false, true, true],
    "thread actions sit on the last turn")
  try check(!blade.passive && blade.original["available"] as? Bool == true, "blade capabilities")
  try check(
    clockTime("2026-12-20T15:42:07.123456+00:00", timeZone: TimeZone(identifier: "UTC")!)
      == "3:42 PM"
      && clockTime(nil) == "", "checkpoint time")
  func without(_ key: String, _ value: Any? = nil) throws -> String {
    var copy = state
    copy[key] = value
    return String(data: try JSONSerialization.data(withJSONObject: copy), encoding: .utf8)!
  }
  for bad in [
    "{\"type\":\"elements\"}", "{\"type\":\"status\",\"state\":\"unknown\"}",
    "{\"type\":\"unknown\"}", "{\"type\":\"history\",\"entries\":[]}",
    "{\"type\":\"threads\",\"items\":[]}", "{\"type\":\"blade_state\"}",
    try without("model_controls"), try without("original"),
    try without("target_hint", 12), try without("quick_start", [["only title"]]),
    try without("quick_start", [["title", "detail", "extra"]]),
    try without("quick_start", [["title", 42]]),
    "{\"type\":\"tracking\"}", "{\"type\":\"tracking\",\"paused\":1}",
    "{\"type\":\"tracking\",\"paused\":\"true\"}",
    "{\"type\":\"retarget\",\"target\":{}}",
    "{\"type\":\"host_selection\",\"label\":4}",
    "{\"type\":\"host_selection\",\"locator\":[]}",
    "{\"type\":\"host_selection\",\"target_hint\":null}",
    try without("model_controls", ["model": "gpt-2", "harness": "auto", "effort": "high"]),
    try without("chat_items", [["kind": "thread", "turns": [[String: Any]]()]]),
    try without("checkpoints", [["checkpoint_id": "cp-1"]]),
  ] {
    var rejected = false
    do { _ = try decode(bad) } catch { rejected = true }
    try check(rejected, "malformed payload rejected: " + bad)
  }

  // Docking: a 393pt iPhone frame on a 1512x944 visible display under a 38pt menu bar.
  let display = CGRect(x: 0, y: 38, width: 1512, height: 944)
  let phone = CGRect(x: 500, y: 60, width: 393, height: 852)
  try check(
    bladeFrame(target: phone, screen: display, collapsed: false)
      == CGRect(x: 901, y: 60, width: 320, height: 852), "right dock clears the bezel by 8")
  let fits = phone.offsetBy(dx: 1512 - 328 - phone.maxX, dy: 0)
  try check(
    bladeFrame(target: fits, screen: display, collapsed: false).maxX == display.maxX,
    "right dock may touch the screen edge")
  let edge = fits.offsetBy(dx: 1, dy: 0)
  let flipped = bladeFrame(target: edge, screen: display, collapsed: false)
  try check(
    flipped.minX == edge.minX - 328 && flipped.maxX == edge.minX - 8 && !flipped.intersects(edge),
    "left dock when the right overflows")
  let wide = CGRect(x: 100, y: 60, width: 1400, height: 900)
  try check(
    bladeFrame(target: wide, screen: display, collapsed: false).minX == display.minX,
    "left dock stays on screen")
  let short = CGRect(x: 500, y: 700, width: 393, height: 200)
  let raised = bladeFrame(target: short, screen: display, collapsed: false)
  try check(raised.height == 460 && raised.maxY == display.maxY, "minimum height stays visible")
  let tall = CGRect(x: 500, y: 0, width: 393, height: 1400)
  try check(
    bladeFrame(target: tall, screen: display, collapsed: false).height == display.height
      && bladeFrame(target: tall, screen: display, collapsed: false).minY == display.minY,
    "height clamps to the visible screen")
  let rightHandle = bladeFrame(target: phone, screen: display, collapsed: true)
  let leftHandle = bladeFrame(target: edge, screen: display, collapsed: true)
  try check(
    rightHandle.minX == phone.maxX + 8 && rightHandle.width == 24
      && leftHandle.maxX == edge.minX - 8, "collapsed handle keeps its side")
  let second = CGRect(x: 1512, y: 0, width: 1920, height: 1080)
  try check(
    hostScreen(phone.offsetBy(dx: 1100, dy: 0), [display, second]) == second
      && hostScreen(phone, [display, second]) == display, "target screen")

  // One pill holds all three controls.
  var controls = blade.controls
  try check(
    ModelControls().pillTitle == "Neon ⌄" && ModelControls().harness == "auto"
      && ModelControls().effort == "auto" && ModelControls().fields["effort"] is NSNull,
    "default is Neon with adaptive effort and Auto route")
  try check(controls.pillTitle == "Sonnet 5.5 ⌄", "pill names the model")
  try check(controls.fields["effort"] is NSNull, "default effort stays with the model")
  controls = controls.choosing("model:opus").choosing("route:claude")
  try check(
    controls.fields["effort"] is NSNull && controls.pillTitle == "Opus 5.5 ⌄", "model choice")
  controls = controls.choosing("effort:max")
  let menu = controls.menu(target: nil, action: nil)
  try check(
    menu.items.prefix(6).map(\.title) == [
      "Neon", "Carbon", "Opus 5.5", "Sonnet 5.5", "Astra", "Sol",
    ]
      && menu.items.suffix(2).map(\.title) == ["Effort", "Route"], "pill menu")
  func ticked(_ menu: NSMenu?) -> [String] {
    menu?.items.filter { $0.state == .on }.map(\.title) ?? []
  }
  try check(
    ticked(menu) == ["Opus 5.5"] && ticked(menu.items[7].submenu) == ["Max"]
      && ticked(menu.items[8].submenu) == ["Claude"], "nested effort and route")

  let element = Selection(
    element: ["id": "0.1", "role": "AXButton", "label": "Pay \"now\""], rect: viewport,
    isRegion: false)
  let region = Selection(
    element: [:], rect: CGRect(x: 1, y: 2, width: 30, height: 40), isRegion: true)
  let events: [(String, [String: Any], [String: String])] = [
    (
      "interact",
      BladeEvent.interact("line\nquote\"", controls: controls, selection: element, thread: nil),
      [
        "prompt": "line\nquote\"", "capture_mode": "click", "selectionLabel": "Pay \"now\"",
        "effort": "max",
      ]
    ),
    (
      "interact", BladeEvent.interact("Why?", controls: controls, selection: region, thread: "t1"),
      ["capture_mode": "marquee", "selectionLabel": "Region 30×40", "threadId": "t1"]
    ),
    (
      "apply_thread", BladeEvent.applyThread("t1", controls: controls),
      ["threadId": "t1", "model": "opus"]
    ),
    ("model_controls", BladeEvent.modelControls(controls), ["harness": "claude", "effort": "max"]),
    ("delete_thread", BladeEvent.deleteThread("t1"), ["threadId": "t1"]),
    ("undo_entry", BladeEvent.undo("tx-1"), ["tx_id": "tx-1"]),
    ("revert_to", BladeEvent.revert("original"), ["target_id": "original"]),
    ("revert_to", BladeEvent.revert("cp-1"), ["target_id": "cp-1"]),
    ("new_chat", BladeEvent.newChat, [:]),
    ("save_checkpoint", BladeEvent.saveCheckpoint, [:]),
    ("clear_host_selection", BladeEvent.clearHostSelection, [:]),
    (
      "navigate_citation", BladeEvent.navigateCitation("[Change Log!B4:F18]"),
      ["citation": "[Change Log!B4:F18]"]
    ),
    (
      "export_copy", BladeEvent.exportCopy("/a copy.xlsx"),
      ["path": "/a copy.xlsx", "source_id": "current"]
    ),
    (
      "export_copy", BladeEvent.exportCopy("/checkpoint.xlsx", sourceId: "cp-1"),
      ["path": "/checkpoint.xlsx", "source_id": "cp-1"]
    ),
  ]
  for (kind, event, expected) in events {
    let decoded =
      try JSONSerialization.jsonObject(with: JSONSerialization.data(withJSONObject: event))
      as! [String: Any]
    try check(decoded["kind"] as? String == kind, "event kind " + kind)
    for (key, value) in expected {
      try check(decoded[key] as? String == value, kind + " carries " + key)
    }
  }
  let screenWide = BladeEvent.interact("Hi", controls: controls, selection: nil, thread: nil)
  try check(
    screenWide["capture_mode"] == nil && screenWide["threadId"] == nil, "whole-screen prompt")

  // The real blade, built in a never-shown panel to exercise zero-frame startup.
  // Replace only operating-system effects. The command, geometry and UI owners execute unchanged.
  class WindowlessHUD: HUD {
    var placements: [CGRect] = []
    var panelsVisible = false
    var interacting = false
    var activations = 0
    override init(_ target: [String: Any]) {
      super.init(target)
      aliveWindowIDs = { [] }
      frontmostPID = { nil }
    }
    override var interactionActive: Bool { interacting }
    override func setPanelsVisible(_ visible: Bool) { panelsVisible = visible }
    override func activateHost() { activations += 1 }
    override func positionPanels() { placements.append(content) }
    override func closeHUD() {
      closed = true
      adherence = .closed
      removeObservers()
    }
    override func updatePointing() {}
    override func returnFocus() {}
  }
  let hud = WindowlessHUD([
    "window_id": 7, "pid": 8, "owner_name": "Simulator", "title": "Old window",
    "bounds": rectJSON(window.offsetBy(dx: 10, dy: 10)),
  ])
  hud.hostApplication = { _ in .running }
  hud.composer.stringValue = "Draft survives reload"
  hud.replyThread = "retained-thread"
  var hostEvents: [[String: Any]] = []
  hud.emitEvent = { hostEvents.append($0) }
  var snapshots = 0
  hud.windowSnapshot = {
    snapshots += 1
    return []
  }
  hud.inspectTarget = { ["content_bounds": $0["bounds"]!] }
  hud.apply(try decode(commandJSON(["type": "tracking", "paused": true])))
  hud.refreshGeometry(force: false)
  hud.refreshGeometry(force: true)
  try check(
    !hud.closed && snapshots == 0 && hud.placements.isEmpty,
    "paused tracking does not inspect or close an absent window")
  hud.apply(try decode(commandJSON(["type": "retarget", "target": documentTarget])))
  try check(
    !hud.closed && !hud.trackingPaused && hud.target["window_id"] as? Int == 42
      && hud.target["pid"] as? Int == 99 && hud.target["owner_name"] as? String == "Microsoft Excel"
      && hud.target["title"] as? String == "Budget.xlsx"
      && hud.composer.stringValue == "Draft survives reload" && hud.replyThread == "retained-thread"
      && hud.lastBounds == window && hud.content == window && hud.placements == [window],
    "retarget positions the new window without a snapshot or panel recreation")
  var movedTarget = documentTarget
  let movedBounds = window.offsetBy(dx: 50, dy: 25)
  movedTarget["bounds"] = rectJSON(movedBounds)
  hud.windowSnapshot = { [movedTarget] }
  hud.refreshGeometry(force: false)
  try check(
    hud.lastBounds == movedBounds && hud.content == movedBounds && hud.placements.count == 2,
    "tracking resumes on the retargeted window")
  hud.windowSnapshot = { [] }
  hud.refreshGeometry(force: false)
  try check(hud.closed, "unpaused missing target still closes")

  // Exercise the production lifecycle with injected OS snapshots, never ordering a window.
  let lifecycle = WindowlessHUD(documentTarget)
  lifecycle.hostApplication = { _ in .running }
  lifecycle.inspectTarget = { ["content_bounds": $0["bounds"]!] }
  lifecycle.emitEvent = { _ in }
  lifecycle.panel(lifecycle.blade)
  lifecycle.panel(lifecycle.overlay)
  try check(
    lifecycle.blade.collectionBehavior == [.fullScreenAuxiliary]
      && lifecycle.overlay.collectionBehavior == [.fullScreenAuxiliary],
    "panels do not join all Spaces")
  var adherenceReceipt: [String: String] = [:]
  var liveIDs: Set<Int> = [documentTarget["window_id"] as! Int, 12345]
  var livenessQueries = 0
  lifecycle.aliveWindowIDs = {
    livenessQueries += 1
    return liveIDs
  }
  lifecycle.frontmostPID = { 123456 }
  func transition(_ name: String, _ stack: [[String: Any]], _ expected: HostAdherence) throws {
    lifecycle.windowSnapshot = { stack }
    let queriesBefore = livenessQueries
    lifecycle.refreshGeometry(force: false)
    let targetIsPresent = stack.contains {
      ($0["window_id"] as? Int) == (lifecycle.target["window_id"] as? Int)
    }
    try check(
      livenessQueries - queriesBefore == (targetIsPresent ? 0 : 1),
      name + " queries offscreen liveness only when target is absent")
    try check(lifecycle.adherence == expected, name + " lifecycle state")
    try check(lifecycle.closed == (expected == .closed), name + " session lifetime")
    if expected != .closed {
      try check(lifecycle.panelsVisible == (expected == .visible), name + " panel visibility")
    }
    try check(
      !lifecycle.blade.isVisible && !lifecycle.overlay.isVisible, "test never shows desktop panels")
    adherenceReceipt[name] = lifecycle.adherence.rawValue
  }
  let onscreen = documentTarget
  try transition("initial", [onscreen], .visible)
  lifecycle.composer.stringValue = "Preserved draft"
  lifecycle.replyThread = "thread"
  lifecycle.pointingActive = true
  lifecycle.viewport.start = .zero
  try transition("minimized", [], .parked)
  try check(
    !lifecycle.pointingActive && lifecycle.viewport.start == nil
      && lifecycle.overlay.ignoresMouseEvents, "parking clears transient pointing")
  try transition("restored", [onscreen], .visible)
  try check(
    lifecycle.composer.stringValue == "Preserved draft" && lifecycle.replyThread == "thread",
    "parking retains draft and reply")
  lifecycle.hostApplication = { _ in .hidden }
  try transition("hidden", [onscreen], .parked)
  lifecycle.hostApplication = { _ in .running }
  try transition("unhidden", [onscreen], .visible)
  try transition("other_space", [], .parked)
  try transition("returned_space", [onscreen], .visible)
  let hostBounds = jsonRect(onscreen["bounds"])
  let hostMonitor = hostScreen(hostBounds, NSScreen.screens.map { cocoa($0.visibleFrame) })
  let dock = bladeFrame(target: hostBounds, screen: hostMonitor, collapsed: false)
  func foreign(_ bounds: CGRect, pid: Int = 123456) -> [String: Any] {
    ["window_id": 12345, "pid": pid, "bounds": rectJSON(bounds)]
  }
  let bladeOverlap = foreign(dock)
  try check(
    (bladeOverlap["window_id"] as! Int) > (onscreen["window_id"] as! Int)
      && liveIDs.contains(bladeOverlap["window_id"] as! Int),
    "newer foreign window is alive independently of compositing order")
  try transition("blade_occluded", [bladeOverlap, onscreen], .parked)
  lifecycle.frontmostPID = { onscreen["pid"] as? Int }
  try transition("host_frontmost", [bladeOverlap, onscreen], .visible)
  try transition("minimized_host_frontmost", [], .parked)
  lifecycle.hostApplication = { _ in .hidden }
  try transition("hidden_host_frontmost", [onscreen], .parked)
  lifecycle.hostApplication = { _ in .running }
  lifecycle.frontmostPID = { 123456 }
  try transition("foreign_frontmost", [bladeOverlap, onscreen], .parked)
  let halfHost = foreign(
    CGRect(
      x: hostBounds.minX, y: hostBounds.minY,
      width: hostBounds.width / 2, height: hostBounds.height))
  try transition("half_host_occluded", [halfHost, onscreen], .parked)
  let distant = foreign(
    CGRect(x: hostMonitor.maxX + 100, y: hostMonitor.minY, width: 400, height: 800))
  try transition("side_by_side", [distant, onscreen], .visible)
  try transition("foreign_behind", [onscreen, bladeOverlap], .visible)
  try transition("same_app", [foreign(dock, pid: onscreen["pid"] as! Int), onscreen], .visible)
  try transition(
    "own_panel", [foreign(dock, pid: Int(ProcessInfo.processInfo.processIdentifier)), onscreen],
    .visible)
  try transition("offscreen_foreign", [onscreen], .visible)
  // Fix the geometry independently of this machine's monitors to test the exact area boundary.
  var areaTarget = onscreen
  areaTarget["bounds"] = rectJSON(CGRect(x: 100, y: 100, width: 400, height: 600))
  let areaBlade = CGRect(x: 510, y: 100, width: 320, height: 600)
  for (name, rect, expected): (String, CGRect, HostAdherence) in [
    ("partial_overlap", CGRect(x: 100, y: 100, width: 199, height: 600), .visible),
    ("threshold_overlap", CGRect(x: 100, y: 100, width: 200, height: 600), .parked),
    ("adjacent_app", CGRect(x: 850, y: 100, width: 400, height: 600), .visible),
    ("blade_only_overlap", CGRect(x: 700, y: 100, width: 400, height: 600), .parked),
  ] {
    let result = HostAdherence.resolve(
      onscreenTarget: areaTarget, isAliveOffscreen: false, application: .running,
      onscreenStack: [foreign(rect), areaTarget], blade: areaBlade, ownPID: 1, interacting: false)
    try check(result == expected, name + " exact occlusion geometry")
    adherenceReceipt[name] = result.rawValue
  }
  lifecycle.interacting = true
  try transition("interacting", [bladeOverlap, onscreen], .visible)
  try transition("minimized_while_interacting", [], .parked)
  lifecycle.interacting = false
  lifecycle.windowSnapshot = { [foreign(hostBounds), onscreen] }
  lifecycle.raiseHostIfOccluded()
  try check(lifecycle.activations == 1, "focusing Glass raises an occluded host")
  lifecycle.windowSnapshot = { [distant, onscreen] }
  lifecycle.raiseHostIfOccluded()
  try check(lifecycle.activations == 1, "side-by-side app does not activate the host")
  lifecycle.observeWorkspace()
  try check(
    lifecycle.workspaceObservers.count == 4 && lifecycle.keyObserver != nil,
    "workspace and key transitions are observed")
  lifecycle.windowSnapshot = { [] }
  NSWorkspace.shared.notificationCenter.post(
    name: NSWorkspace.activeSpaceDidChangeNotification, object: nil)
  try check(lifecycle.adherence == .parked, "workspace notification immediately refreshes")
  liveIDs.remove(onscreen["window_id"] as! Int)
  try transition("closed", [], .closed)
  try check(
    lifecycle.workspaceObservers.isEmpty && lifecycle.keyObserver == nil, "close removes observers")
  lifecycle.closed = false
  lifecycle.hostApplication = { _ in .terminated }
  try transition("terminated", [onscreen], .closed)
  lifecycle.closed = false
  liveIDs.insert(onscreen["window_id"] as! Int)
  try transition("terminated_offscreen", [], .closed)
  hud.closed = false
  hud.composer.stringValue = ""
  hud.replyThread = nil
  hostEvents.removeAll()
  let surface = hud.buildBlade()
  let panel = hud.blade
  try check(panel.frame.height == 0, "startup panel has a zero frame")
  panel.contentView = surface
  hud.handle.isHidden = true
  func all<T: NSView>(_ type: T.Type, in view: NSView) -> [T] {
    ((view as? T).map { [$0] } ?? []) + view.subviews.flatMap { all(type, in: $0) }
  }
  func shown(in view: NSView) -> [String] {
    all(NSTextField.self, in: view).filter { !$0.isHiddenOrHasHiddenAncestor }.map(\.stringValue)
      + all(ActionButton.self, in: view).filter { !$0.isHiddenOrHasHiddenAncestor }.map(\.title)
  }
  func draw() {
    hud.render()
    surface.layoutSubtreeIfNeeded()
  }
  draw()
  try check(
    hud.composer.window === panel && hud.composer.intrinsicContentSize.height >= 22,
    "attached zero-frame composer retains a line of text")
  panel.setFrame(CGRect(x: 0, y: 0, width: Blade.width, height: 800), display: false)
  hud.composer.invalidateIntrinsicContentSize()
  surface.layoutSubtreeIfNeeded()
  try check(
    hud.composer.frame.height >= 22 && hud.composer.frame.width >= 200
      && hud.composerRow.frame.height >= 38
      && hud.send.frame.width >= 18 && hud.send.frame.height >= 18
      && !hud.composerRow.isHiddenOrHasHiddenAncestor && !panel.isVisible,
    "zero-to-800pt startup preserves the visible composer and send button offscreen")
  let composerLayout = [
    "field": rectJSON(hud.composer.frame), "platter": rectJSON(hud.composerRow.frame),
    "send": rectJSON(hud.send.frame),
  ]
  hud.composer.stringValue = String(repeating: "A wrapped composer line.\n", count: 100)
  for height: CGFloat in [120, Blade.minHeight, 800] {
    panel.setFrame(CGRect(x: 0, y: 0, width: Blade.width, height: height), display: false)
    hud.composer.invalidateIntrinsicContentSize()
    try check(
      hud.composer.intrinsicContentSize.height == max(Blade.minHeight, height) * 0.4,
      "multiline composer cap follows the panel height with a minimum floor")
  }
  surface.layoutSubtreeIfNeeded()
  try check(hud.composer.frame.height == 320, "long composer fills the 800pt panel cap")
  let previousBounds = hud.lastBounds
  hud.lastBounds.size.height = 600
  hud.dockBlade()
  surface.layoutSubtreeIfNeeded()
  try check(
    hud.composer.frame.height == max(Blade.minHeight, panel.frame.height) * 0.4
      && hud.composer.frame.height < 320 && !panel.isVisible,
    "production docking invalidates the cached multiline height without showing the panel")
  hud.lastBounds = previousBounds
  hud.composer.stringValue = ""
  panel.setFrame(CGRect(x: 0, y: 0, width: Blade.width, height: 600), display: false)
  hud.composer.invalidateIntrinsicContentSize()
  draw()
  func savePreview(_ suffix: String = "") throws {
    guard let base = ProcessInfo.processInfo.environment["AGENT_DO_APP_GLASS_PREVIEW_PNG"] else {
      return
    }
    let path = base + suffix
    guard
      let context = CGContext(
        data: nil, width: Int(surface.bounds.width * 2), height: Int(surface.bounds.height * 2),
        bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
    else { throw NSError(domain: "preview-context", code: 1) }
    context.scaleBy(x: 2, y: 2)
    context.setFillColor(CGColor(srgbRed: 1, green: 1, blue: 1, alpha: 1))
    context.fill(surface.bounds)
    // Composite the real scrim and page over white in place of behind-window material.
    for view in surface.subviews where !view.isHidden {
      guard
        let bitmap = NSBitmapImageRep(
          bitmapDataPlanes: nil, pixelsWide: Int(view.bounds.width * 2),
          pixelsHigh: Int(view.bounds.height * 2), bitsPerSample: 8, samplesPerPixel: 4,
          hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
          bytesPerRow: 0, bitsPerPixel: 0),
        let srgb = bitmap.retagging(with: .sRGB)
      else { throw NSError(domain: "preview-bitmap", code: 1) }
      srgb.size = view.bounds.size
      view.cacheDisplay(in: view.bounds, to: srgb)
      guard let image = srgb.cgImage else { throw NSError(domain: "preview-content", code: 1) }
      context.draw(image, in: view.frame)
    }
    guard let image = context.makeImage(),
      let png = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:])
    else { throw NSError(domain: "preview-png", code: 1) }
    try png.write(to: URL(fileURLWithPath: path), options: .atomic)
  }
  try savePreview()
  let scrim = surface.subviews.first!
  try check(
    scrim.identifier?.rawValue == "glass-scrim" && scrim.frame == surface.bounds
      && surface.subviews.last === hud.handle, "full-frame scrim behind page and handle")
  try check(
    panelScrim.alphaComponent == 0.5 && footerFill.alphaComponent == 0.76,
    "outer glass transmits light and footer retains a dark core")
  try check(
    hud.status.superview === hud.footer && hud.chipRow.superview === hud.footer
      && hud.composerRow.superview === hud.footer, "footer dock owns all footer text")
  // WCAG 2.1 relative luminance, after source-over compositing actual view fills.
  // White is the brightest possible backing, independent of the system material.
  func over(_ foreground: NSColor, _ background: NSColor) -> NSColor {
    let f = foreground.usingColorSpace(.sRGB)!
    let b = background.usingColorSpace(.sRGB)!
    let a = f.alphaComponent
    return NSColor(
      srgbRed: f.redComponent * a + b.redComponent * (1 - a),
      green: f.greenComponent * a + b.greenComponent * (1 - a),
      blue: f.blueComponent * a + b.blueComponent * (1 - a), alpha: 1)
  }
  func luminance(_ color: NSColor) -> CGFloat {
    let c = color.usingColorSpace(.sRGB)!
    func linear(_ v: CGFloat) -> CGFloat {
      v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4)
    }
    return 0.2126 * linear(c.redComponent) + 0.7152 * linear(c.greenComponent)
      + 0.0722 * linear(c.blueComponent)
  }
  var contrast: [String: CGFloat] = [:]
  func measure(
    _ name: String, _ field: NSTextField, minimum: CGFloat,
    foreground: NSColor? = nil
  ) throws {
    var layers: [NSColor] = []
    if field.drawsBackground { layers.append(field.backgroundColor!) }
    var current: NSView? = field
    while let view = current, view !== surface {
      if let color = view.layer?.backgroundColor, let fill = NSColor(cgColor: color) {
        layers.append(fill)
      }
      current = view.superview
    }
    let backing = over(NSColor(cgColor: scrim.layer!.backgroundColor!)!, .white)
    let background = layers.reversed().reduce(backing) { over($1, $0) }
    let ink = over(foreground ?? field.textColor!, background)
    let a = luminance(ink)
    let b = luminance(background)
    let ratio = (max(a, b) + 0.05) / (min(a, b) + 0.05)
    contrast[name] = ratio
    try check(ratio >= minimum, "over-white contrast \(name): \(ratio) < \(minimum)")
  }
  try measure("panel_muted", hud.status, minimum: 4.5)
  try measure(
    "guide_muted",
    all(NSTextField.self, in: hud.stream).first {
      $0.textColor == mutedText
    }!, minimum: 4.5)
  try measure("composer", hud.composer, minimum: 7)
  try measure(
    "placeholder", hud.composer, minimum: 4.5,
    foreground: hud.composer.placeholderAttributedString!.attribute(
      .foregroundColor, at: 0, effectiveRange: nil) as? NSColor)
  let mastheads = all(Masthead.self, in: surface)
  try check(
    mastheads.count == 1 && mastheads[0].frame.height == 46
      && mastheads[0].frame.width == Blade.width, "one full-width brand bar")
  let brandBar = shown(in: mastheads[0])
  try check(
    ["agent-do glass", "Neon ⌄", "›"].allSatisfy(brandBar.contains), "agent-do glass brand bar")
  try check(!all(NSImageView.self, in: mastheads[0]).compactMap(\.image).isEmpty, "brand mark")
  for bar in [mastheads[0], hud.tabs.superview!] {
    try check(
      all(NSControl.self, in: bar).filter { !$0.isHiddenOrHasHiddenAncestor }.allSatisfy {
        bar.bounds.contains($0.convert($0.bounds, to: bar))
          && $0.frame.width >= $0.fittingSize.width - 1
      }, "both header rows fit the blade")
  }
  try check(
    hud.tabs.label(forSegment: 0) == "Ask & Edit" && hud.tabs.label(forSegment: 1) == "History",
    "tab labels")
  func visible(_ titles: [String]) -> Bool { titles.allSatisfy(shown(in: surface).contains) }
  try check(visible(["⊕", "+ New"]) && !visible(["+ Save"]), "Ask & Edit actions")
  try check(
    visible(Blade.quickStart.flatMap { [$0.0, $0.1] })
      && visible(["Target", "Ask", "Edit live"])
      && Blade.quickStart[0].1.contains("⌥-drag")
      && Blade.quickStart[2].1.contains("live in source"),
    "empty state teaches ⌥-drag and live edits")
  try check(
    visible(["Whole view · Hold ⌥ to click or ⌥-drag an area"]) && hud.chipClear.isHidden,
    "unselected target hint")
  try check(
    hud.composer.placeholderAttributedString?.string == "Ask a question or describe a live edit…",
    "placeholder")
  var documentState = state
  documentState["chat_items"] = [[String: Any]]()
  documentState["target_hint"] = "Whole document"
  documentState["quick_start"] = [["Select cells", "Select a range in your workbook."]]
  hud.apply(try decode(commandJSON(documentState)))
  draw()
  try check(
    visible(["Select cells", "Select a range in your workbook.", "Whole document"])
      && !visible(["Edit live"]), "document-aware guide and target hint")
  hud.apply(try decode(commandJSON(hostCommand)))
  draw()
  try check(
    visible(["Change Log · B4:F18"]) && !hud.chipClear.isHidden
      && hud.chipLabel.textColor == glassBlue
      && hud.chipRow.layer?.backgroundColor == selectionFill.cgColor
      && hud.chipRow.layer?.borderWidth == 1, "host target chip is active cyan")
  for prompt in ["Explain this range", "And the totals?"] {
    hud.composer.stringValue = prompt
    hud.submit()
    let event = hostEvents.last!
    try check(
      event["kind"] as? String == "interact"
        && (event["host_selection"] as? [String: String]) == (hostLocator as? [String: String])
        && event["selectionLabel"] as? String == "Change Log · B4:F18"
        && hud.hostSelectionLabel == "Change Log · B4:F18" && hud.hostSelectionLocator != nil,
      "submit retains and sends the host selection")
    hud.showStatus("idle", nil)
  }
  hud.selection = region
  draw()
  try measure("selection", hud.chipLabel, minimum: 4.5)
  try check(
    visible(["Selection: Region 30×40"]) && !visible([Blade.targetHint])
      && !hud.chipClear.isHidden, "selected target chip")
  hud.selection = nil
  hud.replyThread = "t1"
  draw()
  try check(visible(["Replying to this thread"]) && !hud.chipClear.isHidden, "reply target chip")
  let manualEvent = BladeEvent.interact(
    "Manual", controls: controls, selection: region,
    thread: nil, hostLocator: hostLocator, hostLabel: "Host")
  try check(
    manualEvent["host_selection"] == nil && manualEvent["capture_mode"] as? String == "marquee",
    "manual selection overrides host locator")
  hud.chipClear.performClick(nil)
  try check(
    hud.replyThread == nil && hud.hostSelectionLabel != nil,
    "clearing reply retains the host selection")
  hud.chipClear.performClick(nil)
  try check(
    hud.hostSelectionLabel == nil && hud.hostSelectionLocator == nil
      && hud.chipClear.isHidden && hud.chipLabel.stringValue == "Whole workbook"
      && hostEvents.last?["kind"] as? String == "clear_host_selection", "chip clears host scope")
  hud.apply(try decode(commandJSON(hostCommand)))
  hud.escape()
  try check(
    hud.hostSelectionLabel == nil && hostEvents.last?["kind"] as? String == "clear_host_selection",
    "Escape clears host scope")
  for command: [String: Any] in [
    ["type": "host_selection", "label": "", "locator": NSNull()],
    ["type": "host_selection", "label": NSNull()], ["type": "host_selection"],
  ] {
    hud.apply(try decode(commandJSON(command)))
    try check(
      hud.hostSelectionLabel == nil && hud.hostSelectionLocator == nil && hud.chipClear.isHidden,
      "empty, null and omitted host selection clear the chip")
  }
  let whole = BladeEvent.interact(
    "Whole", controls: controls, selection: nil, thread: nil,
    hostLocator: hud.hostSelectionLocator, hostLabel: hud.hostSelectionLabel)
  try check(
    whole["host_selection"] == nil && whole["selectionLabel"] == nil,
    "cleared host selection submits whole-document scope")
  hud.customTargetHint = nil
  hud.state = BladeState()
  hud.replyThread = nil
  hud.pendingPrompt = "Why?"
  draw()
  try check(!visible(["Edit live"]), "a pending turn replaces the quick start")
  hud.pendingPrompt = nil
  hud.state = blade
  var citationItem = hud.state.chat[0]
  let citations = [
    "[Change Log!B4:F18]", "", "[Budget!A1]", String(repeating: "Long locator ", count: 12),
  ]
  citationItem["turns"] = [["question": "Why?", "answer": "A", "citations": citations]]
  hud.state.chat[0] = citationItem
  draw()
  let citationButtons = all(ActionButton.self, in: hud.stream).filter {
    citations.contains($0.title)
  }
  try check(
    citationButtons.count == 3 && !citationButtons.contains(where: { $0.title.isEmpty }),
    "non-empty citations render as buttons")
  for button in citationButtons {
    button.performClick(nil)
    try check(
      hostEvents.last?["kind"] as? String == "navigate_citation"
        && hostEvents.last?["citation"] as? String == button.title,
      "citation click sends exact locator")
    try check(
      button.frame.width <= Blade.width - 2 * Blade.inset - 20,
      "citation pills fit the stream")
  }
  let savedChat = hud.state.chat
  let mechanicsText = "The total adds the selected rows, then compares the result with the budget."
  var mechanicsItem = citationItem
  mechanicsItem["turn_index"] = 7
  func mechanicsCommand(_ detail: Any?, _ open: Any?) -> [String: Any] {
    var turn: [String: Any] = [
      "question": "Why?", "answer": "The total is within budget.", "citations": ["[Budget!A1]"],
    ]
    turn["mechanics"] = detail
    turn["mechanics_open"] = open
    var item = mechanicsItem
    item["turns"] = [turn]
    var command = wire
    command["chat_items"] = [item]
    return command
  }
  for (detail, open): (Any?, Any?) in [
    (nil, nil), (NSNull(), NSNull()), (mechanicsText, false), (mechanicsText, true),
  ] {
    try check(
      BladeState(try decode(commandJSON(mechanicsCommand(detail, open)))) != nil,
      "legacy, null and typed mechanics fields are accepted")
  }
  for (detail, open): (Any?, Any?) in [(12, false), (mechanicsText, "true"), (mechanicsText, 1)] {
    try check(
      (try? decode(commandJSON(mechanicsCommand(detail, open)))) == nil,
      "malformed mechanics fields are rejected")
  }
  func drawers() -> [ActionButton] {
    all(ActionButton.self, in: hud.stream).filter { $0.toolTip == "How it works" }
  }
  func mechanicsFields() -> [NSTextField] {
    all(NSTextField.self, in: hud.stream).filter { $0.stringValue == mechanicsText }
  }
  var mechanicsReceipt: [String: Any] = [:]
  hud.apply(try decode(commandJSON(mechanicsCommand(mechanicsText, false))))
  draw()
  try check(
    drawers().map(\.title) == ["▸ How it works"] && mechanicsFields().isEmpty,
    "mechanics starts collapsed")
  mechanicsReceipt["collapsed_title"] = drawers().first!.title
  try savePreview(".mechanics-collapsed.png")
  drawers().first!.performClick(nil)
  draw()
  try check(
    drawers().map(\.title) == ["▾ How it works"] && mechanicsFields().count == 1,
    "toggle expands the mechanics drawer")
  let detail = mechanicsFields().first!
  let prose = all(NSTextField.self, in: hud.stream).first {
    $0.stringValue == "The total is within budget."
  }!
  try check(detail.isSelectable && prose.isSelectable, "answer and mechanics support copying")
  try check(
    detail.frame.width > 100 && detail.frame.height > 0
      && detail.superview!.frame.width <= hud.stream.frame.width - 20,
    "mechanics inset fits the answer card")
  mechanicsReceipt["expanded_title"] = drawers().first!.title
  mechanicsReceipt["answer_selectable"] = prose.isSelectable
  mechanicsReceipt["mechanics_selectable"] = detail.isSelectable
  mechanicsReceipt["detail_frame"] = rectJSON(detail.frame)
  try savePreview(".mechanics-expanded.png")
  hud.apply(try decode(commandJSON(mechanicsCommand(mechanicsText, false))))
  draw()
  try check(mechanicsFields().count == 1, "local expansion survives blade state refresh")
  mechanicsReceipt["retained_after_update"] = mechanicsFields().count == 1
  drawers().first!.performClick(nil)
  hud.apply(try decode(commandJSON(mechanicsCommand(mechanicsText, true))))
  draw()
  try check(mechanicsFields().isEmpty, "local collapse overrides subsequent wire default")
  mechanicsReceipt["collapse_overrides_default"] = mechanicsFields().isEmpty
  mechanicsItem["turn_index"] = 8
  hud.apply(try decode(commandJSON(mechanicsCommand(mechanicsText, true))))
  draw()
  try check(mechanicsFields().count == 1, "new turn honors expanded default independently")
  mechanicsReceipt["default_expanded"] = mechanicsFields().count == 1
  for empty: Any? in [nil, "", " \n\t", NSNull()] {
    hud.apply(try decode(commandJSON(mechanicsCommand(empty, true))))
    draw()
    try check(drawers().isEmpty && mechanicsFields().isEmpty, "empty mechanics has no drawer")
  }
  mechanicsReceipt["empty_drawer_count"] = drawers().count
  hud.state.chat = savedChat
  draw()
  try measure(
    "panel_primary",
    all(NSTextField.self, in: hud.stream).first {
      $0.textColor == .white && $0.superview?.layer?.backgroundColor == answerFill.cgColor
    }!, minimum: 7)
  try measure("prompt", all(NSTextField.self, in: hud.stream).first!, minimum: 7)
  try measure(
    "receipt",
    all(NSTextField.self, in: hud.stream).first {
      $0.textColor == receiptGreen
    }!, minimum: 9)
  try check(!visible(["Apply Edit →"]), "Q&A never suggests an edit button")
  try check(!visible(["Edit live"]), "a conversation replaces the quick start")
  try check(
    ModelControls.efforts.first?.0 == "auto"
      && controls.choosing("effort:auto").fields["effort"] as? String == "auto",
    "explicit adaptive effort")
  hud.beginProgress()
  draw()
  try check(
    visible(["Reading selection and context", "Analyzing request"])
      && !visible(["Verifying changes"]) && !visible(["Saving checkpoint"])
      && !all(NSProgressIndicator.self, in: surface).isEmpty
      && all(BossBattleView.self, in: surface).isEmpty, "normal checklist, no boss")
  try measure(
    "progress_primary",
    all(NSTextField.self, in: hud.stream).first {
      $0.stringValue == "Reading selection and context"
    }!, minimum: 7)
  try measure(
    "progress_muted",
    all(NSTextField.self, in: hud.stream).first {
      $0.stringValue == "Analyzing request"
    }!, minimum: 4.5)
  try check(TurnProgress.optimistic.thought.isEmpty, "optimistic thought is empty")
  try check(
    all(NSTextField.self, in: surface).filter { $0.stringValue == "Reading selection and context" }
      .count == 1,
    "active checklist label appears once")
  try check(
    (hud.progressTime.superview as? NSStackView)?.arrangedSubviews.last === hud.progressTime
      && hud.progressTime.superview?.subviews.contains(where: {
        ($0 as? NSTextField)?.stringValue == "Reading selection and context"
      }) == true, "timer belongs to active row")
  try check(
    BossBattleView.sprites.count == BossBattleView.spriteKeys.count
      && BossBattleView.frames["prism-hero"]?.count == 4,
    "all manifest sprite assets decode and frame strips crop")
  for key in BossBattleView.spriteKeys {
    try check(
      BossBattleView.frames[key]?.count == (key.hasSuffix("-bg") ? 1 : 4),
      "decoded frames: " + key)
  }
  let bossCommand: [String: Any] = [
    "type": "progress", "active": true, "elapsed_ms": 12000.0,
    "boss_mode": true, "boss_name": "Line-Wrap Hydra", "boss_hp": 0.4,
    "thought": "Checking line wrapping",
    "steps": [
      ["id": "locate", "label": "Locked target", "state": "done"],
      ["id": "think", "label": "Drafting response", "state": "active"],
    ],
  ]
  let progressWire = String(
    data: try JSONSerialization.data(withJSONObject: bossCommand), encoding: .utf8)!
  hud.apply(try decode(progressWire))
  draw()
  try check(
    visible(["LINE-WRAP HYDRA", "Checking line wrapping", "✓"])
      && all(BossBattleView.self, in: surface).count == 1
      && hud.bossBattle.health == 0.4, "boss reveal and HP")
  try check(hud.bossBattle.bossKey == "boss-hydra", "boss name selects hydra sprite")
  try check(
    (hud.bossBattle.superview as? NSStackView)?.arrangedSubviews.first === hud.bossBattle,
    "arena precedes checklist")
  var duplicateThought = bossCommand
  duplicateThought["thought"] = "Drafting response"
  hud.apply(duplicateThought)
  draw()
  try check(
    all(NSTextField.self, in: surface).filter { $0.stringValue == "Drafting response" }.count == 1,
    "thought matching a step is hidden")
  for (name, key) in [
    ("Slop Wyrm", "boss-wyrm"), ("Formula Lich", "boss-lich"),
    ("Drift Specter", "boss-specter"), ("Layout Golem", "boss-golem"),
  ] {
    var command = bossCommand
    command["boss_name"] = name
    hud.bossBattle.update(TurnProgress(command)!)
    try check(hud.bossBattle.bossKey == key, "boss sprite mapping: " + name)
  }
  let manifestURL = BossBattleView.directory.appendingPathComponent("sprites.json")
  let manifest =
    try JSONSerialization.jsonObject(with: Data(contentsOf: manifestURL)) as! [String: Any]
  let scenes = manifest["processes"] as! [String: [String: String]]
  try check(scenes.count == 13, "all 13 canonical scenes")
  try check(
    (manifest["reading_scenes"] as? [String: Any])?.count == 13,
    "all 13 canonical reading scenes")
  try check(
    Set(BossBattleView.sprites.keys) == Set((manifest["assets"] as! [String: Any]).keys),
    "every manifest asset decodes")
  for (process, scene) in scenes {
    var command = bossCommand
    for (wire, field) in [
      ("scene_family", "family"), ("scene_completion", "completion"),
      ("backdrop_asset", "backdrop"), ("actor_asset", "actor"),
      ("mote_asset", "mote"), ("prop_asset", "prop"), ("gauge_mode", "gauge_mode"),
    ] {
      command[wire] = scene[field]!
    }
    let filling = scene["gauge_mode"] == "fill"
    command["boss_hp"] = filling ? 0.0 : 1.0
    hud.bossBattle.update(TurnProgress(command)!)
    try check(
      !hud.bossBattle.victory && hud.bossBattle.filling == filling,
      "scene begins unfinished: " + process)
    try check(
      hud.bossBattle.backdropKey == scene["backdrop"]
        && hud.bossBattle.actorKey == scene["actor"] && hud.bossBattle.moteKey == scene["mote"]
        && hud.bossBattle.bossKey == scene["prop"], "scene assets: " + process)
    command["boss_hp"] = 0.5
    hud.bossBattle.update(TurnProgress(command)!)
    if filling {
      for (phase, frame) in [(0, 0), (1, 1), (2, 2), (3, 0)] {
        hud.bossBattle.tick(now: Double(phase) * 0.12 + 0.01, reducedMotion: false)
        try check(
          hud.bossBattle.foeFrame == frame && hud.bossBattle.recoil == 0
            && hud.bossBattle.propAlpha == 1, "bright fill loop without recoil: " + process)
      }
      hud.bossBattle.tick(reducedMotion: true)
      try check(
        hud.bossBattle.foeFrame == 0 && hud.bossBattle.travel == 0.5,
        "fill reduced motion: " + process)
    }
    for completeBySteps in [false, true] {
      command["boss_hp"] = completeBySteps ? 0.5 : (filling ? 1.0 : 0.0)
      command["steps"] =
        completeBySteps
        ? [["id": "done", "label": "Complete", "state": "done"]] : bossCommand["steps"]
      hud.bossBattle.update(TurnProgress(command)!)
      try check(
        hud.bossBattle.victory && hud.bossBattle.foeFrame == 3
          && hud.bossBattle.health == (filling ? 1 : 0)
          && hud.bossBattle.propAlpha == (filling ? 1 : 0.28)
          && hud.bossBattle.name.stringValue == scene["completion"], "completion: " + process)
    }
  }
  hud.bossBattle.reset()
  hud.bossBattle.update(TurnProgress(bossCommand)!)
  for (phase, hero, foe) in [(0, 0, 0), (1, 0, 1), (2, 1, 0), (3, 2, 2)] {
    hud.bossBattle.tick(now: Double(phase) * 0.12 + 0.01, reducedMotion: false)
    try check(
      hud.bossBattle.heroFrame == hero && hud.bossBattle.foeFrame == foe, "combat frame loop")
  }
  var hit = bossCommand
  hit["boss_hp"] = 0.2
  hud.bossBattle.update(TurnProgress(hit)!)
  hud.bossBattle.tick(reducedMotion: false)
  try check(hud.bossBattle.foeFrame == 3, "HP drop recoils")
  hud.bossBattle.tick(now: 1, reducedMotion: true)
  try check(
    hud.bossBattle.heroFrame == 0 && hud.bossBattle.foeFrame == 0 && hud.bossBattle.travel == 0.5,
    "reduced motion freezes combat")
  var won = bossCommand
  won["boss_hp"] = 0.0
  won["steps"] = [["id": "done", "label": "Saved checkpoint", "state": "done"]]
  hud.apply(won)
  draw()
  try check(
    hud.bossBattle.victory && hud.bossBattle.heroFrame == 3 && hud.bossBattle.foeFrame == 3,
    "victory and defeated frames")
  try check(
    hud.progressTime.superview?.subviews.contains(where: {
      ($0 as? NSTextField)?.stringValue == "Saved checkpoint"
    }) == true, "timer moves to final row without an active step")
  var finished = bossCommand
  finished["active"] = false
  hud.apply(finished)
  draw()
  let deadline = hud.progressCompletionUntil!
  try check(
    hud.progress?.active == false && hud.bossBattle.victory,
    "completion holds the final pose")
  try check(
    abs(deadline - ProcessInfo.processInfo.systemUptime - 1.25) < 0.1,
    "completion holds for 1.25 seconds")
  hud.apply(finished)
  hud.showStatus("saved", "Done")
  try check(hud.progressCompletionUntil == deadline, "refresh does not reset the hold")
  hud.advanceProgress(now: deadline - 0.01)
  try check(hud.progress != nil, "completion remains before deadline")
  hud.advanceProgress(now: deadline)
  draw()
  try check(
    hud.progress == nil && hud.progressTimer == nil
      && all(BossBattleView.self, in: surface).isEmpty, "deadline dismisses progress")
  hud.apply(finished)
  hud.beginProgress()
  hud.advanceProgress(now: deadline + 10)
  try check(hud.progress?.active == true, "old deadline cannot dismiss a new turn")
  var failed = finished
  failed["failed"] = true
  hud.apply(failed)
  try check(hud.progress == nil, "failed terminal progress never celebrates")
  hud.beginProgress()
  hud.showStatus("error", "Stopped")
  draw()
  try check(hud.progress == nil && hud.progressTimer == nil, "failure dismisses progress")
  hud.tabs.selectedSegment = 1
  draw()
  try check(
    hud.tabs.label(forSegment: 1) == "History (1)" && visible(["+ Save", "Export…"])
      && !visible(["+ New"]) && !visible(["⊕"]) && !visible([Blade.targetHint]),
    "History actions")
  try measure(
    "checkpoint",
    all(NSTextField.self, in: hud.stream).first {
      $0.textColor == checkpointGold
    }!, minimum: 7)
  let bar = hud.tabs.superview!
  try check(
    all(NSControl.self, in: bar).filter { !$0.isHiddenOrHasHiddenAncestor }.allSatisfy {
      bar.bounds.contains($0.convert($0.bounds, to: bar))
        && $0.frame.width >= $0.fittingSize.width - 1
    }, "History header including Export fits without clipping")
  hud.working = true
  draw()
  try check(
    !hud.exportButton.isEnabled && !hud.checkpointButton.isEnabled, "working disables export")
  hud.working = false
  draw()
  try check(hud.exportButton.isEnabled, "idle enables export")
  hostEvents.append(BladeEvent.exportCopy("/a copy.xlsx"))
  emit([
    "ok": true, "over_white_contrast": contrast, "host_protocol_events": hostEvents,
    "composer_layout": composerLayout,
    "adherence": adherenceReceipt, "mechanics": mechanicsReceipt,
    "host_protocol": ["tracking", "retarget", "host_selection", "hints", "citations", "export"],
  ])
}
do {
  if arguments.contains("--self-test") {
    try selfTest()
  } else if arguments.contains("--validate-commands") {
    var count = 0
    while let line = readLine() {
      _ = try decode(line)
      count += 1
    }
    emit(["ok": true, "commands": count])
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
