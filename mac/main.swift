// The menu bar app: starts the Python program, shows its page, and builds a new list each week.
import AppKit
import ApplicationServices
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
  private var playlistRun = 0  // each click gets a number, so an older wait stops when a newer click starts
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

  // MARK: Apple Music playlist (Mac-only, via Accessibility + AppleScript)

  private struct KeptSong {
    let mbid: String
    let title: String
    let artist: String
    var appleID: String?
    var catalogTitle: String?
    var catalogArtist: String?
    var label: String { "\(artist) — \(title)" }
  }

  /// Tells the page how far the playlist is, unless a newer click has taken over.
  private func playlistReport(_ run: Int, _ payload: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: payload),
          let json = String(data: data, encoding: .utf8) else { return }
    DispatchQueue.main.async { [weak self] in
      guard let self, run == self.playlistRun else { return }
      self.web.evaluateJavaScript("playlistResult(\(json))")
    }
  }

  private func playlistCurrent(_ run: Int) -> Bool { DispatchQueue.main.sync { run == playlistRun } }

  /// Sleeps in short steps. False when a newer click has taken over.
  private func playlistPause(_ run: Int, _ seconds: Double) -> Bool {
    Thread.sleep(forTimeInterval: seconds)
    return playlistCurrent(run)
  }

  private func isScreenLocked() -> Bool {
    guard let info = CGSessionCopyCurrentDictionary() as? [String: Any] else { return false }
    return (info["CGSSessionScreenIsLocked"] as? Bool) == true
      || (info["CGSSessionScreenIsLocked"] as? Int) == 1
  }

  private func runAppleScript(_ script: String, _ args: [String] = []) -> (Int32, String) {
    let (code, output) = runTool("/usr/bin/osascript", ["-e", script, "--"] + args)
    return (code, output.trimmingCharacters(in: .whitespacesAndNewlines))
  }

  /// How many songs the playlist has in Music, or nil when Music is closed or has no such playlist. It only reads.
  private func songsInMusic(_ name: String) -> Int? {
    guard !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Music").isEmpty else { return nil }
    let script = """
      on run argv
        tell application "Music"
          if not (exists user playlist (item 1 of argv)) then return -1
          return count of tracks of user playlist (item 1 of argv)
        end tell
      end run
      """
    let (code, output) = runAppleScript(script, [name])
    guard code == 0, let count = Int(output), count >= 0 else { return nil }
    return count
  }

  /// Persistent IDs of tracks already in the named user playlist.
  private func playlistTrackIDs(_ name: String) -> Set<String> {
    guard !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Music").isEmpty else { return [] }
    let script = """
      on run argv
        tell application "Music"
          if not (exists user playlist (item 1 of argv)) then return ""
          set ids to {}
          repeat with t in tracks of user playlist (item 1 of argv)
            set end of ids to persistent ID of t
          end repeat
          set AppleScript's text item delimiters to linefeed
          return ids as text
        end tell
      end run
      """
    let (code, output) = runAppleScript(script, [name])
    guard code == 0, !output.isEmpty else { return [] }
    return Set(output.split(whereSeparator: \.isNewline).map(String.init))
  }

  /// Looks up a track in Music's library by title and artist (case-insensitive). Returns its persistent ID if found.
  private func findInMusicLibrary(title: String, artist: String) -> String? {
    let script = """
      on run argv
        set wantTitle to item 1 of argv
        set wantArtist to item 2 of argv
        tell application "Music"
          set matches to (every track of library playlist 1 whose name is wantTitle and artist is wantArtist)
          if (count of matches) > 0 then return persistent ID of item 1 of matches
          return ""
        end tell
      end run
      """
    let (code, output) = runAppleScript(script, [title, artist])
    return (code == 0 && !output.isEmpty) ? output : nil
  }

  private func findSongInLibrary(_ song: KeptSong) -> String? {
    if let pid = findInMusicLibrary(title: song.title, artist: song.artist) { return pid }
    if let ct = song.catalogTitle, let ca = song.catalogArtist,
       (ct != song.title || ca != song.artist),
       let pid = findInMusicLibrary(title: ct, artist: ca) { return pid }
    return nil
  }

  /// Persistent IDs of tracks added to Music's library within the last `seconds` seconds.
  private func recentLibraryIDs(seconds: Int = 120) -> Set<String> {
    guard !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Music").isEmpty else { return [] }
    let script = """
      on run argv
        set cutoff to (current date) - ((item 1 of argv) as integer)
        tell application "Music"
          set matches to (every track of library playlist 1 whose date added > cutoff)
          set ids to {}
          repeat with t in matches
            set end of ids to persistent ID of t
          end repeat
          set AppleScript's text item delimiters to linefeed
          return ids as text
        end tell
      end run
      """
    let (code, output) = runAppleScript(script, [String(seconds)])
    guard code == 0, !output.isEmpty else { return [] }
    return Set(output.split(whereSeparator: \.isNewline).map(String.init))
  }

  /// Duplicates a library track into the named user playlist, creating the playlist if needed and avoiding duplicates.
  private func addTrackToPlaylist(playlist: String, trackID: String) -> Bool {
    let script = """
      on run argv
        set plName to item 1 of argv
        set trackPID to item 2 of argv
        tell application "Music"
          if not (exists user playlist plName) then
            make new user playlist with properties {name:plName}
          end if
          set targetPL to user playlist plName
          repeat with existing in tracks of targetPL
            if persistent ID of existing is trackPID then return "exists"
          end repeat
          set t to first track of library playlist 1 whose persistent ID is trackPID
          duplicate t to targetPL
          return "added"
        end tell
      end run
      """
    let (code, output) = runAppleScript(script, [playlist, trackID])
    return code == 0 && (output == "added" || output == "exists")
  }

  private func resolveCatalogMedia(base: URL, week: String?, mbid: String) -> (appleID: String?, title: String?, artist: String?) {
    var components = URLComponents(url: base.appendingPathComponent("media"), resolvingAgainstBaseURL: false)
    var items = [URLQueryItem(name: "song", value: mbid)]
    if let week, !week.isEmpty { items.insert(URLQueryItem(name: "week", value: week), at: 0) }
    components?.queryItems = items
    guard let url = components?.url else { return (nil, nil, nil) }
    let semaphore = DispatchSemaphore(value: 0)
    var result: (String?, String?, String?) = (nil, nil, nil)
    URLSession.shared.dataTask(with: url) { data, response, _ in
      defer { semaphore.signal() }
      guard let http = response as? HTTPURLResponse, http.statusCode == 200, let data,
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
      result = (object["apple_id"] as? String, object["catalog_title"] as? String, object["catalog_artist"] as? String)
    }.resume()
    semaphore.wait()
    return result
  }

  // MARK: Accessibility helpers for Music's catalog song page

  private func axAttr(_ element: AXUIElement, _ name: String) -> AnyObject? {
    var value: AnyObject?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
  }

  private func axFrame(_ element: AXUIElement) -> CGRect {
    var p = CGPoint.zero, s = CGSize.zero
    if let pv = axAttr(element, kAXPositionAttribute) { AXValueGetValue(pv as! AXValue, .cgPoint, &p) }
    if let sv = axAttr(element, kAXSizeAttribute) { AXValueGetValue(sv as! AXValue, .cgSize, &s) }
    return CGRect(origin: p, size: s)
  }

  /// Finds the song row on Music's album/song page by its catalog track ID in AXIdentifier (language-independent).
  private func findTrackRow(_ element: AXUIElement, trackID: String, depth: Int = 0) -> AXUIElement? {
    if depth > 14 { return nil }
    if let ident = axAttr(element, "AXIdentifier") as? String,
       ident.contains("-\(trackID),") || ident.contains("-\(trackID)]") {
      return element
    }
    if let children = axAttr(element, kAXChildrenAttribute) as? [AXUIElement] {
      for child in children {
        if let found = findTrackRow(child, trackID: trackID, depth: depth + 1) { return found }
      }
    }
    return nil
  }

  private func findRowButton(_ row: AXUIElement, descriptions: [String]) -> AXUIElement? {
    guard let children = axAttr(row, kAXChildrenAttribute) as? [AXUIElement] else { return nil }
    for child in children {
      let role = (axAttr(child, kAXRoleAttribute) as? String) ?? ""
      let desc = (axAttr(child, kAXDescriptionAttribute) as? String) ?? ""
      if role == "AXButton" && descriptions.contains(where: { desc.caseInsensitiveCompare($0) == .orderedSame }) {
        return child
      }
    }
    return nil
  }

  private func moveMouse(_ point: CGPoint) {
    if let event = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left) {
      event.post(tap: .cghidEventTap)
    }
  }

  private func clickMouse(_ point: CGPoint) {
    guard let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
          let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left) else { return }
    down.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: 0.06)
    up.post(tap: .cghidEventTap)
  }

  private func bringMusicToFront(_ run: Int) -> NSRunningApplication? {
    _ = runAppleScript("tell application \"Music\" to activate")
    for _ in 0..<25 {
      if let front = NSWorkspace.shared.frontmostApplication, front.bundleIdentifier == "com.apple.Music" {
        return front
      }
      guard playlistPause(run, 0.1) else { return nil }
    }
    return NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Music").first
  }

  /// Opens the song's catalog page in Music, hovers its row, presses "Add to Library", and waits until it appears in the library.
  private func addCatalogSongToLibrary(_ run: Int, song: KeptSong, appleID: String) -> (pid: String?, error: String?) {
    if isScreenLocked() { return (nil, "Your Mac was locked. Unlock it and click Create again.") }
    guard let url = URL(string: "music://music.apple.com/song/\(appleID)") else {
      return (nil, "Invalid Apple Music link.")
    }

    let beforeRecent = recentLibraryIDs(seconds: 120)
    _ = DispatchQueue.main.sync { NSWorkspace.shared.open(url) }
    guard let music = bringMusicToFront(run) else { return (nil, nil) }
    let axApp = AXUIElementCreateApplication(music.processIdentifier)

    // Wait for the song's row to appear on the page.
    var row: AXUIElement?
    var windowRect = CGRect.zero
    for _ in 0..<35 {
      if isScreenLocked() { return (nil, "Your Mac was locked. Unlock it and click Create again.") }
      if let windows = axAttr(axApp, kAXWindowsAttribute) as? [AXUIElement], let win = windows.first {
        windowRect = axFrame(win)
        if let found = findTrackRow(win, trackID: appleID) {
          row = found
          break
        }
      }
      guard playlistPause(run, 0.3) else { return (nil, nil) }
    }
    guard let row else {
      return (nil, "The song page did not load in Music.")
    }

    // Scroll row into view if it is outside the window bounds.
    var rowRect = axFrame(row)
    if !windowRect.isEmpty && (rowRect.midY < windowRect.minY + 60 || rowRect.midY > windowRect.maxY - 40) {
      AXUIElementPerformAction(row, "AXScrollToVisible" as CFString)
      guard playlistPause(run, 0.35) else { return (nil, nil) }
      rowRect = axFrame(row)
    }

    // Hover the row (with a 2px nudge so macOS 26 delivers mouseMoved) to reveal the Add to Library button.
    _ = bringMusicToFront(run)
    guard playlistPause(run, 0.15) else { return (nil, nil) }
    let center = CGPoint(x: rowRect.midX, y: rowRect.midY)
    let addLabels = ["Add to Library"]
    let inLibraryLabels = ["Download", "Downloaded"]

    func hoverAndFind(_ labels: [String]) -> AXUIElement? {
      moveMouse(CGPoint(x: center.x + 2, y: center.y))
      Thread.sleep(forTimeInterval: 0.08)
      moveMouse(center)
      for step in 0..<16 {
        if let btn = findRowButton(row, descriptions: labels) { return btn }
        if step == 8 {
          moveMouse(CGPoint(x: center.x + 4, y: center.y))
          Thread.sleep(forTimeInterval: 0.08)
          moveMouse(center)
        }
        guard playlistPause(run, 0.1) else { return nil }
      }
      return nil
    }

    guard let addButton = hoverAndFind(addLabels) else {
      if !playlistCurrent(run) { return (nil, nil) }
      // If Music shows Download instead of Add to Library, the song is already in the library.
      if findRowButton(row, descriptions: inLibraryLabels) != nil, let pid = findSongInLibrary(song) {
        return (pid, nil)
      }
      return (nil, "Could not find Music's \"Add to Library\" button. Music may be set to another language or updated.")
    }

    // Press via Accessibility first; if the button stays visible and the track hasn't appeared, fall back to a mouse click.
    AXUIElementPerformAction(addButton, kAXPressAction as CFString)
    var clickedFallback = false
    for attempt in 0..<14 {
      guard playlistPause(run, 1.0) else { return (nil, nil) }
      if let pid = findSongInLibrary(song) { return (pid, nil) }
      let newRecent = recentLibraryIDs(seconds: 120).subtracting(beforeRecent)
      if newRecent.count == 1, let pid = newRecent.first { return (pid, nil) }
      if attempt == 2 && !clickedFallback {
        clickedFallback = true
        if let stillThere = findRowButton(row, descriptions: addLabels) {
          let r = axFrame(stillThere)
          if !r.isEmpty { clickMouse(CGPoint(x: r.midX, y: r.midY)) }
        }
      }
    }
    return (nil, "Timed out waiting for the song to appear in your Music library.")
  }

  private func ask(_ title: String, _ text: String, _ yes: String, _ no: String) -> Bool {
    DispatchQueue.main.sync {
      NSApp.activate(ignoringOtherApps: true)
      let alert = NSAlert()
      alert.messageText = title
      alert.informativeText = text
      alert.addButton(withTitle: yes)
      alert.addButton(withTitle: no)
      return alert.runModal() == .alertFirstButtonReturn
    }
  }

  private func createPlaylist(week: String?) {
    playlistRun += 1
    let run = playlistRun
    guard let address else { return playlistReport(run, ["status": "error", "message": "Halftune is not ready yet."]) }
    var components = URLComponents(url: address.appendingPathComponent("keepers.json"), resolvingAgainstBaseURL: false)
    if let week, !week.isEmpty { components?.queryItems = [URLQueryItem(name: "week", value: week)] }
    guard let keepersURL = components?.url else {
      return playlistReport(run, ["status": "error", "message": "Could not load kept songs."])
    }
    URLSession.shared.dataTask(with: keepersURL) { [weak self] data, _, error in
      guard let self else { return }
      guard error == nil, let data,
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let name = object["name"] as? String,
            let rawSongs = object["songs"] as? [[String: Any]] else {
        return self.playlistReport(run, ["status": "error", "message": "Could not load kept songs."])
      }
      let songs = rawSongs.compactMap { s -> KeptSong? in
        guard let title = s["title"] as? String, let artist = s["artist"] as? String else { return nil }
        return KeptSong(mbid: (s["mbid"] as? String) ?? "", title: title, artist: artist,
                        appleID: s["apple_id"] as? String, catalogTitle: nil, catalogArtist: nil)
      }
      if songs.isEmpty { return self.playlistReport(run, ["status": "empty", "message": "Keep at least one song first."]) }
      DispatchQueue.global(qos: .userInitiated).async {
        self.buildPlaylist(run, base: address, week: week, name: name, songs: songs)
      }
    }.resume()
  }

  private func buildPlaylist(_ run: Int, base: URL, week: String?, name: String, songs: [KeptSong]) {
    let existingInPlaylist = playlistTrackIDs(name)
    var readyPIDs: [String] = []
    var needCatalog: [KeptSong] = []
    var failed: [String] = []
    var alreadyInPlaylistCount = 0

    // 1. Check which kept songs are already in the library or playlist.
    let musicRunning = !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Music").isEmpty
    var unresolved: [KeptSong] = []
    for song in songs {
      if musicRunning, let pid = findSongInLibrary(song) {
        if existingInPlaylist.contains(pid) { alreadyInPlaylistCount += 1 } else { readyPIDs.append(pid) }
      } else {
        unresolved.append(song)
      }
    }

    // If every kept song is already in the playlist, confirm from Music and return immediately.
    if alreadyInPlaylistCount == songs.count, let count = songsInMusic(name), count > 0 {
      return playlistReport(run, ["status": "created", "name": name, "added": count, "kept": songs.count, "failed": []])
    }

    // 2. Resolve missing Apple catalog IDs through the local server (rate-limited iTunes search).
    if !unresolved.isEmpty {
      for (index, var song) in unresolved.enumerated() {
        guard playlistCurrent(run) else { return }
        if song.appleID == nil && !song.mbid.isEmpty {
          playlistReport(run, ["status": "busy",
                               "message": "Finding songs in Apple Music (\(index + 1) of \(unresolved.count))…"])
          let found = resolveCatalogMedia(base: base, week: week, mbid: song.mbid)
          song.appleID = found.appleID
          song.catalogTitle = found.title
          song.catalogArtist = found.artist
          // Re-check library using Apple's catalog title/artist in case spelling differs from MusicBrainz.
          if musicRunning, let pid = findSongInLibrary(song) {
            if existingInPlaylist.contains(pid) { alreadyInPlaylistCount += 1 } else { readyPIDs.append(pid) }
            continue
          }
        }
        if song.appleID != nil { needCatalog.append(song) } else { failed.append(song.label) }
      }
    }

    guard playlistCurrent(run) else { return }

    // 3. If any songs must be added from Apple's catalog, check screen lock, Accessibility permission, and inform the user.
    if !needCatalog.isEmpty {
      if isScreenLocked() {
        return playlistReport(run, ["status": "error", "message": "Unlock your Mac, then click Create again."])
      }
      if !AXIsProcessTrusted() {
        let openSettings = ask(
          "Allow Halftune to control Music?",
          "Halftune needs Accessibility permission to click Add to Library in Music. "
            + "Turn on Halftune in System Settings → Privacy & Security → Accessibility "
            + "(after reinstalling, remove and re-add it if needed), then click Create again.",
          "Open Accessibility Settings", "Cancel")
        if openSettings, let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
          DispatchQueue.main.async { NSWorkspace.shared.open(url) }
        }
        return playlistReport(run, ["status": "error",
                                    "message": "Turn on Accessibility for Halftune in System Settings, then click Create again."])
      }
      let n = needCatalog.count
      guard ask(
        "Create \"\(name)\" in Apple Music?",
        "Music will come to the front for a few seconds per song while Halftune adds \(n) "
          + "\(n == 1 ? "song" : "songs") to your library. Keep your Mac unlocked until it finishes.",
        "Continue", "Cancel") else { return playlistReport(run, ["status": "cancelled"]) }
    }

    // 4. Add songs already in the library directly via AppleScript.
    for pid in readyPIDs {
      guard playlistCurrent(run) else { return }
      _ = addTrackToPlaylist(playlist: name, trackID: pid)
    }

    // 5. Add each catalog song to the library via Music's UI, then duplicate it into the playlist.
    var fatalError: String?
    for (index, song) in needCatalog.enumerated() {
      guard playlistCurrent(run) else { return }
      playlistReport(run, ["status": "busy",
                           "message": "Adding \(index + 1) of \(needCatalog.count): \(song.title)…"])
      // Check library again now that Music is running (handles the case where Music was closed in step 1).
      if let pid = findSongInLibrary(song) {
        if !addTrackToPlaylist(playlist: name, trackID: pid) { failed.append(song.label) }
        continue
      }
      guard let appleID = song.appleID else { failed.append(song.label); continue }
      let (pid, err) = addCatalogSongToLibrary(run, song: song, appleID: appleID)
      guard playlistCurrent(run) else { return }
      if let pid {
        if !addTrackToPlaylist(playlist: name, trackID: pid) { failed.append(song.label) }
      } else {
        failed.append(song.label)
        if fatalError == nil, let err { fatalError = err }
        if err?.contains("locked") == true { break }
      }
    }

    DispatchQueue.main.async { NSApp.activate(ignoringOtherApps: true) }

    // 6. Confirm by reading the playlist back from Music.
    if let count = songsInMusic(name), count > 0 {
      return playlistReport(run, ["status": "created", "name": name, "added": count,
                                  "kept": songs.count, "failed": failed])
    }
    playlistReport(run, ["status": "error",
                         "message": fatalError ?? "Could not create \"\(name)\" in Apple Music.",
                         "failed": failed])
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
