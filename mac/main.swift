// The menu bar app: starts the Python program, shows its page, and builds a new list each week.
import AppKit
import ServiceManagement
import WebKit

let resources = Bundle.main.resourceURL!
let environment = ProcessInfo.processInfo.environment
let dataFolder = environment["WEEKLY_DISCOVERY_DIR"].map { URL(fileURLWithPath: $0) }
  ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/weekly-discovery")

/// Runs the bundled Python program. Calls back on the main thread with each line it prints to stderr, then its exit code.
final class Program {
  private let process = Process(), input = Pipe(), errors = Pipe()
  private var rest = ""

  init(_ arguments: [String], line: @escaping (String) -> Void, done: @escaping (Int32) -> Void) {
    // Apple's own Python: it comes with the developer tools that built this app.
    process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    process.arguments = ["-m", "weekly_discovery"] + arguments
    process.currentDirectoryURL = resources
    // Python would otherwise write cache files into the app, which breaks its signature.
    process.environment = environment.merging(["PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"]) { $1 }
    process.standardInput = input
    process.standardOutput = FileHandle.nullDevice
    process.standardError = errors
    errors.fileHandleForReading.readabilityHandler = { [weak self] handle in
      let data = handle.availableData
      if data.isEmpty { handle.readabilityHandler = nil; return }
      DispatchQueue.main.async {
        guard let self else { return }
        self.rest += String(decoding: data, as: UTF8.self)
        while let end = self.rest.firstIndex(of: "\n") {
          line(String(self.rest[..<end]))
          self.rest = String(self.rest[self.rest.index(after: end)...])
        }
      }
    }
    process.terminationHandler = { process in
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { done(process.terminationStatus) }
    }
    do { try process.run() } catch { DispatchQueue.main.async { line(error.localizedDescription); done(1) } }
  }

  /// The program stops by itself when its input closes, which also happens if this app crashes.
  func stop() { try? input.fileHandleForWriting.close() }
}

final class App: NSObject, NSApplicationDelegate, NSPopoverDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate,
  WKDownloadDelegate, WKScriptMessageHandler {
  private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
  private let popover = NSPopover()
  private var web: WKWebView!
  private var window: NSWindow?
  private var server: Program?, builder: Program?
  private var serverGeneration = 0
  private var address: URL?
  private var creatingPlaylist = false
  private var lastLine = "", lastTry = Date.distantPast
  private var unseen = false { didSet { drawIcon() } }

  func applicationDidFinishLaunching(_ notification: Notification) {
    let settings = WKWebViewConfiguration()
    settings.mediaTypesRequiringUserActionForPlayback = []
    settings.userContentController.add(self, name: "app")
    web = WKWebView(frame: NSRect(x: 0, y: 0, width: 400, height: 720), configuration: settings)
    web.navigationDelegate = self
    web.uiDelegate = self
    web.autoresizingMask = [.width, .height]

    popover.contentViewController = NSViewController()
    popover.contentViewController!.view = NSView(frame: web.frame)
    popover.contentSize = web.frame.size
    popover.behavior = .transient
    popover.delegate = self
    popover.contentViewController!.view.addSubview(web)

    item.button!.target = self
    item.button!.action = #selector(clicked)
    item.button!.sendAction(on: [.leftMouseUp, .rightMouseUp])
    drawIcon()
    NSApp.mainMenu = mainMenu()
    if hasLists { start() } else { welcome() }

    Timer.scheduledTimer(withTimeInterval: 1800, repeats: true) { [weak self] _ in self?.buildIfNewWeek() }
    NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) {
      [weak self] _ in DispatchQueue.main.asyncAfter(deadline: .now() + 30) { self?.buildIfNewWeek() }
    }
  }

  func applicationWillTerminate(_ notification: Notification) { server?.stop() }

  func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool { show(); return false }

  // MARK: The Python program

  /// Nothing is read from Music until the person asks for a first list.
  private func welcome() {
    status("Halftune reads what you play in Music on this Mac, then sends the names of artists and songs you like to "
      + "ListenBrainz to find new ones. Nothing is read until you start.", link: ("Make my first list", "weekly:start"))
  }

  private var hasLists: Bool {
    let files = (try? FileManager.default.contentsOfDirectory(atPath: dataFolder.path)) ?? []
    return files.contains { $0.range(of: #"^\d{4}-\d\d-\d\d\.json$"#, options: .regularExpression) != nil }
  }

  private func start() {
    server?.stop()
    server = nil
    serverGeneration += 1
    let gen = serverGeneration
    address = nil
    lastLine = ""
    let new = !hasThisWeek()
    status(new ? "Making this week's list. This takes one to two minutes." : "Opening your songs...")
    server = Program(["--no-open", "--until-closed"], line: { [weak self] line in
      guard let self, self.serverGeneration == gen else { return }
      if let range = line.range(of: #"http://127\.0\.0\.1:\d+/\S+"#, options: .regularExpression) {
        self.address = URL(string: String(line[range]))
        self.web.load(URLRequest(url: self.address!))
        if new && !self.isVisible { self.unseen = true }
      } else if self.address == nil {
        self.lastLine = line
        if new { self.status(line) }
      }
    }, done: { [weak self] _ in
      guard let self, self.serverGeneration == gen else { return }
      self.server = nil
      self.address = nil
      self.status(self.lastLine.isEmpty ? "The program stopped." : self.lastLine, link: ("Try again", "weekly:start"))
    })
  }

  private func hasThisWeek() -> Bool {
    var calendar = Calendar(identifier: .iso8601)
    calendar.timeZone = .current
    let monday = calendar.dateInterval(of: .weekOfYear, for: Date())!.start
    let day = calendar.dateComponents([.year, .month, .day], from: monday)
    let name = String(format: "%04d-%02d-%02d.json", day.year!, day.month!, day.day!)
    return FileManager.default.fileExists(atPath: dataFolder.appendingPathComponent(name).path)
  }

  /// Builds in the background while last week's list stays usable. After a failure, waits six hours.
  private func buildIfNewWeek() {
    guard address != nil, builder == nil, !hasThisWeek(), Date().timeIntervalSince(lastTry) > 6 * 3600 else { return }
    lastTry = Date()
    builder = Program(["build"], line: { line in NSLog("Halftune build: %@", line) }, done: { [weak self] code in
      self?.builder = nil
      if code == 0 { self?.unseen = true }
    })
  }

  private func openNewList() {
    guard unseen else { return }
    guard let address else { unseen = false; return }
    // A song that is playing finishes first; the new list then opens the next time.
    web.evaluateJavaScript("audio.paused") { [weak self] paused, _ in
      if paused as? Bool != false { self?.unseen = false; self?.web.load(URLRequest(url: address)) }
    }
  }

  private func status(_ text: String, link: (title: String, address: String)? = nil) {
    let safe = text.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
    web.loadHTMLString("""
      <meta charset="utf-8"><style>
      body { height: 100vh; margin: 0; display: grid; place-content: center; gap: 20px; padding: 40px; box-sizing: border-box;
        text-align: center; font: 500 17px/1.45 Avenir Next, sans-serif; color: #1c2aa8; background: #fff7f3 }
      a { color: inherit; justify-self: center; padding: 10px 16px; border: 2px solid; border-radius: 99px; font-weight: 700; text-decoration: none }
      a:hover { background: #1c2aa8; color: #fff7f3 }
      </style><div role="status">\(safe)</div>\(link.map { "<a href='\($0.address)'>\($0.title)</a>" } ?? "")
      """, baseURL: nil)
  }

  // MARK: Menu bar, popover and window

  private var isVisible: Bool { popover.isShown || window != nil }

  private func drawIcon() {
    let image = NSImage(size: NSSize(width: 18, height: 18), flipped: true) { [unseen] _ in
      NSColor.black.set()
      // The logo: a record, half solid and half dots.
      let half = NSBezierPath()
      half.appendArc(withCenter: NSPoint(x: 9, y: 9), radius: 7.5, startAngle: 90, endAngle: 270)
      half.fill()
      for (x, rows, size) in [(10.4, [-5.4, -2.7, 2.7, 5.4], 2.1), (13.1, [-4.05, -1.35, 1.35, 4.05], 1.7), (15.5, [-2.7, 0, 2.7], 1.2)] {
        for y in rows { NSBezierPath(ovalIn: NSRect(x: x - size / 2, y: 9 + y - size / 2, width: size, height: size)).fill() }
      }
      NSGraphicsContext.current?.compositingOperation = .clear
      NSBezierPath(ovalIn: NSRect(x: 6.9, y: 6.9, width: 4.2, height: 4.2)).fill()
      NSGraphicsContext.current?.compositingOperation = .sourceOver
      if unseen {
        NSGraphicsContext.current?.compositingOperation = .clear
        NSBezierPath(ovalIn: NSRect(x: 10, y: 0, width: 8, height: 8)).fill()
        NSGraphicsContext.current?.compositingOperation = .sourceOver
        NSBezierPath(ovalIn: NSRect(x: 11.5, y: 0.5, width: 6, height: 6)).fill()
      }
      return true
    }
    image.isTemplate = true
    item.button!.image = image
    item.button!.toolTip = unseen ? "Your new songs are ready" : "Halftune"
    item.button!.setAccessibilityLabel(item.button!.toolTip)
  }

  @objc private func clicked() {
    if NSApp.currentEvent?.type == .rightMouseUp || NSApp.currentEvent?.modifierFlags.contains(.control) == true {
      let menu = shortMenu()
      item.menu = menu
      item.button!.performClick(nil)
      item.menu = nil
    } else if popover.isShown {
      popover.performClose(nil)
    } else {
      show()
    }
  }

  private func show() {
    openNewList()
    NSApp.activate(ignoringOtherApps: true)
    if let window { window.makeKeyAndOrderFront(nil); return }
    popover.show(relativeTo: item.button!.bounds, of: item.button!, preferredEdge: .minY)
    popover.contentViewController!.view.window?.makeKey()
    web.window?.makeFirstResponder(web)
  }

  private func place(in view: NSView) {
    web.removeFromSuperview()
    web.frame = view.bounds
    view.addSubview(web)
    web.window?.makeFirstResponder(web)
  }

  /// The page moves between the popover and the window, so a playing song keeps playing.
  @objc private func toggleWindow() {
    if let window { window.close(); show(); return }
    popover.performClose(nil)
    let new = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 800),
                       styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
    new.title = "Halftune"
    new.isReleasedWhenClosed = false
    new.minSize = NSSize(width: 380, height: 480)
    new.center()
    new.setFrameAutosaveName("main")
    new.delegate = self
    window = new
    NSApp.setActivationPolicy(.regular)
    place(in: new.contentView!)
    show()
    tellPage()
  }

  func windowWillClose(_ notification: Notification) {
    window = nil
    place(in: popover.contentViewController!.view)
    NSApp.setActivationPolicy(.accessory)
    tellPage()
  }

  private func entry(_ title: String, _ action: Selector, _ key: String = "") -> NSMenuItem {
    let entry = NSMenuItem(title: title, action: action, keyEquivalent: key)
    entry.target = self
    return entry
  }

  private func shortMenu() -> NSMenu {
    let menu = NSMenu()
    if address != nil {
      for (title, name) in [("Play or Pause", "play"), ("Next", "next"), ("Keep", "keep"), ("Toss", "toss")] {
        let command = entry(title, #selector(run(_:)))
        command.representedObject = name
        menu.addItem(command)
      }
      menu.addItem(.separator())
    }
    menu.addItem(entry(window == nil ? "Open in a Window" : "Move to the Menu Bar", #selector(toggleWindow)))
    let login = entry("Open at Login", #selector(toggleLogin))
    login.state = opensAtLogin ? .on : .off
    menu.addItem(login)
    menu.addItem(.separator())
    menu.addItem(NSMenuItem(title: "Quit Halftune", action: #selector(NSApplication.terminate), keyEquivalent: ""))
    return menu
  }

  private func mainMenu() -> NSMenu {
    let main = NSMenu()
    for (title, entries) in [
      ("Halftune", [NSMenuItem(title: "Quit Halftune", action: #selector(NSApplication.terminate), keyEquivalent: "q")]),
      ("Edit", [NSMenuItem(title: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")]),
      ("Window", [NSMenuItem(title: "Close", action: #selector(NSWindow.performClose), keyEquivalent: "w")]),
    ] {
      let menu = NSMenu(title: title)
      entries.forEach(menu.addItem)
      let top = NSMenuItem()
      top.submenu = menu
      main.addItem(top)
    }
    return main
  }

  @objc private func run(_ sender: NSMenuItem) {
    web.evaluateJavaScript("act.\(sender.representedObject as! String)()")
  }

  private var opensAtLogin: Bool { SMAppService.mainApp.status == .enabled }

  @objc private func toggleLogin() {
    do {
      if opensAtLogin { try SMAppService.mainApp.unregister() } else { try SMAppService.mainApp.register() }
    } catch {
      let alert = NSAlert(error: error)
      alert.runModal()
    }
    if SMAppService.mainApp.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
    tellPage()
  }

  // MARK: The page

  private func tellPage() {
    guard address != nil else { return }
    web.evaluateJavaScript("appState({ window: \(window != nil), login: \(opensAtLogin) })")
  }

  func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
    if let command = message.body as? String {
      switch command {
      case "window": toggleWindow()
      case "login": toggleLogin()
      case "quit": NSApp.terminate(nil)
      default: break
      }
      return
    }
    guard let payload = message.body as? [String: Any], let action = payload["action"] as? String else { return }
    switch action {
    case "copyText":
      if let text = payload["text"] as? String {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
      }
    case "createPlaylist":
      createPlaylist(week: payload["week"] as? String)
    default:
      break
    }
  }

  private func sendPlaylistResult(_ payload: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: payload),
          let json = String(data: data, encoding: .utf8) else { return }
    DispatchQueue.main.async { [weak self] in
      self?.creatingPlaylist = false
      self?.web.evaluateJavaScript("playlistResult(\(json))")
    }
  }

  private func runTool(_ path: String, _ arguments: [String]) -> (Int32, String) {
    let proc = Process(), out = Pipe(), err = Pipe()
    proc.executableURL = URL(fileURLWithPath: path)
    proc.arguments = arguments
    proc.standardOutput = out
    proc.standardError = err
    do {
      try proc.run()
      let data = out.fileHandleForReading.readDataToEndOfFile()
      let errData = err.fileHandleForReading.readDataToEndOfFile()
      proc.waitUntilExit()
      let text = String(decoding: data.isEmpty ? errData : data, as: UTF8.self)
      return (proc.terminationStatus, text)
    } catch {
      return (1, error.localizedDescription)
    }
  }

  private func playlistExistsInRunningMusic(_ name: String) -> Bool {
    guard !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Music").isEmpty else { return false }
    let script = "on run argv\ntell application \"Music\" to return (exists user playlist (item 1 of argv))\nend run"
    let (code, output) = runTool("/usr/bin/osascript", ["-e", script, "--", name])
    return code == 0 && output.trimmingCharacters(in: .whitespacesAndNewlines) == "true"
  }

  private func createPlaylist(week: String?) {
    guard !creatingPlaylist, let address else {
      sendPlaylistResult(["status": "error", "message": "Halftune is not ready yet."])
      return
    }
    var components = URLComponents(url: address.appendingPathComponent("keepers.json"), resolvingAgainstBaseURL: false)
    if let week, !week.isEmpty { components?.queryItems = [URLQueryItem(name: "week", value: week)] }
    guard let keepersURL = components?.url else {
      sendPlaylistResult(["status": "error", "message": "Could not load kept songs."])
      return
    }
    creatingPlaylist = true
    URLSession.shared.dataTask(with: keepersURL) { [weak self] data, _, error in
      guard let self else { return }
      guard error == nil, let data,
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let name = object["name"] as? String,
            let songs = object["songs"] as? [[String: Any]] else {
        self.sendPlaylistResult(["status": "error", "message": "Could not load kept songs."])
        return
      }
      if songs.isEmpty {
        self.sendPlaylistResult(["status": "empty", "message": "Keep at least one song first."])
        return
      }
      DispatchQueue.main.async {
        let alert = NSAlert()
        alert.messageText = "Create Apple Music playlist \"\(name)\"?"
        alert.informativeText = "Halftune will add \(songs.count) \(songs.count == 1 ? "song" : "songs") to your Apple Music library."
        alert.addButton(withTitle: "Create Playlist")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else {
          self.sendPlaylistResult(["status": "cancelled"])
          return
        }
        DispatchQueue.global(qos: .userInitiated).async {
          let (listCode, listOutput) = self.runTool("/usr/bin/shortcuts", ["list"])
          let installed = listCode == 0 && listOutput
            .split(whereSeparator: \.isNewline)
            .contains { $0.trimmingCharacters(in: .whitespaces) == "Halftune Playlist" }
          if !installed {
            let bundled = resources.appendingPathComponent("Halftune Playlist.shortcut")
            DispatchQueue.main.async { NSWorkspace.shared.open(bundled) }
            self.sendPlaylistResult(["status": "install", "message": "Add the Halftune Playlist shortcut, then click Create again."])
            return
          }
          if self.playlistExistsInRunningMusic(name) {
            var proceed = false
            DispatchQueue.main.sync {
              let dup = NSAlert()
              dup.messageText = "\"\(name)\" already exists in Music."
              dup.informativeText = "Create another playlist with the same name?"
              dup.addButton(withTitle: "Create Anyway")
              dup.addButton(withTitle: "Cancel")
              proceed = dup.runModal() == .alertFirstButtonReturn
            }
            if !proceed {
              self.sendPlaylistResult(["status": "cancelled"])
              return
            }
          }
          let tempDir = FileManager.default.temporaryDirectory
          let token = UUID().uuidString
          let inputURL = tempDir.appendingPathComponent("halftune-\(token)-in.json")
          let outputURL = tempDir.appendingPathComponent("halftune-\(token)-out.json")
          defer {
            try? FileManager.default.removeItem(at: inputURL)
            try? FileManager.default.removeItem(at: outputURL)
          }
          guard let inputData = try? JSONSerialization.data(withJSONObject: ["name": name, "songs": songs]),
                (try? inputData.write(to: inputURL, options: .atomic)) != nil else {
            self.sendPlaylistResult(["status": "error", "message": "Could not prepare playlist data."])
            return
          }
          // Run once only — never retry playlist creation.
          let (runCode, runOutput) = self.runTool("/usr/bin/shortcuts", [
            "run", "Halftune Playlist", "-i", inputURL.path, "-o", outputURL.path,
          ])
          guard runCode == 0 else {
            let trimmed = runOutput.trimmingCharacters(in: .whitespacesAndNewlines)
            self.sendPlaylistResult(["status": "error", "message": trimmed.isEmpty ? "The shortcut could not create the playlist." : trimmed])
            return
          }
          var added = songs.count, skipped = 0, createdName = name
          if let outData = try? Data(contentsOf: outputURL),
             let summary = try? JSONSerialization.jsonObject(with: outData) as? [String: Any] {
            if let a = summary["added"] as? Int { added = a }
            else if let a = summary["added"] as? String, let n = Int(a) { added = n }
            if let s = summary["skipped"] as? Int { skipped = s }
            else if let s = summary["skipped"] as? String, let n = Int(s) { skipped = n }
            if let n = summary["name"] as? String, !n.isEmpty { createdName = n }
          }
          if added == 0 {
            self.sendPlaylistResult(["status": "error", "message": "None of those songs were found in Apple Music."])
          } else {
            self.sendPlaylistResult(["status": "created", "name": createdName, "added": added, "skipped": skipped])
          }
        }
      }
    }.resume()
  }

  func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) { if view.url?.host == "127.0.0.1" { tellPage() } }

  func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
    let url = action.request.url
    if url?.scheme == "weekly" { decisionHandler(.cancel); start(); return }
    if url?.scheme == "about" || (url?.host == "127.0.0.1" && url?.port == address?.port) { decisionHandler(.allow); return }
    decisionHandler(.cancel)
    openOutside(url)
  }

  func webView(_ view: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
               windowFeatures: WKWindowFeatures) -> WKWebView? {
    openOutside(action.request.url)
    return nil
  }

  private func openOutside(_ url: URL?) {
    guard let url, url.scheme == "https", url.host == "music.apple.com" else { return }
    var components = URLComponents(url: url, resolvingAgainstBaseURL: false)
    components?.scheme = "music"
    NSWorkspace.shared.open(components?.url ?? url)
  }

  func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
    decisionHandler(response.canShowMIMEType && response.response.mimeType != "text/csv" ? .allow : .download)
  }

  func webView(_ view: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

  func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                completionHandler: @escaping (URL?) -> Void) {
    let panel = NSSavePanel()
    panel.nameFieldStringValue = suggestedFilename
    guard panel.runModal() == .OK, let url = panel.url else { return completionHandler(nil) }
    try? FileManager.default.removeItem(at: url)  // the panel already asked about replacing it
    completionHandler(url)
  }

  func webViewWebContentProcessDidTerminate(_ view: WKWebView) { if let address { view.load(URLRequest(url: address)) } }
}

let delegate = App()
NSApplication.shared.delegate = delegate
NSApp.setActivationPolicy(.accessory)
NSApp.run()
