import CoreAudio
import Foundation

// Built with -D BEAMER_AUDIO_QUEUE_TEST beside mac_audio.swift and mac_sender.swift.
// Exit 0 pass, 1 fail, 77 when this host cannot create a private aggregate device.
@main
struct OutputWatchTests {
    final class LifetimeSentinel {}

    static func require(_ condition: Bool, _ message: String) {
        if !condition {
            FileHandle.standardError.write(Data((message + "\n").utf8))
            exit(1)
        }
    }

    static func createPrivateAggregateDevice(tag: String) -> AudioObjectID {
        // Private, so no other process sees this device or its removal.
        let description: [String: Any] = [
            kAudioAggregateDeviceUIDKey: "uk.co.kalkman.beamer.\(tag).\(getpid())",
            kAudioAggregateDeviceNameKey: "Beamer \(tag) test",
            kAudioAggregateDeviceIsPrivateKey: 1,
        ]
        var device = AudioObjectID(0)
        guard AudioHardwareCreateAggregateDevice(description as CFDictionary, &device) == noErr else { exit(77) }
        // Core Audio updates the client HAL device list asynchronously from coreaudiod.
        let deadline = Date().addingTimeInterval(2)
        while Date() < deadline {
            if audioDevices().contains(device)
                && property(device, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, UInt32(0)) == 1 {
                break
            }
            Thread.sleep(forTimeInterval: 0.02)
        }
        return device
    }

    static func runOutputWatchTest() {
        // Count the watch's output lines in-process: each line is one refresh.
        var fds: [Int32] = [0, 0]
        require(pipe(&fds) == 0 && dup2(fds[1], STDOUT_FILENO) >= 0, "stdout pipe")
        let lock = NSLock()
        var lines = 0
        Thread.detachNewThread {
            let reader = FileHandle(fileDescriptor: fds[0])
            while true {
                let data = reader.availableData
                if data.isEmpty { return }
                lock.lock(); lines += data.filter { $0 == 10 }.count; lock.unlock()
            }
        }
        func count() -> Int { lock.lock(); defer { lock.unlock() }; return lines }
        func settle(after: Int) -> Int {
            // Wait until no refresh has arrived for half a second, at most ten seconds.
            var last = count(), quiet = Date(), deadline = Date().addingTimeInterval(10)
            while Date() < deadline && Date().timeIntervalSince(quiet) < 0.5 {
                Thread.sleep(forTimeInterval: 0.05)
                let now = count()
                if now != last { last = now; quiet = Date() }
            }
            return last - after
        }

        let device = createPrivateAggregateDevice(tag: "output-watch-test")

        let watch = OutputDeviceWatch()
        do {
            try watch.queue.sync {
                try watch.listen(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDevices)
                try watch.listen(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice)
                watch.systemListeners = watch.listeners.count
                try watch.refresh()
            }
        } catch {
            require(false, "watch start failed: \(error)")
        }
        require(audioDevices().contains(device), "the private device must be listed in this process")
        let baseline = watch.listeners.count
        let repeats = 40
        for _ in 0..<repeats {
            try? watch.queue.sync { try watch.refresh() }
        }
        require(watch.listeners.count == baseline, "a refresh must replace device listeners, not add to them")
        let before = settle(after: 0)
        require(before >= repeats, "every refresh writes one output list")

        // One device-level event. A listener left behind by an earlier refresh would refresh again here.
        AudioHardwareDestroyAggregateDevice(device)
        let after = settle(after: count())
        require(after >= 1, "the device removal must refresh the output list")
        require(after <= 3, "one device removal caused \(after) refreshes after \(repeats) earlier refreshes; removed listeners are still live")
        FileHandle.standardError.write(Data("output watch: \(after) refreshes for one device removal after \(repeats) refreshes\n".utf8))
    }

    static func runRepeatedWatchTest(
        tag: String,
        expectedDisconnect: String,
        register: (AudioObjectID, Int, @escaping (String) -> Void) throws -> () -> Void
    ) {
        let device = createPrivateAggregateDevice(tag: tag)
        require(audioDevices().contains(device), "the private device must be listed in this process")
        AudioPropertyWatch.resetTestCounters()
        require(AudioPropertyWatch.activeWatchCount == 0, "no active watches before start")

        let lock = NSLock()
        var staleCallbacks = 0
        var activeReasons: [String] = []
        let repeats = 40

        for index in 0..<repeats {
            weak var sentinelRef: LifetimeSentinel?
            do {
                let sentinel = LifetimeSentinel()
                sentinelRef = sentinel
                let unwatch = try! register(device, index) { _ in
                    _ = sentinel
                    lock.lock(); staleCallbacks += 1; lock.unlock()
                }
                require(AudioPropertyWatch.activeWatchCount == 1, "\(tag): watch must be registered while active")
                unwatch()
                unwatch()
                require(AudioPropertyWatch.activeWatchCount == 0, "\(tag): unwatch must release registry entry")
            }
            require(sentinelRef == nil, "\(tag): unwatch must release listener closure context")
        }
        require(AudioPropertyWatch.removeFailureCount == 0,
                "\(tag): removing live listeners returned \(AudioPropertyWatch.removeFailureCount) errors")

        let activeUnwatch = try! register(device, repeats) { reason in
            lock.lock(); activeReasons.append(reason); lock.unlock()
        }
        require(AudioPropertyWatch.activeWatchCount == 1, "\(tag): active watch must be registered")

        AudioHardwareDestroyAggregateDevice(device)

        var lastRaw = AudioPropertyWatch.rawCallbackCount
        var quiet = Date()
        let deadline = Date().addingTimeInterval(10)
        while Date() < deadline {
            Thread.sleep(forTimeInterval: 0.05)
            let nowRaw = AudioPropertyWatch.rawCallbackCount
            lock.lock()
            let gotReason = activeReasons.contains(expectedDisconnect)
            lock.unlock()
            if nowRaw != lastRaw {
                lastRaw = nowRaw
                quiet = Date()
            } else if gotReason && Date().timeIntervalSince(quiet) >= 0.5 {
                break
            }
        }

        lock.lock()
        let observedStale = staleCallbacks
        let observedReasons = activeReasons
        lock.unlock()
        let observedRaw = AudioPropertyWatch.rawCallbackCount

        activeUnwatch()
        require(AudioPropertyWatch.activeWatchCount == 0, "\(tag): final unwatch must clear active registry")
        require(observedStale == 0, "\(tag): \(observedStale) removed listeners fired after device removal")
        require(observedReasons.contains(expectedDisconnect),
                "\(tag): active watcher did not report '\(expectedDisconnect)'; got \(observedReasons)")
        require(observedRaw >= 1 && observedRaw <= 3,
                "\(tag): one device removal invoked raw listener \(observedRaw) times after \(repeats) add/remove cycles; removed listeners leaked")

        var failed = false
        do {
            _ = try register(AudioObjectID(kAudioObjectUnknown), 0) { _ in }
        } catch {
            failed = true
        }
        require(failed, "\(tag): invalid device registration must fail")
        require(AudioPropertyWatch.activeWatchCount == 0, "\(tag): failed registration must clean up context")

        FileHandle.standardError.write(
            Data("\(tag): \(observedRaw) raw callbacks for one device removal after \(repeats) add/remove cycles\n".utf8)
        )
    }

    static func main() {
        let mode = CommandLine.arguments.dropFirst().first ?? "output-watch"
        switch mode {
        case "output-watch":
            runOutputWatchTest()
        case "device-watch":
            runRepeatedWatchTest(tag: "device-watch-test", expectedDisconnect: "Selected audio device disconnected") {
                device, _, onLoss in
                try watchDevice(device, onLoss: onLoss)
            }
        case "mic-watch":
            runRepeatedWatchTest(tag: "mic-watch-test", expectedDisconnect: "Microphone input device disconnected") {
                device, index, onLoss in
                try watchMicrophone(device, watchDefault: index % 2 == 0, onLoss: onLoss)
            }
        default:
            require(false, "unknown test mode: \(mode)")
        }
        exit(0)
    }
}
