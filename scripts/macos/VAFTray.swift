import Cocoa

class AppDelegate: NSObject, NSApplicationDelegate {
    var statusItem: NSStatusItem!
    var vafProcess: Process?
    var vafDir: String = ""
    var statusMenuItem: NSMenuItem!
    var checkTimer: Timer?
    
    func applicationDidFinishLaunching(_ notification: Notification) {
        // Get VAF directory (parent of MacOS directory in app bundle, or fallback)
        let bundle = Bundle.main
        if let resourcePath = bundle.resourcePath {
            // App bundle: VAF.app/Contents/Resources -> check for vaf_dir.txt
            let dirFile = (resourcePath as NSString).appendingPathComponent("vaf_dir.txt")
            if let dir = try? String(contentsOfFile: dirFile, encoding: .utf8) {
                vafDir = dir.trimmingCharacters(in: .whitespacesAndNewlines)
            }
        }
        if vafDir.isEmpty {
            // Fallback: assume ~/VAF
            vafDir = NSHomeDirectory() + "/VAF"
        }
        
        // Create Status Bar Item (Tray Icon)
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        
        if let button = statusItem.button {
            // Try to load custom icon
            let iconPath = NSHomeDirectory() + "/.vaf/icons/tray_v2_idle.png"
            if FileManager.default.fileExists(atPath: iconPath),
               let image = NSImage(contentsOfFile: iconPath) {
                image.isTemplate = false  // Keep original colors (VAF logo)
                image.size = NSSize(width: 22, height: 22)
                button.image = image
            } else {
                // Fallback: text-based icon
                button.title = "VAF"
            }
            button.toolTip = "VAF Agent Framework"
        }
        
        // Create Menu
        let menu = NSMenu()
        
        statusMenuItem = NSMenuItem(title: "Status: Starting...", action: nil, keyEquivalent: "")
        statusMenuItem.isEnabled = false
        menu.addItem(statusMenuItem)
        
        menu.addItem(NSMenuItem.separator())
        
        let openItem = NSMenuItem(title: "Open WebUI", action: #selector(openWebUI), keyEquivalent: "o")
        openItem.target = self
        menu.addItem(openItem)
        
        menu.addItem(NSMenuItem.separator())
        
        let quitItem = NSMenuItem(title: "Quit VAF", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)
        
        statusItem.menu = menu
        
        // Start VAF Backend + Frontend
        startVAF()
        
        // Start status check timer
        checkTimer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in
            self?.checkStatus()
        }
    }
    
    func startVAF() {
        // Check if backend is already running
        let checkTask = Process()
        checkTask.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        checkTask.arguments = ["-i", ":8001", "-sTCP:LISTEN", "-t"]
        let checkPipe = Pipe()
        checkTask.standardOutput = checkPipe
        checkTask.standardError = Pipe()
        
        do {
            try checkTask.run()
            checkTask.waitUntilExit()
            let data = checkPipe.fileHandleForReading.readDataToEndOfFile()
            let output = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            
            if !output.isEmpty {
                // Backend already running, just open browser
                NSLog("[VAF] Backend already running, opening browser")
                statusMenuItem.title = "Status: Running"
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) {
                    self.openWebUI()
                }
                return
            }
        } catch {
            NSLog("[VAF] Error checking backend: \(error)")
        }
        
        // Start VAF via run_vaf.sh (without tray - just backend + frontend)
        let runScript = vafDir + "/run_vaf.sh"
        
        guard FileManager.default.fileExists(atPath: runScript) else {
            NSLog("[VAF] run_vaf.sh not found at \(runScript)")
            statusMenuItem.title = "Status: Error - Script not found"
            return
        }
        
        vafProcess = Process()
        vafProcess?.executableURL = URL(fileURLWithPath: "/bin/bash")
        vafProcess?.arguments = ["-l", runScript, "tray"]
        vafProcess?.currentDirectoryURL = URL(fileURLWithPath: vafDir)
        
        // Set up environment - source NVM
        var env = ProcessInfo.processInfo.environment
        let nvmDir = NSHomeDirectory() + "/.nvm"
        if FileManager.default.fileExists(atPath: nvmDir + "/nvm.sh") {
            // Add NVM node paths
            let nodeVersionsDir = nvmDir + "/versions/node"
            if let contents = try? FileManager.default.contentsOfDirectory(atPath: nodeVersionsDir),
               let latestNode = contents.sorted().last {
                let nodeBin = nodeVersionsDir + "/" + latestNode + "/bin"
                env["PATH"] = nodeBin + ":" + (env["PATH"] ?? "")
                env["NVM_DIR"] = nvmDir
            }
        }
        env["VAF_NATIVE_WRAPPER"] = "1"  // Signal to Python to skip its own tray icon
        env["VAF_SKIP_TRAY"] = "1"  // Extra signal
        vafProcess?.environment = env
        
        // Redirect output to log
        let logPath = vafDir + "/logs/native_wrapper.log"
        FileManager.default.createFile(atPath: logPath, contents: nil)
        if let logHandle = FileHandle(forWritingAtPath: logPath) {
            vafProcess?.standardOutput = logHandle
            vafProcess?.standardError = logHandle
        }
        
        do {
            try vafProcess?.run()
            NSLog("[VAF] Started run_vaf.sh (PID: \(vafProcess?.processIdentifier ?? -1))")
            statusMenuItem.title = "Status: Starting..."
            
            // Open browser after delay
            DispatchQueue.main.asyncAfter(deadline: .now() + 8.0) {
                self.openWebUI()
            }
        } catch {
            NSLog("[VAF] Failed to start: \(error)")
            statusMenuItem.title = "Status: Error - \(error.localizedDescription)"
        }
    }
    
    func checkStatus() {
        // Check if backend is responding
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        task.arguments = ["-i", ":8001", "-sTCP:LISTEN", "-t"]
        let pipe = Pipe()
        task.standardOutput = pipe
        task.standardError = Pipe()
        
        do {
            try task.run()
            task.waitUntilExit()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            let output = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            
            DispatchQueue.main.async {
                if !output.isEmpty {
                    self.statusMenuItem.title = "Status: Running ✅"
                    // Update icon to active
                    let iconPath = NSHomeDirectory() + "/.vaf/icons/tray_v2_idle.png"
                    if let image = NSImage(contentsOfFile: iconPath) {
                        image.isTemplate = true
                        image.size = NSSize(width: 18, height: 18)
                        self.statusItem.button?.image = image
                    }
                } else if self.vafProcess?.isRunning == true {
                    self.statusMenuItem.title = "Status: Starting..."
                } else {
                    self.statusMenuItem.title = "Status: Stopped"
                }
            }
        } catch {
            NSLog("[VAF] Status check error: \(error)")
        }
    }
    
    /// Whether VAF itself answers on this local port: GET /api/version names a version.
    func vafAnswers(_ port: String) -> Bool {
        let curl = Process()
        curl.executableURL = URL(fileURLWithPath: "/usr/bin/curl")
        curl.arguments = ["-fsS", "-m", "2", "http://127.0.0.1:\(port)/api/version"]
        let pipe = Pipe()
        curl.standardOutput = pipe
        curl.standardError = Pipe()
        do { try curl.run() } catch { return false }
        // Read to the end first: waiting for the exit while the pipe is full would never end.
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        curl.waitUntilExit()
        let text = String(data: data, encoding: .utf8) ?? ""
        return curl.terminationStatus == 0 && text.contains("\"version\"")
    }

    /// Whether the process with this pid is one of VAF's, read from the line ps prints: a Python
    /// interpreter with VAF's package folder (`/venv/bin/python /Users/user/VAF/vaf tray`) or
    /// the vaf console script directly behind it, the console script as the program, or an
    /// interpreter running the vaf.main module through interpreter options only (`python3.13 -u
    /// -m vaf.main tray`, a VAF an older version started). `-m vaf.main` after a script or
    /// behind another program is an argument, not VAF. Narrower than is_vaf_python in vaf.sh
    /// and vaf_arguments in vaf/core/instance.py, which also take the package folder behind
    /// interpreter options (nothing of VAF's starts it with any). A path with a space in it is
    /// not recognised.
    func isVafProcess(_ pid: Int32) -> Bool {
        let ps = Process()
        ps.executableURL = URL(fileURLWithPath: "/bin/ps")
        ps.arguments = ["-o", "args=", "-p", String(pid)]
        let pipe = Pipe()
        ps.standardOutput = pipe
        ps.standardError = Pipe()
        do { try ps.run() } catch { return false }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        ps.waitUntilExit()
        let text = (String(data: data, encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let words = text.split(separator: " ").map(String.init)
        let program = words.first ?? ""
        let name = program.components(separatedBy: "/").last ?? ""
        if name == "vaf" { return true }
        // A Python interpreter: python, python3, python3.13, python3.13t, pythonw, or the
        // framework binary Python (the shape of is_tray_entry's _INTERPRETER).
        var version = name.hasPrefix("python") ? name.dropFirst(6) : ""
        if version.hasSuffix("t") || version.hasSuffix("w") { version = version.dropLast() }
        let isInterpreter = name == "Python" || (name.hasPrefix("python")
            && version.allSatisfy { $0 == "." || ($0.isASCII && $0.isNumber) })
        guard isInterpreter, words.count > 1 else { return false }
        if words[1] == "vaf" || words[1].hasSuffix("/vaf") { return true }
        // CPython's options up to -m: switches that may be clustered (-uB), -W and -X with a
        // value joined or as the next word, and long options. -c, a script or "-" ends them.
        let switches = Set("bBdEhiIOPqRsSuvVx")
        var index = 1
        while index < words.count {
            let word = words[index]
            guard word.hasPrefix("-"), word != "-", word != "--" else { return false }
            if word.hasPrefix("--") {
                index += word == "--check-hash-based-pycs" ? 2 : 1
                continue
            }
            let letters = word.dropFirst().drop(while: { switches.contains($0) })
            guard let letter = letters.first else {
                index += 1
                continue
            }
            let rest = String(letters.dropFirst())
            if letter == "m" {
                return rest.isEmpty ? (index + 1 < words.count && words[index + 1] == "vaf.main") : rest == "vaf.main"
            }
            guard letter == "W" || letter == "X" else { return false }
            index += rest.isEmpty ? 2 : 1
        }
        return false
    }

    @objc func openWebUI() {
        // The backend serves the web interface on its plain local port: the internal
        // channel 8005 while TLS is on (8001 speaks HTTPS then), else 8001. 8005 only
        // when VAF answers there: another program may hold it while VAF runs without TLS.
        let port = vafAnswers("8005") ? "8005" : "8001"
        let url = URL(string: "http://localhost:\(port)")!
        NSWorkspace.shared.open(url)
    }
    
    @objc func quitApp() {
        NSLog("[VAF] Quit requested - killing all VAF processes...")
        
        // Stop the timer
        checkTimer?.invalidate()
        
        // Kill VAF process
        if let proc = vafProcess, proc.isRunning {
            proc.terminate()
        }
        
        // Known gap: the two pkills below match the whole command line, unanchored, before the
        // whole-word check of isVafProcess runs, so they can end unrelated processes of this
        // user: any whose command line holds "python" and later "vaf" (`ruby
        // /tmp/python_notes.rb vaf` too), or "node" and later "VAF". Moving them onto that
        // check needs a Mac build.
        // Kill all Node.js VAF processes
        let killNode = Process()
        killNode.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
        killNode.arguments = ["-9", "-f", "node.*VAF"]
        killNode.standardOutput = Pipe()
        killNode.standardError = Pipe()
        try? killNode.run()
        killNode.waitUntilExit()
        
        // Kill all Python VAF processes
        let killPython = Process()
        killPython.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
        killPython.arguments = ["-9", "-f", "python.*vaf"]
        killPython.standardOutput = Pipe()
        killPython.standardError = Pipe()
        try? killPython.run()
        killPython.waitUntilExit()
        
        // Kill VAF's own listeners on its ports, never another program's (8005 can be
        // someone else's while VAF runs without TLS) and never a client of the port.
        for port in ["8005", "8001"] {
            let lsof = Process()
            lsof.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
            lsof.arguments = ["-tiTCP:\(port)", "-sTCP:LISTEN"]
            let pipe = Pipe()
            lsof.standardOutput = pipe
            lsof.standardError = Pipe()
            try? lsof.run()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            lsof.waitUntilExit()
            if let pids = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
               !pids.isEmpty {
                for pid in pids.components(separatedBy: "\n") {
                    if let pidInt = Int32(pid.trimmingCharacters(in: .whitespaces)), isVafProcess(pidInt) {
                        kill(pidInt, SIGKILL)
                    }
                }
            }
        }
        
        NSLog("[VAF] All processes killed. Exiting.")
        NSApplication.shared.terminate(nil)
    }
    
    func applicationWillTerminate(_ notification: Notification) {
        quitApp()
    }
}

// Main entry point
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate

// CRITICAL: Set activation policy BEFORE running
// .accessory = menubar only (no Dock icon)
// .regular = Dock icon + menubar
app.setActivationPolicy(.regular)

app.run()
