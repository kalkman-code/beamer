import CoreAudio
import Foundation

// Built with -D BEAMER_AUDIO_QUEUE_TEST beside mac_audio.swift and mac_sender.swift.
// Exit 0 pass, 1 fail, 77 when this host cannot create a private aggregate device.
@main
struct OutputWatchTests {
    static func require(_ condition: Bool, _ message: String) {
        if !condition {
            FileHandle.standardError.write(Data((message + "\n").utf8))
            exit(1)
        }
    }

    static func main() {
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

        // Private, so no other process sees this device or its removal.
        let description: [String: Any] = [kAudioAggregateDeviceUIDKey: "uk.co.kalkman.beamer.output-watch-test.\(getpid())",
                                          kAudioAggregateDeviceNameKey: "Beamer output watch test",
                                          kAudioAggregateDeviceIsPrivateKey: 1]
        var device = AudioObjectID(0)
        guard AudioHardwareCreateAggregateDevice(description as CFDictionary, &device) == noErr else { exit(77) }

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
        exit(0)
    }
}
