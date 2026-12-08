# Snip

A URL shortener that grows one system design topic at a time. See the [roadmap](../README.md#roadmap).

## Stages so far

| Stage | Topic | Adds |
|---|---|---|
| 02 | [Scalability](../topics/02-scalability/) | Stateless API, nginx load balancer, N replicas, `loadtest.py` |
| 03 | [Availability](../topics/03-availability/) | Timeouts, circuit breaker, jittered retries for reads, stale-on-error degraded mode, `/livez` and `/readyz`, safe nginx retries, `probe.py` |
| 09 | [Observability](../topics/09-observability/) | Prometheus `/metrics` (RED per route, DB calls by outcome, breaker state), JSON logs with request and trace ids, OpenTelemetry traces to Jaeger, SLO burn-rate alerts in `slo-rules.yml`, `slo.py` |
| 11 | [Concurrency & Coordination](../topics/11-concurrency-and-coordination/) | `Idempotency-Key` on `POST /links`, custom aliases claimed by a unique constraint, `race.py` concurrency experiments |

Files:
- `snip/main.py`: the API.
- `snip/resilience.py`: circuit breaker, backoff with full jitter, stale cache.
- `snip/observability.py`: metrics, the per-request JSON log line, tracing setup (stage 09).
- `nginx.conf`: load balancer; retries only idempotent requests, never on 503; JSON access log and `X-Request-ID` (stage 09).
- `prometheus.yml`, `slo-rules.yml`: scrape every replica via DNS; SLIs, burn-rate alerts, dead man's switch (stage 09).
- `slo.py`: SLO and health report from Prometheus, and a cardinality report (stage 09).
- `loadtest.py`: throughput and latency percentiles (stage 02).
- `probe.py`: request-based availability SLI, second by second (stage 03).
- `race.py`: lost updates, check-then-act, fencing tokens and idempotent creates, run against real Postgres (stage 11).
- `tests/`: unit tests for the resilience code, idempotent creates and aliases, and the stage 09 metrics and logs.

## Run

```bash
docker compose up --build --scale api=3
# in another terminal
curl -X POST localhost:8080/links -H 'content-type: application/json' -d '{"url":"https://example.com"}'
curl -i localhost:8080/<code>          # 302 redirect; note the x-served-by header
curl localhost:8080/readyz             # db + circuit breaker state for one replica
python3 loadtest.py --requests 5000 --concurrency 50
python3 probe.py --duration 60         # then break things (see below)
```

Stage 11 (concurrency):
```bash
curl -X POST localhost:8080/links -H 'content-type: application/json' \
     -H "Idempotency-Key: $(uuidgen)" -d '{"url":"https://example.com","alias":"launch"}'
python3 race.py lost-update            # needs psycopg; Postgres is published on localhost:5432
python3 race.py check-act
python3 race.py fencing
python3 race.py idempotency
```

Stage 09 (observability):
```bash
# Prometheus: http://localhost:9090   Jaeger: http://localhost:16686
python3 slo.py --watch 5               # SLIs, burn rates, breakers, firing alerts
python3 slo.py cardinality
docker compose logs -f api | grep snip.access
METRICS_LABEL_BY_RAW_PATH=1 docker compose up -d --scale api=3   # the cardinality bomb
TRACE_SAMPLE_RATIO=0.01 docker compose up -d --scale api=3       # 1% head sampling
```

Unit tests:
```bash
pip install -r requirements.txt pytest httpx
python -m pytest -q tests
```

## Stage 02 results: load balancing

From a laptop-class machine, 3 replicas:

```
requests     3000  (concurrency 30)
throughput   1,271 req/s over 2.36s
latency ms   p50 17.2  p95 64.3  p99 113.3  mean 23.3
little's law 29.6 in flight (vs concurrency 30)
errors       0
served by:
  e6ec0ffcefb8           1000  33%
  0f511096da1c           1000  33%
  bbaa7a786d74           1000  33%
```

Stopping one replica 1.5 s into a 6,000-request run gave **0 errors**: nginx retried on the remaining replicas (`proxy_next_upstream`) and stopped sending to the dead one.

```
served by:
  bbaa7a786d74           2747  46%
  0f511096da1c           2747  46%
  e6ec0ffcefb8            506  8%
```

Numbers depend on your hardware; the experiments in [Topic 02 §6](../topics/02-scalability/README.md#6-build-piece-snip-stage-02) are about the *shape* of the results.

## Stage 03 results: breaking things on purpose

All runs: 3 API replicas (2 worker processes each), 4 probe workers, ~180 requests/s, 90% redirects and 10% creates.

### Experiment A: kill a replica, then stop the database for 10 s

Timeline: t=5s `docker stop` one API replica; t=10s `docker stop` Postgres; t=20s `docker start` Postgres.

| | Redirects (GET) | Creates (POST) |
|---|---|---|
| **Degraded mode ON** (default) | **100.000%** (4,753/4,753; 2,215 served stale) | 52.3% |
| **Degraded mode OFF** (`STALE_CACHE_SIZE=0`) | **51.0%** (2,451/4,802) | 51.2% |

What it shows:
- **Killing a replica cost zero redirects**: nginx retried the GETs on another replica. It did cost **a few POSTs (502)**, because nginx deliberately does not retry non-idempotent requests. That's the right trade: a lost create is visible and retryable by the user; a duplicated one is silent.
- **With the database down, degraded mode kept every known redirect working** from the per-process stale cache (`x-snip-degraded: stale`). Creates can't be served from a cache, so they fail fast with `503` and `Retry-After`.
- Without degraded mode, a database outage is a full outage for redirects: the serial-composition maths from the topic, where the API is only as available as Postgres.

### Experiment B: freeze the database instead of stopping it

`docker compose pause db` for 10 s. A frozen dependency is *worse* than a dead one (Release It!): connections stay open and nothing answers.

**The first version of the code failed this test.** It had connect timeouts and a server-side `statement_timeout`, and the probe showed **no requests completing at all for 9 seconds**. A paused server can't enforce its own statement timeout, so every call just waited on the socket. Fixes, in the order they were made:

1. A **client-side deadline** (`DB_CALL_TIMEOUT_S`, 0.5 s): DB calls run on a small dedicated thread pool (also a **bulkhead**: a hung DB can tie up at most 10 threads per process), and the request stops waiting after the deadline.
2. **Don't retry timeouts.** Retrying a slow dependency doubled each request's wait to 3 s and doubled the load on the DB. Reads now retry only fast connection errors.
3. **Lower breaker threshold** (5 → 3). Each worker process has its own breaker, so 3 replicas × 2 workers = 6 breakers each had to see failures before failing fast.

After the fixes:

| | Redirects (GET) | Creates (POST) |
|---|---|---|
| DB frozen 10 s | **100.000%** (3,415/3,415; 1,497 served stale) | 57.8% |

The remaining cost is a ~2 s dip in throughput right after the freeze, while each process's breaker collects its 3 failures, and ~4 s after recovery while breakers move half-open → closed.

### Ideas to try yourself
- Set `DB_CALL_TIMEOUT_S=5` and repeat Experiment B. Watch Little's Law in action: longer waits, more threads blocked, lower throughput.
- Add `http_503` back to `proxy_next_upstream` in `nginx.conf` and stop the DB. Count how many more requests reach the API: that's retry amplification.
- Run `curl localhost:8080/readyz` repeatedly during an outage and watch the breaker state.

## Stage 09 results: seeing it

Full write-up in [Topic 09 §6](../topics/09-observability/README.md#6-build-piece-snip-stage-09). Highlights:

- **The logs found a real bug on the first run.** Three `409 alias already taken` in a row opened the circuit breaker, because `IntegrityError` is a subclass of `DBAPIError`, which counted as "database unavailable". Fixed, with a regression test.
- **Kill a replica:** the probe and Prometheus both say 100%; only the nginx log shows `"upstream_status":"502, 302"` (a retried request). `up == 0` never fires, because the dead container vanishes from DNS discovery; alert on the expected replica count instead.
- **Stop the DB for 30 s:** redirects stay at 100% (stale), creates burn their budget at ~666x; the fast-burn alert fired after 18 s and reset ~4 min 45 s after the last error (the 5-minute short window).
- **Freeze the DB:** one trace shows the request giving up at 500 ms while its child `connect` span runs on for 2 s.
- **Label by raw path:** 2,000 links took Prometheus from ~1,000 to ~80,000 series, and each scrape from 58 samples in 5 ms to ~26,000 in 530 ms.

## Run without Docker

```bash
pip install -r requirements.txt
uvicorn snip.main:app --port 8000      # uses SQLite by default; tracing is off unless OTEL_EXPORTER_OTLP_ENDPOINT is set
```
