import Foundation

struct DashboardCity: Hashable {
    let countryCode: String
    let country: String
    let city: String

    var title: String {
        country.isEmpty || country == city ? city : "\(country) · \(city)"
    }

    static func resolve(node: ServerNode, quality: IPQualityNode?) -> DashboardCity {
        let region = code(node.region)
        let geo = location(of: node, in: quality)
        let geoCode = code(geo?.countryCode) ?? code(geo?.country)
        let fallback = region ?? geoCode

        // A city tag also works for locations not in the alias table.
        for tag in node.tags {
            let parts = tag.split(maxSplits: 1) { ":：=".contains($0) }
            guard parts.count == 2, ["城市", "city"].contains(clean(String(parts[0])).lowercased()),
                  let city = cityName(String(parts[1])) else { continue }
            return named(city, in: fallback)
        }
        for tag in node.tags {
            if let match = aliases[clean(tag).lowercased()], fallback == nil || match.countryCode == fallback {
                return match
            }
        }
        if let city = cityName(geo?.city) {
            return named(city, in: geoCode ?? region, countryName: geo?.country)
        }
        for text in [node.region, node.name] + node.tags {
            if let match = hint(in: text, countryCode: fallback) { return match }
        }
        return named("城市待识别", in: fallback, countryName: geo?.country)
    }

    private static func location(of node: ServerNode, in quality: IPQualityNode?) -> IPQualityData? {
        guard let quality, quality.uuid == node.id else { return nil }
        var countryOnly: IPQualityData?
        for version in [4, 6] {
            let current = version == 4 ? node.ipv4 : node.ipv6
            for address in quality.addresses where address.version == version {
                // A public panel may hide the address. Never reuse a known former IP.
                if let current, clean(current).lowercased() != address.ip.lowercased() { continue }
                guard let source = address.sources["geo"], source.status == "ok",
                      !source.isStale(), let data = source.data else { continue }
                if cityName(data.city) != nil { return data }
                if countryOnly == nil { countryOnly = data }
            }
        }
        return countryOnly
    }

    private static func clean(_ value: String) -> String {
        value.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func cityName(_ value: String?) -> String? {
        guard let value else { return nil }
        let name = clean(value)
        guard !["", "-", "—", "unknown", "n/a", "未知"].contains(name.lowercased()) else { return nil }
        return name.count > 2 && name.hasSuffix("市") ? String(name.dropLast()) : name
    }

    private static let chinese = Locale(identifier: "zh_CN")
    private static let countries: [String: String] = {
        var result = ["usa": "US", "uk": "GB", "中国": "CN", "中国大陆": "CN", "香港": "HK", "澳门": "MO", "台湾": "TW"]
        let english = Locale(identifier: "en_US")
        for region in Locale.Region.isoRegions {
            let id = region.identifier
            result[id.lowercased()] = id
            if let name = chinese.localizedString(forRegionCode: id) { result[name] = id }
            if let name = english.localizedString(forRegionCode: id) { result[name.lowercased()] = id }
        }
        return result
    }()

    private static func code(_ value: String?) -> String? {
        guard let value else { return nil }
        let text = clean(value)
        if let id = countries[text.lowercased()] { return id }
        let flags = text.unicodeScalars.prefix(2)
        guard flags.count == 2, flags.allSatisfy({ (0x1F1E6...0x1F1FF).contains($0.value) }) else { return nil }
        return String(String.UnicodeScalarView(flags.compactMap { UnicodeScalar($0.value - 127397) }))
    }

    private static func countryLabel(_ id: String) -> String {
        // Foundation's CN display name varies between OS versions and regions.
        id == "CN" ? "中国" : (chinese.localizedString(forRegionCode: id) ?? id)
    }

    private static func named(_ name: String, in code: String?, countryName: String? = nil) -> DashboardCity {
        if let match = aliases[name.lowercased()], code == nil || code == match.countryCode { return match }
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
            for key in names + [name] { map[key] = value }
        }
        return map
    }()

    private static let chineseHints = aliases.keys.filter { $0.first?.isASCII == false }.sorted()

    private static func hint(in text: String, countryCode: String?) -> DashboardCity? {
        func match(_ name: String) -> DashboardCity? {
            guard let city = aliases[name], countryCode == nil || countryCode == city.countryCode else { return nil }
            return city
        }
        for key in chineseHints where text.contains(key) {
            if let city = match(key) { return city }
        }
        // Match LA in host.LA.01 and LAX2, but never inside "Dallas" or "cloudflare".
        let words = text.lowercased().split { !$0.isASCII || !$0.isLetter }
        for i in words.indices {
            if let city = match(String(words[i])) { return city }
            if i + 1 < words.count, let city = match("\(words[i]) \(words[i + 1])") { return city }
        }
        return nil
    }
}

struct DashboardCityGroup: Identifiable {
    var id: DashboardCity { city }
    let city: DashboardCity
    var nodes: [ServerNode]

    static func make(nodes: [ServerNode], quality: [String: IPQualityNode], search: String,
                     onlineOnly: Bool) -> [DashboardCityGroup] {
        let query = search.trimmingCharacters(in: .whitespacesAndNewlines)
        let alias = DashboardCity.aliases[query.lowercased()]
        var groups = [DashboardCityGroup]()
        var indexes = [DashboardCity: Int]()
        for node in nodes where !onlineOnly || node.isOnline {
            let city = DashboardCity.resolve(node: node, quality: quality[node.id])
            if !query.isEmpty, city != alias {
                let fields = [city.title, city.country + city.city, city.countryCode, node.name, node.region] + node.tags
                guard fields.contains(where: { $0.localizedCaseInsensitiveContains(query) }) else { continue }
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
