#!/usr/bin/env python3
"""Tiny dependency-free load generator for Snip.

Creates a few links, then fires GET redirects at the load balancer and reports
throughput, latency percentiles, errors and which replica served each request.

    python3 loadtest.py --url http://localhost:8080 --requests 5000 --concurrency 50
"""
import argparse
import collections
import http.client
import json
import statistics
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor


def make_conn(base):
    u = urllib.parse.urlparse(base)
    return http.client.HTTPConnection(u.hostname, u.port or 80, timeout=5)


def create_links(base, n):
    conn = make_conn(base)
    codes = []
    for i in range(n):
        body = json.dumps({"url": f"https://example.com/page/{i}"})
        conn.request("POST", "/links", body, {"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = resp.read()
        if resp.status != 201:
            raise SystemExit(f"create failed: {resp.status} {data!r}")
        codes.append(json.loads(data)["code"])
    return codes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8080")
    ap.add_argument("--requests", type=int, default=2000)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--links", type=int, default=100)
    args = ap.parse_args()

    codes = create_links(args.url, args.links)
    local = threading.local()
    latencies, errors, served_by = [], collections.Counter(), collections.Counter()
    lock = threading.Lock()

    def one(i):
        if not hasattr(local, "conn"):
            local.conn = make_conn(args.url)
        start = time.perf_counter()
        try:
            local.conn.request("GET", "/" + codes[i % len(codes)])
            resp = local.conn.getresponse()
            resp.read()
            ok = resp.status == 302
            host = resp.getheader("X-Served-By", "?")
        except Exception as e:  # connection reset, timeout, ...
            local.conn = make_conn(args.url)
            ok, host = False, type(e).__name__
        elapsed = time.perf_counter() - start
        with lock:
            if ok:
                latencies.append(elapsed)
                served_by[host] += 1
            else:
                errors[host] += 1

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        list(pool.map(one, range(args.requests)))
    wall = time.perf_counter() - t0

    ms = sorted(x * 1000 for x in latencies)
    pct = lambda p: ms[min(len(ms) - 1, int(len(ms) * p))] if ms else float("nan")
    print(f"requests     {args.requests}  (concurrency {args.concurrency})")
    print(f"throughput   {len(ms) / wall:,.0f} req/s over {wall:.2f}s")
    if ms:
        print(f"latency ms   p50 {pct(.50):.1f}  p95 {pct(.95):.1f}  p99 {pct(.99):.1f}  mean {statistics.mean(ms):.1f}")
        # Little's Law: in-flight = throughput x latency; should be close to --concurrency
        print(f"little's law {len(ms) / wall * statistics.mean(ms) / 1000:.1f} in flight (vs concurrency {args.concurrency})")
    print(f"errors       {sum(errors.values())} {dict(errors) if errors else ''}")
    print("served by:")
    for host, n in served_by.most_common():
        print(f"  {host:<20} {n:>6}  {n / len(ms):.0%}")


if __name__ == "__main__":
    main()
