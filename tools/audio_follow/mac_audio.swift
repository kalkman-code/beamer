// Native helper. Capture is refused before any authorisation request.
import Foundation
import CoreGraphics
import ScreenCaptureKit
import AVFoundation
import AppKit
import CoreAudio
import AudioToolbox
import Security

let rate = 48_000.0
let frames = 480
let frameBytes = 1920

func report(_ value: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) {
        FileHandle.standardError.write(data + Data([10]))
    }
}

func fail(_ message: String) -> Never {
    report(["error": message])
    exit(2)
}

func appendLE<T: FixedWidthInteger>(_ value: T, to data: inout Data) {
    var value = value.littleEndian
    withUnsafeBytes(of: &value) { data.append(contentsOf: $0) }
}

func readFrame(size: Int = frameBytes) -> Data? {
    var data = Data(count: size)
    var offset = 0
    var readErrno: Int32 = 0
    let status: Int = data.withUnsafeMutableBytes { raw in
        guard let base = raw.baseAddress else { return -1 }
        while offset < size {
            let count = Darwin.read(STDIN_FILENO, base.advanced(by: offset), size - offset)
            if count > 0 {
                offset += count
                continue
            }
            if count == 0 {
                return 0
            }
            if errno == EINTR {
                continue
            }
            readErrno = errno
            return -1
        }
        return 1
    }
    if status == 0 {
        if offset > 0 { fail("Truncated PCM input") }
        return nil
    }
    if status < 0 {
        fail("PCM input read failed: errno \(readErrno)")
    }
    return data
}

let playedLock = NSLock()
let renderHistory = 6000
var played = [UInt64](repeating: 0, count: renderHistory)
var playedIndices = [Int](repeating: -1, count: renderHistory)

func queuedInputBytes() -> Int32 {
    var bytes: Int32 = 0
    // FIONREAD is a function-like macro Swift does not import: _IOR('f', 127, int).
    return ioctl(FileHandle.standardInput.fileDescriptor, 0x4004_667F, &bytes) == 0 ? bytes : 0
}

func property<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
                 _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal, _ empty: T) -> T? {
    var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
    var value = empty
    var size = UInt32(MemoryLayout<T>.size)
    return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value) == noErr ? value : nil
}

func defaultOutputDevice() -> AudioObjectID? {
    property(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyScopeGlobal, AudioObjectID(0))
}

func defaultInputDevice() -> AudioObjectID? {
    guard let device = property(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultInputDevice,
                                kAudioObjectPropertyScopeGlobal, AudioObjectID(0)),
          device != kAudioObjectUnknown,
          property(device, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, UInt32(0)) == 1 else {
        return nil
    }
    return device
}

func inputDevices() -> [AudioObjectID] {
    audioDevices().filter { device in
        var streams = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams,
                                                 mScope: kAudioObjectPropertyScopeInput, mElement: kAudioObjectPropertyElementMain)
        var streamSize: UInt32 = 0
        return AudioObjectGetPropertyDataSize(device, &streams, 0, nil, &streamSize) == noErr && streamSize > 0
            && property(device, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, UInt32(0)) == 1
    }
}

func inputRows() -> [[String: Any]] {
    let current = defaultInputDevice()
    return inputDevices().compactMap { device in
        guard let uid = outputUID(device),
              let name = property(device, kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal, "" as CFString) else { return nil }
        return ["id": uid, "name": name as String, "available": true, "default": current == device,
                "virtual": isVirtualAudioDevice(device)]
    }
}

func audioDevices() -> [AudioObjectID] {
    var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyDevices,
                                             mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size) == noErr else { return [] }
    var devices = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &devices) == noErr else { return [] }
    return devices
}

func outputDevices() -> [AudioObjectID] {
    audioDevices().filter { device in
        var streams = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams,
                                                  mScope: kAudioObjectPropertyScopeOutput, mElement: kAudioObjectPropertyElementMain)
        var streamSize: UInt32 = 0
        return AudioObjectGetPropertyDataSize(device, &streams, 0, nil, &streamSize) == noErr && streamSize > 0
            && property(device, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, UInt32(0)) == 1
    }
}

func outputUID(_ device: AudioObjectID) -> String? {
    property(device, kAudioDevicePropertyDeviceUID, kAudioObjectPropertyScopeGlobal, "" as CFString) as String?
}

func setSpeakerMute(_ device: AudioObjectID, muted: Bool) -> Bool {
    var address = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyMute,
        mScope: kAudioObjectPropertyScopeOutput, mElement: kAudioObjectPropertyElementMain)
    var value: UInt32 = muted ? 1 : 0
    var settable: DarwinBoolean = false
    guard let current = property(device, address.mSelector, address.mScope, UInt32(0)),
          current != value, AudioObjectIsPropertySettable(device, &address, &settable) == noErr,
          settable.boolValue else { return false }
    return AudioObjectSetPropertyData(device, &address, 0, nil, UInt32(MemoryLayout<UInt32>.size), &value) == noErr
}

func isVirtualAudioDevice(_ device: AudioObjectID) -> Bool {
    let transport = property(device, kAudioDevicePropertyTransportType,
                             kAudioObjectPropertyScopeGlobal, UInt32(0))
    return transport == kAudioDeviceTransportTypeVirtual || transport == kAudioDeviceTransportTypeAggregate
}

func outputRows() -> [[String: Any]] {
    let current = defaultOutputDevice()
    return outputDevices().compactMap { device in
        guard let uid = outputUID(device),
              let name = property(device, kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal, "" as CFString) else { return nil }
        var inputs = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams,
            mScope: kAudioObjectPropertyScopeInput, mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        let status = AudioObjectGetPropertyDataSize(device, &inputs, 0, nil, &size)
        return ["id": uid, "name": name as String, "available": true,
                "input_streams": status == noErr ? Int(size) / MemoryLayout<AudioStreamID>.size : -1,
                "default": current == device, "virtual": isVirtualAudioDevice(device)]
    }
}

func writeDeviceJSON(_ value: Any) throws {
    let data = try JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    FileHandle.standardOutput.write(data + Data([10]))
}

final class OutputDeviceWatch {
    let queue = DispatchQueue(label: "beamer.audio.outputs", qos: .utility)
    var listeners: [(AudioObjectID, AudioObjectPropertyAddress)] = []
    var systemListeners = 0
    var stopped = false
    // A callback can still be in flight after its listener is removed, so the watch stays alive
    // for the rest of the helper process rather than freeing the context under that callback.
    lazy var context = Unmanaged.passRetained(self).toOpaque()

    // AudioObjectRemovePropertyListenerBlock reports success for a Swift block but leaves it
    // registered, so each refresh added a live copy that refreshed again on the next device event
    // and the copies multiplied until the helper spun. A C callback and context are removed exactly.
    static let changed: AudioObjectPropertyListenerProc = { _, _, _, context in
        let watch = Unmanaged<OutputDeviceWatch>.fromOpaque(context!).takeUnretainedValue()
        watch.queue.async {
            guard !watch.stopped else { return }
            do { try watch.refresh() } catch { fail("Audio output notifications failed: \(error)") }
        }
        return noErr
    }

    func listen(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
                _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) throws {
        var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope,
                                                mElement: kAudioObjectPropertyElementMain)
        guard AudioObjectHasProperty(object, &address) else { return }
        try checked(AudioObjectAddPropertyListener(object, &address, Self.changed, context), "Output listener")
        listeners.append((object, address))
    }

    func remove(from index: Int) {
        for (object, storedAddress) in listeners.dropFirst(index) {
            var address = storedAddress
            AudioObjectRemovePropertyListener(object, &address, Self.changed, context)
        }
        listeners.removeSubrange(index...)
    }

    func refresh() throws {
        // Retain the system listeners while the device listeners follow hotplug generations.
        remove(from: systemListeners)
        for device in audioDevices() {
            try listen(device, kAudioDevicePropertyDeviceIsAlive)
            try listen(device, kAudioObjectPropertyName)
            try listen(device, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeOutput)
            try listen(device, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput)
        }
        try writeDeviceJSON(["inputs": inputRows(), "outputs": outputRows()])
    }

    func run() throws {
        defer { queue.sync { stopped = true; remove(from: 0) } }
        try queue.sync {
            try listen(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDevices)
            try listen(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice)
            try listen(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultInputDevice)
            systemListeners = listeners.count
            try refresh()
        }
        while !FileHandle.standardInput.readData(ofLength: 1).isEmpty {}
    }
}

func selectedOutput(_ uid: String) -> AudioObjectID? {
    outputDevices().first { outputUID($0) == uid }
}

@MainActor
func serveSourceLists(_ discover: () -> [[String: Any]]) async throws {
    FileHandle.standardOutput.write(Data("ready\n".utf8))
    for try await byte in FileHandle.standardInput.bytes {
        guard byte == 83 else { throw AudioFailure(message: "Invalid source request") }
        try autoreleasepool {
            try writeDeviceJSON(discover())
        }
    }
}

func sourceProcesses() -> [[String: Any]] {
    var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList,
                                             mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    check(AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size), "Process list size")
    guard size <= 65_536 else { fail("Too many audio processes") }
    var processes = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    check(AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &processes), "Process list")
    let apps = NSWorkspace.shared.runningApplications.filter {
        $0.activationPolicy == .regular && $0.bundleIdentifier != nil
            && !$0.bundleIdentifier!.lowercased().hasPrefix("uk.co.kalkman.beamer")
    }
    let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    let visible = Set(windows.compactMap { window -> pid_t? in
        guard window[kCGWindowLayer as String] as? Int == 0 else { return nil }
        return (window[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value
    })
    var sources: [[String: Any]] = processes.compactMap { process in
        let running = property(process, kAudioProcessPropertyIsRunningOutput, kAudioObjectPropertyScopeGlobal, UInt32(0)) == 1
        guard let pid = property(process, kAudioProcessPropertyPID, kAudioObjectPropertyScopeGlobal, pid_t(0)),
              pid > 0, pid != getpid(), pid != getppid() else { return nil }
        let bundle = property(process, kAudioProcessPropertyBundleID, kAudioObjectPropertyScopeGlobal, "" as CFString) as String? ?? ""
        guard !bundle.lowercased().hasPrefix("uk.co.kalkman.beamer") else { return nil }
        guard let app = apps.first(where: { $0.processIdentifier == pid || $0.bundleIdentifier == bundle })
            ?? apps.first(where: { bundle.hasPrefix($0.bundleIdentifier! + ".") }),
              let identity = app.bundleIdentifier, let name = app.localizedName else { return nil }
        let hasWindow = visible.contains(app.processIdentifier)
        guard running || hasWindow else { return nil }
        return ["id": String(pid), "app_id": "macos:" + identity, "name": String(name.prefix(512)),
                "audio": running, "window": hasWindow, "capture": true, "available": true]
    }
    let audioApps = Set(sources.compactMap { $0["app_id"] as? String })
    for app in apps where visible.contains(app.processIdentifier) {
        let identity = "macos:" + app.bundleIdentifier!
        if !audioApps.contains(identity), let name = app.localizedName {
            sources.append(["id": String(app.processIdentifier), "app_id": identity, "name": name,
                            "audio": false, "window": true, "capture": false, "available": true])
        }
    }
    return Array(sources.prefix(256))
}

struct AudioFailure: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

func checked(_ status: OSStatus, _ what: String) throws {
    if status != noErr { throw AudioFailure(message: "\(what) failed: \(status)") }
}

// Core Audio's AudioObjectRemovePropertyListenerBlock reports noErr for Swift blocks while
// leaving them registered. Use a C AudioObjectPropertyListenerProc with a unique token context
// so Core Audio removes every listener exactly and no in-flight callback can touch freed memory.
final class AudioPropertyWatch {
    private struct Registration {
        let object: AudioObjectID
        let address: AudioObjectPropertyAddress
        let handler: () -> Void
    }

    private static let registryLock = NSLock()
    private static var nextToken: UInt = 1
    private static var live: [UInt: AudioPropertyWatch] = [:]
    #if BEAMER_AUDIO_QUEUE_TEST
    private static var rawCallbacks = 0
    private static var removeFailures = 0

    static func resetTestCounters() {
        registryLock.lock()
        rawCallbacks = 0
        removeFailures = 0
        registryLock.unlock()
    }

    static var rawCallbackCount: Int {
        registryLock.lock()
        defer { registryLock.unlock() }
        return rawCallbacks
    }

    static var removeFailureCount: Int {
        registryLock.lock()
        defer { registryLock.unlock() }
        return removeFailures
    }

    static var activeWatchCount: Int {
        registryLock.lock()
        defer { registryLock.unlock() }
        return live.count
    }
    #endif

    private let token: UInt
    private let queue: DispatchQueue
    private var registrations: [Registration] = []
    private var stopped = false

    private var context: UnsafeMutableRawPointer {
        UnsafeMutableRawPointer(bitPattern: token)!
    }

    private static let changed: AudioObjectPropertyListenerProc = { object, count, addresses, rawContext in
        guard let rawContext else { return noErr }
        let token = UInt(bitPattern: rawContext)
        registryLock.lock()
        #if BEAMER_AUDIO_QUEUE_TEST
        rawCallbacks += 1
        #endif
        let watch = live[token]
        registryLock.unlock()
        guard let watch else { return noErr }
        let notified: [AudioObjectPropertyAddress] = count > 0
            ? Array(UnsafeBufferPointer(start: addresses, count: Int(count)))
            : []
        watch.queue.async {
            watch.dispatch(object: object, addresses: notified)
        }
        return noErr
    }

    init(label: String) {
        self.queue = DispatchQueue(label: label)
        Self.registryLock.lock()
        let assigned = Self.nextToken
        Self.nextToken &+= 1
        if Self.nextToken == 0 { Self.nextToken = 1 }
        self.token = assigned
        Self.live[assigned] = self
        Self.registryLock.unlock()
    }

    func listen(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
                _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal,
                what: String, handler: @escaping () -> Void) throws {
        var address = AudioObjectPropertyAddress(mSelector: selector, mScope: scope,
                                                 mElement: kAudioObjectPropertyElementMain)
        let registration = Registration(object: object, address: address, handler: handler)
        Self.registryLock.lock()
        if stopped {
            Self.registryLock.unlock()
            return
        }
        let index = registrations.count
        registrations.append(registration)
        Self.registryLock.unlock()
        let status = AudioObjectAddPropertyListener(object, &address, Self.changed, context)
        if status != noErr {
            Self.registryLock.lock()
            if !stopped && index < registrations.count {
                registrations.remove(at: index)
            }
            Self.registryLock.unlock()
            stop()
            try checked(status, what)
        }
    }

    private func dispatch(object: AudioObjectID, addresses: [AudioObjectPropertyAddress]) {
        Self.registryLock.lock()
        if stopped {
            Self.registryLock.unlock()
            return
        }
        let matching = registrations.filter { reg in
            reg.object == object && addresses.contains {
                let scopeMatches = $0.mScope == reg.address.mScope
                    || $0.mScope == kAudioObjectPropertyScopeWildcard
                    || reg.address.mScope == kAudioObjectPropertyScopeWildcard
                let elementMatches = $0.mElement == reg.address.mElement
                    || $0.mElement == kAudioObjectPropertyElementWildcard
                    || reg.address.mElement == kAudioObjectPropertyElementWildcard
                return $0.mSelector == reg.address.mSelector && scopeMatches && elementMatches
            }
        }
        Self.registryLock.unlock()
        for reg in matching {
            reg.handler()
        }
    }

    func stop() {
        Self.registryLock.lock()
        if stopped {
            Self.registryLock.unlock()
            return
        }
        stopped = true
        Self.live.removeValue(forKey: token)
        let toRemove = registrations
        registrations.removeAll()
        Self.registryLock.unlock()
        for reg in toRemove {
            var address = reg.address
            let status = AudioObjectRemovePropertyListener(reg.object, &address, Self.changed, context)
            #if BEAMER_AUDIO_QUEUE_TEST
            if status != noErr {
                Self.registryLock.lock()
                Self.removeFailures += 1
                Self.registryLock.unlock()
            }
            #else
            _ = status
            #endif
        }
    }
}

@discardableResult
func watchDevice(_ device: AudioObjectID, onLoss: @escaping (String) -> Void = { fail($0) }) throws -> () -> Void {
    let watch = AudioPropertyWatch(label: "beamer.audio.device-loss")
    try watch.listen(device, kAudioDevicePropertyDeviceIsAlive, what: "Device loss listener") {
        if property(device, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, UInt32(0)) != 1 {
            onLoss("Selected audio device disconnected")
        }
    }
    // A default-route event must never make AVAudioEngine silently move onto speakers.
    try watch.listen(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultOutputDevice,
                     what: "Route listener") {
        onLoss("System output route changed; select the output again")
    }
    return { watch.stop() }
}

func watchMicrophone(_ inputDevice: AudioObjectID, watchDefault: Bool,
                     onLoss: @escaping (String) -> Void) throws -> () -> Void {
    let watch = AudioPropertyWatch(label: "beamer.audio.mic-loss")
    try watch.listen(inputDevice, kAudioDevicePropertyDeviceIsAlive, what: "Mic loss listener") {
        if property(inputDevice, kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, UInt32(0)) != 1 {
            onLoss("Microphone input device disconnected")
        }
    }
    if watchDefault {
        try watch.listen(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultInputDevice,
                         what: "Default microphone listener") {
            if defaultInputDevice() != inputDevice {
                onLoss("Default microphone changed")
            }
        }
    }
    return { watch.stop() }
}

// API-reported output path, the reference for physical output; not an acoustic measurement.
func outputDeviceReference(uid: String? = nil) -> [String: Any] {
    guard let device = uid == nil ? defaultOutputDevice() : selectedOutput(uid!) else { return ["error": "selected output device is unavailable"] }
    let out = kAudioObjectPropertyScopeOutput
    let rate = property(device, kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, Float64(0)) ?? 0
    let frames = { (selector: AudioObjectPropertySelector) in Double(property(device, selector, out, UInt32(0)) ?? 0) }
    var streamLatency = 0.0
    var address = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams, mScope: out, mElement: kAudioObjectPropertyElementMain)
    var stream = AudioObjectID(0)
    var size = UInt32(MemoryLayout<AudioObjectID>.size)
    if AudioObjectGetPropertyData(device, &address, 0, nil, &size, &stream) == noErr, size > 0 {
        streamLatency = Double(property(stream, kAudioStreamPropertyLatency, kAudioObjectPropertyScopeGlobal, UInt32(0)) ?? 0)
    }
    let transport = property(device, kAudioDevicePropertyTransportType, kAudioObjectPropertyScopeGlobal, UInt32(0)) ?? 0
    let fourCC = String(bytes: withUnsafeBytes(of: transport.bigEndian) { Array($0) }, encoding: .ascii) ?? "?"
    let latency = frames(kAudioDevicePropertyLatency), safety = frames(kAudioDevicePropertySafetyOffset)
    let buffer = frames(kAudioDevicePropertyBufferFrameSize)
    return ["transport": fourCC, "sample_rate": rate, "device_latency_frames": latency,
            "safety_offset_frames": safety, "stream_latency_frames": streamLatency, "buffer_frames": buffer,
            "path_ms": rate > 0 ? (latency + safety + streamLatency + buffer) / rate * 1000 : 0]
}

struct PlaybackDeadlineQueue {
    private var pending = [(end: UInt64, index: Int)]()
    var isEmpty: Bool { pending.isEmpty }
    var isFull: Bool { pending.count >= 12 }

    mutating func retire(through time: UInt64) -> [(end: UInt64, index: Int)] {
        let rendered = pending.filter { $0.end <= time }
        pending.removeAll { $0.end <= time }
        return rendered
    }

    mutating func admit(_ end: UInt64, renderedThrough: UInt64?, index: Int = -1) -> Bool {
        if let renderedThrough { _ = retire(through: renderedThrough) }
        guard !isFull else { return false }
        pending.append((end, index))
        return true
    }

}

let playbackFrameDurationNs: UInt64 = 10_000_000
let playbackContinuityToleranceNs: UInt64 = 2_000_000

enum PlaybackScheduleAction: Equatable {
    case anchor(seconds: Double, resyncReason: String?)
    case contiguous
}

// Keep playback sample-continuous once started: anchor with host time only on the first
// block and after a real discontinuity (deadline trim, drop, gap, or queue underrun).
struct PlaybackTimeline {
    private(set) var anchored = false
    private(set) var expectedTargetNs: UInt64 = 0
    private var pendingDiscontinuity: String?

    private(set) var deadlineTrims = 0
    private(set) var trimmedFrames = 0
    private(set) var resyncs = 0
    private(set) var resyncReasons = [String: Int]()

    mutating func recordDeadlineTrim(_ framesTrimmed: Int, dropped: Bool) {
        guard framesTrimmed > 0 else { return }
        deadlineTrims += 1
        trimmedFrames += framesTrimmed
        if dropped && anchored {
            pendingDiscontinuity = "dropped"
        }
    }

    mutating func noteDiscontinuity(_ reason: String) {
        if anchored {
            pendingDiscontinuity = reason
        }
    }

    mutating func plan(target: UInt64, firstSample: Int, queueWasEmpty: Bool) -> PlaybackScheduleAction {
        let startSeconds = Double(target) / 1e9 + Double(firstSample) / rate
        if !anchored {
            anchored = true
            pendingDiscontinuity = nil
            expectedTargetNs = target &+ playbackFrameDurationNs
            return .anchor(seconds: startSeconds, resyncReason: nil)
        }

        var resyncReason: String?
        if firstSample > 0 {
            resyncReason = "trimmed"
        } else if let pending = pendingDiscontinuity {
            resyncReason = pending
        } else {
            let delta = target >= expectedTargetNs ? target - expectedTargetNs : expectedTargetNs - target
            if delta > playbackContinuityToleranceNs {
                resyncReason = "gap"
            } else if queueWasEmpty {
                resyncReason = "underrun"
            }
        }

        pendingDiscontinuity = nil
        if let reason = resyncReason {
            resyncs += 1
            resyncReasons[reason, default: 0] += 1
            expectedTargetNs = target &+ playbackFrameDurationNs
            return .anchor(seconds: startSeconds, resyncReason: reason)
        }

        expectedTargetNs = expectedTargetNs &+ playbackFrameDurationNs
        return .contiguous
    }
}

func reportIfWritable(_ value: [String: Any]) {
    var descriptor = pollfd(fd: STDERR_FILENO, events: Int16(POLLOUT), revents: 0)
    guard poll(&descriptor, 1, 0) > 0, (descriptor.revents & Int16(POLLOUT)) != 0 else { return }
    report(value)
}

func playbackRenderFloor(now: UInt64, renderedThrough: UInt64?, quantum: UInt64) -> UInt64 {
    max(now + 2_000_000, renderedThrough.map { $0 + quantum + 2_000_000 } ?? 0)
}

func playbackFirstSample(target: UInt64, earliest: UInt64) -> Int {
    target < earliest ? Int(min(Double(frames), ceil(Double(earliest - target) * rate / 1e9))) : 0
}

func unpackPlayback(_ pcm: Data, firstSample: Int, channels: UnsafePointer<UnsafeMutablePointer<Float>>) {
    for sample in firstSample..<frames {
        for channel in 0..<2 {
            let offset = (sample * 2 + channel) * 2
            let value = Int16(bitPattern: UInt16(pcm[offset]) | UInt16(pcm[offset + 1]) << 8)
            channels[channel][sample - firstSample] = Float(value) / 32768
        }
    }
}

func play(toneSeconds: Double? = nil, timed: Bool = false, output: String? = nil) throws {
    let engine = AVAudioEngine()
    let player = AVAudioPlayerNode()
    var unwatch: (() -> Void)?
    defer { unwatch?() }
    if let output {
        guard let device = selectedOutput(output), let unit = engine.outputNode.audioUnit else {
            fail("Selected output UID is unavailable; no fallback allowed")
        }
        var selected = device
        check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                   &selected, UInt32(MemoryLayout<AudioObjectID>.size)), "Output device selection")
        var actual = AudioObjectID(0)
        var size = UInt32(MemoryLayout<AudioObjectID>.size)
        check(AudioUnitGetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                   &actual, &size), "Output device verification")
        guard actual == device else { fail("Output selection was not honoured") }
        unwatch = try watchDevice(device)
        NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { _ in
            fail("Output configuration changed; audio stopped")
        }
    }
    guard let format = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2) else {
        fail("Cannot construct stereo output format")
    }
    engine.attach(player)
    if toneSeconds == nil && output == nil { player.volume = 0.02 }
    engine.connect(player, to: engine.mainMixerNode, format: format)
    try engine.start()
    defer { player.stop(); engine.stop() }
    let outputReference = outputDeviceReference(uid: output)
    let deviceRate = outputReference["sample_rate"] as? Double ?? 0
    let bufferFrames = outputReference["buffer_frames"] as? Double ?? 0
    let renderQuantum = deviceRate > 0 ? UInt64(ceil(bufferFrames / deviceRate * 1e9)) : 0
    if timed {
        let scheduling = audioThreadScheduling()
        report(["playback_qos": scheduling.qos, "playback_realtime": scheduling.realtime])
    }
    player.play()
    // Playback signals too, so PCM never queues in the pipe while the engine is still starting.
    FileHandle.standardOutput.write(Data("ready\n".utf8))
    // The receiver reserves native render-ahead time while its lead adapts up to 110 ms.
    // The 120 ms deadline limit below and the credit count both bound the queue.
    let slots = DispatchSemaphore(value: 12)
    var deadlines = PlaybackDeadlineQueue()
    var timeline = PlaybackTimeline()
    var renderedThrough: UInt64?
    func retireTimedBuffers() -> Bool {
        guard let time = player.lastRenderTime, time.isHostTimeValid else {
            renderedThrough = nil
            return false
        }
        let through = UInt64(AVAudioTime.seconds(forHostTime: time.hostTime) * 1e9)
        renderedThrough = through
        for entry in deadlines.retire(through: through) {
            played[entry.index % renderHistory] = through
            playedIndices[entry.index % renderHistory] = entry.index
        }
        return true
    }
    let group = DispatchGroup()
    var count = 0, input = -1, dropped = 0
    var lastReportedCounters = (trims: 0, trimmed: 0, resyncs: 0, dropped: 0)
    var lastCounterReportNs: UInt64 = 0
    func emitCountersIfNeeded(now: UInt64) {
        let current = (timeline.deadlineTrims, timeline.trimmedFrames, timeline.resyncs, dropped)
        guard current != lastReportedCounters else { return }
        guard lastCounterReportNs == 0 || now >= lastCounterReportNs &+ 250_000_000 else { return }
        reportIfWritable([
            "event": "playback_counters",
            "deadline_trims": timeline.deadlineTrims,
            "trimmed_samples": timeline.trimmedFrames,
            "resyncs": timeline.resyncs,
            "resync_reasons": timeline.resyncReasons,
            "dropped_for_latency": dropped,
        ])
        lastReportedCounters = current
        lastCounterReportNs = now
    }
    var rejectionCounts = [String: Int]()
    var rejections = [[String: Any]]()
    func reject(_ reason: String, _ index: Int, _ deadline: UInt64?, _ now: UInt64) {
        rejectionCounts[reason, default: 0] += 1
        if rejections.count < 128 {
            let headroom: Any
            if let deadline {
                headroom = (Double(deadline) - Double(now)) / 1e6
            } else {
                headroom = NSNull()
            }
            rejections.append(["reason": reason, "input_index": index,
                               "deadline_headroom_ms": headroom])
        }
    }
    while true {
        // Drain Objective-C autoreleased temporaries (AVAudioTime from lastRenderTime,
        // AVAudioPCMBuffer, JSONSerialization) on every 10 ms frame; main() is async
        // with no RunLoop, so without a per-frame pool they accumulate indefinitely.
        let keepGoing: Bool = autoreleasepool {
        var pcm: Data?
        var scheduled: AVAudioTime?
        var targetDeadline: UInt64?
        var firstSample = 0
        if let seconds = toneSeconds {
            if count >= Int(seconds * 100) { return false }
        } else {
            guard let record = readFrame(size: frameBytes + (timed ? 8 : 0)) else { return false }
            input += 1
            pcm = timed ? Data(record.dropFirst(8)) : record
            if timed {
                let target = record.prefix(8).enumerated().reduce(UInt64(0)) {
                    $0 | UInt64($1.element) << ($1.offset * 8)
                }
                targetDeadline = target
                let now = DispatchTime.now().uptimeNanoseconds
                if target > now && target - now > 120_000_000 {
                    fail("Playback deadline exceeds queue limit")
                }
                // Keep a small scheduling margin. Trim only expired samples, rather than
                // allowing a pipe or player stall to shift every later frame.
                _ = retireTimedBuffers()
                let earliest = playbackRenderFloor(now: DispatchTime.now().uptimeNanoseconds,
                                                   renderedThrough: renderedThrough, quantum: renderQuantum)
                if target < earliest {
                    firstSample = playbackFirstSample(target: target, earliest: earliest)
                    if firstSample >= frames {
                        timeline.recordDeadlineTrim(frames, dropped: true)
                        dropped += 1
                        reject("expired_deadline", input, target, now)
                        emitCountersIfNeeded(now: now)
                        return true
                    }
                }
            }
            // Playback only runs at real time, so a backlog left by an upstream stall never drains by itself
            // (+169 ms over 30 s). Dropping while more than two frames wait bounds the added latency.
            if !timed && queuedInputBytes() > Int32(frameBytes * 2) {
                dropped += 1
                return true
            }
        }
        let index = input
        // Completion delivery can lag audio rendering under load. Retire timed credits
        // from the player's render clock, retaining twelve buffers and the 120 ms cap.
        let admitted: Bool
        if targetDeadline != nil {
            let hasRenderClock = renderedThrough != nil
            admitted = !deadlines.isFull
            if !admitted && !hasRenderClock {
                fail("Native output render clock is unavailable")
            }
        } else {
            admitted = slots.wait(timeout: .now() + 1) == .success
        }
        guard admitted else {
            if timed {
                if firstSample > 0 {
                    timeline.recordDeadlineTrim(firstSample, dropped: true)
                } else {
                    timeline.noteDiscontinuity("dropped")
                }
                dropped += 1
                let now = DispatchTime.now().uptimeNanoseconds
                reject("render_queue_pressure", input, targetDeadline, now)
                emitCountersIfNeeded(now: now)
                return true
            }
            fail("Output device stalled")
        }
        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 480),
              let channels = buffer.floatChannelData else { fail("Cannot allocate output buffer") }
        buffer.frameLength = AVAudioFrameCount(frames - firstSample)
        if let pcm {
            unpackPlayback(pcm, firstSample: firstSample, channels: channels)
        } else {
            for sample in firstSample..<frames {
                for channel in 0..<2 {
                    // A quiet synthetic signal, confined to this process for the capture filter.
                    channels[channel][sample] = 0.002 * sin(Float(count * frames + sample) * 2 * .pi * 997 / 48000)
                }
            }
        }
        if timed {
            if let targetDeadline {
                _ = retireTimedBuffers()
                let now = DispatchTime.now().uptimeNanoseconds
                let earliest = playbackRenderFloor(now: now,
                                                   renderedThrough: renderedThrough, quantum: renderQuantum)
                let required = playbackFirstSample(target: targetDeadline, earliest: earliest)
                if required > firstSample {
                    let extra = required - firstSample
                    if required >= frames {
                        timeline.recordDeadlineTrim(frames, dropped: true)
                        dropped += 1
                        reject("expired_before_schedule", input, targetDeadline, now)
                        emitCountersIfNeeded(now: now)
                        return true
                    }
                    for channel in 0..<2 {
                        for sample in 0..<(frames - required) {
                            channels[channel][sample] = channels[channel][sample + extra]
                        }
                    }
                    firstSample = required
                    buffer.frameLength = AVAudioFrameCount(frames - required)
                }
                // Only buffers ready for scheduling enter the render ledger. A conversion
                // pause cannot make an unscheduled buffer appear to have been rendered.
                let queueWasEmpty = deadlines.isEmpty
                if !deadlines.admit(targetDeadline + playbackFrameDurationNs, renderedThrough: nil, index: index) {
                    if firstSample > 0 {
                        timeline.recordDeadlineTrim(firstSample, dropped: true)
                    } else {
                        timeline.noteDiscontinuity("dropped")
                    }
                    dropped += 1
                    reject("render_queue_pressure", input, targetDeadline, now)
                    emitCountersIfNeeded(now: now)
                    return true
                }
                if firstSample > 0 {
                    timeline.recordDeadlineTrim(firstSample, dropped: false)
                }
                switch timeline.plan(target: targetDeadline, firstSample: firstSample, queueWasEmpty: queueWasEmpty) {
                case let .anchor(seconds, _):
                    scheduled = AVAudioTime(hostTime: AVAudioTime.hostTime(forSeconds: seconds))
                case .contiguous:
                    scheduled = nil
                }
                emitCountersIfNeeded(now: now)
            }
            // No completion closures accumulate behind a stalled dispatch queue.
            player.scheduleBuffer(buffer, at: scheduled, options: [], completionHandler: nil)
        } else {
            group.enter()
            player.scheduleBuffer(buffer, at: scheduled, options: [], completionCallbackType: .dataRendered) { _ in
                slots.signal()
                group.leave()
            }
        }
        count += 1
        return true
        }
        if !keepGoing { break }
    }
    let completed: Bool
    if timed {
        let until = DispatchTime.now().uptimeNanoseconds + 2_000_000_000
        while !deadlines.isEmpty && DispatchTime.now().uptimeNanoseconds < until {
            autoreleasepool {
                _ = retireTimedBuffers()
            }
            if !deadlines.isEmpty { Thread.sleep(forTimeInterval: 0.002) }
        }
        completed = deadlines.isEmpty
    } else {
        completed = group.wait(timeout: .now() + 2) == .success
    }
    var result: [String: Any] = ["played_buffers": count, "dropped_for_latency": dropped,
                                 "trimmed_samples": timeline.trimmedFrames,
                                 "deadline_trims": timeline.deadlineTrims,
                                 "resyncs": timeline.resyncs,
                                 "resync_reasons": timeline.resyncReasons,
                                 "timed": timed, "drained": completed,
                                 "rejection_counts": rejectionCounts, "rejections": rejections,
                                 "output_presentation_latency_ms": engine.outputNode.presentationLatency * 1000,
                                 "output_device": outputReference]
    playedLock.lock()
    // Keep production telemetry bounded after epoch renewal removes the session cap.
    let first = max(0, input + 1 - renderHistory)
    result["rendered_ns_first_index"] = first
    result["rendered_ns"] = (first..<(input + 1)).map {
        playedIndices[$0 % renderHistory] == $0 ? played[$0 % renderHistory] : 0
    }
    playedLock.unlock()
    report(result)
    if !completed { fail("Playback did not drain") }
}

final class Capture: NSObject, SCStreamOutput, SCStreamDelegate {
    var pending = Data()
    var pendingTime: UInt64 = 0
    var emitted = 0

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fail("Capture stopped: \(error.localizedDescription)")
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .audio, sampleBuffer.isValid,
              let description = CMSampleBufferGetFormatDescription(sampleBuffer),
              let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(description) else { return }
        let audio = asbd.pointee
        guard audio.mFormatID == kAudioFormatLinearPCM, audio.mSampleRate == rate,
              audio.mChannelsPerFrame == 2, audio.mBitsPerChannel == 32,
              audio.mFormatFlags & kAudioFormatFlagIsFloat != 0 else {
            fail("Capture format is not 48 kHz stereo float PCM")
        }
        let list = AudioBufferList.allocate(maximumBuffers: 2)
        defer { free(list.unsafeMutablePointer) }
        var block: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer, bufferListSizeNeededOut: nil, bufferListOut: list.unsafeMutablePointer,
            bufferListSize: MemoryLayout<AudioBufferList>.size + MemoryLayout<AudioBuffer>.size,
            blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment, blockBufferOut: &block)
        guard status == noErr else { fail("Cannot read capture buffer: \(status)") }
        let count = CMSampleBufferGetNumSamples(sampleBuffer)
        let planar = audio.mFormatFlags & kAudioFormatFlagIsNonInterleaved != 0
        guard list.count == (planar ? 2 : 1), list.allSatisfy({ $0.mData != nil }),
              list.allSatisfy({ Int($0.mDataByteSize) >= count * 4 * (planar ? 1 : 2) }) else {
            fail("Capture buffer layout is invalid")
        }
        let pts = CMSampleBufferGetPresentationTimeStamp(sampleBuffer).seconds
        let host = CMClockGetTime(CMClockGetHostTimeClock()).seconds
        let age = host - pts
        guard age.isFinite, age >= -0.1, age < 5 else { fail("Capture timestamp is outside host clock") }
        let now = DispatchTime.now().uptimeNanoseconds
        let captured = now - UInt64(max(0, age) * 1_000_000_000)
        if pending.isEmpty { pendingTime = captured }
        for sample in 0..<count {
            for channel in 0..<2 {
                let buffer = list[planar ? channel : 0]
                let floats = buffer.mData!.assumingMemoryBound(to: Float.self)
                let value = floats[planar ? sample : sample * 2 + channel]
                guard value.isFinite else { fail("Non-finite capture sample") }
                appendLE(Int16(max(-32768, min(32767, value * 32768))), to: &pending)
            }
        }
        while pending.count >= frameBytes {
            var record = Data()
            appendLE(pendingTime, to: &record)
            record.append(pending.prefix(frameBytes))
            FileHandle.standardOutput.write(record)
            pending.removeFirst(frameBytes)
            pendingTime += 10_000_000
            emitted += 1
        }
    }
}

// Core Audio process tap on one PID. The IO block only copies device-rate floats into a preallocated
// single-producer/single-consumer ring and records a host-time anchor per callback; it never waits on the
// lock, so contention or a full ring drops that callback and marks a gap. A writer thread reads the ring
// outside the lock, resamples to 48 kHz and owns the blocking stdout pipe.
final class Tap {
    static let anchorSlots = 4096
    let inRate: Double
    let capacity: Int
    let ring: UnsafeMutablePointer<Float>
    let anchorIndex = UnsafeMutablePointer<Int>.allocate(capacity: anchorSlots)
    let anchorTime = UnsafeMutablePointer<UInt64>.allocate(capacity: anchorSlots)
    let anchorGap = UnsafeMutablePointer<Bool>.allocate(capacity: anchorSlots)
    var head = 0, tail = 0, anchorHead = 0, anchorTail = 0
    // IO-thread only.
    var gapPending = false, dropped = 0, callbacks = 0
    var emitted = 0, gaps = 0, peak: Int16 = 0
    let lock = NSLock()
    let ready = DispatchSemaphore(value: 0)
    var finished = false
    var failure: String?
    let live: Bool
    let timebase: mach_timebase_info_data_t = { var info = mach_timebase_info_data_t(); mach_timebase_info(&info); return info }()

    init(inRate: Double, live: Bool = false) {
        self.inRate = inRate
        self.live = live
        capacity = Int(inRate) * 2
        ring = UnsafeMutablePointer<Float>.allocate(capacity: capacity * 2)
    }

    func ns(_ host: UInt64) -> UInt64 { host * UInt64(timebase.numer) / UInt64(timebase.denom) }

    func stop(_ error: String? = nil) {
        lock.lock()
        finished = true
        if failure == nil { failure = error }
        lock.unlock()
        ready.signal()
    }

    var stopped: Bool {
        lock.lock()
        defer { lock.unlock() }
        return finished
    }

    func writeRecord(_ data: Data) -> Bool {
        if !live { FileHandle.standardOutput.write(data); return true }
        return data.withUnsafeBytes { bytes in
            var offset = 0
            while offset < data.count {
                if stopped { return false }
                let written = Darwin.write(STDOUT_FILENO, bytes.baseAddress!.advanced(by: offset), data.count - offset)
                if written > 0 { offset += written; continue }
                if written < 0 && (errno == EAGAIN || errno == EINTR) {
                    Thread.sleep(forTimeInterval: 0.002)
                    continue
                }
                stop("Capture output pipe closed")
                return false
            }
            return true
        }
    }

    func consume(_ list: UnsafePointer<AudioBufferList>, _ time: UnsafePointer<AudioTimeStamp>) {
        callbacks += 1
        let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: list))
        guard time.pointee.mFlags.contains(.hostTimeValid), let first = buffers.first, first.mData != nil else { return }
        let planar = buffers.count >= 2
        let count = Int(first.mDataByteSize) / 4 / (planar ? 1 : 2)
        guard count > 0 else { return }
        guard lock.try() else {
            dropped += 1
            gapPending = true
            return
        }
        if finished { lock.unlock(); return }
        let start = head
        let room = capacity - (head - tail) >= count && anchorHead - anchorTail < Tap.anchorSlots
        lock.unlock()
        guard room else {
            dropped += 1
            gapPending = true
            return
        }
        // Slots past head are free until head is published, so the copy needs no lock.
        for sample in 0..<count {
            let slot = ((start + sample) % capacity) * 2
            for channel in 0..<2 {
                let floats = buffers[planar ? channel : 0].mData!.assumingMemoryBound(to: Float.self)
                let value = floats[planar ? sample : sample * 2 + channel]
                ring[slot + channel] = value.isFinite ? value : 0
            }
        }
        let anchor = anchorHead % Tap.anchorSlots
        anchorIndex[anchor] = start
        anchorTime[anchor] = ns(time.pointee.mHostTime)
        anchorGap[anchor] = gapPending
        guard lock.try() else {
            // Unpublished: the samples are simply overwritten by the next callback.
            dropped += 1
            gapPending = true
            return
        }
        gapPending = false
        anchorHead += 1
        head += count
        lock.unlock()
        ready.signal()
    }

    func writer() {
        _ = audioThreadScheduling()
        guard let inFormat = AVAudioFormat(standardFormatWithSampleRate: inRate, channels: 2),
              let outFormat = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2),
              let converter = AVAudioConverter(from: inFormat, to: outFormat) else { stop("Cannot build resampler"); return }
        var base = 0, produced = 0
        var anchors: [(index: Int, time: UInt64)] = []
        var pending = Data()
        var pendingTime: UInt64 = 0
        while true {
            ready.wait()
            lock.lock()
            let end = head, firstAnchor = anchorTail, lastAnchor = anchorHead, done = finished
            lock.unlock()
            if live && done { return }
            if firstAnchor == lastAnchor {
                if done {
                    // A zero timestamp ends the stream; LaunchServices may hold the pipe open after exit.
                    _ = writeRecord(Data(count: frameBytes + 8))
                    return
                }
                continue
            }
            // One segment per callback, so a gap always falls on a segment boundary.
            for k in firstAnchor..<lastAnchor {
                let ok: Bool = autoreleasepool {
                let slot = k % Tap.anchorSlots
                let start = anchorIndex[slot]
                let stop = k + 1 < lastAnchor ? anchorIndex[(k + 1) % Tap.anchorSlots] : end
                if anchorGap[slot] {
                    // Never join pre- and post-gap audio under one timestamp.
                    gaps += 1
                    pending.removeAll(keepingCapacity: true)
                    converter.reset()
                    anchors.removeAll()
                    base = start
                    produced = 0
                }
                anchors.append((start, anchorTime[slot]))
                let length = stop - start
                guard let input = AVAudioPCMBuffer(pcmFormat: inFormat, frameCapacity: AVAudioFrameCount(length)),
                      let channels = input.floatChannelData else { self.stop("Cannot allocate resampler input"); return false }
                for sample in 0..<length {
                    let index = ((start + sample) % capacity) * 2
                    channels[0][sample] = ring[index]
                    channels[1][sample] = ring[index + 1]
                }
                input.frameLength = AVAudioFrameCount(length)
                let room = AVAudioFrameCount(Double(length) * rate / inRate) + 64
                guard let output = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: room),
                      let converted = output.floatChannelData else { self.stop("Cannot allocate resampler output"); return false }
                var given = false
                var error: NSError?
                converter.convert(to: output, error: &error) { _, status in
                    if given { status.pointee = .noDataNow; return nil }
                    given = true
                    status.pointee = .haveData
                    return input
                }
                if let error { self.stop("Resampling failed: \(error.localizedDescription)"); return false }
                // shortcut: ignores the converter's few-sample group delay, below a millisecond at these rates.
                for sample in 0..<Int(output.frameLength) {
                    if pending.isEmpty {
                        let source = Double(base) + Double(produced + sample) * inRate / rate
                        while anchors.count > 1 && Double(anchors[1].index) <= source { anchors.removeFirst() }
                        let anchor = anchors[0]
                        pendingTime = anchor.time + UInt64(max(0, (source - Double(anchor.index)) / inRate * 1e9))
                    }
                    for channel in 0..<2 {
                        let pcm = Int16(max(-32768, min(32767, converted[channel][sample] * 32768)))
                        peak = max(peak, pcm == Int16.min ? Int16.max : abs(pcm))
                        appendLE(pcm, to: &pending)
                    }
                    if pending.count == frameBytes {
                        var record = Data()
                        appendLE(pendingTime, to: &record)
                        record.append(pending)
                        if !writeRecord(record) { return false }
                        emitted += 1
                        pending.removeAll(keepingCapacity: true)
                    }
                }
                produced += Int(output.frameLength)
                return true
                }
                if !ok { return }
            }
            lock.lock()
            tail = end
            anchorTail = lastAnchor
            lock.unlock()
        }
    }
}

func check(_ status: OSStatus, _ what: String) {
    if status != noErr { fail("\(what) failed: \(status)") }
}

@available(macOS 14.2, *)
func translatePIDToProcessObject(_ pid: pid_t) throws -> AudioObjectID {
    var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
                                             mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var pidValue = pid
    var process = AudioObjectID(kAudioObjectUnknown)
    var size = UInt32(MemoryLayout<AudioObjectID>.size)
    try checked(AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address,
                                           UInt32(MemoryLayout<pid_t>.size), &pidValue, &size, &process), "PID translation")
    return process
}

// Carries tapped stereo audio from the capture callback to the output callback. Both run on audio
// threads, so neither waits: a side that loses the lock keeps working from the last published index.
final class LocalPlaybackBuffer {
    static let target = 1024   // About 21 ms: enough for a 512-frame callback on either side.
    static let slack = 3072    // Beyond this the two clocks have drifted, so skip ahead.
    private let capacity: Int
    private let ring: UnsafeMutablePointer<Float>
    private let lock = NSLock()
    private var head = 0, tail = 0, wantedGain: Float = 0
    private var written = 0, knownTail = 0                  // Capture thread only.
    private var position = 0, knownHead = 0, primed = false  // Output thread only.
    private var gain: Float = 0

    init(capacity: Int = 48_000) {
        self.capacity = capacity
        ring = UnsafeMutablePointer<Float>.allocate(capacity: capacity * 2)
        ring.initialize(repeating: 0, count: capacity * 2)
    }

    deinit { ring.deallocate() }

    func setGain(_ value: Float) {
        lock.lock()
        wantedGain = value
        lock.unlock()
    }

    func write(_ list: UnsafePointer<AudioBufferList>) {
        let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: list))
        guard let first = buffers.first, first.mData != nil else { return }
        let planar = buffers.count >= 2
        guard !planar || buffers[1].mData != nil else { return }
        let count = Int(first.mDataByteSize) / 4 / (planar ? 1 : 2)
        if lock.try() { knownTail = tail; lock.unlock() }
        guard count > 0, capacity - (written - knownTail) >= count else { return }
        for sample in 0..<count {
            let slot = ((written + sample) % capacity) * 2
            for channel in 0..<2 {
                let floats = buffers[planar ? channel : 0].mData!.assumingMemoryBound(to: Float.self)
                let value = floats[planar ? sample : sample * 2 + channel]
                ring[slot + channel] = value.isFinite ? value : 0
            }
        }
        written += count
        if lock.try() { head = written; lock.unlock() }
    }

    func read(_ left: UnsafeMutablePointer<Float>, _ right: UnsafeMutablePointer<Float>, _ count: Int) {
        var wanted = gain
        if lock.try() { knownHead = head; wanted = wantedGain; lock.unlock() }
        guard count > 0 else { return }
        let reserve = max(Self.target, count * 2)
        if knownHead - position > reserve + Self.slack { position = knownHead - reserve }
        if !primed { primed = knownHead - position >= reserve }
        let available = primed ? min(count, knownHead - position) : 0
        let step = (wanted - gain) / Float(count)
        for sample in 0..<count {
            gain += step   // Ramp over one callback so a moving slider does not click.
            let slot = ((position + sample) % capacity) * 2
            left[sample] = sample < available ? ring[slot] * gain : 0
            right[sample] = sample < available ? ring[slot + 1] * gain : 0
        }
        gain = wanted
        position += available
        if available < count { primed = false }
        if lock.try() { tail = position; lock.unlock() }
    }
}

// Plays the muted app's own sound here at a lower level. Core Audio's default output unit converts to
// whatever format the device uses and follows the default device, so no output format is special.
// A failure never stops the capture: the app stays silent here and Beamer is told why.
final class LocalPlayer {
    let buffer = LocalPlaybackBuffer()
    private let sampleRate: Double
    private let control = NSLock()
    private let open: (LocalPlayer) throws -> Void
    private var unit: AudioUnit?
    private var level: UInt8 = 0
    private var running = false, silent = false, stopped = false

    init(sampleRate: Double, open: @escaping (LocalPlayer) throws -> Void = { try $0.start() }) {
        self.sampleRate = sampleRate
        self.open = open
    }

    func setLevel(_ value: UInt8) {
        guard value <= 100 else { return }
        control.lock()
        guard !stopped else {
            control.unlock()
            return
        }
        level = value
        control.unlock()
        buffer.setGain(Float(value) / 100)
        ensurePlaying()
    }

    func ensurePlaying() {
        control.lock()
        defer { control.unlock() }
        guard !stopped, level > 0, !running else { return }
        do {
            try open(self)
            running = true
            if silent { report(["local_playback": "ok"]) }
            silent = false
        } catch {
            if !silent { report(["local_playback": "silent", "reason": error.localizedDescription]) }
            silent = true
        }
    }

    func start() throws {
        var search = AudioComponentDescription(componentType: kAudioUnitType_Output,
            componentSubType: kAudioUnitSubType_DefaultOutput, componentManufacturer: kAudioUnitManufacturer_Apple,
            componentFlags: 0, componentFlagsMask: 0)
        guard let component = AudioComponentFindNext(nil, &search) else { throw AudioFailure(message: "No default output unit") }
        var created: AudioUnit?
        try checked(AudioComponentInstanceNew(component, &created), "Local output unit")
        guard let output = created else { throw AudioFailure(message: "No local output unit") }
        do {
            var format = AudioStreamBasicDescription(mSampleRate: sampleRate, mFormatID: kAudioFormatLinearPCM,
                mFormatFlags: kAudioFormatFlagsNativeFloatPacked | kAudioFormatFlagIsNonInterleaved,
                mBytesPerPacket: 4, mFramesPerPacket: 1, mBytesPerFrame: 4, mChannelsPerFrame: 2,
                mBitsPerChannel: 32, mReserved: 0)
            try checked(AudioUnitSetProperty(output, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Input, 0,
                                             &format, UInt32(MemoryLayout.size(ofValue: format))), "Local output format")
            var callback = AURenderCallbackStruct(inputProc: { context, _, _, _, count, data in
                guard let data else { return noErr }
                let buffers = UnsafeMutableAudioBufferListPointer(data)
                guard buffers.count >= 2, let left = buffers[0].mData, let right = buffers[1].mData else { return noErr }
                Unmanaged<LocalPlaybackBuffer>.fromOpaque(context).takeUnretainedValue().read(
                    left.assumingMemoryBound(to: Float.self), right.assumingMemoryBound(to: Float.self), Int(count))
                return noErr
            }, inputProcRefCon: Unmanaged.passUnretained(buffer).toOpaque())
            try checked(AudioUnitSetProperty(output, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0,
                                             &callback, UInt32(MemoryLayout.size(ofValue: callback))), "Local output callback")
            try checked(AudioUnitInitialize(output), "Local output start")
            try checked(AudioOutputUnitStart(output), "Local output start")
        } catch {
            AudioComponentInstanceDispose(output)
            throw error
        }
        unit = output
    }

    func stop() {
        control.lock()
        defer { control.unlock() }
        stopped = true
        level = 0
        running = false
        if let unit {
            AudioOutputUnitStop(unit)
            AudioUnitUninitialize(unit)
            AudioComponentInstanceDispose(unit)
        }
        unit = nil
    }

    deinit {
        stop()
    }
}

struct TapOptions {
    var localLevel: UInt8?
    var expectedClock: String?
    var tapOnlyClock = false
    var muteLocal = true
    var extraExcludedPIDs: [pid_t] = []

    init(_ values: ArraySlice<String>, live: Bool, allApps: Bool) throws {
        var args = values.makeIterator()
        while let flag = args.next() {
            guard live, let value = args.next(), !value.isEmpty else {
                throw AudioFailure(message: "Missing live tap option value")
            }
            switch flag {
            case "--capture-clock":
                expectedClock = value
            #if BEAMER_AUDIO_SWITCH
            case "--clock-mode":
                guard value == "tap-only" || value == "output" else {
                    throw AudioFailure(message: "Unknown clock mode")
                }
                tapOnlyClock = value == "tap-only"
            case "--mute-behavior":
                guard value == "muted" || value == "unmuted" else {
                    throw AudioFailure(message: "Unknown mute behaviour")
                }
                muteLocal = value == "muted"
            case "--local-level":
                guard let level = UInt8(value), level < 100 else {
                    throw AudioFailure(message: "Unknown local level")
                }
                localLevel = level
            case "--exclude-pids":
                let parts = value.split(separator: ",", omittingEmptySubsequences: false)
                let parsed = parts.compactMap { Int32($0) }
                guard allApps, !parsed.isEmpty, parsed.count <= 64, parsed.count == parts.count,
                      parsed.allSatisfy({ $0 > 0 }) else { throw AudioFailure(message: "Invalid excluded PID set") }
                extraExcludedPIDs = parsed
            #endif
            default:
                throw AudioFailure(message: "Unknown tap option")
            }
        }
        if tapOnlyClock && expectedClock != nil { throw AudioFailure(message: "Conflicting tap clocks") }
        if localLevel != nil && !muteLocal { throw AudioFailure(message: "A local level needs a muted tap") }
    }
}

@available(macOS 14.2, *)
func tap(pids: [pid_t], seconds: Double?, awaitSender: Bool = false, excludingOwner: pid_t? = nil,
         expectedClock: String? = nil, tapOnlyClock: Bool = false, muteLocal: Bool = true,
         extraExcludedPIDs: [pid_t] = [], localLevel: UInt8? = nil) throws {
    // A duplex physical subdevice also exposes its microphone to the aggregate IO callback.
    // Tap-only aggregate clocking attaches no physical subdevice, avoiding physical input streams;
    // output-clocked capture refuses duplex devices before creating a tap.
    if tapOnlyClock {
        guard #available(macOS 14.4, *) else {
            throw AudioFailure(message: "Tap-only capture requires macOS 14.4")
        }
    }
    if seconds == nil && !tapOnlyClock {
        guard let output = defaultOutputDevice() else { throw AudioFailure(message: "No capture clock device") }
        if let expected = expectedClock, outputUID(output) != expected || isVirtualAudioDevice(output) {
            throw AudioFailure(message: "The physical capture clock changed")
        }
        var inputs = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams,
                                                mScope: kAudioObjectPropertyScopeInput, mElement: kAudioObjectPropertyElementMain)
        var size: UInt32 = 0
        try checked(AudioObjectGetPropertyDataSize(output, &inputs, 0, nil, &size), "Capture clock input check")
        guard size == 0 else { throw AudioFailure(message: "Capture clock device exposes physical inputs; microphone capture is refused") }
    }
    var processes: [AudioObjectID] = []
    for pid in pids {
        guard pid != getpid(), pid != getppid(), kill(pid, 0) == 0 else { throw AudioFailure(message: "Selected source process is unavailable") }
        let process = try translatePIDToProcessObject(pid)
        guard process != kAudioObjectUnknown else { throw AudioFailure(message: "Selected source has no Core Audio process object") }
        let bundle = property(process, kAudioProcessPropertyBundleID, kAudioObjectPropertyScopeGlobal, "" as CFString) as String? ?? ""
        guard !bundle.lowercased().hasPrefix("uk.co.kalkman.beamer") else { throw AudioFailure(message: "Beamer cannot capture its own audio output") }
        processes.append(process)
    }
    func currentExcludedProcesses(owner: pid_t) throws -> [AudioObjectID] {
        // A process can disappear between the size query and the list read.
        let objects: [AudioObjectID]
        do { objects = try beamerProcessObjects(owner: owner) }
        catch { objects = try beamerProcessObjects(owner: owner) }
        var excluded = Set(objects)
        for pid in extraExcludedPIDs where pid > 0 && kill(pid, 0) == 0 {
            if let process = try? translatePIDToProcessObject(pid), process != kAudioObjectUnknown {
                excluded.insert(process)
            }
        }
        return excluded.sorted()
    }
    if let owner = excludingOwner {
        guard owner == getppid(), kill(owner, 0) == 0 else {
            throw AudioFailure(message: "All apps must exclude the owning Beamer process")
        }
        processes = try currentExcludedProcesses(owner: owner)
    }
    let description = captureDescription(processes: processes, allApps: excludingOwner != nil, muteLocal: muteLocal)
    description.uuid = UUID()
    description.isPrivate = true
    var tapID = AudioObjectID(kAudioObjectUnknown)
    try checked(AudioHardwareCreateProcessTap(description, &tapID), "Process tap creation")
    defer { AudioHardwareDestroyProcessTap(tapID) }
    guard let format = property(tapID, kAudioTapPropertyFormat, kAudioObjectPropertyScopeGlobal, AudioStreamBasicDescription()) else {
        throw AudioFailure(message: "Cannot read tap format")
    }
    guard format.mFormatID == kAudioFormatLinearPCM, format.mChannelsPerFrame == 2,
          format.mBitsPerChannel == 32, format.mFormatFlags & kAudioFormatFlagIsFloat != 0 else {
        throw AudioFailure(message: "Tap format is not stereo float PCM: \(format.mChannelsPerFrame) ch")
    }
    var watchedOutput: AudioDeviceID? = nil
    let aggregate: [String: Any]
    if tapOnlyClock {
        aggregate = [
            kAudioAggregateDeviceNameKey: "Beamer tap-only audio",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                               kAudioSubTapUIDKey: description.uuid.uuidString]],
        ]
    } else {
        guard let output = defaultOutputDevice(),
              let outputUID = property(output, kAudioDevicePropertyDeviceUID, kAudioObjectPropertyScopeGlobal, "" as CFString) else {
            throw AudioFailure(message: "No default output device")
        }
        if let expected = expectedClock, (outputUID as String) != expected || isVirtualAudioDevice(output) {
            throw AudioFailure(message: "The physical capture clock changed")
        }
        if seconds == nil {
            var inputs = AudioObjectPropertyAddress(mSelector: kAudioDevicePropertyStreams,
                                                    mScope: kAudioObjectPropertyScopeInput, mElement: kAudioObjectPropertyElementMain)
            var size: UInt32 = 0
            try checked(AudioObjectGetPropertyDataSize(output, &inputs, 0, nil, &size), "Capture clock input recheck")
            guard size == 0 else { throw AudioFailure(message: "Capture clock device exposes physical inputs; microphone capture is refused") }
        }
        watchedOutput = output
        aggregate = [
            kAudioAggregateDeviceNameKey: "Beamer selected process audio",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceMainSubDeviceKey: outputUID as String,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID as String]],
            kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                               kAudioSubTapUIDKey: description.uuid.uuidString]],
        ]
    }
    var device = AudioObjectID(kAudioObjectUnknown)
    try checked(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &device), "Aggregate device creation")
    defer { AudioHardwareDestroyAggregateDevice(device) }
    // The tap format claimed 48 kHz on a 44.1 kHz built-in output while frames arrived at the device rate,
    // so the aggregate's own clock is the input rate when available.
    let nominalRate = property(device, kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, Float64(0)) ?? 0
    let deviceRate = nominalRate >= 8000 ? nominalRate : format.mSampleRate
    guard deviceRate >= 8000 else { throw AudioFailure(message: "Cannot read tap device rate") }
    let state = Tap(inRate: deviceRate, live: seconds == nil)
    var unwatch: (() -> Void)?
    if seconds == nil, let output = watchedOutput {
        unwatch = try watchDevice(output) { state.stop($0) }
    }
    defer { unwatch?() }
    let writer = Thread { state.writer() }
    let player = localLevel.map { _ in LocalPlayer(sampleRate: deviceRate) }
    defer { player?.stop() }
    var procID: AudioDeviceIOProcID?
    try checked(AudioDeviceCreateIOProcIDWithBlock(&procID, device, nil) { _, input, inputTime, _, _ in
        state.consume(input, inputTime)
        player?.buffer.write(input)
    }, "IO proc creation")
    defer { if let procID { AudioDeviceDestroyIOProcID(device, procID) } }
    if seconds == nil && awaitSender {
        FileHandle.standardOutput.write(Data("ready\n".utf8))
        guard FileHandle.standardInput.readData(ofLength: 1) == Data([83]) else { return }
    }
    try checked(AudioDeviceStart(device, procID), "Tap start")
    var running = true
    defer { if running { AudioDeviceStop(device, procID) } }
    // Only the writer emits PCM, so readiness cannot race the first binary frame.
    if seconds == nil && !awaitSender { FileHandle.standardOutput.write(Data("ready\n".utf8)) }
    if seconds == nil {
        signal(SIGPIPE, SIG_IGN)
        _ = fcntl(STDOUT_FILENO, F_SETFL, fcntl(STDOUT_FILENO, F_GETFL) | O_NONBLOCK)
        if let player, let localLevel { player.setLevel(localLevel) }
        Thread {
            while let level = FileHandle.standardInput.readData(ofLength: 1).first, let player {
                player.setLevel(level)
            }
            state.stop()
        }.start()
    }
    writer.start()
    var lastExcluded = processes
    var pollTick = 0
    if let seconds {
        Thread.sleep(forTimeInterval: seconds)
    } else {
        while !state.stopped {
            autoreleasepool {
            Thread.sleep(forTimeInterval: 0.01)
            pollTick += 1
            if pollTick % 200 == 0 { player?.ensurePlaying() }
            if pids.contains(where: { kill($0, 0) != 0 }) { state.stop("Selected source process exited") }
            if let owner = excludingOwner {
                if owner != getppid() || kill(owner, 0) != 0 { state.stop("Beamer process exited"); return }
                if tapOnlyClock && pollTick % 10 == 0 {
                    guard let refreshed = try? currentExcludedProcesses(owner: owner) else {
                        state.stop("Cannot verify Beamer playback exclusions")
                        return
                    }
                    if refreshed == lastExcluded { return }
                    description.processes = refreshed
                    var descRef: Unmanaged<CATapDescription>? = Unmanaged.passUnretained(description)
                    var descAddress = AudioObjectPropertyAddress(
                        mSelector: kAudioTapPropertyDescription,
                        mScope: kAudioObjectPropertyScopeGlobal,
                        mElement: kAudioObjectPropertyElementMain)
                    let status = AudioObjectSetPropertyData(
                        tapID, &descAddress, 0, nil,
                        UInt32(MemoryLayout<Unmanaged<CATapDescription>?>.size), &descRef)
                    if status == noErr {
                        lastExcluded = refreshed
                    } else {
                        state.stop("Cannot update Beamer playback exclusions")
                    }
                }
            }
            }
        }
    }
    AudioDeviceStop(device, procID)
    running = false
    state.stop()
    let joinDeadline = DispatchTime.now().uptimeNanoseconds + 250_000_000
    while !writer.isFinished && DispatchTime.now().uptimeNanoseconds < joinDeadline { Thread.sleep(forTimeInterval: 0.002) }
    if !writer.isFinished { throw AudioFailure(message: "Capture writer cleanup timed out") }
    if let error = state.failure { throw AudioFailure(message: error) }
    report(["tapped_frames": state.emitted, "dropped_callbacks": state.dropped, "gaps": state.gaps, "callbacks": state.callbacks,
            "peak": Int(state.peak), "tap_format_rate": format.mSampleRate, "device_rate": deviceRate,
            "planar": format.mFormatFlags & kAudioFormatFlagIsNonInterleaved != 0])
}

@_silgen_name("proc_pidpath")
private func processPath(_ pid: Int32, _ buffer: UnsafeMutableRawPointer, _ size: UInt32) -> Int32

func executablePath(_ pid: pid_t) -> String {
    var path = [CChar](repeating: 0, count: 4096)
    guard processPath(pid, &path, UInt32(path.count)) > 0 else { return "" }
    return String(cString: path)
}

func isBeamerAudioProcess(pid: pid_t, bundle: String, path: String, owner: pid_t, helper: String) -> Bool {
    pid == owner || pid == getpid() || bundle.lowercased().hasPrefix("uk.co.kalkman.beamer")
        || (!helper.isEmpty && path == helper)
}

@available(macOS 14.2, *)
func beamerProcessObjects(owner: pid_t) throws -> [AudioObjectID] {
    var address = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList,
        mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    try checked(AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size), "Exclusion list size")
    guard size <= 65_536 else { throw AudioFailure(message: "Too many audio processes") }
    var objects = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    try checked(AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &address, 0, nil, &size, &objects), "Exclusion list")
    let helper = executablePath(getpid())
    guard !helper.isEmpty else { throw AudioFailure(message: "Cannot identify Beamer audio helper") }
    return objects.filter { object in
        guard let pid = property(object, kAudioProcessPropertyPID, kAudioObjectPropertyScopeGlobal, pid_t(0)) else { return false }
        let bundle = property(object, kAudioProcessPropertyBundleID, kAudioObjectPropertyScopeGlobal, "" as CFString) as String? ?? ""
        return isBeamerAudioProcess(pid: pid, bundle: bundle, path: executablePath(pid), owner: owner, helper: helper)
    }.sorted()
}

@available(macOS 14.2, *)
func captureDescription(processes: [AudioObjectID], allApps: Bool, muteLocal: Bool = true) -> CATapDescription {
    let description = allApps ? CATapDescription(stereoGlobalTapButExcludeProcesses: processes)
                              : CATapDescription(stereoMixdownOfProcesses: processes)
    description.muteBehavior = muteLocal ? .muted : .unmuted
    return description
}

// Core Audio exposes no public permission query for process taps. Keep the
// optional framework loaded for the lifetime of this short-lived helper.
let audioTCC = dlopen("/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC", RTLD_LAZY)
let audioCaptureService = "kTCCServiceAudioCapture" as CFString

func systemAudioPermission() -> String {
    guard let audioTCC, let symbol = dlsym(audioTCC, "TCCAccessPreflight") else { return "unavailable" }
    typealias Preflight = @convention(c) (CFString, CFDictionary?) -> Int
    switch unsafeBitCast(symbol, to: Preflight.self)(audioCaptureService, nil) {
    case 0: return "ready"
    case 1: return "denied"
    case 2: return "not_determined"
    default: return "unavailable"
    }
}

func requestSystemAudioPermission() async throws {
    let status = systemAudioPermission()
    if status != "ready" {
        guard status == "not_determined", let audioTCC,
              let symbol = dlsym(audioTCC, "TCCAccessRequest") else {
            throw AudioFailure(message: "System audio permission cannot be requested")
        }
        typealias Request = @convention(c) (CFString, CFDictionary?, @escaping (Bool) -> Void) -> Void
        let request = unsafeBitCast(symbol, to: Request.self)
        let granted = await withCheckedContinuation { continuation in
            request(audioCaptureService, nil) { granted in continuation.resume(returning: granted) }
        }
        guard granted else { throw AudioFailure(message: "System audio permission was denied") }
    }
    FileHandle.standardOutput.write(Data("ready\n".utf8))
}

func microphonePermission() -> String {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return "ready"
    case .notDetermined: return "not_determined"
    case .denied, .restricted: return "denied"
    @unknown default: return "unavailable"
    }
}

func helperMissingMicEntitlement() -> Bool {
    var code: SecStaticCode?
    var information: CFDictionary?
    let executable = URL(fileURLWithPath: CommandLine.arguments[0]) as CFURL
    guard SecStaticCodeCreateWithPath(executable, [], &code) == errSecSuccess, let code,
          SecCodeCopySigningInformation(code, SecCSFlags(rawValue: kSecCSSigningInformation),
                                       &information) == errSecSuccess,
          let info = information as? [String: Any],
          info[kSecCodeInfoRuntimeVersion as String] != nil else { return false }
    let entitlements = info[kSecCodeInfoEntitlementsDict as String] as? [String: Any]
    return entitlements?["com.apple.security.device.audio-input"] as? Bool != true
}

func requestMicPermission() async throws {
    guard !helperMissingMicEntitlement() else {
        throw AudioFailure(message: "The audio helper lacks microphone access entitlement")
    }
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized:
        break
    case .notDetermined:
        let granted = await AVCaptureDevice.requestAccess(for: .audio)
        guard granted else { throw AudioFailure(message: "Microphone permission was denied") }
    case .denied, .restricted:
        throw AudioFailure(message: "Microphone permission was denied")
    @unknown default:
        throw AudioFailure(message: "Microphone permission status is unsupported")
    }
    guard defaultInputDevice() != nil else {
        throw AudioFailure(message: "No microphone input device is available")
    }
    FileHandle.standardOutput.write(Data("ready\n".utf8))
}

func captureMic(expected: String? = nil, selected: Bool = false) throws {
    guard AVCaptureDevice.authorizationStatus(for: .audio) == .authorized else {
        throw AudioFailure(message: "Microphone permission is not granted")
    }
    let candidate = selected ? inputDevices().first(where: { outputUID($0) == expected }) : defaultInputDevice()
    guard let inputDevice = candidate else {
        throw AudioFailure(message: "No microphone input device is available")
    }
    if let expected = expected, outputUID(inputDevice) != expected || isVirtualAudioDevice(inputDevice) {
        throw AudioFailure(message: "The physical microphone changed")
    }
    let engine = AVAudioEngine()
    let inputNode = engine.inputNode
    if selected {
        guard let unit = inputNode.audioUnit else { throw AudioFailure(message: "No microphone audio unit") }
        var device = inputDevice
        try checked(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global,
                                        0, &device, UInt32(MemoryLayout<AudioDeviceID>.size)), "Select microphone")
    }
    let watchDefault = expected != nil && !selected
    let inFormat = inputNode.outputFormat(forBus: 0)
    guard inFormat.sampleRate > 0, inFormat.channelCount > 0 else {
        throw AudioFailure(message: "Microphone input format is unavailable")
    }
    guard let outFormat = AVAudioFormat(standardFormatWithSampleRate: rate, channels: 2),
          let converter = AVAudioConverter(from: inFormat, to: outFormat) else {
        throw AudioFailure(message: "Cannot build microphone resampler")
    }
    let stateLock = NSLock()
    var stopped = false
    var failure: String?
    var pending = Data()
    var pendingTime: UInt64 = 0
    let done = DispatchSemaphore(value: 0)
    func stopMic(_ reason: String? = nil) {
        stateLock.lock()
        let wasStopped = stopped
        stopped = true
        if failure == nil { failure = reason }
        stateLock.unlock()
        if !wasStopped { done.signal() }
    }
    func writeAll(_ data: Data) -> Bool {
        data.withUnsafeBytes { bytes in
            var offset = 0
            while offset < data.count {
                stateLock.lock()
                let isStopped = stopped
                stateLock.unlock()
                if isStopped { return false }
                let written = Darwin.write(STDOUT_FILENO, bytes.baseAddress!.advanced(by: offset), data.count - offset)
                if written > 0 { offset += written; continue }
                if written < 0 && (errno == EAGAIN || errno == EINTR) {
                    Thread.sleep(forTimeInterval: 0.002)
                    continue
                }
                stopMic("Microphone output pipe closed")
                return false
            }
            return true
        }
    }
    let unwatchMic = try watchMicrophone(inputDevice, watchDefault: watchDefault) { stopMic($0) }
    defer { unwatchMic() }
    let configObserver = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { _ in
        stopMic("Microphone configuration changed; capture stopped")
    }
    defer { NotificationCenter.default.removeObserver(configObserver) }
    inputNode.installTap(onBus: 0, bufferSize: 480, format: inFormat) { buffer, _ in
        autoreleasepool {
        stateLock.lock()
        let isStopped = stopped
        stateLock.unlock()
        if isStopped || buffer.frameLength == 0 { return }
        let room = AVAudioFrameCount(Double(buffer.frameLength) * rate / inFormat.sampleRate) + 64
        guard let output = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: room),
              let converted = output.floatChannelData else {
            stopMic("Cannot allocate microphone output buffer")
            return
        }
        var provided = false
        var convertError: NSError?
        converter.convert(to: output, error: &convertError) { _, status in
            if provided { status.pointee = .noDataNow; return nil }
            provided = true
            status.pointee = .haveData
            return buffer
        }
        if let convertError {
            stopMic("Microphone resampling failed: \(convertError.localizedDescription)")
            return
        }
        let now = DispatchTime.now().uptimeNanoseconds
        if pending.isEmpty { pendingTime = now }
        for sample in 0..<Int(output.frameLength) {
            for channel in 0..<2 {
                let value = converted[channel][sample]
                let clamped = value.isFinite ? max(-32768, min(32767, value * 32768)) : 0
                appendLE(Int16(clamped), to: &pending)
            }
            if pending.count == frameBytes {
                var record = Data()
                appendLE(pendingTime, to: &record)
                record.append(pending)
                if !writeAll(record) { return }
                pending.removeAll(keepingCapacity: true)
                pendingTime += 10_000_000
            }
        }
        }
    }
    defer { inputNode.removeTap(onBus: 0) }
    try engine.start()
    defer { engine.stop() }
    if watchDefault && defaultInputDevice() != inputDevice {
        throw AudioFailure(message: "Default microphone changed during startup")
    }
    signal(SIGPIPE, SIG_IGN)
    FileHandle.standardOutput.write(Data("ready\n".utf8))
    _ = fcntl(STDOUT_FILENO, F_SETFL, fcntl(STDOUT_FILENO, F_GETFL) | O_NONBLOCK)
    Thread {
        _ = FileHandle.standardInput.readData(ofLength: 1)
        stopMic()
    }.start()
    done.wait()
    if let reason = failure {
        throw AudioFailure(message: reason)
    }
}

#if !BEAMER_AUDIO_QUEUE_TEST
@main
struct Main {
    static func main() async {
        let args = CommandLine.arguments
        guard args.count >= 2 else { fail("Use preflight, capture PID SECONDS, playback, or tone SECONDS") }
        do {
            switch args[1] {
            case "audio-switch-enabled":
                #if BEAMER_AUDIO_SWITCH
                print("1")
                #else
                print("0")
                #endif
            case "send-pcm": try runPCMSender(args)
            case "preflight":
                let allowed = CGPreflightScreenCaptureAccess()
                print("{\"screen_capture_allowed\":\(allowed)}")
                if !allowed { exit(3) }
            case "playback": try play()
            case "playback-timed": try play(timed: true)
            case "outputs":
                try writeDeviceJSON(outputRows())
            case "inputs":
                try writeDeviceJSON(inputRows())
            case "mic-preflight":
                print(helperMissingMicEntitlement() ? "mic_entitlement" : microphonePermission())
            case "system-audio-preflight":
                print(systemAudioPermission())
            case "system-audio-permission":
                try await requestSystemAudioPermission()
            case "mic-permission":
                try await requestMicPermission()
            case "mic-live":
                let selected = args.count == 4 && args[3] == "--selected"
                guard args.count <= 3 || selected else { fail("Expected microphone UID") }
                try captureMic(expected: args.count >= 3 ? args[2] : nil, selected: selected)
            case "mute-built-in-speakers":
                if let device = defaultOutputDevice(),
                   property(device, kAudioDevicePropertyTransportType, kAudioObjectPropertyScopeGlobal, UInt32(0))
                       == kAudioDeviceTransportTypeBuiltIn,
                   let uid = outputUID(device), setSpeakerMute(device, muted: true) {
                    print(uid)
                }
            case "restore-speaker-mute":
                guard args.count == 3 else { fail("Output UID required") }
                if let device = outputDevices().first(where: { outputUID($0) == args[2] }) {
                    _ = setSpeakerMute(device, muted: false)
                }
            case "outputs-watch":
                try OutputDeviceWatch().run()
            case "sources":
                try writeDeviceJSON(sourceProcesses())
            case "sources-watch":
                try await serveSourceLists(sourceProcesses)
            case "output-reference":
                guard args.count == 3, !args[2].isEmpty else { fail("Output UID required") }
                let data = try JSONSerialization.data(withJSONObject: outputDeviceReference(uid: args[2]), options: [.sortedKeys])
                FileHandle.standardOutput.write(data + Data([10]))
            case "playback-device":
                guard args.count == 3, !args[2].isEmpty, args[2].utf8.count <= 512 else { fail("Output UID required") }
                try play(timed: true, output: args[2])
            case "tap-all-live", "tap-all-permission":
                let live = args[1] == "tap-all-live"
                let awaitSender = live && args.last == "await-sender"
                let end = args.count - (awaitSender ? 1 : 0)
                guard end >= 3, let owner = Int32(args[2]), owner > 0, owner == getppid() else { fail("Beamer owner PID required") }
                let options = try TapOptions(args[3..<end], live: live, allApps: true)
                if live && systemAudioPermission() != "ready" {
                    throw AudioFailure(message: "System audio permission is not granted")
                }
                if #available(macOS 14.2, *) {
                    try tap(pids: [], seconds: nil, awaitSender: awaitSender, excludingOwner: owner,
                            expectedClock: options.expectedClock, tapOnlyClock: options.tapOnlyClock, muteLocal: options.muteLocal,
                            extraExcludedPIDs: options.extraExcludedPIDs)
                } else {
                    throw AudioFailure(message: "System audio capture requires macOS 14.2")
                }
            #if BEAMER_AUDIO_SWITCH
            case "mixer-policy-test":
                // Exercise the production parser and tap descriptions without opening a tap.
                if #available(macOS 14.2, *) {
                    let monitor = try TapOptions(["--clock-mode", "tap-only", "--mute-behavior", "unmuted",
                                                  "--exclude-pids", "42,43"], live: true, allApps: true)
                    let remote = try TapOptions(["--clock-mode", "tap-only", "--mute-behavior", "muted"],
                                                live: true, allApps: false)
                    let global = captureDescription(processes: monitor.extraExcludedPIDs.map { UInt32($0) },
                                                    allApps: true, muteLocal: monitor.muteLocal)
                    let single = captureDescription(processes: [44], allApps: false, muteLocal: remote.muteLocal)
                    guard monitor.tapOnlyClock, remote.tapOnlyClock, global.isExclusive, !single.isExclusive,
                          global.processes == [42, 43], single.processes == [44],
                          global.muteBehavior == .unmuted, single.muteBehavior == .muted,
                          (try? TapOptions(["--exclude-pids", "42,x"], live: true, allApps: true)) == nil,
                          try TapOptions(["--mute-behavior", "muted", "--local-level", "40"], live: true,
                                         allApps: false).localLevel == 40,
                          (try? TapOptions(["--mute-behavior", "unmuted", "--local-level", "40"], live: true,
                                           allApps: false)) == nil,
                          (try? TapOptions(["--local-level", "100"], live: true, allApps: false)) == nil,
                          (try? TapOptions(["--exclude-pids", "42"], live: true, allApps: false)) == nil
                    else { throw AudioFailure(message: "Mixer tap options failed") }
                    print("mixer tap options pass")
                }
            #endif
            case "tap-policy-test":
                if #available(macOS 14.2, *) {
                    let global = captureDescription(processes: [42, 43], allApps: true)
                    let single = captureDescription(processes: [44], allApps: false)
                    guard global.isExclusive, !single.isExclusive, global.processes == [42, 43], single.processes == [44],
                          isBeamerAudioProcess(pid: 42, bundle: "", path: "", owner: 42, helper: "/helper"),
                          isBeamerAudioProcess(pid: 43, bundle: "", path: "/helper", owner: 42, helper: "/helper"),
                          isBeamerAudioProcess(pid: 44, bundle: "uk.co.kalkman.beamer", path: "", owner: 42, helper: "/helper"),
                          !isBeamerAudioProcess(pid: 45, bundle: "com.example.Player", path: "/player", owner: 42, helper: "/helper")
                    else { throw AudioFailure(message: "Tap exclusion policy failed") }
                    print("global exclusions, selected-app inclusion and Beamer/helper exclusion pass")
                }
            case "tap-live", "tap-permission":
                let live = args[1] == "tap-live"
                let awaitSender = live && args.last == "await-sender"
                let end = args.count - (awaitSender ? 1 : 0)
                guard end >= 3 else { fail("Selected source PID set required") }
                let options = try TapOptions(args[3..<end], live: live, allApps: false)
                if (live || options.expectedClock != nil || options.tapOnlyClock) && systemAudioPermission() != "ready" {
                    throw AudioFailure(message: "System audio permission is not granted")
                }
                let values = args[2].split(separator: ",", omittingEmptySubsequences: false)
                let pids = values.compactMap { Int32($0) }
                guard !pids.isEmpty, pids.count <= 32, pids.count == values.count,
                      Set(pids).count == pids.count, pids.allSatisfy({ $0 > 0 }) else { fail("Invalid source PID set") }
                if #available(macOS 14.2, *) {
                    try tap(pids: pids, seconds: nil, awaitSender: awaitSender, expectedClock: options.expectedClock,
                            tapOnlyClock: options.tapOnlyClock, muteLocal: options.muteLocal,
                            localLevel: options.localLevel)
                } else {
                    throw AudioFailure(message: "Process audio capture requires macOS 14.2")
                }
            case "synthetic-pcm", "synthetic-silence":
                guard args.count == 3 || (args.count == 4 && args[3] == "await-sender"),
                      let seconds = Int(args[2]), seconds > 0, seconds <= 1810 else {
                    fail("Synthetic PCM duration must be 1–1810 seconds")
                }
                _ = audioThreadScheduling()
                FileHandle.standardOutput.write(Data("ready\n".utf8))
                if args.count == 4 {
                    guard FileHandle.standardInput.readData(ofLength: 1) == Data([83]) else { return }
                }
                let began = DispatchTime.now().uptimeNanoseconds
                for index in 0..<(seconds * 100) {
                    if args.count == 4 {
                        var control = pollfd(fd: STDIN_FILENO, events: Int16(POLLIN), revents: 0)
                        if poll(&control, 1, 0) > 0 { return }
                    }
                    let due = began + UInt64(index) * 10_000_000
                    let now = DispatchTime.now().uptimeNanoseconds
                    if due > now { Thread.sleep(forTimeInterval: Double(due - now) / 1e9) }
                    var stamp = DispatchTime.now().uptimeNanoseconds.littleEndian
                    var record = withUnsafeBytes(of: &stamp) { Data($0) }
                    for sample in 0..<480 {
                        var value = (args[1] == "synthetic-silence" ? Int16(0) :
                            Int16(2000 * sin(Double(index * 480 + sample) * 2 * .pi * 997 / 48000))).littleEndian
                        withUnsafeBytes(of: &value) { bytes in
                            record.append(contentsOf: bytes)
                            record.append(contentsOf: bytes)
                        }
                    }
                    FileHandle.standardOutput.write(record)
                }
            case "tone":
                guard args.count == 3, let seconds = Double(args[2]), seconds > 0, seconds <= 60 else {
                    fail("Tone duration must be 0–60 seconds")
                }
                _ = NSApplication.shared.setActivationPolicy(.prohibited)
                NSApplication.shared.finishLaunching()
                try play(toneSeconds: seconds)
            case "tap":
                guard args.count == 4, let pid = Int32(args[2]), pid > 0,
                      let seconds = Double(args[3]), seconds > 0, seconds <= 60 else {
                    fail("Tap requires a synthetic source PID and 0–60 seconds")
                }
                if #available(macOS 14.2, *) {
                    try tap(pids: [pid], seconds: seconds)
                } else {
                    throw AudioFailure(message: "Process audio capture requires macOS 14.2")
                }
            case "capture":
                guard args.count == 4, let pid = Int32(args[2]), pid > 0,
                      let seconds = Double(args[3]), seconds > 0, seconds <= 60 else {
                    fail("Capture requires a synthetic source PID and 0–60 seconds")
                }
                guard CGPreflightScreenCaptureAccess() else { fail("Screen capture permission absent; no prompt requested") }
                let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
                guard let display = content.displays.first,
                      let source = content.applications.first(where: { $0.processID == pid }) else {
                    fail("Synthetic source is not shareable")
                }
                let config = SCStreamConfiguration()
                config.width = 2
                config.height = 2
                config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
                config.capturesAudio = true
                config.excludesCurrentProcessAudio = true
                config.sampleRate = 48000
                config.channelCount = 2
                let filter = SCContentFilter(display: display, including: [source], exceptingWindows: [])
                let capture = Capture()
                let stream = SCStream(filter: filter, configuration: config, delegate: capture)
                try stream.addStreamOutput(capture, type: .audio, sampleHandlerQueue: DispatchQueue(label: "aud1.capture"))
                try await stream.startCapture()
                try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
                try await stream.stopCapture()
                report(["captured_buffers": capture.emitted])
            default: fail("Unknown command")
            }
        } catch { fail(error.localizedDescription) }
    }
}
#endif
