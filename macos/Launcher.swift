import Cocoa

let app = Bundle.main
guard let resources = app.resourceURL else { exit(1) }
let engine = resources.appendingPathComponent("engine/mail-triage-engine")
let process = Process()
process.executableURL = engine
var mode = "setup"
let workspace = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/MailTriage/Workspace")
if FileManager.default.fileExists(atPath: workspace.appendingPathComponent("configuration.json").path) {
    NSApplication.shared.activate(ignoringOtherApps: true)
    let choice = NSAlert()
    choice.messageText = "Mail Triage"
    choice.informativeText = "Open a fresh local report of saved summaries and actions, or change your setup. Opening a report does not read new email."
    choice.addButton(withTitle: "Open report")
    choice.addButton(withTitle: "Setup")
    choice.addButton(withTitle: "Cancel")
    switch choice.runModal() {
    case .alertFirstButtonReturn: mode = "report"
    case .alertSecondButtonReturn: mode = "setup"
    default: exit(0)
    }
}
process.arguments = [mode]
process.standardOutput = FileHandle.nullDevice
let errors = Pipe()
process.standardError = errors
do {
    try process.run()
    process.waitUntilExit()
    if process.terminationStatus != 0 {
        let detail = String(data: errors.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        let alert = NSAlert()
        alert.messageText = "Mail Triage could not start"
        alert.informativeText = String(detail.suffix(3000))
        alert.runModal()
    }
} catch {
    let alert = NSAlert()
    alert.messageText = "Mail Triage runtime is missing"
    alert.informativeText = "Extract the complete app before opening it. \(error.localizedDescription)"
    alert.runModal()
    exit(1)
}
