import Foundation

/// Every list from the server is read with these, by the app and by the widgets alike. A row that cannot be read is left out,
/// and not the whole answer.
nonisolated extension KeyedDecodingContainer {
    func decode<Row: Decodable>(_ type: [Row].Type, forKey key: Key) throws -> [Row] { try decodeIfPresent(type, forKey: key) ?? [] }

    /// Optional lists are asked for by this one, which would otherwise go around the other.
    func decodeIfPresent<Row: Decodable>(_ type: [Row].Type, forKey key: Key) throws -> [Row]? {
        guard contains(key), try !decodeNil(forKey: key) else { return nil }
        var list = try nestedUnkeyedContainer(forKey: key), rows: [Row] = []
        while !list.isAtEnd { if let row = try? Row(from: list.superDecoder()) { rows.append(row) } }
        return rows
    }
}
