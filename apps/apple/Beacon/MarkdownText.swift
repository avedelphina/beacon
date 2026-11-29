import SwiftUI

// Agents write Markdown: headings, lists, tables, code. SwiftUI's own parser renders only what is
// inside a line, so the blocks are split here and each line's styling is left to AgentText.render,
// which keeps an agent's links from being tappable. Nothing is loaded from the network.

nonisolated enum MarkdownBlock: Equatable, Sendable {
    case heading(level: Int, text: String)
    case paragraph(String)
    case item(depth: Int, marker: String, text: String)
    case code(language: String, text: String)
    case quote([MarkdownBlock])
    case table(header: [String], rows: [[String]])
    case rule
}

nonisolated enum Markdown {
    static let quoteDepth = 4

    /// Line by line, never failing: what is not recognised is a paragraph. A code fence that is not
    /// closed yet (an answer still being written) holds the rest.
    static func blocks(_ source: String, depth: Int = 0) -> [MarkdownBlock] {
        let lines = source.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n")
        var out: [MarkdownBlock] = []
        var paragraph: [String] = []
        var index = 0

        func flush() {
            if !paragraph.isEmpty { out.append(.paragraph(paragraph.joined(separator: "\n"))) }
            paragraph = []
        }

        while index < lines.count {
            let line = lines[index]
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if let fence = fence(trimmed) {
                flush()
                var code: [String] = []
                index += 1
                while index < lines.count, !closes(lines[index].trimmingCharacters(in: .whitespaces), fence.marks) {
                    code.append(lines[index])
                    index += 1
                }
                out.append(.code(language: fence.language, text: code.joined(separator: "\n")))
            } else if trimmed.isEmpty {
                flush()
            } else if let heading = heading(trimmed) {
                flush()
                out.append(heading)
            } else if isRule(trimmed) {
                flush()
                out.append(.rule)
            } else if trimmed.hasPrefix(">"), depth < quoteDepth {
                flush()
                var quoted: [String] = []
                while index < lines.count {
                    let next = lines[index].trimmingCharacters(in: .whitespaces)
                    guard next.hasPrefix(">") else { break }
                    quoted.append(String(next.dropFirst().drop(while: { $0 == " " })))
                    index += 1
                }
                out.append(.quote(blocks(quoted.joined(separator: "\n"), depth: depth + 1)))
                continue
            } else if trimmed.contains("|"), index + 1 < lines.count, isSeparator(lines[index + 1]) {
                flush()
                let header = cells(trimmed)
                var rows: [[String]] = []
                index += 2
                while index < lines.count, lines[index].contains("|") {
                    let row = cells(lines[index].trimmingCharacters(in: .whitespaces))
                    // As wide as the header, whatever the row says.
                    rows.append((0..<header.count).map { $0 < row.count ? row[$0] : "" })
                    index += 1
                }
                out.append(.table(header: header, rows: rows))
                continue
            } else if let item = item(line) {
                flush()
                out.append(item)
            } else if line.first == " ", paragraph.isEmpty, case let .item(level, marker, text)? = out.last {
                out[out.count - 1] = .item(depth: level, marker: marker, text: text + "\n" + trimmed)  // a wrapped item
            } else {
                paragraph.append(line)
            }
            index += 1
        }
        flush()
        return out
    }

    private static func fence(_ line: String) -> (marks: String, language: String)? {
        guard let first = line.first, first == "`" || first == "~" else { return nil }
        let marks = line.prefix(while: { $0 == first })
        guard marks.count >= 3 else { return nil }
        let rest = line.dropFirst(marks.count).trimmingCharacters(in: .whitespaces)
        // ```code``` on one line is inline code, not a fence.
        guard first != "`" || !rest.contains("`") else { return nil }
        return (String(marks), String(rest.prefix(while: { $0 != " " })))
    }

    private static func closes(_ line: String, _ marks: String) -> Bool {
        line.hasPrefix(marks) && line.allSatisfy { $0 == marks.first }
    }

    private static func heading(_ line: String) -> MarkdownBlock? {
        let level = line.prefix(while: { $0 == "#" }).count
        guard (1...6).contains(level), line.dropFirst(level).first == " " else { return nil }
        return .heading(level: level, text: line.dropFirst(level).trimmingCharacters(in: .whitespaces))
    }

    private static func isRule(_ line: String) -> Bool {
        let marks = line.filter { $0 != " " }
        return marks.count >= 3 && "-*_".contains(marks.first!) && marks.allSatisfy { $0 == marks.first }
    }

    private static func isSeparator(_ line: String) -> Bool {
        let line = line.trimmingCharacters(in: .whitespaces)
        return line.contains("|") && line.contains("-") && line.allSatisfy { "|-: ".contains($0) }
    }

    private static func cells(_ line: String) -> [String] {
        var line = Substring(line.replacingOccurrences(of: "\\|", with: "\u{0}"))
        if line.hasPrefix("|") { line = line.dropFirst() }
        if line.hasSuffix("|") { line = line.dropLast() }
        return line.split(separator: "|", omittingEmptySubsequences: false).map {
            $0.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "\u{0}", with: "|")
        }
    }

    private static func item(_ line: String) -> MarkdownBlock? {
        let indent = line.prefix(while: { $0 == " " || $0 == "\t" }).count
        var rest = line.dropFirst(indent)
        let marker: String
        if let first = rest.first, "-*+".contains(first), rest.dropFirst().first == " " {
            marker = "•"
            rest = rest.dropFirst(2)
        } else {
            let digits = rest.prefix(while: \.isNumber)
            let after = rest.dropFirst(digits.count)
            guard (1...9).contains(digits.count), after.first == "." || after.first == ")", after.dropFirst().first == " " else { return nil }
            marker = digits + "."
            rest = after.dropFirst(2)
        }
        var text = rest.trimmingCharacters(in: .whitespaces)
        var shown = marker
        for (box, symbol) in [("[ ] ", "☐"), ("[x] ", "☑"), ("[X] ", "☑")] where text.hasPrefix(box) {
            shown = symbol
            text = String(text.dropFirst(box.count))
        }
        return .item(depth: min(indent / 2, 4), marker: shown, text: text)
    }
}

/// An agent's message, block by block.
struct MarkdownText: View {
    let blocks: [MarkdownBlock]
    @Environment(\.cardLinks) private var cardLinks

    private func inline(_ text: String) -> AttributedString {
        cardLinks ? ChatCards.linked(AgentText.render(text)) : AgentText.render(text)
    }

    init(_ text: String) { blocks = Markdown.blocks(text) }
    init(blocks: [MarkdownBlock]) { self.blocks = blocks }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in view(block) }
        }
    }

    @ViewBuilder private func view(_ block: MarkdownBlock) -> some View {
        switch block {
        case let .heading(level, text):
            Text(inline(text)).font(level == 1 ? .title3.bold() : level == 2 ? .headline : .subheadline.bold())
                .accessibilityAddTraits(.isHeader)
        case let .paragraph(text):
            Text(inline(text))
        case let .item(depth, marker, text):
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(verbatim: marker).foregroundStyle(.secondary).monospacedDigit()
                Text(inline(text))
            }
            .padding(.leading, CGFloat(depth) * 16)
        case let .code(language, text):
            CodeBlock(language: language, code: text)
        case let .quote(inner):
            // AnyView: a view cannot contain its own type.
            AnyView(MarkdownText(blocks: inner)).foregroundStyle(.secondary).padding(.leading, 10)
                .overlay(alignment: .leading) { Capsule().fill(.tint.opacity(0.5)).frame(width: 3) }
        case let .table(header, rows):
            ScrollView(.horizontal, showsIndicators: false) {
                Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 6) {
                    GridRow { ForEach(Array(header.enumerated()), id: \.offset) { _, cell in Text(inline(cell)).bold() } }
                    Divider()
                    ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                        GridRow { ForEach(Array(row.enumerated()), id: \.offset) { _, cell in Text(inline(cell)) } }
                    }
                }
                .font(.subheadline)
                .padding(8)
            }
            .background(.background.opacity(0.7), in: RoundedRectangle(cornerRadius: 8))
        case .rule:
            Divider()
        }
    }
}

struct CodeBlock: View {
    let language: String
    let code: String
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(verbatim: language.isEmpty ? "code" : language).font(.caption).foregroundStyle(.secondary)
                Spacer(minLength: 12)
                Button(copied ? "Copied" : "Copy", systemImage: copied ? "checkmark" : "doc.on.doc") {
                    UIPasteboard.general.string = code
                    copied = true
                }
                .font(.caption)
                .buttonStyle(.borderless)
            }
            .padding(.horizontal, 10).padding(.vertical, 6)
            Divider()
            // Long lines scroll sideways: wrapping would change what a command looks like.
            ScrollView(.horizontal, showsIndicators: false) {
                Text(verbatim: code).font(.system(.footnote, design: .monospaced)).textSelection(.enabled).padding(10)
            }
        }
        .background(.background.opacity(0.7), in: RoundedRectangle(cornerRadius: 8))
        .onChange(of: code) { copied = false }
    }
}
