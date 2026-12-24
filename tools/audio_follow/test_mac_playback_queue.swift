import Foundation
import AVFoundation
import Darwin

@main
struct PlaybackQueueTests {
    static func require(_ condition: Bool, _ message: String = "queue assertion failed") {
        if !condition {
            FileHandle.standardError.write(Data((message + "\n").utf8))
            exit(1)
        }
    }

    static func checkPlaybackSine() {
        guard let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2),
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)),
              let channels = buffer.floatChannelData else {
            require(false, "cannot allocate playback test buffer")
            return
        }
        func tone(_ i: Int, _ channel: Int) -> Double {
            let hz = channel == 0 ? 997.0 : 1601.0
            return 0.8 * sin(2 * .pi * hz * Double(i) / rate)
        }
        var pcm = Data()
        for i in 0..<frames {
            for c in 0..<2 { appendLE(Int16((tone(i, c) * 32768).rounded()), to: &pcm) }
        }
        for start in [0, 137] {
            unpackPlayback(pcm, firstSample: start, channels: channels)
            for c in 0..<2 {
                var signal = 0.0, noise = 0.0
                for i in start..<frames {
                    let expected = tone(i, c)
                    let error = Double(channels[c][i - start]) - expected
                    signal += expected * expected
                    noise += error * error
                }
                let snr = 10 * log10(signal / noise)
                print("Playback start=\(start) channel=\(c) SNR=\(snr) dB")
                require(snr > 94, "signed stereo playback lost precision or channel alignment")
            }
        }
    }

    static func checkTimelineStateMachine() {
        var timeline = PlaybackTimeline()
        let base: UInt64 = 10_000_000_000
        let first = timeline.plan(target: base, firstSample: 0, queueWasEmpty: true)
        require(first == .anchor(seconds: Double(base) / 1e9, resyncReason: nil),
                "first block must anchor by host time without counting a resync")
        require(timeline.resyncs == 0 && timeline.deadlineTrims == 0 && timeline.trimmedFrames == 0)

        for i in 1..<20 {
            let target = base + UInt64(i) * playbackFrameDurationNs
            let action = timeline.plan(target: target, firstSample: 0, queueWasEmpty: false)
            require(action == .contiguous, "steady-state blocks must schedule contiguously")
        }
        require(timeline.resyncs == 0 && timeline.deadlineTrims == 0)

        // Sub-tolerance rounding stays contiguous.
        let rounded = base + 20 * playbackFrameDurationNs + 500
        require(timeline.plan(target: rounded, firstSample: 0, queueWasEmpty: false) == .contiguous)
        require(timeline.resyncs == 0)

        // Real deadline gap resyncs once, then returns to contiguous.
        let jumped = base + 24 * playbackFrameDurationNs
        let gapAction = timeline.plan(target: jumped, firstSample: 0, queueWasEmpty: false)
        require(gapAction == .anchor(seconds: Double(jumped) / 1e9, resyncReason: "gap"),
                "deadline jump must trigger a gap resync")
        require(timeline.resyncs == 1 && timeline.resyncReasons["gap"] == 1)
        require(timeline.plan(target: jumped + playbackFrameDurationNs, firstSample: 0, queueWasEmpty: false) == .contiguous)

        // Trimmed block records frames trimmed and resyncs once.
        let trimmedTarget = jumped + 2 * playbackFrameDurationNs
        timeline.recordDeadlineTrim(144, dropped: false)
        let trimAction = timeline.plan(target: trimmedTarget, firstSample: 144, queueWasEmpty: false)
        require(trimAction == .anchor(seconds: Double(trimmedTarget) / 1e9 + 144.0 / rate, resyncReason: "trimmed"),
                "trimmed block must re-anchor at first surviving sample")
        require(timeline.deadlineTrims == 1 && timeline.trimmedFrames == 144 && timeline.resyncs == 2
                && timeline.resyncReasons["trimmed"] == 1)
        require(timeline.plan(target: trimmedTarget + playbackFrameDurationNs, firstSample: 0, queueWasEmpty: false) == .contiguous)

        // Expired/dropped block marks discontinuity so the next surviving block re-anchors.
        timeline.recordDeadlineTrim(frames, dropped: true)
        let afterDrop = trimmedTarget + 3 * playbackFrameDurationNs
        let dropAction = timeline.plan(target: afterDrop, firstSample: 0, queueWasEmpty: false)
        require(dropAction == .anchor(seconds: Double(afterDrop) / 1e9, resyncReason: "dropped"),
                "block after an expired drop must resync")
        require(timeline.deadlineTrims == 2 && timeline.trimmedFrames == 144 + frames
                && timeline.resyncs == 3 && timeline.resyncReasons["dropped"] == 1)

        // Queue underrun (empty queue while anchored) must re-anchor.
        let afterUnderrun = afterDrop + playbackFrameDurationNs
        let underrunAction = timeline.plan(target: afterUnderrun, firstSample: 0, queueWasEmpty: true)
        require(underrunAction == .anchor(seconds: Double(afterUnderrun) / 1e9, resyncReason: "underrun"),
                "drained queue must trigger an underrun resync")
        require(timeline.resyncs == 4 && timeline.resyncReasons["underrun"] == 1)
        print("Playback timeline state machine passed")
    }

    struct SineMetrics {
        let snrDb: Double
        let maxPredictorError: Double
        let clickCount: Int
    }

    static func measureSine(_ samples: [Float], freq: Double, sampleRate: Double, start: Int, end: Int) -> SineMetrics {
        require(end > start + 200, "measurement slice too short")
        let w = 2.0 * .pi * freq / sampleRate
        let c2 = 2.0 * cos(w)
        // Solve exact 3x3 least-squares for a*cos(w*n) + b*sin(w*n) + dc to avoid window leakage.
        var cc = 0.0, cs = 0.0, c1 = 0.0, ss = 0.0, s1 = 0.0
        var yc = 0.0, ys = 0.0, y1 = 0.0
        let count = Double(end - start)
        for n in start..<end {
            let y = Double(samples[n])
            let c = cos(w * Double(n))
            let s = sin(w * Double(n))
            cc += c * c; cs += c * s; c1 += c
            ss += s * s; s1 += s
            yc += y * c; ys += y * s; y1 += y
        }
        var m = [
            [cc, cs, c1, yc],
            [cs, ss, s1, ys],
            [c1, s1, count, y1],
        ]
        for col in 0..<3 {
            var pivot = col
            for row in (col + 1)..<3 where abs(m[row][col]) > abs(m[pivot][col]) { pivot = row }
            if pivot != col { m.swapAt(col, pivot) }
            let diag = m[col][col]
            require(abs(diag) > 1e-12, "singular sine fit matrix")
            for k in col..<4 { m[col][k] /= diag }
            for row in 0..<3 where row != col {
                let factor = m[row][col]
                for k in col..<4 { m[row][k] -= factor * m[col][k] }
            }
        }
        let a = m[0][3], b = m[1][3], dc = m[2][3]
        var signalPower = 0.0
        var errorPower = 0.0
        var maxPred = 0.0
        var clicks = 0
        var lastClick = -1000
        for n in (start + 2)..<end {
            let y = Double(samples[n])
            let fit = a * cos(w * Double(n)) + b * sin(w * Double(n)) + dc
            let err = y - fit
            signalPower += fit * fit
            errorPower += err * err
            // For a pure sinusoid, y[n] - 2*cos(w)*y[n-1] + y[n-2] == 0 except at discontinuities.
            let pred = abs(Double(samples[n]) - c2 * Double(samples[n - 1]) + Double(samples[n - 2]))
            if pred > maxPred { maxPred = pred }
            if pred > 0.002 && (n - lastClick) > 100 {
                clicks += 1
                lastClick = n
            }
        }
        return SineMetrics(
            snrDb: 10.0 * log10(signalPower / max(errorPower, 1e-20)),
            maxPredictorError: maxPred,
            clickCount: clicks
        )
    }

    static func makePCMBlock(blockIndex: Int) -> Data {
        var pcm = Data(capacity: frameBytes)
        for i in 0..<frames {
            let n = blockIndex * frames + i
            let left = Int16((0.5 * sin(2.0 * .pi * 997.0 * Double(n) / rate) * 32767.0).rounded())
            let right = Int16((0.5 * sin(2.0 * .pi * 1601.0 * Double(n) / rate) * 32767.0).rounded())
            appendLE(left, to: &pcm)
            appendLE(right, to: &pcm)
        }
        return pcm
    }

    static func renderOfflineStream(
        outputRate: Double,
        numBlocks: Int,
        perBlockHostTimeControl: Bool = false,
        induceLateTrimAt: (block: Int, trimFrames: Int)? = nil
    ) -> (left: [Float], right: [Float], timeline: PlaybackTimeline) {
        let renderQuantum: AVAudioFrameCount = 512
        let engine = AVAudioEngine()
        let player = AVAudioPlayerNode()
        guard let inFormat = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2),
              let outFormat = AVAudioFormat(standardFormatWithSampleRate: outputRate, channels: 2) else {
            require(false, "cannot construct audio formats for offline render")
            return ([], [], PlaybackTimeline())
        }
        engine.attach(player)
        engine.connect(player, to: engine.mainMixerNode, format: inFormat)
        do {
            try engine.enableManualRenderingMode(.offline, format: outFormat, maximumFrameCount: renderQuantum)
            try engine.start()
        } catch {
            require(false, "cannot start offline render engine: \(error)")
            return ([], [], PlaybackTimeline())
        }
        defer { player.stop(); engine.stop() }
        player.play()

        guard let outBuf = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: renderQuantum),
              let outChannels = outBuf.floatChannelData else {
            require(false, "cannot allocate offline output buffer")
            return ([], [], PlaybackTimeline())
        }

        // Prime one render cycle so player.lastRenderTime exposes the real integer 48 kHz sample position.
        do {
            let warmup = try engine.renderOffline(renderQuantum, to: outBuf)
            require(warmup == .success, "warmup offline render failed")
        } catch {
            require(false, "warmup offline render threw: \(error)")
            return ([], [], PlaybackTimeline())
        }

        let t0Ns: UInt64 = 1_000_000_000_000
        let baseNs: UInt64 = t0Ns + 80_000_000
        var timeline = PlaybackTimeline()
        var nextBlock = 0
        var cycle = 1
        var outL: [Float] = []
        var outR: [Float] = []
        let expectedOut = Int(ceil((Double(numBlocks) * 0.010 + 0.250) * outputRate))
        outL.reserveCapacity(expectedOut)
        outR.reserveCapacity(expectedOut)

        let totalCycles = Int(ceil((Double(numBlocks) * 0.010 + 0.250) * outputRate / Double(renderQuantum)))
        while cycle < totalCycles {
            let cycleSec = Double(t0Ns) / 1e9 + Double(cycle) * Double(renderQuantum) / outputRate
            let cycleNs = UInt64((cycleSec * 1e9).rounded())
            let lrtSamples = player.lastRenderTime?.sampleTime ?? 0

            while nextBlock < numBlocks {
                let blockNs = baseNs + UInt64(nextBlock) * playbackFrameDurationNs
                if blockNs > cycleNs + 80_000_000 { break }

                let firstSample = (induceLateTrimAt?.block == nextBlock) ? (induceLateTrimAt?.trimFrames ?? 0) : 0
                if firstSample > 0 {
                    timeline.recordDeadlineTrim(firstSample, dropped: false)
                }

                let pcm = makePCMBlock(blockIndex: nextBlock)
                guard let buf = AVAudioPCMBuffer(pcmFormat: inFormat, frameCapacity: AVAudioFrameCount(frames)),
                      let ch = buf.floatChannelData else {
                    require(false, "cannot allocate input block buffer")
                    return ([], [], timeline)
                }
                buf.frameLength = AVAudioFrameCount(frames - firstSample)
                unpackPlayback(pcm, firstSample: firstSample, channels: ch)

                if perBlockHostTimeControl {
                    // Reproduce the old bug: map every block's hostTime through the current 512-frame
                    // render callback's (cycleSec, lrtSamples) pair, which quantizes 48 kHz samples on 44.1 kHz.
                    let seconds = Double(blockNs) / 1e9 + Double(firstSample) / rate
                    let samplePos = lrtSamples + AVAudioFramePosition(((seconds - cycleSec) * rate).rounded())
                    player.scheduleBuffer(buf, at: AVAudioTime(sampleTime: samplePos, atRate: rate),
                                          options: [], completionHandler: nil)
                } else {
                    let action = timeline.plan(target: blockNs, firstSample: firstSample, queueWasEmpty: false)
                    switch action {
                    case let .anchor(seconds, _):
                        let samplePos = lrtSamples + AVAudioFramePosition(((seconds - cycleSec) * rate).rounded())
                        player.scheduleBuffer(buf, at: AVAudioTime(sampleTime: samplePos, atRate: rate),
                                              options: [], completionHandler: nil)
                    case .contiguous:
                        player.scheduleBuffer(buf, at: nil, options: [], completionHandler: nil)
                    }
                }
                nextBlock += 1
            }

            do {
                let renderAt = DispatchTime.now().uptimeNanoseconds + 1_000_000
                while DispatchTime.now().uptimeNanoseconds < renderAt {}
                let status = try engine.renderOffline(renderQuantum, to: outBuf)
                require(status == .success, "offline render failed at cycle \(cycle)")
            } catch {
                require(false, "offline render threw at cycle \(cycle): \(error)")
                return ([], [], timeline)
            }
            for i in 0..<Int(outBuf.frameLength) {
                outL.append(outChannels[0][i])
                outR.append(outChannels[1][i])
            }
            cycle += 1
        }
        return (outL, outR, timeline)
    }

    static func checkOfflineContinuity() {
        // 1. Negative control: prove per-block host-time scheduling fails at 44.1 kHz / 512 frames.
        let broken = renderOfflineStream(outputRate: 44_100.0, numBlocks: 300, perBlockHostTimeControl: true)
        let brokenL = measureSine(broken.left, freq: 997.0, sampleRate: 44_100.0,
                                  start: Int(0.150 * 44_100.0), end: broken.left.count - Int(0.200 * 44_100.0))
        print(String(format: "Offline negative control (44.1kHz per-block hostTime): L SNR=%.2f dB maxPred=%.5f clicks=%d",
                     brokenL.snrDb, brokenL.maxPredictorError, brokenL.clickCount))
        require(brokenL.clickCount >= 20 && brokenL.snrDb < 40.0,
                "negative control did not reproduce 44.1 kHz block-join clicks")

        // 2. Production sample-continuous scheduling at 44.1 kHz / 512-frame cycles (10 s = 1000 blocks).
        let clean44 = renderOfflineStream(outputRate: 44_100.0, numBlocks: 1000)
        let start44 = Int(0.150 * 44_100.0)
        let end44 = clean44.left.count - Int(0.200 * 44_100.0)
        let l44 = measureSine(clean44.left, freq: 997.0, sampleRate: 44_100.0, start: start44, end: end44)
        let r44 = measureSine(clean44.right, freq: 1601.0, sampleRate: 44_100.0, start: start44, end: end44)
        print(String(format: "Offline 44.1kHz/512 continuous (10s): L SNR=%.2f dB maxPred=%.6f clicks=%d | R SNR=%.2f dB maxPred=%.6f clicks=%d | trims=%d resyncs=%d",
                     l44.snrDb, l44.maxPredictorError, l44.clickCount,
                     r44.snrDb, r44.maxPredictorError, r44.clickCount,
                     clean44.timeline.deadlineTrims, clean44.timeline.resyncs))
        require(clean44.timeline.deadlineTrims == 0 && clean44.timeline.trimmedFrames == 0 && clean44.timeline.resyncs == 0,
                "steady 44.1 kHz stream must not trim or resync")
        require(l44.clickCount == 0 && r44.clickCount == 0, "44.1 kHz continuous playback had clicks")
        require(l44.maxPredictorError < 0.0005 && r44.maxPredictorError < 0.0005,
                "44.1 kHz continuous playback had join discontinuity")
        require(l44.snrDb > 75.0 && r44.snrDb > 75.0, "44.1 kHz continuous playback SNR degraded")

        // 3. 48 kHz / 512-frame control.
        let clean48 = renderOfflineStream(outputRate: 48_000.0, numBlocks: 500)
        let start48 = Int(0.150 * 48_000.0)
        let end48 = clean48.left.count - Int(0.200 * 48_000.0)
        let l48 = measureSine(clean48.left, freq: 997.0, sampleRate: 48_000.0, start: start48, end: end48)
        let r48 = measureSine(clean48.right, freq: 1601.0, sampleRate: 48_000.0, start: start48, end: end48)
        print(String(format: "Offline 48kHz/512 continuous (5s): L SNR=%.2f dB maxPred=%.6f clicks=%d | R SNR=%.2f dB maxPred=%.6f clicks=%d",
                     l48.snrDb, l48.maxPredictorError, l48.clickCount,
                     r48.snrDb, r48.maxPredictorError, r48.clickCount))
        require(l48.clickCount == 0 && r48.clickCount == 0 && l48.snrDb > 80.0 && r48.snrDb > 80.0,
                "48 kHz continuous control failed")

        // 4. Induced single late/trimmed block at 44.1 kHz: must resync once and stay click-free afterwards.
        let recovered = renderOfflineStream(outputRate: 44_100.0, numBlocks: 600,
                                            induceLateTrimAt: (block: 200, trimFrames: 144))
        require(recovered.timeline.deadlineTrims == 1 && recovered.timeline.trimmedFrames == 144
                && recovered.timeline.resyncs == 1 && recovered.timeline.resyncReasons["trimmed"] == 1,
                "induced late block counters did not match")
        let beforeEnd = Int((0.080 + 2.000 - 0.050) * 44_100.0)
        let afterStart = Int((0.080 + 2.000 + 0.050) * 44_100.0)
        let recEnd = recovered.left.count - Int(0.200 * 44_100.0)
        let recBeforeL = measureSine(recovered.left, freq: 997.0, sampleRate: 44_100.0, start: start44, end: beforeEnd)
        let recAfterL = measureSine(recovered.left, freq: 997.0, sampleRate: 44_100.0, start: afterStart, end: recEnd)
        let recAfterR = measureSine(recovered.right, freq: 1601.0, sampleRate: 44_100.0, start: afterStart, end: recEnd)
        print(String(format: "Offline 44.1kHz late-block recovery: before L SNR=%.2f clicks=%d | after L SNR=%.2f maxPred=%.6f clicks=%d | after R SNR=%.2f clicks=%d",
                     recBeforeL.snrDb, recBeforeL.clickCount,
                     recAfterL.snrDb, recAfterL.maxPredictorError, recAfterL.clickCount,
                     recAfterR.snrDb, recAfterR.clickCount))
        require(recBeforeL.clickCount == 0 && recAfterL.clickCount == 0 && recAfterR.clickCount == 0,
                "single late-block recovery caused recurring clicks")
        require(recAfterL.maxPredictorError < 0.0005 && recAfterL.snrDb > 75.0 && recAfterR.snrDb > 75.0,
                "signal did not recover cleanly after single late block")
    }

    static func physicalFootprintBytes() -> UInt64 {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let kr = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        require(kr == KERN_SUCCESS, "task_info(TASK_VM_INFO) failed")
        return info.phys_footprint
    }

    static func checkReadFrameMemoryGrowth() {
        var fds: [Int32] = [0, 0]
        require(Darwin.pipe(&fds) == 0, "pipe creation failed")
        let savedStdin = Darwin.dup(STDIN_FILENO)
        require(savedStdin >= 0, "dup stdin failed")
        require(Darwin.dup2(fds[0], STDIN_FILENO) >= 0, "dup2 stdin failed")
        Darwin.close(fds[0])
        defer {
            _ = Darwin.dup2(savedStdin, STDIN_FILENO)
            Darwin.close(savedStdin)
        }

        let warmupFrames = 500
        let measuredFrames = 3500
        let recordSize = frameBytes + 8
        let writeFd = fds[1]
        let writer = Thread {
            let record = [UInt8](repeating: 0x2A, count: recordSize)
            record.withUnsafeBytes { raw in
                guard let base = raw.baseAddress else { return }
                for _ in 0..<(warmupFrames + measuredFrames) {
                    var offset = 0
                    while offset < recordSize {
                        let written = Darwin.write(writeFd, base.advanced(by: offset), recordSize - offset)
                        if written > 0 { offset += written; continue }
                        if written < 0 && errno == EINTR { continue }
                        return
                    }
                }
            }
            Darwin.close(writeFd)
        }
        writer.start()

        for _ in 0..<warmupFrames {
            guard let frame = readFrame(size: recordSize) else {
                require(false, "unexpected EOF during readFrame warmup")
                return
            }
            require(frame.count == recordSize, "unexpected warmup record size")
        }
        let before = physicalFootprintBytes()
        for _ in 0..<measuredFrames {
            guard let frame = readFrame(size: recordSize) else {
                require(false, "unexpected EOF during readFrame growth check")
                return
            }
            require(frame.count == recordSize, "unexpected measured record size")
        }
        require(readFrame(size: recordSize) == nil, "expected EOF after all synthetic frames")
        let after = physicalFootprintBytes()
        let deltaBytes = after > before ? after - before : 0
        let deltaMiB = Double(deltaBytes) / (1024.0 * 1024.0)
        print(String(format: "ReadFrame memory growth check (%d frames): before=%.2f MiB after=%.2f MiB delta=%.2f MiB",
                     measuredFrames, Double(before) / (1024.0 * 1024.0), Double(after) / (1024.0 * 1024.0), deltaMiB))
        // Before the POSIX read + autoreleasepool fix, 3500 frames retained ~28 MiB of 8 KiB NSConcreteData.
        require(deltaBytes < 4 * 1024 * 1024, "readFrame retained excessive native heap memory: \(deltaBytes) bytes")
    }

    static func checkLocalPlayback() {
        let buffer = LocalPlaybackBuffer()
        var block = [Float](repeating: 0.5, count: 1024)  // 512 stereo frames.
        var left = [Float](repeating: 9, count: 512), right = [Float](repeating: 9, count: 512)
        func feed() {
            block.withUnsafeMutableBytes { bytes in
                var list = AudioBufferList(mNumberBuffers: 1, mBuffers: AudioBuffer(
                    mNumberChannels: 2, mDataByteSize: UInt32(bytes.count), mData: bytes.baseAddress))
                buffer.write(&list)
            }
        }
        func pull() {
            left.withUnsafeMutableBufferPointer { l in
                right.withUnsafeMutableBufferPointer { r in buffer.read(l.baseAddress!, r.baseAddress!, 512) }
            }
        }
        func silent() -> Bool { left.allSatisfy { $0 == 0 } && right.allSatisfy { $0 == 0 } }
        buffer.setGain(0.5)
        pull()
        feed()
        pull()
        require(silent(), "local playback must fill its reserve before it starts")
        feed(); feed()
        pull(); pull()
        require(left.allSatisfy { abs($0 - 0.25) < 1e-6 } && left == right, "local playback must apply the level")
        buffer.setGain(0)
        feed()
        pull()
        require(left[0] > 0.2 && left[511] < 1e-3, "a level change must ramp, not click")
        feed()
        pull()
        require(silent(), "zero must be silent")
        buffer.setGain(1)
        for _ in 0..<40 { feed() }
        pull()
        var blocks = 0
        repeat { pull(); blocks += 1 } while !silent() && blocks < 100
        require(blocks <= 9, "local playback must skip a backlog, not fall behind: \(blocks) blocks")

        // No device is opened here: the player must report one failure, retry, and stay stopped.
        var attempts = 0
        let player = LocalPlayer(sampleRate: rate) { _ in
            attempts += 1
            throw AudioFailure(message: "test output refused")
        }
        player.setLevel(0)
        require(attempts == 0, "a muted app must not open an output")
        player.setLevel(40)
        player.ensurePlaying()
        require(attempts == 2, "a failed output must be retried")
        player.stop()
        player.ensurePlaying()
        require(attempts == 2, "a stopped player must not restart")
        player.setLevel(40)
        require(attempts == 2, "a stopped player must not open after setLevel")

        var mutedAttempts = 0
        let muted = LocalPlayer(sampleRate: rate) { _ in mutedAttempts += 1 }
        muted.setLevel(0)
        muted.stop()
        muted.setLevel(40)
        require(mutedAttempts == 0, "a stopped muted player must not open after setLevel")

        var openedAttempts = 0
        let opened = LocalPlayer(sampleRate: rate) { _ in openedAttempts += 1 }
        opened.setLevel(40)
        require(openedAttempts == 1, "an active player must open once")
        opened.stop()
        opened.setLevel(40)
        require(openedAttempts == 1, "a stopped active player must not reopen")
        print("Local playback level, ramp, backlog and failure: pass")
    }

    static func main() {
        checkPlaybackSine()
        checkLocalPlayback()
        checkTimelineStateMachine()
        checkOfflineContinuity()
        checkReadFrameMemoryGrowth()
        require(playbackRenderFloor(now: 1_000_000_000, renderedThrough: nil, quantum: 12_000_000) == 1_002_000_000)
        require(playbackRenderFloor(now: 1_000_000_000, renderedThrough: 1_025_000_000, quantum: 12_000_000) == 1_039_000_000,
                "a future wall-clock deadline can already be behind native rendering")
        require(playbackFirstSample(target: 1_040_000_000, earliest: 1_039_000_000) == 0)
        require(playbackFirstSample(target: 1_040_000_000, earliest: 1_045_000_000) == 240,
                "conversion pauses must trim against the refreshed native clock")
        require(playbackFirstSample(target: 1_040_000_000, earliest: 1_050_000_000) == 480)
        var queue = PlaybackDeadlineQueue()
        // No completion callbacks arrive in this control. The native render clock advances.
        for tick in 0..<1000 {
            let rendered = UInt64(tick) * 10_000_000
            require(queue.admit(rendered + 75_000_000, renderedThrough: rendered),
                   "rendered buffers must release credits without a completion callback")
        }
        var stalled = PlaybackDeadlineQueue()
        for tick in 0..<12 {
            require(stalled.admit(UInt64(tick + 1) * 10_000_000, renderedThrough: nil))
        }
        require(!stalled.admit(130_000_000, renderedThrough: nil), "missing render progress stays bounded")
        require(!stalled.admit(130_000_000, renderedThrough: 9_999_999), "an unfinished buffer keeps its credit")
        require(stalled.admit(130_000_000, renderedThrough: 10_000_000), "a fully rendered buffer releases one credit")
        require(!stalled.admit(140_000_000, renderedThrough: 10_000_000), "render progress cannot release a credit twice")
        var telemetry = PlaybackDeadlineQueue()
        require(telemetry.admit(20_000_000, renderedThrough: nil, index: 7))
        require(telemetry.retire(through: 19_999_999).isEmpty)
        let rendered = telemetry.retire(through: 20_000_000)
        require(rendered.count == 1 && rendered[0].index == 7 && rendered[0].end == 20_000_000)
        require(telemetry.isEmpty && telemetry.retire(through: 20_000_000).isEmpty)
        require(telemetry.isEmpty && !telemetry.isFull)
        print("Playback queue: 1000 delayed-completion ticks and stalled/boundary controls passed")
    }
}
