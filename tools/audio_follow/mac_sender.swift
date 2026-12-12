import Foundation
import Darwin
import CryptoKit

@_silgen_name("beamer_opus_open")
func senderOpusOpen(_ path: UnsafePointer<CChar>) -> OpaquePointer?
@_silgen_name("beamer_opus_encode")
func senderOpusEncode(_ codec: OpaquePointer, _ pcm: UnsafePointer<Int16>,
                      _ output: UnsafeMutablePointer<UInt8>, _ capacity: Int32) -> Int32
@_silgen_name("beamer_opus_close")
func senderOpusClose(_ codec: OpaquePointer)

// The parent reads this description from the helper's stderr report, so a field failure names
// the step and errno instead of only a generic sender-failed message; EHOSTUNREACH was invisible.
struct SenderFailure: LocalizedError {
    let step: String
    let code: Int32

    init(_ step: String, errno code: Int32 = 0) {
        self.step = step
        self.code = code
    }

    var errorDescription: String? {
        code == 0 ? step : "\(step): \(String(cString: strerror(code))) (errno \(code))"
    }
}

func audioThreadScheduling() -> (qos: Int32, realtime: Int32) {
    let qos = pthread_set_qos_class_self_np(QOS_CLASS_USER_INTERACTIVE, 0)
    var base = mach_timebase_info_data_t()
    mach_timebase_info(&base)
    let ticks = { (ns: UInt64) in UInt32(ns * UInt64(base.denom) / UInt64(base.numer)) }
    var policy = thread_time_constraint_policy_data_t(period: ticks(10_000_000),
        computation: ticks(2_000_000), constraint: ticks(5_000_000), preemptible: 1)
    let thread = mach_thread_self()
    defer { mach_port_deallocate(mach_task_self_, thread) }
    let count = MemoryLayout<thread_time_constraint_policy_data_t>.size / MemoryLayout<integer_t>.size
    let result = withUnsafeMutablePointer(to: &policy) {
        $0.withMemoryRebound(to: integer_t.self, capacity: count) {
            thread_policy_set(thread, thread_policy_flavor_t(THREAD_TIME_CONSTRAINT_POLICY), $0,
                mach_msg_type_number_t(count))
        }
    }
    return (qos, result)
}

private func senderBE<T: FixedWidthInteger>(_ value: T, _ data: inout Data) {
    var big = value.bigEndian
    withUnsafeBytes(of: &big) { data.append(contentsOf: $0) }
}

private func senderU64(_ bytes: [UInt8], _ offset: Int) -> UInt64 {
    bytes[offset..<(offset + 8)].reduce(UInt64(0)) { ($0 << 8) | UInt64($1) }
}

private struct SenderEpoch {
    let key: SymmetricKey
    let identities: Data
    let expires: UInt64

    init(_ bytes: [UInt8]) throws {
        guard bytes.count == 88 else { throw SenderFailure("epoch record size") }
        key = SymmetricKey(data: bytes[0..<32])
        identities = Data(bytes[32..<80])
        expires = senderU64(bytes, 80)
        let now = DispatchTime.now().uptimeNanoseconds
        guard expires > now, expires - now <= 60_000_000_000 else { throw SenderFailure("epoch expiry out of range") }
    }
}

// Capture and UDP descriptors are inherited from the authenticated Python owner.
// No capture API, address discovery, key file, observer lock or Python callback is used here.
func runPCMSender(_ args: [String]) throws {
    guard args.count == 7, let input = Int32(args[2]), input > 2,
          let socket = Int32(args[3]), socket > 2, input != socket,
          let port = UInt16(args[5]), port > 0 else { throw SenderFailure("arguments") }
    guard let codec = args[6].withCString({ senderOpusOpen($0) }) else { throw SenderFailure("opus open") }
    defer { senderOpusClose(codec) }
    var address = sockaddr_in()
    address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    address.sin_family = sa_family_t(AF_INET)
    address.sin_port = port.bigEndian
    guard inet_pton(AF_INET, args[4], &address.sin_addr) == 1 else { throw SenderFailure("destination address") }
    guard fcntl(input, F_GETFL) & O_NONBLOCK != 0,
          fcntl(socket, F_GETFL) & O_NONBLOCK != 0 else { throw SenderFailure("inherited descriptor blocking") }
    signal(SIGPIPE, SIG_IGN)
    for fd in [STDIN_FILENO, STDOUT_FILENO] {
        guard fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK) == 0 else { throw SenderFailure("stdio non-blocking", errno: errno) }
    }
    var configuration = [UInt8](repeating: 0, count: 88), configCount = 0
    var record = [UInt8](repeating: 0, count: 1928), recordCount = 0
    var pcm = [Int16](repeating: 0, count: 960)
    var payload = [UInt8](repeating: 0, count: 1108)
    var epoch: SenderEpoch?
    var sent: UInt64 = 0, dropped: UInt64 = 0, maxLatency: UInt64 = 0
    var maxSendGap: UInt64 = 0, lastCapture: UInt64 = 0, lastSend: UInt64 = 0
    var late: UInt64 = 0, firstSend: UInt64 = 0
    var credit = 64.0, creditAt = DispatchTime.now().uptimeNanoseconds
    let scheduling = audioThreadScheduling()
    func publish() {
        var data = Data("ASN1".utf8)
        senderBE(scheduling.qos, &data)
        senderBE(scheduling.realtime, &data)
        for value in [sent, dropped, maxLatency, maxSendGap, lastCapture, lastSend, late, firstSend] {
            senderBE(value, &data)
        }
        // A bounded non-blocking numeric snapshot. Formatting and collection belong to the parent.
        _ = data.withUnsafeBytes { Darwin.write(STDOUT_FILENO, $0.baseAddress, $0.count) }
    }
    defer { publish() }
    var lastProgress = DispatchTime.now().uptimeNanoseconds
    var descriptors = [pollfd(fd: STDIN_FILENO, events: Int16(POLLIN), revents: 0),
                       pollfd(fd: input, events: Int16(POLLIN), revents: 0)]
    while true {
        let polled = poll(&descriptors, 2, 50)
        if polled < 0 {
            if errno == EINTR { continue }
            throw SenderFailure("poll", errno: errno)
        }
        // Control always precedes media, including EOF/revocation when both are ready.
        if descriptors[0].revents != 0 {
            let count = configuration.withUnsafeMutableBytes {
                Darwin.read(STDIN_FILENO, $0.baseAddress!.advanced(by: configCount), 88 - configCount)
            }
            if count == 0 { return }
            if count < 0 {
                if errno != EAGAIN && errno != EINTR { throw SenderFailure("control read", errno: errno) }
            } else {
                configCount += count
                if configCount == 88 {
                    epoch = try SenderEpoch(configuration)
                    _ = configuration.withUnsafeMutableBytes { $0.initializeMemory(as: UInt8.self, repeating: 0) }
                    configCount = 0
                    publish()
                }
                // Drain queued renewals before sending any packet under an obsolete epoch.
                continue
            }
        }
        let now = DispatchTime.now().uptimeNanoseconds
        if let current = epoch, now >= current.expires { throw SenderFailure("epoch expired") }
        if now - lastProgress > (sent == 0 ? 5_000_000_000 : 250_000_000) {
            throw SenderFailure(sent == 0 ? "no first frame in 5 s" : "frame stall over 250 ms")
        }
        guard let current = epoch else { continue }
        if descriptors[1].revents & Int16(POLLIN | POLLHUP) == 0 { continue }
        let count = record.withUnsafeMutableBytes {
            Darwin.read(input, $0.baseAddress!.advanced(by: recordCount), 1928 - recordCount)
        }
        if count == 0 {
            throw SenderFailure("capture ended")
        }
        if count < 0 {
            if errno == EAGAIN || errno == EINTR { continue }
            throw SenderFailure("capture read", errno: errno)
        }
        recordCount += count
        if recordCount != 1928 { continue }
        recordCount = 0
        let captured = (0..<8).reduce(UInt64(0)) { $0 | (UInt64(record[$1]) << ($1 * 8)) }
        guard captured > 0, captured <= now + 100_000_000, sent <= UInt64.max / 480 else { throw SenderFailure("capture timestamp") }
        for index in 0..<960 {
            pcm[index] = Int16(bitPattern: UInt16(record[8 + index * 2]) | (UInt16(record[9 + index * 2]) << 8))
        }
        let length = pcm.withUnsafeBufferPointer { samples in
            payload.withUnsafeMutableBufferPointer { output in
                senderOpusEncode(codec, samples.baseAddress!, output.baseAddress!, 1108)
            }
        }
        guard length > 0 && length <= 1108 else { throw SenderFailure("opus encode returned \(length)") }
        var header = Data("AUD2".utf8)
        header.append(current.identities)
        senderBE(sent, &header)
        senderBE(sent * 480, &header)
        senderBE(captured, &header)
        var nonce = Data(repeating: 0, count: 4)
        senderBE(sent, &nonce)
        let sealed = try ChaChaPoly.seal(Data(payload[0..<Int(length)]), using: current.key,
                                        nonce: ChaChaPoly.Nonce(data: nonce), authenticating: header)
        var packet = header
        packet.append(sealed.ciphertext)
        packet.append(sealed.tag)
        let before = DispatchTime.now().uptimeNanoseconds
        guard before < current.expires else { throw SenderFailure("epoch expired before send") }
        credit = min(64, credit + Double(before - creditAt) / 1e9 * 200)
        creditAt = before
        if credit < 1 {
            dropped += 1
        } else {
            credit -= 1
            let size = packet.withUnsafeBytes { bytes in
                withUnsafePointer(to: &address) {
                    $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                        sendto(socket, bytes.baseAddress, bytes.count, 0, $0,
                               socklen_t(MemoryLayout<sockaddr_in>.size))
                    }
                }
            }
            if size != packet.count {
                let code = errno
                if size < 0 && (code == EAGAIN || code == EWOULDBLOCK) { dropped += 1 }
                else if size < 0 { throw SenderFailure("sendto", errno: code) }
                else { throw SenderFailure("sendto wrote \(size) of \(packet.count) bytes") }
            }
        }
        let returned = DispatchTime.now().uptimeNanoseconds
        guard captured <= returned else { throw SenderFailure("capture timestamp after send") }
        let latency = returned - captured
        maxLatency = max(maxLatency, latency)
        if latency > 20_000_000 { late += 1 }
        if lastSend != 0 { maxSendGap = max(maxSendGap, returned - lastSend) }
        if firstSend == 0 { firstSend = returned }
        lastCapture = captured
        lastSend = returned
        lastProgress = returned
        sent += 1
        if sent % 100 == 0 { publish() }
    }
}
