import SwiftUI

/// Beacon's cron jobs, for an operator, as the web page's Schedules: what went wrong first, then what
/// runs, then what is paused. Pausing, resuming and running now are here; writing a job is the web page's.
struct SchedulesView: View {
    @Environment(Session.self) private var session
    @State private var jobs: [CronJob] = []
    @State private var problem: String?
    @State private var loaded = false
    @State private var running: String?
    @State private var asked: CronJob?
    @State private var output: CronJob?

    var body: some View {
        BeaconStack {
            List { Group {
                if let problem { Text(problem).foregroundStyle(.red) }
                ForEach(CronJob.Group.allCases, id: \.self) { group in
                    let rows = jobs.filter { $0.group == group }
                    if !rows.isEmpty {
                        Section {
                            ForEach(rows) { job in
                                ScheduleRow(job: job, running: running == job.id,
                                            toggle: { on in Task { await toggle(job, on) } },
                                            run: { asked = job }, showOutput: { output = job })
                            }
                        } header: {
                            Text("\(group.title) · \(rows.count)")
                        }
                    }
                }
            }.rowSurface() }
            .overlay {
                if jobs.isEmpty && problem == nil && loaded {
                    ContentUnavailableView("No schedules yet", systemImage: "clock",
                                           description: Text("Add one on the web page: a time, a fixed action, and its agents."))
                }
            }
            .navigationTitle("Schedules")
            .inlineTitle()
            .toolbar {
                ToolbarItem { Button("Refresh", systemImage: "arrow.clockwise") { Task { await load() } }.keyboardShortcut("r") }
            }
            .refreshable { await load() }
            .keepsFresh(every: 60) { await load() }
            .task { await load() }
            .confirmationDialog("Run \(asked?.id ?? "") now?", isPresented: Binding { asked != nil } set: { if !$0 { asked = nil } },
                                titleVisibility: .visible, presenting: asked) { job in
                Button("Run now") { Task { await run(job) } }
            } message: { _ in
                Text("It acts on its agents at once.")
            }
            .sheet(item: $output) { job in ScheduleOutput(job: job) }
        }
    }

    private func load() async {
        guard let client = session.client else { return }
        do {
            jobs = try await client.get("/api/cron-jobs")
            problem = nil
        } catch APIError.loggedOut {
            session.forget()
        } catch {
            problem = error.localizedDescription
        }
        loaded = true
    }

    /// The job as Beacon has it, with only `enabled` changed: the app does not know every field, and
    /// must not drop one it does not know.
    private func toggle(_ job: CronJob, _ on: Bool) async {
        guard let client = session.client else { return }
        do {
            let path = "/api/cron-jobs/\(job.id)"
            guard var record = try JSONSerialization.jsonObject(with: try await client.data(path)) as? [String: Any] else {
                throw APIError.unreadable("Beacon's answer to \(path) was not a job.")
            }
            record["enabled"] = on
            let _: Empty = try await client.send("PUT", path, body: try JSONSerialization.data(withJSONObject: record))
        } catch {
            problem = error.localizedDescription
        }
        await load()
    }

    private func run(_ job: CronJob) async {
        guard let client = session.client else { return }
        running = job.id
        defer { running = nil }
        do {
            let _: Empty = try await client.post("/api/cron-jobs/\(job.id)/run?confirm=true", waiting: 600)
            await load()
            output = jobs.first { $0.id == job.id }
        } catch {
            problem = error.localizedDescription
            await load()
        }
    }
}

private struct ScheduleRow: View {
    let job: CronJob
    let running: Bool
    let toggle: (Bool) -> Void
    let run: () -> Void
    let showOutput: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Circle().fill(color).frame(width: 8, height: 8).padding(.top, 6).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(verbatim: job.id).font(.headline)
                    if let action = job.command?.action { Text(verbatim: action).font(.caption.monospaced()).foregroundStyle(.secondary) }
                }
                Text(verbatim: CronJob.words(job.schedule) ?? job.schedule).font(.subheadline)
                Text(verbatim: details).font(.caption).foregroundStyle(.secondary)
                if job.group == .attention {
                    Text(verbatim: job.failure.isEmpty ? "The last run failed." : "The last run failed: \(job.failure)")
                        .font(.caption).foregroundStyle(.red).lineLimit(3)
                }
                HStack(spacing: 14) {
                    if running {
                        ProgressView().controlSize(.small)
                    } else {
                        Button(job.group == .attention ? "Retry" : "Run now", action: run)
                    }
                    if job.lastRunAt != nil { Button("Last output", action: showOutput) }
                }
                .buttonStyle(.borderless).font(.caption).padding(.top, 2)
            }
            Spacer(minLength: 8)
            Toggle(job.enabled ? "On" : "Paused", isOn: Binding { job.enabled } set: { toggle($0) })
                .toggleStyle(.switch).labelsHidden()
                .accessibilityLabel(job.enabled ? "On: turn off to pause" : "Paused: turn on to resume")
        }
        .padding(.vertical, 4)
    }

    private var color: Color {
        switch job.group {
        case .attention: .red
        case .scheduled: .green
        case .paused: .gray
        }
    }

    private var details: String {
        let agents = job.targetAgentIds?.joined(separator: ", ") ?? ""
        let last = job.lastRun.map { "last ran \($0.formatted(.relative(presentation: .named))), \(job.lastRunStatus ?? "outcome unknown")" }
            ?? "not run yet"
        return [CronJob.words(job.schedule) == nil ? nil : job.schedule, job.timezone ?? "UTC",
                agents.isEmpty ? "no agents" : agents, last].compactMap { $0 }.joined(separator: " · ")
    }
}

private struct ScheduleOutput: View {
    let job: CronJob
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        BeaconStack {
            ScrollView {
                Text(verbatim: job.lastRunOutput?.isEmpty == false ? job.lastRunOutput! : "No output.")
                    .font(.caption.monospaced()).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading).padding()
            }
            .navigationTitle(job.id).inlineTitle()
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .sheetSize()
    }
}

nonisolated struct CronJob: Decodable, Identifiable, Sendable {
    struct Command: Decodable, Sendable { let action: String? }
    let id: String
    let enabled: Bool
    let schedule: String
    let timezone: String?
    let command: Command?
    let targetAgentIds: [String]?
    let lastRunAt: String?
    let lastRunStatus: String?
    let lastRunOutput: String?

    enum Group: CaseIterable {
        case attention, scheduled, paused
        var title: String {
            switch self {
            case .attention: "Needs attention"
            case .scheduled: "Scheduled"
            case .paused: "Paused"
            }
        }
    }

    var group: Group { !enabled ? .paused : lastRunStatus == "failed" ? .attention : .scheduled }

    /// Python's isoformat: microseconds, which the system's parser does not take, so they are cut.
    var lastRun: Date? {
        guard let lastRunAt else { return nil }
        let plain = lastRunAt.replacingOccurrences(of: #"\.\d+"#, with: "", options: .regularExpression)
        return try? Date(plain, strategy: .iso8601)
    }

    /// Why the last run failed: the first line its agents wrote, past the "=== agent ===" headers.
    var failure: String {
        String((lastRunOutput ?? "").split(separator: "\n").first { !$0.trimmingCharacters(in: .whitespaces).isEmpty && !$0.hasPrefix("===") }?
            .prefix(200) ?? "")
    }

    /// The common shapes of a cron expression, in words, as the web page writes them (scheduleWords in
    /// frontend/app.js); nil for any other, which is shown as written.
    static func words(_ expression: String) -> String? {
        let parts = expression.split(whereSeparator: \.isWhitespace).map(String.init)
        guard parts.count == 5, parts[3] == "*" else { return nil }
        let (m, h, dom, dow) = (parts[0], parts[1], parts[2], parts[4])
        func number(_ x: String) -> Bool { !x.isEmpty && x.allSatisfy(\.isASCII) && x.allSatisfy(\.isNumber) }
        func every(_ x: String) -> String? { x.hasPrefix("*/") && number(String(x.dropFirst(2))) ? String(x.dropFirst(2)) : nil }
        func pad(_ x: String) -> String { x.count < 2 ? "0" + x : x }
        let mm = number(m) ? pad(m) : nil
        let anyDay = dom == "*" && dow == "*"
        if m == "*" && h == "*" && anyDay { return "Every minute" }
        if let n = every(m), h == "*", anyDay { return "Every \(n) minutes" }
        if let mm, h == "*", anyDay { return "Every hour at :\(mm)" }
        if let mm, let n = every(h), anyDay { return "Every \(n) hours at :\(mm)" }
        guard let mm, number(h) else { return nil }
        let at = "\(pad(h)):\(mm)"
        let days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
        if anyDay { return "Every day at \(at)" }
        if dom == "*" && dow == "1-5" { return "Weekdays at \(at)" }
        if dom == "*" && (dow == "0,6" || dow == "6,0") { return "Weekends at \(at)" }
        if dom == "*", dow.count == 1, let d = Int(dow), d <= 7 { return "Every \(days[d % 7]) at \(at)" }
        if number(dom) && dow == "*" { return "Monthly on day \(dom) at \(at)" }
        return nil
    }
}
