# 11. Concurrency and Coordination

> **Concurrency** is many things happening at overlapping times against shared state. **Coordination** is how independent actors (threads, processes, servers) agree on who may do what, and in which order, when they can't see each other's memory, can't trust each other's clocks, and can pause or vanish at any moment.

Scalability (Topic 02) gave Snip many replicas. Availability (Topic 03) taught them to retry. Both made the system **more concurrent**: more copies of the code running at once, and more copies of the same request in flight. This topic asks the question that follows: **"what happens when two of them touch the same thing at the same time?"** Most answers are a bug that passes every test, loses 0.7% of updates in production, and is impossible to reproduce on a laptop.

**After this topic you should be able to:**
- Name the shapes of a race (lost update, check-then-act, write skew, duplicate execution) and spot them in a design.
- Pick between atomic operations, pessimistic locks, optimistic concurrency, and stronger isolation, and say what each costs, with measured numbers.
- Explain isolation levels by the anomalies they allow, including why Postgres's default allows lost updates.
- Explain why a distributed lock is really a **lease**, why a lease alone is unsafe, and how **fencing tokens** fix it.
- Describe leader election, split brain, epochs/terms, and why "exactly one leader" can't be guaranteed.
- Explain consensus at whiteboard level: what problem it solves, majority quorums, Raft's terms and log, FLP, and what consensus costs in latency.
- Design **idempotent** APIs and consumers, and explain why "exactly-once" means at-least-once plus deduplication.
- Explain **two-phase commit**, why it blocks, and when to use **sagas** with compensations and a **transactional outbox** instead.
- Avoid coordination where you can: partitioning, single writers, commutative operations.
- Tell the stories of real concurrency failures at AWS, Flexcoin, Poloniex, Starbucks and Cloudflare, and Jepsen's finding that etcd locks don't guarantee mutual exclusion.

---

## Table of contents
1. [Concept in depth](#1-concept-in-depth)
2. [Factors to consider](#2-factors-to-consider)
3. [Real products](#3-real-products)
4. [Production incidents](#4-production-incidents)
5. [Interview angle](#5-interview-angle)
6. [Build piece: Snip stage 11](#6-build-piece-snip-stage-11)
7. [Sources and further reading](#7-sources-and-further-reading)

### The books and papers this topic draws on

| Book / paper | What we take from it |
|---|---|
| **Martin Kleppmann, *Designing Data-Intensive Applications* (O'Reilly 2017)**, ch. 7, 8, 9 | Race anomalies and isolation levels; process pauses, unreliable clocks and fencing tokens; linearizability, total order and consensus |
| **Maurice Herlihy and Nir Shavit, *The Art of Multiprocessor Programming* (2nd ed., 2020)** | Mutual exclusion, locks, atomics and compare-and-set inside one machine |
| **Leslie Lamport, "Time, Clocks, and the Ordering of Events in a Distributed System" (CACM 1978)** | Happens-before and logical clocks: ordering without a shared clock |
| **Cary Gray and David Cheriton, "Leases" (SOSP 1989)** | A lock with a time limit, and why time limits are the price of tolerating crashes |
| **Fischer, Lynch and Paterson, "Impossibility of Distributed Consensus with One Faulty Process" (JACM 1985)** | FLP: why every real consensus protocol leans on timeouts |
| **Mike Burrows, "The Chubby lock service for loosely-coupled distributed systems" (OSDI 2006)** | Coarse-grained locks, leader election in practice, sequencers (fencing) |
| **Diego Ongaro and John Ousterhout, "In Search of an Understandable Consensus Algorithm" (Raft, USENIX ATC 2014)** | Terms, leader election and log replication you can explain in an interview |
| **Hunt, Konar, Junqueira, Reed, "ZooKeeper: Wait-free coordination for Internet-scale systems" (USENIX ATC 2010)** | Coordination as a service: ephemeral and sequential nodes, watches, recipes |
| **Hector Garcia-Molina and Kenneth Salem, "Sagas" (SIGMOD 1987)** | Long-running operations as local transactions plus compensations, instead of one distributed transaction |
| **Jim Gray and Leslie Lamport, "Consensus on Transaction Commit" (ACM TODS 2006)** | Why 2PC blocks, and how replicating the coordinator with consensus fixes it |
| **Bailis et al., "Coordination Avoidance in Database Systems" (VLDB 2015)** | When you can skip coordination entirely and stay correct |

---

## 1. Concept in depth

### 1.1 What a race is, and why scaling out creates them

A **race condition** is a bug where the result depends on the *timing* of operations that nobody ordered. Each operation is correct on its own; the bug lives in the gaps between them.

Three ingredients are always present:

1. **Shared mutable state:** a row, a file, a counter, a DNS record, a bank balance.
2. **Concurrent actors:** threads in one process, worker processes, replicas, retries of the same request, background jobs, humans double-clicking.
3. **A multi-step operation** that assumes nothing changed between its steps: read then write, check then act.

Remove any one and the race is gone. That gives the three families of fixes you'll see throughout this topic:

| Remove... | Technique | Example |
|---|---|---|
| The **multi-step** gap | Make it one atomic step | `UPDATE ... SET n = n + 1`, compare-and-set, `INSERT` guarded by a unique constraint |
| The **concurrency** | Serialize the actors | A lock, a lease, a single leader, one consumer per partition |
| The **shared mutable** state | Don't share, or don't mutate | Partition by key, append-only events, immutable data, commutative counters (CRDTs) |

Why this topic follows scalability and availability: **every technique in those topics adds concurrency.** N stateless replicas run the same code at the same moment (Topic 02). Retries and failover create duplicate copies of requests and, briefly, duplicate copies of leaders (Topic 03). A single-process app with one thread gets away with code that a three-replica deployment will break.

> **Concurrency vs parallelism.** Concurrency is about *structure*: several tasks in progress whose steps interleave. Parallelism is about *execution*: steps literally running at the same instant on different cores. A single-core machine has concurrency without parallelism, and still has races, because the scheduler can switch tasks between any two steps.

### 1.2 The shapes of a race

Nearly every race you'll meet is one of these. Learn to name them; interviewers reward the vocabulary (DDIA ch. 7).

| Shape | What happens | Classic example | Typical fix |
|---|---|---|---|
| **Lost update** | Two read-modify-write cycles interleave; the second write overwrites the first | Two "like" clicks both read 41 and both write 42 | Atomic update, `FOR UPDATE`, optimistic version check |
| **Check-then-act (TOCTOU)** | A decision is based on a check that's stale by the time you act | Two users both see alias `launch` is free and both claim it | Unique constraint, conditional write, lock around check+act |
| **Write skew** | Two transactions read the *same* data, then write *different* rows, and together break an invariant neither broke alone | Two on-call doctors each see "another doctor is on call" and both go off call (DDIA) | `SERIALIZABLE`, lock the rows you *read*, materialise the conflict |
| **Double spend / overdraft** | Check-then-act on a balance | Two withdrawals of $100 from a $100 balance both pass the check | Atomic conditional update (`... WHERE balance >= 100`), row lock |
| **Duplicate execution** | The same logical request runs twice (retry after a lost reply, double-click, redelivered message) | A payment charged twice | Idempotency keys, dedup tables, natural idempotency |
| **Stale writer** | An actor that *was* allowed to write keeps writing after it lost the right | A paused lease holder overwrites the new holder's work | Fencing tokens, epochs, conditional writes |
| **Dirty / stale read** | You act on data that's uncommitted, rolled back, or out of date | Reading a replica that lags (Topic 05) | Isolation levels, read-your-writes, versions |

The lost update, drawn out:

```mermaid
sequenceDiagram
    participant A as Request A
    participant DB as Database (n = 41)
    participant B as Request B
    A->>DB: SELECT n  → 41
    B->>DB: SELECT n  → 41
    A->>DB: UPDATE n = 42
    B->>DB: UPDATE n = 42
    Note over DB: two increments, n = 42.<br/>One update silently lost.<br/>No error anywhere.
```

Note what's missing from the diagram: **an error.** Races don't crash. They produce plausible wrong answers, which is why they survive testing and reach production.

### 1.3 Inside one process: atomics, mutexes and their failure modes

Distributed coordination reuses ideas from single-machine concurrency, so know the basics (Herlihy & Shavit).

- **Atomic instructions.** Hardware gives you operations that can't be interrupted halfway: atomic increment, and **compare-and-set (CAS)**: "set x to new *only if* x still equals expected; tell me whether it worked." CAS is the root of every optimistic technique in this topic, from lock-free queues to `UPDATE ... WHERE version = 7` to DynamoDB conditional writes.
- **Mutex (lock).** Only one thread inside the critical section at a time. Simple, but it **serialises** the section, so by Amdahl's law (Topic 02) the locked fraction caps your speed-up no matter how many cores you add.
- **Read-write lock.** Many readers or one writer. Helps read-heavy state; writers can starve.
- **Semaphore.** At most N holders: a bulkhead (Topic 03) is a semaphore.

What goes wrong with locks:

| Failure | Mechanism | Defence |
|---|---|---|
| **Deadlock** | A holds lock 1 and waits for lock 2; B holds lock 2 and waits for lock 1. Needs all four Coffman conditions: mutual exclusion, hold-and-wait, no preemption, circular wait | Always acquire locks in one global order (break circular wait); lock timeouts; databases detect cycles and abort one transaction |
| **Livelock** | Everyone backs off and retries in lockstep, forever | Randomised backoff (jitter, Topic 03) |
| **Starvation** | One actor never gets the lock | Fair (FIFO) locks |
| **Priority inversion** | A low-priority task holds a lock a high-priority task needs, and medium-priority tasks starve the low one | Priority inheritance. NASA's Mars Pathfinder kept resetting in 1997 for exactly this reason until engineers enabled priority inheritance on a mutex remotely [22] |
| **Convoys / contention** | Every request queues behind one hot lock; throughput collapses to 1 / (lock hold time) | Shorter critical sections, finer-grained locks, sharded state, no lock at all |

The last row is the one that matters most in system design. A lock held for 1 ms caps that resource at **1,000 operations per second**, whatever the hardware. Section 1.5 measures this on a Postgres row.

> **In Python:** the GIL makes single bytecodes atomic, *not* your read-modify-write. `counter += 1` is several bytecodes, so it can lose updates across threads. Snip runs 2 worker processes per replica × N replicas anyway, so in-process locks protect nothing that's shared; only the database (or another shared service) can.

### 1.4 Inside one database: isolation levels and the four ways to stop a lost update

The database is where most application races should be solved, because it's the one place every replica shares. Two tools: **isolation levels** (what the database promises automatically) and **explicit techniques** (what you ask for).

#### Isolation levels are defined by the anomalies they allow

The SQL standard names levels; what matters is which anomalies each one actually prevents *in your database*. For Postgres (other databases differ: MySQL's REPEATABLE READ is not snapshot isolation in the same way, Oracle's "SERIALIZABLE" is snapshot isolation):

| Level (Postgres) | Dirty read | Non-repeatable read | Lost update | Write skew / phantoms | How |
|---|---|---|---|---|---|
| **READ COMMITTED** (Postgres default) | Prevented | **Allowed** | **Allowed** for app-side read-modify-write | **Allowed** | Each *statement* sees a fresh snapshot |
| **REPEATABLE READ** (snapshot isolation) | Prevented | Prevented | Prevented: the second writer gets a serialization error | **Allowed** | One snapshot per transaction; first committer wins |
| **SERIALIZABLE** (SSI) | Prevented | Prevented | Prevented | Prevented | Snapshot isolation + tracking of read/write dependencies; aborts a transaction that could produce a non-serial result [12] |

Two things people get wrong in interviews:

1. **"I'm in a transaction, so I'm safe."** At READ COMMITTED, a transaction that does `SELECT n` then `UPDATE ... SET n = <value from app>` loses updates. The transaction gives you atomicity (all or nothing), not isolation from concurrent writers. Section 1.5 shows 92% of increments lost *inside transactions*.
2. **"SERIALIZABLE is free correctness."** It is correct, but it **aborts** transactions on conflict and you **must retry** them. Under contention that's a lot of retries (§1.5), and every retry is wasted work.

#### The four fixes for a read-modify-write, in order of preference

```mermaid
flowchart TD
    Q{Can the database do<br/>the whole change in one statement?}
    Q -- yes --> A["1. Atomic update<br/>UPDATE ... SET n = n + 1<br/>UPDATE ... SET bal = bal - 100 WHERE bal >= 100"]
    Q -- no --> C{Is contention on the<br/>same rows high?}
    C -- "high" --> P["2. Pessimistic: SELECT ... FOR UPDATE<br/>lock the row while you think"]
    C -- "low" --> O["3. Optimistic: version column + CAS<br/>UPDATE ... WHERE version = v; retry on 0 rows"]
    Q -- "invariant spans<br/>many rows" --> S["4. SERIALIZABLE + retry loop<br/>(or materialise the conflict as one row to lock)"]
```

1. **Atomic operations.** The database does the read, modify and write under its own short row lock. Fastest, simplest, no retries. Use whenever the change fits in one statement. The **conditional** form is how you stop overdrafts: `UPDATE accounts SET balance = balance - 100 WHERE id = 7 AND balance >= 100`, then check that one row was affected.
2. **Pessimistic locking: `SELECT ... FOR UPDATE`.** "I'm going to change this; everyone else wait." Correct whatever the logic in between, but other writers queue, the lock is held across a network round trip to your app, and you can deadlock if two transactions lock rows in different orders. Keep the transaction short and never call another service while holding it.
3. **Optimistic concurrency control (OCC).** Read the row with a `version` (or `updated_at`, or ETag). Write with `WHERE version = <what I read>`. Zero rows affected means someone else got there first: re-read and retry, or report a conflict to the user. No locks held while you think, so it's ideal when conflicts are rare, and it works across slow user interactions ("someone else edited this document"). Under heavy contention it degenerates into a retry storm.
4. **Stronger isolation.** Let the database find conflicts for you (SERIALIZABLE), at the cost of aborts and retries. The best fit for **write skew**, where the conflicting transactions write *different* rows and there's no single row to lock. If you can't use SERIALIZABLE, **materialise the conflict**: create a row that represents the thing being contended (a "shift" row, a "room-night" row) and lock that.

Useful Postgres extras:
- **`SELECT ... FOR UPDATE SKIP LOCKED`** turns a table into a work queue: each worker grabs rows nobody else has locked, so workers never block each other.
- **Advisory locks** (`pg_advisory_xact_lock(key)`) lock an arbitrary number rather than a row: handy for "only one migration at a time".
- **Unique constraints and exclusion constraints** are concurrency control you get for free: the index enforces "at most one" even when two inserts race (§1.5, second experiment).

### 1.5 Measured: the same race, five fixes

We ran `app/race.py` (§6) against Postgres 16 on a 4-vCPU cloud VM: 16 threads, 200 increments each, 3,200 expected. Every strategy runs inside a transaction; only the first one is wrong.

**One hot row (maximum contention):**

| Strategy | Final count | Lost updates | Retries | Increments/s |
|---|---|---|---|---|
| Naive read-modify-write (READ COMMITTED) | 235 | **2,965 (93%)** | 0 | 1,939 |
| Atomic `UPDATE n = n + 1` | 3,200 | 0 | 0 | **1,906** |
| Pessimistic `SELECT ... FOR UPDATE` | 3,200 | 0 | 0 | 1,443 |
| Optimistic version CAS | 3,200 | 0 | **22,124** | 286 |
| SERIALIZABLE + retry | 3,200 | 0 | **18,779** | 151 |

**The same work spread over 1,000 rows (low contention):**

| Strategy | Final count | Lost updates | Retries | Increments/s |
|---|---|---|---|---|
| Naive read-modify-write | 3,177 | **23 (0.7%)** | 0 | 1,406 |
| Atomic `UPDATE n = n + 1` | 3,200 | 0 | 0 | **2,073** |
| Pessimistic `FOR UPDATE` | 3,200 | 0 | 0 | 1,388 |
| Optimistic version CAS | 3,200 | 0 | 25 | 1,422 |
| SERIALIZABLE + retry | 3,200 | 0 | 237 | 1,155 |

What the numbers teach:

- **The naive version is fastest and wrong.** Under contention it's obviously wrong (93% lost). Under low contention it's *subtly* wrong: 0.7% lost, the kind of bug that shows up as "the numbers are a bit off" months later. This is why races survive code review and tests.
- **Atomic updates win both ways.** Correct, no retries, highest throughput. Prefer them whenever the change fits in one statement.
- **One hot row has a hard ceiling.** Even the best strategy did ~1,900 updates/s on one row: each update holds the row lock until its commit, so the row behaves like a single-server queue (Topic 04 §1.5). More replicas can't raise that ceiling. Only spreading the writes can (sharded counters, batching, §1.12).
- **Optimistic concurrency is great at low contention and terrible at high contention.** With 1,000 rows it matched pessimistic locking with 25 retries. On one row each success cost ~7 failed attempts and throughput fell 5×. Pick OCC when conflicts are rare.
- **SERIALIZABLE is correct by default but pays in aborts.** Even spread over 1,000 rows it aborted 237 times, more than OCC, because Postgres tracks reads at page granularity and some conflicts are false positives [12]. Keep the retry loop and keep transactions small.

The second experiment is check-then-act: 32 clients try to claim the alias `launch` at the same instant, 20 rounds.

| Approach | Clients told "it's yours" (avg per round) | Worst round | Correct |
|---|---|---|---|
| `SELECT` to check, then `INSERT` (in a transaction) | **8.6** | **23** | 1 |
| `INSERT` guarded by a unique constraint | 1.0 | 1 | 1 |

The check-then-insert version handed the same alias to 23 different users in one round. The unique constraint can't be raced, because the index itself serialises the inserts. **Let the database enforce "at most one" instead of checking first.**

### 1.6 Across machines: why distributed coordination is harder

On one machine, a lock works because every thread shares memory, a clock, and fate (if the machine dies, everyone dies). Across machines you lose all three (DDIA ch. 8):

| Lost guarantee | Consequence | Real cause |
|---|---|---|
| **Shared memory** | You learn about others only through messages, which can be delayed, lost, duplicated or reordered | Network queues, retransmits, partitions |
| **A shared clock** | You can't order events by timestamp: clocks drift and jump (NTP steps, leap seconds, VM pauses) | A clock 50 ms fast makes its writes "win" last-write-wins conflicts they should lose |
| **Shared fate** | Partial failure: one node is dead, slow or partitioned, and the others can't tell which | A timeout tells you "no answer yet", never "it didn't happen" |

And one more, the one that breaks most distributed locks: **a process can pause at any point, for any length of time, without knowing it paused.** Stop-the-world GC (DDIA cites pauses of minutes), a VM live-migrated or descheduled by the hypervisor, a laptop lid, `SIGSTOP`, page faults to a swapped-out page, a slow disk on a synchronous log write. After the pause, the process continues the next line of code as if no time passed.

Two ideas give you order without a shared clock:

- **Happens-before and logical clocks (Lamport 1978).** If A sent a message that B received, A happened before B. A Lamport clock is a counter: increment on every event, and on receive set it to `max(local, received) + 1`. It gives an order consistent with causality without wall time. Vector clocks extend this to detect *concurrent* (unordered) events, which is how Dynamo-style stores spot conflicting writes (Topic 05).
- **Monotonic numbers from a single authority.** A consensus system's log index, a database sequence, an etcd revision, a Raft term. One authority hands out ever-increasing numbers, so "bigger number = later" is true by construction. This is what fencing tokens (§1.7) and epochs (§1.8) are.

> **Rule:** use wall-clock time for humans and for timeouts measured on *one* machine's monotonic clock; never use it to decide which of two machines' writes came first. Amazon's leader election guidance says the same: "distributed systems only use time for human consumption" [15].

### 1.7 Distributed locks, leases and fencing tokens

#### A distributed lock is really a lease

A lock that never expires is useless across machines: if the holder crashes, nobody can ever acquire it again. So every practical distributed lock has a **timeout**: a **lease** (Gray & Cheriton 1989). "You hold this for 10 seconds; renew before then or lose it."

The timeout is exactly what makes it unsafe:

```mermaid
sequenceDiagram
    participant A as Client A
    participant L as Lock service
    participant B as Client B
    participant S as Storage
    A->>L: acquire  → granted, lease 10 s
    Note over A: GC pause / VM migration<br/>15 seconds, A doesn't know
    Note over L: lease expires
    B->>L: acquire  → granted
    B->>S: write v2
    Note over A: wakes up, still "holds" the lock
    A->>S: write v1   ← overwrites B. Storage can't tell.
```

There's no check A could run to prevent this. A can verify its lease, then pause between the check and the write. Any "check, then act" across a pause is the TOCTOU race again, and the pause can be arbitrarily long.

#### Fencing tokens: make the storage do the checking

Kleppmann's fix [7] (and Chubby's "sequencers" before it [10]): every time the lock service grants the lock, it returns a **number that only ever increases**. The client sends that number with every write. **The storage remembers the highest token it has seen and rejects anything lower.**

```mermaid
sequenceDiagram
    participant A as Client A
    participant L as Lock service
    participant B as Client B
    participant S as Storage (max token = 0)
    A->>L: acquire  → token 33
    Note over A: long pause
    B->>L: acquire  → token 34
    B->>S: write(v2, token 34)  ✓ max = 34
    A->>S: write(v1, token 33)  ✗ rejected: 33 < 34
```

We ran this sequence for real (§6, `race.py fencing`): without the token check, the paused worker's write landed and the final file was the stale `report v1 by A`; with the check, it was rejected and `report v2 by B` survived.

Where tokens come from:

| System | Fencing token |
|---|---|
| ZooKeeper | The znode's `zxid` or the lock node's sequence number |
| etcd | The lock key's revision (Jepsen recommends exactly this [6]) |
| Chubby | The **sequencer**: lock name, mode and lock generation number; servers call `CheckSequencer` [10] |
| Kafka | Controller epoch, partition leader epoch, producer epoch (§3.3) |
| A plain database | A sequence, or a `token = token + 1 ... RETURNING token` on the lease row (what `race.py` does) |

The catch: **the protected resource must participate.** If you're writing to a system that can't check a token (an email provider, a third-party API, a file on S3 without conditional writes), fencing isn't available, and you fall back to idempotency (§1.10) or accept the risk.

#### Efficiency locks vs correctness locks

Kleppmann's most useful distinction [7]:

| | **Efficiency lock** | **Correctness lock** |
|---|---|---|
| Purpose | Avoid doing the same work twice (cost) | Prevent corrupt state (safety) |
| If it fails | Some duplicated work, an extra email, a wasted CPU minute | Lost data, double charges, corrupted files |
| Good enough | A single Redis `SET key value NX PX 30000` | A consensus-backed lease **plus** fencing tokens checked by the resource, or a design without the lock |

The **Redlock debate** (2016) is this distinction in public: Redis's Redlock algorithm acquires a lock on a majority of independent Redis nodes. Kleppmann argued it's too heavy for an efficiency lock and unsafe for a correctness lock because it relies on timing assumptions (bounded pauses, bounded clock drift) and produces no fencing token [7]. Salvatore Sanfilippo (antirez) replied that the timing assumptions are reasonable in practice [8]. In an interview, the safe position is: **use a lock for efficiency, and make correctness come from the data layer** (constraints, conditional writes, fencing, idempotency). Jepsen reached the same conclusion about etcd locks four years later (§4.4).

Practical lease rules:
- Lease TTL ≫ expected pause and network delay, but short enough that failover isn't painful. Typical: 10–30 s.
- Renew at about a third of the TTL. Amazon's guidance: don't renew from a background thread that keeps the lease alive while the worker thread is stuck [15].
- Check remaining lease time before each side effect, and stop work if it's nearly gone. This shrinks the window; only fencing closes it.
- Measure lease time on the **holder's** monotonic clock from *before* it sent the acquire request, so the holder errs toward thinking it expired early.

### 1.8 Leader election

Many systems want **one** actor to do something: one primary database accepting writes, one scheduler running cron jobs, one controller assigning partitions. A single writer avoids most races by design. Leader election is how the actors choose it, and choose again when it dies.

How it's done in practice:

1. **Lease in a strongly consistent store.** Candidates race to create or update a lease record with a conditional write (ZooKeeper ephemeral node, etcd lease, a Kubernetes `Lease` object, a DynamoDB item with a condition). The winner is leader until it stops renewing. This is the most common approach at Amazon [15] and in Kubernetes (§3.2).
2. **Built into a consensus protocol.** Raft and Multi-Paxos elect a leader as part of replicating their log (§1.9). Systems like etcd, Consul, CockroachDB and Kafka's KRaft use this.
3. **Bully / ring algorithms** from textbooks. Rarely used directly in production because they assume reliable failure detection.

#### Split brain, and why "exactly one leader" is impossible

A network partition, or a leader pausing past its lease, can leave **two nodes that both believe they're leader**. If both accept writes, the data diverges: **split brain**. Amazon puts it bluntly: "it's not possible to guarantee that there is exactly one leader in the system"; during failures there may be zero or two [15]. What you *can* guarantee:

- **At most one leader *per term*.** Every election produces a higher **term / epoch / generation** number. A leader includes its term in everything it sends.
- **Followers and storage reject the old term.** That's a fencing token by another name. A deposed leader that wakes up gets refused and steps down.
- **A majority quorum.** A leader needs votes from a majority, and two majorities always overlap, so two leaders can't be elected in the same term. A minority partition can't elect anyone, so it stops accepting writes instead of splitting the brain.

```mermaid
flowchart LR
    subgraph Majority["Partition 1: 3 of 5 nodes"]
        N1[node 1<br/>new leader, term 8]
        N2[node 2]
        N3[node 3]
    end
    subgraph Minority["Partition 2: 2 of 5 nodes"]
        N4[node 4<br/>old leader, term 7]
        N5[node 5]
    end
    C[Client] -- "write" --> N4
    N4 -. "can't reach a majority:<br/>write never commits" .-> N5
```

Failover is where most real split-brain stories come from: GitHub's 43-second partition in 2018 led to writes in two data centres that had to be reconciled by hand (Topic 03 §4.2).

#### Avoid electing a leader if you can

Amazon's guidance is to "carefully consider other options before implementing leader election" [15]: idempotent operations that can safely run twice, optimistic locking, a workflow service, or **many small leaders** (one per shard, as in DynamoDB, EBS and EFS) so a leadership change affects a small slice of the system.

### 1.9 Consensus, at whiteboard depth

**Consensus** is getting several nodes to agree on a value (and, repeated, on a sequence of values: a log) despite some of them crashing and the network misbehaving. Formally (DDIA ch. 9):

- **Agreement:** no two nodes decide differently.
- **Integrity:** no node decides twice.
- **Validity:** a decided value was proposed by someone.
- **Termination:** every node that doesn't crash eventually decides.

Leader election, distributed locks, atomic commit, linearizable compare-and-set and total-order broadcast are all **equivalent** to consensus: solve one and you can build the others. That's why systems don't solve it themselves; they use a consensus service (ZooKeeper, etcd, Consul) or a database built on one.

#### Key results and numbers

| Result | What it says | Why it matters |
|---|---|---|
| **Majority quorum: 2f + 1 nodes tolerate f crash failures** | 3 nodes survive 1 failure; 5 survive 2 | Clusters are 3 or 5 nodes. 4 nodes tolerate no more failures than 3, and 6 no more than 5 |
| **FLP impossibility (1985)** | In a fully asynchronous system, no deterministic protocol can guarantee consensus terminates if even one node may crash | Every real protocol uses **timeouts**: it's always safe, and makes progress when the network behaves |
| **Byzantine fault tolerance: 3f + 1 nodes for f liars** | Tolerating nodes that lie or misbehave costs far more | Datacenter systems assume crash faults only; blockchains pay for BFT |
| **Cost per decision** | One round trip from the leader to a majority, plus a durable disk write on each | Same region: about a millisecond. Across regions: 50–150 ms per write (Topic 04 §1.4) |

#### Raft in five sentences

Raft [13] was designed to be explainable, so explain it:

1. Every node is a **follower**, **candidate** or **leader**; time is divided into numbered **terms**.
2. If a follower hears no heartbeat from a leader within a randomised **election timeout** (the paper suggests 150–300 ms), it becomes a candidate, increments the term, and asks for votes; a majority makes it leader for that term. Randomised timeouts make split votes rare.
3. Clients send commands to the leader, which appends them to its **log** and replicates them to followers.
4. An entry is **committed** once a majority has stored it; then every node applies it to its state machine in log order.
5. A node only votes for a candidate whose log is at least as up to date as its own, so a new leader always has every committed entry.

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Leader (term 4)
    participant F1 as Follower 1
    participant F2 as Follower 2
    C->>L: SET x = 5
    L->>L: append to log [index 9]
    par replicate
        L->>F1: AppendEntries(term 4, index 9)
        L->>F2: AppendEntries(term 4, index 9)
    end
    F1-->>L: ok
    Note over L: 2 of 3 have it: committed
    L-->>C: ok
    F2-->>L: ok (late, fine)
```

Paxos (Lamport) solves the same problem and underlies Chubby and Spanner; Multi-Paxos with a stable leader behaves much like Raft. **Zab** is ZooKeeper's protocol. Interviewers rarely want protocol details; they want to know that you'd use one rather than invent one, how many nodes you'd run, and what it costs.

Real-world details worth knowing:
- A node that is partitioned and keeps timing out can keep incrementing its term and **disrupt** a healthy cluster when it reconnects. Raft extensions **PreVote** and **CheckQuorum** exist for this; partial network failures still produce strange behaviour (§4.5).
- **Consensus is not a database replication strategy for everything.** It costs a majority round trip per write. Use it for the small, critical metadata (who's leader, which shard lives where, configuration), and replicate bulk data more cheaply under its control.

#### Two-phase commit is not consensus

**2PC** makes a transaction commit atomically across several databases: a coordinator asks everyone to *prepare*, then tells everyone to *commit*. It needs **every** participant to vote yes, and if the coordinator crashes after prepare, participants are stuck holding locks until it recovers (it **blocks**). Consensus needs only a majority and keeps going. Modern distributed databases (Spanner, CockroachDB) run 2PC across shards where each participant is itself a consensus group, so no single crash blocks it. §1.11 covers 2PC, sagas and the outbox in depth.

### 1.10 Idempotency and "exactly once"

Retries are the cure for transient failure (Topic 03) and the cause of duplicates. A message or request can be delivered:

| Guarantee | Meaning | How you get it |
|---|---|---|
| **At most once** | Never duplicated, might be lost | Send once, never retry |
| **At least once** | Never lost, might be duplicated | Retry until acknowledged |
| **Exactly once** (effect) | Processed as if exactly once | **At-least-once delivery + idempotent processing** |

Exactly-once *delivery* is impossible over an unreliable network (the sender can't distinguish "lost request" from "lost reply"). Exactly-once *effect* is achievable, by making the receiver **idempotent**: applying the same request twice has the same effect as once.

Ways to get idempotency:

1. **Natural idempotency.** `PUT /links/abc {url}` (set) is idempotent; `POST /counter/increment` is not. Design operations as "set state to X" rather than "change state by Δ" where you can. `DELETE` is idempotent in effect.
2. **Idempotency keys.** The client generates a unique key per *logical* operation (UUIDv4) and sends it with every retry. The server stores `key → result` and replays the result for duplicates. Stripe, AWS (`ClientToken`) and most payment APIs work this way [4][5][16].
3. **Dedup by message ID in consumers.** Store processed message IDs in the same transaction as the effect, and skip any ID already seen (Topic 08).
4. **Conditional writes / versions.** "Apply only if version is still 7" is naturally idempotent: the second copy fails the condition.

Getting idempotency keys right is where the details are. From Stripe [4][5] and Amazon [16]:

| Rule | Why |
|---|---|
| **Store the key and the effect in one atomic transaction** | Otherwise a crash between them leaves a key with no link (retries fail) or a link with no key (retries duplicate). Amazon: the operation "needs to be an 'all or nothing' or atomic process" [16] |
| **Fingerprint the request; reject the same key with different parameters** | A reused key with a different body is a client bug; replaying the old result would hide it. Amazon: "it is safest to assume that the customer intended a different outcome" [16]. Snip returns `422` |
| **Handle concurrent duplicates, not just sequential ones** | The retry can arrive while the first attempt is still running. Either make the second wait and then replay (Snip: the primary key on the key column blocks it), or return `409 Conflict` and let the client retry (Stripe) [5] |
| **Return the original response** | Same status and body, so the client's code path is the same. Amazon calls this a "semantically equivalent response" and rejects returning "already exists" errors [16] |
| **Expire keys** | Stripe keeps them at least 24 hours [5]; storing forever is costly and keys can collide eventually |
| **Clients reuse the key across retries, and only across retries** | The AWS CLI generates a token once per logical call and reuses it on each retry [16] |

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Snip API
    participant DB as Postgres
    C->>S: POST /links  Idempotency-Key: K
    S->>DB: BEGIN; INSERT key K; INSERT link abc; COMMIT
    S--xC: 201 (reply lost: timeout)
    C->>S: retry, same key K
    S->>DB: SELECT link for key K → abc
    S-->>C: 201 abc  Idempotent-Replayed: true
```

### 1.11 Distributed transactions: 2PC, sagas and the outbox

Everything so far protected state in **one** store. The harder case is one business operation that writes to **several**: debit an account in one database and credit it in another, or "place order" touching orders, payments and inventory owned by three services. The question is atomicity across stores: either every write happens, or none does. (Whether readers on replicas see those writes in order is consistency, covered in Topic 05. This section is only about how the writers coordinate.)

There are three families of answers, from strongest to most practical:

| Approach | Atomic? | Isolated? | Blocks on a crash? | Where it fits |
|---|---|---|---|---|
| **Two-phase commit (2PC / XA)** | Yes | Yes, locks held until commit | Yes, if the coordinator dies after *prepare* | Inside one distributed database; a few homogeneous stores you operate |
| **2PC over consensus groups** (Spanner, CockroachDB) | Yes | Yes | No single crash blocks it | When you buy a database that does it for you |
| **Saga** (local transactions + compensations) | Eventually: completes or is compensated | **No**: other operations see intermediate states | No | Across services and third-party APIs |
| **Outbox** (write + "message to send" in one local transaction) | The write and the event, yes | n/a | No | The glue under sagas and any "update DB and publish event" |

#### Two-phase commit: how it works and where it hurts

```mermaid
sequenceDiagram
    participant Co as Coordinator
    participant A as DB A (debit)
    participant B as DB B (credit)
    Co->>A: PREPARE
    Co->>B: PREPARE
    A-->>Co: yes (durable, locks held)
    B-->>Co: yes (durable, locks held)
    Note over Co: writes COMMIT to its own log: the point of no return
    Co->>A: COMMIT
    Co->>B: COMMIT
    A-->>Co: done (locks released)
    B-->>Co: done (locks released)
```

1. **Prepare.** The coordinator asks each participant to do all the work and make it durable, but not commit. A participant that votes *yes* gives up its right to abort: it must commit later if told to, even after a crash and restart.
2. **Decide.** If every participant voted yes, the coordinator writes *commit* to its own log. That log write, not any participant's, is the moment the transaction commits. Any *no* or timeout means abort.
3. **Commit.** The coordinator tells everyone the outcome and retries until each one acknowledges.

The weakness is the window between steps 1 and 3. A participant that voted yes and then loses the coordinator is **in doubt**: it can't commit (maybe someone voted no) and can't abort (maybe the coordinator already decided commit), so it holds its row locks until the coordinator comes back [25 ch. 9]. Postgres's own documentation is blunt about this: a prepared transaction "continues to hold whatever locks it held", "it is unwise to leave transactions in the prepared state for a long time", and `PREPARE TRANSACTION` "is not intended for use in applications" but for external transaction managers [27].

Other costs: at least two round trips plus forced log writes per transaction; every participant must support prepare (most queues, caches, email providers and third-party APIs don't); and the slowest participant sets the latency for all.

**Fixing the blocking problem** is where consensus comes back in. Gray and Lamport's *Paxos Commit* replicates the coordinator's decision with consensus so it survives the coordinator's crash [28]. Spanner does the practical version: each shard is a Paxos group, and 2PC runs across groups, so a "participant" or "coordinator" is never a single machine that can disappear [29]. That is why "use a database that supports distributed transactions" is a good interview answer *within* one system, and why 2PC across independently run services is usually a bad one.

#### Sagas: give up isolation, keep (eventual) atomicity

A **saga** (Garcia-Molina and Salem, 1987) splits a long operation into a sequence of local transactions T1, T2, …, Tn, each with a **compensating transaction** C1, …, Cn that semantically undoes it [30]. If step Tk fails, the saga runs Ck−1 … C1 in reverse. The guarantee: either all of T1..Tn commit, or the completed ones are compensated. Each step commits on its own, so no locks are held across services.

Example, "place order":

| Step | Transaction | Compensation |
|---|---|---|
| 1 | Orders: create order `PENDING` | Mark order `CANCELLED` |
| 2 | Inventory: reserve items | Release reservation |
| 3 | Payments: charge card | Refund |
| 4 | Orders: mark `CONFIRMED` | (last step, a "pivot": after it, only forward) |

Two ways to drive it:

- **Orchestration.** One orchestrator (a service, or a workflow engine such as Temporal or AWS Step Functions) tells each participant what to do and records progress durably. Easy to see and debug; the orchestrator's state must survive crashes, and two orchestrator instances must not drive the same saga (a lease with fencing, §1.7, or a single owner per saga ID, §1.12).
- **Choreography.** Each service reacts to the previous one's event ("OrderCreated" → inventory reserves → "ItemsReserved" → payments charges). No central component, but the flow lives in no single place and is harder to change.

What sagas demand, and what candidates usually forget:

| Rule | Why |
|---|---|
| **Every step and every compensation is idempotent** | The orchestrator retries after timeouts and the broker redelivers (§1.10). Pass the saga ID plus step name as the idempotency key downstream |
| **Compensations must be able to succeed** | A refund can't fail for "insufficient funds" the way a charge can; design them to be retried until done, and alert a human if they truly can't |
| **No isolation: handle the anomalies** | Other requests see the `PENDING` order and the reserved stock. Use **semantic locks** (status fields such as `PENDING` that other operations respect), commutative updates, and reread-before-act, because a saga can produce the lost updates and dirty reads that §1.4 warns about at the database level [31] |
| **Some actions can't be undone** | An email sent or a shipment dispatched. Order steps so these come last, after the pivot, or make the "compensation" a follow-up apology/return |

#### The outbox: "update the database and publish an event" atomically

Each saga step must do two things: commit its local change and tell the next participant. Doing them separately is the **dual write** problem. Commit then publish, and a crash in between loses the event; publish then commit, and a rollback leaves an event for something that never happened.

The **transactional outbox** fixes it with a local transaction instead of 2PC: insert the event into an `outbox` table **in the same transaction** as the business change, and have a relay publish rows from that table to the broker, either by polling the table or by tailing the database's log (Debezium-style change data capture) [32].

```mermaid
flowchart LR
    API[Service] -->|"one local transaction"| T[("orders + outbox tables")]
    R[Relay: poll or tail the log] --> T
    R -->|publish, at-least-once| Q[[Broker]]
    Q --> C[Consumer: dedup by event ID]
```

The relay can crash after publishing but before marking the row sent, so it publishes **at least once**, and consumers must dedupe by event ID (§1.10) [32]. The outbox moves coordination from "two systems agree" to "one database commits, and everything downstream is idempotent", which is the recurring trick of this whole topic. Kafka's own transactions use the same shape internally: a transaction coordinator runs a two-phase protocol and writes commit markers into the log [18].

Interview phrasing: "Within one database I'd use a transaction. Across shards of one database I'd rely on its distributed transactions, which are 2PC over consensus groups. Across services I'd use a saga with idempotent steps and compensations, an outbox so each step's write and event commit together, and semantic locks for the isolation the saga doesn't give me."

### 1.12 Coordination avoidance: the best lock is no lock

Coordination is expensive (round trips, contention, unavailability during partitions). The strongest designs remove the need for it (Bailis et al. [14]):

| Technique | How it avoids coordination | Example |
|---|---|---|
| **Partition by key, single writer per partition** | Each key has exactly one owner, so writes to it are naturally serial | Kafka partitions with one consumer each; actor models (Orleans, Akka); one leader per shard |
| **Pre-allocate unique ranges** | Each node creates IDs without asking anyone | Snowflake IDs (worker ID + time + sequence); Snip's random codes (Topic 07) |
| **Commutative operations / CRDTs** | Operations that give the same result in any order can be merged later | Per-replica counters summed on read; collaborative editors |
| **Append-only / immutable data** | Nothing is overwritten, so there's nothing to lose | Event logs; ledgers that append debits and credits instead of updating balances |
| **Sharded counters** | Spread one hot row over N rows, sum on read | The 1,000-row run in §1.5 had ~2,000 increments/s with no hot row; 10 shards of a counter raise the ceiling roughly 10× |
| **Invariant confluence** | Some invariants (e.g. "IDs are unique" with pre-allocated ranges) can't be broken by merging independent valid states; others (e.g. "balance ≥ 0") can, and *do* need coordination | Bailis et al. show many real application invariants need no coordination [14] |

Interview phrasing: "I'd first see if the operation can be made commutative or partitioned so it needs no coordination; for the invariants that truly need it (uniqueness, non-negative balances), I'd enforce them at the database with a constraint or conditional write."

### 1.13 Trade-offs summary

| Option | Gains | Costs | Use when |
|---|---|---|---|
| Atomic single-statement update | Correct, fastest, no retries | Only fits changes expressible in one statement | Counters, balances, flags, conditional updates |
| Unique / exclusion constraint | Unbeatable "at most one" | Needs a key that captures the invariant | Usernames, aliases, bookings, idempotency keys |
| Pessimistic lock (`FOR UPDATE`) | Correct for any logic in between | Writers queue; deadlocks; lock held across round trips | High-contention read-modify-write with short transactions |
| Optimistic (version CAS) | No locks held; works across slow user edits | Retries; collapses under contention | Low-contention updates; "someone else edited this" UIs; HTTP ETags |
| SERIALIZABLE isolation | Database finds conflicts, including write skew | Aborts + mandatory retry loops; throughput | Multi-row invariants that are hard to reason about |
| Distributed lock (efficiency) | Cheap duplicate-work avoidance | Occasionally wrong | Dedup of expensive but harmless work |
| Lease + fencing token | Safe mutual exclusion | Resource must check tokens; a consensus store to run | Single writer to a resource that can check tokens |
| Leader election | Simple single-writer logic | Failover gaps; split-brain risk; leader is a bottleneck | Schedulers, primaries, controllers; prefer one leader per shard |
| Consensus (Raft/Paxos) | Agreement despite crashes | Majority round trip per write; 3–5 nodes; cross-region latency | Small, critical metadata; use a service, don't write one |
| Two-phase commit | Atomic, isolated multi-store writes | Blocks with locks held if the coordinator dies; every participant must support prepare | Inside one distributed database (2PC over consensus groups); rarely across services |
| Saga + outbox | Multi-service workflows with no cross-service locks | No isolation; compensations to design; every step idempotent | Orders, bookings, payments spanning services or third-party APIs |
| Idempotency keys | Safe retries for non-idempotent operations | Storage, expiry, careful atomicity | Every create/charge API that clients retry |
| Coordination avoidance | Scales without contention, survives partitions | Restricts which invariants you can enforce; merge logic | Counters, IDs, logs, anything commutative or partitionable |

---

## 2. Factors to consider

> Use this to find *where* a design has races and *how much* coordination it really needs, before reaching for a lock.

### 2.1 Think in levels

```mermaid
flowchart TB
    L1["1. Business: what does a duplicate or a lost update cost? which invariants are sacred?"] --> L2["2. Application: shared state, multi-step operations, retries, background jobs"]
    L2 --> L3["3. Traffic: contention per key, hot keys, bursts of identical requests"]
    L3 --> L4["4. Data: isolation level, constraints, versions, single vs multi-row invariants"]
    L4 --> L5["5. Infrastructure: pauses, clocks, partitions, consensus placement"]
    L5 --> L6["6. Operations and team: detecting races, testing them, operating a coordination service"]
```

**Questions to ask the interviewer:**
1. What must never happen? (Double charge, oversold seat, two owners of one username.) Those are the invariants that need coordination; everything else may not.
2. What's the contention: many writers on the same key, or writes spread over many keys?
3. Do clients retry? Over what network (mobile, flaky, through proxies that retry)?
4. Is there anything only one node should do at a time (scheduled jobs, primaries, compaction)?
5. Single region or multi-region writes? (Coordination across regions costs 50–150 ms per decision.)

### 2.2 Business level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Cost of a duplicate** | What does doing it twice cost? | High (money, inventory): idempotency keys + constraints. Low (an extra email): efficiency lock or dedup best-effort | Stripe requires idempotency keys on retried POSTs [5] |
| **Cost of a lost update** | Does "slightly off" matter? | Money, stock, quotas: atomic or locked updates. View counters: approximate is fine | Flexcoin went out of business over an unguarded balance (§4.2) |
| **Sacred invariants** | Uniqueness? Non-negative balances? Capacity limits? | Enforce in the data layer (constraint, conditional write), not in app code | Starbucks' balance transfer (§4.3) |
| **Abuse** | Will someone race you deliberately? | Assume yes for anything with value: attackers send thousands of parallel requests | Flexcoin, Poloniex, Starbucks were all deliberate |

### 2.3 Application level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Read-modify-write in code** | Do we read a value, compute, and write it back? | Atomic statement; else `FOR UPDATE` or version CAS | §1.5: 93% lost under contention |
| **Check-then-act** | Do we check existence/availability before inserting/acting? | Unique constraint; conditional write; insert-and-handle-conflict | §1.5: one alias given to 23 users |
| **Retries and duplicates** | Can the same request arrive twice? | Idempotency keys; natural idempotency (set, not increment); dedup tables | Snip's `POST /links` before stage 11 |
| **Long-lived actors** | Workers or leaders that keep acting on a belief ("I hold the lock")? | Fencing tokens; check lease before each side effect; idempotent steps | AWS DNS Enactor acted on a stale check (§4.1) |
| **Multi-step workflows** | Is a business operation several writes across services or stores? | One database: a transaction. Shards of one database: its distributed transactions. Across services: saga with idempotent, compensable steps and an outbox (§1.11). Avoid 2PC and distributed locks across services | Postgres warns prepared transactions hold their locks [27] |

### 2.4 Traffic level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Contention per key** | How many concurrent writers per row/key at peak? | Low: optimistic. High: atomic or pessimistic; or split the key | §1.5: OCC 5× slower than locking on one hot row, equal on 1,000 rows |
| **Hot keys** | One key getting a large share of writes (viral link, flash sale item)? | Sharded counters, batching/aggregation, async (queue then apply), single-writer actor per key | One row tops out around 2,000 updates/s here (§1.5) |
| **Bursts of identical requests** | Double-clicks, client retries, cache-miss stampedes? | Idempotency keys; disable button client-side (UX only); single-flight/request coalescing (Topic 06) | |

### 2.5 Data level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Isolation level** | What does the database actually guarantee by default? | Know it (Postgres: READ COMMITTED); raise per transaction where needed | Lost updates "inside a transaction" (§1.4) |
| **Single-row vs multi-row invariant** | Can the rule be checked on one row? | One row: atomic/conditional update. Many rows: SERIALIZABLE, or materialise the conflict | On-call doctors write skew (DDIA) |
| **Versions available?** | Is there a version/ETag to compare-and-set on? | Add a `version` column; expose ETags with `If-Match` on the API | Kubernetes `resourceVersion` (§3.2) |
| **Conditional writes in the store** | Does the store support CAS/conditions? | Use them for fencing and OCC; if not, a fencing token can't be enforced | DynamoDB condition expressions; S3 conditional writes |

### 2.6 Infrastructure and network level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Process pauses** | GC, VMs, containers that freeze? | Never rely on "I checked my lease a moment ago"; fencing | Jepsen etcd: pauses made lock violations frequent (§4.4) |
| **Clocks** | Does correctness depend on timestamps from different machines? | Logical clocks, versions, single-authority sequences; monotonic clocks for timeouts | Last-write-wins with skewed clocks drops writes |
| **Partitions and partial failures** | Can a node reach some peers but not others? | Majority quorums; PreVote/CheckQuorum in Raft; test with partial partitions | Cloudflare 2020: a half-broken switch stalled etcd (§4.5) |
| **Where the consensus group lives** | Same AZ, across AZs, across regions? | 3 or 5 nodes across 3 AZs; cross-region only if you can afford the write latency | |

### 2.7 Operations level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Detection** | Would we notice 0.7% lost updates? | Invariant checks and reconciliation jobs (sum of ledger = balance; no negative balances) | Poloniex's audits "were not explicitly looking for negative balances" (§4.2) |
| **Testing races** | Do tests run concurrently at all? | Concurrency tests with barriers (like `race.py`); Jepsen-style fault injection; TLA+ for protocols | Amazon recommends formal verification for election logic [15] |
| **Operating a coordination service** | Who runs ZooKeeper/etcd, and do they know its failure modes? | Prefer managed services; keep the cluster small, dedicated and monitored | |
| **Recovery from a wrong state** | If a race corrupts state, how do we repair it? | Append-only logs make replays possible; keep audit trails of leadership changes [15] | AWS needed manual intervention to repair the DNS record (§4.1) |

### 2.8 Team and cost

| Factor | Question | Strategies that fit |
|---|---|---|
| **Team experience** | Has anyone debugged a consensus or lock bug before? | Use the database's guarantees and a managed coordination service; avoid writing your own protocol |
| **Latency budget** | Can each write afford a consensus round trip? | If not, partition so each key has one owner, or go async |
| **Simplicity** | Can a new engineer see where coordination happens? | Put it in a few obvious places (constraints, one idempotency layer), not scattered locks |

### 2.9 Symptom → cause → first fix

| Symptom | Likely cause | First fix |
|---|---|---|
| Counters or balances slightly lower than expected | Lost update in app-side read-modify-write | Atomic `UPDATE ... SET x = x + ?`; add a reconciliation check |
| Duplicates (two charges, two orders, two links) | Retries without idempotency; double-click | Idempotency keys stored atomically with the effect |
| Two users own the same unique thing | Check-then-insert | Unique constraint; handle the conflict error |
| Negative balance / oversold inventory | Check-then-act on a quantity | Conditional update `... WHERE qty >= n`, check rows affected |
| Throughput flat no matter how many replicas | Hot row lock or a global mutex | Shard the hot key, batch, or remove the lock (§1.12) |
| Sporadic `deadlock detected` errors | Transactions lock rows in different orders | Lock in a consistent order; keep transactions short; retry on deadlock |
| Many `could not serialize access` errors | SERIALIZABLE under contention | Retry loop with jitter; reduce transaction scope; use atomic updates where possible |
| Two nodes both acting as leader | Lease expired during a pause; no fencing | Term/epoch on every write, rejected when stale |
| Old data overwrites new data after a failover or slow worker | Stale writer | Fencing tokens; "newer than" checks *at write time*, not before |
| Coordination cluster stalls during a network blip | Partial partition; disruptive elections | PreVote/CheckQuorum; dedicated network paths; test partial failures |

### 2.10 Worked example: Snip

| Factor | Snip | So we use |
|---|---|---|
| Business | A duplicated create is harmless-ish (two codes) but confusing; a stolen alias is a real bug | Idempotency keys on create; unique constraint for aliases |
| Application | Creates are retried by clients (Topic 03: nginx won't retry POSTs, clients will) | `Idempotency-Key` header, stored in the same transaction as the link |
| Traffic | Redirects are reads; the only contended write would be click counting | Don't `UPDATE clicks = clicks + 1` per redirect: one viral link would be a hot row capped near 2,000/s (§1.5). Append click events to a queue instead (Topic 08) |
| Data | Postgres at READ COMMITTED | Constraints and single-statement writes; no app-side read-modify-write |
| Code generation | Random 7-char codes | No coordination between replicas at all; the primary key catches the astronomically rare collision |
| Infrastructure | Single Postgres, no background jobs yet | No distributed locks needed. When a periodic job arrives (key expiry, analytics rollups), use `FOR UPDATE SKIP LOCKED` or a lease with fencing |
| Future | Cache stampedes (Topic 06), Snowflake worker IDs (Topic 07) | Single-flight for cache misses; lease worker IDs so two nodes never share one |

---

## 3. Real products

### 3.1 Google Chubby: a lock service that's mostly used for leader election

Google built Chubby as a **coarse-grained** lock service: locks held for hours or days, not milliseconds, to elect masters and store small amounts of configuration for GFS, Bigtable and others [10]. A Chubby cell is typically five replicas running Paxos. Design choices worth repeating in interviews:

- **Coarse-grained on purpose.** Fine-grained locks would put Chubby on every request's critical path; coarse locks mean the lock service's load and availability barely matter to throughput.
- **Sequencers.** A lock holder can get a sequencer (lock name, mode and a **lock generation number**) and pass it to the servers it talks to, which check it before acting. This is a fencing token, published in 2006.
- **Lock-delay.** For servers that can't check sequencers, if a holder fails without releasing, Chubby refuses to grant the lock to anyone else for a period (up to a minute). A pragmatic, imperfect mitigation of the paused-holder problem.
- Burrows explains why Google built a lock *service* rather than a Paxos library: developers found a lock-based interface familiar and easy to add to existing programs, and a central service needs fewer servers per client application to make progress than a library embedded in each one [10].

### 3.2 etcd and Kubernetes: optimistic concurrency everywhere

Kubernetes stores all cluster state in **etcd**, a Raft-based key-value store, and coordinates nearly everything with **optimistic concurrency** instead of locks [17]:

- Every object has a **`resourceVersion`** (derived from etcd's revision). An update must carry the version it read; if the object changed since, the API server rejects it with **`409 Conflict`** and the controller re-reads and retries. Thousands of controllers update shared objects without a single lock.
- **Leader election** for the controller manager and scheduler uses a `Lease` object in the `coordination.k8s.io` API: candidates try to update it with their identity, and the holder renews it periodically [17]. Only one replica of each control-plane component is active; the others wait.
- **Watches** let controllers react to changes in revision order instead of polling.

Jepsen found etcd's key-value operations strict serializable under faults, but its *lock* API unsafe without fencing (§4.4) [6]. The lesson Kubernetes embodies: versioned conditional writes are safer than locks.

### 3.3 ZooKeeper and Kafka: epochs as fencing tokens

**ZooKeeper** (Yahoo!, 2010) [11] offers coordination *primitives* rather than locks: **ephemeral** nodes (deleted when the client's session dies), **sequential** nodes (with a monotonically increasing suffix), and **watches**. Recipes build locks and leader election on top: each candidate creates an ephemeral sequential node; the lowest number is leader; each other candidate watches only the node just below it (avoiding a herd effect when the leader dies). The sequence number doubles as a fencing token.

**Kafka** used ZooKeeper for years to elect its controller and replaced it with its own Raft-based quorum (**KRaft**, KIP-500) [18]. Kafka is full of epochs:

- **Controller epoch:** brokers ignore commands from a controller with an older epoch.
- **Leader epoch** per partition: lets replicas truncate divergent log entries correctly after leadership changes.
- **Producer epoch** for transactions: when a producer with a given `transactional.id` restarts, the new instance bumps the epoch and the old "zombie" instance's writes are **fenced**: rejected by the broker [18].

Combined with idempotent producers (sequence numbers per producer per partition, so the broker drops duplicates from retries), this is how Kafka offers "exactly-once" semantics: at-least-once delivery plus deduplication and fencing.

### 3.4 Stripe: idempotency keys for payments

Stripe's 2017 post [4] lays out the problem every payment API has: a request that times out may or may not have charged the card, and retrying blindly can charge twice. Their answer is the `Idempotency-Key` header: the client sends a unique key (Stripe suggests V4 UUIDs) with a `POST`; Stripe saves the status code and body of the first execution and returns it for any retry with the same key, **including 500 errors**. Keys can be pruned once they're at least 24 hours old, the parameters must match the original, and a request that conflicts with one still running with the same key isn't saved, so the client can retry it [5]. Stripe's client libraries generate and reuse keys automatically on retries. Snip stage 11 follows the same design (§6), except that a concurrent duplicate waits for the first attempt and replays it instead of getting a conflict.

### 3.5 Amazon: client tokens, leases, and avoiding leader election

- **Idempotent APIs.** EC2's `RunInstances` accepts a `ClientToken`; the AWS CLI generates one per call and reuses it on retries. Amazon's rules [16]: record the token and the effect atomically, return a semantically equivalent response for every retry (not "already exists"), treat the same token with different parameters as a validation error, and keep honouring the token for the resource's lifetime plus an interval.
- **Leader election with leases** [15], built on well-tested lock clients (the DynamoDB lock client, ZooKeeper recipes) rather than custom code; leases measured on local elapsed time, not synchronised clocks; check remaining lease time before side effects; and the database underneath must keep two simultaneous leaders from interfering. And above all: consider idempotent APIs, optimistic locking or per-shard leadership before reaching for a global leader.
- **DynamoDB** itself exposes the building blocks: **condition expressions** for compare-and-set and optimistic locking with a version attribute, and transactional writes that accept a client token for idempotent retries.

---

## 4. Production incidents

### 4.1 AWS DynamoDB, October 19–20, 2025: a stale writer, no fencing, an empty DNS record

Topic 03 §4.1 told this as an availability story. Here is the concurrency mechanism, because it's a textbook stale-writer race [1].

- **Context:** DynamoDB's DNS for `dynamodb.us-east-1.amazonaws.com` is managed by automation. A **DNS Planner** produces numbered plan *generations*. Three **DNS Enactors**, one per Availability Zone, apply plans to Route 53 independently, for redundancy.
- **What broke:** at 11:48 PM PDT the regional endpoint's DNS record became **empty**. Nothing could resolve DynamoDB in us-east-1. DynamoDB recovered at 2:40 AM; dependent services (EC2 launches, Lambda, NLB, and many more) took until mid-afternoon on October 20.
- **Root cause, step by step:**
  1. Enactor A was unusually slow, retrying updates, and working through an **old** plan.
  2. Enactor B applied a much **newer** plan and then ran clean-up, which deletes plans much older than the one it just applied.
  3. Enactor A had checked "is my plan newer than the one applied?" **at the start** of its run. By the time it wrote, the check was stale, so it overwrote the newer plan with its old one.
  4. B's clean-up then deleted A's old plan, which was now the active one. The record was left with no IP addresses, in a state the automation couldn't repair, so operators had to intervene by hand.
- **Fix:** AWS disabled the DNS Planner and Enactor automation worldwide until the race is fixed and safeguards are added against applying incorrect plans [1].
- **Lesson:** this is the paused-lock-holder diagram from §1.7 with "plan generation" in place of "fencing token". The generation number *existed*; it just wasn't checked **at the moment of the write** by the thing being written to. A check done before acting is a TOCTOU race whenever the actor can be delayed. **The write itself must be conditional** ("apply only if the current generation is lower than mine"), and destructive clean-up must never be able to remove the active state.
- **Source:** [1]

### 4.2 Flexcoin and Poloniex, March 2014: concurrent withdrawals, negative balances

- **Context:** two Bitcoin services, weeks after Mt. Gox collapsed. Flexcoin called itself a "bitcoin bank"; Poloniex was an exchange.
- **What broke:** Flexcoin lost **896 BTC** (about $600,000 at the time) from its hot wallet and **shut down**. Poloniex lost **12.3%** of its funds and froze withdrawals [3].
- **Root cause:** at Flexcoin, the attacker deposited coins, then sent **thousands of simultaneous transfer requests** between accounts; transfers moved coins "before balances were updated", overdrawing the sending account. Repeating this across accounts multiplied the balance, which was then withdrawn. At Poloniex, the owner wrote that "several withdrawals all in practically the same instant" were processed, producing a negative balance, while valid withdrawal records were still created and picked up by the withdrawal daemon; audits "were not explicitly looking for negative balances" [3].
- **Fix:** Flexcoin closed. Poloniex froze activity, fixed the flaw, and spread the loss across user balances.
- **Lesson:** a check-then-act on a balance is a double-spend waiting for an attacker with a script. The fix is one statement: `UPDATE accounts SET balance = balance - :amt WHERE id = :id AND balance >= :amt`, then check one row was updated (or a `CHECK (balance >= 0)` constraint, or a row lock). And monitor **invariants** ("no negative balances", "ledger sums to balance"), because they catch races that code review missed.
- **Source:** [3]

### 4.3 Starbucks gift cards, 2015: a race condition with two browser tabs

- **Context:** Starbucks' website let customers transfer balance between gift cards in two steps: prepare the transfer (stored in the session), then confirm it [9].
- **What broke:** security researcher Egor Homakov logged into the same account in two browsers (two sessions), prepared the same transfer in each, and sent both confirmations at the same moment. After five failed attempts, the sixth worked: $5 moved twice out of a card holding $5. He turned $15 of cards into $20, spent it in a store to confirm the money was real, and reported the bug [9].
- **Root cause:** the confirm step read the balance, checked it, and wrote the new balances without any lock or conditional update, so two concurrent confirmations both passed the check.
- **Fix:** Starbucks fixed it about 10 days after the report reached the right people [9].
- **Lesson:** the "one-time" protections around the step (session tokens) don't stop concurrency; only the data layer can. Homakov's recommendation was a pessimistic lock (`SELECT ... FOR UPDATE`) on the balance; an atomic conditional update works too. He explicitly dismissed per-IP limits and random delays as non-fixes.
- **Source:** [9]

### 4.4 Jepsen: etcd 3.4.3 locks are not mutual exclusion (2020)

This is an analysis rather than an outage, but it's the most rigorous public demonstration of §1.7.

- **Context:** etcd is the Raft-based store under Kubernetes. Kyle Kingsbury (Jepsen) tested its key-value API and its lock API under partitions, pauses, crashes and clock skew [6].
- **What broke:** the key-value operations were **strict serializable** even under faults. The locks were not: "etcd locks are fundamentally unsafe", and "multiple processes can hold an etcd lock concurrently, even in healthy clusters with perfectly synchronized clocks." With 2-second TTLs and process pauses, a lock-protected update test lost **about 18% of acknowledged updates** [6].
- **Root cause:** a lock is a lease; a holder that pauses past its lease keeps going (§1.7). A server bug made it worse: a waiting client could be granted the lock *after* its own lease had already expired (etcd issue 11456, fixed).
- **Fix:** etcd fixed the server bug and updated its documentation. Jepsen's recommendations: use etcd locks for **efficiency, not safety**; make the protected resource enforce safety itself with a monotonic **fencing token**, such as the lock key's revision; and Jepsen's general point that "distributed locks are a fundamentally unsafe concept in asynchronous systems" [6].
- **Lesson:** even a correct consensus system can't give you a safe lock *by itself*. The safety has to live at the resource.
- **Source:** [6]

### 4.5 Cloudflare, November 2, 2020: a half-broken switch, an etcd cluster that couldn't elect a leader

- **Context:** Cloudflare's control plane (API and dashboard, not the edge) used an etcd cluster for coordination, including database cluster management [2].
- **What broke:** for **6 hours 33 minutes**, the API and dashboard were degraded: API success rates dropped as low as 75%, and the dashboard was up to 80× slower [2].
- **Root cause:** at 14:43 UTC a network switch **partially** failed: pings failed, but link-level protocols (LACP, BGP) stayed up, so traffic wasn't rerouted to the healthy peer switch. One etcd node couldn't reliably reach the leader; it kept starting elections and voting for itself, while another node kept voting for the leader it could still reach. The ties left the cluster without a working leader, so it went **read-only**. The database cluster manager, which depended on etcd, then promoted a replica (without data loss), but a separate defect forced every replica to be rebuilt, leaving the authentication database overloaded for hours.
- **Fix:** fixing the defect that forced full replica rebuilds, retuning auto-remediation (for at least one database, fast promotion "may do more harm than good"), and redesigning sessions to fail over across data centres [2].
- **Lesson:** consensus protocols handle clean crashes and clean partitions well; **partial** failures, where A can reach B and B can reach C but A can't reach C, produce disruptive elections. (Raft's PreVote and CheckQuorum extensions target exactly this.) Cloudflare called it a Byzantine failure; their postscript notes the community classifies it as an omission fault that crash-tolerant protocols can handle [2]. And automatic failover driven by a coordination system is itself a source of risk: decide what it should do when the coordinator is unhealthy.
- **Source:** [2]

### 4.6 Patterns across these incidents

| Pattern | Incidents | Defence |
|---|---|---|
| **Check, then act, with a delay in between** | AWS (stale plan check), Flexcoin, Poloniex, Starbucks | Make the write itself conditional; constraints; row locks |
| **Attackers race on purpose** | Flexcoin, Poloniex, Starbucks | Treat anything with value as adversarially concurrent; test with parallel requests |
| **A lease or check doesn't survive a pause** | AWS (slow Enactor), Jepsen etcd | Fencing tokens checked by the resource |
| **Redundant actors are a source of races** | AWS (3 Enactors), Cloudflare (election ties) | Redundancy for availability needs coordination for safety: generations, terms, conditional writes |
| **Invariants nobody monitored** | Poloniex (negative balances) | Reconciliation and invariant alerts |
| **Partial failures are worse than total ones** | Cloudflare | Test partial partitions; protocol extensions; careful auto-remediation |

---

## 5. Interview angle

### 5.1 Common questions and how to answer

**"How would you prevent double-charging in a payment API?"**
1. Name the cause: retries after a lost reply, double-clicks, redelivered messages. Exactly-once delivery is impossible; aim for exactly-once *effect*.
2. Client sends an idempotency key per logical payment, reused on retries.
3. Server stores key + request fingerprint + result **in the same transaction** as the payment record; a unique constraint on the key handles concurrent duplicates.
4. Replays return the original response; same key with different parameters → 422; keys expire after N hours.
5. For calls to the card network: pass your own idempotency key downstream, and reconcile with the processor's records.

**"Design a ticket booking system that never oversells."**
1. The invariant: seats sold ≤ capacity, and one seat → one buyer.
2. Seat-level: a unique constraint on `(event, seat)` in the bookings table; the insert is the claim.
3. General admission: `UPDATE events SET sold = sold + :n WHERE id = :id AND sold + :n <= capacity`, check rows affected.
4. Holds: a reservation row with an expiry (a lease), released by a sweeper using `FOR UPDATE SKIP LOCKED`; payment must complete before the hold's expiry, and confirming the booking checks the hold is still valid in the same statement.
5. Hot events: the event row is a hot key. Pre-shard inventory into N buckets, or queue purchase requests and process them with a single writer per event.

**"Design a distributed lock."**
1. Ask what it protects: efficiency or correctness (§1.7).
2. Efficiency: Redis `SET key owner NX PX ttl`, release with a compare-and-delete script. Done.
3. Correctness: a lease from a consensus-backed store (etcd, ZooKeeper, or a database row with conditional updates), returning a **fencing token**; the protected resource rejects stale tokens. Explain the GC-pause scenario unprompted.
4. Discuss TTL choice, renewal, what happens on partition, and whether you can avoid the lock (partitioning, idempotency, conditional writes).

**"How do you run a cron job exactly once across 10 servers?"**
Leader election with a lease (or a managed scheduler), plus idempotent jobs keyed by `(job, scheduled_time)` with a unique constraint, so that if two leaders briefly overlap the second run is a no-op. Mention that "exactly one leader" can't be guaranteed [15].

**"An order touches orders, inventory and payments services. How do you keep them consistent?"**
1. Rule out 2PC across services: not every participant supports prepare, and a coordinator crash leaves locks held (§1.11).
2. Saga: local transactions with compensations (release stock, refund), driven by an orchestrator that records progress durably.
3. Each step writes its change and its outgoing event in one transaction (outbox); a relay publishes at-least-once.
4. Every step and compensation is idempotent, keyed by saga ID + step.
5. No isolation: a `PENDING` status as a semantic lock, irreversible steps (emails, shipping) after the pivot, and a reconciliation job for stuck sagas.

**"Explain how Raft works" / "What is consensus for?"**
The five sentences in §1.9, majority quorums (2f+1), terms as fencing, the cost (a majority round trip per write), and that you'd use etcd/ZooKeeper/a database built on it rather than write your own.

**"Build a 'like' counter for a post that might go viral."**
Atomic increments for moderate traffic; for a viral hot key, sharded counters (N rows, sum on read) or append like events to a log and aggregate asynchronously; dedupe per user with a unique `(post, user)` row. Mention the per-row throughput ceiling (§1.5).

### 5.2 Mistakes that cost points

- **"We'll wrap it in a transaction"** as the answer to a race, without saying which isolation level or which anomaly it prevents.
- **Checking before inserting** instead of relying on a constraint.
- **Using a distributed lock for correctness without fencing,** or not knowing why a lease can be held by two clients.
- **Ordering events with wall-clock timestamps from different machines.**
- **Claiming exactly-once delivery.** Say at-least-once plus idempotent processing.
- **Proposing 2PC across microservices** without mentioning blocking, or a saga without mentioning compensations, idempotency and the missing isolation.
- **Dual writes:** "save to the database, then publish to Kafka" with no outbox.
- **Inventing a consensus protocol** or using an even-sized quorum.
- **Putting a global lock on the hot path** and then wondering why adding servers doesn't help.
- **Ignoring retries:** designing a non-idempotent `POST` and also saying "the client retries on timeout".

### 5.3 Follow-ups an interviewer will push with

- "Your lock holder pauses for 30 seconds. Walk me through what happens." (§1.7, fencing.)
- "Two data centres lose contact. Which one keeps accepting writes?" (Majority quorum; the minority stops.)
- "Your optimistic locking retries are exploding at peak. Why, and what do you do?" (Contention; switch to atomic or pessimistic, or shard the key; §1.5.)
- "How long do you keep idempotency keys? What if a retry arrives after they expire?"
- "The idempotent request is still running when the retry arrives. What does the retry see?"
- "Why five ZooKeeper nodes and not four or six?"
- "What's the difference between 2PC and consensus?"
- "Your saga's refund step keeps failing. Now what?" (Retry idempotently; compensations must be designed to succeed; alert and hand to a human; §1.11.)
- "Why not just use XA transactions across the services?"
- "Can you avoid needing the lock at all?"

---

## 6. Build piece: Snip stage 11

### 6.1 What this stage adds

1. **`Idempotency-Key` on `POST /links`.** Topic 03 left a comment in the code: creates are not safe to retry, "making this safe needs an idempotency key". Now they are. A new `idempotency_keys` table stores `key → (request fingerprint, code)`. The key row and the link are inserted **in one transaction**. If the same key arrives again:
   - sequentially (a retry after a lost reply): it's found by a lookup and the original link is returned with `Idempotent-Replayed: true`;
   - concurrently (two copies in flight): the second `INSERT` of the key **waits on the first transaction's lock** on the primary key, then fails with a unique violation; Snip catches that, looks the key up, and replays the result. Exactly one link is created.
   - with a different body: `422`. An invalid key: `400`.
2. **Custom aliases** (`{"url": ..., "alias": "launch"}`), claimed by inserting into the primary key, never by checking first. A taken alias returns `409`. A retry of a *successful* alias create with the same idempotency key returns the link, not a false `409`.
3. **`race.py`**, four experiments that run real concurrent transactions against Postgres: `lost-update`, `check-act`, `fencing`, `idempotency`.
4. **Tests** for the idempotency and alias behaviour (`tests/test_create.py`).
5. Postgres is published on `localhost:5432` in `docker-compose.yml` so `race.py` can reach it.

Key code (`app/snip/main.py`):

```python
def insert_once(code: str) -> None:
    # One transaction: the key and the link commit together or not at all.
    with engine.begin() as conn:
        if idempotency_key is not None:
            conn.execute(insert(idempotency_keys).values(key=idempotency_key, request_hash=fingerprint, code=code))
        conn.execute(insert(links).values(code=code, url=str(body.url)))
...
except IntegrityError:
    # Either the code/alias is taken, or a concurrent request with the SAME key
    # committed first (we waited on its row lock, then lost). Tell them apart.
    if idempotency_key is not None:
        existing = guarded(find_key)
        if existing is not None:
            return replay(existing)
```

### 6.2 How to run it

```bash
cd app
docker compose up --build --scale api=3
pip install psycopg[binary]          # race.py talks to Postgres directly

# The API
curl -X POST localhost:8080/links -H 'content-type: application/json' \
     -H 'Idempotency-Key: 3f1c...' -d '{"url":"https://example.com"}'
# run it again: same code, plus "idempotent-replayed: true"
curl -X POST localhost:8080/links -H 'content-type: application/json' \
     -d '{"url":"https://example.com","alias":"launch"}'   # 201, then 409 for anyone else

# The experiments
python3 race.py lost-update --threads 16 --increments 200
python3 race.py lost-update --threads 16 --increments 200 --rows 1000
python3 race.py check-act --threads 32
python3 race.py fencing
python3 race.py idempotency --threads 20
python3 race.py idempotency --threads 20 --no-key

# Tests
pip install -r requirements.txt pytest httpx
python -m pytest -q tests
```

### 6.3 Results

Measured on Postgres 16 on a 4-vCPU cloud VM; your numbers will differ, the shapes shouldn't. `lost-update` and `check-act` results are in §1.5. `fencing` is in §1.7.

**`idempotency`** (Snip API, 4 worker processes, 20 identical `POST /links` released at the same instant by a barrier):

| | Responses | Links created |
|---|---|---|
| **With** the same `Idempotency-Key` (3 runs) | 1 × `201`, 19 × `201` replayed, every run | **1** |
| **Without** a key | 20 × `201` | **20** |

The Postgres log showed 9 `duplicate key value violates unique constraint "idempotency_keys_pkey"` errors across the three runs: those are requests that arrived while the first was still in flight, waited on its lock, lost, and replayed. The rest found the key on the fast-path lookup. Both paths returned the same link.

### 6.4 What to observe

1. **Lost updates are probabilistic.** Run `lost-update --rows 1000` several times. The naive strategy loses a different small number each time, sometimes zero. Imagine finding that in production.
2. **Contention flips the OCC vs locking choice.** Compare optimistic and pessimistic throughput at `--rows 1`, `10`, `100`, `1000`. Where do they cross?
3. **Watch the lock queue.** During `lost-update --rows 1`, run `SELECT pid, wait_event_type, wait_event, query FROM pg_stat_activity WHERE datname = 'snip';` in `psql`. The `FOR UPDATE` run shows a queue of `Lock / transactionid` waits: that's the hot row as a single-server queue.
4. **Break the idempotency atomicity on purpose.** Move the idempotency insert into its own `engine.begin()` block after the link insert, add `time.sleep(0.2)` between them, and run `race.py idempotency`. Count links created. Then put it back.
5. **Make the fencing check lie.** In `race.py fencing`, change the storage condition from `last_token <= EXCLUDED.last_token` to a check that A does *before* writing (read `last_token`, compare in Python, then write unconditionally) and add a sleep between. The stale write gets through again: TOCTOU, exactly as in the AWS incident (§4.1).
6. **Deadlock on demand.** In two `psql` sessions, `BEGIN; UPDATE race_counter SET n = n + 1 WHERE id = 1;` in one and `... WHERE id = 2` in the other, then cross over. Postgres detects the cycle and aborts one transaction after `deadlock_timeout` (1 s by default).

### 6.5 Exercises

1. **Expire keys.** Write a job that deletes idempotency keys older than 24 hours. What happens to a retry that arrives after its key was deleted? How would you run the job on 3 replicas without running it 3 times (§1.8; try `pg_try_advisory_lock`)?
2. **Click counting.** Product wants a click count per link. Estimate the per-row ceiling from §1.5 and design a version that survives a viral link: sharded counters, or batched increments, or events through a queue (Topic 08). Which loses clicks if a replica crashes?
3. **Edit links safely.** Add `PUT /links/{code}` with `If-Match: <version>` (an ETag). Return `412 Precondition Failed` on a stale version. Which technique from §1.4 is this?
4. **Reserved alias race.** A user creates alias `pricing`, and a minute later the team wants to add a `/pricing` route. What's the general fix? (Hint: namespacing, `/s/<code>`.)
5. **Leader for a sweeper.** Design a lease for a background job in Postgres using the `race_lease` table from `race.py`. What TTL? What fencing token, and which writes must check it?
6. **Write skew.** Snip adds a per-account limit of 100 links. Two concurrent creates each count 99 and both insert. Which isolation level stops it? Show a single-statement alternative that doesn't need SERIALIZABLE.

**What comes next for Snip:** read replicas and read-your-writes (05), a Redis cache with stampede protection, which is single-flight coordination (06), Snowflake IDs whose worker IDs need leasing (07), and click events through a queue with idempotent consumers (08).

---

## 7. Sources and further reading

**Incidents and analyses**
- **[1]** AWS, "Summary of the Amazon DynamoDB Service Disruption in the Northern Virginia (US-EAST-1) Region" (October 2025). https://aws.amazon.com/message/101925/
- **[2]** Tom Lianza and Chris Snook, Cloudflare, "A Byzantine failure in the real world" (November 2020). https://blog.cloudflare.com/a-byzantine-failure-in-the-real-world/
- **[3]** Lucian Constantin, IDG News / PCWorld, "Withdrawal vulnerabilities enabled bitcoin theft from Flexcoin and Poloniex" (March 2014). https://www.pcworld.com/article/444202/withdrawal-vulnerabilities-enabled-bitcoin-theft-from-flexcoin-and-poloniex.html
- **[6]** Kyle Kingsbury, Jepsen, "etcd 3.4.3" (January 2020). https://jepsen.io/analyses/etcd-3.4.3
- **[9]** Egor Homakov, Sakurity, "Hacking Starbucks for unlimited coffee" (May 2015). https://sakurity.com/blog/2015/05/21/starbucks.html
- **[22]** Mike Jones, "What really happened on Mars?" (1997), with Glenn Reeves' account of the Pathfinder priority inversion. https://www.cs.cornell.edu/courses/cs614/1999sp/papers/pathfinder.html

**Engineering articles and documentation**

- **[4]** Brandur Leach, Stripe, "Designing robust and predictable APIs with idempotency" (2017). https://stripe.com/blog/idempotency
- **[5]** Stripe API reference, "Idempotent requests." https://docs.stripe.com/api/idempotent_requests
- **[7]** Martin Kleppmann, "How to do distributed locking" (February 2016). https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html
- **[8]** Salvatore Sanfilippo (antirez), "Is Redlock safe?" (February 2016). https://antirez.com/news/101
- **[15]** Marc Brooker, Amazon Builders' Library, "Leader election in distributed systems." https://aws.amazon.com/builders-library/leader-election-in-distributed-systems/
- **[16]** Malcolm Featonby, Amazon Builders' Library, "Making retries safe with idempotent APIs." https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/
- **[17]** Kubernetes documentation, "Kubernetes API Concepts: resource versions" and "Leases." https://kubernetes.io/docs/reference/using-api/api-concepts/#resource-versions and https://kubernetes.io/docs/concepts/architecture/leases/
- **[18]** Apache Kafka, "KIP-98: Exactly Once Delivery and Transactional Messaging" and "KIP-500: Replace ZooKeeper with a Self-Managed Metadata Quorum." https://cwiki.apache.org/confluence/display/KAFKA/KIP-98+-+Exactly+Once+Delivery+and+Transactional+Messaging and https://cwiki.apache.org/confluence/display/KAFKA/KIP-500%3A+Replace+ZooKeeper+with+a+Self-Managed+Metadata+Quorum
- **[23]** PostgreSQL documentation, "Transaction Isolation" and "Explicit Locking." https://www.postgresql.org/docs/16/transaction-iso.html and https://www.postgresql.org/docs/16/explicit-locking.html
- **[27]** PostgreSQL documentation, "PREPARE TRANSACTION." https://www.postgresql.org/docs/16/sql-prepare-transaction.html
- **[31]** Chris Richardson, microservices.io, "Pattern: Saga." https://microservices.io/patterns/data/saga.html
- **[32]** Chris Richardson, microservices.io, "Pattern: Transactional outbox." https://microservices.io/patterns/data/transactional-outbox.html

**Papers**

- **[10]** Mike Burrows, "The Chubby lock service for loosely-coupled distributed systems," OSDI 2006. https://research.google/pubs/the-chubby-lock-service-for-loosely-coupled-distributed-systems/
- **[11]** Patrick Hunt, Mahadev Konar, Flavio Junqueira, Benjamin Reed, "ZooKeeper: Wait-free coordination for Internet-scale systems," USENIX ATC 2010. https://www.usenix.org/legacy/event/atc10/tech/full_papers/Hunt.pdf
- **[12]** Dan Ports and Kevin Grittner, "Serializable Snapshot Isolation in PostgreSQL," VLDB 2012. https://arxiv.org/abs/1208.4179
- **[13]** Diego Ongaro and John Ousterhout, "In Search of an Understandable Consensus Algorithm," USENIX ATC 2014. https://raft.github.io/raft.pdf
- **[14]** Peter Bailis, Alan Fekete, Michael Franklin, Ali Ghodsi, Joseph Hellerstein, Ion Stoica, "Coordination Avoidance in Database Systems," VLDB 2015. https://arxiv.org/abs/1402.2237
- **[19]** Leslie Lamport, "Time, Clocks, and the Ordering of Events in a Distributed System," CACM 21(7), 1978.
- **[20]** Cary Gray and David Cheriton, "Leases: An Efficient Fault-Tolerant Mechanism for Distributed File Cache Consistency," SOSP 1989.
- **[21]** Michael Fischer, Nancy Lynch, Michael Paterson, "Impossibility of Distributed Consensus with One Faulty Process," JACM 32(2), 1985.
- **[24]** Leslie Lamport, "Paxos Made Simple," ACM SIGACT News, 2001.
- **[28]** Jim Gray and Leslie Lamport, "Consensus on Transaction Commit," ACM TODS 31(1), 2006. https://www.microsoft.com/en-us/research/publication/consensus-on-transaction-commit/
- **[29]** James Corbett et al., "Spanner: Google's Globally-Distributed Database," OSDI 2012. https://research.google/pubs/spanner-googles-globally-distributed-database-2/
- **[30]** Hector Garcia-Molina and Kenneth Salem, "Sagas," SIGMOD 1987. https://www.cs.princeton.edu/research/techreps/598

**Books**

- **[25]** Martin Kleppmann, *Designing Data-Intensive Applications*, O'Reilly, 2017. Ch. 7 (transactions), ch. 8 (the trouble with distributed systems), ch. 9 (consistency and consensus).
- **[26]** Maurice Herlihy, Nir Shavit, Victor Luchangco, Michael Spear, *The Art of Multiprocessor Programming*, 2nd ed., Morgan Kaufmann, 2020.
