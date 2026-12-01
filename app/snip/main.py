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
"""
import logging
import os
import secrets
import socket
import string
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, HttpUrl
from sqlalchemy import Column, DateTime, MetaData, String, Table, create_engine, func, insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from .resilience import CircuitBreaker, CircuitOpenError, StaleCache, retry

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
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
DB_UNAVAILABLE = (DBAPIError, PoolTimeoutError, DBCallTimeout)

# Bulkhead + client-side timeout. statement_timeout is enforced by the *server*, so it
# can't help when the server itself is frozen (try `docker compose pause db`): the
# socket just waits. Running DB calls on a small dedicated pool lets the request give
# up after DB_CALL_TIMEOUT_S, and caps how many threads a hung DB can ever tie up.
db_executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix="db")


def run_db(fn):
    submitted = time.monotonic()

    def guarded():
        # If this task waited in the queue past its deadline, the caller is gone: skip it.
        if time.monotonic() - submitted > DB_CALL_TIMEOUT_S:
            raise DBCallTimeout("expired in queue")
        return fn()

    future = db_executor.submit(guarded)
    try:
        return future.result(timeout=DB_CALL_TIMEOUT_S)
    except FutureTimeout:
        future.cancel()
        raise DBCallTimeout(f"no answer within {DB_CALL_TIMEOUT_S}s") from None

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


def ensure_schema() -> None:
    try:
        metadata.create_all(engine)  # fine for a demo; real systems use migrations
    except (IntegrityError, ProgrammingError):
        pass  # another replica created the table at the same moment


app = FastAPI(title="Snip")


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
    return response


def unavailable(detail: str) -> JSONResponse:
    # Fail fast with a hint for well-behaved clients, instead of hanging.
    return JSONResponse({"detail": detail}, status_code=503, headers={"Retry-After": RETRY_AFTER_S})


class CreateLink(BaseModel):
    url: HttpUrl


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
        db_breaker.call(lambda: run_db(_ping), failure_types=DB_UNAVAILABLE)
        db = "ok"
    except (CircuitOpenError, *DB_UNAVAILABLE):
        db = "unavailable"
    body = {"host": HOSTNAME, "db": db, "breaker": db_breaker.state, "degraded_mode": STALE_CACHE_SIZE > 0}
    return JSONResponse(body, status_code=200 if db == "ok" else 503)


def _ping() -> None:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


@app.post("/links", status_code=201)
def create_link(body: CreateLink):
    # NOT retried automatically: if the INSERT committed but the reply was lost, a retry
    # would create a second code. Making this safe needs an idempotency key (later topic).
    def insert_once(code: str) -> None:
        with engine.begin() as conn:
            conn.execute(insert(links).values(code=code, url=str(body.url)))

    for _ in range(5):  # collisions are astronomically rare, but handle them
        code = new_code()
        try:
            db_breaker.call(lambda: run_db(lambda: insert_once(code)), failure_types=DB_UNAVAILABLE)
        except IntegrityError:
            continue
        except CircuitOpenError:
            return unavailable("database unavailable (circuit open)")
        except DB_UNAVAILABLE:
            return unavailable("database unavailable")
        stale.put(code, str(body.url))
        return {"code": code, "short_url": f"/{code}", "url": str(body.url)}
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
            lambda: db_breaker.call(lambda: run_db(lookup), failure_types=DB_UNAVAILABLE),
            retry_on=(DBAPIError,),
            attempts=2,
            base=0.05,
            cap=0.2,
        )
    except (CircuitOpenError, *DB_UNAVAILABLE) as exc:
        url = stale.get(code)
        if url is not None:  # graceful degradation: last known answer beats an error
            return RedirectResponse(url, status_code=302, headers={"X-Snip-Degraded": "stale"})
        reason = "circuit open" if isinstance(exc, CircuitOpenError) else type(exc).__name__
        return unavailable(f"database unavailable ({reason})")

    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    stale.put(code, row.url)
    return RedirectResponse(row.url, status_code=302)
