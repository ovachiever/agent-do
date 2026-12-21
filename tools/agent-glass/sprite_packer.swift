// Headless PNG extraction. Build: swiftc -O sprite_packer.swift -o sprite-packer
import AppKit
import CoreGraphics
import ImageIO

enum PackError: Error, CustomStringConvertible {
    case invalid(String)
    var description: String {
        switch self { case .invalid(let message): return message }
    }
}

struct Raster {
    let width: Int
    let height: Int
    var pixels: [UInt8]

    init(width: Int, height: Int) {
        self.width = width
        self.height = height
        pixels = [UInt8](repeating: 0, count: width * height * 4)
    }

    init(path: String) throws {
        guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
              image.width > 0, image.height > 0,
              image.width <= 8192, image.height <= 8192 else {
            throw PackError.invalid("Cannot decode image (maximum 8192 x 8192)")
        }
        self.init(width: image.width, height: image.height)
        let drawn = pixels.withUnsafeMutableBytes { bytes -> Bool in
            guard let context = CGContext(
                data: bytes.baseAddress, width: width, height: height,
                bitsPerComponent: 8, bytesPerRow: width * 4,
                space: CGColorSpace(name: CGColorSpace.sRGB)!,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
                    | CGBitmapInfo.byteOrder32Big.rawValue
            ) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return true
        }
        guard drawn else { throw PackError.invalid("Cannot allocate RGBA context") }
        for i in stride(from: 0, to: pixels.count, by: 4) {
            let alpha = Int(pixels[i + 3])
            if alpha > 0 && alpha < 255 {
                for c in 0..<3 { pixels[i + c] = UInt8(min(255, Int(pixels[i + c]) * 255 / alpha)) }
            }
        }
    }

    func write(_ path: String) throws {
        let data = Data(pixels) as CFData
        guard let provider = CGDataProvider(data: data),
              let image = CGImage(
                width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 32,
                bytesPerRow: width * 4, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.last.rawValue
                    | CGBitmapInfo.byteOrder32Big.rawValue), provider: provider,
                decode: nil, shouldInterpolate: false, intent: .defaultIntent),
              let destination = CGImageDestinationCreateWithURL(
                URL(fileURLWithPath: path) as CFURL, "public.png" as CFString, 1, nil)
        else { throw PackError.invalid("Cannot encode RGBA PNG") }
        CGImageDestinationAddImage(destination, image, nil)
        guard CGImageDestinationFinalize(destination) else {
            throw PackError.invalid("Cannot save PNG")
        }
    }

    func neighbors(_ index: Int) -> [Int] {
        let x = index % width, y = index / width
        var result = [Int]()
        for dy in -1...1 {
            for dx in -1...1 where dx != 0 || dy != 0 {
                let nx = x + dx, ny = y + dy
                if nx >= 0 && nx < width && ny >= 0 && ny < height {
                    result.append(ny * width + nx)
                }
            }
        }
        return result
    }

    mutating func removeBackground() throws {
        let edges = Array(0..<width) + Array((height - 1) * width..<height * width)
            + (0..<height).flatMap { [$0 * width, $0 * width + width - 1] }
        // Modal quantized border color resists isolated foreground touching an edge.
        var counts = [Int: Int]()
        for p in edges {
            let i = p * 4
            let bin = ((Int(pixels[i]) / 8) << 10) | ((Int(pixels[i + 1]) / 8) << 5)
                | (Int(pixels[i + 2]) / 8)
            counts[bin, default: 0] += 1
        }
        let mode = counts.keys.sorted().max { counts[$0]! < counts[$1]! }!
        let bg = [((mode >> 10) & 31) * 8 + 4, ((mode >> 5) & 31) * 8 + 4,
                  (mode & 31) * 8 + 4]
        guard bg[0] > 170 && bg[2] > 170 && bg[1] < 100 else {
            throw PackError.invalid("Expected uniform magenta border")
        }
        func distance(_ i: Int) -> Int {
            (0..<3).reduce(0) { total, c in
                let d = Int(pixels[i + c]) - bg[c]
                return total + d * d
            }
        }
        var background = [Bool](repeating: false, count: width * height)
        for p in 0..<width * height {
            let i = p * 4, r = Int(pixels[i]), g = Int(pixels[i + 1]), b = Int(pixels[i + 2])
            background[p] = pixels[i + 3] <= 40 || distance(i) <= 48 * 48
                || (r > 170 && b > 170 && g < 100 && (r - g) + (b - g) > 180)
        }
        var visited = [Bool](repeating: false, count: width * height)
        var queue = [Int]()
        for p in edges where background[p] && !visited[p] {
            visited[p] = true
            queue.append(p)
        }
        var head = 0
        while head < queue.count {
            let p = queue[head]; head += 1
            for q in neighbors(p) where background[q] && !visited[q] {
                visited[q] = true
                queue.append(q)
            }
        }
        // Remove matching enclosed chroma too, including holes between limbs.
        for p in 0..<width * height where visited[p] || background[p] {
            pixels.replaceSubrange(p * 4..<p * 4 + 4, with: [0, 0, 0, 0])
        }
        // Two boundary rings: erase magenta-contaminated pixels. The palette
        // explicitly excludes magenta, so no invented edge colors are needed.
        for _ in 0..<2 {
            var spill = [Int]()
            for p in 0..<width * height where pixels[p * 4 + 3] > 0 {
                let i = p * 4, r = Int(pixels[i]), g = Int(pixels[i + 1]), b = Int(pixels[i + 2])
                if r > g + 45 && b > g + 45
                    && neighbors(p).contains(where: { pixels[$0 * 4 + 3] == 0 }) {
                    spill.append(p)
                }
            }
            for p in spill { pixels.replaceSubrange(p * 4..<p * 4 + 4, with: [0, 0, 0, 0]) }
        }
    }
}

struct Component {
    var points: [Int]
    var minX: Int
    var minY: Int
    var maxX: Int
    var maxY: Int
    var width: Int { maxX - minX + 1 }
    var height: Int { maxY - minY + 1 }

    mutating func merge(_ other: Component) {
        points += other.points
        minX = min(minX, other.minX); maxX = max(maxX, other.maxX)
        minY = min(minY, other.minY); maxY = max(maxY, other.maxY)
    }

    func gap(_ other: Component) -> Double {
        let dx = max(0, max(minX - other.maxX, other.minX - maxX))
        let dy = max(0, max(minY - other.maxY, other.minY - maxY))
        return hypot(Double(dx), Double(dy))
    }
}

func poses(_ image: Raster) throws -> [Component] {
    var seen = [Bool](repeating: false, count: image.width * image.height)
    var components = [Component]()
    let resolution = Double(image.width) / 2048.0
    let dust = max(1, Int(ceil(24 * resolution * resolution)))
    for p in 0..<seen.count where !seen[p] && image.pixels[p * 4 + 3] > 40 {
        seen[p] = true
        var points = [p], head = 0
        var component = Component(points: [], minX: p % image.width, minY: p / image.width,
                                  maxX: p % image.width, maxY: p / image.width)
        while head < points.count {
            let q = points[head]; head += 1
            component.minX = min(component.minX, q % image.width)
            component.maxX = max(component.maxX, q % image.width)
            component.minY = min(component.minY, q / image.width)
            component.maxY = max(component.maxY, q / image.width)
            for n in image.neighbors(q) where !seen[n] && image.pixels[n * 4 + 3] > 40 {
                seen[n] = true
                points.append(n)
            }
        }
        component.points = points
        if points.count >= dust { components.append(component) }
    }
    let largest = components.map { $0.points.count }.max() ?? 0
    let primaryArea = max(dust, Int(Double(largest) * 0.18))
    var primary = components.filter { $0.points.count >= primaryArea }
    guard primary.count == 4 else {
        throw PackError.invalid("Expected 4 primary pose clusters; found \(primary.count)")
    }
    for accessory in components.filter({ $0.points.count < primaryArea }).sorted(by: {
        $0.minX == $1.minX ? $0.minY < $1.minY : $0.minX < $1.minX
    }) {
        let nearest = primary.indices.min { primary[$0].gap(accessory) < primary[$1].gap(accessory) }!
        guard primary[nearest].gap(accessory) <= 32 * resolution else {
            throw PackError.invalid("Detached blob too far from any primary pose")
        }
        primary[nearest].merge(accessory)
    }
    primary.sort { $0.minX < $1.minX }
    for index in 1..<4 where primary[index - 1].maxX >= primary[index].minX {
        throw PackError.invalid("Pose clusters overlap horizontally; expected one separated row")
    }
    return primary
}

func pack(_ image: Raster, projectile: Bool) throws -> Raster {
    let clusters = try poses(image)
    let safeSize = 58.0
    let scale = min(safeSize / Double(clusters.map { $0.width }.max()!),
                    safeSize / Double(clusters.map { $0.height }.max()!))
    var output = Raster(width: 256, height: 64)
    for (frame, box) in clusters.enumerated() {
        let width = max(1, Int((Double(box.width) * scale).rounded()))
        let height = max(1, Int((Double(box.height) * scale).rounded()))
        let membership = Set(box.points)
        var samples = [(x: Int, y: Int, source: Int)]()
        for y in 0..<height {
            for x in 0..<width {
                let sx = box.minX + min(box.width - 1, Int((Double(x) + 0.5) * Double(box.width) / Double(width)))
                let sy = box.minY + min(box.height - 1, Int((Double(y) + 0.5) * Double(box.height) / Double(height)))
                let source = sy * image.width + sx
                if membership.contains(source) && image.pixels[source * 4 + 3] >= 110 {
                    samples.append((x, y, source))
                }
            }
        }
        guard Double(samples.count) / 4096 >= 0.04 && Double(samples.count) / 4096 <= 0.85 else {
            throw PackError.invalid("Pose \(frame) opaque density outside 0.04...0.85: \(samples.count)/4096 pixels, \(width)x\(height) bounds")
        }
        // Register the sampled silhouette, not its pre-sampling rectangle.
        // Nearest-neighbor sampling can leave a transparent last row or column
        // when a source extremity is thinner than one output pixel.
        let minX = samples.map { $0.x }.min()!, maxX = samples.map { $0.x }.max()!
        let minY = samples.map { $0.y }.min()!, maxY = samples.map { $0.y }.max()!
        let left = frame * 64 + 32 - (maxX - minX + 1) / 2
        let sampledHeight = maxY - minY + 1
        let top = projectile ? 32 - sampledHeight / 2 : 62 - sampledHeight
        for sample in samples {
            let dest = ((top + sample.y - minY) * output.width + left + sample.x - minX) * 4
            output.pixels[dest..<dest + 3] = image.pixels[sample.source * 4..<sample.source * 4 + 3]
            output.pixels[dest + 3] = 255
        }
    }
    return output
}

func arena(_ image: Raster) -> Raster {
    var output = Raster(width: 560, height: 112)
    let cropHeight = min(image.height, image.width / 5)
    let cropWidth = min(image.width, cropHeight * 5)
    let top = (image.height - cropHeight) / 2, left = (image.width - cropWidth) / 2
    for y in 0..<112 {
        for x in 0..<560 {
            let source = ((top + (2 * y + 1) * cropHeight / 224) * image.width
                + left + (2 * x + 1) * cropWidth / 1120) * 4
            let dest = (y * 560 + x) * 4
            // Composite partial source alpha over midnight sapphire, always opaque.
            let alpha = Int(image.pixels[source + 3])
            for c in 0..<3 {
                output.pixels[dest + c] = UInt8((Int(image.pixels[source + c]) * alpha
                    + [6, 14, 28][c] * (255 - alpha)) / 255)
            }
            output.pixels[dest + 3] = 255
        }
    }
    return output
}

func validate(_ image: Raster, mode: String) throws {
    let backdrop = mode == "arena"
    guard image.width == (backdrop ? 560 : 256), image.height == (backdrop ? 112 : 64) else {
        throw PackError.invalid("Incorrect packed dimensions")
    }
    if backdrop {
        guard stride(from: 3, to: image.pixels.count, by: 4).allSatisfy({ image.pixels[$0] == 255 }) else {
            throw PackError.invalid("Backdrop must be fully opaque")
        }
        return
    }
    for frame in 0..<4 {
        var xs = [Int](), ys = [Int]()
        for y in 0..<64 {
            for x in 0..<64 {
                let i = (y * 256 + frame * 64 + x) * 4
                let r = image.pixels[i], g = image.pixels[i + 1], b = image.pixels[i + 2], a = image.pixels[i + 3]
                guard a == 0 || a == 255 else { throw PackError.invalid("Partial strip alpha") }
                if a == 0 { continue }
                guard !(r > 210 && b > 210 && g < 60) else { throw PackError.invalid("Magenta fringe") }
                xs.append(x); ys.append(y)
            }
        }
        guard (0.04...0.85).contains(Double(xs.count) / 4096),
              let left = xs.min(), let right = xs.max(), let top = ys.min(), let bottom = ys.max(),
              right - left + 1 <= 58, bottom - top + 1 <= 58,
              left > 0, right < 63, top > 0, bottom < 63,
              abs(Double(left + right) / 2 - 32) <= 0.5,
              mode == "projectile" ? abs(Double(top + bottom) / 2 - 32) <= 0.5 : bottom == 61 else {
            throw PackError.invalid("Invalid pose density, safe area or registration in frame \(frame)")
        }
    }
}

do {
    let args = CommandLine.arguments
    if args.count == 3 && ["verify-fighter", "verify-projectile", "verify-arena"].contains(args[1]) {
        let input = try Raster(path: args[2])
        try validate(input, mode: String(args[1].dropFirst(7)))
        print("{\"width\":\(input.width),\"height\":\(input.height),\"verified\":true}")
        exit(0)
    }
    guard args.count == 4 && ["fighter", "projectile", "arena"].contains(args[1]) else {
        throw PackError.invalid("Usage: sprite-packer fighter|projectile|arena INPUT OUTPUT.png")
    }
    var input = try Raster(path: args[2])
    let output: Raster
    if args[1] == "arena" {
        output = arena(input)
    } else {
        try input.removeBackground()
        output = try pack(input, projectile: args[1] == "projectile")
    }
    try validate(output, mode: args[1])
    try output.write(args[3])
    print("{\"width\":\(output.width),\"height\":\(output.height),\"mode\":\"\(args[1])\"}")
} catch {
    FileHandle.standardError.write(Data("sprite-packer: \(error)\n".utf8))
    exit(1)
}
