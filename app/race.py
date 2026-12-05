"""Concurrency experiments for Topic 11 (Concurrency and Coordination).

Each experiment runs real concurrent transactions against Postgres, so you can see
races happen instead of taking them on faith:

  lost-update   N threads increment one counter. Compares a naive read-modify-write
                with an atomic UPDATE, SELECT ... FOR UPDATE, optimistic versioning
                and SERIALIZABLE isolation.
  check-act     N threads try to claim the same custom alias at the same instant,
                with "check, then insert" and with a unique constraint.
  fencing       A lease holder pauses past its lease, another client takes over,
                then the first one wakes up and writes. With and without a fencing token.
  idempotency   N clients send the same POST /links with the same Idempotency-Key
                to a running Snip (needs the API up; uses --base-url).

Usage:
  docker compose up -d db                     # or any Postgres you can reach
  python3 race.py lost-update --threads 16 --increments 200
  python3 race.py check-act --threads 32
  python3 race.py fencing
  python3 race.py idempotency --base-url http://localhost:8080 --threads 20

Set DATABASE_URL (default: the docker compose Postgres published on localhost:5432).
"""
import argparse
import json
import os
import random
import threading
import time
import urllib.error
import urllib.request
import uuid

import psycopg
from psycopg import errors

DSN = os.getenv("DATABASE_URL", "postgresql://snip:snip@localhost:5432/snip").replace("postgresql+psycopg", "postgresql")


def connect(**kw):
    return psycopg.connect(DSN, **kw)


def run_threads(n, target):
    """Start n threads that all begin at the same instant (a barrier), and wait for them."""
    barrier = threading.Barrier(n)
    results = [None] * n

    def wrapper(i):
        barrier.wait()
        results[i] = target(i)

    threads = [threading.Thread(target=wrapper, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


# --------------------------------------------------------------------------- lost update


def reset_counter(rows):
    with connect(autocommit=True) as c:
        c.execute("CREATE TABLE IF NOT EXISTS race_counter (id int PRIMARY KEY, n int NOT NULL, version int NOT NULL)")
        c.execute("TRUNCATE race_counter")
        c.execute("INSERT INTO race_counter SELECT g, 0, 0 FROM generate_series(1, %s) g", (rows,))


def inc_naive(conn, row):
    # Read-modify-write in application code. Two transactions can read the same value,
    # both add one, and the second write silently overwrites the first.
    with conn.transaction():
        (n,) = conn.execute("SELECT n FROM race_counter WHERE id = %(id)s", {"id": row}).fetchone()
        conn.execute("UPDATE race_counter SET n = %(n)s WHERE id = %(id)s", {"n": n + 1, "id": row})
    return 0


def inc_atomic(conn, row):
    # The database does the read-modify-write under its own row lock.
    conn.execute("UPDATE race_counter SET n = n + 1 WHERE id = %(id)s", {"id": row})
    conn.commit()
    return 0


def inc_for_update(conn, row):
    # Pessimistic: lock the row when reading it; other writers queue behind us.
    with conn.transaction():
        (n,) = conn.execute("SELECT n FROM race_counter WHERE id = %(id)s FOR UPDATE", {"id": row}).fetchone()
        conn.execute("UPDATE race_counter SET n = %(n)s WHERE id = %(id)s", {"n": n + 1, "id": row})
    return 0


def inc_optimistic(conn, row):
    # Optimistic: no lock. Write only if nobody changed the row since we read it
    # (compare-and-set on a version column). Otherwise re-read and try again.
    retries = 0
    while True:
        with conn.transaction():
            n, v = conn.execute("SELECT n, version FROM race_counter WHERE id = %(id)s", {"id": row}).fetchone()
            cur = conn.execute(
                "UPDATE race_counter SET n = %(n)s, version = version + 1 WHERE id = %(id)s AND version = %(v)s",
                {"n": n + 1, "v": v, "id": row},
            )
        if cur.rowcount == 1:
            return retries
        retries += 1


def inc_serializable(conn, row):
    # The naive code, unchanged, but under SERIALIZABLE isolation: the database detects
    # the conflict and aborts one transaction, which the application must retry.
    retries = 0
    while True:
        try:
            with conn.transaction():
                conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                (n,) = conn.execute("SELECT n FROM race_counter WHERE id = %(id)s", {"id": row}).fetchone()
                conn.execute("UPDATE race_counter SET n = %(n)s WHERE id = %(id)s", {"n": n + 1, "id": row})
            return retries
        except errors.SerializationFailure:
            retries += 1


STRATEGIES = {
    "naive read-modify-write": inc_naive,
    "atomic UPDATE n = n + 1": inc_atomic,
    "pessimistic FOR UPDATE": inc_for_update,
    "optimistic version CAS": inc_optimistic,
    "SERIALIZABLE + retry": inc_serializable,
}


def lost_update(args):
    expected = args.threads * args.increments
    print(f"{args.threads} threads x {args.increments} increments = {expected} expected,"
          f" spread over {args.rows} row(s)\n")
    print(f"{'strategy':<26} {'final':>7} {'lost':>6} {'retries':>8} {'incr/s':>8}")
    for name, fn in STRATEGIES.items():
        reset_counter(args.rows)

        def worker(_):
            retries = 0
            rng = random.Random()
            with connect() as conn:
                for _ in range(args.increments):
                    retries += fn(conn, rng.randint(1, args.rows))
            return retries

        start = time.perf_counter()
        retries = sum(run_threads(args.threads, worker))
        elapsed = time.perf_counter() - start
        with connect() as c:
            (final,) = c.execute("SELECT sum(n) FROM race_counter").fetchone()
        print(f"{name:<26} {final:>7} {expected - final:>6} {retries:>8} {expected / elapsed:>8.0f}")


# --------------------------------------------------------------------------- check-then-act


def check_act(args):
    with connect(autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS race_alias_plain, race_alias_unique")
        c.execute("CREATE TABLE race_alias_plain (alias text NOT NULL, owner int NOT NULL)")
        c.execute("CREATE TABLE race_alias_unique (alias text PRIMARY KEY, owner int NOT NULL)")

    def check_then_insert(i):
        with connect() as conn:
            with conn.transaction():
                taken = conn.execute("SELECT 1 FROM race_alias_plain WHERE alias = 'launch'").fetchone()
                if taken:
                    return False
                conn.execute("INSERT INTO race_alias_plain VALUES ('launch', %s)", (i,))
                return True

    def insert_with_constraint(i):
        with connect() as conn:
            try:
                with conn.transaction():
                    conn.execute("INSERT INTO race_alias_unique VALUES ('launch', %s)", (i,))
                return True
            except errors.UniqueViolation:
                return False

    print(f"{args.threads} clients claim the alias 'launch' at the same instant, {args.rounds} rounds\n")
    for name, fn, table in [
        ("check, then insert", check_then_insert, "race_alias_plain"),
        ("unique constraint", insert_with_constraint, "race_alias_unique"),
    ]:
        winners_per_round = []
        for _ in range(args.rounds):
            with connect(autocommit=True) as c:
                c.execute(f"TRUNCATE {table}")
            winners_per_round.append(sum(run_threads(args.threads, fn)))
        worst = max(winners_per_round)
        avg = sum(winners_per_round) / len(winners_per_round)
        print(f"{name:<20} clients told 'it's yours': avg {avg:.1f}, worst {worst}  (correct answer: 1)")


# --------------------------------------------------------------------------- fencing tokens


def fencing(_args):
    """A lease ("lock with a timeout") stored in Postgres, and a storage table that
    either ignores or checks the fencing token. The pause is simulated, so the
    outcome is deterministic: the point is the *sequence*, which real GC pauses,
    VM migrations and network delays produce in production."""
    with connect(autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS race_lease, race_file")
        c.execute(
            "CREATE TABLE race_lease (name text PRIMARY KEY, holder text, token bigint NOT NULL, expires_at timestamptz)"
        )
        c.execute("INSERT INTO race_lease VALUES ('report', NULL, 0, NULL)")
        c.execute("CREATE TABLE race_file (name text PRIMARY KEY, body text, last_token bigint NOT NULL)")

    def acquire(holder, ttl_s):
        # Grant the lease only if it is free or expired. Each grant increments the token:
        # the token is the fencing token, a number that only ever goes up.
        with connect(autocommit=True) as c:
            row = c.execute(
                """UPDATE race_lease SET holder = %s, token = token + 1,
                       expires_at = now() + make_interval(secs => %s)
                   WHERE name = 'report' AND (expires_at IS NULL OR expires_at < now())
                   RETURNING token""",
                (holder, ttl_s),
            ).fetchone()
        return row[0] if row else None

    def write(body, token, check_token):
        with connect(autocommit=True) as c:
            if not check_token:
                c.execute(
                    """INSERT INTO race_file VALUES ('report', %s, %s)
                       ON CONFLICT (name) DO UPDATE SET body = EXCLUDED.body, last_token = EXCLUDED.last_token""",
                    (body, token),
                )
                return True
            # The storage itself rejects any write carrying an older token than one it has seen.
            cur = c.execute(
                """INSERT INTO race_file VALUES ('report', %s, %s)
                   ON CONFLICT (name) DO UPDATE SET body = EXCLUDED.body, last_token = EXCLUDED.last_token
                   WHERE race_file.last_token <= EXCLUDED.last_token""",
                (body, token),
            )
            return cur.rowcount == 1

    for check in (False, True):
        with connect(autocommit=True) as c:
            c.execute("UPDATE race_lease SET holder = NULL, token = 0, expires_at = NULL")
            c.execute("TRUNCATE race_file")
        label = "WITH fencing token" if check else "WITHOUT fencing token"
        print(f"--- {label}")
        a = acquire("worker-A", 1)
        print(f"  worker-A acquires the lease (1 s TTL), token {a}")
        print("  worker-A pauses for 1.5 s (think: a GC pause or a VM live migration)")
        time.sleep(1.5)
        b = acquire("worker-B", 10)
        print(f"  lease expired; worker-B acquires it, token {b}")
        print(f"  worker-B writes 'report v2 by B' -> accepted={write('report v2 by B', b, check)}")
        print(f"  worker-A wakes up, still believes it holds the lease, and writes 'report v1 by A'"
              f" -> accepted={write('report v1 by A', a, check)}")
        with connect() as c:
            body, tok = c.execute("SELECT body, last_token FROM race_file WHERE name = 'report'").fetchone()
        print(f"  final file: {body!r} (token {tok})\n")


# --------------------------------------------------------------------------- idempotency over HTTP


def idempotency(args):
    key = str(uuid.uuid4())
    payload = json.dumps({"url": "https://example.com/launch"}).encode()

    def post(i):
        req = urllib.request.Request(
            f"{args.base_url}/links",
            data=payload,
            method="POST",
            headers={"content-type": "application/json", **({"Idempotency-Key": key} if args.key else {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())["code"], r.headers.get("Idempotent-Replayed")
        except urllib.error.HTTPError as e:
            return e.code, None, None

    results = run_threads(args.threads, post)
    codes = {code for _, code, _ in results if code}
    statuses = {}
    for status, _, replayed in results:
        k = f"{status}{' (replayed)' if replayed else ''}"
        statuses[k] = statuses.get(k, 0) + 1
    with_key = f"the same Idempotency-Key {key[:8]}…" if args.key else "NO Idempotency-Key"
    print(f"{args.threads} identical POST /links sent at once with {with_key}")
    print(f"  responses: {statuses}")
    print(f"  distinct short codes created: {len(codes)}  (a retried create should make exactly 1)")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("lost-update")
    s.add_argument("--threads", type=int, default=16)
    s.add_argument("--increments", type=int, default=200)
    s.add_argument("--rows", type=int, default=1, help="spread increments over N rows (less contention)")
    s = sub.add_parser("check-act")
    s.add_argument("--threads", type=int, default=32)
    s.add_argument("--rounds", type=int, default=20)
    sub.add_parser("fencing")
    s = sub.add_parser("idempotency")
    s.add_argument("--base-url", default="http://localhost:8080")
    s.add_argument("--threads", type=int, default=20)
    s.add_argument("--no-key", dest="key", action="store_false", help="send without the header, to compare")
    args = p.parse_args()
    {"lost-update": lost_update, "check-act": check_act, "fencing": fencing, "idempotency": idempotency}[args.cmd](args)


if __name__ == "__main__":
    main()
