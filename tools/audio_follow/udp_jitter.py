#!/usr/bin/env python3
"""Plain UDP jitter probe, no Beamer. send/recv one way; owd is relative (clock offset cancels)."""
import json, socket, struct, sys, time

PKT = struct.Struct('!Id')


def send(host, port, seconds, pps, tos):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if tos:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, tos)
    period = 1.0 / pps
    start = time.monotonic()
    pad = b'\0' * 180  # roughly one Opus frame plus header
    for seq in range(int(seconds * pps)):
        target = start + seq * period
        while (d := target - time.monotonic()) > 0:
            time.sleep(min(d, 0.002) if d > 0.002 else 0)
        s.sendto(PKT.pack(seq, time.monotonic()) + pad, (host, port))


def recv(port, seconds, out):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(('0.0.0.0', port))
    s.settimeout(seconds + 10)
    rows = []
    end = None
    while True:
        try:
            data, _ = s.recvfrom(2048)
        except socket.timeout:
            break
        now = time.monotonic()
        seq, sent = PKT.unpack_from(data)
        rows.append((seq, sent, now))
        end = end or now + seconds + 3
        s.settimeout(max(0.1, end - now))
        if now > end:
            break
    json.dump(rows, open(out, 'w'))
    print(summary(rows))


def summary(rows):
    if not rows:
        return {'n': 0}
    rows.sort()
    # Remove clock offset and linear skew with a min-envelope fit of owd vs send time.
    owd = [(sent, now - sent) for _, sent, now in rows]
    t0 = owd[0][0]
    n = len(owd)
    xs = [t - t0 for t, _ in owd]; ys = [o for _, o in owd]
    mx = sum(xs) / n; my = sum(ys) / n
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / max(1e-12, sum((x - mx) ** 2 for x in xs))
    rel = [y - slope * x for x, y in zip(xs, ys)]
    base = min(rel)
    rel = sorted((r - base) * 1000 for r in rel)
    arr = sorted(r[2] for r in rows)
    gaps = sorted((b - a) * 1000 for a, b in zip(arr, arr[1:]))
    seqs = [r[0] for r in rows]
    q = lambda v, p: v[min(len(v) - 1, int(p * len(v)))]
    return dict(n=n, lost=max(seqs) - min(seqs) + 1 - len(set(seqs)),
                owd_p50=round(q(rel, .5), 2), owd_p95=round(q(rel, .95), 2), owd_p99=round(q(rel, .99), 2),
                owd_max=round(rel[-1], 2), over50=sum(r > 50 for r in rel), over100=sum(r > 100 for r in rel),
                gap_p95=round(q(gaps, .95), 2), gap_max=round(gaps[-1], 2), skew_ppm=round(slope * 1e6, 1))


if __name__ == '__main__':
    mode = sys.argv[1]
    if mode == 'send':
        send(sys.argv[2], int(sys.argv[3]), float(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6], 0))
    elif mode == 'recv':
        recv(int(sys.argv[2]), float(sys.argv[3]), sys.argv[4])
    else:
        print(summary(json.load(open(sys.argv[2]))))
