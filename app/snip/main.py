"""Snip: a URL shortener that grows one system design topic at a time.

Stage 02 (Scalability): a *stateless* API. Nothing lives in process memory, so
any replica can serve any request and we can run N copies behind a load balancer.

Stage 03 (Availability): survive a failing database instead of hanging on it.
  - timeouts on every DB call: connect, statement, pool wait, and a client-side deadline
  - a small dedicated thread pool and connection pool per process act as bulkheads
  - a circuit breaker turns a sick DB into fast 503s instead of piles of blocked threads
  - retries with jittered backoff, for idempotent reads only
  - graceful degradation: recently served redirects keep working from a stale cache
  - separate liveness (/livez) and readiness (/readyz) checks

Stage 11 (Concurrency and Coordination): make creates safe under races and retries.
  - Idempotency-Key header on POST /links: a retried or duplicated create returns the
    original link instead of making a second one, even when the copies arrive at once
  - optional custom alias, claimed with a unique constraint (never "check, then insert")

Stage 09 (Observability): see what it is doing, and why (snip/observability.py).
  - GET /metrics for Prometheus: RED per route template, in-flight requests, DB call
    latency by outcome, breaker state per process, stale redirects served
  - one JSON log line per request, carrying the request id and trace id
  - OpenTelemetry traces to Jaeger, with the trace context carried into the DB thread pool
"""
import contextvars
import hashlib
import logging
import os
import re
import secrets
import socket
import string
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, HttpUrl
from sqlalchemy import Column, DateTime, MetaData, String, Table, create_engine, func, insert, select, text
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from opentelemetry.trace import Status, StatusCode

from . import observability as obs
from .resilience import CircuitBreaker, CircuitOpenError, StaleCache, retry

obs.setup_logging()
log = logging.getLogger("snip")

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./snip.db")
CODE_LENGTH = 7  # 62^7 ≈ 3.5 trillion codes
ALPHABET = string.ascii_letters + string.digits
HOSTNAME = socket.gethostname()

DB_CONNECT_TIMEOUT_S = int(os.getenv("DB_CONNECT_TIMEOUT_S", "2"))
DB_STATEMENT_TIMEOUT_MS = int(os.getenv("DB_STATEMENT_TIMEOUT_MS", "1000"))
DB_POOL_TIMEOUT_S = float(os.getenv("DB_POOL_TIMEOUT_S", "2"))
DB_CALL_TIMEOUT_S = float(os.getenv("DB_CALL_TIMEOUT_S", "0.5"))  # client-side deadline; lookups take ~ms
STALE_CACHE_SIZE = int(os.getenv("STALE_CACHE_SIZE", "10000"))  # 0 disables degraded mode
RETRY_AFTER_S = "5"

if DATABASE_URL.startswith("postgresql"):
    connect_args = {
        "connect_timeout": DB_CONNECT_TIMEOUT_S,
        "options": f"-c statement_timeout={DB_STATEMENT_TIMEOUT_MS}",
    }
else:  # SQLite for running without Docker
    connect_args = {"timeout": DB_CONNECT_TIMEOUT_S}

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
    pool_size=5,  # bulkhead: at most 10 threads per replica can be stuck on the DB
    max_overflow=5,
    pool_timeout=DB_POOL_TIMEOUT_S,  # don't wait forever for a free connection
)



class DBCallTimeout(Exception):
    """The DB call did not finish within DB_CALL_TIMEOUT_S (client-side deadline)."""


# Errors that mean "the database is unavailable", as opposed to "the database said no".
# Stage 09 fix: this used to be DBAPIError, the parent of IntegrityError too, so three
# taken aliases in a row opened the circuit breaker and turned the next creates into 503s.
# The new per-request logs showed it: "circuit postgres: closed -> open" after 409s.
DB_UNAVAILABLE = (OperationalError, InterfaceError, PoolTimeoutError, DBCallTimeout)

# Bulkhead + client-side timeout. statement_timeout is enforced by the *server*, so it
# can't help when the server itself is frozen (try `docker compose pause db`): the
# socket just waits. Running DB calls on a small dedicated pool lets the request give
# up after DB_CALL_TIMEOUT_S, and caps how many threads a hung DB can ever tie up.
db_executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix="db")


def run_db(fn, op: str = "query"):
    """Run fn on the DB pool with a deadline. Stage 09: timed, traced, and with the
    caller's context copied into the worker thread. Without copy_context() the SQL spans
    would start NEW traces, and log lines from the DB thread would lose their request id:
    thread pools are where context propagation silently breaks."""
    submitted = time.monotonic()

    def guarded():
        # If this task waited in the queue past its deadline, the caller is gone: skip it.
        if time.monotonic() - submitted > DB_CALL_TIMEOUT_S:
            raise DBCallTimeout("expired in queue")
        return fn()

    with obs.tracer.start_as_current_span(f"db {op}") as span:
        ctx = contextvars.copy_context()  # now includes the span just started
        future = db_executor.submit(ctx.run, guarded)
        outcome = "ok"
        try:
            return future.result(timeout=DB_CALL_TIMEOUT_S)
        except FutureTimeout:
            future.cancel()
            outcome = "timeout"
            span.set_status(Status(StatusCode.ERROR, "client-side deadline"))
            raise DBCallTimeout(f"no answer within {DB_CALL_TIMEOUT_S}s") from None
        except IntegrityError:
            outcome = "conflict"  # the DB answered "no": a healthy dependency
            raise
        except DB_UNAVAILABLE as exc:
            outcome = "timeout" if isinstance(exc, DBCallTimeout) else "unavailable"
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
        except Exception:
            outcome = "error"
            raise
        finally:
            span.set_attribute("snip.db.outcome", outcome)
            obs.DB_CALLS.labels(op, outcome).observe(time.monotonic() - submitted)

# Each uvicorn worker process has its own breaker, so with 3 replicas x 2 workers there
# are 6 breakers that must each see failures before they open. Keep the threshold low.
db_breaker = CircuitBreaker("postgres", failure_threshold=3, reset_timeout=5.0)
stale = StaleCache(STALE_CACHE_SIZE)

metadata = MetaData()
links = Table(
    "links",
    metadata,
    Column("code", String(16), primary_key=True),  # unique constraint = collision guard
    Column("url", String(2048), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)

# Stage 11: one row per Idempotency-Key. The primary key is what serialises concurrent
# requests that carry the same key: the second INSERT waits for the first transaction,
# then fails, and the request replays the stored result instead of creating a new link.
idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    Column("key", String(128), primary_key=True),
    Column("request_hash", String(64), nullable=False),  # same key + different body = client bug
    Column("code", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),  # for expiry (e.g. 24 h)
)


def ensure_schema() -> None:
    try:
        metadata.create_all(engine)  # fine for a demo; real systems use migrations
    except (IntegrityError, ProgrammingError):
        pass  # another replica created the table at the same moment


app = FastAPI(title="Snip")
TRACING = obs.setup_tracing(app, engine)


@app.on_event("startup")
def startup() -> None:
    # Don't crash-loop if the DB is down at boot: the process can still serve stale
    # redirects and report "not ready". Schema creation is retried on first use.
    try:
        retry(ensure_schema, retry_on=DB_UNAVAILABLE, attempts=5, base=0.5, cap=4)
    except DB_UNAVAILABLE:
        log.error("database unavailable at startup; starting in degraded mode")


@app.middleware("http")
async def served_by(request, call_next):
    response = await call_next(request)
    response.headers["X-Served-By"] = HOSTNAME  # lets you *see* the load balancer
    obs.BREAKER_OPEN.labels("postgres").set(obs.BREAKER_VALUE[db_breaker.state])
    return response


# Registered last, so it runs first (outermost): it times everything, including the above.
app.middleware("http")(obs.observe_request)


def unavailable(detail: str) -> JSONResponse:
    # Fail fast with a hint for well-behaved clients, instead of hanging.
    return JSONResponse({"detail": detail}, status_code=503, headers={"Retry-After": RETRY_AFTER_S})


class CreateLink(BaseModel):
    url: HttpUrl
    # Optional custom alias. Two users asking for the same alias at the same moment is a
    # classic check-then-act race; the primary key on links.code decides the winner.
    alias: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{3,16}$")


RESERVED_ALIASES = {"links", "livez", "healthz", "readyz", "metrics", "docs", "redoc"}  # would be shadowed by routes
IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9_\-:.]{1,128}$")


def request_fingerprint(body: CreateLink) -> str:
    return hashlib.sha256(f"{body.url}\n{body.alias or ''}".encode()).hexdigest()


def new_code() -> str:
    # Random codes need no coordination between replicas (unlike a shared counter).
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


@app.get("/livez")
@app.get("/healthz")  # kept from stage 02
def livez():
    """Liveness: is THIS process OK? Never checks the DB, so a DB outage can't
    trigger a restart storm across every replica."""
    return {"status": "ok", "host": HOSTNAME}


@app.get("/readyz")
def readyz():
    """Readiness: can this replica do useful work right now? Reports the DB and breaker."""
    try:
        db_breaker.call(lambda: run_db(_ping, op="ping"), failure_types=DB_UNAVAILABLE)
        db = "ok"
    except (CircuitOpenError, *DB_UNAVAILABLE):
        db = "unavailable"
    body = {"host": HOSTNAME, "db": db, "breaker": db_breaker.state, "degraded_mode": STALE_CACHE_SIZE > 0}
    return JSONResponse(body, status_code=200 if db == "ok" else 503)


@app.get("/metrics", include_in_schema=False)
def metrics():
    """Prometheus scrapes this on every replica (see prometheus.yml)."""
    body, content_type = obs.metrics_payload()
    return Response(body, media_type=content_type)


def _ping() -> None:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


class AliasTaken(Exception):
    pass


@app.post("/links", status_code=201)
def create_link(body: CreateLink, idempotency_key: str | None = Header(default=None)):
    # Without a key this is still NOT safe to retry: if the INSERT committed but the reply
    # was lost, a retry creates a second code. With a key, retries return the first result.
    if idempotency_key is not None and not IDEMPOTENCY_KEY_RE.match(idempotency_key):
        raise HTTPException(status_code=400, detail="invalid Idempotency-Key")
    if body.alias is not None and body.alias.lower() in RESERVED_ALIASES:
        raise HTTPException(status_code=409, detail="alias is reserved")
    fingerprint = request_fingerprint(body)

    def find_key():
        with engine.connect() as conn:
            row = conn.execute(
                select(idempotency_keys.c.request_hash, idempotency_keys.c.code, links.c.url)
                .join(links, links.c.code == idempotency_keys.c.code)
                .where(idempotency_keys.c.key == idempotency_key)
            ).first()
        if row is not None and row.request_hash != fingerprint:
            # Stripe's rule: a key is bound to the first request's parameters.
            raise HTTPException(status_code=422, detail="Idempotency-Key was already used with a different request")
        return row

    def insert_once(code: str) -> None:
        # One transaction: the key and the link commit together or not at all, so a crash
        # between them can never leave a key pointing at nothing (or a link with no key).
        with engine.begin() as conn:
            if idempotency_key is not None:
                conn.execute(insert(idempotency_keys).values(key=idempotency_key, request_hash=fingerprint, code=code))
            conn.execute(insert(links).values(code=code, url=str(body.url)))

    def replay(row):
        return JSONResponse(
            {"code": row.code, "short_url": f"/{row.code}", "url": row.url},
            status_code=201,
            headers={"Idempotent-Replayed": "true"},
        )

    def guarded(fn, op):
        return db_breaker.call(lambda: run_db(fn, op=op), failure_types=DB_UNAVAILABLE)

    try:
        if idempotency_key is not None:
            existing = guarded(find_key, "find_key")  # fast path: a plain retry after a lost reply
            if existing is not None:
                return replay(existing)

        for _ in range(5 if body.alias is None else 1):  # random-code collisions are rare, but handle them
            code = body.alias or new_code()
            try:
                guarded(lambda: insert_once(code), "insert_link")
            except IntegrityError:
                # Either the code/alias is taken, or a concurrent request with the SAME key
                # committed first (we waited on its row lock, then lost). Tell them apart.
                if idempotency_key is not None:
                    existing = guarded(find_key, "find_key")
                    if existing is not None:
                        return replay(existing)
                if body.alias is not None:
                    raise AliasTaken() from None
                continue
            stale.put(code, str(body.url))
            return {"code": code, "short_url": f"/{code}", "url": str(body.url)}
    except AliasTaken:
        raise HTTPException(status_code=409, detail="alias already taken") from None
    except CircuitOpenError:
        return unavailable("database unavailable (circuit open)")
    except DB_UNAVAILABLE:
        return unavailable("database unavailable")
    raise HTTPException(status_code=500, detail="could not allocate a code")


@app.get("/{code}")
def redirect(code: str):
    def lookup():
        with engine.connect() as conn:
            return conn.execute(select(links.c.url).where(links.c.code == code)).first()

    try:
        # A read is idempotent, so one short jittered retry is safe for FAST failures
        # (connection reset, DB restarting). We do NOT retry timeouts: if the DB is slow,
        # retrying doubles the user's wait and the DB's load (retry amplification).
        row = retry(
            lambda: db_breaker.call(lambda: run_db(lookup, op="lookup_link"), failure_types=DB_UNAVAILABLE),
            retry_on=(OperationalError, InterfaceError),
            attempts=2,
            base=0.05,
            cap=0.2,
        )
    except (CircuitOpenError, *DB_UNAVAILABLE) as exc:
        url = stale.get(code)
        obs.annotate(db_error=type(exc).__name__, degraded=url is not None)
        if url is not None:  # graceful degradation: last known answer beats an error
            obs.STALE_SERVED.inc()
            return RedirectResponse(url, status_code=302, headers={"X-Snip-Degraded": "stale"})
        reason = "circuit open" if isinstance(exc, CircuitOpenError) else type(exc).__name__
        return unavailable(f"database unavailable ({reason})")

    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    stale.put(code, row.url)
    return RedirectResponse(row.url, status_code=302)
