import Foundation
import Network

struct DashboardCity: Hashable {
    let countryCode: String
    let country: String
    let city: String

    var title: String {
        country.isEmpty || country == city ? city : "\(country) · \(city)"
    }

    static func == (lhs: DashboardCity, rhs: DashboardCity) -> Bool {
        lhs.countryCode == rhs.countryCode && folded(lhs.country) == folded(rhs.country) &&
            folded(lhs.city) == folded(rhs.city)
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(countryCode)
        hasher.combine(Self.folded(country))
        hasher.combine(Self.folded(city))
    }

    static func resolve(node: ServerNode, quality: IPQualityNode?, now: Date = Date()) -> DashboardCity {
        let region = qualifiedRegion(node.region)
        let taggedCountry = explicitValues(node.tags, keys: ["国家", "country"]).compactMap { code($0) }
        let countries = Set(taggedCountry)
        let panelCountry = countries.count == 1 ? countries.first : region.country
        let geo = location(of: node, in: quality, country: panelCountry, now: now)
        let geoCountry = locationCountry(geo)

        // A user-entered city is independent of IP geolocation (e.g. a CDN or a carrier registry).
        let cityTags = explicitValues(node.tags, keys: ["城市", "city"])
        let labeled = cityTags.compactMap { value -> DashboardCity? in
            let parsed = qualifiedRegion(value)
            let country = parsed.city == nil ? panelCountry : (parsed.country ?? panelCountry)
            if parsed.city != nil, let fromTag = parsed.country, let panelCountry, fromTag != panelCountry { return nil }
            guard let city = parsed.city ?? cityName(value) else { return nil }
            return named(city, in: country ?? geoCountry)
        }
        if Set(labeled).count == 1, let label = labeled.first { return label }

        if let city = region.city, panelCountry == region.country {
            return named(city, in: panelCountry)
        }

        // GeoIP should not invent a different panel location; use an unambiguous node label
        // before IP data. IP metadata may describe the address holder instead of the machine.
        let exactTags = Set(node.tags.compactMap { tag -> DashboardCity? in
            let key = folded(tag)
            guard let match = aliases[key], panelCountry == nil || match.countryCode == panelCountry,
                  panelCountry != nil || !unanchoredAliases.contains(key) else { return nil }
            return match
        })
        if exactTags.count == 1, let city = exactTags.first { return city }

        let regionHints = hints(in: node.region, countryCode: panelCountry)
        if regionHints.count == 1, let city = regionHints.first { return city }
        let nameHints = hints(in: node.name, countryCode: panelCountry)
        if nameHints.count == 1, let city = nameHints.first { return city }
        if let city = cityName(geo?.city) {
            return named(city, in: panelCountry ?? geoCountry)
        }
        return named("城市待识别", in: panelCountry ?? geoCountry)
    }

    private struct LocationCandidate {
        let data: IPQualityData
        let rank: Int
        let version: Int
    }

    private static func location(of node: ServerNode, in quality: IPQualityNode?, country: String?,
                                 now: Date) -> IPQualityData? {
        guard let quality, quality.uuid == node.id else { return nil }
        let candidates = quality.addresses.compactMap { address -> LocationCandidate? in
            guard address.version == 4 || address.version == 6,
                  let reported = addressKey(address.ip, version: address.version),
                  let source = address.sources["geo"], let data = source.data,
                  let geoCountry = locationCountry(data), country == nil || country == geoCountry else { return nil }
            // If a source identifies the subject explicitly, it must refer to the same address.
            if let subject = data.ip, addressKey(subject, version: address.version) != reported { return nil }
            let visible = address.version == 4 ? node.ipv4 : node.ipv6
            let current = visible.map(clean).flatMap { $0.isEmpty ? nil : $0 }
            let matched = current != nil
            if let current, addressKey(current, version: address.version) != reported { return nil }

            let timestamp = KomariDate.parse(source.lastSuccessAt) ?? KomariDate.parse(source.checkedAt)
            if let timestamp, timestamp.timeIntervalSince(now) > 300 { return nil }
            if source.status == "ok", !source.isStale(at: now) {
                return LocationCandidate(data: data, rank: matched ? 3 : 1, version: address.version)
            }
            // A brief source outage should not reshuffle a known city. Only keep a dated
            // success for an exact current address, and never keep a mismatched observation.
            if matched, ["ok", "error", "stale"].contains(source.status ?? ""),
               let success = KomariDate.parse(source.lastSuccessAt),
               (0...604_800).contains(now.timeIntervalSince(success)) {
                return LocationCandidate(data: data, rank: 2, version: address.version)
            }
            return nil
        }
        guard let highest = candidates.map(\.rank).max() else { return nil }
        let best = candidates.filter { $0.rank == highest }
        // Matching v4/v6 records can point at distinct endpoints. Do not let input ordering
        // select an arbitrary country when the panel itself supplies none.
        if Set(best.compactMap { locationCountry($0.data) }).count > 1 { return nil }
        for version in [4, 6] {
            let rows = best.filter { $0.version == version && cityName($0.data.city) != nil }
            let cities = Set(rows.compactMap { row in
                cityName(row.data.city).map { named($0, in: locationCountry(row.data)) }
            })
            if cities.count == 1 { return rows.first?.data }
            if cities.count > 1 { return nil }
        }
        return best.first?.data
    }

    private static func locationCountry(_ data: IPQualityData?) -> String? {
        let identifier = code(data?.countryCode)
        let label = code(data?.country)
        if let identifier, let label, identifier != label { return nil }
        return identifier ?? label
    }

    private static func addressKey(_ value: String, version: Int) -> Data? {
        let address = clean(value)
        if version == 4 { return IPv4Address(address)?.rawValue }
        return IPv6Address(address)?.rawValue
    }

    private static func explicitValues(_ tags: [String], keys: Set<String>) -> [String] {
        tags.compactMap { tag in
            let parts = tag.split(maxSplits: 1) { ":：=".contains($0) }
            guard parts.count == 2, keys.contains(folded(String(parts[0]))) else { return nil }
            return clean(String(parts[1]))
        }
    }

    private static func qualifiedRegion(_ value: String) -> (country: String?, city: String?) {
        let region = clean(value)
        let flags = region.unicodeScalars.prefix(2)
        if flags.count == 2, flags.allSatisfy({ (0x1F1E6...0x1F1FF).contains($0.value) }), let country = code(region) {
            let rest = String(String.UnicodeScalarView(region.unicodeScalars.dropFirst(2)))
            return (country, cityName(rest.trimmingCharacters(in: regionSeparators)))
        }
        if let country = code(region) { return (country, nil) }
        let fragments = region.components(separatedBy: regionDelimiters)
            .map(clean).filter { !$0.isEmpty }
        if fragments.count == 2, let country = code(fragments[0]), code(fragments[1]) == nil {
            return (country, cityName(fragments[1]))
        }
        // A space-separated ISO country or country label is accepted only for a known city
        // (to avoid promoting region codes, service tiers or product names to invented cities).
        let parts = region.split(whereSeparator: \.isWhitespace)
        if parts.count >= 2 {
            for end in 1..<parts.count {
                let prefix = parts[..<end].joined(separator: " ")
                let suffix = parts[end...].joined(separator: " ")
                if let country = code(prefix), let city = aliases[folded(suffix)], city.countryCode == country {
                    return (country, city.city)
                }
            }
        }
        return (nil, nil)
    }

    private static let regionDelimiters = CharacterSet(charactersIn: "·•,，/|:：")
    private static let regionSeparators = regionDelimiters.union(.whitespacesAndNewlines)

    private static func clean(_ value: String) -> String {
        value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    fileprivate static func folded(_ value: String) -> String {
        clean(value).folding(options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive],
                             locale: Locale(identifier: "en_US_POSIX"))
    }

    private static func cityName(_ value: String?) -> String? {
        guard let value else { return nil }
        let name = clean(value)
        let placeholders = ["", "-", "--", "—", "— —", "unknown", "n/a", "na", "null",
                            "none", "undefined", "not available", "未知", "未设置", "城市待识别",
                            "地区待识别", "不详", "无"]
        guard name.count <= 100, !placeholders.contains(folded(name)),
              name.unicodeScalars.contains(where: CharacterSet.letters.contains),
              !name.unicodeScalars.contains(where: CharacterSet.controlCharacters.contains) else { return nil }
        let normalized = name.count > 2 && name.hasSuffix("市") ? String(name.dropLast()) : name
        return code(normalized) == nil || aliases[folded(normalized)] != nil ? normalized : nil
    }

    private static let chinese = Locale(identifier: "zh_CN")
    private static let countries: [String: String] = {
        var result = ["usa": "US", "uk": "GB", "中国": "CN", "中国大陆": "CN", "香港": "HK", "澳门": "MO", "台湾": "TW"]
        let english = Locale(identifier: "en_US")
        for region in Locale.Region.isoRegions {
            let id = region.identifier
            result[id.lowercased()] = id
            if let name = chinese.localizedString(forRegionCode: id) { result[folded(name)] = id }
            if let name = english.localizedString(forRegionCode: id) { result[folded(name)] = id }
        }
        return result
    }()

    private static func code(_ value: String?) -> String? {
        guard let value else { return nil }
        let text = folded(value)
        if let id = countries[text] { return id }
        let flags = text.unicodeScalars.prefix(2)
        guard flags.count == 2, flags.allSatisfy({ (0x1F1E6...0x1F1FF).contains($0.value) }) else { return nil }
        let identifier = String(String.UnicodeScalarView(flags.compactMap { UnicodeScalar($0.value - 127397) }))
        return countries[identifier.lowercased()]
    }

    private static func countryLabel(_ id: String) -> String {
        // Foundation's CN display name varies between OS versions and regions.
        id == "CN" ? "中国" : (chinese.localizedString(forRegionCode: id) ?? id)
    }

    private static func named(_ name: String, in code: String?, countryName: String? = nil) -> DashboardCity {
        if let match = aliases[folded(name)], code == nil || code == match.countryCode { return match }
        let country = code.map(countryLabel) ?? countryName ?? ""
        return DashboardCity(countryCode: code ?? "", country: country, city: name)
    }

    // Geo supplies arbitrary cities. These aliases also work before a report arrives.
    fileprivate static let aliases: [String: DashboardCity] = {
        let entries: [(String, String, [String])] = [
            ("US", "洛杉矶", ["洛杉", "洛杉磯", "los angeles", "losangeles", "la", "lax"]),
            ("US", "圣何塞", ["圣何西", "圣荷西", "聖荷西", "聖何塞", "san jose", "san josé", "sanjose", "sjc"]),
            ("US", "伯灵顿", ["伯靈頓", "burlington"]),
            ("CA", "万锦", ["萬錦", "markham"]),
            ("US", "西雅图", ["seattle", "sea"]), ("US", "旧金山", ["三藩市", "san francisco", "sfo"]),
            ("US", "纽约", ["new york", "nyc"]), ("US", "芝加哥", ["chicago", "ord"]),
            ("US", "达拉斯", ["dallas", "dfw"]), ("CA", "多伦多", ["toronto", "yyz"]),
            ("CA", "温哥华", ["vancouver", "yvr"]), ("DE", "法兰克福", ["frankfurt", "fra"]),
            ("GB", "伦敦", ["london", "lhr"]), ("NL", "阿姆斯特丹", ["amsterdam", "ams"]),
            ("JP", "东京", ["tokyo", "nrt"]), ("JP", "大阪", ["osaka", "kix"]),
            ("KR", "首尔", ["seoul", "icn"]), ("SG", "新加坡", ["singapore", "sin"]),
            ("HK", "香港", ["hong kong", "hongkong", "hkg"]), ("TW", "台北", ["taipei", "tpe"]),
            ("CN", "上海", ["shanghai", "sha", "pvg"]), ("CN", "北京", ["beijing", "pek"]),
            ("CN", "广州", ["guangzhou"]), ("CN", "深圳", ["shenzhen", "szx"]),
            ("CN", "杭州", ["hangzhou"]), ("CN", "福州", ["fuzhou"]), ("CN", "厦门", ["xiamen"])
        ]
        var map = [String: DashboardCity]()
        for (id, name, names) in entries {
            let country = countryLabel(id)
            let value = DashboardCity(countryCode: id, country: country, city: name)
            for key in names + [name] { map[folded(key)] = value }
        }
        return map
    }()

    private static let chineseHints = aliases.keys.filter { $0.first?.isASCII == false }.sorted()

    // Names with several plausible meanings need corroboration from the panel's country.
    private static let unanchoredAliases: Set<String> = [
        "la", "sea", "sin", "sha", "burlington", "伯灵顿", "伯靈頓",
        "san jose", "sanjose", "london", "vancouver"
    ]

    private static func hints(in text: String, countryCode: String?) -> Set<DashboardCity> {
        func match(_ name: String) -> DashboardCity? {
            guard let city = aliases[name],
                  countryCode.map({ $0 == city.countryCode }) ?? !unanchoredAliases.contains(name) else { return nil }
            return city
        }
        let normalized = folded(text)
        var matches = Set(chineseHints.filter { normalized.contains($0) }.compactMap(match))
        // Match LA in host.LA.01 and LAX2, but never inside "Dallas" or "cloudflare".
        let words = normalized.split { !$0.isASCII || !$0.isLetter }
        for i in words.indices {
            if i + 1 < words.count, let city = match("\(words[i]) \(words[i + 1])") {
                matches.insert(city)
            } else if let city = match(String(words[i])) {
                matches.insert(city)
            }
        }
        return matches
    }
}

struct DashboardCityGroup: Identifiable {
    var id: DashboardCity { city }
    let city: DashboardCity
    var nodes: [ServerNode]

    static func make(nodes: [ServerNode], quality: [String: IPQualityNode], search: String,
                     onlineOnly: Bool) -> [DashboardCityGroup] {
        let query = search.trimmingCharacters(in: .whitespacesAndNewlines)
        let foldedQuery = DashboardCity.folded(query)
        let alias = DashboardCity.aliases[foldedQuery]
        var groups = [DashboardCityGroup]()
        var indexes = [DashboardCity: Int]()
        for node in nodes where !onlineOnly || node.isOnline {
            let city = DashboardCity.resolve(node: node, quality: quality[node.id])
            if !query.isEmpty, city != alias {
                let fields = [city.title, city.country + city.city, city.countryCode, node.name, node.region] + node.tags
                guard fields.contains(where: { DashboardCity.folded($0).contains(foldedQuery) }) else { continue }
            }
            if let index = indexes[city] {
                groups[index].nodes.append(node)
            } else {
                indexes[city] = groups.count
                groups.append(DashboardCityGroup(city: city, nodes: [node]))
            }
        }
        return groups
    }
}
