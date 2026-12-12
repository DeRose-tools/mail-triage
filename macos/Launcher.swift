import Cocoa

let app = Bundle.main
guard let resources = app.resourceURL else { exit(1) }
let engine = resources.appendingPathComponent("engine/mail-triage-engine")
let process = Process()
process.executableURL = engine
process.arguments = ["setup"]
process.standardOutput = FileHandle.nullDevice
let errors = Pipe()
process.standardError = errors
do {
    try process.run()
    process.waitUntilExit()
    if process.terminationStatus != 0 {
        let detail = String(data: errors.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
        let alert = NSAlert()
        alert.messageText = "Mail Triage setup could not start"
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
