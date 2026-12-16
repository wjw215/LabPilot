import Foundation
import Vision
import PDFKit
import AppKit

func scan(_ cg: CGImage) throws {
    let request = VNRecognizeTextRequest()
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.recognitionLevel = .accurate
    request.usesCPUOnly = true
    try VNImageRequestHandler(cgImage: cg).perform([request])
    for text in request.results ?? [] {
        if let best = text.topCandidates(1).first { print(best.string) }
    }
}
do {
let url = URL(fileURLWithPath: CommandLine.arguments[1])
if url.pathExtension == "pdf", let doc = PDFDocument(url: url) {
    for i in 0..<min(doc.pageCount, 20) {
        if i > 0 {print("\u{000C}")}
        guard let page = doc.page(at:i) else {continue}
        if let text = page.string, text.trimmingCharacters(in: .whitespacesAndNewlines).count > 15 {print(text); continue}
        let img = page.thumbnail(of:NSSize(width:1800,height:2400), for:.mediaBox)
        if let cg = img.cgImage(forProposedRect:nil, context:nil, hints:nil) {try scan(cg)}
    }
} else {
    if let cg = NSImage(contentsOf:url)?.cgImage(forProposedRect:nil, context:nil, hints:nil) { try scan(cg) }
}
} catch { fputs("Vision OCR unavailable\n",stderr); exit(2) }
