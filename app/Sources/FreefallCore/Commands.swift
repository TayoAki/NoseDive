import Foundation

/// Line-command grammar, mirror of `freefall/commands.py`.
///
///     move X Y            click X Y [left|right|middle] [xN]     double X Y
///     drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
///     press KEY[+KEY]     hold KEY | release KEY                  wait MS
///     hold mouse [left|right|middle] | release mouse
///     inspect X Y W H     say "short spoken reply"                done "summary"
///     task add "..." | task activate ID | task done ID | note "..."
///
/// Every line is a command (the first word is a verb and the rest fits the
/// grammar exactly), rejected (a verb, and the rest does not fit) or prose
/// (anything else, nil). Decoration is forgiven: bullets, numbering,
/// backticks, commas between numbers, `click(10, 20)` and curly quotes around
/// text. What the line says is not: text must be quoted and a command takes
/// its own arguments and no others.
///
/// The brain sends lines it builds from commands it has already parsed and
/// judged, so this parser must read them exactly as the Python one does.
/// `contract/commands.json` holds the cases both must agree on; both test
/// suites run it. Structural work is done on Unicode scalars, as Python does
/// it on code points.
public enum MouseButton: String, Codable, Sendable { case left, right, middle }

public enum Command: Equatable, Sendable {
    case move(x: Int, y: Int)
    case click(x: Int, y: Int, button: MouseButton, count: Int)
    case double(x: Int, y: Int)
    case drag(x1: Int, y1: Int, x2: Int, y2: Int)
    case scroll(x: Int, y: Int, dx: Int, dy: Int)
    case type(text: String)
    case press(keys: [String])
    case hold(key: String)
    case release(key: String)  // "all" releases everything
    case holdMouse(button: MouseButton)
    case releaseMouse
    case wait(ms: Int)
    case inspect(x: Int, y: Int, w: Int, h: Int)
    case say(text: String)
    case done(text: String)
    case note(text: String)
    case taskAdd(text: String)
    case taskActivate(id: Int)
    case taskDone(id: Int)

    public var verb: String {
        switch self {
        case .move: return "move"
        case .click: return "click"
        case .double: return "double"
        case .drag: return "drag"
        case .scroll: return "scroll"
        case .type: return "type"
        case .press: return "press"
        case .hold, .holdMouse: return "hold"
        case .release, .releaseMouse: return "release"
        case .wait: return "wait"
        case .inspect: return "inspect"
        case .say: return "say"
        case .done: return "done"
        case .note: return "note"
        case .taskAdd, .taskActivate, .taskDone: return "task"
        }
    }

    /// Commands that change the outside world.
    public var isMutating: Bool { ["click", "double", "drag", "type", "press", "hold", "scroll"].contains(verb) }

    /// The screenshot point a pointer command acts on (first point for drag).
    public var point: (x: Int, y: Int)? {
        switch self {
        case .move(let x, let y), .click(let x, let y, _, _), .double(let x, let y), .scroll(let x, let y, _, _):
            return (x, y)
        case .drag(let x1, let y1, _, _): return (x1, y1)
        case .inspect(let x, let y, let w, let h): return (x + w / 2, y + h / 2)
        default: return nil
        }
    }
}

public struct ParsedLine: Equatable, Sendable {
    public var raw: String
    public var index: Int
    public var result: Result
    public enum Result: Equatable, Sendable {
        case command(Command)
        case rejected(String)
    }
    public var command: Command? { if case .command(let c) = result { return c }; return nil }
}

public enum CommandParser {
    public static let maxWaitMs = 10_000
    public static let maxTypeChars = 2_000
    static let verbs: Set<String> = [
        "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
        "wait", "inspect", "say", "done", "task", "note",
    ]
    static let verbAliases: [String: String] = [
        "doubleclick": "double", "double_click": "double", "dblclick": "double",
        "rightclick": "click", "right_click": "click", "mouse_move": "move", "hover": "move",
        "key": "press", "hotkey": "press", "keypress": "press", "sleep": "wait",
        "finish": "done", "write": "type",
    ]
    static let stringVerbs: Set<String> = ["type", "say", "done", "note"]
    /// A quoted argument opens and closes with quotes of one family. Curly
    /// quotes only ever delimit: inside the text they stay as written.
    static let quoteFamilies: [Set<Unicode.Scalar>] = [["\"", "“", "”", "„"], ["'", "‘", "’"]]

    static func trim(_ s: String) -> String { s.trimmingCharacters(in: .whitespacesAndNewlines) }
    static func string(_ scalars: ArraySlice<Unicode.Scalar>) -> String { String(String.UnicodeScalarView(scalars)) }
    static func isDigit(_ u: Unicode.Scalar) -> Bool { ("0"..."9").contains(u) }
    static func isVerbLetter(_ u: Unicode.Scalar) -> Bool {
        ("a"..."z").contains(u) || ("A"..."Z").contains(u) || u == "_"
    }
    /// A letter or a number in any script: what may not follow a verb ("click1", "typeé").
    static func isWord(_ u: Unicode.Scalar) -> Bool {
        switch u.properties.generalCategory {
        case .uppercaseLetter, .lowercaseLetter, .titlecaseLetter, .modifierLetter, .otherLetter: return true
        default: return u.properties.numericType != nil
        }
    }

    static func unescape(_ inner: ArraySlice<Unicode.Scalar>) -> String {
        var out = String.UnicodeScalarView()
        var i = inner.startIndex
        while i < inner.endIndex {
            let ch = inner[i]
            if ch == "\\", i + 1 < inner.endIndex {
                let n = inner[i + 1]
                switch n {
                case "n": out.append("\n")
                case "t": out.append("\t")
                case "\"", "'", "\\": out.append(n)
                default: out.append("\\"); out.append(n)
                }
                i += 2
                continue
            }
            out.append(ch)
            i += 1
        }
        return String(out)
    }

    /// The inside of one quoted argument with escapes resolved; nil when
    /// `text` is not exactly one quoted string.
    static func quoted(_ text: String) -> String? {
        let u = Array(text.unicodeScalars)
        guard u.count >= 2 else { return nil }
        for family in quoteFamilies where family.contains(u[0]) && family.contains(u[u.count - 1]) {
            return unescape(u[1..<(u.count - 1)])
        }
        return nil
    }

    static func clean(_ line: String) -> String {
        var s = trim(line)
        // one prefix: bullets, "1." / "1)", or backticks
        if let r = s.range(of: #"^(?:[-*•>]+[ \t]*|[0-9]+[.)][ \t]+|`+)"#, options: .regularExpression) {
            s.removeSubrange(r)
        }
        var u = Array(s.unicodeScalars)
        while u.last == "`" { u.removeLast() }
        s = trim(string(u[...]))
        // click(10, 20) -> click 10, 20
        u = Array(s.unicodeScalars)
        var n = 0
        while n < u.count, isVerbLetter(u[n]) { n += 1 }
        if n > 0, n < u.count, u[n] == "(" {
            var end = u.count
            if u[end - 1] == ";" { end -= 1 }
            while end > 0, u[end - 1] == " " || u[end - 1] == "\t" { end -= 1 }
            if end - 1 > n, u[end - 1] == ")" {
                s = string(u[..<n]) + " " + string(u[(n + 1)..<(end - 1)])
            }
        }
        return s
    }

    /// ASCII digits, an optional sign and an optional fraction: "12", "-3", "10.6".
    static func isNumber(_ t: String) -> Bool {
        var u = Array(t.unicodeScalars)[...]
        if u.first == "-" { u = u.dropFirst() }
        let whole = u.prefix(while: isDigit)
        guard !whole.isEmpty else { return false }
        u = u.dropFirst(whole.count)
        if u.isEmpty { return true }
        guard u.first == "." else { return false }
        u = u.dropFirst()
        return !u.isEmpty && u.allSatisfy(isDigit)
    }

    /// One whole value (pixels, milliseconds) from one token, or nil.
    static func number(_ t: String) -> Int? {
        guard isNumber(t), let d = Double(t), d >= Double(Int32.min), d <= Double(Int32.max) else { return nil }
        return Int(d.rounded(.toNearestOrEven))
    }

    /// True when a point is written as a 0-1 fraction of the screen ("0.52 0.31").
    static func fraction(_ x: String, _ y: String) -> Bool {
        guard x.contains(".") || y.contains("."), let dx = Double(x), let dy = Double(y) else { return false }
        return (0...1).contains(dx) && (0...1).contains(dy)
    }

    /// Parse one line. nil for blank lines, comments and prose.
    public static func parse(_ line: String, width: Int? = nil, height: Int? = nil, index: Int = 0) -> ParsedLine? {
        let s = clean(line)
        if s.isEmpty || s.hasPrefix("#") || s.hasPrefix("//") { return nil }
        let u = Array(s.unicodeScalars)
        var n = 0
        while n < u.count, isVerbLetter(u[n]) { n += 1 }
        guard n > 0 else { return nil }
        if n < u.count, isWord(u[n]) { return nil }  // "click1 2", "typeé": the first word is not a verb
        let verbRaw = string(u[..<n]).lowercased()
        let verb = verbAliases[verbRaw] ?? verbRaw
        guard verbs.contains(verb) else { return nil }
        let rest = trim(string(u[n...]))
        let sentence = ("A"..."Z").contains(u[0])

        func ok(_ c: Command) -> ParsedLine { ParsedLine(raw: s, index: index, result: .command(c)) }
        func bad(_ r: String) -> ParsedLine { ParsedLine(raw: s, index: index, result: .rejected(r)) }
        /// The arguments are not this verb's. A capitalised line is a sentence
        /// that happens to start with a verb, unless its arguments start like a
        /// command's (`attempt`); every other line is a command gone wrong.
        func misshapen(_ r: String, attempt: Bool = false) -> ParsedLine? { attempt || !sentence ? bad(r) : nil }
        func inBounds(_ x: Int, _ y: Int) -> Bool {
            guard let w = width, let h = height else { return x >= 0 && y >= 0 }
            return x >= 0 && x < w && y >= 0 && y < h
        }

        if stringVerbs.contains(verb) {
            let r = Array(rest.unicodeScalars)
            let arg = r.first == ":" ? trim(string(r.dropFirst())) : rest
            if arg.isEmpty, verb == "done" { return sentence ? nil : ok(.done(text: "")) }  // a bare "done" ends the task
            guard let text = quoted(arg) else {
                let opened = arg.unicodeScalars.first.map { f in quoteFamilies.contains { $0.contains(f) } } ?? false
                return misshapen("\(verb) needs its text in quotes: \(verb) \"...\"", attempt: opened)
            }
            switch verb {
            case "type":
                if text.isEmpty { return bad("type needs text") }
                if text.unicodeScalars.count > maxTypeChars { return bad("type text longer than \(maxTypeChars) chars") }
                return ok(.type(text: text))
            case "say": return ok(.say(text: text))
            case "done": return ok(.done(text: text))
            default: return ok(.note(text: text))
            }
        }

        let tokens = rest.unicodeScalars.split(whereSeparator: { $0 == " " || $0 == "," || $0 == "\t" }).map { String($0) }
        let numeric = tokens.first.map(isNumber) ?? false

        func numbers(_ n: Int) -> [Int]? {
            guard tokens.count >= n else { return nil }
            var out: [Int] = []
            for t in tokens.prefix(n) {
                guard let v = number(t) else { return nil }
                out.append(v)
            }
            return out
        }
        /// Refuse anything written after the `n` arguments a verb takes.
        func only(_ n: Int, _ usage: String) -> ParsedLine? {
            tokens.count > n ? bad("\(verb) takes \(usage) and nothing else (found '\(tokens[n])')") : nil
        }
        /// Refuse the point at tokens[i], tokens[i + 1] when it is not a pixel inside the screenshot.
        func offScreen(_ i: Int, _ name: String = "point") -> ParsedLine? {
            if fraction(tokens[i], tokens[i + 1]) {
                return bad("\(name) \(tokens[i]),\(tokens[i + 1]) is a fraction of the screen; write screenshot pixels")
            }
            guard let x = number(tokens[i]), let y = number(tokens[i + 1]), inBounds(x, y) else {
                return bad("\(name) \(number(tokens[i]) ?? 0),\(number(tokens[i + 1]) ?? 0) outside screenshot")
            }
            return nil
        }

        switch verb {
        case "move", "double", "click":
            guard let xy = numbers(2) else { return misshapen("\(verb) needs X Y", attempt: numeric) }
            if verb != "click", let refused = only(2, "X Y") { return refused }
            if let refused = offScreen(0) { return refused }
            if verb == "move" { return ok(.move(x: xy[0], y: xy[1])) }
            if verb == "double" { return ok(.double(x: xy[0], y: xy[1])) }
            var button: MouseButton = (verbRaw == "rightclick" || verbRaw == "right_click") ? .right : .left
            var count = 1
            for t in tokens.dropFirst(2) {
                let tl = Array(t.lowercased().unicodeScalars)
                if let b = MouseButton(rawValue: t.lowercased()) {
                    button = b
                } else if tl.count >= 2, tl[0] == "x", tl.dropFirst().allSatisfy(isDigit) {
                    count = tl.count == 2 ? Int(string(tl[1...])) ?? 0 : 0
                } else {
                    return bad("unknown click option '\(t)'")
                }
            }
            if !(1...3).contains(count) { return bad("click count must be 1-3") }
            return ok(.click(x: xy[0], y: xy[1], button: button, count: count))
        case "drag":
            guard let v = numbers(4) else { return misshapen("drag needs X1 Y1 X2 Y2", attempt: numeric) }
            if let refused = only(4, "X1 Y1 X2 Y2") ?? offScreen(0, "drag point") ?? offScreen(2, "drag point") { return refused }
            return ok(.drag(x1: v[0], y1: v[1], x2: v[2], y2: v[3]))
        case "scroll":
            guard let v = numbers(4) else { return misshapen("scroll needs X Y DX DY", attempt: numeric) }
            if let refused = only(4, "X Y DX DY") ?? offScreen(0, "scroll point") { return refused }
            return ok(.scroll(x: v[0], y: v[1], dx: v[2], dy: v[3]))
        case "inspect":
            guard let v = numbers(4) else { return misshapen("inspect needs X Y W H", attempt: numeric) }
            if let refused = only(4, "X Y W H") ?? offScreen(0, "inspect point") { return refused }
            if v[2] <= 0 || v[3] <= 0 { return bad("inspect needs positive W H") }
            return ok(.inspect(x: v[0], y: v[1], w: v[2], h: v[3]))
        case "press":
            if rest.isEmpty { return misshapen("press needs KEY[+KEY]") }
            let comboText = rest.replacingOccurrences(of: #"[ \t]*\+[ \t]*"#, with: "+", options: .regularExpression)
            if comboText.unicodeScalars.contains(where: { $0 == " " || $0 == "\t" }) {
                return misshapen("press takes one key, or keys joined with +: press cmd+a")
            }
            guard let keys = Keys.parseCombo(comboText) else { return bad("unknown key in '\(rest)'") }
            return ok(.press(keys: keys))
        case "hold", "release":
            guard let first = tokens.first else { return misshapen("\(verb) needs KEY") }
            if first.lowercased() == "mouse" {
                // hold mouse [left|right|middle] / release mouse: press or release a
                // button at the current pointer (pair with move for drags).
                if tokens.count > 2 { return misshapen("\(verb) mouse takes one button and nothing else (found '\(tokens[2])')") }
                let b = tokens.count > 1 ? tokens[1].lowercased() : "left"
                guard let button = MouseButton(rawValue: b) else { return bad("unknown mouse button '\(tokens[1])'") }
                return ok(verb == "hold" ? .holdMouse(button: button) : .releaseMouse)
            }
            if tokens.count > 1 { return misshapen("\(verb) takes one key and nothing else (found '\(tokens[1])')") }
            if verb == "release", first.lowercased() == "all" { return ok(.release(key: "all")) }
            guard let key = Keys.normalize(first) else { return bad("unknown key '\(first)'") }
            return ok(verb == "hold" ? .hold(key: key) : .release(key: key))
        case "wait":
            guard let v = numbers(1) else { return misshapen("wait needs MS", attempt: numeric) }
            let extra = tokens.count > 1 && tokens[1].lowercased() == "ms" ? tokens.dropFirst(2) : tokens.dropFirst(1)
            if let found = extra.first { return bad("wait takes MS and nothing else (found '\(found)')") }
            if !(0...maxWaitMs).contains(v[0]) { return bad("wait must be 0-\(maxWaitMs) ms") }
            return ok(.wait(ms: v[0]))
        case "task":
            let r = Array(rest.unicodeScalars)
            let cut = r.firstIndex(where: { $0 == " " || $0 == "\t" }) ?? r.count
            let sub = string(r[..<cut]).lowercased()
            let tail = trim(string(r[cut...]))
            switch sub {
            case "add":
                guard let text = quoted(tail) else { return bad("task add needs its text in quotes: task add \"...\"") }
                if text.isEmpty { return bad("task add needs text") }
                return ok(.taskAdd(text: text))
            case "activate", "done":
                let tid = tail.trimmingCharacters(in: CharacterSet(charactersIn: "\""))
                let digits = Array(tid.unicodeScalars)
                guard (1...18).contains(digits.count), digits.allSatisfy(isDigit), let id = Int(tid) else {
                    return bad("task \(sub) needs a numeric ID")
                }
                return ok(sub == "activate" ? .taskActivate(id: id) : .taskDone(id: id))
            default:
                return misshapen("task needs add|activate|done")
            }
        default:
            return nil
        }
    }
}

/// Feed streamed text; get complete, validated lines back immediately.
public struct LineParser {
    public var width: Int?
    public var height: Int?
    public private(set) var buffer = ""
    public private(set) var count = 0
    public private(set) var prose: [String] = []
    var inFence = false

    public init(width: Int? = nil, height: Int? = nil) {
        self.width = width
        self.height = height
    }

    public mutating func feed(_ chunk: String) -> [ParsedLine] {
        buffer += chunk
        var out: [ParsedLine] = []
        // Scalars, not Characters: "\r\n" is one Character, so a search for the
        // "\n" Character never finds the line end of CRLF text.
        while let nl = buffer.unicodeScalars.firstIndex(of: "\n") {
            let line = String(buffer.unicodeScalars[..<nl])
            buffer = String(buffer.unicodeScalars[buffer.unicodeScalars.index(after: nl)...])
            out += handle(line)
        }
        return out
    }

    public mutating func flush() -> [ParsedLine] {
        let line = buffer
        buffer = ""
        return CommandParser.trim(line).isEmpty ? [] : handle(line)
    }

    mutating func handle(_ rawLine: String) -> [ParsedLine] {
        var line = rawLine
        let stripped = CommandParser.trim(line)
        if stripped.hasPrefix("```") {
            inFence.toggle()
            let rest = CommandParser.trim(String(stripped.drop(while: { $0 == "`" })))
            let isTag = rest.range(of: #"^[A-Za-z0-9_-]+$"#, options: .regularExpression) != nil
            if rest.isEmpty || (isTag && !CommandParser.verbs.contains(rest.lowercased())) { return [] }
            line = rest
        }
        guard let p = CommandParser.parse(line, width: width, height: height, index: count) else {
            if !stripped.isEmpty { prose.append(stripped) }
            return []
        }
        count += 1
        return [p]
    }
}
