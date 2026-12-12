import assert from 'node:assert/strict';
import {test} from 'node:test';
import zlib from 'node:zlib';
import {analyse} from './analyse_pause_ledger.mjs';

function ledger(rows, lost = 0) {
  const columns = Array.from({length: 7}, (_, column) => {
    const data = Buffer.alloc(rows.length * 8);
    rows.forEach((row, index) => data.writeBigInt64LE(BigInt(row[column]), index * 8));
    return zlib.deflateSync(data).toString('base64');
  });
  return {element_type: 'signed int64', byteorder: 'little', retained: rows.length,
    limit: 100, lost, unregistered_threads: 0,
    events: {4:['gc_start'], 5:['gc_stop'], 24:['render_entry']},
    streams: [{row_count: rows.length, thread: {ident: 7, name:'audio-playback'}, columns}]};
}

function receipt() {
  return {status:'degraded', sender_exit:0, receiver_exit:4,
    sender: {pause_ledger:ledger([]), workers:[]},
    receiver: {pause_ledger:ledger([
      [4, 1_000_000_000, 2_000_000_000, 10, 2, 0, 0],
      [5, 1_040_000_000, 2_040_000_000, 11, 2, 0, 0],
      [24, 1_041_000_000, 2_041_000_000, 12, 1_041_000_000, 1_000_000_000, 3]]),
      helper_report:{underruns:1}, native_trace:[{native_trace:'underrun', events:[
        [2_040_000_000, 2_080_000_000, 2_042_000_000, 0, false, 2_041_900_000]]}],
      sources:{}, native_accounting_ok:true}};
}

test('matches native QPC padding zero to a GC pause despite a different monotonic origin', () => {
  const result = analyse(receipt());
  assert.equal(result.evidence_complete, true);
  const window = result.receiver.padding_zero_windows[0];
  assert.equal(window.gc_intervals.length, 1);
  assert.equal(window.gc_intervals[0].ms, 40);
  assert.equal(window.owner_events[0].thread.ident, 7);
  assert.equal(result.receiver.maxima.supplied_render_clock_age.ms, 0);
});

test('lost primitive rows invalidate exact attribution without changing the audio verdict', () => {
  const input = receipt();
  input.receiver.pause_ledger.lost = 1;
  const result = analyse(input);
  assert.equal(result.status, 'degraded');
  assert.equal(result.evidence_complete, false);
  assert.match(result.receiver.padding_zero_windows[0].attribution, /incomplete/);
});

test('missing native windows invalidate coverage', () => {
  const input = receipt();
  input.receiver.helper_report.underruns = 2;
  assert.equal(analyse(input).evidence_complete, false);
});

test('native sender maxima are reported without claiming a per-packet Python ledger', () => {
  const input = receipt();
  input.sender.pause_ledger.sender_stage_mode = 'native_aggregate';
  input.sender.pause_ledger.native_sender_timing = [{sent: 123, max_capture_to_send_ns: 9_000_000}];
  const result = analyse(input);
  assert.equal(result.sender_per_packet_ledger, false);
  assert.equal(result.sender.coverage.native_sender_timing[0].sent, 123);
  assert.equal(result.sender.coverage.sender_stage_mode, 'native_aggregate');
  assert.equal(result.native.underruns, 1);
  assert.equal(result.status, 'degraded');
});

test('malformed compressed column coverage is refused', () => {
  const input = receipt();
  input.receiver.pause_ledger.streams[0].row_count++;
  assert.throws(() => analyse(input), /coverage/);
});
