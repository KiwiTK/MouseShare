// MouseShare macOS system-audio helper.
//
// Streams this computer's system sound as interleaved 16-bit stereo PCM at
// 48 kHz on stdout, using ScreenCaptureKit (no virtual sound card needed).
// The parent process reads fixed-size chunks and forwards them over the
// encrypted data lane to a speaker computer.
//
// Exit codes: 2 = Screen Recording permission missing, 3 = no display.
import CoreMedia
import Foundation
import ScreenCaptureKit

let sampleRate = 48000
let channelCount = 2

func fail(_ message: String, code: Int32 = 1) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(code)
}

final class AudioOutput: NSObject, SCStreamOutput, SCStreamDelegate {
    private let lock = NSLock()
    private var stopping = false

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of outputType: SCStreamOutputType) {
        guard outputType == .audio, !stopping else { return }
        guard let format = CMSampleBufferGetFormatDescription(sampleBuffer),
              let description = CMAudioFormatDescriptionGetStreamBasicDescription(format)?.pointee else { return }
        let frames = CMSampleBufferGetNumSamples(sampleBuffer)
        guard frames > 0 else { return }
        let channels = Int(description.mChannelsPerFrame)
        guard channels == 1 || channels == channelCount else { return }

        // ScreenCaptureKit delivers float32 PCM, usually two non-interleaved
        // buffers (left/right). Ask CoreMedia for the exact AudioBufferList.
        let listSize = MemoryLayout<AudioBufferList>.size + max(0, channels - 1) * MemoryLayout<AudioBuffer>.size
        let raw = UnsafeMutableRawPointer.allocate(byteCount: listSize, alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        let listPointer = raw.bindMemory(to: AudioBufferList.self, capacity: 1)
        var block: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer, bufferListSizeNeededOut: nil, bufferListOut: listPointer,
            bufferListSize: listSize, blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment, blockBufferOut: &block)
        guard status == noErr else { return }
        let buffers = UnsafeMutableAudioBufferListPointer(listPointer)
        guard !buffers.isEmpty else { return }
        let isFloat = (description.mFormatFlags & kAudioFormatFlagIsFloat) != 0
        let nonInterleaved = (description.mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0 && buffers.count > 1

        func rawSample(frame: Int, channel: Int) -> Float {
            let buffer = buffers[nonInterleaved ? min(channel, buffers.count - 1) : 0]
            guard let data = buffer.mData else { return 0 }
            let offset = nonInterleaved ? frame : frame * channels + channel
            let bytes = Int(buffer.mDataByteSize)
            if isFloat {
                guard offset * 4 + 4 <= bytes else { return 0 }
                return data.assumingMemoryBound(to: Float32.self)[offset]
            }
            guard offset * 2 + 2 <= bytes else { return 0 }
            return Float(data.assumingMemoryBound(to: Int16.self)[offset]) / 32768.0
        }

        var output = [Int16](repeating: 0, count: frames * channelCount)
        for frame in 0..<frames {
            for channel in 0..<channelCount {
                let source = channels == 1 ? 0 : channel
                let value = max(-1.0, min(1.0, rawSample(frame: frame, channel: source)))
                output[frame * channelCount + channel] = Int16(value * 32767.0)
            }
        }
        output.withUnsafeBytes { bytes in
            guard let base = bytes.baseAddress else { return }
            var sent = 0
            while sent < bytes.count {
                let written = write(STDOUT_FILENO, base.advanced(by: sent), bytes.count - sent)
                if written <= 0 {
                    stopping = true
                    exit(0)  // parent closed the pipe
                }
                sent += written
            }
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        lock.lock()
        let already = stopping
        stopping = true
        lock.unlock()
        if !already {
            FileHandle.standardError.write(("stream_stopped \(error)\n").data(using: .utf8)!)
            exit(1)
        }
    }
}

signal(SIGPIPE, SIG_IGN)

let semaphore = DispatchSemaphore(value: 0)
var shared: SCShareableContent?
var shareError: Error?
SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: false) { content, error in
    shared = content
    shareError = error
    semaphore.signal()
}
if semaphore.wait(timeout: .now() + 10) == .timedOut {
    fail("shareable_timeout")
}
if let error = shareError {
    let text = "\(error)"
    if text.contains("3801") || text.lowercased().contains("tcc") || text.contains("拒绝") {
        fail("permission_denied", code: 2)
    }
    fail("shareable_content \(error)")
}
guard let content = shared, let display = content.displays.first else {
    fail("no_display", code: 3)
}

let filter = SCContentFilter(display: display, excludingWindows: [])
let configuration = SCStreamConfiguration()
configuration.capturesAudio = true
configuration.sampleRate = sampleRate
configuration.channelCount = channelCount
configuration.excludesCurrentProcessAudio = true
configuration.width = 2
configuration.height = 2
configuration.minimumFrameInterval = CMTime(value: 1, timescale: 1)
configuration.showsCursor = false
configuration.queueDepth = 3

let output = AudioOutput()
let stream = SCStream(filter: filter, configuration: configuration, delegate: output)
let queue = DispatchQueue(label: "io.github.makesail.mouseshare.audiocap")
do {
    try stream.addStreamOutput(output, type: .audio, sampleHandlerQueue: queue)
} catch {
    fail("add_output \(error)")
}
let started = DispatchSemaphore(value: 0)
var startError: Error?
stream.startCapture { error in
    startError = error
    started.signal()
}
if started.wait(timeout: .now() + 10) == .timedOut {
    fail("start_timeout")
}
if let error = startError {
    fail("start \(error)")
}
dispatchMain()
