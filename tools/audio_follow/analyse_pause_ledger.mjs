import fs from 'node:fs';
import zlib from 'node:zlib';

// Decode columns, then retain only bounded pause windows and run-level maxima.
function decode(ledger) {
  if (!ledger || ledger.element_type !== 'signed int64' || ledger.byteorder !== 'little') {
    throw new Error('Missing or unsupported pause ledger');
  }
  if (ledger.streams.reduce((total, stream) => total + stream.row_count, 0) !== ledger.retained) {
    throw new Error('Pause-ledger archive coverage does not match retained count');
  }
  return ledger.streams.map(stream => {
    const columns = stream.columns.map(value => zlib.inflateSync(Buffer.from(value, 'base64')));
    if (columns.some(column => column.length !== stream.row_count * 8)) {
      throw new Error('Pause-ledger column coverage does not match its row count');
    }
    return {thread: stream.thread, count: stream.row_count,
      value: (column, row) => Number(columns[column].readBigInt64LE(row * 8))};
  });
}

function analyseHost(host, native = []) {
  const ledger = host.pause_ledger;
  const streams = decode(ledger);
  const padding = native.flatMap(window => {
    const row = window.events.at(-1);
    return row && row[3] === 0 ? [{kind: window.native_trace, at_qpc_ns: row[5] ?? row[2],
      submitted_qpc_ns: row[2], native_events: window.events}] : [];
  });
  const windows = padding.map(event => ({...event, owner_events: []}));
  const maxima = {}, gc = [], lockPauses = [], lockHolds = [], senderPauses = [], stagePauses = [];
  const pairs = {11:10, 13:12, 15:14, 25:24, 27:26, 32:31};
  const starts = new Set(Object.values(pairs));
  const recordMax = (name, value, detail) => {
    if (!maxima[name] || value > maxima[name].ms) maxima[name] = {ms: value, ...detail};
  };
  for (const stream of streams) {
    const active = new Map(), held = new Map();
    let collection, previousSend;
    for (let index = 0; index < stream.count; index++) {
      const code = stream.value(0, index), mono = stream.value(1, index);
      const qpc = stream.value(2, index), cpu = stream.value(3, index);
      const a = stream.value(4, index), b = stream.value(5, index), c = stream.value(6, index);
      const event = {event: ledger.events[code]?.[0] ?? code, mono_ns: mono, qpc_ns: qpc,
        thread_cpu_ns: cpu, arg0: a, arg1: b, arg2: c, thread: stream.thread};
      for (const window of windows) {
        if (Math.abs(qpc - window.at_qpc_ns) <= 120_000_000) window.owner_events.push(event);
      }
      if (code === 4) collection = event;
      if (code === 5 && collection) {
        const pause = {start: collection, end: event, ms: (qpc - collection.qpc_ns) / 1e6};
        if (pause.ms >= 1) gc.push(pause);
        recordMax('gc', pause.ms, {start: collection, end: event});
        collection = undefined;
      }
      if (code === 1) active.set(`lock:${a}`, event);
      if (code === 2) {
        const before = active.get(`lock:${a}`);
        if (before) {
          const ms = (qpc - before.qpc_ns) / 1e6;
          recordMax('lock_acquire', ms, {start: before, end: event});
          if (ms >= 5) lockPauses.push({start: before, end: event, ms});
        }
        if (c === 1) held.set(a, event);
      }
      if (code === 8 && c === 0 && held.has(a)) {
        const before = held.get(a), ms = (qpc - before.qpc_ns) / 1e6;
        recordMax('lock_hold', ms, {start: before, end: event});
        if (ms >= 5) lockHolds.push({start: before, end: event, ms});
        held.delete(a);
      }
      if (starts.has(code)) active.set(code, event);
      if (pairs[code] && active.has(pairs[code])) {
        const before = active.get(pairs[code]);
        const ms = (qpc - before.qpc_ns) / 1e6;
        recordMax(ledger.events[pairs[code]][0], ms, {start: before, end: event});
        if (ms >= 5) stagePauses.push({start: before, end: event, ms});
      }
      if (code === 14) {
        if (previousSend) {
          const ms = (qpc - previousSend.qpc_ns) / 1e6;
          recordMax('send_gap', ms, {start: previousSend, end: event});
          if (ms >= 25) senderPauses.push({start: previousSend, end: event, ms});
        }
        previousSend = event;
      }
      if (code === 24) {
        recordMax('supplied_render_clock_age', (mono - a) / 1e6, {event});
        recordMax('render_lateness', (mono - b) / 1e6, {event});
      }
      if (code === 6) recordMax('wait', (qpc - b) / 1e6, {event});
    }
  }
  for (const pause of senderPauses) {
    pause.gc_intervals = gc.filter(event => event.start.qpc_ns <= pause.end.qpc_ns
      && event.end.qpc_ns >= pause.start.qpc_ns);
    pause.stage_intervals = stagePauses.filter(event => event.start.qpc_ns <= pause.end.qpc_ns
      && event.end.qpc_ns >= pause.start.qpc_ns && event.start.thread.ident === pause.start.thread.ident);
    pause.thread_cpu_ms = (pause.end.thread_cpu_ns - pause.start.thread_cpu_ns) / 1e6;
  }
  for (const window of windows) {
    window.owner_events.sort((a,b) => a.qpc_ns - b.qpc_ns);
    window.gc_intervals = gc.filter(pause => pause.start.qpc_ns <= window.submitted_qpc_ns
      && pause.end.qpc_ns >= window.at_qpc_ns - 120_000_000);
    window.lock_acquisitions = lockPauses.filter(pause => pause.start.qpc_ns <= window.submitted_qpc_ns
      && pause.end.qpc_ns >= window.at_qpc_ns - 120_000_000);
    window.lock_owners = lockHolds.filter(pause => pause.start.qpc_ns <= window.submitted_qpc_ns
      && pause.end.qpc_ns >= window.at_qpc_ns - 120_000_000);
    // An unmatched progress gap remains unknown; a Python ledger cannot prove OS causation.
    window.attribution = ledger.lost || ledger.unregistered_threads ? 'incomplete pause ledger; exact attribution is unavailable'
      : window.gc_intervals.length ? 'recorded GC pause; inspect same-clock owner events'
      : window.lock_acquisitions.length ? 'recorded lock acquisition; inspect owner/release events'
      : 'owner progress gap unresolved; inspect retained stage and writer timestamps';
  }
  return {coverage: {retained: ledger.retained, limit: ledger.limit, lost: ledger.lost,
    sender_stage_mode: ledger.sender_stage_mode ?? 'python_ledger',
    native_sender_timing: ledger.native_sender_timing ?? [],
    unregistered_threads: ledger.unregistered_threads,
    threads: streams.map(stream => ({...stream.thread, rows: stream.count}))},
    maxima, gc_pauses: gc, lock_acquire_pauses: lockPauses, sender_gaps: senderPauses,
    padding_zero_windows: windows};
}

export function analyse(receipt) {
  const r = receipt.receiver, s = receipt.sender;
  const sources = Object.values(r?.sources ?? {});
  const sender = analyseHost(s), receiver = analyseHost(r, r.native_trace ?? []);
  const nativeWindows = receiver.padding_zero_windows.filter(window => window.kind === 'underrun').length;
  const evidenceComplete = !sender.coverage.lost && !sender.coverage.unregistered_threads
    && !receiver.coverage.lost && !receiver.coverage.unregistered_threads
    && nativeWindows === r.helper_report?.underruns;
  return {status: receipt.status, evidence_complete: evidenceComplete,
    sender_per_packet_ledger: s?.pause_ledger?.sender_stage_mode !== 'native_aggregate',
    native_underrun_windows: nativeWindows,
    sender_exit: receipt.sender_exit, receiver_exit: receipt.receiver_exit,
    native: r?.helper_report, native_accounting_ok: r?.native_accounting_ok,
    p95_ms: r?.native_submission_p95_upper_estimate_ms,
    tail_p95_ms: r?.native_submission_tail_upper_estimate_ms,
    glitch_percent: sources.map(state => 100 * (state.missing + state.buffer_holds + state.shed) / state.received),
    sender_workers: s?.workers,
    sender, receiver};
}

if (process.argv[1] && import.meta.url === new URL(`file://${process.argv[1]}`).href) {
  const receiptPath = process.argv[2];
  const result = analyse(JSON.parse(fs.readFileSync(receiptPath, 'utf8')));
  const output = process.argv[3] ?? receiptPath.replace(/\.json$/, '-ledger-analysis.json');
  fs.writeFileSync(output, JSON.stringify(result, null, 2) + '\n');
  console.log(JSON.stringify({output, status: result.status, evidence_complete: result.evidence_complete, native: result.native,
    p95_ms: result.p95_ms, tail_p95_ms: result.tail_p95_ms,
    coverage: {sender: result.sender.coverage, receiver: result.receiver.coverage},
    padding_zero_events: result.receiver.padding_zero_windows.length}));
  if (!result.evidence_complete) process.exitCode = 3;
}
