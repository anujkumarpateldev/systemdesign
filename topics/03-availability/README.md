# 03. Availability

> **Availability** is the fraction of time, or of requests, for which a system does what users need. A system is *available* when it answers correctly and fast enough, not merely when its processes are running.

Scalability (Topic 02) asked "what happens with 10x more load?" Availability asks "what happens when something breaks?", because at scale **something is always broken**. The goal is not zero failures. It is a system where the inevitable failures of parts don't become failures of the whole.

**After this topic you should be able to:**
- Do the maths: nines and downtime budgets, MTBF/MTTR, serial and parallel composition, quorum (k-of-n) availability, static-stability capacity, retry amplification, and why queues explode near 100% utilisation.
- Explain error budgets and burn-rate alerts (Google SRE).
- Explain faults vs failures, failover and its dangers (split brain, lost writes, fencing) from *Designing Data-Intensive Applications*.
- Apply the stability patterns from *Release It!*: timeouts, retries with backoff and jitter, circuit breakers, bulkheads, load shedding, graceful degradation, and AWS-style static stability and shuffle sharding.
- Handle errors deliberately: classify them (whose fault, transient or permanent, outcome known or not), decide what retries, breakers and SLOs should count, propagate deadlines, choose fallbacks and fail-open vs fail-closed, and park poison messages in dead letter queues.
- Tell the stories of real outages at AWS (2017 and 2025), GitHub, Meta, Cloudflare (2019 and 2025) and Google Cloud: what broke, why, and what changed.
- Run Snip with health checks, timeouts, a circuit breaker and a degraded mode, then kill its database and watch what users see.

---

## Table of contents
1. [Concept in depth](#1-concept-in-depth) (error handling is [§1.10](#110-error-handling-classify-contain-propagate-communicate))
2. [Factors to consider](#2-factors-to-consider)
3. [Real products](#3-real-products)
4. [Production incidents](#4-production-incidents)
5. [Interview angle](#5-interview-angle)
6. [Build piece: Snip stage 03](#6-build-piece-snip-stage-03)
7. [Sources and further reading](#7-sources-and-further-reading)

### The books this topic draws on

| Book / paper | What we take from it |
|---|---|
| **Beyer, Jones, Petoff, Murphy (eds.), *Site Reliability Engineering* (Google, O'Reilly 2016)**, and ***The Site Reliability Workbook*** (2018) | SLIs/SLOs, error budgets, burn-rate alerting, cascading failures, the availability table. Free at [sre.google/books](https://sre.google/books/) |
| **Treynor, Dahlin, Rau, Beyer, "The Calculus of Service Availability" (ACM Queue, 2017)** | Composing availability across dependencies; the "rule of the extra 9" |
| **Martin Kleppmann, *Designing Data-Intensive Applications* (O'Reilly 2017)**, ch. 1, 5, 8, 9 | Faults vs failures, leader failover and its pitfalls, unreliable networks and clocks, fencing tokens, consensus |
| **Michael Nygard, *Release It!* (2nd ed., Pragmatic Bookshelf 2018)** | Stability antipatterns (integration points, chain reactions, cascading failures) and patterns (timeouts, circuit breaker, bulkheads, shed load, fail fast, steady state) |
| **Amazon Builders' Library** (Brooker, Furr, MacCarthaigh) | Timeouts/retries/jitter, static stability, shuffle sharding, control vs data plane |
| **Mor Harchol-Balter, *Performance Modeling and Design of Computer Systems* (Cambridge 2013)** | Queueing theory behind "never run at 100% utilisation" |
| **gRPC status code guide, Google AIP-193, RFC 9457** | A shared vocabulary for errors: which are retryable, how to structure them, how to show them to API clients |

---

## 1. Concept in depth

### 1.1 Faults, errors and failures

From DDIA ch. 1 and classic dependability terminology:

- A **fault** is one component deviating from its spec: a disk dies, a process crashes, a packet is dropped, a config is wrong.
- A **failure** is the *system as a whole* stopping providing the service users need.
- **Fault tolerance** is designing so faults don't become failures.

You cannot prevent faults. At scale they are routine. Kleppmann's example: hard disks have a mean time to failure of roughly 10–50 years, so **in a cluster of 10,000 disks you should expect about one disk to die per day**. Availability engineering is about the *path* from fault to failure, and cutting it.

```mermaid
flowchart LR
    F[Fault<br/>disk dies, bad config,<br/>slow dependency] -->|not contained| E[Error spreads<br/>retries, blocked threads,<br/>overload]
    E -->|not contained| X[Failure<br/>users see errors]
    F -.->|redundancy, timeouts,<br/>isolation, degradation| OK[Users unaffected]
```

Fault classes, and the main defence for each:

| Fault class | Examples | Main defence |
|---|---|---|
| **Hardware** | Disk, server, rack, power, AZ | Redundancy, replication, multi-AZ |
| **Software** | Bugs that hit every node at once, leaks, bad regex | Staged rollouts, fast rollback, diversity, limits |
| **Human / operational** | Typos in commands, bad config pushes | Guard rails on tools, rate-limited changes, canaries, easy rollback |
| **Dependency / network** | Slow or failing downstreams, partitions, DNS | Timeouts, circuit breakers, fallbacks, static stability |
| **Load** | Spikes, retry storms, thundering herds | Load shedding, backpressure, rate limiting, retry budgets |

The incidents in §4 show that **software, human and dependency faults cause most large outages**, not hardware. Hardware faults are random and independent, so redundancy handles them well. Software and config faults are **correlated**: they hit every replica at once, so redundancy alone doesn't help.

### 1.2 Measuring availability

Two definitions, and you should know both:

```
Time-based:     A = uptime / (uptime + downtime)
Request-based:  A = successful requests / total valid requests      (Google SRE, ch. 3)
```

Request-based availability is what modern SRE practice prefers. It works for systems that are never fully "down" but partially failing, and it weights failures by how many users they hit. Define "successful" precisely: a 200 that took 30 seconds is not a success for a user-facing API. That's why an SLI usually combines status and latency ("requests served without 5xx in under 300 ms").

Vocabulary (SRE book ch. 4):
- **SLI** (indicator): the measured number. Example: proportion of redirects served without error in < 100 ms.
- **SLO** (objective): the target. Example: 99.9% over a rolling 30 days.
- **SLA** (agreement): the contract with consequences (refunds). Always looser than the SLO.

#### The nines

| Availability | Downtime per year | per month | per day |
|---|---|---|---|
| 99% ("two nines") | 3.65 days | 7.31 h | 14.4 min |
| 99.5% | 1.83 days | 3.65 h | 7.2 min |
| 99.9% ("three nines") | 8.77 h | 43.8 min | 1.4 min |
| 99.95% | 4.38 h | 21.9 min | 43.2 s |
| 99.99% ("four nines") | 52.6 min | 4.4 min | 8.6 s |
| 99.999% ("five nines") | 5.3 min | 26.3 s | 0.9 s |

Each extra nine cuts allowed downtime by 10x, and usually costs far more than 10x. At **four nines you have 4.4 minutes a month**: shorter than it takes a human to get paged, log in and understand the problem. So four nines or better requires **automated** detection and recovery. Humans can't be in the loop.

### 1.3 The maths of availability

#### MTBF and MTTR

```
A = MTBF / (MTBF + MTTR)
```

- **MTBF:** mean time between failures.
- **MTTR:** mean time to recovery, which itself is time to *detect* + *diagnose* + *mitigate*.

Example: a service fails once a month (MTBF ≈ 720 h).
- MTTR 1 hour → A = 720 / 721 = **99.86%**
- MTTR 30 minutes → A = 720 / 720.5 = **99.93%**

**Halving MTTR has the same effect as halving the failure rate**, and it is usually much cheaper: better alerts, one-click rollback, runbooks, automated failover. Every incident in §4 has a long MTTR story (S3's subsystems hadn't been restarted "for many years"; Meta's engineers needed physical access to data centres; GitHub's restores took hours). The SRE book makes the same argument: invest in fast mitigation, not only in prevention.

#### Serial composition: dependencies multiply

If a request needs *all* of N components, and they fail independently:

```
A_total = A_1 × A_2 × ... × A_N
```

| Setup | Availability |
|---|---|
| 5 dependencies at 99.9% each | 0.999⁵ = **99.50%** |
| 5 dependencies at 99.99% each | 0.9999⁵ = **99.95%** |
| Your service 99.5% × 4 deps at 99.9% | **99.10%** |

**A service can't be more available than the product of its hard dependencies.** This leads to the **rule of the extra 9** from "The Calculus of Service Availability": each critical dependency should be about one nine more available than the service that relies on it. If it can't be, you must make the dependency *non-critical*: cache its answers, degrade gracefully without it, or call it asynchronously.

#### Parallel composition: redundancy

If a request succeeds when *any* of N independent replicas is up:

```
A_total = 1 − (1 − A_1) × (1 − A_2) × ... × (1 − A_N)
```

| Setup | Availability |
|---|---|
| 2 replicas at 99% | 1 − 0.01² = **99.99%** |
| 2 replicas at 99.9% | 1 − 0.001² = **99.9999%** |

Redundancy is powerful **only if failures are independent.** In reality they are often correlated: same AZ, same power, same deploy, same config, same bug. A bad global config push (Cloudflare 2019, §4.5) takes out every replica simultaneously, so the formula's real result is just A_1. **Most availability engineering is the work of making failures independent**: separate AZs, staged rollouts, cells, diverse dependencies.

```mermaid
flowchart LR
    subgraph Serial["Serial: A = A1 × A2 × A3"]
        direction LR
        s1[LB 99.99%] --> s2[API 99.95%] --> s3[DB 99.95%]
    end
    subgraph Parallel["Parallel: A = 1 − (1−A1)(1−A2)"]
        direction LR
        p0[LB] --> p1[Replica 1 99%]
        p0 --> p2[Replica 2 99%]
    end
```

#### Quorums: k-of-n availability

Consensus systems (Raft, Paxos, ZooKeeper, etcd, Consul) and quorum databases (Cassandra, DynamoDB-style) need **at least k of n** nodes up. With independent node availability *a*:

```
A = Σ (from i = k to n) C(n, i) · aⁱ · (1 − a)ⁿ⁻ⁱ
```

| Cluster | Needs | Node availability 99% | Node availability 99.9% |
|---|---|---|---|
| 3 nodes | 2 (majority) | **99.970%** | 99.9997% |
| 5 nodes | 3 (majority) | **99.999%** | ≈ 100% |

Why majorities (DDIA ch. 9): a majority quorum guarantees that **any two quorums overlap in at least one node**, so two halves of a partitioned cluster can't both make decisions. That's what prevents split brain. The price: a 3-node cluster tolerates 1 failure, a 5-node cluster tolerates 2, and a 4-node cluster *still* tolerates only 1. That's why clusters have odd sizes.

#### Static stability: how much spare capacity?

AWS's **static stability** principle (Builders' Library): the system keeps working when a dependency is impaired, *without needing to make changes*, such as launching new instances. Applied to Availability Zones: if you run in N zones and want to survive losing one without scaling up, the remaining N − 1 zones must carry the full load.

```
capacity needed = N / (N − 1) × peak load
```

| Zones | Provision | Each zone runs at |
|---|---|---|
| 2 | 200% | 50% |
| 3 | 150% | ~66% |
| 4 | 133% | 75% |

AWS describes exactly this for 3 zones: overprovision by 50%, so each zone runs at about 66% of its tested capacity. Why not just autoscale after the failure? Because autoscaling is a **control-plane** action (launch instances, update DNS), and control planes have more moving parts and are more likely to be impaired during the very event you're recovering from. The **data plane** (serving requests with what's already running) is simpler and more reliable. The Slack 2021 incident in Topic 02 is a case study in recovery that depended on a struggling control plane.

#### Retry amplification

Retries are essential for transient faults, and dangerous during overload. If each of *d* layers makes up to *r* attempts:

```
worst-case load multiplier on the bottom layer = r^d
```

Three layers that each try 4 times (1 + 3 retries) can send **4³ = 64x** the original traffic to an already-struggling database. This is how a brief slowdown becomes a **retry storm** and then a full outage (*Release It!* calls the general pattern a **chain reaction**; the SRE book's chapter on cascading failures covers it in depth).

Defences:
1. **Retry at one layer only**, usually the one closest to the user or the one that knows the operation is idempotent.
2. **Retry budgets:** cap retries as a fraction of requests (for example, no more than 10% extra) rather than per request.
3. **Exponential backoff with jitter.** AWS's recommended "full jitter":
   ```
   sleep = random(0, min(cap, base × 2^attempt))
   ```
   Without jitter, every client that failed at the same moment retries at the same moment, creating synchronized waves (a **thundering herd**).
4. **Only retry what is safe:** idempotent operations, or ones carrying an idempotency key.

#### Queueing: why 100% utilisation means 0% availability

For a simple single-server queue (M/M/1 in queueing theory), with service time S and utilisation ρ (load ÷ capacity):

```
average response time  W = S / (1 − ρ)
```

| Utilisation ρ | Response time |
|---|---|
| 50% | 2 × S |
| 80% | 5 × S |
| 90% | 10 × S |
| 95% | 20 × S |
| 99% | 100 × S |

Latency doesn't grow linearly: it **explodes** as you approach capacity. Once latency passes the client's timeout, every request "fails" even though the server is busy doing work, which is wasted. Clients then retry, which raises ρ further. This is the mathematical reason for **headroom**, **load shedding** (reject early and cheaply when ρ is high) and **bounded queues**. AWS's 2025 fix for EC2 was literally "rate limit incoming work based on the size of the waiting queue" (§4.1).

#### Error budgets and burn rate

From the SRE book ch. 3: if your SLO is 99.9%, then **0.1% unreliability is a budget you are allowed to spend**: on risky deploys, experiments, maintenance.

```
error budget (30 days, 99.9% SLO) = 0.001 × 30 days = 43.2 minutes (or 0.1% of requests)
burn rate = observed error rate / (1 − SLO)
```

A burn rate of 1 uses exactly the whole budget in 30 days. A burn rate of **14.4** uses **2% of the monthly budget in one hour** (14.4 × 1 h ÷ 720 h = 0.02). *The Site Reliability Workbook* recommends **multi-window, multi-burn-rate alerts**: page on a fast burn (for example, 14.4x over 1 hour, confirmed over 5 minutes), open a ticket on a slow burn (for example, 1x over 3 days). This catches big outages fast without paging on noise.

The organisational idea matters as much as the maths: **when the budget is spent, feature launches stop and reliability work takes priority.** It turns the "ship fast vs keep it stable" argument into a number both sides agreed on beforehand.

### 1.4 Redundancy and failover

| Model | How it works | Failover time | Risk |
|---|---|---|---|
| **Active–passive** (primary/standby) | Standby replicates, takes over on failure | Seconds to minutes | Failover may lose unreplicated writes; standby may be cold |
| **Active–active** | All nodes serve traffic | Near zero (just stop routing to the dead one) | Needs conflict handling for writes; capacity for N−1 |
| **N+1 / N+2** | Enough spare that losing 1 (or 2) units is fine | Zero | Cost of idle capacity |

#### Failover is where data gets lost (DDIA ch. 5)

Automatic leader failover sounds simple: detect the leader is dead, pick a follower, reconfigure clients. Kleppmann lists what goes wrong:

1. **Lost writes.** With asynchronous replication, the new leader may not have the old leader's latest writes. When the old leader returns, its extra writes conflict. They are usually discarded.
2. **Split brain.** Two nodes both believe they are leader and both accept writes. Data diverges.
3. **Wrong timeout.** Too short and you fail over on a temporary slowdown (making things worse); too long and recovery is slow.
4. **Knock-on effects in other systems.** DDIA describes a GitHub incident from 2012 where an out-of-date MySQL follower was promoted. Its auto-increment counter lagged, so it reused primary keys that Redis also used, and some private data was disclosed to the wrong users.

**Fencing tokens** (DDIA ch. 8): every time a new leader or lock holder is chosen, it gets a monotonically increasing number. Storage rejects writes carrying an older token, so a "zombie" old leader that wakes up after a long GC pause can't corrupt data.

GitHub's 2018 incident (§4.2) is a real-world example of points 1 and 2: a 43-second network partition, a cross-country failover, and a day spent reconciling writes.

### 1.5 Stability patterns (*Release It!* and friends)

Nygard's central observation: **integration points (every call to another system) are the number one killer of systems.** Each one can hang, be slow, return garbage, or fail in ways you didn't anticipate. A slow dependency is worse than a dead one, because a dead one fails fast while a slow one ties up your threads (Little's Law from Topic 02: double the latency, double the concurrency).

```mermaid
flowchart LR
    C[Caller] --> T{Timeout<br/>set?}
    T -->|no| H[Thread blocked<br/>forever]
    T -->|yes| CB{Circuit<br/>open?}
    CB -->|open| FB[Fail fast:<br/>fallback or 503]
    CB -->|closed| B[Bulkhead:<br/>own small pool]
    B --> D[(Dependency)]
    D -->|errors pile up| CB
```

| Pattern | What it does | Prevents |
|---|---|---|
| **Timeouts** | Every network call has a deadline (connect + read). Propagate the remaining deadline downstream | Blocked threads, resource exhaustion |
| **Retries with backoff + jitter** | Retry transient failures, spread over time, within a budget | Failures from blips, without causing storms |
| **Circuit breaker** | After N failures, stop calling the dependency for a cool-down period; then let one trial call through (half-open) | Hammering a sick dependency; slow failures |
| **Bulkheads** | Separate pools (threads, connections, instances) per dependency or per customer class | One bad dependency or tenant sinking everything |
| **Load shedding** | Reject excess work early and cheaply (HTTP 503 / 429) when near capacity | The queueing explosion in §1.3 |
| **Backpressure** | Bounded queues; slow the producer instead of buffering forever | Memory blow-ups, unbounded latency |
| **Fail fast** | Check preconditions (circuit open, no capacity) before doing expensive work | Wasting work that will fail anyway |
| **Graceful degradation** | Serve a reduced experience: cached/stale data, defaults, hide non-critical features | Turning a partial fault into a total failure |
| **Steady state** | Everything that grows (logs, data, caches) has automatic cleanup | Slow-burn failures (full disks) |
| **Idempotency keys** | Client sends a unique key so the server can deduplicate retries | Double charges, duplicate records |

**Circuit breaker states:**

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Open: failures ≥ threshold
    Open --> HalfOpen: cool-down elapsed
    HalfOpen --> Closed: trial call succeeds
    HalfOpen --> Open: trial call fails
```

### 1.6 Health checks: liveness vs readiness

| Check | Question | If it fails | Should it check dependencies? |
|---|---|---|---|
| **Liveness** | Is the process alive and not deadlocked? | Restart the process | **No.** If the DB is down, restarting every app server doesn't help and causes a restart storm |
| **Readiness** | Can this instance serve traffic right now? | Take it out of the load balancer | Carefully. If *every* instance depends on the same DB, a DB outage makes all of them unready, and the LB has nowhere to send traffic |

That second point is subtle and it shows up in real incidents. AWS's 2025 NLB problem (§4.1) was health checks flapping and removing healthy capacity. The usual mitigations:
- Health checks test **local** health; dependency trouble is handled by circuit breakers and degradation.
- Load balancers **fail open**: if all targets look unhealthy, send traffic to all of them anyway ("panic mode", which Slack relied on in Topic 02).
- **Limit how much capacity health checks can remove** at once. That's AWS's post-incident "velocity control" for NLB.

### 1.7 Blast radius: cells, shuffle sharding and safe change

Redundancy handles independent faults. **Correlated** faults (bad deploys, bad configs, poison requests, a noisy tenant) need *isolation*: limit how many users one fault can reach.

- **Cells** (Shopify pods in Topic 02, AWS cells): independent copies of the whole stack, each serving a subset of customers. A failure hits one cell's customers.
- **Shuffle sharding** (AWS Route 53): give each customer a *random combination* of workers instead of a fixed shard. With 8 workers and 2 per customer there are C(8, 2) = **28 distinct combinations**, so a poison customer that kills its 2 workers fully overlaps with only 1/28 of other customers. With bigger pools the combinations explode and the overlap becomes tiny.
- **Staged rollouts:** deploy to one canary, then one cell, then one zone, then one region, with automatic halt on errors. Cloudflare's 2019 outage happened because WAF rule changes were allowed to skip staged rollout.
- **Rate-limited destructive actions:** tools that remove capacity must do it slowly and refuse to go below a minimum. AWS added exactly this after the 2017 S3 outage.

### 1.8 Disaster recovery: RPO and RTO

| Metric | Question | Driven by |
|---|---|---|
| **RPO** (recovery point objective) | How much data can we lose? | Replication mode (sync = 0, async = seconds), backup frequency |
| **RTO** (recovery time objective) | How long can we be down? | Standby readiness, automation, how practiced recovery is |

| Strategy | RTO | RPO | Cost |
|---|---|---|---|
| Backup and restore | Hours | Hours | $ |
| Pilot light (data replicated, compute off) | Tens of minutes | Seconds–minutes | $$ |
| Warm standby (scaled-down copy running) | Minutes | Seconds | $$$ |
| Multi-site active–active | ~Zero | ~Zero (with sync or conflict handling) | $$$$ |

**An untested recovery plan is a hope, not a plan.** S3 in 2017 and GitHub in 2018 both found that recovery took far longer than anyone expected. Meta credits its "storm" drills for its ability to recover in 2021.

### 1.9 Chaos engineering

Deliberately inject failures in production-like environments to verify that the system tolerates them. Netflix built **Chaos Monkey** to randomly terminate instances, forcing every service to tolerate instance loss as a routine event. Meta runs **storm drills** that take services, data centres or regions offline. The method:
1. Define steady state (an SLI).
2. Hypothesise it holds when X fails.
3. Inject X, with a small blast radius and a kill switch.
4. Compare. Any difference is a weakness to fix before it finds you.

### 1.10 Error handling: classify, contain, propagate, communicate

§1.5 gave us the tools: timeouts, retries, breakers, bulkheads, shedding, degradation. Each of them has to answer one question on every failure: **what kind of error is this, and what should I do about it?** Get that question wrong and the tools work against you. A retry turns a bad request into three bad requests; a breaker opens because users typed an alias that already exists; a fallback hammers the database it was meant to protect. Most resilience bugs are not missing patterns. They are **classification bugs**.

This section is about that decision logic, from the moment an error happens to the moment someone (a caller, a queue, a person) sees it.

```mermaid
flowchart LR
    E[Error happens] --> C["1. Classify<br/>whose fault? transient?<br/>outcome known?"]
    C --> R["2. React<br/>retry / fail fast /<br/>fallback / shed / park"]
    R --> P["3. Propagate<br/>translate, add context,<br/>keep the deadline"]
    P --> U["4. Communicate<br/>status code, machine code,<br/>message, Retry-After"]
    C -.-> O["Observe<br/>count by class, not just 'errors'"]
    R -.-> O
```

#### Error taxonomy: three questions

Every error can be placed by asking three questions:

1. **Whose fault is it?** The caller's (bad input, no permission), ours (a bug), a dependency's (database down, timeout), or nobody's (a business rule said no: alias taken, insufficient funds).
2. **Will trying again change the answer?** *Transient* errors (connection reset, leader election in progress, overload) usually clear on their own. *Permanent* errors (validation, not found, a null pointer on this input) give the same answer every time.
3. **Do we know what happened?** For a read, a failure means nothing happened. For a write that **timed out**, the outcome is **unknown**: the request may never have arrived, may have been applied with the reply lost, or may still be running. This third case is the one that causes double charges.

Those answers decide what each mechanism should do:

| Class | Examples | HTTP / gRPC | Retry? | Count toward the breaker? | Count against our SLO? |
|---|---|---|---|---|---|
| **Caller error** | Malformed body, unknown field, bad `Idempotency-Key` | 400 / `INVALID_ARGUMENT` | No: same input, same answer | **No**: the dependency is fine | No (but alert on a *sudden rise*, which usually means we broke a client) |
| **Auth** | Missing or expired token, no permission | 401, 403 / `UNAUTHENTICATED`, `PERMISSION_DENIED` | Only after refreshing the credential | No | No |
| **Not found** | Unknown short code | 404 / `NOT_FOUND` | No | No | No |
| **Business rule** | Alias already taken, insufficient funds, version conflict | 409, 422 / `ALREADY_EXISTS`, `FAILED_PRECONDITION`, `ABORTED` | No for `FAILED_PRECONDITION`; `ABORTED` means "redo the whole read-modify-write", not "resend" | **No**: the dependency answered | No |
| **Throttled** | Caller over its quota | 429 / `RESOURCE_EXHAUSTED` | Yes, after `Retry-After` | No | Usually no (it's the caller's quota), unless we throttle below what we promised |
| **Dependency unavailable** | Connection refused, pool exhausted, downstream 503 | 503 / `UNAVAILABLE` | Yes, with backoff and jitter, within a budget, at one layer | **Yes** | Yes |
| **Timeout** | No answer within the deadline | 504 / `DEADLINE_EXCEEDED` | Reads: yes. **Writes: only with an idempotency key** | **Yes** | Yes |
| **Overloaded (shed)** | We or a dependency rejected work to protect itself | 503 + `Retry-After` / `UNAVAILABLE` or `RESOURCE_EXHAUSTED` | Yes, but **not at every layer** (see load shedding below) | Yes, but expect it to clear | Yes |
| **Bug** | Null pointer, panic, assertion, unhandled exception | 500 / `INTERNAL`, `UNKNOWN` | No: deterministic bugs fail again | No (it's ours, not the dependency's) | Yes |
| **Poison input** | A message, request or config file that crashes whoever processes it | Crash, 500, or a stuck consumer | **No**: retrying spreads the crash | No | Yes |

The rule of thumb for HTTP is **4xx means the caller must change something, 5xx means we (or our dependencies) must**. For gRPC, the official guidance has a neat litmus test for three codes that are easy to confuse: use `UNAVAILABLE` if the client can retry just the failing call, `ABORTED` if it should retry at a higher level (restart a read-modify-write), and `FAILED_PRECONDITION` if it should not retry until the system state has been explicitly fixed [21].

#### Each mechanism counts something different

The table hides an important point: **a retry, a circuit breaker and an SLO each ask a different question, so they must count different errors.**

| Mechanism | Its question | Counts | Must not count |
|---|---|---|---|
| Retry | "Would trying again probably give a different, safe answer?" | Transient errors on idempotent (or keyed) operations | Caller errors, business rules, bugs, non-idempotent writes with unknown outcome |
| Circuit breaker | "Is this dependency sick?" | Timeouts, connection failures, `UNAVAILABLE`/503 **from the dependency** | Any answer the dependency gave on purpose: not found, conflict, validation, permission |
| SLO / error budget | "Did the user get what they should have?" | Server-side failures, and too-slow successes | Caller errors (but watch their rate) |
| Alerting | "Does a human need to act?" | Burn rate on the SLO (Topic 09) | Individual expected errors (a 404 is not an incident) |

**Worked example: the Snip bug.** In Topic 09's lab, the first run of the new structured logs showed `circuit postgres: closed -> open` right after a few `409 alias already taken` responses. The breaker's list of "dependency failure" exceptions was SQLAlchemy's `DBAPIError`. That looks right, but `DBAPIError` is also the parent class of `IntegrityError`, the exception for a unique-constraint violation. So **three users picking taken aliases in a row opened the breaker**, and the next link creations on that process got `503` even though Postgres was perfectly healthy. A business-rule answer was being counted as a sick dependency.

The fix has three parts, and each generalises:

1. **Classify with an allow-list of "the dependency didn't answer" errors**, not a base class. Snip now counts only `OperationalError`, `InterfaceError`, a pool timeout and its own client-side `DBCallTimeout`. Library exception hierarchies routinely put "the server said no" and "the server didn't answer" under the same parent.
2. **Treat everything else as a success for the breaker**, because the dependency answered. In Snip's `CircuitBreaker.call`, any exception outside `failure_types` calls `record_success()` before it is re-raised.
3. **Record the outcome as a label** (`ok`, `timeout`, `unavailable`, `conflict`) on every dependency call. That is what made the bug visible: a breaker transition next to the requests that caused it. Without the label, "DB errors went up" looked like a database problem.

The opposite bug is just as common: **counting too little**. An HTTP client that treats any response as success will never open a breaker on a dependency that returns `200 OK` with `{"error": "..."}` in the body, or one that answers with a fast `500` every time.

#### Unknown outcomes: timeouts on writes and idempotency keys

A timed-out write is the hardest case in the taxonomy, because "retry" and "don't retry" are both wrong without more information. Retrying may do the work twice; not retrying may lose it. The only clean way out is to make the retry **safe**: the client attaches an **idempotency key**, and the server remembers the result for each key.

The details that matter in practice (Topic 11 §1.10 covers the theory, "exactly once" and consumer-side deduplication):

- **Generate the key once per logical operation, before the first attempt**, and reuse it on every retry. A key generated per attempt is a very common bug: it makes every retry look like a new request.
- **Bind the key to the request.** If the same key arrives with a different body, it is a client bug: reject it rather than return the old result. Snip returns `422` for this, following Stripe's rule [23].
- **Store the key and the effect in one transaction**, so a crash can't leave a key with no effect or an effect with no key.
- **Replay the original response**, including errors that were final. Snip replays with an `Idempotent-Replayed: true` header so the client and the logs can tell.
- **Keep keys long enough to cover every retry**, including retries from queues and humans; Stripe keeps them for at least 24 hours [23].
- Concurrent requests with the same key: one wins; the other waits or gets a "request in progress" error (`409`), never a second execution.

AWS describes the same design for its own APIs, using the client token on EC2's `RunInstances` as the example, and adds a subtle requirement: a retry with the same token should get a *semantically equivalent* response (here is your instance), not an "already exists" error, so that callers don't need special cases for their own retries [20].

#### Deadlines, not just timeouts

§1.5 says "propagate the remaining deadline downstream". Here is why that matters. With a fixed **timeout per hop**, each service waits its own full timeout regardless of how long the caller has left. With a **deadline per request**, the whole call tree shares one budget.

```
User → API (deadline: 1,000 ms from now)
  API spends 80 ms, calls Profile with "950 ms left" minus a safety margin → 900 ms
    Profile spends 30 ms, calls DB with 850 ms
  ...
User gives up at 1,000 ms. Every hop also stops: no zombie work.
```

Without propagation, a database keeps executing queries for users who left long ago. Under load, that is a large share of the work, and it is the worst share: it consumes capacity at exactly the moment capacity is short (the SRE book's cascading-failures chapter calls this out explicitly [12]).

Rules:
- **Pass the remaining duration, not an absolute time**, unless clocks are tightly synchronised; clock skew between hosts silently shortens or extends deadlines. gRPC does this for you: a client deadline travels as a `grpc-timeout` header and becomes the server's context deadline [22]. Over plain HTTP you have to carry it yourself, in a header.
- **Check the deadline before expensive work and when taking work off a queue.** Snip's `run_db` does this: a database call that waited in the bulkhead queue past its deadline is dropped with "expired in queue", because its caller is already gone.
- **Retries must fit in what is left.** If the remaining budget is shorter than a typical attempt, fail now instead of starting an attempt that cannot finish.
- **Cancel downstream work** when the caller cancels or the deadline passes, where the stack supports it.

#### Fallbacks and degradation: choose deliberately

When a dependency fails, the options are roughly a ladder, from best to worst user experience:

| Fallback | Example | Watch out for |
|---|---|---|
| **Stale data** | Serve the last known redirect (Snip's stale cache), last price, cached recommendations | Staleness limits; never for money or permissions |
| **Default or static answer** | Generic recommendations, a default config shipped with the binary | Defaults that are wrong but look right |
| **Reduced feature** | Hide reviews, disable search suggestions, read-only mode | Users must be able to tell; keep the core journey |
| **Accept now, do later** | Take the order, charge the card asynchronously | Needs a durable queue and a way to tell the user if it later fails |
| **Fail fast with a clear error** | `503` with `Retry-After` | Better than hanging; this is the honest fallback |

Two cautions from Amazon's Builders' Library [19]:

- **Fallback code is rarely exercised, so it is often broken when it is finally needed, and it can make an outage worse.** Their example is an early Amazon.com outage (around 2001): when a cache of shipping-speed data failed, web servers fell back to querying the database directly, every web server process blocked on the database, and the entire website went down.
- Amazon prefers alternatives that run all the time: make the primary path more reliable; let the *caller* handle the failure (SDK retries); **push data proactively** so it is already there when the source fails (IAM credentials pushed to instances and valid for hours, which is static stability from §1.3); or run both paths continuously so "fallback" becomes failover. "If fallback is essential in a system, we exercise it as often as possible in production."

Snip's stale cache passes this test better than most fallbacks: it is *written* on every successful redirect, so the data is always being exercised, and the experiments in §6 deliberately drive the read path. Two more rules:

- **Mark degraded answers** (Snip sends `X-Snip-Degraded: stale`) so dashboards can count them and an SLO can decide whether they count as good. Silent degradation looks like health.
- **A fallback must not depend on the thing that failed.** A "fallback" that reads from the same overloaded database, or a status page hosted on the failing platform (S3 2017, §4.4), is not a fallback.

**Fail open or fail closed?** Some checks sit in the request path: authentication, rate limiting, quota, fraud, feature flags. When the checker itself fails, you must choose:

| Check | Fail open (allow) | Fail closed (deny) | Usual choice |
|---|---|---|---|
| Authentication / authorisation | Anyone gets in | Everyone locked out | **Closed**: a security hole is worse than an outage |
| Payment fraud check | Some fraud gets through | No one can pay | Depends on the money at risk; often open below a limit |
| Rate limiter / quota | Brief over-use | Total outage | **Open**: the limiter protects capacity, it shouldn't remove it |
| Feature-flag service | Use the last known or default flags | Features vanish | **Open** with cached flags |
| Config or rule file is invalid | Keep running with the last good one | Crash or reject traffic | **Keep last good**, and alert |

Google Cloud's June 2025 outage (§4.6) was a quota check that failed closed by crashing; the first remediation listed was to make such checks fail open. Decide per check, write the decision down, and test it.

#### Load shedding is an error-handling decision too

Shedding (§1.5) only works if the error it produces is handled well upstream:

- **Shed early and cheaply**, before parsing large bodies or calling dependencies. A rejection that costs as much as serving does not shed load.
- **Shed by priority.** Google's SRE book tags requests with criticality (`CRITICAL_PLUS`, `CRITICAL`, `SHEDDABLE_PLUS`, `SHEDDABLE`) and sheds the lowest first [24]. Netflix's API gateway does the same, putting requests a user is waiting on, such as starting playback, ahead of pre-fetch requests [25].
- **Tell callers which kind of "no" it is.** `429` means *you* are over your limit; `503` means *we* are overloaded. Both should carry `Retry-After`.
- **Stop retry amplification across layers.** Google's backends return an "overloaded; don't retry" error when other tasks are overloaded too, and only the layer immediately above the rejecting one retries [24]. They also cap retries at 3 attempts per request and at a 10% retry ratio per client.
- **Clients can throttle themselves.** In Google's adaptive throttling, each client tracks `requests` and `accepts` over the last two minutes and starts rejecting locally once requests exceed K × accepts (K is typically 2), so an overloaded backend stops receiving traffic it would only reject [24].

#### Poison messages and dead letter queues

In synchronous code, a failed request returns an error and is gone. In asynchronous code (Topic 08), a failed message **comes back**. A message that can never succeed (malformed, references a deleted record, triggers a bug) will be redelivered forever, burning capacity, and on an ordered stream such as a Kafka partition it **blocks every message behind it**. That is a *poison message*.

The taxonomy still applies, with one more destination:

```mermaid
flowchart LR
    Q[Main topic / queue] --> W[Consumer]
    W -->|ok| D[Done]
    W -->|transient error| R1["Retry queue<br/>delay 1 min"]
    R1 --> W2[Consumer] -->|still failing| R2["Retry queue<br/>delay 10 min"]
    R2 --> W3[Consumer]
    W3 -->|still failing after N attempts| DLQ[(Dead letter queue)]
    W -->|permanent error| DLQ
    DLQ --> H["Alert + owner +<br/>inspect, fix, redrive"]
    H -.redrive.-> Q
```

- **Transient errors** go to retry queues with increasing delays, so the main stream keeps flowing. This is Uber's design on Kafka: separate retry topics with growing delays, then a dead letter topic [26].
- **Permanent errors** go straight to the **dead letter queue (DLQ)**: retrying a malformed message five times only delays the inevitable.
- **Unknown errors** get a bounded number of attempts and then the DLQ. SQS does this with a redrive policy: after `maxReceiveCount` receives, the message moves to the DLQ [27].

A DLQ is only useful if it is operated:
- It has an **owner and an alert** on depth and on the age of the oldest message. An unwatched DLQ is a place where data goes to die quietly.
- Each parked message keeps the **original payload plus error metadata**: error class and message, attempt count, first and last failure time, consumer version, trace id.
- There is a **redrive** tool to replay messages once the bug is fixed, which means **consumers must be idempotent**: redrive is a deliberate duplicate delivery.
- Retention is **longer than the source queue's**. On SQS standard queues, a message's expiry is based on its *original* enqueue time, so a DLQ with the same retention as its source can delete messages almost as soon as they arrive [27].
- **Ordering:** parking one message lets later messages for the same key overtake it. If order matters per key (account balance events), park the whole key, or stop that key's processing, instead of skipping one message.

**Poison in synchronous systems** looks different but is the same idea: a "query of death" or a bad config file that crashes every server that reads it. Retrying it, or load balancers moving it to the next healthy server, spreads the crash. Both incidents in §4.6 and §4.7 are poison *configuration*: generated data that the code trusted. The defences are to **validate internal and generated input as strictly as user input**, roll it out in stages like code, detect crash loops, and keep the last good version.

#### Propagation: translate at every boundary

An error crossing a service boundary needs to be **translated**, not forwarded:

- **Translate to the caller's vocabulary.** If the Orders service gets `404` from the Profile service, the user didn't ask for a missing profile; passing the `404` up tells them their *order* doesn't exist. Map it to what it means for this caller (usually a `500` or a degraded response).
- **Don't forward "retryable" through layers that already retried.** If service B got `UNAVAILABLE` from C and already retried within its budget, returning `UNAVAILABLE` to A invites A to retry too: the r^d amplification from §1.3. Return something A won't retry, or a clear overload signal.
- **Wrap, don't replace.** Add context ("creating link: inserting row: unique violation on links.code") and keep the original as the cause (`raise ... from exc` in Python, `%w` in Go, the cause chain in Java). Keep the error's *identity* checkable after wrapping (`errors.Is`, `isinstance`), because classification depends on it: the Snip bug was a classification-by-class-hierarchy bug.
- **Carry structure, not just text.** A good error has a stable machine-readable reason, a human message, a retry hint and a correlation id. Google's API design guide (AIP-193) puts a stable `reason` and `domain` in an `ErrorInfo` detail, so clients branch on the reason, never on message text [28].
- **Never leak internals across a trust boundary.** Stack traces, SQL and hostnames go to logs, linked by the trace id; the external caller gets the id. This is a security concern (Topic 10), not only a tidiness one.
- **Fan-out:** when one of several parallel calls fails, decide up front whether the result is **partial** (return what you have, flag what's missing) or **all-or-nothing**. Search results can be partial; a bank statement cannot.

#### User-facing errors

The last hop is a person, or a developer writing a client:

- **Use a standard shape.** RFC 9457 (*Problem Details for HTTP APIs*, which replaced RFC 7807) defines `application/problem+json` with `type`, `title`, `status`, `detail` and `instance`, plus extension fields for things like per-field validation errors [29].
- **Say what happened and what to do next.** Separate "you can fix this" (which field is wrong and why) from "we're working on it" (a reference id and, when known, when to try again).
- **Status codes must tell the truth.** A `200` carrying an error body defeats load balancers, client retry logic, breakers and SLOs, all of which read the status code. A `500` for a validation error burns the error budget and may trip breakers in every caller.
- **Send `Retry-After` on `429` and `503`**, and make your own clients honour it.
- **In UIs:** keep what the user typed when a submit fails; disable double-submit or, better, send an idempotency key from the form; on "outcome unknown", say so honestly and check before offering to retry ("We're checking whether your payment went through").

#### Snip's error map

Snip already makes most of these decisions; reading its code with this section in mind is a good exercise (see [`app/snip/main.py`](../../app/snip/main.py) and [`app/snip/resilience.py`](../../app/snip/resilience.py)):

| Situation | Class | Snip's answer |
|---|---|---|
| Bad `Idempotency-Key` format | Caller error | `400`, no DB call |
| Reserved or taken alias | Business rule | `409`; the breaker records a *success* |
| Same key, different body | Caller error (client bug) | `422` |
| Same key, same body, retried | Unknown outcome made safe | Replays the first `201` with `Idempotent-Replayed: true` |
| Unknown short code | Not found | `404` |
| DB down, timed out or frozen | Dependency | Breaker counts it; redirects fall back to the stale cache with `X-Snip-Degraded: stale`; creates get a fast `503` with `Retry-After` |
| DB call waited too long in the bulkhead queue | Deadline passed | Dropped before running ("expired in queue") |
| Random code collides | Transient business conflict | Retry locally with a new code, up to 5 times, then `500` |
| Every DB call | All of the above | Outcome label `ok` / `timeout` / `unavailable` / `conflict` on the latency metric (Topic 09) |

### 1.11 Trade-offs summary

| Technique | Gains | Costs | Use when |
|---|---|---|---|
| Replication (multi-AZ) | Survives hardware/AZ loss | Cost, replication lag, failover complexity | Almost always for stateful tiers |
| Multi-region | Survives region loss | High cost, data consistency is hard (Topic 05) | When the SLA or regulation requires it |
| Timeouts + circuit breakers | Contain slow dependencies | Tuning; false trips | Every remote call |
| Retries | Mask transient faults | Amplification, duplicates | Idempotent ops, with backoff, jitter and a budget |
| Load shedding | Stay up under overload | Some users get errors | Any service that can be overloaded |
| Graceful degradation | Partial service beats none | Extra code paths to test | Non-critical features, stale-tolerant reads |
| Static stability | Survives control-plane failures | Idle capacity | Critical services |
| Cells / shuffle sharding | Small blast radius | Routing layer, ops complexity | Multi-tenant at scale |
| Staged rollouts | Catch bad changes early | Slower deploys | Every change, *including config* |
| Allow-list error classification (§1.10) | Breakers and retries react only to real dependency trouble | Must be maintained as libraries change; needs tests | Every breaker and retry policy |
| Idempotency keys | Writes with unknown outcomes become safe to retry | Key storage, one extra lookup, key lifecycle | Any non-idempotent write that may be retried (payments, orders, creates) |
| Deadline propagation | No zombie work; retries fit the caller's budget | Plumbing through every hop and thread pool | Multi-hop request paths |
| Fallback | Partial service during a dependency failure | Rarely exercised code that may itself fail or overload something | Only when it can be exercised continuously, or data can be pushed ahead of time |
| Fail open | Availability when a protective check fails | Brief loss of the protection (quota, rate limit) | Checks that protect capacity, not security |
| Fail closed | No security or money hole | The checker's outage becomes your outage | Authentication, authorisation, high-value payments |
| Retry queues + DLQ | Main stream keeps flowing; nothing is lost silently | Reordering, an operational queue to own, idempotent consumers | Every asynchronous consumer |
| Structured errors (RFC 9457, AIP-193) | Clients can branch on reasons, not text; consistent UX | Design effort; a contract to version | Any public or cross-team API |

---

## 2. Factors to consider

> Use this to work out *how much* availability a system needs and *where* it will break, before choosing patterns.

### 2.1 Think in levels

```mermaid
flowchart TB
    L1["1. Business: what does downtime cost? which features are critical?"] --> L2["2. Application: dependencies, state, idempotency"]
    L2 --> L3["3. Data: RPO/RTO, replication, consistency vs availability"]
    L3 --> L4["4. Infrastructure: zones, regions, control vs data plane, shared services"]
    L4 --> L5["5. Operations: change safety, detection, recovery practice"]
    L5 --> L6["6. People and cost: on-call, budget, compliance"]
```

**Questions to ask the interviewer:**
1. What's the availability target, and what does an hour of downtime cost?
2. Which user journeys are critical, and which can degrade?
3. Can we lose any data on failure (RPO)? How quickly must we recover (RTO)?
4. During a partition, is it better to be unavailable or to serve possibly stale data?
5. Single region, or must we survive a region outage?

### 2.2 Business level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Cost of downtime** | Revenue or safety lost per minute? | Set the SLO from this. Higher cost justifies multi-AZ, multi-region, cells | Payments and checkout warrant more nines than a recommendation widget |
| **Critical vs non-critical journeys** | What must work, and what can disappear? | Tiered SLOs; degrade non-critical features first | GitHub paused webhooks and Pages builds to protect core data integrity (§4.2) |
| **SLA commitments** | Contractual refunds? | SLO tighter than SLA; error budget policy | |
| **Compliance** | Must data stay in a region? | Region-scoped cells; limits multi-region failover options | |

### 2.3 Application level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Number of hard dependencies** | How many must be up for a request to succeed? | Serial maths: reduce them, cache them, make them async or optional | AWS 2025: many services had DynamoDB as a hard dependency (§4.1) |
| **Dependency behaviour** | Can they be slow, not just down? | Timeouts, circuit breakers, bulkheads | Netflix built Hystrix for this |
| **Idempotency** | Is it safe to retry each operation? | Idempotency keys; retry only safe ops | Payment APIs require idempotency keys |
| **State** | Does the app hold state that dies with the process? | Stateless app tier (Topic 02); externalise state | |
| **Poison inputs** | Can one bad request or rule crash every node? | Input limits, sandboxing, safe regex engines, shuffle sharding | Cloudflare 2019 regex (§4.5) |

### 2.4 Data level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **RPO** | Can we lose the last few seconds of writes? | 0 → synchronous replication or consensus; seconds → async replicas | GitHub reconciled "a few seconds of database writes" by hand (§4.2) |
| **RTO** | How fast must data be back? | Hot standby vs restore from backup; practice restores | GitHub's multi-TB restores "caused the process to take hours" |
| **Consistency vs availability** | During a partition, refuse or serve possibly stale data? | CP systems (refuse) vs AP systems (serve stale); covered in Topic 05 | GitHub chose integrity over availability |
| **Failover safety** | Can automatic failover lose or duplicate data? | Fencing tokens, quorum-based leader election, no cross-region auto-promotion | GitHub now prevents promotion across regions |

### 2.5 Infrastructure level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Fault domains** | What shares fate (host, rack, AZ, region, provider)? | Spread replicas across domains; N/(N−1) capacity | AWS static stability with 3 AZs at 150% |
| **Control plane vs data plane** | Does recovery need to launch, configure or re-register anything? | Static stability: pre-provision, cache config, keep serving without the control plane | AWS 2025: EC2 launches failed for hours after DNS was fixed (§4.1) |
| **Shared global services** | DNS, auth, config, service discovery: one copy for everything? | Regional isolation, local caching of their answers, fail static | Meta's DNS withdrew itself; Roblox's Consul (Topic 02) |
| **Network** | Partitions between DCs? | Quorums placed so one partition can't split-brain; partition tests | GitHub's 43-second partition |
| **Health-check design** | Can health checks remove healthy capacity? | Local checks, fail-open, velocity limits | AWS NLB velocity control after 2025 |

### 2.6 Operations level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Change safety** | How fast does a bad change reach every server? | Staged rollouts *including config*, canaries, automatic rollback | Cloudflare WAF rules skipped staging (§4.5) |
| **Destructive tooling** | Can one command remove too much? | Rate limits, minimum-capacity safeguards, dry runs | S3 2017 playbook typo (§4.4) |
| **Detection (MTTD)** | How fast do we notice, and does monitoring survive the outage? | SLO burn-rate alerts; monitoring outside the failure domain | S3's status dashboard depended on S3 |
| **Recovery (MTTR)** | Has full recovery ever been practised? | Game days, chaos experiments, restore drills, cold-start tooling | S3's subsystems hadn't been fully restarted "for many years"; Meta's storm drills helped |
| **Access during outage** | Can engineers reach systems when the network/auth is down? | Out-of-band access, break-glass procedures, practiced | Meta needed people on site; Cloudflare engineers couldn't log in |

### 2.7 People and cost

| Factor | Question | Strategies that fit |
|---|---|---|
| **On-call capacity** | Is there a human awake to respond? | If not, you need automation for anything above ~99.9% |
| **Budget** | Can we afford idle capacity and extra regions? | Spend on the critical path only; degrade the rest |
| **Team skill** | Can the team operate multi-region or consensus systems? | Prefer managed services and simpler designs if not |

### 2.8 Symptom → cause → first fix

| Symptom | Likely cause | First fix |
|---|---|---|
| All instances "unhealthy" at once | Health checks include a shared dependency | Make checks local; LB fail-open |
| Errors grow *after* a dependency recovers | Retry storm or thundering herd | Backoff with jitter, retry budget, gradual re-admission |
| Latency climbs, then everything times out | Queue saturation (ρ → 1) or slow dependency holding threads | Load shedding, timeouts, circuit breaker, bulkheads |
| Outage started right after a deploy/config push | Bad change, not staged | Roll back first, debug later; add staged rollouts |
| Recovery takes hours though the cause was fixed in minutes | Cold caches, backlogs, control-plane congestion, untested restart | Rate-limit work by queue size, warm caches, practise cold start |
| Failover happened but data is missing | Async replication + automatic promotion | Fencing, quorum election, reconcile; reconsider RPO |
| You can't tell what's happening | Monitoring shares the failure domain | Host monitoring and status pages independently |
| Circuit breaker opens while the dependency is healthy | Breaker counts business or caller errors (409, 404, validation) | Classify with an allow-list of "didn't answer" errors (§1.10) |
| Duplicate orders, charges or records after timeouts | Writes retried without idempotency keys, or a new key per attempt | One key per logical operation, stored with the effect |
| Dependency busy even after users give up | Timeouts per hop, no deadline propagation | Propagate the remaining deadline; drop expired work from queues |
| One partition's consumer lag grows forever | Poison message redelivered at the head of the partition | Bounded attempts, retry topics, dead letter queue |
| Every server crashes on the same input or config | Query or config of death, spread by retries or a global push | Validate generated input like user input; stage config; keep last good |
| A 200 response with an error inside; SLO looks fine | Status codes that lie | Use real status codes and structured error bodies |

### 2.9 Worked example: Snip

| Factor | Snip | So we use |
|---|---|---|
| Business | Redirects are critical (broken links everywhere); creating links is less so | Redirect SLO 99.9%; create can return 503 under trouble |
| Dependencies | One hard dependency: Postgres | Timeouts + circuit breaker; stale-on-error cache for redirects |
| Idempotency | Redirect GET is safe to retry; POST /links is not (would create two codes) | nginx retries GETs only; `POST /links` accepts an `Idempotency-Key` (added in Topic 11) |
| Error classes | Taken alias (409) is a business answer; a DB timeout is a sick dependency | Breaker counts only connection errors and timeouts (the Topic 09 bug, §1.10) |
| Data | Losing a just-created link is bad but rare | Async Postgres replica later (Topic 05); RPO of seconds is acceptable |
| Infrastructure | Single host today | Liveness ≠ readiness; LB routes around dead replicas |
| Operations | Solo maintainer | Simple, automatic behaviour; a script to practise failures |

---

## 3. Real products

### 3.1 Google: SLOs and error budgets as an operating model

Google's SRE practice treats 100% as the wrong target: users can't tell 99.999% from 100% because their own devices and networks are far less reliable, and every extra nine slows feature work. Instead, each service has an SLO; the gap to 100% is the **error budget**; product and SRE teams agree in advance that when the budget is exhausted, launches pause. *The Site Reliability Workbook* adds a sample **error budget policy** and multi-window burn-rate alerting.

Sources: [SRE book ch. 3, "Embracing Risk"](https://sre.google/sre-book/embracing-risk/); [Workbook, "Implementing SLOs"](https://sre.google/workbook/implementing-slos/); [Workbook, "Example Error Budget Policy"](https://sre.google/workbook/error-budget-policy/)

### 3.2 AWS: static stability, cells and shuffle sharding

- **Static stability:** services are designed so the **data plane** keeps working when the **control plane** is impaired. With 3 AZs, capacity is overprovisioned by 50% so losing a zone needs no new instances.
- **Zonal vs regional calls:** if a request chain calls a regional service that can pick a bad AZ at each hop, the chance of avoiding a bad AZ falls as (2/3)ᴺ; keeping calls within a zone keeps it at 2/3. That's why AWS builds some services, like the NAT gateway, as zonal.
- **Shuffle sharding:** Route 53 assigns each customer a random combination of name servers, so an attack or poison request against one customer affects very few others.

Sources: [Builders' Library, "Static stability using Availability Zones"](https://aws.amazon.com/builders-library/static-stability-using-availability-zones/); [Builders' Library, "Workload isolation using shuffle-sharding"](https://aws.amazon.com/builders-library/workload-isolation-using-shuffle-sharding/); [Builders' Library, "Timeouts, retries, and backoff with jitter"](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/)

### 3.3 Netflix: circuit breakers and chaos engineering

- **Hystrix** (2012) wrapped every dependency call in a command with a timeout, a bounded thread pool (a bulkhead) and a circuit breaker, plus a fallback. With dozens of dependencies per request, even very reliable ones multiply down (serial composition), so isolating each was essential. Hystrix is now in maintenance mode; the ideas live on in libraries such as Resilience4j and in service meshes.
- **Chaos Monkey** randomly terminates production instances so teams must build services that survive instance loss.

Sources: [Netflix Hystrix wiki: "How it Works"](https://github.com/Netflix/Hystrix/wiki/How-it-Works); [Netflix Chaos Monkey](https://github.com/Netflix/chaosmonkey)

### 3.4 Meta: storm drills

Meta regularly runs "storm" exercises that take a service, a data centre or an entire region offline to test recovery. After the October 2021 outage (§4.3) Meta wrote that these drills gave it the confidence to bring services back carefully, while acknowledging they had never simulated the *global backbone* going down.

Source: [Meta Engineering, "More details about the October 4 outage"](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)

### 3.5 Shopify: pods for blast radius

Covered in Topic 02 §3.1. The availability angle: each pod has its own datastores and a recovery data centre, and Pod Mover can move a pod "in a minute without dropping requests or jobs." One pod failing does not become a platform outage.

---

## 4. Production incidents

### 4.1 AWS us-east-1, October 19–20, 2025: a DNS race condition and a slow recovery

**Context:** DynamoDB's regional endpoint is used by customers and by many AWS services internally. Its DNS is managed by automation: a **DNS Planner** produces plans, and **DNS Enactors** apply them across "hundreds of thousands of DNS records."

**What broke:** From 11:48 PM PDT on October 19, DNS for the DynamoDB endpoint in us-east-1 resolved to **nothing**. Everything that needed DynamoDB in the region failed, including AWS services built on it. Full recovery took until 2:20 PM PDT on October 20, about **14.5 hours**.

**Root cause:** "a latent race condition in the DynamoDB DNS management system that resulted in an incorrect empty DNS record."
1. Enactor A was unusually delayed while applying an old plan.
2. Meanwhile, Enactor B applied a newer plan and then ran clean-up, deleting plans "many generations older," including the one A was still applying.
3. A's staleness check had passed earlier, so it overwrote the newer plan with its old one, then B's clean-up deleted that old plan, removing every IP for the endpoint.
4. The resulting state was inconsistent, and the automation could not repair it: it "required manual operator intervention."

**Why recovery took far longer than the DNS fix (2:25 AM):**
- **EC2:** the system that manages leases on physical hosts (DWFM) had lost them during the DynamoDB outage. Re-establishing leases at once was too much work and it "entered a state of congestive collapse". This is the queueing explosion from §1.3 in a real control plane. Engineers had to throttle and restart it. A networking backlog followed. EC2 launches were not fully normal until 1:50 PM.
- **Network Load Balancer:** new instances weren't fully propagated, so health checks flapped; that triggered automatic AZ DNS failover, which **removed healthy capacity**. Automatic failover was disabled at 9:36 AM.
- Some systems, such as Lambda's SQS poller, "did not recover automatically."

```mermaid
sequenceDiagram
    participant P as DNS Planner
    participant A as Enactor A (slow)
    participant B as Enactor B
    participant DNS as Route 53 record
    P->>A: plan N (old)
    P->>B: plan N+k (new)
    B->>DNS: apply plan N+k
    A->>DNS: apply plan N (stale check passed earlier)
    B->>B: clean up old plans (deletes plan N)
    Note over DNS: record now EMPTY
    Note over DNS: DynamoDB unreachable, then EC2 and NLB recovery issues
```

**Fixes:** DNS automation disabled worldwide until the race is fixed and protections against applying incorrect plans are added; NLB gets "a velocity control mechanism to limit the capacity a single NLB can remove"; EC2 gets recovery test suites and throttling that will "rate limit incoming work based on the size of the waiting queue."

**Lessons:**
- **Serial composition at cloud scale:** one hard dependency (DynamoDB) took out many services built on it.
- **Recovery is its own workload.** The DNS fix took minutes; draining the backlogs took hours. Design recovery paths with load limits (§1.3) and test them.
- **Automatic failover and health checks can remove healthy capacity.** Limit how fast they act.
- **Concurrency bugs hide for years** and appear under unusual timing. Make automation check its preconditions at the moment it acts.

Source: [AWS, "Summary of the Amazon DynamoDB Service Disruption in the Northern Virginia (US-EAST-1) Region"](https://aws.amazon.com/message/101925/)

### 4.2 GitHub, October 21, 2018: 43 seconds of partition, 24 hours of degradation

**Context:** GitHub ran MySQL clusters with **Orchestrator**, which manages topology and performs automatic failover using Raft consensus across its own nodes in East Coast, West Coast and cloud locations.

**What broke:** At 22:52 UTC, routine maintenance replacing "failing 100G optical equipment" cut connectivity between the East Coast hub and the primary East Coast data centre for **43 seconds**.

**Root cause:** During those seconds, Orchestrator nodes on the West Coast and in the cloud formed a quorum and **promoted West Coast databases to primary**. When connectivity returned, applications started writing to the new West Coast primaries. But the East Coast primaries held **writes that had not replicated** west. Now both sides had writes the other lacked. This is DDIA's "lost writes" and "split brain" failure modes from §1.4 in real life.

**Why recovery took 24 hours 11 minutes:** GitHub chose to **"prioritize data integrity over site usability and time to recovery."**
- Failing back to the East Coast immediately would have lost the West Coast writes; staying West would have made the site unusable due to cross-country latency.
- They restored from backups and re-replicated. Restoring multi-terabyte backups from remote storage "caused the process to take hours," and replica catch-up followed a decay curve rather than the linear estimate.
- They paused webhooks and Pages builds. Over "five million hook events and 80 thousand Pages builds" queued up. About 200,000 webhook payloads expired past an internal TTL and were dropped.
- "No user data was lost," but a few seconds of writes needed manual reconciliation (the busiest cluster had 954 writes in the affected window).

**Fixes:** Orchestrator configured to **never promote primaries across regions**; moving toward an active/active/active multi-data-centre design with N+1 redundancy at the facility level; more chaos engineering and fault injection.

**Lessons:**
- **Automatic failover is a trade-off, not a free win.** A failover on a 43-second blip cost a day. Timeouts and promotion rules must reflect the cost of being wrong.
- **Under a partition you choose between availability and consistency** (Topic 05). GitHub chose consistency, deliberately.
- **Your RTO is how long a restore *actually* takes**, which you only know if you practise.

Source: [GitHub, "October 21 post-incident analysis"](https://github.blog/2018/10/30/oct21-post-incident-analysis/)

### 4.3 Meta (Facebook, Instagram, WhatsApp), October 4, 2021: the backbone and DNS disappear

**What broke:** All of Meta's apps became unreachable worldwide for hours.

**Root cause:**
1. During routine maintenance, "a command was issued with the intention to assess the availability of global backbone capacity, which unintentionally took down all the connections in our backbone network."
2. "A bug in that audit tool prevented it from properly stopping the command."
3. Meta's DNS servers are designed to **withdraw their BGP route advertisements** if they can't reach the data centres, a sensible health-based design for a single site. But with the whole backbone down, *every* DNS server withdrew at once, so the rest of the internet could no longer find Meta at all, even though the DNS servers themselves were running.

**Why recovery was slow:**
- Remote and out-of-band access were down, and internal tools also depended on the broken network and DNS. Engineers had to go to the data centres in person, and physical security, designed to be hard to bypass, "slowed us down."
- Bringing everything back at once risked a power and load surge: data centres had seen dips in power usage "in the range of tens of megawatts." Services were restored gradually.

**Lessons:**
- **A health check that's right locally can be catastrophic globally** (all DNS servers withdrew at once). Consider what happens when *every* instance's health check fails together.
- **Your recovery tools must not depend on the thing that broke.** Out-of-band access matters.
- **Practise big failures.** Storm drills helped, but no drill had covered the backbone itself.
- **Tooling guard rails:** an audit tool that's supposed to block dangerous commands is itself a critical system.

Source: [Meta Engineering, "More details about the October 4 outage"](https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/)

### 4.4 AWS S3, February 28, 2017: one typo, four hours

**What broke:** At 9:37 AM PST, an engineer debugging the S3 billing system ran an established playbook command to remove a few servers. "One of the inputs to the command was entered incorrectly and a larger set of servers was removed." Those servers supported S3's **index** subsystem (metadata for every object, needed for GET, LIST, PUT and DELETE) and **placement** subsystem (allocates storage for new objects). Both needed a full restart. S3 in us-east-1 was unavailable, and so were the many services and websites built on it.

**Why recovery was slow:** "We have not completely restarted the index subsystem or the placement subsystem in our larger regions for many years." S3 had grown enormously, so the restart and its integrity checks took far longer than expected. Index recovered at 1:18 PM and placement at 1:54 PM, **about 4 hours 17 minutes** after the command.

**Monitoring irony:** the AWS Service Health Dashboard's admin console itself depended on S3, so AWS couldn't update its own status page for the first two hours and used Twitter instead.

**Fixes:** the tool now removes capacity more slowly and has "safeguards to prevent capacity from being removed when it will take any subsystem below its minimum required capacity level"; S3 accelerated splitting the index into smaller **cells** to reduce blast radius and restart time; the dashboard was made to run across multiple regions.

**Lessons:**
- **Human error is a system design problem.** Make the safe thing easy and the dangerous thing slow.
- **Things that are never restarted can't be restarted quickly.** Practise cold starts.
- **Cells shrink both blast radius and MTTR**, because smaller units restart faster.
- **Your status page must not share fate with your product.**

Source: [AWS, "Summary of the Amazon S3 Service Disruption in the Northern Virginia (US-EAST-1) Region"](https://aws.amazon.com/message/41926/)

### 4.5 Cloudflare, July 2, 2019: one regex, every CPU, 27 minutes

**What broke:** Cloudflare's network returned 502 errors globally for about 27 minutes.

**Root cause:** a new WAF (web application firewall) managed rule included "a regular expression that backtracked enormously and exhausted CPU used for HTTP/HTTPS serving." CPU hit nearly 100% on every core handling HTTP traffic across the network. The deployment process for WAF rules allowed global pushes. Unlike code releases, rule changes **skipped staged rollout**, so the bad rule hit every server within moments. This is the textbook correlated failure: thousands of redundant servers, one shared input, one simultaneous failure.

**Why mitigation took longer than it should have:** the global WAF kill switch existed, but engineers had trouble reaching internal systems: the outage affected the tools they needed, some credentials had timed out, and the bypass procedure "wasn't well-trained on."

**Fixes:** staged rollouts for rule changes (with emergency global deploys kept for active attacks); CPU-exhaustion protection; performance profiling of rules in tests; moving to a regex engine with linear-time guarantees (re2 or Rust's regex, which avoid catastrophic backtracking).

**Lessons:**
- **Redundancy doesn't help against correlated faults.** Config and data changes need the same staged rollout as code.
- **Bound the cost of every input.** Use algorithms with guaranteed worst-case behaviour on the hot path.
- **Kill switches only work if people can reach them and have practised using them.**

Source: [Cloudflare, "Details of the Cloudflare outage on July 2, 2019"](https://blog.cloudflare.com/details-of-the-cloudflare-outage-on-july-2-2019/)

### 4.6 Google Cloud, June 12, 2025: a blank field, a null pointer, and no backoff

**Context:** Service Control is the Google component that checks authorisation, policy and quota for API requests across Google Cloud and Google Workspace. It runs in every region and reads quota policy from Spanner tables that replicate globally.

**What broke:** From about 10:49 PDT, Google Cloud and Workspace APIs returned `503`s worldwide. Most regions recovered within about two hours; us-central1 took about three, and some products had a longer tail of recovery [17].

**Root cause:**
- On May 29, a new feature added a quota-policy check to Service Control. The new code path was only reached by a particular kind of policy, so the region-by-region rollout never exercised it. In Google's words, the change "did not have appropriate error handling nor was it feature flag protected."
- On June 12, a policy change containing **unintended blank fields** was written to Spanner and replicated to every region within seconds. Every Service Control instance that read it followed the new path, hit a **null pointer**, and crashed. On restart it read the same policy and crashed again: a global **crash loop**, caused by one piece of poison configuration.
- Engineers identified the cause and had a "red button" (disable the path) ready in about 25 minutes. But as Service Control tasks restarted in the largest region, they **all hit the same Spanner table at once**. "Service Control did not have the appropriate randomized exponential backoff implemented to avoid this." The herd overloaded the database, and us-central1 needed throttled restarts and traffic moved to other databases to recover.

**Fix:** The red button disabled the failing path. Long-term commitments included: modularise Service Control so a failing check **fails open** and API serving continues; put critical binary changes behind feature flags that are off by default; improve static analysis and testing for error handling; audit systems for randomised exponential backoff; and propagate globally replicated data incrementally rather than everywhere at once.

**Lesson:** this outage is the error-handling section in one story. An unhandled **permanent** error (a null pointer on bad input) was turned into a total outage by a **fail-closed** policy check, spread instantly by **unstaged data**, and prolonged by **retries without jitter**. Each layer had a standard defence that was missing.

Source: [Google Cloud, "Multiple GCP products are experiencing Service issues," incident report](https://status.cloud.google.com/incidents/ow5i3PPK96RduMcb1SsW)

### 4.7 Cloudflare, November 18, 2025: an `unwrap()` on a file that got too big

**Context:** Cloudflare's proxy runs a Bot Management module on every request. The module loads a "feature file" of machine-learning features that is regenerated every five minutes from a ClickHouse query and pushed to the whole network.

**What broke:** From 11:20 UTC, a large share of Cloudflare's traffic received `5xx` errors, and with it a large share of the web. Core traffic was mostly flowing again by 14:30; everything was resolved at 17:06 [18].

**Root cause:**
- A ClickHouse permissions change (deployed 11:05) made the metadata query behind the feature file return **duplicate rows**, so the file roughly **doubled in size**.
- The proxy preallocates memory for at most **200 features** (about 60 were in use). The new file exceeded the limit. In the newer FL2 proxy, written in Rust, the error was handled with `unwrap()`, which **panics** on an error: `thread fl2_worker_thread panicked: called Result::unwrap() on an Err value`. Panicking workers returned `5xx`.
- In the older FL proxy the same file produced no errors, but every request got a bot score of **zero**, so customers with rules blocking bots blocked real users: a silent, wrong fallback.
- Because the ClickHouse cluster was being updated gradually, each five-minute regeneration produced either a good or a bad file depending on which node ran the query. The network **failed, recovered and failed again**, which at first looked like an attack. It settled into failure once every node produced bad files.

**Fix:** Stop generating and propagating the bad file, insert a known-good one, restart the proxies. Long-term: **treat Cloudflare-generated configuration files with the same validation as user input**, add more global kill switches for features, stop core dumps and error reports from consuming system resources during an incident, and review the failure modes of error conditions across all core proxy modules.

**Lesson:** internal, generated data is still input. A hard limit is fine, but **exceeding it is a classification decision**: "keep the last good file and alert" is very different from "crash the worker". And as with Cloudflare's 2019 outage (§4.5), a global config push with no staged rollout turned one bad file into a global outage.

Source: [Cloudflare, "Cloudflare outage on November 18, 2025"](https://blog.cloudflare.com/18-november-2025-outage/)

### 4.8 Patterns across these incidents

| Incident | Trigger | Correlated? | Made worse by | Key missing defence |
|---|---|---|---|---|
| AWS 2025 | Race condition in automation | Yes (one endpoint, many dependents) | Recovery backlog, health-check failover | Velocity limits; load-limited recovery |
| GitHub 2018 | 43 s network partition | No | Automatic cross-region promotion | Promotion rules matching the cost of being wrong |
| Meta 2021 | Command + tool bug | Yes (whole backbone) | DNS health design, no out-of-band access | Guard rails; independent recovery access |
| S3 2017 | Typo in a command | Yes (shared subsystem) | Untested cold restart; status page on S3 | Rate-limited removals; cells |
| Cloudflare 2019 | Bad regex in config | Yes (every server) | No staged rollout for config | Staged rollout; bounded regex |
| Google Cloud 2025 | Blank fields in replicated policy data | Yes (every region in seconds) | Fail-closed check; restarts without backoff | Error handling + feature flag; fail open; jittered backoff |
| Cloudflare 2025 | Generated file over a size limit | Yes (every proxy) | `unwrap()` panic; flapping looked like an attack | Validate generated config; keep last good; kill switch |

The pattern to remember for interviews: **big outages come from correlated faults (changes, configs, shared dependencies), and long outages come from untested recovery paths.** The two 2025 incidents add a third: **an unhandled error on bad internal data is a correlated fault**, because every server reads the same data.

---

## 5. Interview angle

### 5.1 Common questions and how to answer

**Q1. "How would you make this system highly available?"**
1. Clarify the target (nines) and the critical journeys; convert to a downtime budget.
2. Remove single points of failure: redundancy in every tier, across fault domains (AZs), with N/(N−1) capacity.
3. Contain dependency failures: timeouts, circuit breakers, bulkheads, graceful degradation, and retries with backoff and jitter only where idempotent.
4. Protect against overload: load shedding, rate limiting, autoscaling with headroom.
5. Limit blast radius of bad changes: staged rollouts, cells.
6. Detect and recover fast: SLO burn-rate alerts, automated failover with fencing, practised recovery.

**Q2. "Our service depends on 6 services at 99.9%. What's our availability?"**
0.999⁶ ≈ 99.4%, about 4.3 hours a month. Then say how to improve it: make some dependencies non-critical (cache, async, degrade), or ask for an extra nine from the critical ones.

**Q3. "What's the difference between liveness and readiness checks? Should a health check call the database?"**
See §1.6. Liveness: local only. Readiness: be careful about shared dependencies, because all instances failing readiness together is an outage; load balancers should fail open.

**Q4. "How do retries cause outages?"**
Amplification r^d, synchronised retries without jitter, retrying non-idempotent operations. Fixes: one retry layer, budgets, backoff with full jitter, idempotency keys, circuit breakers.

**Q5. "Explain a circuit breaker. When does it help, when does it hurt?"**
States closed → open → half-open. Helps against slow or failing dependencies and gives them room to recover. Hurts if thresholds are too sensitive (trips on noise) or if there's no sensible fallback.

**Q6. "Active–passive or active–active?"**
Active–passive is simpler for writes but risks lost writes on failover and slower recovery. Active–active gives near-zero failover but needs N−1 capacity and a conflict strategy for writes. Mention GitHub 2018.

**Q7. "What's an error budget?"**
1 − SLO; a shared, pre-agreed allowance of unreliability. Spend it on velocity; when it's gone, freeze risky changes. Mention burn-rate alerts.

**Q8. "What are RPO and RTO? How do they affect the design?"**
§1.8. RPO 0 needs synchronous replication or consensus (higher write latency); RTO near 0 needs hot standby or active–active.

**Q9. "How do you decide which errors to retry?"**
Ask three questions (§1.10): is it transient, is the operation safe to repeat, and is there budget left? Retry `UNAVAILABLE`/503 and timeouts on reads, with backoff, jitter and a retry budget, at one layer. Never retry caller errors, business rules or bugs. Retry a timed-out write only with an idempotency key. Respect `Retry-After` and "overloaded; don't retry" signals.

**Q10. "What should a circuit breaker count as a failure?"**
Only evidence that the dependency is sick: timeouts, connection failures, 503s from it. Not 404s, conflicts or validation errors, which are the dependency working. Tell the Snip story: a base-class exception list made "alias already taken" open the breaker, and healthy-database creates got 503s. Fix: allow-list, plus an outcome label on every call so it is visible.

**Q11. "A payment request to your provider times out. What do you do?"**
The outcome is unknown. Don't blindly retry and don't report failure. Retry with the *same* idempotency key (generated before the first attempt), within the deadline; if still unknown, record the payment as pending and reconcile (query the provider by key, or wait for its webhook). Tell the user it is being confirmed, not that it failed.

**Q12. "How would you handle failures in a queue consumer?"**
Classify: transient errors go to delayed retry queues with backoff; permanent errors go straight to a dead letter queue; unknown errors get bounded attempts then the DLQ. The DLQ has an owner, alerts on depth and age, the payload plus error metadata, and a redrive tool, so consumers must be idempotent. If ordering matters per key, park the key rather than skip the message.

**Q13. "Your rate limiter (or auth service) is down. Fail open or fail closed?"**
Depends on what the check protects. Capacity protection (rate limits, quotas) fails open, ideally with a local fallback limit: Google Cloud 2025 is the example of a quota check that took everything down. Security checks (authentication, authorisation) fail closed. Say which you chose and that you test it.

### 5.2 Mistakes that cost points
- Saying "add a replica" without thinking about **correlated failures** (same AZ, same deploy, same config).
- Promising five nines without a plan for automated detection and recovery.
- Retrying everything, at every layer, with no jitter.
- Health checks that call every dependency.
- Treating failover as free: no mention of lost writes, split brain or fencing.
- Forgetting the human side: deploys and config pushes cause most outages.
- Ignoring recovery: cold caches, backlogs and thundering herds after the fix.
- Treating "errors" as one number: no difference between caller errors, business rules, dependency failures and bugs.
- Retrying a timed-out write without an idempotency key, or generating a new key on every attempt.
- Proposing a fallback without saying how it is tested, or one that hits the same failing dependency.
- A queue design with no answer for a message that always fails.

### 5.3 Follow-ups an interviewer will push with
- "A whole region goes down. What happens?" (Static stability, DNS failover, data replication lag, RPO.)
- "Your dependency is slow, not down. What happens to your threads?" (Little's Law; timeouts; bulkheads.)
- "How do you deploy without downtime?" (Rolling or blue/green, canaries, backward-compatible schema changes, staged config.)
- "How would you know you're violating your SLO before users complain?" (Burn-rate alerts.)
- "What's the availability of a 5-node Raft cluster with 99% nodes?" (k-of-n maths: about 99.999%.)
- "Service A calls B calls C, each with a 2-second timeout. The user's request has 1 second. What goes wrong?" (No deadline propagation: zombie work, retries that can't finish; pass the remaining budget.)
- "A downstream returns 404. What do you return?" (Translate: it depends on what the 404 means for *your* caller; usually not a 404.)
- "Your DLQ has 2 million messages. Now what?" (Find the dominant error class first, fix the cause, then redrive at a rate the system can absorb, with idempotent consumers.)

---

## 6. Build piece: Snip stage 03

**Goal:** make Snip *survive* failures rather than merely scale. Turn the patterns from §1.5–1.6 into code and break things on purpose.

```mermaid
flowchart LR
    C[Client] --> NG[nginx<br/>retries GET on another replica<br/>never retries POST]
    NG --> A1[api-1]
    NG --> A2[api-2]
    NG --> A3[api-3]
    subgraph api["each API replica"]
        CB[Circuit breaker] --> TO[DB timeouts]
        CB -.open.-> SC[Stale cache<br/>serve last-known redirect]
    end
    A1 & A2 & A3 --> PG[(Postgres)]
```

**What this stage adds** (see [`app/`](../../app/)):

| Feature | Where | Pattern |
|---|---|---|
| `GET /livez` (process only) and `GET /readyz` (process + DB + breaker state) | `snip/main.py` | Liveness vs readiness (§1.6) |
| DB connect timeout, statement timeout, pool-wait timeout, and a client-side deadline on a small dedicated thread pool | `snip/main.py` | Timeouts and bulkheads (§1.5) |
| Circuit breaker around every DB call | `snip/resilience.py` | Circuit breaker (§1.5) |
| Retry with exponential backoff and full jitter, for idempotent reads only and never on timeouts | `snip/resilience.py` | Retries (§1.3) |
| Stale-on-error cache: recently served redirects keep working while the DB is down | `snip/main.py` | Graceful degradation (§1.5) |
| `503` with `Retry-After` instead of hanging when the DB is unavailable | `snip/main.py` | Fail fast, load shedding |
| nginx retries only idempotent requests on another replica | `nginx.conf` | Safe retries |
| `probe.py`: measures availability, downtime and per-status counts during an experiment | `probe.py` | Request-based SLI (§1.2) |
| Unit tests for the breaker and backoff | `tests/` | |

**Run it:**
```bash
cd app
docker compose up --build --scale api=3
python3 probe.py --duration 60          # in a second terminal
```

**What to observe (do these experiments):**
1. **Kill a replica** (`docker compose stop` one api container) while `probe.py` runs. Availability should stay at 100%: nginx retries the GET on another replica.
2. **Kill the database** (`docker compose stop db`). Previously served links keep redirecting from the stale cache (look for the `x-snip-degraded: stale` header); new links get fast `503`s with `Retry-After`, not hangs. Compare the measured availability with the stale cache on and off (`STALE_CACHE_SIZE=0`).
3. **Bring the DB back** (`docker compose start db`). Watch the breaker move open → half-open → closed in the logs, and the probe return to 100%.
4. **Make the DB slow instead of dead** (`docker compose pause db`). This is the worse case from *Release It!*: the server is frozen, so its own statement timeout can't fire. Only a client-side deadline (`DB_CALL_TIMEOUT_S`) lets the request give up, after which the breaker opens.
5. **Compute it:** with the measured downtime, what availability did you get over the run? How many runs like that fit into a 99.9% monthly error budget?

**Results from a real run** (full details in [`app/README.md`](../../app/README.md)):

| Experiment | Redirect availability | Lesson |
|---|---|---|
| Kill 1 of 3 replicas | 100% (a few POSTs got 502: not retried, by design) | Redundancy + safe retries |
| Stop DB for 10 s, degraded mode **on** | **100%** (46% of answers served stale) | Graceful degradation breaks the serial dependency |
| Stop DB for 10 s, degraded mode **off** | **51%** | API availability = DB availability |
| Freeze DB for 10 s, first version | Nothing completed for 9 s | Server-side timeouts can't save you from a frozen server |
| Freeze DB for 10 s, with client deadline, no timeout retries | **100%** | Client-side deadlines + bulkhead + breaker |

The frozen-DB failure was real: the first version of the code had connect and statement timeouts and still hung, exactly the *Release It!* "slow is worse than dead" trap. The fix is documented in the app README.

**Still missing** (and which topic adds it): latency budgets and pooling (04), read replicas and the consistency trade-off (05), a real shared cache (06), multiple databases (07), async work (08), SLO dashboards and burn-rate alerts (09), rate limiting (10).

---

## 7. Sources and further reading

**Incidents**
1. AWS, "Summary of the Amazon DynamoDB Service Disruption in the Northern Virginia (US-EAST-1) Region" (October 2025). https://aws.amazon.com/message/101925/
2. GitHub, "October 21 post-incident analysis" (2018). https://github.blog/2018/10/30/oct21-post-incident-analysis/
3. Meta Engineering, "More details about the October 4 outage" (2021). https://engineering.fb.com/2021/10/05/networking-traffic/outage-details/
4. AWS, "Summary of the Amazon S3 Service Disruption in the Northern Virginia (US-EAST-1) Region" (2017). https://aws.amazon.com/message/41926/
5. Cloudflare, "Details of the Cloudflare outage on July 2, 2019." https://blog.cloudflare.com/details-of-the-cloudflare-outage-on-july-2-2019/

**Engineering articles**
6. AWS Builders' Library, "Static stability using Availability Zones." https://aws.amazon.com/builders-library/static-stability-using-availability-zones/
7. AWS Builders' Library, "Workload isolation using shuffle-sharding." https://aws.amazon.com/builders-library/workload-isolation-using-shuffle-sharding/
8. AWS Builders' Library, "Timeouts, retries, and backoff with jitter." https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/
9. Treynor, Dahlin, Rau, Beyer, "The Calculus of Service Availability," ACM Queue 15(2), 2017. https://queue.acm.org/detail.cfm?id=3096459
10. Netflix, Hystrix "How it Works." https://github.com/Netflix/Hystrix/wiki/How-it-Works
11. Netflix, Chaos Monkey. https://github.com/Netflix/chaosmonkey

**Books**
12. Beyer, Jones, Petoff, Murphy (eds.), *Site Reliability Engineering*, O'Reilly, 2016. Ch. 3 "Embracing Risk," ch. 4 "Service Level Objectives," ch. 22 "Addressing Cascading Failures." https://sre.google/sre-book/table-of-contents/
13. Beyer et al. (eds.), *The Site Reliability Workbook*, O'Reilly, 2018. "Implementing SLOs," "Alerting on SLOs," "Example Error Budget Policy." https://sre.google/workbook/table-of-contents/
14. Martin Kleppmann, *Designing Data-Intensive Applications*, O'Reilly, 2017. Ch. 1 (reliability), ch. 5 (replication and failover), ch. 8 (the trouble with distributed systems), ch. 9 (consistency and consensus).
15. Michael T. Nygard, *Release It! Design and Deploy Production-Ready Software*, 2nd ed., Pragmatic Bookshelf, 2018. Part I: stability antipatterns and patterns.
16. Mor Harchol-Balter, *Performance Modeling and Design of Computer Systems: Queueing Theory in Action*, Cambridge University Press, 2013.

**Error handling (§1.10) and the 2025 incidents**
17. Google Cloud, "Multiple GCP products are experiencing Service issues" incident report (June 12, 2025). https://status.cloud.google.com/incidents/ow5i3PPK96RduMcb1SsW
18. Cloudflare, "Cloudflare outage on November 18, 2025." https://blog.cloudflare.com/18-november-2025-outage/
19. AWS Builders' Library, "Avoiding fallback in distributed systems." https://aws.amazon.com/builders-library/avoiding-fallback-in-distributed-systems/
20. AWS Builders' Library, "Making retries safe with idempotent APIs." https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/
21. gRPC, "Status codes and their use in gRPC." https://grpc.io/docs/guides/status-codes/
22. gRPC, "Deadlines." https://grpc.io/docs/guides/deadlines/
23. Stripe, "Idempotent requests" (API reference) and Brandur Leach, "Designing robust and predictable APIs with idempotency" (2017). https://docs.stripe.com/api/idempotent_requests and https://stripe.com/blog/idempotency
24. Beyer et al. (eds.), *Site Reliability Engineering*, ch. 21 "Handling Overload" (criticality, adaptive throttling, retry budgets, "overloaded; don't retry"). https://sre.google/sre-book/handling-overload/
25. Netflix Technology Blog, "Keeping Netflix Reliable Using Prioritized Load Shedding" (2020). https://netflixtechblog.com/keeping-netflix-reliable-using-prioritized-load-shedding-6cc827b02f94
26. Uber Engineering, "Building Reliable Reprocessing and Dead Letter Queues with Apache Kafka" (2018). https://www.uber.com/blog/reliable-reprocessing/
27. AWS, "Using dead-letter queues in Amazon SQS" (developer guide). https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html
28. Google, "AIP-193: Errors." https://google.aip.dev/193
29. IETF, RFC 9457, "Problem Details for HTTP APIs" (2023). https://www.rfc-editor.org/rfc/rfc9457.html
