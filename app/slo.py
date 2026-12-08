#!/usr/bin/env python3
"""SLO and health report for Snip, read from Prometheus (Topic 09, stage 09).

    python3 slo.py                  # one report
    python3 slo.py --watch 5        # refresh every 5 s while you break things
    python3 slo.py cardinality      # how many time series, and which metrics own them

Everything here is a PromQL query you can paste into the Prometheus UI (localhost:9090).
Standard library only.
"""
import argparse
import json
import time
import urllib.parse
import urllib.request

SLO = 0.999  # availability objective per route (slo-rules.yml)
LATENCY_SLO = 0.99  # share of redirects under 100 ms
ROUTES = 'route=~"/links|/\\\\{code\\\\}"'


def query(base, promql):
    url = f"{base}/api/v1/query?" + urllib.parse.urlencode({"query": promql})
    with urllib.request.urlopen(url, timeout=5) as resp:
        body = json.load(resp)
    if body["status"] != "success":
        raise SystemExit(f"query failed: {promql}\n{body}")
    return body["data"]["result"]


def by_label(results, label):
    return {r["metric"].get(label, ""): float(r["value"][1]) for r in results}


def fmt_pct(x):
    return "   n/a  " if x != x else f"{x * 100:7.3f}%"  # NaN when there is no traffic


def report(base, window):
    out = []
    w = window
    rate = query(base, f"sum by (route) (rate(snip_http_requests_total{{{ROUTES}}}[{w}]))")
    # No 5xx series at all means no errors, not "unknown": a classic PromQL gotcha is that
    # bad/total returns NOTHING when the bad series doesn't exist yet. Default it to 0.
    bad = by_label(query(base, f'sum by (route) (rate(snip_http_requests_total{{{ROUTES},status=~"5.."}}[{w}]))'), "route")
    p99 = query(
        base,
        f"histogram_quantile(0.99, sum by (route, le) (rate(snip_http_request_duration_seconds_bucket{{{ROUTES}}}[{w}])))",
    )
    p50 = query(
        base,
        f"histogram_quantile(0.50, sum by (route, le) (rate(snip_http_request_duration_seconds_bucket{{{ROUTES}}}[{w}])))",
    )
    rate, p99, p50 = (by_label(x, "route") for x in (rate, p99, p50))
    errors = {r: (bad.get(r, 0.0) / v if v else float("nan")) for r, v in rate.items()}

    out.append(f"Window {w}.  Availability SLO {SLO:.1%} per route; burn rate = error ratio / {1 - SLO:.3f}")
    out.append(f"  {'route':10} {'req/s':>8} {'good':>9} {'burn':>7} {'p50 ms':>8} {'p99 ms':>8}")
    for route in sorted(rate):
        err = errors.get(route, float("nan"))
        burn = err / (1 - SLO) if err == err else float("nan")
        out.append(
            f"  {route:10} {rate[route]:8.1f} {fmt_pct(1 - err) if err == err else '   n/a  '} "
            f"{burn:7.1f} {p50.get(route, float('nan')) * 1000:8.1f} {p99.get(route, float('nan')) * 1000:8.1f}"
        )

    fast = query(
        base,
        f'sum(rate(snip_http_request_duration_seconds_bucket{{route="/{{code}}",le="0.1"}}[{w}]))'
        f' / sum(rate(snip_http_request_duration_seconds_count{{route="/{{code}}"}}[{w}]))',
    )
    if fast:
        share = float(fast[0]["value"][1])
        burn = (1 - share) / (1 - LATENCY_SLO) if share == share else float("nan")
        out.append(f"  redirects under 100 ms: {fmt_pct(share)}  (SLO {LATENCY_SLO:.0%}, burn {burn:.1f})")

    # Causes, for the "why?" after the "what?"
    stale = query(base, f"sum(rate(snip_redirects_stale_total[{w}]))")
    db = query(base, f"sum by (outcome) (rate(snip_db_call_duration_seconds_count[{w}]))")
    breakers = query(base, "snip_circuit_breaker_open")
    inflight = query(base, "sum by (instance) (snip_http_requests_in_flight)")
    up = query(base, 'up{job="snip"}')
    out.append("")
    out.append(f"  stale redirects/s {float(stale[0]['value'][1]) if stale else 0:.1f}   "
               "db calls/s by outcome: "
               + ", ".join(f"{k}={v:.1f}" for k, v in sorted(by_label(db, "outcome").items())))
    open_b = sum(1 for b in breakers if float(b["value"][1]) >= 1)
    half_b = sum(1 for b in breakers if 0 < float(b["value"][1]) < 1)
    out.append(f"  breakers: {len(breakers)} processes, {open_b} open, {half_b} half-open   "
               f"replicas up: {sum(1 for u in up if u['value'][1] == '1')}/{len(up)}   "
               f"in flight: {sum(float(i['value'][1]) for i in inflight):.0f}")

    alerts = query(base, 'ALERTS{alertstate="firing",alertname!="Watchdog"}')
    pending = query(base, 'ALERTS{alertstate="pending"}')
    names = sorted({(a["metric"]["alertname"], a["metric"].get("route", "")) for a in alerts})
    out.append("  FIRING: " + (", ".join(f"{n}{'(' + r + ')' if r else ''}" for n, r in names) or "none")
               + (f"   pending: {len(pending)}" if pending else ""))
    return "\n".join(out)


def cardinality(base):
    total = query(base, "prometheus_tsdb_head_series")
    top = query(base, 'topk(8, count by (__name__) ({__name__=~"snip_.+"}))')
    routes = query(base, "count(count by (route) (snip_http_requests_total))")
    print(f"head series in Prometheus: {float(total[0]['value'][1]):,.0f}")
    print(f"distinct 'route' label values: {float(routes[0]['value'][1]) if routes else 0:,.0f}")
    print("series per Snip metric:")
    for r in sorted(top, key=lambda r: -float(r["value"][1])):
        print(f"  {r['metric']['__name__']:45} {float(r['value'][1]):>8,.0f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", nargs="?", default="report", choices=["report", "cardinality"])
    ap.add_argument("--prometheus", default="http://localhost:9090")
    ap.add_argument("--window", default="1m", help="PromQL range, e.g. 1m, 5m, 1h")
    ap.add_argument("--watch", type=float, default=0, help="refresh every N seconds")
    args = ap.parse_args()

    if args.command == "cardinality":
        cardinality(args.prometheus)
        return
    while True:
        text = report(args.prometheus, args.window)
        if args.watch:
            print("\033[2J\033[H" + time.strftime("%H:%M:%S"), flush=True)
        print(text, flush=True)
        if not args.watch:
            break
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
