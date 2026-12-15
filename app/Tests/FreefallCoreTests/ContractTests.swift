import Foundation
import Testing
@testable import FreefallCore

/// The command grammar's contract: `contract/commands.json` at the repo root.
///
/// The brain judges a line and this client runs it, so both parsers must read
/// every line the same way. This suite runs the Swift parser against the
/// shared cases; `tests/test_contract.py` runs the Python one against the same
/// file.
@Suite struct ContractTests {
    static let contract: JSONValue? = {
        var dir = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        for _ in 0..<6 {
            let file = dir.appendingPathComponent("contract/commands.json")
            if let data = try? Data(contentsOf: file) { return try? JSONDecoder().decode(JSONValue.self, from: data) }
            dir = dir.deletingLastPathComponent()
        }
        return nil
    }()

    static func n(_ i: Int) -> JSONValue { .number(Double(i)) }

    /// A parsed command as the contract writes it.
    static func shape(_ c: Command) -> JSONValue {
        switch c {
        case .move(let x, let y): return ["verb": "move", "x": n(x), "y": n(y)]
        case .double(let x, let y): return ["verb": "double", "x": n(x), "y": n(y)]
        case .click(let x, let y, let button, let count):
            return ["verb": "click", "x": n(x), "y": n(y), "button": .string(button.rawValue), "count": n(count)]
        case .drag(let x1, let y1, let x2, let y2): return ["verb": "drag", "x1": n(x1), "y1": n(y1), "x2": n(x2), "y2": n(y2)]
        case .scroll(let x, let y, let dx, let dy): return ["verb": "scroll", "x": n(x), "y": n(y), "dx": n(dx), "dy": n(dy)]
        case .inspect(let x, let y, let w, let h): return ["verb": "inspect", "x": n(x), "y": n(y), "w": n(w), "h": n(h)]
        case .type(let text): return ["verb": "type", "text": .string(text)]
        case .say(let text): return ["verb": "say", "text": .string(text)]
        case .done(let text): return ["verb": "done", "text": .string(text)]
        case .note(let text): return ["verb": "note", "text": .string(text)]
        case .press(let keys): return ["verb": "press", "keys": .array(keys.map { .string($0) })]
        case .hold(let key): return ["verb": "hold", "key": .string(key)]
        case .release(let key): return ["verb": "release", "key": .string(key)]
        case .holdMouse(let button): return ["verb": "hold", "key": "mouse", "button": .string(button.rawValue)]
        case .releaseMouse: return ["verb": "release", "key": "mouse"]
        case .wait(let ms): return ["verb": "wait", "ms": n(ms)]
        case .taskAdd(let text): return ["verb": "task", "op": "add", "text": .string(text)]
        case .taskActivate(let id): return ["verb": "task", "op": "activate", "id": n(id)]
        case .taskDone(let id): return ["verb": "task", "op": "done", "id": n(id)]
        }
    }

    static func outcome(_ parsed: ParsedLine?) -> JSONValue {
        guard let parsed else { return ["prose": true] }
        switch parsed.result {
        case .command(let c): return ["command": shape(c)]
        case .rejected(let reason): return ["rejected": .string(reason)]
        }
    }

    static func expected(_ entry: JSONValue) -> JSONValue {
        var out: [String: JSONValue] = [:]
        for key in ["command", "rejected", "prose"] {
            if let value = entry[key] { out[key] = value }
        }
        return .object(out)
    }

    @Test func theContractFileIsFound() {
        #expect(Self.contract != nil, "contract/commands.json was not found above \(#filePath)")
    }

    @Test func everyLineIsWhatTheContractSays() throws {
        let contract = try #require(Self.contract)
        let width = try #require(contract["frame"]?["width"]?.int)
        let height = try #require(contract["frame"]?["height"]?.int)
        var checked = 0
        for group in contract["groups"]?.array ?? [] {
            let name = group["name"]?.string ?? "?"
            for entry in group["cases"]?.array ?? [] where entry["only"] == nil {
                let line = try #require(entry["line"]?.string)
                let unbounded = entry["unbounded"]?.bool ?? false
                func parse(_ text: String) -> JSONValue {
                    Self.outcome(CommandParser.parse(text, width: unbounded ? nil : width, height: unbounded ? nil : height))
                }
                #expect(parse(line) == Self.expected(entry), "\(name): \(line.debugDescription)")
                if let canonical = entry["canonical"]?.string {
                    // What the brain sends for this command must read as the same command here.
                    #expect(parse(canonical) == Self.expected(entry), "\(name): canonical \(canonical.debugDescription)")
                }
                checked += 1
            }
        }
        #expect(checked > 200)
    }

    @Test func streamedTextSplitsIntoTheSameLines() throws {
        let contract = try #require(Self.contract)
        let width = try #require(contract["frame"]?["width"]?.int)
        let height = try #require(contract["frame"]?["height"]?.int)
        let streams = contract["streams"]?.array ?? []
        #expect(!streams.isEmpty)
        for stream in streams {
            let name = stream["name"]?.string ?? "?"
            var parser = LineParser(width: width, height: height)
            var results: [ParsedLine] = []
            for chunk in stream["chunks"]?.array ?? [] { results += parser.feed(chunk.string ?? "") }
            results += parser.flush()
            #expect(JSONValue.array(results.map { Self.outcome($0) }) == stream["results"], "\(name)")
            #expect(JSONValue.array(parser.prose.map { .string($0) }) == stream["prose"], "\(name): prose")
        }
    }

    @Test func theKeyTablesAreTheContractOnes() throws {
        let keys = try #require(Self.contract?["keys"])
        #expect(JSONValue.object(Keys.codes.mapValues { Self.n(Int($0)) }) == keys["codes"])
        #expect(JSONValue.object(Keys.aliases.mapValues { .string($0) }) == keys["aliases"])
        #expect(JSONValue.array(Keys.modifiers.sorted().map { .string($0) }) == keys["modifiers"])
    }
}
