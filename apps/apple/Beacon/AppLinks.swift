import Foundation

/// `beacon://card/12`, `beacon://request/12`, `beacon://project/12`, `beacon://agent/<id>`,
/// `beacon://fleet/<id>`: the app's own form of the page's `/go/...` links (backend/links.py), behind
/// its "Open in app" button. A scheme of Beacon's own, because an https link opens an app only when the
/// build names the server's domain, and every install has its own.
///
/// Any page or app can send one, so it carries a kind and a number or an id, nothing else, and only
/// ever shows something: what this person may see is Beacon's to decide when the app asks.
nonisolated enum AppLink: Equatable {
    case card(Int), request(Int), project(Int), agent(String), fleet(String)

    init?(_ url: URL) {
        guard let found = url.absoluteString.wholeMatch(
            of: /beacon:\/\/(?:(card|request|project)\/([0-9]{1,9})|(agent|fleet)\/([A-Za-z0-9][A-Za-z0-9_-]{0,63}))/)
        else { return nil }
        if let kind = found.1, let number = found.2.flatMap({ Int($0) }) {
            self = kind == "card" ? .card(number) : kind == "request" ? .request(number) : .project(number)
        } else if let kind = found.3, let id = found.4 {
            self = kind == "agent" ? .agent(String(id)) : .fleet(String(id))
        } else {
            return nil
        }
    }
}

extension Session {
    /// Shows what the link names, the way a tapped notification does. Logged out, it waits for the login.
    func open(_ link: AppLink) {
        switch link {
        case .card(let number): openCards = [number]
        case .request(let number): openRequest = number
        case .project(let number): openProject = number
        case .agent(let id): openAgent = id
        case .fleet(let id): openFleet = id
        }
    }
}
