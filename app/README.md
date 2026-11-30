# Snip

A URL shortener that grows one system design topic at a time. See the [roadmap](../README.md#roadmap).

## Current stage: 02 Scalability

- Stateless FastAPI service (`snip/main.py`), run as N replicas.
- nginx round-robin load balancer (`nginx.conf`) on port 8080.
- One shared Postgres.
- `loadtest.py`: throughput, p50/p95/p99, errors, and which replica served each request.

## Run

```bash
docker compose up --build --scale api=3
# in another terminal
curl -X POST localhost:8080/links -H 'content-type: application/json' -d '{"url":"https://example.com"}'
curl -i localhost:8080/<code>          # 302 redirect; note the x-served-by header
python3 loadtest.py --requests 5000 --concurrency 50
```

## Sample output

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

Numbers depend on your hardware; the experiments in [Topic 02 §5](../topics/02-scalability/README.md#5-build-piece-snip-stage-02) are about the *shape* of the results.

## Run without Docker

```bash
pip install -r requirements.txt
uvicorn snip.main:app --port 8000      # uses SQLite by default
```
