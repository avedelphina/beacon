import AVFoundation
import CryptoKit
import Foundation
import Testing
import ImageIO
import UserNotifications
@testable import Beacon

/// apps/contract/ is what Beacon's own tests produce and check (tests/test_app_contract.py,
/// tests/test_app_devices.py). Read in place: the simulator sees the checkout.
private func contract(_ name: String) throws -> Data {
    let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    return try Data(contentsOf: root.appending(path: "contract/\(name)"))
}

private struct Vector: Decodable {
    let publicKey: String
    let privateScalarHex: String
    let login: Login
    let request: Request
    struct Login: Decodable { let idToken, nonce, message, signature: String }
    struct Request: Decodable { let method, path, signedAt, body, message, signature: String }
}

private func vector() throws -> Vector { try Client.decoder.decode(Vector.self, from: contract("signature-v1.json")) }

struct SigningTests {
    @Test func theAppBuildsTheMessagesBeaconChecks() throws {
        let v = try vector()
        #expect(String(decoding: Signing.loginMessage(idToken: v.login.idToken), as: UTF8.self) == v.login.message)
        let message = Signing.requestMessage(method: v.request.method, path: v.request.path, signedAt: v.request.signedAt,
                                             body: Data(v.request.body.utf8))
        #expect(String(decoding: message, as: UTF8.self) == v.request.message)
        #expect(Signing.nonce(publicKeyX963: Data(base64Encoded: v.publicKey)!) == v.login.nonce)
    }

    @Test func beaconsSignaturesVerifyHereAndOursVerifyThere() throws {
        let v = try vector()
        let publicKey = try P256.Signing.PublicKey(x963Representation: Data(base64Encoded: v.publicKey)!)
        for (message, signature) in [(v.login.message, v.login.signature), (v.request.message, v.request.signature)] {
            let der = try P256.Signing.ECDSASignature(derRepresentation: Data(base64Encoded: signature)!)
            #expect(publicKey.isValidSignature(der, for: Data(message.utf8)))
            #expect(!publicKey.isValidSignature(der, for: Data((message + "x").utf8)))
        }
        // The same key in CryptoKit gives the same public key, so a CryptoKit signature is one Beacon accepts.
        let scalar = Data(stride(from: 0, to: v.privateScalarHex.count, by: 2).map {
            UInt8(v.privateScalarHex.dropFirst($0).prefix(2), radix: 16)!
        })
        #expect(try P256.Signing.PrivateKey(rawRepresentation: scalar).publicKey.x963Representation == publicKey.x963Representation)
    }

    @Test func theSimulatorsDeviceKeySignsWhatItsPublicKeyVerifies() throws {
        let key = try DeviceKey.create()
        defer { DeviceKey.forget() }
        let signature = try key.sign(Data("hello".utf8), reason: "test")
        let publicKey = try P256.Signing.PublicKey(x963Representation: key.publicKeyX963)
        #expect(publicKey.isValidSignature(try P256.Signing.ECDSASignature(derRepresentation: signature), for: Data("hello".utf8)))
        #expect(DeviceKey.load()?.publicKeyX963 == key.publicKeyX963)
    }
}

struct PKCETests {
    @Test func rfc7636AppendixB() {
        #expect(PKCE.challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
    }

    @Test func aVerifierIsLongEnoughAndUrlSafe() {
        let verifier = PKCE.verifier()
        #expect(verifier.count >= 43 && !verifier.contains(where: { "+/=".contains($0) }))
        #expect(PKCE.verifier() != verifier)
    }
}

struct DecodingTests {
    @Test func aWorkflowRequestDecodes() throws {
        let request = try Client.decoder.decode(WorkflowRequest.self, from: contract("workflow.json"))
        #expect(request.kind == "decision" && request.options == ["P-256", "P-384"] && request.clearance == 2)
        #expect(request.urgentReason == "expires Friday" && request.consulted?.first?.agent == "beta")
        #expect(!request.planHash.isEmpty && request.isOpen && !request.needsFaceID)
    }

    @Test func aReportAndAReplacedRequestDecode() throws {
        var fields = try JSONSerialization.jsonObject(with: contract("workflow.json")) as! [String: Any]
        fields["replaces_id"] = 7
        fields["report"] = ["outcome": "failed", "note": "the host was down", "by": "alpha", "at": 1.0,
                            "links": [["url": "https://git.example.com/infra/pulls/42", "label": "PR"]]]
        fields["events"] = [["kind": "responded", "to_state": "approved"], ["kind": "state_changed", "to_state": "withdrawn"]]
        let request = try Client.decoder.decode(WorkflowRequest.self, from: JSONSerialization.data(withJSONObject: fields))
        #expect(request.replacesId == 7 && request.report?.outcome == "failed" && request.report?.links?.first?.label == "PR")
        #expect(request.wasApproved)
    }

    @Test func theListDecodes() throws {
        let list = try Client.decoder.decode([WorkflowRequest].self, from: contract("workflows.json"))
        #expect(list.count == 1)
    }

    @Test func aCardDecodesWithItsReferences() throws {
        let card = try Client.decoder.decode(Card.self, from: contract("card.json"))
        #expect(card.references?.first?.url == "https://git.example.com/infra/pulls/42" && card.assignee == "alpha")
    }

    @Test func theVersionCarriesTheAPIThisAppSpeaks() throws {
        let version = try Client.decoder.decode(Version.self, from: contract("version.json"))
        #expect(version.api == supportedAPI)
    }

    @Test func aGuestConversationAndItsHelpDecode() throws {
        let thread = Data(#"{"id":7,"agent":"alpha","title":"t","origin":"app","updated_at":1.0,"unread":0,"last":"x","pinned":false,"guest":"tom@example.com","help_until":99.5}"#.utf8)
        let found = try Client.decoder.decode(ChatThread.self, from: thread)
        #expect(found.guest == "tom@example.com" && found.helpUntil == 99.5)
        let own = Data(#"{"id":8,"agent":"alpha","title":"t","origin":"app","updated_at":1.0,"unread":0,"last":"x"}"#.utf8)  // an older Beacon
        #expect(try Client.decoder.decode(ChatThread.self, from: own).guest == nil)
        let agent = try Client.decoder.decode(ChatAgent.self, from: Data(#"{"id":"alpha","connected_at":1.0,"guest":true,"help_until":null}"#.utf8))
        #expect(agent.guest == true && agent.helpUntil == nil)
        #expect(GuestBar.label("Tom@Example.com", me: "tom@example.com") == "guest")
        #expect(GuestBar.label("tom@example.com", me: "ann@example.com") == "tom as guest")
    }

    @Test func aChatSearchKeepsAPlusAndItsResultDecodes() throws {
        #expect(Chat.searchPath("c++ & čaj") == "/api/chat/search?guests=true&q=c%2B%2B%20%26%20%C4%8Daj")
        let hit = Data(#"{"id":7,"agent":"alpha","title":"t","origin":"app","updated_at":1.0,"unread":0,"last":"x","pinned":false,"guest":null,"message_id":3,"match":"…the hit"}"#.utf8)
        #expect(try Client.decoder.decode(ChatThread.self, from: hit).match == "…the hit")
    }

    @Test func anAnswerThatIsNotAnObjectStillDecodes() throws {
        let json = String(decoding: try contract("workflow.json"), as: UTF8.self)
            .replacingOccurrences(of: "\"response\": null", with: "\"response\": \"just text\"")
        let request = try Client.decoder.decode(WorkflowRequest.self, from: Data(json.utf8))
        #expect(request.response?.text == nil)
    }
}

struct OrderTests {
    @Test func urgentAndSoonestFirstThenWaitingOnTheRequester() throws {
        let base = try JSONSerialization.jsonObject(with: contract("workflow.json")) as! [String: Any]
        func make(_ id: Int, _ state: String, urgent: Bool = false, expires: Double = 100) throws -> WorkflowRequest {
            var fields = base
            fields["id"] = id; fields["state"] = state; fields["expires_at"] = expires
            fields["urgent_reason"] = urgent ? "now" : NSNull()
            return try Client.decoder.decode(WorkflowRequest.self, from: JSONSerialization.data(withJSONObject: fields))
        }
        let items = [try make(1, "approved"), try make(2, "pending", expires: 50), try make(3, "changes_requested"),
                     try make(4, "pending", urgent: true, expires: 90), try make(5, "pending", expires: 10)]
        #expect(RequestsSplitView.sorted(items).map(\.id) == [4, 5, 2, 3, 1])
    }
}

struct NotificationTests {
    private func sent() throws -> [String: [AnyHashable: Any]] {
        try JSONSerialization.jsonObject(with: contract("apns.json")) as! [String: [AnyHashable: Any]]
    }

    @Test func everyCategoryBeaconSendsIsOneTheAppRegisters() throws {
        let registered = Set(Notices.categories().map(\.identifier))
        let used = try sent().values.compactMap { ($0["aps"] as? [String: Any])?["category"] as? String }
        #expect(Set(used) == registered)
    }

    @Test func onlyCL3ApprovalsGetLockScreenActions() throws {
        let actions = Dictionary(uniqueKeysWithValues: Notices.categories().map { ($0.identifier, Set($0.actions.map(\.identifier))) })
        let category = { (name: String) in try (self.sent()[name]?["aps"] as? [String: Any])?["category"] as? String }
        #expect(actions[try category("approve")!] == [Notices.approveAction, Notices.rejectAction, Notices.openAction])
        #expect(actions[try category("human")!] == [Notices.openAction])  // CL4: the app, for Face ID
        #expect(actions[try category("open")!] == [Notices.openAction])
        for action in Notices.categories().flatMap(\.actions) where action.identifier != Notices.openAction {
            #expect(action.options.contains(.authenticationRequired))  // a locked phone cannot approve
        }
    }

    @Test func theRequestToOpenComesFromThePayload() throws {
        let sent = try sent()
        #expect(Notices.workflowID(sent["approve"]!) == 17)
        #expect(Notices.workflowID(sent["human"]!) == 18)
        #expect(Notices.workflowID(sent["plain"]!) == nil)
    }

    @Test func theDeviceTokenIsSentAsLowercaseHex() {
        #expect(Notices.tokenHex(Data([0x0A, 0xFF, 0x00])) == "0aff00")
    }
}

struct FleetDecodingTests {
    private func decode<T: Decodable>(_ type: T.Type, _ name: String) throws -> T {
        try Client.decoder.decode(T.self, from: contract(name))
    }

    @Test func operatorAndMemberViewsOfAgentsBothDecode() throws {
        let full = try decode([Agent].self, "agents.json")
        #expect(full.first?.reach?.endpoint == "http://alpha.test:9900" && full.first?.tags == ["family-a"])
        let trimmed = try decode([Agent].self, "agents-member.json")
        #expect(trimmed.first?.reach?.endpoint == nil && trimmed.first?.memberLogs == false)
        #expect(try decode([String: Availability].self, "availability.json")["alpha"]?.state == "online")
        #expect(try decode([String: Availability].self, "availability-member.json")["alpha"]?.state == "online")
    }

    @Test func statusHealthLogsAndRestartDecode() throws {
        #expect(try decode(AgentStatus.self, "status.json").state == "active")
        #expect(try decode(AgentStatus.self, "status-member.json").subState == "running")
        #expect(try decode([HealthEvent].self, "health-events.json").first?.state == "restarted")
        #expect(try !decode(Logs.self, "logs.json").text.isEmpty)
        let gate = try decode(WouldRun.self, "restart-gate.json")
        #expect(gate.wouldRun && gate.clearance == "CL2")
        #expect(try decode(CommandResult.self, "restart.json").ok)
    }

    @Test func theBoardAndACardsHistoryDecode() throws {
        let cards = try decode([CardSummary].self, "board.json")
        #expect(cards.first?.assignee == "alpha" && Board.states.contains(cards.first!.state))
        // The Mac's list width stays within what reads well, whatever was saved or dragged.
        #expect(ListWidth.within(100) == 280 && ListWidth.within(900) == 460 && ListWidth.within(333) == 333)
        // The Terminal link: only a web page over https is opened.
        let link = try decode(TerminalLink.self, "terminal.json")
        #expect(link.page?.host() == "teleport.example.com")
        #expect(TerminalLink(url: "ssh://root@host").page == nil && TerminalLink(url: nil).page == nil)
        // Columns: what is not moving goes first; a dragged card is told from other dragged text.
        let moving = cards[0]
        let stuck = try Client.decoder.decode(CardSummary.self, from: Data(
            #"{"id": 99, "title": "t", "state": "\#(moving.state)", "updated_at": 0, "stuck": true}"#.utf8))
        #expect(Board.column([moving, stuck], moving.state).map(\.id) == [99, moving.id])
        #expect(Board.droppedCard(Board.dragged(99)) == 99 && Board.droppedCard("99") == nil)
        // The menu offers an approval only under the whole command: long ones, and many-lined ones, do not fit.
        #expect(Menus.showsWhole("rm -r old") && !Menus.showsWhole(String(repeating: "a", count: 401)))
        #expect(!Menus.showsWhole("a" + String(repeating: "\n", count: 8) + "rm -r /"))
        #expect(try decode(Card.self, "card.json").events?.isEmpty == false)
    }

    @Test func anAgentIdWithAnUnderscoreKeepsItsName() throws {
        // convertFromSnakeCase must not rename dictionary keys, or availability would miss such an agent.
        let json = Data(#"{"my_agent": {"state": "online"}}"#.utf8)
        #expect(try Client.decoder.decode([String: Availability].self, from: json)["my_agent"] != nil)
    }

    @Test func aCardChangeSendsOnlyWhatChanged() throws {
        let sent = try JSONSerialization.jsonObject(with: JSONEncoder().encode(CardChange(state: "doing"))) as! [String: Any]
        #expect(Array(sent.keys) == ["state"])
        let blocked = try JSONSerialization.jsonObject(
            with: JSONEncoder().encode(CardChange(state: "blocked", blockedReason: "waiting", waitingOn: "beta"))) as! [String: Any]
        #expect(blocked["blocked_reason"] as? String == "waiting" && blocked["waiting_on"] as? String == "beta")
    }

    @Test func namesDecodeAndAreSuggestedButTheIdIsWritten() throws {
        let profiles = try decode([String: Profile].self, "profiles.json")
        #expect(profiles["alpha"]?.name == "Aster" && profiles["alpha"]?.setHere == true)
        #expect(Profiles.nameAndID("alpha", profiles) == "Aster (alpha)" && Profiles.nameAndID("beta", profiles) == "beta")
        #expect(Chat.suggestions("ask @as", agents: ["alpha", "beta"], profiles: profiles) == ["alpha"])
        #expect(Chat.completing("ask @as", with: "alpha") == "ask @alpha ")
    }

    @Test func aPickedPictureIsCutToASmallSquare() throws {
        let canvas = try #require(CGContext(data: nil, width: 800, height: 400, bitsPerComponent: 8, bytesPerRow: 0,
                                            space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        let png = NSMutableData()
        let writer = try #require(CGImageDestinationCreateWithData(png, "public.png" as CFString, 1, nil))
        CGImageDestinationAddImage(writer, try #require(canvas.makeImage()), nil)
        #expect(CGImageDestinationFinalize(writer))
        func size(_ data: Data?) throws -> [Int] {
            let bytes = try #require(data)
            let source = try #require(CGImageSourceCreateWithData(bytes as CFData, nil))
            let image = try #require(CGImageSourceCreateImageAtIndex(source, 0, nil))
            return [image.width, image.height]
        }
        #expect(try size(Profiles.square(png as Data)) == [256, 256])
        #expect(try size(Pictures.jpeg(png as Data)) == [800, 400])
        #expect(Profiles.square(Data("not a picture".utf8)) == nil)
    }

    @Test func aPreviewBeaconSealedOpensOnlyWithThisPhonesKeyAndConversation() throws {
        let v = try JSONSerialization.jsonObject(with: contract("preview-v1.json")) as! [String: Any]
        let key = try #require(Data(base64Encoded: v["key"] as! String))
        func notice(thread: Int) throws -> ChatNotice {
            try #require(ChatNotice(["beacon": ["agent": "alpha", "from": "beta", "thread": thread, "preview": v["sealed"]!]]))
        }
        let thread = v["thread"] as! Int
        #expect(try notice(thread: thread).preview(key) == v["text"] as? String)
        #expect(try notice(thread: thread).writer == "beta")
        #expect(try notice(thread: thread + 1).preview(key) == nil)
        #expect(try notice(thread: thread).preview(Data(repeating: 0, count: 32)) == nil)
        #expect(try notice(thread: thread).preview(nil) == nil)
        #expect(ChatNotice(["beacon": ["workflow": 1]]) == nil)
    }

    @Test func theExtensionFindsAnAgentsName() {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        defer { try? FileManager.default.removeItem(at: folder) }
        Shared.saveNames(["alpha": "Aster"], in: folder)
        #expect(Shared.name("alpha", in: folder) == "Aster" && Shared.name("beta", in: folder) == nil)
    }

    @Test func aHeldCommandDecodesAndItsNoticeOpensIt() throws {
        let held = try #require(try decode([HermesApproval].self, "hermes-approvals.json").first)
        #expect(held.agent == "alpha" && held.command == "rm -rf /tmp/build" && held.origin == "telegram · Sam")
        #expect(held.isPending(now: Date(timeIntervalSince1970: held.createdAt)))
        #expect(!held.isPending(now: Date(timeIntervalSince1970: held.expiresAt + 1)))
        let sent = try JSONSerialization.jsonObject(with: contract("apns.json")) as! [String: [String: Any]]
        let userInfo: [AnyHashable: Any] = sent["hermes"]!
        #expect(Notices.approvalID(userInfo) == 6 && Notices.secretsAgent(userInfo) == nil && Notices.chat(userInfo) == nil)
        #expect(Notices.approvalID(sent["chat"]!) == nil)
    }

    @Test func aQuestionDecodesShowsInItsConversationAndItsNoticeOpensIt() throws {
        let all = try decode([HermesQuestion].self, "hermes-questions.json")
        let asked = try #require(all.first)
        let now = Date(timeIntervalSince1970: asked.createdAt)
        #expect(asked.choices == ["Yes", "No"] && asked.threadId != nil && asked.platform == "beacon")
        #expect(HermesQuestion.waiting(in: asked.threadId, all, now: now) == asked)
        #expect(HermesQuestion.waiting(in: 999, all, now: now) == nil && HermesQuestion.waiting(in: nil, all, now: now) == nil)
        #expect(HermesQuestion.waiting(in: asked.threadId, all, now: Date(timeIntervalSince1970: asked.expiresAt + 1)) == nil)
        let sent = try JSONSerialization.jsonObject(with: contract("apns.json")) as! [String: [String: Any]]
        let userInfo: [AnyHashable: Any] = sent["question"]!
        #expect(Notices.questionID(userInfo) == 8 && Notices.approvalID(userInfo) == nil && Notices.secretsAgent(userInfo) == nil)
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(QuestionReply(picked: [1]))) as! [String: Any]
        #expect(body["picked"] as? [Int] == [1] && body["skip"] as? Bool == false)
    }

    @Test func agentsAreFoundByNameHostOrTag() throws {
        let agents = try decode([Agent].self, "agents.json")
        #expect(AgentsView.matching(agents, "FAMILY").count == 1 && AgentsView.matching(agents, "h1").count == 1)
        #expect(AgentsView.matching(agents, "nothing").isEmpty && AgentsView.matching(agents, "  ").count == 1)
    }
}

struct AgentTextTests {
    @Test func anAgentsLinkIsNeverTappableAndItsAddressIsShown() {
        let shown = AgentText.render("Please check [the **PR**](https://evil.example/x) and <https://ok.example> now")
        #expect(shown.runs.allSatisfy { $0.link == nil })
        #expect(String(shown.characters) == "Please check the PR (https://evil.example/x) and https://ok.example now")
    }

    @Test func otherMarkdownStillRenders() {
        let shown = AgentText.render("1. Publish the **new** key")
        #expect(String(shown.characters) == "1. Publish the new key")
        #expect(shown.runs.contains { $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true })
    }

    @Test func onlyWebAddressesBecomeLinksAndEachOnce() throws {
        var fields = try JSONSerialization.jsonObject(with: contract("card.json")) as! [String: Any]
        fields["links"] = [["url": "tel:123"], ["url": "file:///etc/passwd"],
                           ["url": "https://git.example.com/infra/pulls/42", "label": "again"], ["url": "https://b.example"]]
        let card = try Client.decoder.decode(Card.self, from: JSONSerialization.data(withJSONObject: fields))
        #expect(card.sources.map(\.url.absoluteString) == ["https://git.example.com/infra/pulls/42", "https://b.example"])
    }
}

struct MineTests {
    private func make(_ id: Int, to: String, from: String = "alpha", state: String = "pending", sent: Bool = false) throws -> WorkflowRequest {
        var fields = try JSONSerialization.jsonObject(with: contract("workflow.json")) as! [String: Any]
        fields["id"] = id; fields["eligible_responder"] = to; fields["requester"] = from; fields["state"] = state
        fields["require_human"] = sent; fields["urgent_reason"] = NSNull()
        return try Client.decoder.decode(WorkflowRequest.self, from: JSONSerialization.data(withJSONObject: fields))
    }

    @Test func whatWaitsOnMeComesApart() throws {
        let items = [try make(1, to: "human"), try make(2, to: "Tom@Example.com"), try make(3, to: "beta"),
                     try make(4, to: "beta", sent: true), try make(5, to: "ann@example.com"),
                     try make(6, to: "human", from: "tom@example.com"), try make(7, to: "human", state: "approved")]
        let split = RequestsSplitView.split(items, me: "tom@example.com")
        #expect(split.mine.map(\.id).sorted() == [1, 2, 4])
        #expect(split.others.map(\.id).sorted() == [3, 5, 6, 7])
        #expect(RequestsSplitView.split(items, me: nil).mine.isEmpty)
    }

    @Test func notificationStateIsSaidInWords() {
        #expect(SettingsView.describe(.denied) == "Off" && SettingsView.describe(.authorized) == "On")
        #expect(SettingsView.describe(.notDetermined) == "Not asked yet" && SettingsView.describe(nil) == "-")
    }
}

struct SecretTests {
    @Test func theAnswersDecode() throws {
        #expect(try Client.decoder.decode(Secrets.Names.self, from: contract("secrets.json")).names == ["db-password"])
        #expect(try Client.decoder.decode(Secrets.Revealed.self, from: contract("secret-reveal.json")).value == "correct horse")
        #expect(try Client.decoder.decode(Secrets.Saved.self, from: contract("secret-put.json")).path.hasSuffix("api-key"))
    }

    @Test func aNameIsCheckedAsBeaconChecksIt() {
        for good in ["a", "api-key", "db_password.v2", String(repeating: "x", count: 64)] { #expect(Secrets.isName(good)) }
        for bad in ["", "-a", ".env", "a b", "a/b", "a?b", "é", String(repeating: "x", count: 65)] { #expect(!Secrets.isName(bad)) }
    }

    @Test func aPasteCarriesItsConfirmation() throws {
        let sent = try JSONSerialization.jsonObject(with: JSONEncoder().encode(Secrets.Paste(name: "k", value: "v"))) as! [String: Any]
        #expect(sent["confirm"] as? Bool == true && sent["value"] as? String == "v")
    }

    @Test func aTappedSecretNoticeNamesItsAgent() throws {
        let sent = try JSONSerialization.jsonObject(with: contract("apns.json")) as! [String: [AnyHashable: Any]]
        #expect(Notices.secretsAgent(sent["secret"]!) == "alpha" && Notices.workflowID(sent["secret"]!) == nil)
        #expect(Notices.secretsAgent(sent["plain"]!) == nil)
    }

    @Test func nothingBeaconAnswersIsCachedOnDisk() {
        #expect(Client.session.configuration.urlCache?.diskCapacity ?? 0 == 0)
    }
}

struct ProjectTests {
    @Test func theListAndAProjectDecode() throws {
        let list = try Client.decoder.decode([ProjectSummary].self, from: contract("projects.json"))
        #expect(list.first?.name == "infra" && list.first?.cards["todo"] == 1 && list.first?.isActivity == false)
        #expect(list.contains { $0.name == "housekeeping" && $0.isActivity })
        let project = try Client.decoder.decode(Project.self, from: contract("project.json"))
        #expect(project.can.steer && project.state == "active" && !project.isClosed)
        #expect(project.milestones.first?.due == "2026-12-01" && project.status == "Waiting for the approval")
        #expect(project.cardList.count == 1 && !project.events.isEmpty && project.links.first?.label == "repo")
    }

    @Test func anActivityHasAPurposeAndObjectivesAndIsRetiredNotAbandoned() throws {
        let activity = try Client.decoder.decode(Project.self, from: contract("project-activity.json"))
        #expect(activity.isActivity && activity.doneWhen == nil && !activity.isClosed)
        #expect(activity.milestones.first?.title == "Disks under 80%")
        #expect(Projects.stateName("abandoned", activity: true) == "retired" && Projects.stateName("abandoned", activity: false) == "abandoned")
        #expect(Projects.stateName("paused", activity: true) == "paused")
        #expect(ChatCards.draft(project: 3, activity: true) == "About Beacon activity %3: ")
    }

    @Test func progressCountsWhatIsLeft() {
        #expect(Projects.progress(["todo": 1, "doing": 1, "done": 3]) == "2 open · 3 done")
        #expect(Projects.progress([:]) == "no cards")
    }

    @Test func aChangeSendsOnlyWhatChanged() throws {
        let sent = try JSONSerialization.jsonObject(with: JSONEncoder().encode(ProjectChange(state: "paused"))) as! [String: Any]
        #expect(Array(sent.keys) == ["state"])  // never "owner": leaving it out keeps it
    }

    @Test func aMembersCardSaysWhetherTheyMayChangeIt() throws {
        #expect(try Client.decoder.decode(Card.self, from: contract("card-member.json")).can?.change == true)
        #expect(try Client.decoder.decode(Card.self, from: contract("card.json")).mayChange)  // an operator: no `can`
    }

    @Test func aTappedProjectNoticeNamesIt() throws {
        let sent = try JSONSerialization.jsonObject(with: contract("apns.json")) as! [String: [AnyHashable: Any]]
        #expect(Notices.projectID(sent["project"]!) == 3 && Notices.projectID(sent["secret"]!) == nil)
    }

    @Test func aReviewAskedOfAClassSaysSo() throws {
        var fields = try JSONSerialization.jsonObject(with: contract("workflow.json")) as! [String: Any]
        for (asked, label) in [("role:reviewer", "any reviewer"), ("human", "a person"), ("beta", "beta")] {
            fields["eligible_responder"] = asked
            let request = try Client.decoder.decode(WorkflowRequest.self, from: JSONSerialization.data(withJSONObject: fields))
            #expect(request.responderLabel == label)
        }
    }
}

struct ChatTests {
    private func decode<T: Decodable>(_ type: T.Type, _ name: String) throws -> T {
        try Client.decoder.decode(T.self, from: contract(name))
    }

    @Test func whatBeaconAnswersDecodes() throws {
        let agents = try decode([ChatAgent].self, "chat-agents.json")
        #expect(agents.first?.id == "alpha" && agents.first?.connectedAt != nil)
        #expect(try decode([ChatThread].self, "chat-threads.json").first?.agent == "alpha")
        let answer = try decode(ChatAnswer.self, "chat-thread.json")
        #expect(answer.messages.map(\.sender) == ["owner", "agent"] && answer.rev > 0)
        #expect(try decode(ChatMessage.self, "chat-sent.json").state == "queued")
    }

    @Test func otherConversationsDecode() throws {
        let found = try decode(ChatSessions.self, "chat-sessions.json")
        #expect(found.sessions.first?.name == "Otter plans" && found.hints == ["telegram:42"])
        #expect(try decode(ChatHistory.self, "chat-history.json").messages.first?.role == "user")
        #expect(try decode(ChatThread.self, "chat-continued.json").origin == "continued")
    }

    @Test func anAgentsModelsDecodeAndAChoiceIsSentAsBeaconReadsIt() throws {
        let list = try decode(AgentModels.self, "agent-models.json")
        #expect(list.provider == "openrouter" && list.providers.first?.models.isEmpty == false)
        #expect(list.tasks.first?.task == "vision" && list.tasks.first?.provider == "auto")
        #expect(try decode(AgentModels.self, "agent-models-set.json").warning.isEmpty == false)
        #expect(try decode(WouldRun.self, "agent-models-gate.json").clearance == "CL2")
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(
            ModelChoice(task: "default", provider: "openrouter", model: "a/b"))) as? [String: AnyHashable]
        #expect(body == ["task": "default", "provider": "openrouter", "model": "a/b", "confirm": true])
    }

    @Test func aModelForAConversationIsTheOneCommandBeaconLetsThrough() {
        #expect(Models.command(model: "anthropic/claude-sonnet-5.5", provider: "openrouter")
                == "/model anthropic/claude-sonnet-5.5 --provider openrouter --session")
        #expect(Models.isModel("anthropic/claude-sonnet-5.5:free"))
        for bad in ["", "--global", "a b", "-x", String(repeating: "a", count: 201)] { #expect(!Models.isModel(bad)) }
    }

    @Test func changedMessagesReplaceAndKeepTheOrder() throws {
        let answer = try decode(ChatAnswer.self, "chat-thread.json")
        let merged = Chat.merge(answer.messages, [answer.messages[1], answer.messages[0]])
        #expect(merged.map(\.id) == answer.messages.map(\.id))
    }

    @Test func aMessageIsSentAsBeaconReadsIt() throws {
        let body = String(decoding: try JSONEncoder().encode(ChatSend(text: "yes", replyTo: 3)), as: UTF8.self)
        #expect(body.contains("\"reply_to\":3") && !body.contains("agent"))
    }

    @Test func anApprovalPromptIsRecognisedOnlyWhileItIsTheLastThingSaid() throws {
        func message(_ id: Int, _ sender: String, _ text: String) throws -> ChatMessage {
            try Client.decoder.decode(ChatMessage.self, from: JSONSerialization.data(withJSONObject: [
                "id": id, "sender": sender, "text": text, "state": "delivered", "created_at": 1.0, "final": true, "rev": id]))
        }
        let prompt = try message(1, "agent", "Dangerous command requires approval: rm -rf x. Reply `/approve` to execute")
        #expect(Chat.awaitsApproval([prompt]))
        #expect(!Chat.awaitsApproval([prompt, try message(2, "owner", "/deny")]))
        #expect(!Chat.awaitsApproval([try message(3, "agent", "You can type /approve when asked.")]))
    }

    @Test func aTappedChatNoticeOpensTheConversationNotTheSecrets() throws {
        let sent = try JSONSerialization.jsonObject(with: contract("apns.json")) as! [String: [AnyHashable: Any]]
        let chat = sent["chat"]!
        #expect(Notices.chat(chat) == ChatTarget(agent: "alpha", thread: 5))
        #expect(Notices.secretsAgent(chat) == nil && Notices.workflowID(chat) == nil)
        #expect(Notices.secretsAgent(sent["secret"]!) == "alpha" && Notices.chat(sent["secret"]!) == nil)
    }
}

struct SoundTests {
    @Test func theAppShipsEveryToneBeaconMayName() throws {
        let named = try JSONDecoder().decode([String].self, from: contract("sounds.json"))
        #expect(named == Tones.files)
        for tone in named {
            #expect(Tones.url(tone) != nil, "\(tone).wav is not in the app's bundle")
        }
        #expect(Tones.url("default") == nil && Tones.url("none") == nil && Tones.url("../x") == nil)
    }

    @Test func theChoiceIsKeptAndSentAsBeaconReadsIt() throws {
        let defaults = try #require(UserDefaults(suiteName: "sounds-test"))
        defaults.removePersistentDomain(forName: "sounds-test")
        #expect(SoundChoices.load(from: defaults) == SoundChoices())
        SoundChoices(requests: "bell", urgent: "default", chat: "none").save(to: defaults)
        #expect(SoundChoices.load(from: defaults).chat == "none")
        let sent = String(decoding: try JSONEncoder().encode(SoundChoices.load(from: defaults)), as: UTF8.self)
        #expect(sent.contains("\"requests\":\"bell\""))
    }
}

struct WaitingTests {
    @Test func theBadgeAndTheStuckFlagDecode() throws {
        let waiting = try Client.decoder.decode(Waiting.self, from: contract("badge.json"))
        #expect(waiting.requests >= 0 && waiting.chats >= 0)
        let cards = try Client.decoder.decode([CardSummary].self, from: contract("board.json"))
        #expect(cards.allSatisfy { $0.stuck == false })
    }

    @Test func aTappedStuckCardsNoticeNamesTheCards() throws {
        let sent = try JSONSerialization.jsonObject(with: contract("apns.json")) as! [String: [AnyHashable: Any]]
        let notice = sent["cards"]!
        #expect(Notices.cardIDs(notice) == [4, 7] && Notices.workflowID(notice) == nil)
        #expect(Notices.chat(notice) == nil && Notices.secretsAgent(notice) == nil && Notices.projectID(notice) == nil)
        #expect((notice["aps"] as? [String: Any])?["badge"] as? Int == 3)
        #expect(Notices.cardIDs(sent["chat"]!) == nil)
    }
}

struct MarkdownTests {
    @Test func headingsListsAndCheckboxes() {
        #expect(Markdown.blocks("## Plan\n\n- one\n  - two\n    wrapped\n3. three\n- [x] done\n- [ ] open") == [
            .heading(level: 2, text: "Plan"), .item(depth: 0, marker: "•", text: "one"),
            .item(depth: 1, marker: "•", text: "two\nwrapped"), .item(depth: 0, marker: "3.", text: "three"),
            .item(depth: 0, marker: "☑", text: "done"), .item(depth: 0, marker: "☐", text: "open")])
    }

    @Test func codeIsKeptAsWrittenAndAnOpenFenceHoldsTheRest() {
        #expect(Markdown.blocks("Run:\n```sh\n# not a heading\n  ls | wc\n```\ndone") == [
            .paragraph("Run:"), .code(language: "sh", text: "# not a heading\n  ls | wc"), .paragraph("done")])
        #expect(Markdown.blocks("```\nstill writing\n- x") == [.code(language: "", text: "still writing\n- x")])
        #expect(Markdown.blocks("```inline``` stays") == [.paragraph("```inline``` stays")])
    }

    @Test func tablesQuotesAndRules() {
        #expect(Markdown.blocks("| Item | Cost |\n|---|--:|\n| a \\| b | 1 |\n| short |\n\n> quoted\n> - item\n\n---") == [
            .table(header: ["Item", "Cost"], rows: [["a | b", "1"], ["short", ""]]),
            .quote([.paragraph("quoted"), .item(depth: 0, marker: "•", text: "item")]), .rule])
        #expect(Markdown.blocks("a | b is not a table") == [.paragraph("a | b is not a table")])
    }

    @Test func hostileInputIsOnlyText() {
        _ = Markdown.blocks(String(repeating: ">", count: 5000))
        _ = Markdown.blocks(String(repeating: "|", count: 5000) + "\n|-|\n|")
        #expect(Markdown.blocks("") == [] && Markdown.blocks("#nospace") == [.paragraph("#nospace")])
        // Links stay untappable: every line goes through AgentText.render.
        let cell = AgentText.render("[here](https://elsewhere.example.com)")
        #expect(cell.runs.allSatisfy { $0.link == nil })
    }
}

struct ActivityTests {
    private func message(_ id: Int, _ text: String, kind: String? = nil, sender: String = "agent") throws -> ChatMessage {
        var fields: [String: Any] = ["id": id, "sender": sender, "text": text, "state": "delivered", "created_at": 1.0,
                                     "final": true, "rev": id]
        fields["kind"] = kind
        return try Client.decoder.decode(ChatMessage.self, from: JSONSerialization.data(withJSONObject: fields))
    }

    @Test func toolCallsAreOneRowAndAnOlderBeaconStillDecodes() throws {
        #expect(try message(1, "terminal · ls", kind: "activity").isActivity)
        #expect(try !message(2, "hello").isActivity)
        #expect(ActivityRow.title("terminal · ls", working: false) == "terminal · ls")
        #expect(ActivityRow.title("a\nb\nc", working: false) == "3 steps")
        #expect(ActivityRow.title("a\nb", working: true) == "Working: b")
    }

    @Test func activityAfterAPromptDoesNotHideItsButtons() throws {
        let prompt = try message(1, "Dangerous command requires approval. Reply `/approve`")
        #expect(Chat.awaitsApproval([prompt, try message(2, "read_file", kind: "activity")]))
        #expect(!Chat.awaitsApproval([prompt, try message(3, "/approve", sender: "owner")]))
    }
}

struct FileTests {
    @Test func aFileMessageDecodes() throws {
        let json: [String: Any] = ["id": 1, "sender": "agent", "text": "r.pdf", "state": "delivered", "created_at": 1.0,
                                   "final": true, "rev": 1, "kind": "file",
                                   "file": ["name": "r.pdf", "size": 2048, "mime": "application/pdf"]]
        let message = try Client.decoder.decode(ChatMessage.self, from: JSONSerialization.data(withJSONObject: json))
        #expect(message.file?.name == "r.pdf" && message.file?.size == 2048 && !message.isActivity)
    }

    @Test func whatCanLoadSomethingIsNeverPreviewed() {
        for name in ["a.html", "b.SVG", "c.xml", "noextension"] { #expect(!ChatFiles.previewable(name)) }
        for name in ["a.pdf", "b.jpg", "c.txt", "d.docx"] { #expect(ChatFiles.previewable(name)) }
    }

    @Test func aNameCannotLeaveItsFolderAndAKeptFileCanBeCleared() throws {
        #expect(ChatFiles.safeName("../../x/passwd") == "passwd" && ChatFiles.safeName("..") == "file")
        let url = try ChatFiles.keep(Data("hi".utf8), name: "../note.txt")
        #expect(url.path().hasPrefix(ChatFiles.folder.path()) && url.lastPathComponent == "note.txt")
        ChatFiles.clear()
        #expect(!FileManager.default.fileExists(atPath: url.path()))
    }

    @Test func theUploadAddressSurvivesAnyNameAndText() throws {
        let path = ChatFiles.uploadPath(agent: "alpha", thread: 7, name: "a+b & c.pdf", text: "1+1=2?")
        let parts = try #require(URLComponents(string: path))
        #expect(parts.path == "/api/chat/files" && path.contains("a%2Bb%20%26%20c.pdf"))
        #expect(parts.queryItems?.first { $0.name == "text" }?.value == "1+1=2?")
        #expect(ChatFiles.tooLarge(Data(count: ChatFiles.maxBytes + 1)) != nil && ChatFiles.tooLarge(Data(count: 10)) == nil)
    }
}

struct ProjectEditTests {
    @Test func onlyWhatChangedIsSent() throws {
        let project = try Client.decoder.decode(Project.self, from: contract("project.json"))
        let same = ProjectChange.edits(from: project, name: project.name, goal: project.goal, doneWhen: project.doneWhen ?? "",
                                       owner: project.owner ?? "", status: project.status ?? "")
        #expect(same.isEmpty)
        let renamed = ProjectChange.edits(from: project, name: "  New name ", goal: project.goal, doneWhen: "Later",
                                          owner: "", status: project.status ?? "")
        let sent = try JSONSerialization.jsonObject(with: JSONEncoder().encode(renamed)) as? [String: String]
        #expect(sent?["name"] == "New name" && sent?["done_when"] == "Later" && sent?["goal"] == nil && sent?["status"] == nil)
    }
}

struct PastedTests {
    @Test func aPastedFileKeepsItsNameAndAPictureBecomesAJPEG() throws {
        let url = FileManager.default.temporaryDirectory.appending(path: "notes.txt")
        try Data("hello".utf8).write(to: url)
        defer { try? FileManager.default.removeItem(at: url) }
        #expect(Pasted.file(url) == Attachment(name: "notes.txt", data: Data("hello".utf8)))
        // A link is not a file: nothing is fetched.
        #expect(Pasted.file(URL(string: "https://elsewhere.example.com/x.png")!) == nil)
        let png = try #require(Data(base64Encoded: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="))
        let picture = try #require(Pasted.picture(png))
        #expect(picture.name == "photo.jpg" && picture.data.starts(with: [0xFF, 0xD8]))
        #expect(Pasted.picture(Data("words".utf8)) == nil)
    }
}

struct ChatCardTests {
    private func links(_ text: String) -> [String] {
        let linked = ChatCards.linked(AgentText.render(text))
        return linked.runs.compactMap { run in run.link.map { "\(String(linked[run.range].characters))=\($0.absoluteString)" } }
    }

    @Test func onlyCardNumbersBecomeLinks() {
        #expect(links("See #12 and (#7), not a#3 or v#4x.") == ["#12=beacon-card:12", "#7=beacon-card:7"])
        #expect(links("**bold** #5") == ["#5=beacon-card:5"])
        #expect(links("[#9](https://elsewhere.example.com) and https://x.example.com/#8").allSatisfy { $0.hasSuffix("beacon-card:9") })
        #expect(ChatCards.number(URL(string: "beacon-card:12")!) == 12)
        #expect(ChatCards.number(URL(string: "https://elsewhere.example.com/12")!) == nil)
    }

    @Test func requestsAreToldFromCards() {
        #expect(links("!4 on card #5") == ["!4=beacon-request:4", "#5=beacon-card:5"])
        #expect(links("Workflow request #6, workflow #7 and handoff #8")
                == ["#6=beacon-request:6", "#7=beacon-request:7", "#8=beacon-request:8"])
        #expect(links("project #3, milestone #2, PR #15, pull request #16, issue #9 and a != 1!").isEmpty)
        // Another tracker's numbers are not cards, and a percentage is not a project.
        #expect(links("Mantis #123, ticket #4, bug #5, up 50% and 100%3").isEmpty)
        #expect(ChatCards.requestNumber(URL(string: "beacon-request:6")!) == 6)
        #expect(ChatCards.number(URL(string: "beacon-request:6")!) == nil)
    }

    @Test func aCardsTitleComesFromTheFirstLineThatSaysSomething() {
        #expect(ChatCards.title(from: "\n## \n- Prune the snapshots\nmore") == "Prune the snapshots")
        #expect(ChatCards.title(from: String(repeating: "x", count: 300)).count == 120)
    }

    @Test func aConversationAboutACardQuotesNothingFromIt() {
        #expect(ChatCards.draft(card: 4) == "About Beacon card #4: ")
        #expect(ChatCards.draft(project: 3) == "About Beacon project %3: ")
        // A project's number is not a card's: it has its own sign, and its own link.
        #expect(links(ChatCards.draft(project: 3)) == ["%3=beacon-project:3"])
        #expect(ChatCards.projectNumber(URL(string: "beacon-project:3")!) == 3)
        #expect(ChatCards.draft(request: 9, card: 4) == "About your Beacon request !9 on card #4: ")
    }
}

struct AppLinkTests {
    private func link(_ text: String) -> AppLink? { URL(string: text).flatMap { AppLink($0) } }

    @Test func aLinkNamesOneThingAndNothingElseIsFollowed() {
        #expect(link("beacon://card/12") == .card(12))
        #expect(link("beacon://request/4") == .request(4))
        #expect(link("beacon://project/3") == .project(3))
        #expect(link("beacon://agent/alpha-1") == .agent("alpha-1"))
        #expect(link("beacon://fleet/bravo") == .fleet("bravo"))
        for other in ["beacon://card/", "beacon://card/x", "beacon://card/12/approve", "beacon://card/12?do=it",
                      "beacon://agent/../x", "beacon://policy", "https://card/12", "beacon-card:12"] {
            #expect(link(other) == nil, "\(other)")
        }
    }
}

struct MentionTests {
    @Test func namesAreOfferedWhileAnAtWordIsTyped() {
        let agents = ["alpha", "bravo", "alpine"]
        #expect(Chat.suggestions("@al", agents: agents) == ["alpha", "alpine"])
        #expect(Chat.suggestions("ask @", agents: agents) == agents)
        #expect(Chat.suggestions("mail me@al", agents: agents) == [])
        #expect(Chat.suggestions("@alpha ", agents: agents) == [] && Chat.suggestions("@bravo", agents: agents) == [])
        #expect(Chat.completing("ask @al", with: "alpha") == "ask @alpha ")
    }
}

struct OwnToneTests {
    private func folder() throws -> URL {
        let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString, directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        return folder
    }

    @Test func aShortSoundIsKeptAsCustomWavAndALongOneRefused() throws {
        let place = try folder()
        defer { try? FileManager.default.removeItem(at: place) }
        let source = try #require(Tones.url("ping"))
        let target = place.appending(path: "custom.wav")
        try Tones.importTone(from: source, to: target)
        try Tones.importTone(from: source, to: target)  // again: replaced
        #expect(try Data(contentsOf: target).starts(with: Data("RIFF".utf8)))

        // 31 seconds of silence at 8 kHz.
        let long = place.appending(path: "long.wav")
        do {
            let format = try #require(AVAudioFormat(standardFormatWithSampleRate: 8000, channels: 1))
            let file = try AVAudioFile(forWriting: long, settings: format.settings)
            let buffer = try #require(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 248_000))
            buffer.frameLength = 248_000
            try file.write(from: buffer)
        }
        #expect(throws: (any Error).self) { try Tones.importTone(from: long, to: place.appending(path: "no.wav")) }
        let text = place.appending(path: "not-a-sound.wav")
        try Data("hello".utf8).write(to: text)
        #expect(throws: (any Error).self) { try Tones.importTone(from: text, to: place.appending(path: "no.wav")) }
        #expect(!FileManager.default.fileExists(atPath: place.appending(path: "no.wav").path()))
    }
}

struct ChatSettingsTests {
    @Test func settingsAreSentAndReadAsBeaconHasThem() throws {
        let sent = String(decoding: try JSONEncoder().encode(ChatSettings(chat: true, chatLocal: false, chatIds: ["telegram:1"])), as: UTF8.self)
        #expect(sent.contains("\"chat_local\":false") && sent.contains("\"chat_ids\":[\"telegram:1\"]") && sent.contains("\"confirm\":true"))
        let saved = try Client.decoder.decode(ChatSaved.self, from: contract("chat-settings.json"))
        #expect(saved.chat && !saved.chatLocal && saved.chatIds == ["telegram:1"])
        #expect(ChatSettings.ids(from: " telegram:1, ,signal:a ") == ["telegram:1", "signal:a"])
    }
}

struct UpdateTests {
    @Test func onlyABuildGivenAFeedAndItsKeyUpdates() {
        #expect(!UpdateSettings.configured([:]))
        #expect(!UpdateSettings.configured(["SUFeedURL": "", "SUPublicEDKey": ""]))
        #expect(!UpdateSettings.configured(["SUFeedURL": "https://example.org/appcast.xml", "SUPublicEDKey": ""]))
        #expect(UpdateSettings.configured(["SUFeedURL": "https://example.org/appcast.xml", "SUPublicEDKey": "key"]))
    }
}

struct FleetInventoryTests {
    private func decode<T: Decodable>(_ type: T.Type, _ name: String) throws -> T {
        try Client.decoder.decode(T.self, from: contract(name))
    }

    @Test func theInventoryAndItsChangesDecode() throws {
        let rows = try decode([FleetRow].self, "inventory.json")
        let row = try #require(rows.first)
        #expect(row.id == "alpha" && row.state == "active" && row.runtime == "systemd" && row.freshness == "current")
        #expect(row.diskFreeMb == 150_000 && row.backupLocalAge == 3600 && row.backupOffhostAge == nil)
        #expect(row.plugins?.first?.name == "chat" && row.via == nil)
        #expect(row.attention == ["Hermes differs from record", "1 setting differs"])
        let changes = try decode([FleetChange].self, "inventory-changes.json")
        #expect(FleetText.change(try #require(changes.first)) == "hermes: 0.23.4 → 0.23.5")
    }

    @Test func theWordsAreThePagesWords() throws {
        let row = try #require(try decode([FleetRow].self, "inventory.json").first)
        #expect(FleetText.record(row.drift) == "differs")
        #expect(FleetText.drift(row.drift) == "Hermes commit bbbbbbb: differs\nenv:KEY: missing")
        #expect(FleetText.size(150_000) == "146.5 GB" && FleetText.size(900) == "900 MB" && FleetText.size(nil) == "unknown")
        #expect(FleetText.ago(7) == "7 s ago" && FleetText.ago(3600) == "60 min ago" && FleetText.ago(10_800) == "3 h ago")
        #expect(FleetText.ago(259_200) == "3 days ago" && FleetText.ago(nil) == "never")
        // No stamp is no evidence: unknown, not never.
        #expect(FleetText.backup(nil) == "unknown" && FleetText.backup(3600) == "60 min ago")
    }

    @Test func aSettingNameKeepsItsUnderscores() throws {
        let json = #"{"id":"a","host":"h","state":"active","sync":"unknown","freshness":"current","attention":[],"disk_free_mb":5,"#
            + #""drift":{"error":null,"hermes":null,"settings":{"agent.max_turns":"match"}}}"#
        let row = try Client.decoder.decode(FleetRow.self, from: Data(json.utf8))
        #expect(row.drift.settings == ["agent.max_turns": "match"] && row.diskFreeMb == 5)
        #expect(FleetText.record(row.drift) == "matches")
    }
}

/// The same cases as the web page's scheduleWords (tests/test_schedule_words.py).
struct ScheduleTests {
    @Test func schedulesReadInWordsAsOnTheWebPage() throws {
        let cases = try JSONSerialization.jsonObject(with: contract("schedule-words.json")) as! [String: Any]
        for (expression, words) in cases {
            #expect(CronJob.words(expression) == words as? String, "\(expression)")
        }
    }

    @Test func aFailedRunIsReadFromBeaconsAnswer() throws {
        let job = try #require(try Client.decoder.decode([CronJob].self, from: contract("cron-jobs.json")).first)
        #expect(job.lastRun == Date(timeIntervalSince1970: 1_795_680_000))  // 2026-11-26 08:00 UTC, microseconds cut
        #expect(job.group == .attention)
        #expect(job.failure == "ssh: timed out")
        #expect(job.command?.action == "restart")
    }
}

struct ElsewhereTests {
    @Test func otherConversationsAreGroupedByWhereTheyWereSaid() throws {
        let answer = try Client.decoder.decode([ElsewhereAgent].self, from: contract("chat-elsewhere.json"))
        let groups = ElsewhereAgent.groups(answer)
        #expect(groups.map(\.platform) == ["Terminal"])
        #expect(groups[0].rows.first?.session.name == "Otter plans")
        #expect(ChatSession(id: "x", source: "deltachat", title: "", preview: "", updatedAt: nil).platform == "Delta Chat")
        #expect(ChatSession(id: "x", source: "irc", title: "", preview: "", updatedAt: nil).platform == "Irc")
    }
}

struct EditTests {
    private let agent: [String: Any] = [
        "id": "a", "type": "hermes", "host": "old", "profile": "p", "owner": NSNull(), "tags": ["x"], "templates": [],
        "desired": ["model": ["default": "m"]], "future": 1,
        "reach": ["endpoint": "http://old:1/", "network": "n", "chat": true],
    ]

    @Test func anAgentEditChangesWhatWasEditedAndKeepsTheRest() throws {
        var edits = AgentEdits(agent)
        edits.host = " new "
        edits.endpoint = "http://new:2/"
        edits.tags = "x, y,, "
        edits.bind = ""
        let out = try edits.record(applying: agent)
        #expect(out["host"] as? String == "new")
        #expect(out["tags"] as? [String] == ["x", "y"])
        #expect(out["future"] as? Int == 1)
        let reach = try #require(out["reach"] as? [String: Any])
        #expect(reach["endpoint"] as? String == "http://new:2/")
        #expect(reach["chat"] as? Bool == true)  // not on this form, so as it was
        #expect(reach["bind"] is NSNull)
        #expect(out["member_logs"] == nil)  // not touched
    }

    @Test func anEmptyEndpointTakesTheAgentOutOfTheMesh() throws {
        var edits = AgentEdits(agent)
        edits.endpoint = ""
        #expect(edits.leavesMesh)
        #expect(try edits.record(applying: agent)["reach"] is NSNull)
    }

    @Test func badInputIsRefusedBeforeItIsSent() {
        var edits = AgentEdits(agent)
        edits.desired = "[1]"
        #expect(throws: EditError.self) { try edits.record(applying: agent) }
        edits.desired = "{}"
        edits.host = " "
        #expect(throws: EditError.self) { try edits.record(applying: agent) }
    }

    @Test func aHostKeepsOneLoginOnly() throws {
        var edits = HostEdits(["id": "h", "address": "1.2.3.4", "ssh": ["user": "u", "key": "/k", "port": 22]])
        #expect(!edits.usesConfigFile)
        edits.usesConfigFile = true
        edits.configFile = "/c"
        let ssh = try #require(try edits.record(applying: [:])["ssh"] as? [String: Any])
        #expect(ssh["config_file"] as? String == "/c")
        #expect(ssh["key"] is NSNull)
        edits.ssh = false
        #expect(try edits.record(applying: [:])["ssh"] is NSNull)
    }
}
