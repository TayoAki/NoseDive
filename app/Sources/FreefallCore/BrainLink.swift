import Foundation

/// SHA-256 and HMAC-SHA256 (FIPS 180-4, RFC 2104) in plain Swift. The core has
/// no platform frameworks, so its tests run on Linux as well as on a Mac; these
/// are checked against the published vectors and against Python's hashlib in
/// `contract/link.json`.
enum SHA256 {
    static let k: [UInt32] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ]

    static func rotr(_ x: UInt32, _ n: UInt32) -> UInt32 { (x >> n) | (x << (32 - n)) }

    static func hash(_ message: [UInt8]) -> [UInt8] {
        var h: [UInt32] = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]
        var m = message
        let bits = UInt64(message.count) &* 8
        m.append(0x80)
        while m.count % 64 != 56 { m.append(0) }
        for shift in stride(from: 56, through: 0, by: -8) { m.append(UInt8((bits >> UInt64(shift)) & 0xff)) }
        var w = [UInt32](repeating: 0, count: 64)
        for block in stride(from: 0, to: m.count, by: 64) {
            for i in 0..<16 {
                let j = block + i * 4
                w[i] = UInt32(m[j]) << 24 | UInt32(m[j + 1]) << 16 | UInt32(m[j + 2]) << 8 | UInt32(m[j + 3])
            }
            for i in 16..<64 {
                let s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3)
                let s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10)
                w[i] = w[i - 16] &+ s0 &+ w[i - 7] &+ s1
            }
            var a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], last = h[7]
            for i in 0..<64 {
                let big1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)
                let choose = (e & f) ^ (~e & g)
                let t1 = last &+ big1 &+ choose &+ k[i] &+ w[i]
                let big0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)
                let majority = (a & b) ^ (a & c) ^ (b & c)
                let t2 = big0 &+ majority
                last = g
                g = f
                f = e
                e = d &+ t1
                d = c
                c = b
                b = a
                a = t1 &+ t2
            }
            h[0] = h[0] &+ a
            h[1] = h[1] &+ b
            h[2] = h[2] &+ c
            h[3] = h[3] &+ d
            h[4] = h[4] &+ e
            h[5] = h[5] &+ f
            h[6] = h[6] &+ g
            h[7] = h[7] &+ last
        }
        return h.flatMap { [UInt8($0 >> 24), UInt8(($0 >> 16) & 0xff), UInt8(($0 >> 8) & 0xff), UInt8($0 & 0xff)] }
    }

    static func hmac(key: [UInt8], message: [UInt8]) -> [UInt8] {
        var block = key.count > 64 ? hash(key) : key
        block += [UInt8](repeating: 0, count: 64 - block.count)
        let inner = hash(block.map { $0 ^ 0x36 } + message)
        return hash(block.map { $0 ^ 0x5c } + inner)
    }

    static func hex(_ bytes: [UInt8]) -> String {
        let digits = Array("0123456789abcdef".unicodeScalars)
        var out = String.UnicodeScalarView()
        for b in bytes {
            out.append(digits[Int(b >> 4)])
            out.append(digits[Int(b & 0x0f)])
        }
        return String(out)
    }
}

/// Who is on the other end of the app-to-brain link. Mirror of
/// `freefall/server/link.py`; read that file's header for the reasoning.
///
/// The brain port is a TCP port on this Mac: anything can listen on it before
/// the brain does. This client streams the screen and microphone to whatever
/// answers and runs the commands it sends back, so before it sends anything
/// else each side proves it can read a token only this user can read
/// (`~/.freefall/link-token`), without sending the token:
///
///     client  session.create   {protocol, auth: {nonce: C}}
///     brain   session.created  {protocol, auth: {nonce: S, proof: HMAC(token, brain, C, S)}}
///     client  session.auth     {proof: HMAC(token, client, C, S)}
public enum BrainLink {
    public static let protocolVersion = 2
    public static let tokenEnv = "FREEFALL_LINK_TOKEN"
    public static let minTokenChars = 32

    public enum Role: String, Sendable { case brain, client }

    public static func tokenPath(home: String) -> String { home + "/.freefall/link-token" }

    /// The link token: FREEFALL_LINK_TOKEN when set, else the token file the
    /// brain creates on first start. nil when there is none or it is too short.
    public static func token(environment: [String: String], home: String, read: (String) -> String?) -> String? {
        let given = (environment[tokenEnv] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let found = given.isEmpty ? (read(tokenPath(home: home)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines) : given
        return found.unicodeScalars.count >= minTokenChars ? found : nil
    }

    /// The token for this process, read from its environment and home directory.
    public static func localToken() -> String? {
        token(environment: ProcessInfo.processInfo.environment, home: NSHomeDirectory(),
              read: { try? String(contentsOfFile: $0, encoding: .utf8) })
    }

    public static func newNonce() -> String {
        var generator = SystemRandomNumberGenerator()
        return SHA256.hex((0..<16).map { _ in UInt8.random(in: 0...255, using: &generator) })
    }

    /// 32 lower-case hex digits.
    public static func isNonce(_ s: String) -> Bool {
        let u = Array(s.unicodeScalars)
        return u.count == 32 && u.allSatisfy { ("0"..."9").contains($0) || ("a"..."f").contains($0) }
    }

    /// What `role` sends to show it holds `token`.
    public static func proof(token: String, role: Role, clientNonce: String, serverNonce: String) -> String {
        let message = ["freefall-link-v1", role.rawValue, clientNonce, serverNonce].joined(separator: "\n")
        return SHA256.hex(SHA256.hmac(key: Array(token.utf8), message: Array(message.utf8)))
    }

    /// Compare without stopping at the first difference.
    static func same(_ a: String, _ b: String) -> Bool {
        let x = Array(a.utf8), y = Array(b.utf8)
        guard x.count == y.count else { return false }
        var diff: UInt8 = 0
        for i in 0..<x.count { diff |= x[i] ^ y[i] }
        return diff == 0
    }

    public static let notTheBrain =
        "The program answering at the brain address is not your Freefall brain: it could not prove it knows this Mac's link token. Nothing was sent to it."
    public static let noToken =
        "No link token on this Mac (~/.freefall/link-token). Start the brain once with: freefall serve. For a brain on another machine, copy its token into FREEFALL_LINK_TOKEN."

    /// The client's half of the exchange for one connection.
    public struct Handshake: Sendable {
        public let token: String?
        public let nonce: String

        public init(token: String?, nonce: String = BrainLink.newNonce()) {
            self.token = token
            self.nonce = nonce
        }

        /// What `session.create` carries besides the session's own fields.
        public var createFields: [String: JSONValue] {
            ["protocol": .number(Double(BrainLink.protocolVersion)), "auth": ["nonce": .string(nonce)]]
        }

        public enum Verdict: Equatable, Sendable {
            /// The brain is the brain: send this proof back as `session.auth`.
            case trusted(proof: String)
            /// Plain words for the user. Send nothing more and close.
            case refused(String)
        }

        /// Check the data of `session.created`.
        public func check(created: JSONValue) -> Verdict {
            let theirs = created["protocol"]?.int
            guard theirs == BrainLink.protocolVersion else {
                let spoken = theirs.map { "protocol \($0)" } ?? "an older protocol"
                return .refused("The brain speaks \(spoken) and this app speaks protocol \(BrainLink.protocolVersion). Update both: in the Freefall folder, run make app.")
            }
            guard let token else { return .refused(BrainLink.noToken) }
            guard let serverNonce = created["auth"]?["nonce"]?.string, BrainLink.isNonce(serverNonce),
                  let sent = created["auth"]?["proof"]?.string,
                  BrainLink.same(sent, BrainLink.proof(token: token, role: .brain, clientNonce: nonce, serverNonce: serverNonce))
            else { return .refused(BrainLink.notTheBrain) }
            return .trusted(proof: BrainLink.proof(token: token, role: .client, clientNonce: nonce, serverNonce: serverNonce))
        }
    }

    /// What may pass on a connection before and after the brain has proved itself.
    /// The session asks this for every event in either direction, so the rule
    /// lives in one place: until the brain is trusted, the client sends only
    /// `session.create` and acts on nothing it receives but `session.created`.
    public struct Gate: Sendable {
        public let handshake: Handshake
        public private(set) var trusted = false
        public private(set) var refused: String?

        public init(handshake: Handshake) { self.handshake = handshake }

        public enum Step: Equatable, Sendable {
            /// Not trusted yet (or already refused): drop the event.
            case ignore
            /// The brain proved itself: send `session.auth` with this proof, then start.
            case begin(proof: String)
            /// Tell the user why and close the connection.
            case refuse(String)
            /// A trusted brain's event: handle it.
            case deliver
        }

        public mutating func received(type: String, data: JSONValue) -> Step {
            if refused != nil { return .ignore }
            if trusted { return type == EventType.sessionCreated ? .ignore : .deliver }
            guard type == EventType.sessionCreated else { return .ignore }
            switch handshake.check(created: data) {
            case .trusted(let proof):
                trusted = true
                return .begin(proof: proof)
            case .refused(let why):
                refused = why
                return .refuse(why)
            }
        }

        /// May the client send this event now? Media and state wait for trust.
        public func maySend(type: String) -> Bool { trusted || type == EventType.sessionCreate }
    }
}
