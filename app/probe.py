#!/usr/bin/env python3
"""Availability probe for Snip (Topic 03).

Runs steady synthetic traffic and measures a request-based SLI:
    availability = good requests / total requests
where "good" = the right status code within --slo-ms. Prints one line per second so
you can watch an experiment (kill a replica, stop the DB) as it happens, then a summary.

    python3 probe.py --url http://localhost:8080 --duration 60
"""
import argparse
import collections
import http.client
import json
import threading
import time
import urllib.parse


def conn_for(base):
    u = urllib.parse.urlparse(base)
    return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=10)


def request(conn, method, path, body=None):
    headers = {"Content-Type": "application/json"} if body else {}
    conn.request(method, path, body, headers)
    resp = conn.getresponse()
    data = resp.read()
    return resp.status, resp.getheader("X-Snip-Degraded"), data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8080")
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--links", type=int, default=20)
    ap.add_argument("--write-every", type=int, default=10, help="1 POST per N requests per worker")
    ap.add_argument("--slo-ms", type=float, default=1000)
    args = ap.parse_args()

    c = conn_for(args.url)
    codes = []
    for i in range(args.links):
        status, _, data = request(c, "POST", "/links", json.dumps({"url": f"https://example.com/{i}"}))
        if status != 201:
            raise SystemExit(f"setup failed: {status} {data!r}")
        codes.append(json.loads(data)["code"])

    lock = threading.Lock()
    per_sec = collections.defaultdict(collections.Counter)
    totals = {"GET": collections.Counter(), "POST": collections.Counter()}
    stop_at = time.monotonic() + args.duration
    t0 = time.monotonic()

    def record(kind, outcome, sec):
        with lock:
            per_sec[sec][outcome] += 1
            totals[kind][outcome] += 1

    def worker(wid):
        conn, n = conn_for(args.url), 0
        while time.monotonic() < stop_at:
            n += 1
            is_write = n % args.write_every == 0
            kind = "POST" if is_write else "GET"
            start = time.monotonic()
            try:
                if is_write:
                    status, degraded, _ = request(conn, "POST", "/links", json.dumps({"url": "https://example.com/new"}))
                    ok = status == 201
                else:
                    status, degraded, _ = request(conn, "GET", "/" + codes[(n + wid) % len(codes)])
                    ok = status == 302
                slow = (time.monotonic() - start) * 1000 > args.slo_ms
                outcome = "slow" if ok and slow else ("degraded" if ok and degraded else ("ok" if ok else str(status)))
            except Exception as e:
                conn = conn_for(args.url)
                outcome = type(e).__name__
            record(kind, outcome, int(start - t0))
            time.sleep(0.02)

    threads = [threading.Thread(target=worker, args=(w,), daemon=True) for w in range(args.workers)]
    for t in threads:
        t.start()

    printed = 0
    while any(t.is_alive() for t in threads):
        time.sleep(1)
        now = int(time.monotonic() - t0)
        with lock:
            for sec in range(printed, now):
                cnt = per_sec.get(sec, collections.Counter())
                good = cnt["ok"] + cnt["degraded"]
                total = sum(cnt.values())
                bad = {k: v for k, v in cnt.items() if k not in ("ok", "degraded")}
                bar = "#" * int(20 * good / total) if total else ""
                print(f"t={sec:>3}s  {bar:<20} good {good:>4}/{total:<4} degraded {cnt['degraded']:>4}  {bad or ''}")
            printed = now

    print("\nsummary (good = right status within SLO latency; degraded counts as good):")
    bad_secs = sum(1 for cnt in per_sec.values() if any(k not in ("ok", "degraded") for k in cnt))
    for kind, cnt in totals.items():
        total = sum(cnt.values())
        good = cnt["ok"] + cnt["degraded"]
        if total:
            print(f"  {kind:<5} availability {good / total:7.3%}  ({good}/{total})  {dict(cnt)}")
    print(f"  seconds with at least one bad request: {bad_secs} of {len(per_sec)}")


if __name__ == "__main__":
    main()
