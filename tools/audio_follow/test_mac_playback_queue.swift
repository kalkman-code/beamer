import Foundation

@main
struct PlaybackQueueTests {
    static func require(_ condition: Bool, _ message: String = "queue assertion failed") {
        if !condition {
            FileHandle.standardError.write(Data((message + "\n").utf8))
            exit(1)
        }
    }

    static func main() {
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
