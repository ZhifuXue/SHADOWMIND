// SHADOWMIND Native macOS Accessibility & Quartz Bridge (Zero external dependencies)
// Compiled on macOS via: swiftc -O swift/MacBridge.swift -o ~/.shadowmind/bin/shadowmind-macbridge
// Provides sub-30ms non-intrusive Accessibility UI snapshots, Quartz mouse/keyboard events,
// and native confirmation dialogs without stealing focus during passive observation.

import Foundation
import AppKit
import ApplicationServices
import CoreGraphics

func toJSON(_ obj: Any) -> String {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
          let str = String(data: data, encoding: .utf8) else {
        return "{}"
    }
    return str
}

func axString(_ elem: AXUIElement, _ attr: String) -> String {
    var val: AnyObject?
    let err = AXUIElementCopyAttributeValue(elem, attr as CFString, &val)
    if err == .success, let s = val as? String {
        return s.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    return ""
}

func axRect(_ elem: AXUIElement) -> [String: Int]? {
    var posVal: AnyObject?
    var sizeVal: AnyObject?
    guard AXUIElementCopyAttributeValue(elem, kAXPositionAttribute as CFString, &posVal) == .success,
          AXUIElementCopyAttributeValue(elem, kAXSizeAttribute as CFString, &sizeVal) == .success else {
        return nil
    }
    var pt = CGPoint.zero
    var sz = CGSize.zero
    if let p = posVal, CFGetTypeID(p) == AXValueGetTypeID() {
        AXValueGetValue(p as! AXValue, .cgPoint, &pt)
    }
    if let s = sizeVal, CFGetTypeID(s) == AXValueGetTypeID() {
        AXValueGetValue(s as! AXValue, .cgSize, &sz)
    }
    if sz.width <= 0 || sz.height <= 0 { return nil }
    return ["x": Int(pt.x), "y": Int(pt.y), "w": Int(sz.width), "h": Int(sz.height)]
}

func cmdFrontmost() {
    guard let app = NSWorkspace.shared.frontmostApplication else {
        print(toJSON(["ok": false, "error": "no_frontmost_app"]))
        return
    }
    let pid = app.processIdentifier
    let appElem = AXUIElementCreateApplication(pid)
    var winVal: AnyObject?
    var title = ""
    if AXUIElementCopyAttributeValue(appElem, kAXFocusedWindowAttribute as CFString, &winVal) == .success,
       let win = winVal {
        title = axString(win as! AXUIElement, kAXTitleAttribute)
    }
    let idle = CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: .null)
    print(toJSON([
        "ok": true,
        "app": app.localizedName ?? "",
        "bundleId": app.bundleIdentifier ?? "",
        "pid": Int(pid),
        "title": title,
        "idleSeconds": Int(idle),
        "axTrusted": AXIsProcessTrusted()
    ]))
}

func collectNodes(_ elem: AXUIElement, depth: Int, maxDepth: Int, maxNodes: Int, out: inout [[String: Any]]) {
    if out.count >= maxNodes || depth > maxDepth { return }
    let role = axString(elem, kAXRoleAttribute)
    let title = axString(elem, kAXTitleAttribute)
    let desc = axString(elem, kAXDescriptionAttribute)
    let val = axString(elem, kAXValueAttribute)
    let rect = axRect(elem)

    let label = !title.isEmpty ? title : (!desc.isEmpty ? desc : String(val.prefix(120)))
    let interestingRoles: Set<String> = [
        "AXButton", "AXTextField", "AXTextArea", "AXStaticText",
        "AXMenuItem", "AXLink", "AXTabGroup", "AXRadioButton",
        "AXCheckBox", "AXPopUpButton", "AXCell", "AXRow", "AXGroup", "AXWindow"
    ]
    if !label.isEmpty && (interestingRoles.contains(role) || depth <= 2) {
        var node: [String: Any] = ["role": role, "label": String(label.prefix(140))]
        if let r = rect { node["bounds"] = r }
        out.append(node)
    }

    var childrenVal: AnyObject?
    if AXUIElementCopyAttributeValue(elem, kAXChildrenAttribute as CFString, &childrenVal) == .success,
       let children = childrenVal as? [AXUIElement] {
        for child in children.prefix(40) {
            if out.count >= maxNodes { break }
            collectNodes(child, depth: depth + 1, maxDepth: maxDepth, maxNodes: maxNodes, out: &out)
        }
    }
}

func cmdUITree(appFilter: String, maxDepth: Int, maxNodes: Int) {
    if !AXIsProcessTrusted() {
        print(toJSON(["ok": false, "error": "accessibility_permission_required"]))
        return
    }
    var targetApp: NSRunningApplication? = nil
    if !appFilter.isEmpty {
        let low = appFilter.lowercased()
        targetApp = NSWorkspace.shared.runningApplications.first {
            ($0.localizedName ?? "").lowercased().contains(low) ||
            ($0.bundleIdentifier ?? "").lowercased().contains(low)
        }
    }
    if targetApp == nil {
        targetApp = NSWorkspace.shared.frontmostApplication
    }
    guard let app = targetApp else {
        print(toJSON(["ok": false, "error": "target_app_not_found"]))
        return
    }
    let appElem = AXUIElementCreateApplication(app.processIdentifier)
    var winVal: AnyObject?
    let root: AXUIElement
    if AXUIElementCopyAttributeValue(appElem, kAXFocusedWindowAttribute as CFString, &winVal) == .success,
       let win = winVal {
        root = win as! AXUIElement
    } else {
        root = appElem
    }
    var nodes: [[String: Any]] = []
    collectNodes(root, depth: 0, maxDepth: maxDepth, maxNodes: maxNodes, out: &nodes)
    print(toJSON([
        "ok": true,
        "app": app.localizedName ?? "",
        "bundleId": app.bundleIdentifier ?? "",
        "windowTitle": axString(root, kAXTitleAttribute),
        "nodeCount": nodes.count,
        "nodes": nodes
    ]))
}

func cmdClick(x: Double, y: Double, right: Bool, doubleClick: Bool) {
    let pt = CGPoint(x: x, y: y)
    let downType: CGEventType = right ? .rightMouseDown : .leftMouseDown
    let upType: CGEventType = right ? .rightMouseUp : .leftMouseUp
    let btn: CGMouseButton = right ? .right : .left

    let move = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: pt, mouseButton: btn)
    move?.post(tap: .cghidEventTap)
    usleep(30_000)

    let clicks = doubleClick ? 2 : 1
    for c in 1...clicks {
        let down = CGEvent(mouseEventSource: nil, mouseType: downType, mouseCursorPosition: pt, mouseButton: btn)
        let up = CGEvent(mouseEventSource: nil, mouseType: upType, mouseCursorPosition: pt, mouseButton: btn)
        down?.setIntegerValueField(.mouseEventClickState, value: Int64(c))
        up?.setIntegerValueField(.mouseEventClickState, value: Int64(c))
        down?.post(tap: .cghidEventTap)
        usleep(25_000)
        up?.post(tap: .cghidEventTap)
        if c < clicks { usleep(60_000) }
    }
    print(toJSON(["ok": true, "x": Int(x), "y": Int(y), "right": right, "double": doubleClick]))
}

func cmdScroll(dx: Int32, dy: Int32, x: Double?, y: Double?) {
    if let px = x, let py = y {
        let move = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: CGPoint(x: px, y: py), mouseButton: .left)
        move?.post(tap: .cghidEventTap)
        usleep(20_000)
    }
    if let ev = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 2, wheel1: dy, wheel2: dx, wheel3: 0) {
        ev.post(tap: .cghidEventTap)
        print(toJSON(["ok": true, "dx": dx, "dy": dy]))
    } else {
        print(toJSON(["ok": false, "error": "scroll_event_failed"]))
    }
}

let args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else {
    print(toJSON(["ok": false, "error": "usage: frontmost | ui-tree | click | scroll"]))
    exit(1)
}

switch cmd {
case "frontmost":
    cmdFrontmost()
case "ui-tree":
    var appFilter = ""
    var maxDepth = 4
    var maxNodes = 60
    var i = 1
    while i < args.count {
        if args[i] == "--app", i + 1 < args.count { appFilter = args[i + 1]; i += 2 }
        else if args[i] == "--depth", i + 1 < args.count { maxDepth = Int(args[i + 1]) ?? 4; i += 2 }
        else if args[i] == "--max-nodes", i + 1 < args.count { maxNodes = Int(args[i + 1]) ?? 60; i += 2 }
        else { i += 1 }
    }
    cmdUITree(appFilter: appFilter, maxDepth: maxDepth, maxNodes: maxNodes)
case "click":
    guard args.count >= 3, let x = Double(args[1]), let y = Double(args[2]) else {
        print(toJSON(["ok": false, "error": "usage: click <x> <y> [--right] [--double]"]))
        exit(1)
    }
    cmdClick(x: x, y: y, right: args.contains("--right"), doubleClick: args.contains("--double"))
case "scroll":
    let dy = args.count >= 2 ? (Int32(args[1]) ?? -5) : -5
    let dx = args.count >= 3 ? (Int32(args[2]) ?? 0) : 0
    let x = args.count >= 4 ? Double(args[3]) : nil
    let y = args.count >= 5 ? Double(args[4]) : nil
    cmdScroll(dx: dx, dy: dy, x: x, y: y)
default:
    print(toJSON(["ok": false, "error": "unknown_command:\(cmd)"]))
    exit(1)
}
