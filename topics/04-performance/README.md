# 04. Performance: Latency and Throughput

> **Performance** is how fast a system answers (latency) and how much work it gets through (throughput), *for the requests users actually send, at the load they actually send them*. A system that is fast on average but slow for one request in a hundred is, for many users, a slow system.

Scalability (Topic 02) asked "what happens with 10x more load?" and availability (Topic 03) asked "what happens when something breaks?". Performance asks the question users feel on every single click: **"why is this slow, and where did the time go?"** It is also where the other two topics meet: an overloaded system is a slow system first, and a slow dependency is how most outages start.

**After this topic you should be able to:**
- Explain latency vs response time vs service time, throughput vs goodput, and why averages lie.
- Measure latency correctly: percentiles from histograms, open vs closed load, and **coordinated omission** (Gil Tene).
- Do the maths: fan-out tail amplification, queueing delay vs utilisation (with variance), round-trip counting, speed-of-light floors, Little's Law for sizing pools.
- Build a **latency budget** for a request path and know where each millisecond goes.
- Apply the techniques from Google's *The Tail at Scale* (hedged and tied requests, micro-partitions, probation) and know what each costs.
- Diagnose a slow system methodically: USE, RED, the four golden signals, the 60-second Linux checklist, profiles and flame graphs.
- Tell the stories of real performance problems at Heroku, Stack Overflow, AWS Kinesis and Discord, and how Google, Cloudflare and Facebook engineered latency down.

---

## Table of contents
1. [Concept in depth](#1-concept-in-depth)
2. [Factors to consider](#2-factors-to-consider)
3. [Real products](#3-real-products)
4. [Production incidents](#4-production-incidents)
5. [Interview angle](#5-interview-angle)
6. [Applying it to Snip](#6-applying-it-to-snip)
7. [Sources and further reading](#7-sources-and-further-reading)

### The books and papers this topic draws on

| Book / paper | What we take from it |
|---|---|
| **Brendan Gregg, *Systems Performance: Enterprise and the Cloud* (2nd ed., Addison-Wesley 2020)** | Methodology (USE method, anti-methods), latency vs utilisation, the observability tools, flame graphs |
| **Jeffrey Dean and Luiz André Barroso, "The Tail at Scale" (CACM, Feb 2013)** | Why tail latency dominates at fan-out, and the techniques to cut it |
| **Martin Kleppmann, *Designing Data-Intensive Applications* (O'Reilly 2017)**, ch. 1 | Latency vs response time, percentiles, tail latency amplification, head-of-line blocking |
| **Gil Tene, "How NOT to Measure Latency" (QCon 2012/2015)** | Coordinated omission, why you can't average percentiles, HdrHistogram |
| **Ilya Grigorik, *High Performance Browser Networking* (O'Reilly 2013)**, free at [hpbn.co](https://hpbn.co/) | Round trips, TCP slow start, TLS cost, HTTP/2, the speed-of-light floor |
| **Mor Harchol-Balter, *Performance Modeling and Design of Computer Systems* (Cambridge 2013)** | Queueing theory: why latency explodes near saturation, and why variance makes it worse |
| **Beyer et al., *Site Reliability Engineering* (Google 2016)**, ch. 6 | The four golden signals; latency of failed vs successful requests |

---

## 1. Concept in depth

### 1.1 Latency, response time, throughput: say exactly what you mean

Interviewers listen for precise vocabulary. From DDIA ch. 1 and Gregg ch. 2:

| Term | Meaning | Example for one redirect |
|---|---|---|
| **Service time** | Time the server spends actually working on the request | 0.8 ms of DB work + 0.5 ms of Python |
| **Queueing delay** | Time the request waits before anyone works on it | Waiting for a free worker thread, a DB connection, a CPU |
| **Response time** | What the client sees: queueing + service + network | 2 ms on a quiet system, 300 ms at 90% load |
| **Latency** | Strictly, the time a request is *waiting* to be handled. In practice most people use it to mean response time | |
| **Throughput** | Requests (or bytes) completed per second | 1,400 redirects/s |
| **Goodput** | Throughput of *useful* work: successful requests within their deadline | Requests that time out at the client are throughput, not goodput |
| **Bandwidth** | Maximum data rate of a link | 10 Gbit/s NIC |

Two consequences you should be able to explain:

1. **Latency and throughput are related but not the same.** Adding servers raises throughput but does nothing for the latency of a single request. Batching raises throughput and *raises* latency. A faster CPU lowers both. You often trade one for the other.
2. **Service time is roughly constant; queueing delay is what explodes.** When a system "gets slow under load," the work per request usually didn't change. The requests are waiting longer (§1.5). This is why "make the code faster" is often the wrong first fix for a latency problem under load.

### 1.2 Why latency matters: the business numbers

These are the numbers people quote. Know where they come from, because several are frequently misattributed.

| Company | Finding | Source |
|---|---|---|
| **Google** | Showing 30 results instead of 10 took pages from 0.4 s to 0.9 s, and **traffic and revenue dropped 20%**. "Half a second delay caused a 20% drop in traffic." | Marissa Mayer at Web 2.0 (2006), as reported by Greg Linden; discussed by James Hamilton [9] |
| **Amazon** | Delaying the page in 100 ms increments: "even very small delays would result in substantial and costly drops in revenue." (The popular "100 ms = 1% of sales" figure is usually attributed to the same experiments.) | Greg Linden, as quoted by James Hamilton [9] |
| **Bing** | A 2-second slowdown cut revenue per user by 4.3% | Velocity 2009, via Hamilton [9] |
| **Google Search** | 400 ms slower cut searches per user by 0.59% | Velocity 2009, via Hamilton [9] |
| **Shopzilla** | 5 s faster: page views +25%, revenue +7–12% | Velocity 2009, via Hamilton [9] |
| **Google QUIC** | A transport that saves round trips cut Search latency by **8.0% (desktop) / 3.6% (mobile)** and YouTube rebuffers by **18.0% / 15.3%** | SIGCOMM 2017 [6] |

The lesson for design discussions: latency is a **product feature with a revenue number attached**, so it deserves an explicit target (an SLO, Topic 03) just like availability.

### 1.3 Measuring latency correctly

Most latency mistakes are measurement mistakes. Get these right before optimising anything.

#### Percentiles, not averages

Latency distributions are **skewed with a long right tail**. The mean is dragged around by a few huge values and describes nobody. Use percentiles:

- **p50 (median):** the typical user experience.
- **p99, p99.9:** the tail. If p99 = 800 ms, 1 in 100 requests takes at least 800 ms.
- **max:** shows stalls (GC pauses, lock convoys) that percentiles can smooth away.

Why the tail matters more than it looks:

1. **Users make many requests.** A page load makes dozens of requests; a session makes hundreds. Gil Tene's point: with enough requests per session, *most users* see your p99 or worse at least once. If a page needs 100 resources, the chance that *none* is in the slowest 1% is 0.99¹⁰⁰ = 37%.
2. **The slowest requests often belong to the most valuable users.** DDIA's example from Amazon: customers with the slowest requests often have the most data in their accounts, because they've bought the most. Amazon set internal SLOs at **p99.9**.
3. **Fan-out amplifies the tail** (§1.6).

#### You can't average percentiles

If server A's p99 is 100 ms and server B's is 300 ms, the fleet p99 is **not** 200 ms. Percentiles don't compose. To combine them you need the underlying distribution, which is why monitoring systems store **histograms** (HdrHistogram, Prometheus histograms, t-digest, DDSketch) and compute percentiles from merged histograms. A dashboard that averages per-host p99 lines is showing a number with no meaning.

#### Coordinated omission: your load test is probably lying

Gil Tene's name for the most common load-testing bug [10]. A typical load generator runs N threads in a loop: send, wait for the reply, send the next one (a **closed loop**). When the server stalls, every thread is stuck waiting, so **the load generator stops sending**. The requests that real users would have sent during the stall are never sent, so they're never measured. The tool has "coordinated" with the server to omit exactly the bad samples.

Tene's example: a system handles 100 req/s at 1 ms each for 100 s, then freezes for 100 s.
- Honest answer: for half the time, any user who arrived waited up to 100 s. The 75th percentile is about **50 s** and the average about **25 s**.
- A closed-loop load generator reports an average of **10.9 ms** and a **p99.99 of 1 ms**. One sample shows 100 s; the 9,999 that should have been taken during the freeze are missing.

```mermaid
sequenceDiagram
    participant LG as Closed-loop load generator
    participant S as Server
    LG->>S: req 1
    S-->>LG: 1 ms
    LG->>S: req 2
    Note over S: server stalls for 1 s
    S-->>LG: 1000 ms (one bad sample)
    Note over LG: requests users WOULD have sent<br/>during the stall: never sent, never measured
    LG->>S: req 3
    S-->>LG: 1 ms
```

We reproduced it on Snip (3 replicas, 4-core VM): we froze the nginx load balancer for 1 second in the middle of each run.

| Load model | p50 | p90 | p99 | p99.9 |
|---|---|---|---|---|
| **Closed loop**, 10 workers, 8,000 requests | 6.1 ms | 13.5 ms | **22.8 ms** | 1,035 ms |
| **Open loop**, 700 req/s for 10 s, latency measured from the *scheduled* send time | 2.5 ms | **600 ms** | **1,112 ms** | 1,295 ms |

Same system, same 1-second freeze. The closed-loop test says p99 is 23 ms and the freeze barely registers. The open-loop test shows the truth: about 1 in 7 users waited more than half a second, counting the backlog that had to drain after the freeze.

Fixes:
- **Open-loop load generation:** send at a fixed arrival rate regardless of replies, and measure from when each request *should* have been sent (wrk2, k6 "constant-arrival-rate", Gatling open models, Vegeta).
- **Correct for it in measurement:** HdrHistogram can back-fill expected samples.
- **Rule of thumb from Tene:** a sudden near-vertical jump in a percentile plot usually means coordinated omission is hiding something.

#### Where you measure changes what you see

```mermaid
flowchart LR
    U[User device] -->|DNS, TCP, TLS,<br/>last mile| E[Edge / CDN]
    E --> LB[Load balancer]
    LB -->|accept queue,<br/>worker queue| APP[App server]
    APP -->|pool wait,<br/>round trips| DB[(Database)]
```

- **Server-side** latency (measured inside the app) misses the load balancer, the accept queue, the network and the client. It's the easiest to collect and the most flattering.
- **Load balancer** logs (`$request_time`, `$upstream_response_time` in nginx) add queueing in front of the app.
- **Client-side / real user monitoring (RUM)** is the truth users feel, but it's noisy (devices, networks).
- **Synthetic probes** (like Snip's `probe.py` from Topic 03) give a stable baseline from a known location.

Always break a request down into phases. The W3C **`Server-Timing`** response header lets a server report its own breakdown (`db;dur=1.3, app;dur=2.9`) and browsers show it in DevTools. Subtract the server's total from the client's measurement and you have network + queueing time, without a profiler. Heroku's 2013 problem (§4.1) was exactly a missing phase: queue time nobody was measuring.

### 1.4 Key numbers worth memorising

#### Latency numbers every engineer should know

Originally from Jeff Dean and Peter Norvig, approximate and hardware-dependent. Learn the **orders of magnitude**, not the digits.

| Operation | Time | Relative scale |
|---|---|---|
| L1 cache reference | 0.5 ns | |
| Branch mispredict | 5 ns | |
| L2 cache reference | 7 ns | |
| Mutex lock/unlock (uncontended) | 25 ns | |
| Main memory reference | 100 ns | 200× L1 |
| Compress 1 KB (fast codec) | 3 µs | |
| Send 1 KB over 1 Gbit/s | 10 µs | |
| Random read 4 KB from SSD | ~20–150 µs | NVMe at the low end |
| Read 1 MB sequentially from memory | 250 µs | |
| Round trip within a datacenter | ~500 µs | Same-zone cloud RTT is often 0.1–0.5 ms |
| Read 1 MB sequentially from SSD | ~1 ms | |
| Disk seek (spinning) | 10 ms | |
| Round trip California ↔ Netherlands | 150 ms | |

The useful mental model: **memory is ~100 ns, a local network round trip is ~0.5 ms (5,000× memory), a cross-continent round trip is ~100 ms (200× a local one).** In most web systems the network round trips, not the CPU, set the latency floor.

#### The speed of light is a hard floor

Light in optical fibre travels at about 200,000 km/s, roughly two-thirds of c. That gives:

```
one-way:     ~5 µs per km
round trip:  ~1 ms per 100 km  (before any routing, queueing or processing)
```

| Path | Distance (approx.) | Minimum RTT | Typical real RTT |
|---|---|---|---|
| Same zone | < 1 km | ~0 | 0.1–0.5 ms |
| Across zones in a region | 10–100 km | < 1 ms | ~1–2 ms |
| New York ↔ London | ~5,600 km | ~56 ms | ~70–80 ms |
| New York ↔ Sydney | ~16,000 km | ~160 ms | ~200+ ms |

No amount of code optimisation beats physics. If users are 150 ms away, the fix is to **move the work closer** (CDN, edge, regional deployments), or to **need fewer round trips**.

#### Count the round trips

A new HTTPS request from a cold client pays for several round trips before the first byte of the answer:

| Step | Round trips |
|---|---|
| DNS lookup (uncached) | 1+ |
| TCP handshake | 1 |
| TLS 1.2 handshake | 2 |
| TLS 1.3 handshake | 1 (0 on resumption) |
| QUIC / HTTP/3 (transport + TLS together) | 1 (0 on resumption) |
| HTTP request/response | 1 |
| TCP slow start: a 100 KB response with an initial window of 10 segments (~14 KB) | ~3 more |

At 100 ms RTT, a cold HTTPS request over TCP + TLS 1.2 costs **~400 ms before any server work**. This is why connection reuse, TLS 1.3, HTTP/2 multiplexing and QUIC matter so much, and why Google measured an 8% Search latency cut from QUIC alone [6].

The same arithmetic applies inside your datacenter. **A request that makes 4 sequential calls to a database 1 ms away has a 4 ms floor**, whatever the database's own speed. §6.1 shows Snip doing exactly this without anyone noticing.

#### Little's Law, again (from Topic 02)

```
concurrency (L) = throughput (λ) × time in system (W)
```

It is the sizing tool for every pool in a request path. Example: 2,000 req/s, each holding a DB connection for 5 ms, needs on average 2,000 × 0.005 = **10 connections busy**. If the DB slows to 50 ms, you need **100**, or requests queue for a connection. That's how a slow dependency turns into a queueing problem in *your* service.

### 1.5 Queueing: where latency under load comes from

Topic 03 introduced the M/M/1 result: response time W = S / (1 − ρ). Two refinements matter for performance work.

**1. Variance makes queueing worse.** Kingman's approximation for a single queue:

```
average wait in queue ≈ S × ( ρ / (1 − ρ) ) × ( (Ca² + Cs²) / 2 )
```

where Ca and Cs are the coefficients of variation (standard deviation ÷ mean) of inter-arrival times and service times. At the same utilisation, **burstier traffic (high Ca) or more variable service times (high Cs) mean longer queues.** That's why one slow query type mixed in with fast ones hurts everything (head-of-line blocking), and why smoothing arrivals (rate limiting, queues) and making service times uniform (bounding the work per request) both reduce latency.

**2. The curve is a hockey stick.** We swept Snip (3 replicas on a 4-core VM, saturation at about 1,450 redirects/s) with an open-loop load generator:

| Offered load | ≈ Utilisation | p50 | p99 | p99.9 |
|---|---|---|---|---|
| 400 req/s | 28% | 2.5 ms | 4.8 ms | 11.7 ms |
| 600 req/s | 41% | 2.5 ms | 4.6 ms | 7.2 ms |
| 800 req/s | 55% | 2.5 ms | 11.2 ms | 34.9 ms |
| 1,000 req/s | 69% | 2.7 ms | 78 ms | 164 ms |
| 1,200 req/s | 83% | 29 ms | 327 ms | 485 ms |
| 1,400 req/s | 97% | 111 ms | 435 ms | 597 ms |
| 1,600 req/s | over capacity | 355 ms | 842 ms | 1,076 ms |

Notice:
- **The median barely moves until ~70%**, then jumps. Dashboards that show only p50 or the mean miss the warning signs.
- **p99 moves first.** It grew 17x between 41% and 69% utilisation while p50 was flat.
- Past saturation, latency is limited only by how long the queues are allowed to grow. With unbounded queues it grows without limit; with bounded ones you get fast errors instead (load shedding, Topic 03).

Practical consequences:
- **Plan capacity on p99 at peak, not on CPU.** For latency-sensitive services, many teams target 50–70% utilisation at peak.
- **Bound every queue** and prefer rejecting early (cheap 503) over serving late (expensive timeout). AWS's Builders' Library article on load shedding makes the point that work done for a client that has already timed out is pure waste [12].
- **Adaptive concurrency limits** (Netflix's `concurrency-limits` library, inspired by TCP congestion control) discover the knee automatically by watching latency rise and cap in-flight requests there [13].

### 1.6 Tail latency at scale

The central result from Dean and Barroso [1]: **when a request fans out to many servers, the slowest server decides the response time**, so rare slowness on each server becomes common slowness for users.

```
P(request is slow) = 1 − (1 − p)^N        p = chance one server is slow, N = fan-out
```

| Fan-out N | p = 1% slow | p = 0.1% slow | p = 0.01% slow |
|---|---|---|---|
| 1 | 1% | 0.1% | 0.01% |
| 10 | 9.6% | 1.0% | 0.1% |
| 100 | **63%** | 9.5% | 1.0% |
| 1,000 | ~100% | 63% | 9.5% |
| 2,000 | ~100% | 86% | **18%** ("almost one in five") |

Measured inside Google (Table 1 of the paper), for a service fanning out to many leaves:

| Wait for... | p50 | p95 | p99 |
|---|---|---|---|
| One random leaf | 1 ms | 5 ms | 10 ms |
| 95% of leaves | 12 ms | 32 ms | 70 ms |
| 100% of leaves | 40 ms | 87 ms | 140 ms |

Waiting for the last 5% of leaves **doubles** the p99. A leaf's p99 becomes the request's p50.

```mermaid
flowchart LR
    R[Root / aggregator] --> L1[Leaf 1: 2 ms]
    R --> L2[Leaf 2: 3 ms]
    R --> L3[Leaf 3: 2 ms]
    R --> L4[Leaf 4: 180 ms<br/>GC pause]
    R --> L5[Leaf ...: 2 ms]
    L1 & L2 & L3 & L4 & L5 --> A[Response time = 180 ms]
```

#### Why individual servers are sometimes slow

From the paper, all of which you'll meet in production: shared resources (CPU caches, memory bandwidth, network, noisy neighbours), background daemons, maintenance activities (**garbage collection, log compaction**), queueing at many layers, power and thermal throttling, and **SSD garbage collection** (which can raise read latency by a factor of 100). You can't remove all of them, so the paper's stance is to build **"tail-tolerant" systems**, like fault-tolerant ones: assume parts are slow, and design around it.

#### Techniques, and what each costs

| Technique | How it works | Evidence | Cost / risk |
|---|---|---|---|
| **Hedged requests** | Send to one replica; if no reply after a short delay (e.g. the p95), send a second copy to another replica; use whichever answers first, cancel the other | BigTable, reading 1,000 keys over 100 servers, hedging after 10 ms: **p99.9 from 1,800 ms to 74 ms with only 2% more requests** [1] | Extra load (bounded at ~5% if you hedge at p95). Only for **idempotent** requests. Needs cancellation |
| **Tied requests** | Send to two servers at once, each knowing about the other; whichever *starts* first tells the other to cancel. Removes queueing delay, not just service delay | BigTable with a 1 ms delay: p99.9 from 98 to 61 ms (idle cluster), 159 to 108 ms (busy cluster) [1] | Cancellation messages; more complexity |
| **Micro-partitions** | Many more partitions than machines (e.g. ~20 per machine), so load moves in small pieces and recovery is spread over many machines | [1]; same idea as virtual nodes in consistent hashing | More metadata to manage |
| **Selective replication** | Extra copies of hot items | Popular documents in Google web search [1] | Memory and consistency cost |
| **Latency-induced probation** | Temporarily stop sending to a slow server; send it "shadow" requests to see when it recovers | [1] | Less capacity while on probation |
| **Good-enough results** | Answer once an acceptable fraction of leaves has replied | For search, a given leaf holds the best result in "less than one in 1,000 queries" [1] | Answers are slightly incomplete; only fits some products |
| **Canary requests** | Send a new query to one or two leaves first, then to all, so a query that crashes or stalls servers hits only a few | [1] | One extra round trip of latency |
| **Reduce fan-out** | Batch keys per server, co-locate data that's read together, cap fan-out per request | Facebook batches memcache reads using a dependency DAG: 24 keys per request on average [5] | Data modelling work |

Hedging and tied requests are the ones to mention in an interview, along with the safety conditions: **idempotent only, budgeted, cancelled.**

### 1.7 Latency budgets

A latency budget turns an end-to-end target into a target per component, the way an error budget does for availability.

**Example:** "redirects must complete in under 100 ms at p99 for users in the same continent."

| Hop | Budget (p99) | Notes |
|---|---|---|
| DNS + TCP + TLS (new connection) | 0 on reused connections, ~3 RTT otherwise | Keep-alive and TLS resumption make this disappear for repeat visitors |
| Client ↔ edge network | 30 ms | Set by geography; CDN/edge moves the endpoint closer |
| Edge / load balancer | 2 ms | |
| Queueing before the app | 5 ms | Only holds if utilisation stays well below the knee (§1.5) |
| App logic | 3 ms | |
| Cache lookup | 2 ms | Topic 06 |
| DB lookup on cache miss | 10 ms | Index lookup, 1 round trip |
| Headroom | ~48 ms | For tail events, retries, GC |

Rules for working with budgets:
1. **Sequential calls add, parallel calls take the max (and amplify the tail).** Two sequential 10 ms p99 calls do not give a 20 ms p99 for the pair, but 20 ms is a good planning number.
2. **Every retry spends budget.** A retry after a 200 ms timeout can't fit in a 100 ms budget. This is why Topic 03 chose not to retry timeouts.
3. **Propagate deadlines, not timeouts.** If the caller has 40 ms left, a downstream call should get *at most* 40 ms, not its own default of 1 s. gRPC carries the deadline in the request for exactly this reason; downstream services stop working on requests whose caller has already given up.
4. **Find the critical path.** Only the longest sequential chain sets latency. Speeding up a call that runs in parallel with a slower one changes nothing. Distributed tracing (Topic 09) shows the critical path directly.

### 1.8 The techniques, organised by what they remove

Almost every performance technique does one of seven things. Classifying them this way makes it easier to pick the right one for a symptom.

| Strategy | Techniques | Typical win | Cost |
|---|---|---|---|
| **1. Do less work** | Better algorithms and indexes; fix N+1 queries; smaller payloads; compression; avoid needless serialisation | Large, and often the cheapest | Engineering time |
| **2. Make fewer round trips** | Batching, pipelining, connection reuse and pooling, HTTP keep-alive, HTTP/2 multiplexing, QUIC/TLS 1.3, server-side joins, one statement instead of BEGIN/SELECT/COMMIT | One RTT per avoided trip; huge across regions | Larger requests; sometimes more complex APIs |
| **3. Move closer** | CDN, edge compute, regional deployments, read replicas near users, caching (Topic 06) | Removes 10s–100s of ms of RTT | Consistency (Topic 05), cost, more deployments |
| **4. Do it in parallel** | Fan-out, concurrent independent calls | Sequential sum becomes max | Tail amplification (§1.6), more load |
| **5. Do it later** | Async processing, queues (Topic 08), write-behind | Removes work from the critical path | Eventual consistency, more moving parts |
| **6. Do it earlier** | Precompute, materialised views, prefetch, warm caches and connections before traffic arrives | Turns compute into a lookup | Staleness, storage, wasted work |
| **7. Reduce variance and waiting** | Headroom, bounded queues, load shedding, concurrency limits, isolation (bulkheads), GC tuning or GC-free runtimes, avoiding noisy neighbours | Cuts the tail, not the median | Idle capacity costs money |

Connection reuse deserves a special mention because it is so often the cheapest large win. A new TCP connection costs a handshake round trip, a TLS handshake, slow start, and a socket in TIME_WAIT afterwards. Cloudflare's Pingora (§3.2) moved one large customer from **87.1% to 99.92% connection reuse**, which cut that customer's new connections to origins by **160x** and contributed to a **median TTFB 5 ms lower and p95 80 ms lower** [3]. Two settings commonly cause trouble here:
- A proxy's idle keep-alive timeout to a backend must be **shorter** than the backend's own idle timeout. Otherwise the proxy reuses a connection the backend has just closed, and a non-idempotent request fails mid-flight with a 502 that can't be safely retried.
- A connection pool is a queue (Little's Law). Too small and requests wait for a connection; too large and the database spends its time context-switching between hundreds of backends. Postgres in particular prefers a few dozen active connections, with a pooler (PgBouncer) in front for many clients.

### 1.9 Diagnosing a slow system: method before tools

Gregg's warning is that the most common approach is an **anti-method**: the *streetlight* method (look where the tools happen to be), or *random change* (tweak settings until it gets better). Use a method instead.

**USE method (Gregg), for every resource (CPU, memory, disk, network, but also thread pools, connection pools, locks):**
- **U**tilisation: how busy is it?
- **S**aturation: is work queueing for it?
- **E**rrors: is it failing?

Saturation is the one people forget, and it's the one that predicts latency (§1.5). A CPU at 70% average can be saturated for seconds at a time.

**RED method (Tom Wilkie), for every service:** **R**ate, **E**rrors, **D**uration (as a distribution). **Google's four golden signals** (SRE book ch. 6) are the same idea plus saturation: latency, traffic, errors, saturation. One detail from the SRE book: **track the latency of failed requests separately**. A fast 500 can make your latency graph look better while users suffer, and a slow error is worse than a fast one.

**Netflix's "Linux performance analysis in 60 seconds" (Gregg) checklist** [14]: `uptime`, `dmesg | tail`, `vmstat 1`, `mpstat -P ALL 1`, `pidstat 1`, `iostat -xz 1`, `free -m`, `sar -n DEV 1`, `sar -n TCP,ETCP 1`, `top`. In one minute it tells you whether the box is CPU-bound, memory-bound (swapping), disk-bound, network-bound, or dropping/retransmitting packets.

**Then profile:**
- **On-CPU profiles and flame graphs** show where CPU time goes. Look for wide plateaus.
- **Off-CPU analysis** shows where threads *wait*: locks, I/O, sleeps, pool checkouts. Most latency problems in services are off-CPU, which CPU profilers can't see.
- **Distributed tracing** (Topic 09) shows which service and which span on the critical path.

A good debugging order for "p99 went up":
1. **When did it start, and what changed then?** Deploys, config, traffic mix, a dependency, a noisy neighbour. Roll back first if a change lines up.
2. **Is it everyone or a subset?** One host (bad hardware, noisy neighbour), one AZ, one customer (hot key or huge account), one endpoint.
3. **Is it service time or waiting?** Compare server-side phases with client-side latency. If service time is flat and response time grew, it's queueing (load, saturation, pools).
4. **Which resource is saturated?** USE on each.
5. **Then** profile the code.

### 1.10 Runtime effects: GC, JIT, warm-up, noisy neighbours

Some sources of latency come from the runtime rather than your code:

- **Garbage collection pauses** stop or slow application threads. Pause time usually grows with the size of the live heap the collector must scan. Discord's Read States service saw latency spikes **"roughly every 2 minutes"** because Go forced a GC at least every two minutes and had to scan a huge in-memory LRU cache; tuning didn't help, and shrinking the cache raised p99 through more DB lookups (§3.4) [7]. Discord's Cassandra cluster had the same problem from JVM GC (Topic 02 §3.4).
- **Cold starts and warm-up:** JIT compilers, empty caches, unopened connection pools and lazy initialisation make the first requests to a new instance slow. Heroku customers saw this when autoscaling added dynos that "accumulate requests before they are 'warm'" (§4.1) [11]. Warm instances before sending them full traffic (slow start in load balancers, readiness checks that exercise the hot path).
- **CPU throttling in containers:** a CPU *limit* enforced by the kernel's CFS quota can pause a container for the rest of a 100 ms period once it uses its quota, which shows up as tail latency even when average CPU looks low. Watch throttling metrics (`nr_throttled`), not just utilisation.
- **Noisy neighbours:** shared hosts, disks and networks mean someone else's batch job is in your p99. Isolation (dedicated instances, separate pools for batch and interactive) is a latency technique.

### 1.11 Trade-offs summary

| Option | Gains | Costs | Use when |
|---|---|---|---|
| Caching | Removes round trips and work | Staleness, invalidation, cold-cache risk (Topic 06) | Read-heavy, tolerates slight staleness |
| Batching | Throughput, fewer round trips | Per-item latency rises while a batch fills | Background work, high-volume writes, fan-out reads |
| Parallel fan-out | Lower latency than sequential calls | Tail amplification, more load | Independent sub-requests, with tail techniques |
| Hedged requests | Much lower p99/p99.9 | A few % extra load; only idempotent calls | Read-heavy fan-out with variable replicas |
| Async / queues | Removes work from the critical path | Eventual consistency, operational complexity | Work the user doesn't need to wait for |
| More headroom | Lower and more stable tail latency | Idle capacity costs money | Latency-critical paths |
| Edge / multi-region | Removes geographic RTT | Consistency, cost, complexity | Global users, latency-sensitive reads |
| Connection reuse / pooling | Removes handshakes and slow start | Pool sizing, idle timeout tuning, stale connections | Almost always |
| GC-free or GC-tuned runtime | Fewer pause-driven spikes | Language or engineering cost | Large in-memory state on the hot path |

---

## 2. Factors to consider

> Use this to work out *what* "fast enough" means and *where* the time will go, before choosing techniques.

### 2.1 Think in levels

```mermaid
flowchart TB
    L1["1. Business: latency target per journey, what slowness costs"] --> L2["2. Application: work per request, round trips, fan-out, sync vs async"]
    L2 --> L3["3. Traffic: rate, burstiness, peak-to-average, geography"]
    L3 --> L4["4. Data: size, access pattern, hot keys, indexes, locality"]
    L4 --> L5["5. Infrastructure and network: distance, RTT, saturation, noisy neighbours"]
    L5 --> L6["6. Operations: measurement, load testing, regressions, capacity"]
    L6 --> L7["7. Team and cost: what is worth optimising"]
```

**Questions to ask the interviewer:**
1. What's the latency target, at which percentile, and measured where (server, client)?
2. Which operations are user-facing and synchronous, and which can be async?
3. Where are users relative to the servers?
4. What's the read/write ratio, peak QPS, and peak-to-average ratio?
5. How big are requests and responses? Any fan-out (feeds, search, aggregation pages)?
6. Is throughput or latency the priority (interactive API vs batch pipeline)?

### 2.2 Business level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **What slowness costs** | Revenue or engagement lost per 100 ms? | Set a latency SLO from it; spend where it pays | Google's 0.4 s → 0.9 s cost 20% of traffic (§1.2) |
| **Which journeys are latency-critical** | Search, checkout, page render vs reports, exports | Tight SLOs on the critical path; async or batch the rest | |
| **Percentile that matters** | Are the slowest users the most valuable? | SLO at p99 or p99.9, not the mean | Amazon's p99.9 internal SLOs (DDIA ch. 1) |
| **Perceived vs actual latency** | Can the UI show something useful early? | Streaming responses, skeleton UIs, optimistic updates, progressive loading | |

### 2.3 Application level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Work per request** | CPU-bound, I/O-bound, or waiting? | Profile on-CPU and off-CPU first | |
| **Sequential round trips** | How many network calls in series per request? | Batch, pipeline, join server-side, parallelise independent calls | Facebook builds a DAG of data dependencies to batch memcache gets [5] |
| **Fan-out** | How many backends must answer? | Reduce fan-out; hedging, tied requests, good-enough results | Google search leaves (§1.6) |
| **Pathological inputs** | Can one input take super-linear time? | Bound input sizes; linear-time algorithms (e.g. RE2-style regex); per-request CPU limits | Stack Overflow 2016 (§4.2) |
| **Sync vs async** | Does the user need to wait for this work? | Move it off the critical path (Topic 08) | |
| **Concurrency model** | Threads, processes, event loop? Where can work block? | Never block an event loop; size thread pools with Little's Law | |
| **Runtime** | GC, JIT, warm-up? | Smaller live heaps, GC tuning, warm-up before traffic, or a GC-free runtime on the hottest path | Discord Read States, Go → Rust (§3.4) |

### 2.4 Traffic level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Utilisation at peak** | How close to the knee are we at peak? | Headroom; plan capacity on p99 at peak | Snip's p99 grew 17x between 41% and 69% load (§1.5) |
| **Burstiness** | Smooth or spiky arrivals? | Queues with bounds, rate limiting, autoscaling with headroom, pre-warming | Slack's holiday return morning (Topic 02 §4.1) |
| **Geography** | Where are users? | CDN, edge, regional deployments | QUIC and edge PoPs at Google and Cloudflare |
| **Request mix** | Do slow and fast requests share queues? | Separate pools for different request classes (head-of-line blocking) | |

### 2.5 Data level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Access path** | Is every hot query using an index? Any full scans? | Indexes, covering indexes, query plans (EXPLAIN) | |
| **N+1 queries** | Does a page issue one query per item? | Batch loads (`WHERE id IN (...)`), DataLoader pattern, joins | |
| **Hot keys** | Is one key or partition much busier than the rest? | Caching, request coalescing, splitting hot keys, selective replication | Discord request coalescing in data services (Topic 02 §3.4) |
| **Data size per request** | Are responses large? | Pagination, field selection, compression | |
| **Locality** | Is data far from compute? | Co-locate; replicas near readers (Topic 05) | |

### 2.6 Infrastructure and network level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Distance / RTT** | How far apart are callers and callees? | Same-zone placement for chatty paths; fewer round trips across zones and regions | §6.1: 4 round trips to a DB 1 ms away |
| **Connection setup** | Are connections reused? | Keep-alive, pooling, TLS resumption, HTTP/2, QUIC | Cloudflare Pingora, 87.1% → 99.92% reuse [3] |
| **Saturation of shared resources** | CPU, NIC, disk, IOPS, connection limits, OS limits (threads, file descriptors) | USE method; raise limits deliberately; fewer, bigger servers | AWS Kinesis thread limit (§4.3) |
| **Noisy neighbours, throttling** | Shared hosts? CPU limits in containers? | Isolation, CPU requests over hard limits, dedicated nodes | |
| **Incast** | Do many servers reply to one client at once? | Sliding windows on outstanding requests | Facebook memcache clients [5] |

### 2.7 Operations level

| Factor | Question | Strategies that fit | Real example |
|---|---|---|---|
| **Measurement** | Do we measure percentiles from histograms, client-side, including queueing? | HdrHistogram / native histograms; Server-Timing; RUM; LB timings | Heroku's queue time was invisible (§4.1) |
| **Load testing** | Open or closed loop? Realistic mix? | Open-loop tools; production-like data and request mix | Coordinated omission (§1.3) |
| **Regression detection** | Would a 20% p99 regression be noticed? | Latency SLOs and alerts; performance tests in CI; canary comparisons | |
| **Capacity planning** | Do we know the knee for each service? | Load test to find it; alert on saturation, not just CPU | |

### 2.8 Team and cost

| Factor | Question | Strategies that fit |
|---|---|---|
| **Is it worth it?** | What does 10 ms buy, versus what it costs to build and run? | Optimise the critical path and the hottest endpoints only |
| **Team skill** | Can the team run a CDN, multi-region, a custom proxy? | Prefer managed CDNs and well-known patterns first |
| **Cost of headroom** | Can we afford 50% idle capacity? | Mix: headroom for interactive, high utilisation for batch |

### 2.9 Symptom → cause → first fix

| Symptom | Likely cause | First fix |
|---|---|---|
| p50 fine, p99 bad, steady load | Tail sources: GC, noisy neighbours, slow replicas, occasional big requests | Find the outliers (max, per-host breakdown); hedging for idempotent reads; isolate big requests |
| p99 rises with load long before CPU hits 100% | Queueing near the knee; or a smaller pool (threads, connections) saturating first | USE on pools; more headroom; bound queues; size pools with Little's Law |
| Latency spikes at a regular interval | GC, cron jobs, compaction, cache expiry waves, log rotation | Correlate the timing; smaller heaps; spread the jobs; jitter TTLs |
| Every request slower by a constant amount after a move | More round trips or more distance (new zone, new region, a proxy added) | Count round trips; batch; co-locate |
| One host or one AZ slow | Bad hardware, noisy neighbour, throttling | Probation (take it out), then investigate |
| Server-side latency fine, users complain | Time outside the app: queueing in front, network, client | Measure at the LB and the client; Server-Timing |
| Load test says fine, production is slow | Coordinated omission, unrealistic data, warm caches, wrong mix | Open-loop test with production-like data |
| Throughput collapses after a slowdown | Retries and timeouts amplifying load; work done for clients that already gave up | Deadlines, load shedding, retry budgets (Topic 03) |
| New instances slow for minutes | Cold caches, JIT, connection setup | Warm-up, LB slow start, readiness that exercises the hot path |
| One input makes a server spin at 100% CPU | Super-linear algorithm (regex backtracking, quadratic loop) | Bound input size; linear-time algorithm; CPU limits per request |

### 2.10 Worked example: Snip

| Factor | Snip | So we choose |
|---|---|---|
| Business | A redirect sits between a click and the page the user wants. Every ms is added to someone else's page load | Server-side p99 < 20 ms at peak; end-to-end p99 < 100 ms within a continent |
| Work per request | One indexed lookup by primary key; tiny response (a 302) | The work is cheap: latency is round trips and queueing |
| Round trips | Each redirect makes several DB round trips (§6.1) | Cut to 1; cache hot links (Topic 06) |
| Traffic | Read-heavy (100:1), spiky (viral links) | Headroom; plan at ≤ 60–70% utilisation at peak; hot-key caching |
| Geography | Global clickers | Later: edge caching of redirects (a 302 with a short cache lifetime) |
| Fan-out | None for redirects; analytics dashboards would fan out | Keep redirects fan-out free; async analytics (Topic 08) |
| Measurement | `loadtest.py` is closed-loop | Know its limits (coordinated omission); use an open-loop tool for capacity numbers |

---

## 3. Real products

### 3.1 Google: tail-tolerant systems and fewer round trips

**The Tail at Scale (2013).** Google's search and BigTable serving systems fan out to hundreds or thousands of servers. Rather than trying to make every server consistently fast (impossible with shared machines, GC and maintenance tasks), Dean and Barroso describe building systems that tolerate slow parts, just as systems tolerate failed parts. The concrete results: hedged requests cut BigTable's p99.9 for a 1,000-key read from **1,800 ms to 74 ms for 2% more requests**; tied requests cut p99.9 by 32–38%; micro-partitions (~20 per machine) and selective replication of popular items keep load even; slow machines are put on probation; some services return "good enough" results rather than wait for the last leaf [1].

**QUIC (2017).** Google designed QUIC to remove round trips that TCP + TLS impose: transport and crypto handshakes combined into one round trip (zero for repeat connections), no head-of-line blocking across streams, and better loss recovery. Deployed at scale, it cut Google Search latency by **8.0% on desktop and 3.6% on mobile**, and YouTube rebuffer rates by **18.0% and 15.3%**. At the time it carried over 30% of Google's egress traffic [6]. It became the basis of HTTP/3.

**Why it matters:** two of the most important latency techniques are about *variance* (the tail) and *round trips*, not about raw code speed.

### 3.2 Cloudflare: Pingora and connection reuse

Cloudflare's edge proxies connect users to customers' origin servers. With nginx, each worker process has its **own connection pool**, so a request can only reuse an origin connection held by the same worker. As machines grew more cores and more workers, connections were spread over more isolated pools and reuse dropped. Cloudflare built **Pingora**, a Rust proxy with a multithreaded model that shares one pool across threads. For one major customer, connection reuse went from **87.1% to 99.92%**, a **160x** reduction in new connections to origins; across all customers, new connections per second fell to about a third. Cloudflare estimates this saves "434 years of handshake time every day," and reports **median TTFB down 5 ms and p95 down 80 ms**, attributing it to connection sharing rather than faster code. Pingora also used about **70% less CPU and 67% less memory** for the same traffic [3].

**Why it matters:** the tail improved 16x more than the median. Handshakes are a tail-latency problem, because they happen on the requests that miss the pool.

### 3.3 Facebook: Memcache at scale, batching and incast

Facebook's web servers read from thousands of memcached servers. Loading one popular page fetches **an average of 521 distinct items** (p95: 1,740). Latency techniques described in "Scaling Memcache at Facebook" [5]:
- **Batching with a dependency DAG:** the client builds a directed acyclic graph of data dependencies and fetches everything that can be fetched in parallel in one batch, averaging **24 keys per request**.
- **UDP for gets:** connectionless gets skip TCP overhead and cut latency by about **20%**. Under peak load **0.25%** of gets are dropped, and clients treat those as cache misses rather than retrying.
- **Incast control:** when a client fans out to many servers, the replies arrive at once and overflow switch buffers ("incast congestion"). Clients use a **sliding window** on outstanding requests, like TCP's congestion window: it grows on success and shrinks when requests go unanswered.
- **mcrouter**, a proxy that coalesces connections and batches requests.

**Why it matters:** at large fan-out, the network between your own servers becomes a performance bottleneck, and the fixes look like congestion control.

### 3.4 Discord: removing GC from the hot path

Discord's **Read States** service tracks, for every user and channel, which messages have been read. It's hit on every connect, every message sent and every message read, and each server holds an LRU cache of tens of millions of entries. In Go, latency and CPU **spiked roughly every 2 minutes**: Go forces a garbage collection at least every two minutes, and each GC had to scan the whole cache. Raising the GC percentage did nothing; a smaller cache made the spikes smaller but raised p99, because more reads went to the database. Discord rewrote the service in Rust, which has no garbage collector, and reported "no latency spikes" and better results on every metric they tracked; they later grew the cache to 8 million entries per server [7].

The same company replaced Cassandra with ScyllaDB partly because JVM GC pauses caused latency spikes. Historical message fetch p99 went from **40–125 ms to 15 ms** (Topic 02 §3.4) [8].

**Why it matters:** large in-memory state plus a tracing GC is a recurring tail-latency source. Options are a smaller heap, off-heap storage, GC tuning, or a runtime without GC.

### 3.5 Amazon: latency as revenue, and shedding load to protect it

Amazon's experiments delaying pages in 100 ms steps found that "even very small delays would result in substantial and costly drops in revenue" [9]. Internally, services are held to p99.9 latency SLOs (DDIA ch. 1). The AWS Builders' Library explains the overload side: once a server is past its knee, latency rises until clients time out, and then the server is spending its capacity on responses nobody will read, so **goodput drops even though throughput doesn't**. The remedies are to measure the right thing (latency including queue time), to reject excess work early and cheaply, and to drop requests whose deadline has already passed [12].

### 3.6 Netflix: adaptive concurrency limits

Netflix's `concurrency-limits` library applies TCP congestion-control ideas to services: instead of a fixed thread-pool or rate limit chosen by guesswork, each server measures latency and adjusts the number of requests it lets in at once. When latency rises above the no-load baseline (a sign of queueing), the limit shrinks; when it's flat, the limit grows. The service finds its own knee and sheds the excess, which keeps latency for admitted requests low during overload [13].

---

## 4. Production incidents

### 4.1 Heroku, 2013: the queue time nobody was measuring

**Context:** Heroku's router spread requests across a customer's "dynos" (containers). Many Rails apps of that era handled **one request at a time per process**.

**What broke:** Rails customers, most visibly Rap Genius in a widely read post [19], saw high, unexplained latencies that didn't match the response times reported by Heroku's metrics or by New Relic. Customers were adding dynos without the latency improving as expected.

**Root cause:** Heroku's own post says the latency was caused by "our routing and load balancing mechanism." On the older Bamboo stack, each router node kept its own per-app queue and sent a request only to an idle dyno, which worked while the router cluster was small. As the router cluster grew, Bamboo "was effectively performing random load balancing," a "side-effect of the expansion of the routing cluster." On the newer Cedar stack, Heroku deliberately "chose to remove the queuing logic and switch to random assignment." With single-threaded dynos, a request randomly sent to a busy dyno **waits behind the request already running there**, while other dynos sit idle. And that waiting happened *inside the dyno*, where Heroku's reported queue metric didn't see it [4].

Artsy measured it with their own middleware: queue time inside the dyno averaged **61.1 ms of a 301 ms average request**, about a fifth of the total, and spiked when autoscaling added cold dynos that "accumulate requests before they are 'warm'" [11].

```mermaid
flowchart LR
    R[Router: random choice] --> D1[Dyno 1<br/>busy: slow request]
    R --> D2[Dyno 2<br/>idle]
    R --> D3[Dyno 3<br/>idle]
    Q[New request] --> R
    R -.picks Dyno 1 at random.-> W[Waits behind the slow request<br/>queue time invisible to metrics]
```

**Fix:** Heroku committed to fixing its documentation, "removing incorrect and confusing metrics," "adding metrics that let customers determine queuing impact," and "working to better support concurrent-request Rails apps on Cedar." Customers moved to servers that handle several requests per dyno (so one slow request doesn't block the rest), and measured queue time themselves from the router's `X-Request-Start` header.

**Lessons:**
- **Load-balancing algorithm matters for latency.** With single-threaded backends, random assignment is close to the worst choice. Least-outstanding-requests or "power of two choices" (pick two at random, send to the less loaded one) avoid most of the waiting.
- **Measure queue time explicitly.** If a phase isn't measured, it doesn't exist on your dashboards, and you'll scale the wrong thing.
- **Variance in service time plus random routing is head-of-line blocking** (§1.5).

Sources: [Heroku, "Routing performance update"](https://www.heroku.com/blog/routing_performance_update/) [4]; [Artsy, "The Impact of Heroku's Routing Mesh and Random Routing"](https://artsy.github.io/blog/2013/02/17/impact-of-heroku-routing-mesh-and-random-routing) [11].

### 4.2 Stack Overflow, July 20, 2016: one post, one regex, the home page down

**Context:** Stack Overflow ran on a small number of powerful web servers behind a load balancer that used the **home page as its health check**.

**What broke:** stackoverflow.com and the other Stack Exchange sites became unavailable.

**Root cause:** a post containing a very long run of whitespace appeared on the home page. A regular expression used to trim Unicode whitespace from the start and end of lines, `^[\s‌]+|[\s‌]+$`, behaves badly on such input: for a run of n whitespace characters not at the end of the line, the regex engine tries a match starting at each position and scans to the end of the run each time, so the work grows as **O(n²)**. Every home page render burned CPU on that post. The home page got slow, the load balancer's health checks (which loaded the home page) timed out, and the load balancer **took the web servers out of rotation** [15].

**Fix:** the post was removed, and "this regular expression has been replaced with a substring function" (a simple linear-time loop).

**Lessons:**
- **Super-linear algorithms are latency bombs.** They work for years on normal input and explode on one unusual input. Watch for regex backtracking, nested loops over user data, and unbounded inputs.
- **Bound input sizes** and prefer linear-time regex engines (RE2, Rust's `regex`) for anything that touches user content.
- **A slow health check is a failed health check.** A performance problem turned into a full outage through the availability machinery (Topic 03 §1.6). Cloudflare's 2019 outage (Topic 03 §4.5) was the same class of bug: one regex, all CPUs.

Source: [Stack Exchange, "Outage Postmortem – July 20, 2016"](https://stackstatus.net/post/147710624694/outage-postmortem-july-20-2016) [15]; discussion at [mjtsai.com](https://mjtsai.com/blog/2016/07/21/this-regular-expression-has-been-replaced-with-a-substring-function).

### 4.3 AWS Kinesis, November 25, 2020: an OS thread limit and an N² design

**Context:** Kinesis Data Streams' front-end fleet handles authentication, throttling and routing to the back-end. Each front-end server builds a cache (a "shard-map") of the fleet, and talks to its peers.

**What broke:** Kinesis in us-east-1 had elevated errors for most of a day. Dependent services failed too: Cognito, CloudWatch (metrics and logs), Lambda, EventBridge, ECS and EKS. Even AWS's Service Health Dashboard posting tool, which used Cognito, was affected.

**Root cause:** a routine **capacity addition** to the front-end fleet (2:44–3:47 AM PST). The design detail: "each front-end server creates operating system threads for each of the other servers in the front-end fleet." Adding servers added threads on *every* server, so total threads grew with the square of the fleet size. The new capacity caused "all of the servers in the fleet to exceed the maximum number of threads allowed by an operating system configuration." Cache construction failed, and servers were left with useless shard-maps [2].

**Why recovery was slow:** the fleet could only be restarted carefully, at "a few hundred [servers] per hour," because building the shard-map competes with serving requests, and a server restarted too quickly would be marked unhealthy. First servers came back at 10:07 AM; Kinesis was not fully recovered until 10:23 PM PST.

**Fixes:** move to **larger CPU and memory servers** (fewer servers, so fewer threads per server), alarms on thread consumption, test raising the OS thread limit, move the front-end cache to a dedicated fleet, move CloudWatch to a separate partitioned front-end fleet, and accelerate **cellularization** of the front-end.

**Lessons:**
- **OS limits are performance limits.** Threads, file descriptors, ephemeral ports and conntrack entries all have ceilings. Slack hit "the Linux open files limit" during its January 2021 outage (Topic 02 §4.1). Monitor them like CPU (USE: saturation).
- **Watch for O(N²) in fleet-wide designs.** All-to-all connections or threads grow with the square of the fleet. Fewer, bigger servers or cells bound N.
- **Recovery speed is a performance property.** Cold start time (cache building, warm-up) set the outage duration.

Source: [AWS, "Summary of the Amazon Kinesis Event in the Northern Virginia (US-EAST-1) Region"](https://aws.amazon.com/message/11201/) [2].

### 4.4 Discord Read States: spikes every two minutes (a chronic incident)

Not an outage, but the kind of performance problem most teams actually live with (§3.4). **Symptom:** latency and CPU spikes roughly every two minutes on a hot, user-facing service. **Root cause:** forced garbage collection scanning a cache of tens of millions of objects. **Failed fixes:** GC tuning had no effect; shrinking the cache moved the problem to p99 through more DB reads. **Fix:** rewrite the hot service in a language without a tracing GC. **Lesson:** look for periodicity in latency graphs; regular spikes point to GC, cron jobs, compaction or cache expiry, not to traffic [7].

### 4.5 Patterns across these incidents

| Pattern | Heroku | Stack Overflow | AWS Kinesis | Discord |
|---|---|---|---|---|
| **Queueing hidden from metrics** | Yes: in-dyno queue time | | | |
| **Super-linear cost** | | O(n²) regex | O(N²) threads in the fleet | GC cost grows with heap |
| **Resource limit hit** | Single-request workers | CPU | OS thread limit | |
| **Performance became availability** | Users saw timeouts | Health checks removed all servers | Whole region's dependents failed | |
| **Fix was architectural, not a tweak** | Concurrency per worker, better routing | Linear algorithm | Bigger servers, cells | Runtime without GC |

The recurring lesson: **performance problems become availability problems** once latency crosses a timeout, a health check or a resource limit. That's why Topic 03's timeouts and load shedding and this topic's headroom and measurement are two halves of the same design.

---

## 5. Interview angle

### 5.1 Common questions and how to answer

**Q1. "How would you reduce the latency of this endpoint?"**
1. **Clarify:** which percentile, measured where, what's the target, and what's the current breakdown?
2. **Measure before changing:** trace one request; list every hop and round trip with its time; find the critical path.
3. **Then apply the seven strategies (§1.8)** in order of cost: do less work (indexes, N+1), fewer round trips (batching, reuse), move closer (cache, CDN), parallelise independent calls, move work off the path (async), precompute, reduce variance (headroom, hedging).
4. **Name the trade-off** of each choice (staleness, load, complexity).

**Q2. "Our p50 is 20 ms but p99 is 900 ms. What's going on?"**
Tail sources: GC pauses, slow hosts or noisy neighbours, a subset of expensive requests (big accounts, hot keys), queueing near saturation, retries after timeouts, cold instances. Approach: break down by host, endpoint, customer and time; look for periodicity; compare service time vs response time. Fixes depend on the cause: probation for bad hosts, hedged requests for idempotent reads, isolating expensive requests, headroom.

**Q3. "A page calls 50 backend services in parallel, each with p99 = 50 ms. What's the page's p99?"**
Much worse than 50 ms: the page waits for the slowest. The chance that *some* call is in its slowest 1% is 1 − 0.99⁵⁰ ≈ 40%, so the page's **p60 or so** is already around 50 ms, and its p99 is set by the backends' p99.9 or worse. Then: reduce fan-out, hedge, tolerate partial results, and set per-backend deadlines.

**Q4. "How would you load test this service?"**
Realistic data and request mix; open-loop arrival rate (avoid coordinated omission); ramp to find the knee; report p50/p99/p99.9 from histograms, plus errors; run long enough to see GC and compaction; test from where users are, or account for the RTT. Know the load generator's own limits.

**Q5. "What's the difference between latency and throughput? Can you improve one and hurt the other?"**
Definitions (§1.1). Batching, queues and larger buffers improve throughput but add latency. More parallelism can improve throughput and hurt tail latency. Little's Law ties them to concurrency.

**Q6. "Why is my service slow under load even though CPU is only 60%?"**
Average CPU hides bursts; some other resource is saturated first (connection pool, thread pool, DB, locks, network, an OS limit); CPU throttling in containers; queueing variance (§1.5). USE method on every resource including pools.

**Q7. "What is a latency budget? Build one for this system."**
§1.7: split the end-to-end target across hops, leave headroom, account for retries, propagate deadlines.

**Q8. "When would you use hedged requests? What can go wrong?"**
Idempotent reads, replicated data, variable per-replica latency, large fan-out. Risks: extra load (cap hedges, e.g. send after p95), load amplification during overload (disable when the system is saturated), non-idempotent operations, no cancellation.

### 5.2 Mistakes that cost points
- Quoting **averages** instead of percentiles, or averaging percentiles across hosts.
- Optimising code before **measuring where the time goes**.
- Ignoring **round trips and distance**: proposing a cross-region synchronous call on the hot path.
- Forgetting **queueing**: assuming latency stays flat until CPU hits 100%.
- Adding **parallel fan-out** without discussing tail amplification.
- Proposing a **cache** without mentioning invalidation, cold starts or hit rate.
- Load testing with a **closed-loop** tool and trusting its p99.
- Treating performance and availability as separate topics. Slow beyond the timeout *is* down.

### 5.3 Follow-ups an interviewer will push with
- "Users in Australia complain, US users are fine." (RTT floor; CDN/edge; regional read replicas; fewer round trips; TLS 1.3/QUIC.)
- "p99 doubled after a deploy, but CPU is unchanged." (More round trips, a new sequential call, a missing index, a lock, a bigger response; compare traces before and after.)
- "Latency spikes every few minutes." (GC, cron, compaction, cache TTL waves, log rotation.)
- "How big should the DB connection pool be?" (Little's Law: throughput × hold time, plus headroom; DB-side limits; a pooler.)
- "We added servers and latency didn't improve." (It wasn't a capacity problem: per-request round trips, a shared bottleneck (USL), or a serial dependency.)
- "How do you know a change made things faster?" (A/B or canary comparisons of latency distributions, enough samples, same load.)

---

## 6. Applying it to Snip

This stage adds **no new code**. Instead it applies the topic to the Snip service from Topics 02 and 03 as a set of diagnostic exercises. The numbers below were measured on Snip stage 03 (3 API replicas behind nginx, Postgres, all on one 4-core VM) using temporary instrumentation that isn't part of the repo.

### 6.1 Case study: the round trips nobody wrote

A redirect looks like one query: `SELECT url FROM links WHERE code = ?`. Turning on Postgres statement logging (`ALTER SYSTEM SET log_statement = 'all'`) shows what actually reaches the database for **one** redirect:

```
LOG:  statement: ;                              <- pool_pre_ping liveness check
LOG:  statement: BEGIN                          <- driver opens a transaction
LOG:  execute <unnamed>: SELECT links.url ...   <- the query we wrote
LOG:  statement: ROLLBACK                       <- pool resets the connection on return
```

**Four round trips for one lookup.** Each is cheap when the DB is on the same machine (the whole DB phase was ~0.8 ms), so nobody notices. Then we put the database "1 ms away" (a TCP proxy that delays every reply by 1 ms, about a cross-zone hop) and measured one request at a time:

| Configuration | Statements per redirect | DB time p50 | End-to-end p50 | Requests/s (1 client) |
|---|---|---|---|---|
| Stage 03 as written (pre-ping, implicit transaction) | 4 | 6.2 ms | 7.7 ms | 127 |
| Without the pre-ping | 3 | 5.1 ms | 6.7 ms | 147 |
| Without pre-ping, read in autocommit mode | **1** | **2.1 ms** | **3.5 ms** | **281** |

Moving the database 1 ms away cost 5 ms per request, because the request crossed the gap four times. Removing the hidden round trips **halved** latency and **doubled** single-client throughput, with no change to the query.

What to take from it:
- **Libraries add round trips silently:** liveness pings, implicit `BEGIN`/`COMMIT`, `SET` statements on checkout, schema checks, ORM lazy loading.
- **Count statements, not queries.** Statement logs, `pg_stat_statements`, or a trace span per round trip reveal them.
- **Every pattern has a reason.** `pool_pre_ping` exists for availability (Topic 03: it detects dead connections after a DB restart). The alternatives are to handle a disconnect error by retrying once (Snip already retries fast connection errors on reads) or to recycle connections on a timer. That's a performance vs availability trade-off to make consciously, not by default.

### 6.2 Exercises

1. **Latency budget.** Write a budget for a redirect (§1.7) with a 100 ms end-to-end p99 target for a user 2,000 km away. How much is left for Snip after the RTT floor and connection setup? What happens to the budget on a cold connection with TLS 1.2 vs TLS 1.3?
2. **Find the knee.** Run `python3 loadtest.py --concurrency N` from Topic 02 for N = 1, 5, 10, 20, 40, 80 and plot p99 against throughput. Where does p99 start to climb? Use Little's Law to check the numbers, and compare with the open-loop sweep in §1.5.
3. **See coordinated omission.** While `loadtest.py` runs, `docker compose pause lb` for one second, then `unpause`. Compare the reported p99 with what a user arriving during that second would have experienced. Why does `loadtest.py`'s design hide it (§1.3)?
4. **Fan-out maths.** Snip adds an analytics page that queries 30 shards in parallel, each with p99 = 40 ms and p99.9 = 200 ms. Estimate the page's p50 and p99. Which technique from §1.6 would you use, and what would it cost?
5. **Connection reuse.** nginx in Snip opens a new connection to an API replica for each request (no upstream `keepalive`). Using §1.4 and §1.8, estimate what that costs per request, and list the two settings that must change together to enable reuse safely (hint: the idle-timeout ordering in §1.8).
6. **Pool sizing.** At 1,500 redirects/s with 2 ms of DB time each, how many DB connections are busy on average? What if a slow query makes it 20 ms? Each replica has `pool_size=5, max_overflow=5` and 2 worker processes: at what DB latency do requests start waiting for a connection?
7. **Diagnose with USE.** Under the knee load from exercise 2, run `docker stats` and the 60-second checklist (§1.9) inside the containers. Which resource saturates first: API CPU, Postgres CPU, nginx, or the load generator itself?

**What comes next for Snip:** read replicas and the consistency cost of reading from them (05), a Redis cache for hot redirects and stampede protection (06), and tracing to see the critical path directly (09).

---

## 7. Sources and further reading

**Papers and engineering articles**
1. Jeffrey Dean, Luiz André Barroso, "The Tail at Scale," *Communications of the ACM* 56(2), February 2013. https://research.google/pubs/the-tail-at-scale/ (PDF: https://pdos.csail.mit.edu/6.824/papers/tail-dean.pdf)
2. AWS, "Summary of the Amazon Kinesis Event in the Northern Virginia (US-EAST-1) Region" (November 2020). https://aws.amazon.com/message/11201/
3. Cloudflare, "How we built Pingora, the proxy that connects Cloudflare to the Internet" (September 2022). https://blog.cloudflare.com/how-we-built-pingora-the-proxy-that-connects-cloudflare-to-the-internet/
4. Heroku, "Routing performance update" (February 2013). https://www.heroku.com/blog/routing_performance_update/
5. Nishtala et al., "Scaling Memcache at Facebook," NSDI 2013. https://www.usenix.org/node/172909 (PDF: https://pdos.csail.mit.edu/6.824/papers/memcache-fb.pdf)
6. Langley et al., "The QUIC Transport Protocol: Design and Internet-Scale Deployment," SIGCOMM 2017. https://research.google/pubs/the-quic-transport-protocol-design-and-internet-scale-deployment/
7. Discord, "Why Discord is switching from Go to Rust" (February 2020). https://discord.com/blog/why-discord-is-switching-from-go-to-rust
8. Discord, "How Discord Stores Trillions of Messages" (March 2023). https://discord.com/blog/how-discord-stores-trillions-of-messages
9. James Hamilton, "The Cost of Latency" (October 2009), quoting Greg Linden and Marissa Mayer, and Velocity 2009 results. https://perspectives.mvdirona.com/2009/10/the-cost-of-latency/
10. Gil Tene, "How NOT to Measure Latency" (QCon). Slides: https://qconsf.com/sf2012/dl/qcon-sanfran-2012/slides/GilTene_HowNotToMeasureLatency.pdf ; summary: https://highscalability.com/your-load-generator-is-probably-lying-to-you-take-the-red-pi/
11. Artsy Engineering, "The Impact of Heroku's Routing Mesh and Random Routing" (February 2013). https://artsy.github.io/blog/2013/02/17/impact-of-heroku-routing-mesh-and-random-routing
12. AWS Builders' Library, "Using load shedding to avoid overload." https://aws.amazon.com/builders-library/using-load-shedding-to-avoid-overload/
13. Netflix, `concurrency-limits` library. https://github.com/Netflix/concurrency-limits
14. Brendan Gregg (Netflix Technology Blog), "Linux Performance Analysis in 60,000 Milliseconds" (2015). https://netflixtechblog.com/linux-performance-analysis-in-60-000-milliseconds-accc10403c55
15. Stack Exchange, "Outage Postmortem – July 20, 2016." https://stackstatus.net/post/147710624694/outage-postmortem-july-20-2016
16. Slack Engineering, "Slack's Outage on January 4th 2021" (cross-referenced from Topic 02). https://slack.engineering/slacks-outage-on-january-4th-2021/
17. Brendan Gregg, "The USE Method." https://www.brendangregg.com/usemethod.html
18. W3C, "Server Timing." https://www.w3.org/TR/server-timing/
19. James Somers (Rap Genius), "Heroku's Ugly Secret" (February 2013). https://rapgenius.com/James-somers-herokus-ugly-secret-lyrics

**Books**
20. Brendan Gregg, *Systems Performance: Enterprise and the Cloud*, 2nd ed., Addison-Wesley, 2020.
21. Martin Kleppmann, *Designing Data-Intensive Applications*, O'Reilly, 2017. Ch. 1, "Describing Performance."
22. Ilya Grigorik, *High Performance Browser Networking*, O'Reilly, 2013. Free at https://hpbn.co/
23. Mor Harchol-Balter, *Performance Modeling and Design of Computer Systems: Queueing Theory in Action*, Cambridge University Press, 2013.
24. Beyer, Jones, Petoff, Murphy (eds.), *Site Reliability Engineering*, O'Reilly, 2016. Ch. 6, "Monitoring Distributed Systems" (the four golden signals). https://sre.google/sre-book/monitoring-distributed-systems/
