import Foundation
import Testing
@testable import FreefallCore

/// The app-to-brain link: the client's half. `contract/link.json` holds the
/// values the brain computes (tests/test_link.py checks the Python side).
@Suite struct BrainLinkTests {
    static let contract: JSONValue? = {
        var dir = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        for _ in 0..<6 {
            let file = dir.appendingPathComponent("contract/link.json")
            if let data = try? Data(contentsOf: file) { return try? JSONDecoder().decode(JSONValue.self, from: data) }
            dir = dir.deletingLastPathComponent()
        }
        return nil
    }()

    static func bytes(hex: String) -> [UInt8] {
        let digits = Array(hex.utf8).map { UInt8($0 < 58 ? $0 - 48 : $0 - 87) }
        return stride(from: 0, to: digits.count, by: 2).map { digits[$0] << 4 | digits[$0 + 1] }
    }

    let token = String(repeating: "5f", count: 32)
    let mine = "00112233445566778899aabbccddeeff"
    let theirs = "ffeeddccbbaa99887766554433221100"

    func created(protocolVersion: Int? = BrainLink.protocolVersion, nonce: String?, proof: String?) -> JSONValue {
        var auth: [String: JSONValue] = [:]
        if let nonce { auth["nonce"] = .string(nonce) }
        if let proof { auth["proof"] = .string(proof) }
        var data: [String: JSONValue] = ["session": "s1", "brain": "freefall/0.2", "auth": .object(auth)]
        if let protocolVersion { data["protocol"] = .number(Double(protocolVersion)) }
        return .object(data)
    }

    func brainProof(_ token: String, _ clientNonce: String, _ serverNonce: String) -> String {
        BrainLink.proof(token: token, role: .brain, clientNonce: clientNonce, serverNonce: serverNonce)
    }

    @Test func thisSideComputesWhatTheContractSays() throws {
        let contract = try #require(Self.contract, "contract/link.json was not found above \(#filePath)")
        #expect(contract["protocol"]?.int == BrainLink.protocolVersion)
        #expect(contract["token_env"]?.string == BrainLink.tokenEnv)
        let sha = contract["sha256"]?.array ?? []
        #expect(sha.count >= 5)
        for entry in sha {
            let text = try #require(entry["text"]?.string)
            #expect(SHA256.hex(SHA256.hash(Array(text.utf8))) == entry["hex"]?.string, "sha256 of \(text.debugDescription)")
        }
        let macs = contract["hmac_sha256"]?.array ?? []
        #expect(macs.count == 3)
        for entry in macs {
            let key = Self.bytes(hex: try #require(entry["key_hex"]?.string))
            let message = try #require(entry["message"]?.string)
            #expect(SHA256.hex(SHA256.hmac(key: key, message: Array(message.utf8))) == entry["hex"]?.string, "hmac of \(message)")
        }
        let proofs = contract["proofs"]?.array ?? []
        #expect(proofs.count == 3)
        for entry in proofs {
            let token = try #require(entry["token"]?.string)
            let c = try #require(entry["client_nonce"]?.string)
            let s = try #require(entry["server_nonce"]?.string)
            #expect(BrainLink.proof(token: token, role: .brain, clientNonce: c, serverNonce: s) == entry["brain"]?.string)
            #expect(BrainLink.proof(token: token, role: .client, clientNonce: c, serverNonce: s) == entry["client"]?.string)
        }
        for n in contract["nonces"]?["valid"]?.array ?? [] { #expect(BrainLink.isNonce(n.string ?? "")) }
        for n in contract["nonces"]?["invalid"]?.array ?? [] { #expect(!BrainLink.isNonce(n.string ?? "x")) }
    }

    @Test func noncesAreFreshAndWellFormed() {
        let nonces = (0..<50).map { _ in BrainLink.newNonce() }
        #expect(nonces.allSatisfy(BrainLink.isNonce))
        #expect(Set(nonces).count == 50)
    }

    @Test func sessionCreateCarriesTheProtocolAndANonceButNeverTheToken() throws {
        let h = BrainLink.Handshake(token: token, nonce: mine)
        #expect(h.createFields == ["protocol": 2, "auth": ["nonce": .string(mine)]])
        let sent = String(decoding: try JSONEncoder().encode(JSONValue.object(h.createFields)), as: UTF8.self)
        #expect(!sent.contains(token))
    }

    @Test func aBrainThatHoldsTheTokenIsTrustedAndGetsTheClientsProof() {
        let h = BrainLink.Handshake(token: token, nonce: mine)
        let verdict = h.check(created: created(nonce: theirs, proof: brainProof(token, mine, theirs)))
        #expect(verdict == .trusted(proof: BrainLink.proof(token: token, role: .client, clientNonce: mine, serverNonce: theirs)))
    }

    @Test func aListenerThatCannotProveItIsRefused() {
        let h = BrainLink.Handshake(token: token, nonce: mine)
        let other = String(repeating: "0", count: 64)
        let attempts: [JSONValue] = [
            created(nonce: theirs, proof: brainProof(other, mine, theirs)),  // another token
            created(nonce: theirs, proof: brainProof(token, theirs, mine)),  // an answer to another nonce
            created(nonce: theirs, proof: BrainLink.proof(token: token, role: .client, clientNonce: mine, serverNonce: theirs)),  // our own proof sent back
            created(nonce: theirs, proof: nil),
            created(nonce: nil, proof: brainProof(token, mine, theirs)),
            created(nonce: "short", proof: brainProof(token, mine, "short")),
            created(nonce: theirs, proof: ""),
            ["session": "s1", "protocol": 2],  // a brain from before the link was authenticated
            ["session": "s1", "protocol": 2, "auth": "yes"],
        ]
        for attempt in attempts {
            #expect(h.check(created: attempt) == .refused(BrainLink.notTheBrain))
        }
    }

    @Test func anotherProtocolVersionIsNamedBeforeAnythingElse() {
        let h = BrainLink.Handshake(token: token, nonce: mine)
        let good = brainProof(token, mine, theirs)
        guard case .refused(let old) = h.check(created: created(protocolVersion: nil, nonce: theirs, proof: good)),
              case .refused(let newer) = h.check(created: created(protocolVersion: 3, nonce: theirs, proof: good))
        else {
            Issue.record("a brain speaking another protocol was trusted")
            return
        }
        #expect(old.contains("an older protocol") && old.contains("make app"))
        #expect(newer.contains("protocol 3") && newer.contains("protocol 2"))
    }

    @Test func withoutATokenNothingIsTrusted() {
        let h = BrainLink.Handshake(token: nil, nonce: mine)
        #expect(h.check(created: created(nonce: theirs, proof: brainProof(token, mine, theirs))) == .refused(BrainLink.noToken))
    }

    @Test func theTokenComesFromTheEnvironmentOrTheFile() {
        let file = "/Users/me/.freefall/link-token"
        let stored = String(repeating: "ab", count: 32)
        func token(env: [String: String] = [:], files: [String: String] = [:]) -> String? {
            BrainLink.token(environment: env, home: "/Users/me", read: { files[$0] })
        }
        #expect(BrainLink.tokenPath(home: "/Users/me") == file)
        #expect(token(files: [file: stored + "\n"]) == stored)
        #expect(token(env: [BrainLink.tokenEnv: String(repeating: "x", count: 40)], files: [file: stored]) == String(repeating: "x", count: 40))
        #expect(token() == nil)
        #expect(token(files: [file: "too short"]) == nil)
        #expect(token(env: [BrainLink.tokenEnv: "short"], files: [file: stored]) == nil)  // a bad override is not papered over
        #expect(token(env: [BrainLink.tokenEnv: "  "], files: [file: stored]) == stored)
    }

    @Test func beforeTrustOnlySessionCreateGoesOutAndNothingComesIn() {
        var gate = BrainLink.Gate(handshake: BrainLink.Handshake(token: token, nonce: mine))
        #expect(gate.maySend(type: EventType.sessionCreate))
        for type in [EventType.mediaFrameMeta, EventType.clientState, EventType.inputTextAppend, EventType.sessionAuth] {
            #expect(!gate.maySend(type: type))
        }
        // An unproven listener sends commands straight away: none is handled.
        #expect(gate.received(type: EventType.commands, data: ["cmds": []]) == .ignore)
        #expect(gate.received(type: EventType.confirmRequest, data: [:]) == .ignore)
        #expect(!gate.trusted)

        let step = gate.received(type: EventType.sessionCreated, data: created(nonce: theirs, proof: brainProof(token, mine, theirs)))
        #expect(step == .begin(proof: BrainLink.proof(token: token, role: .client, clientNonce: mine, serverNonce: theirs)))
        #expect(gate.trusted && gate.maySend(type: EventType.mediaFrameMeta))
        #expect(gate.received(type: EventType.commands, data: ["cmds": []]) == .deliver)
        #expect(gate.received(type: EventType.sessionCreated, data: [:]) == .ignore)  // only one session per connection
    }

    @Test func aRefusedListenerStaysRefused() {
        var gate = BrainLink.Gate(handshake: BrainLink.Handshake(token: token, nonce: mine))
        #expect(gate.received(type: EventType.sessionCreated, data: created(nonce: theirs, proof: "nope")) == .refuse(BrainLink.notTheBrain))
        // It may not try again on the same connection, even with a proof it has now learned.
        let late = created(nonce: theirs, proof: brainProof(token, mine, theirs))
        #expect(gate.received(type: EventType.sessionCreated, data: late) == .ignore)
        #expect(gate.received(type: EventType.commands, data: [:]) == .ignore)
        #expect(!gate.trusted && !gate.maySend(type: EventType.mediaFrameMeta) && gate.refused == BrainLink.notTheBrain)
    }
}
