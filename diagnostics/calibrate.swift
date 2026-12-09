import Foundation
import Vision
import ImageIO
import CryptoKit
import CoreGraphics
import CoreImage

let input = URL(fileURLWithPath: CommandLine.arguments[1])
let output = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
let data = try Data(contentsOf: input)
let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
guard digest == "54e651bd1639228a142d53c4aceb00eeea2304bf4d055c2a5da78ba0cb195d32",
      let source = CGImageSourceCreateWithData(data as CFData, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
      image.width == 1206, image.height == 2622 else { fatalError("Original attempt4 image binding differs") }
var passes = [[String: Any]]()
let groups = [["KVM", "Debian"], ["BGP", "ARIN"]]
let context = CIContext(options: [.useSoftwareRenderer: true])

func hash(_ bytes: Data) -> String { SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined() }
func writePNG(_ pixels: CGImage, name: String) throws -> String {
    let bytes = NSMutableData()
    guard let destination = CGImageDestinationCreateWithData(bytes, "public.png" as CFString, 1, nil) else { fatalError("No PNG destination") }
    CGImageDestinationAddImage(destination, pixels, nil)
    guard CGImageDestinationFinalize(destination) else { fatalError("PNG encoding failed") }
    let value = bytes as Data
    try value.write(to: output.appendingPathComponent(name))
    return hash(value)
}
func recognize(_ pixels: CGImage, name: String, rect: CGRect, method: String,
               level: VNRequestTextRecognitionLevel, languages: [String]) throws {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = level
    request.recognitionLanguages = languages
    request.minimumTextHeight = 0.001
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage: pixels, orientation: .up).perform([request])
    let observations = (request.results ?? []).compactMap { observation -> [String: Any]? in
        guard let candidate = observation.topCandidates(1).first else { return nil }
        let box = observation.boundingBox
        return ["text": candidate.string, "confidence": candidate.confidence,
                "bounding_box": [box.minX, box.minY, box.width, box.height]]
    }
    let text = observations.compactMap { $0["text"] as? String }.joined(separator: "|").filter { !$0.isWhitespace }
    let matches = groups.filter { group in group.allSatisfy { text.contains($0) } }
    let file = name + ".png"
    let derivedHash = try writePNG(pixels, name: file)
    let record: [String: Any] = ["name": name, "method": method, "source_image_sha256": digest,
        "source_crop_pixels": [Int(rect.minX), Int(rect.minY), Int(rect.width), Int(rect.height)],
        "derived_file": file, "derived_sha256": derivedHash, "width": pixels.width, "height": pixels.height,
        "orientation": "up", "languages": languages, "minimum_text_height": 0.001,
        "recognition_level": level == .accurate ? "accurate" : "fast", "recognized_text": text,
        "observations": observations, "body_content_matches": matches]
    passes.append(record)
    let json = try JSONSerialization.data(withJSONObject: record, options: [.prettyPrinted, .sortedKeys])
    try json.write(to: output.appendingPathComponent(name + ".json"))
    print("PASS \(name) matches=\(matches) text=\(text)")
}
let full = CGRect(x: 0, y: 0, width: CGFloat(image.width), height: CGFloat(image.height))
try recognize(image, name: "full_up_english", rect: full, method: "original_pixels", level: .accurate, languages: ["en-US"])
try recognize(image, name: "full_up_english_fast", rect: full, method: "original_pixels", level: .fast, languages: ["en-US"])
let height = Int(ceil(Double(image.height) * 0.12))
let step = max(1, Int(Double(height) * 2.0 / 3.0))
var top = 0
var index = 0
while top < image.height {
    let rect = CGRect(x: 0, y: CGFloat(top), width: CGFloat(image.width), height: CGFloat(min(height, image.height - top)))
    guard let crop = image.cropping(to: rect) else { fatalError("Invalid crop") }
    try recognize(crop, name: "narrow_\(index)_raw", rect: rect, method: "original_pixels_crop", level: .accurate, languages: ["en-US"])
    try recognize(crop, name: "narrow_\(index)_fast", rect: rect, method: "original_pixels_crop", level: .fast, languages: ["en-US"])
    // Every fixed crop gets the same deterministic OCR-only derivatives.
    let color = CIImage(cgImage: crop).applyingFilter("CIColorControls", parameters: ["inputSaturation": 0, "inputContrast": 2.0, "inputBrightness": 0.0])
    guard let gray = context.createCGImage(color, from: color.extent),
          let enlarged = CGContext(data: nil, width: gray.width * 2, height: gray.height * 2,
              bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
              bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { fatalError("Derivative allocation failed") }
    enlarged.interpolationQuality = .none
    enlarged.draw(gray, in: CGRect(x: 0, y: 0, width: CGFloat(gray.width * 2), height: CGFloat(gray.height * 2)))
    guard let doubled = enlarged.makeImage() else { fatalError("No derivative") }
    try recognize(doubled, name: "narrow_\(index)_gray2x", rect: rect, method: "crop_gray_contrast2_nearest2x", level: .accurate, languages: ["en-US"])
    top += step
    index += 1
}
let matches = passes.filter { !($0["body_content_matches"] as! [[String]]).isEmpty }
let result: [String: Any] = ["kind": "vision_original_screenshot_calibration", "source_image_sha256": digest,
    "source_run": "48273448787", "source_commit": "c5cece90bbf6f6aa8bedc4c89c1fbe5239825a7a",
    "source_width": image.width, "source_height": image.height, "passes": passes,
    "matched_pass_names": matches.compactMap { $0["name"] }, "actual_body_match_found": !matches.isEmpty]
try JSONSerialization.data(withJSONObject: result, options: [.prettyPrinted, .sortedKeys]).write(to: output.appendingPathComponent("calibration-results.json"))
print("RESULT matched passes: \(matches.compactMap { $0["name"] })")
