# 09. Observability: Monitoring, Metrics, Logs, Traces and SLOs

> **Observability** is how well you can work out what a system is doing, and why, from the data it emits, *including for problems you didn't predict*. **Monitoring** is the part of it that watches for problems you *did* predict and tells a human when one happens.

Scalability (Topic 02) asked "what happens with 10x more load?", availability (Topic 03) asked "what happens when something breaks?", and performance (Topic 04) asked "where did the time go?". All three assumed you could *see* the answer. This topic is about making that true: **"is it broken right now, for whom, and why?"** It is also the topic interviewers use to tell people who have run production systems from people who have only designed them.

**After this topic you should be able to:**
- Explain monitoring vs observability, black-box vs white-box, symptoms vs causes, and known vs unknown failure modes.
- Pick the right signal for a question: **metrics, logs, traces** (and profiles and events), and know what each costs.
- Instrument a service with **RED**, resources with **USE**, and both with the **four golden signals**, using counters, gauges and histograms correctly.
- Do the **cardinality maths** that decides your metrics bill, and know why a user id must never be a metric label.
- Explain distributed tracing from first principles (Dapper): spans, context propagation, `traceparent`, head vs tail sampling, and what OpenTelemetry standardises.
- Turn an SLO into **multi-window, multi-burn-rate alerts**, and design paging that wakes people only for things that matter.
- Debug methodically: from an alert, to a graph, to a log line, to one trace, to the cause.
- Tell the stories of observability failures at Roblox, GitLab, Datadog and Cloudflare, and how Google, Uber, Netflix, Meta and Stripe built their observability.

---

## Table of contents
1. [Concept in depth](#1-concept-in-depth)
2. [Factors to consider](#2-factors-to-consider)
3. [Real products](#3-real-products)
4. [Production incidents](#4-production-incidents)
5. [Interview angle](#5-interview-angle)
6. [Build piece: Snip stage 09](#6-build-piece-snip-stage-09)
7. [Sources and further reading](#7-sources-and-further-reading)

### The books and papers this topic draws on

| Book / paper | What we take from it |
|---|---|
| **Beyer, Jones, Petoff, Murphy (eds.), *Site Reliability Engineering* (Google, O'Reilly 2016)**, ch. 4 and 6, free at [sre.google/books](https://sre.google/books/) | Black-box vs white-box, symptoms vs causes, the four golden signals, rules for paging, SLIs and SLOs |
| ***The Site Reliability Workbook*** (Google, O'Reilly 2018), "Implementing SLOs" and "Alerting on SLOs" | Choosing SLIs, the error budget policy, multi-window multi-burn-rate alerts, precision/recall/detection time/reset time |
| **Charity Majors, Liz Fong-Jones, George Miranda, *Observability Engineering* (O'Reilly 2022)** | Observability vs monitoring, high cardinality and high dimensionality, wide structured events, the "core analysis loop" for debugging |
| **Cindy Sridharan, *Distributed Systems Observability* (O'Reilly 2018)**, free e-book | The three pillars and their trade-offs, testing vs monitoring, the limits of each signal |
| **Benjamin Sigelman et al., "Dapper, a Large-Scale Distributed Systems Tracing Infrastructure" (Google, 2010)** | The span model, sampling, low overhead, why tracing must be built into shared libraries |
| **Brendan Gregg, *Systems Performance* (2nd ed., 2020)** and the **USE method** | Utilisation, saturation, errors for every resource (also in Topic 04) |

---

## 1. Concept in depth

### 1.1 Monitoring vs observability

The two words are often used as synonyms. The distinction is worth making in an interview because it changes what you build.

- **Monitoring** answers questions you decided to ask *in advance*. You choose a metric, a threshold and an alert: "page if the error rate is above 1% for 5 minutes." It is excellent for **known failure modes**: the disk fills, the database goes down, the error rate jumps.
- **Observability** is a property of the system: how well you can answer *new* questions from the telemetry it already emits, **without shipping new code to ask them**. The term comes from control theory (Rudolf Kálmán, 1960): a system is observable if its internal state can be inferred from its outputs. Majors et al. adapt it for software: can you understand any state the system has got itself into, however novel, from the outside? [7]

The reason this matters: in a monolith on three servers, most failures are a short list you can enumerate and dashboard. In a system of hundreds of services, feature flags, tenants and deploys, most incidents are **"unknown unknowns"**: a combination nobody predicted (one customer, on one app version, hitting one shard, during one deploy). A dashboard built last quarter can't show a combination nobody thought of. You need data that is rich enough to **slice by any dimension after the fact**.

```mermaid
flowchart LR
    subgraph Monitoring["Monitoring: known unknowns"]
        Q1["Is the error rate above 1%?"] --> D1[Dashboard + alert<br/>decided in advance]
    end
    subgraph Observability["Observability: unknown unknowns"]
        Q2["Why are only Android users<br/>in eu-west seeing 502s since 14:05?"] --> D2[Rich events, traces<br/>slice by any field, after the fact]
    end
```

You need both. Monitoring tells you *that* something is wrong (cheaply, reliably, at 3 AM). Observability tells you *what* and *why*, especially the first time it happens.

Two more distinctions from the SRE book [1]:

| | Meaning | Good for | Blind spot |
|---|---|---|---|
| **Black-box** monitoring | Test externally visible behaviour, as a user would (probes, synthetic checks) | "Users are affected right now"; catches failures *outside* your process (DNS, load balancer, network) | Says nothing about why; only notices after users are hit |
| **White-box** monitoring | Metrics, logs and traces exposed by the system's internals | Causes, and early warning (a queue filling *before* it overflows) | Can't see requests that never reached your code |
| **Symptom** | "What's broken": errors, slowness, as users feel it | Paging | |
| **Cause** | "Why": DB CPU at 100%, a replica down, a full disk | Debugging, dashboards, tickets | Paging on causes is noisy: many causes don't hurt users |

> **Interview line:** "I page on symptoms measured as close to the user as I can, and I use causes for diagnosis. Black-box probes tell me users are hurting; white-box telemetry tells me why."

### 1.2 The signals: metrics, logs, traces (and profiles, events)

The "three pillars" framing is popular and a little misleading (Sridharan and Majors both criticise it [7][8]): they are not three separate things to collect, they are **three ways of aggregating the same underlying events**, each with a different cost and a different question it answers well.

| Signal | What it is | Answers well | Cost driver | Weakness |
|---|---|---|---|---|
| **Metrics** | Numbers aggregated over time: counters, gauges, histograms, with a few labels | "Is it broken? How badly? Since when? Trend?" Cheap alerting | Number of **time series** (label combinations), not traffic | Aggregated: the detail of individual requests is gone. High-cardinality labels are unaffordable |
| **Logs** | Timestamped records of discrete events, ideally structured (JSON) | "What exactly happened in this request / on this host?" | **Volume**: bytes per event × events per second × retention | Expensive at high traffic; hard to correlate across services without ids |
| **Traces** | The path of one request through every service, as a tree of timed **spans** | "Where did the time go? Which service failed? What called what?" | Spans per request × requests **sampled** | Usually sampled, so the one request you need may not be there; needs every hop instrumented |
| **Profiles** | Where CPU, memory or locks are spent, by stack trace, sampled continuously | "Which function is burning the CPU?" | Sampling frequency × hosts | Not request-scoped (usually) |
| **Wide events** | One rich, structured record per unit of work (request) with *many* fields | Ad-hoc slicing by any dimension: the observability use case | Volume, like logs; mitigated by sampling with weights | Needs a columnar store built for it (Scuba, Honeycomb, ClickHouse) |

A useful way to remember how they relate: **a metric is a pre-aggregated count of events; a log line is one event; a trace is the events of one request, linked by causality.** If you keep rich events, you can derive the metrics; you can never go the other way.

```mermaid
flowchart TB
    R["One request:<br/>GET /aZ3kQ9x, user 42, app v3.1,<br/>region eu-west, 87 ms, 302, shard 7, cache miss"]
    R --> M["Metric: increment<br/>requests_total{route='/{code}', status='302'}<br/>observe 0.087 s in a histogram"]
    R --> L["Log line: every field above,<br/>plus request_id and trace_id"]
    R --> T["Trace: span 'GET /{code}' 87 ms<br/>└─ span 'db lookup' 61 ms<br/>   └─ span 'SELECT' 58 ms"]
    M -.->|"cheap, aggregated,<br/>low cardinality only"| A[Alert + dashboard]
    L -.->|"search one request,<br/>or slice by any field"| B[Debugging]
    T -.->|"critical path,<br/>which hop"| B
```

**The correlation ids are what make three signals one system.** Every log line and every span carries the same `trace_id` (and a `request_id`). A spike on a graph gives you a time range; the logs in that range give you failing request ids; the trace of one of them shows which hop failed. Without shared ids you have three unrelated data piles. Snip stage 09 does exactly this (§6).

### 1.3 Metrics in depth

#### The four types (Prometheus naming, others are similar)

| Type | What it holds | Example | Query with | Common mistake |
|---|---|---|---|---|
| **Counter** | A number that only goes up (resets to 0 on restart) | `http_requests_total` | `rate(x[5m])`: per-second increase, handles resets | Graphing the raw counter, or using a gauge for a count (loses increments between scrapes) |
| **Gauge** | A value that goes up and down | in-flight requests, queue depth, memory | the value, `max_over_time` | Sampling a fast-changing gauge every 15 s misses the spikes between scrapes |
| **Histogram** | Counts of observations in **buckets** (`le` = "less than or equal"), plus sum and count | request duration | `histogram_quantile(0.99, sum by (le) (rate(x_bucket[5m])))` | Buckets that don't include your SLO threshold; too many buckets (each one is a series) |
| **Summary** | Quantiles computed **in the client** | p50/p99 per process | the value | **Can't be aggregated across instances** (Topic 04: you can't average percentiles) |

**Prefer histograms over summaries** for anything you will aggregate across replicas, which is almost everything. The Prometheus documentation is explicit that summary quantiles can't be meaningfully aggregated [12]. A histogram's precision is limited by its buckets: it can tell you *exactly* what fraction of requests took ≤ 100 ms only if 0.1 s is a bucket boundary. That's why you choose buckets **around your SLO thresholds** (Snip's include 0.1 s for exactly this reason). Newer formats (Prometheus native histograms, OpenTelemetry exponential histograms, DDSketch, HdrHistogram) use exponential buckets to get good relative precision at every scale with a bounded number of buckets.

#### Pull vs push

| | Pull (Prometheus scrapes `/metrics`) | Push (the app sends to a collector: StatsD, OTLP, Datadog agent) |
|---|---|---|
| Liveness | A failed scrape *is* a signal (`up == 0`) | Silence is ambiguous: dead, or just idle? |
| Discovery | Prometheus must know every target (service discovery) | Targets only need the collector's address |
| Short-lived jobs | Can be missed between scrapes (use a push gateway) | Natural fit |
| Load control | The monitoring system controls the rate | A misbehaving client can flood the collector |
| Firewalls / NAT | The monitor must reach the app | The app must reach the monitor |

Neither is universally better. Note the "failed scrape is a signal" advantage has a catch with dynamic discovery, which Snip measured: when a container dies, it drops out of DNS, Prometheus stops scraping it, and its `up` series **disappears rather than going to 0**. `up == 0` never fires. Alert on how many targets *should* exist instead (§6.4).

#### What to measure: USE, RED, golden signals

These are covered as diagnosis methods in [Topic 04 §1.9](../04-performance/README.md#19-diagnosing-a-slow-system-method-before-tools). As an **instrumentation checklist**:

- **RED for every service endpoint** (Tom Wilkie [11]): **R**ate, **E**rrors, **D**uration (as a histogram). These are the user-facing symptoms.
- **USE for every resource** (Brendan Gregg [10]): **U**tilisation, **S**aturation, **E**rrors, for CPU, memory, disks, network, *and* software resources: thread pools, connection pools, queues, file descriptors, locks. These are the causes.
- **The four golden signals** (SRE book [1]): latency, traffic, errors, saturation. RED plus saturation. Two details from the book that people miss: measure **the latency of errors separately** from successes (a fast 500 makes the latency graph look better), and pick a **saturation** signal that predicts trouble *before* it arrives (queue depth, pool wait time, in-flight requests), not CPU alone.

Snip stage 09 exposes RED per route, in-flight requests (saturation), database call latency *by outcome* (ok / timeout / unavailable / conflict), and the state of every circuit breaker.

#### Cardinality: the number that decides your bill

A **time series** is one unique combination of metric name and label values. The number of series is the **product** of the number of values of each label:

```
series = Π (distinct values of each label)        per metric, per instance

http_request_duration_seconds_bucket{method, route, status, le}
  = 3 methods × 10 routes × 6 status codes × 12 buckets = 2,160 series per instance
  × 50 instances                                         = 108,000 series

Add  user_id  (1,000,000 users):                        = 108 billion series. Impossible.
```

Each series costs memory in the time-series database (Prometheus keeps the recent "head" block in memory), CPU on every scrape and query, and money in a hosted product, which usually bills per series or per custom metric. Cardinality explodes in ways that are easy to miss:

- **Unbounded values in labels:** user ids, request ids, email addresses, full URLs, **raw paths with ids in them** (`/links/aZ3kQ9x` instead of `/links/{code}`), error messages, SQL text.
- **Multiplying dimensions:** each new label multiplies, not adds. `pod` × `route` × `status` × `le` grows fast during a deploy when old and new pods both exist.
- **Churn:** short-lived pods and containers each create new series; a Kubernetes cluster that reschedules often has many more series over a day than at any instant.

Snip §6 measures it: labelling by the raw path instead of the route template took Prometheus from **about 1,000 to about 80,000 series** after one 6,000-request load test, and each scrape from **58 samples in 5 ms to 26,000 samples in 530 ms**.

**The rule:** metric labels must have **bounded, small** sets of values (route templates, status *classes*, region, version). High-cardinality fields (user, request, tenant at scale, path) belong in **logs, traces and wide events**, where you pay per event instead of per combination. This is the central trade-off of the whole topic: metrics are cheap *because* they throw away detail.

### 1.4 Logs in depth

- **Structured, not prose.** `{"level":"error","route":"/{code}","status":503,"db_error":"DBCallTimeout","request_id":"..."}` can be filtered, counted and joined; `"Error: lookup failed for aZ3kQ9x after 500ms"` needs a regex and breaks when someone rewords it.
- **One wide line per request** ("canonical log line"). Stripe's practice is to emit, at the end of each request, a single line with every important field about it (user, endpoint, status, duration, rate-limit state, database time, and many more), in addition to normal logging. Most questions can then be answered by querying one line type, and Stripe built aggregate analytics from them [24]. This is the same idea as Majors' **wide events** [7].
- **Correlation ids** in every line: a `request_id` minted at the edge (Snip's nginx uses `$request_id` and passes it as `X-Request-ID`), and the `trace_id` from the tracing context.
- **Levels are a contract.** `ERROR` should mean "a human may need to look"; if it fires for expected conditions (a 404, a taken alias), people learn to ignore it.
- **Sampling and budgets.** At 100,000 requests/s, logging 1 KB per request is 100 MB/s, about 8.6 TB/day before replication. Keep every error and slow request, sample the boring successes (record the sample rate so counts can be re-weighted, as Scuba does [18]), and set retention per stream.
- **Never log secrets or personal data you don't need.** Logs get copied to more places with weaker access control than databases. Mask tokens, card numbers, passwords; think about data residency (Topic 10).
- **Logging can take you down.** Synchronous logging to a slow disk or a blocked pipe stalls request threads; a log storm during an incident can saturate disks and network exactly when you need them. Use asynchronous, bounded buffers that **drop** under pressure rather than block, and rate-limit repetitive errors. Cloudflare's November 2025 outage included exactly this effect (§4.4).

### 1.5 Distributed tracing

#### The model (Dapper, 2010)

Google's Dapper paper defined the model every tracing system uses today [5]:

- A **trace** is the tree of work done for one request, identified by a **trace id** shared by all its parts.
- A **span** is one timed operation within it (an RPC, a DB query, a function), with a **span id**, a **parent id**, a name, start and end times, and annotations (attributes and events). Spans with no parent are root spans.
- **Context propagation:** when a service calls another, it passes the trace id and its own span id (as the child's parent) in the request headers. Each service reports its spans independently; a backend reassembles the tree.

```mermaid
sequenceDiagram
    participant C as Client
    participant N as nginx
    participant A as Snip API
    participant P as DB pool thread
    participant D as Postgres
    C->>N: GET /aZ3kQ9x
    N->>A: X-Request-ID: 8204… (traceparent passes through)
    Note over A: span "GET /{code}" (root)<br/>trace_id = ec13…
    A->>P: run_db(lookup) with copied context
    Note over P: span "db lookup_link"<br/>parent = GET /{code}
    P->>D: SELECT url FROM links …
    Note over P: span "SELECT" (SQLAlchemy)<br/>parent = db lookup_link
    D-->>P: row
    P-->>A: url
    A-->>N: 302 + X-Trace-ID: ec13…
    N-->>C: 302
```

Dapper's design goals were **low overhead, application-level transparency and ubiquitous deployment**, and its key decisions were to **instrument a small number of shared libraries** (the RPC, threading and control-flow libraries) so application developers didn't have to, and to **sample**. Its measurements show why sampling is not optional: on a web search cluster, tracing every request raised latency by **16.3%**, sampling 1 in 16 by **2.12%**, and at **1 in 1,024** the effect was within measurement noise. Even sampled, Google's clusters produced **over 1 TB of trace data per day** [5].

#### Propagation: the part that breaks

Context must cross every boundary: HTTP calls, message queues, thread pools, async callbacks, batch jobs. Wherever one is missed, the trace splits in two and the critical path disappears. The standard header is the **W3C Trace Context** `traceparent` [14]:

```
traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01
             │  └─ trace id (16 bytes, hex)     └─ parent span id  └─ flags (01 = sampled)
             └─ version
```

Snip ran into the classic in-process version of this. Database calls run on a dedicated `ThreadPoolExecutor` (Topic 03's bulkhead). Python's `contextvars`, which OpenTelemetry uses to track the current span, are **not copied into executor threads**, so without a fix every SQL span would have started a new, orphaned trace, and log lines from the DB thread would have lost their request id. The fix is one line, `contextvars.copy_context().run(...)`, but you only notice it is needed by looking at a trace. Message queues are the cross-service version: the trace context must go into the **message headers**, and the consumer's span links to the producer's (Topic 08).

#### Sampling: head vs tail

| | Head sampling | Tail sampling |
|---|---|---|
| Decided | At the root, before anything is known (e.g. keep 1%) | After the trace finishes, by a collector that has seen all its spans |
| Rule | Random (trace-id ratio); decision travels in `traceparent` flags so all services agree | Keep all errors, all slow traces, plus a small % of the rest |
| Cost | Cheapest: unsampled requests create almost nothing | Every span must be buffered somewhere until the decision |
| Weakness | **The interesting 0.1% (errors, the p99.9) is mostly thrown away** | Collector memory; spans of one trace must reach the same collector |

Many teams combine them: head-sample generously, then tail-sample in an OpenTelemetry Collector to keep errors and slow traces. Whatever you sample, **compute metrics from 100% of requests**, never from sampled traces, or your rates and percentiles are estimates of estimates.

**Exemplars** connect the two: a histogram bucket can carry the trace id of one example request that landed in it, so you can click from a p99 spike on a graph straight to a trace that caused it (supported in Prometheus with the OpenMetrics format, and in OpenTelemetry).

#### What tracing is for, beyond "where did the time go"

- The **critical path** of a request, and which calls could run in parallel ([Topic 04 §1.7](../04-performance/README.md#17-latency-budgets)).
- **Service dependency maps** built from real traffic, which are often different from the architecture diagram.
- Finding **N+1 calls** and retry storms: a trace with 40 identical DB spans, or three nested layers of retries.
- Seeing **work that outlives the request**. In Snip's frozen-database experiment, the trace shows the request giving up after 500 ms while the child `connect` span keeps going for 2,008 ms (§6.3). Timeouts stop the waiting, not the work.

### 1.6 OpenTelemetry: the standard plumbing

**OpenTelemetry (OTel)** is a CNCF project, formed in 2019 by merging OpenTracing and OpenCensus, that standardises how telemetry is **produced and transported**, not where it's stored or how it's displayed [15]:

```mermaid
flowchart LR
    subgraph Service
        API[OTel API<br/>what code calls] --> SDK[OTel SDK<br/>sampling, batching,<br/>resource attributes]
        AI[Auto-instrumentation<br/>HTTP server, DB client,<br/>queues] --> SDK
    end
    SDK -->|OTLP| COL[OTel Collector<br/>receive, process:<br/>tail-sample, redact, batch<br/>export]
    COL --> J[(Jaeger / Tempo<br/>traces)]
    COL --> P[(Prometheus / Mimir<br/>metrics)]
    COL --> L[(Loki / Elastic / ClickHouse<br/>logs)]
    COL --> V[(Any vendor)]
```

- **API** (what libraries and app code call) is separate from the **SDK** (the implementation), so a library can be instrumented once without choosing a vendor.
- **OTLP** is the wire protocol; **semantic conventions** standardise attribute names (`http.request.method`, `db.system`, `service.name`) so dashboards and queries work across languages and vendors.
- The **Collector** is a separate process that receives, processes (sampling, redaction, enrichment) and exports to any backend. Running one decouples apps from vendors and is where tail sampling lives.
- **Maturity (late 2026):** the specification status page lists tracing API, SDK and protocol as **stable**, metrics API and protocol as stable (SDK mixed), logs as stable, and **profiles** still **in development** as a fourth signal [15]. Check the status page before relying on a specific language SDK.

The design lesson: **instrument against a vendor-neutral API and ship through a collector**. Changing backends then becomes a collector configuration change, not a code change across every service. That's leverage in a cost negotiation too (§3.6).

### 1.7 SLIs, SLOs and error budgets in practice

[Topic 03 §1.2](../03-availability/README.md#12-measuring-availability) introduced SLI, SLO and SLA, and [§1.3](../03-availability/README.md#error-budgets-and-burn-rate) the error budget and burn rate. Here is how you actually implement them.

**1. Choose the SLI as good events / valid events**, for each critical user journey [3]:

| SLI type | Good event | Valid event | Snip |
|---|---|---|---|
| Availability | Response not a 5xx (and not a timeout) | All requests to the route, excluding health checks | `status !~ "5.."` / all, per route |
| Latency | Served under a threshold | Successful requests | Redirects under 100 ms |
| Freshness | Data newer than X | Reads | (Topic 05: replica lag) |
| Correctness | Right answer | Checked requests | (a probe that verifies the redirect target) |
| Durability | Data still readable | Stored objects | (backup restore tests: see GitLab, §4.2) |

Decisions hidden in that table: **is a 404 good?** (yes for Snip: the service answered correctly). **Is a stale redirect from degraded mode good?** (yes: the user got where they were going; that's the point of Topic 03's degraded mode). **Is a 429 rate-limit good?** (usually yes, if the client exceeded its quota).

**2. Choose where to measure.** From most to least faithful to the user, and from hardest to easiest:

| Where | Sees | Misses |
|---|---|---|
| Client / real-user monitoring | Everything the user experiences, including network and DNS | Hard to collect; noisy (bad phone networks) |
| Synthetic probes (black-box) | Full path from outside, steady and comparable | Only the paths you probe |
| Load balancer logs | All requests that reached you, including those the app never saw | The internet and DNS before the LB |
| Application metrics (white-box) | Rich detail per route | **Every request that failed before reaching the app** |

Snip §6 shows the last row concretely: when a replica is killed, nginx sees `502` from the dead replica and retries on another, and **none of that appears in the API's metrics**. Prometheus said 100% the whole time; only the nginx log (`"upstream_status":"502, 302"`) and the black-box probe saw what happened. Measure the SLI at the load balancer or with probes, and use app metrics for diagnosis.

**3. Set the SLO from user expectations and past performance**, not from what's possible. Start slightly looser than current performance, then tighten. **4. Write an error budget policy** that says what happens when the budget is spent (feature freeze, reliability work) and get it signed by product before you need it [3]. **5. Alert on burn rate**, next section.

### 1.8 Alerting: page on burn rate, not on thresholds

The SRE book's rules for paging [1]:

- **Every page should be actionable**, and every page response should require intelligence. If a page merely merits a robotic response, it shouldn't be a page (automate it).
- **Page on symptoms**, not causes. A replica down, a CPU at 90% or a breaker open may not hurt users; those are tickets or dashboard items.
- Pages should be about a **novel** problem or an event that hasn't been seen before.

*The Site Reliability Workbook* evaluates alerting strategies on four properties [2]:

| Property | Meaning | Bad when |
|---|---|---|
| **Precision** | Share of alerts that were significant | Low precision = noise = alert fatigue |
| **Recall** | Share of significant events that alerted | Low recall = outages found by customers |
| **Detection time** | How long until the alert fires | Long = budget burned before anyone knows |
| **Reset time** | How long the alert keeps firing after the fix | Long = confusion, ignored alerts |

It then walks through progressively better strategies: a static threshold on the error rate (high recall, terrible precision), longer windows (better precision, slow detection and reset), and lands on **multi-window, multi-burn-rate alerts**. For a 99.9% SLO over 30 days:

| Severity | Long window | Short window | Burn rate | Budget consumed when it fires |
|---|---|---|---|---|
| Page | 1 hour | 5 minutes | 14.4 | 2% |
| Page | 6 hours | 30 minutes | 6 | 5% |
| Ticket | 3 days | 6 hours | 1 | 10% |

```
burn rate         = observed error ratio / (1 − SLO)
budget consumed   = burn rate × window / SLO period
                  = 14.4 × 1 h / 720 h = 2%
alert if          error_ratio(1h) > 14.4 × 0.001  AND  error_ratio(5m) > 14.4 × 0.001
```

The **long window** gives precision (a 30-second blip doesn't page). The **short window**, which the Workbook suggests should be about **1/12 of the long one**, makes the alert **reset** soon after the problem stops instead of firing for another hour [2]. Snip's `slo-rules.yml` implements the two paging rows; §6 measures how fast it fires and resets.

A consequence worth saying in an interview: **with burn-rate alerting, small outages don't page, and that is correct.** A 30-second total outage of an endpoint is 0.8% of an hour, below the 1.44% needed to page on the 1-hour window. It spends budget, it shows up in the weekly SLO review, but nobody is woken up.

**Other alerting hygiene:**

- **Runbook link in every alert**: what it means, the first three things to check, who owns it.
- **Route by severity:** page (wake someone), ticket (next working day), log (dashboard only).
- **Group and inhibit:** one root cause (a DB outage) should produce one page, not 300 (Alertmanager's grouping and inhibition).
- **Review alerts like code:** every page that wasn't actionable is a bug in the alerting. Track pages per on-call shift; Google's SRE book aims for at most two incidents per 12-hour shift, so engineers have time to handle each one properly.
- **Monitor the monitoring.** A **dead man's switch** (Snip's `Watchdog` alert is always firing; an external service pages if it *stops* arriving) catches a broken alerting pipeline. And keep monitoring **outside the failure domain** it watches: Roblox (§4.1), Datadog's customers (§4.3) and AWS S3's status page in 2017 ([Topic 03 §4.4](../03-availability/README.md#44-aws-s3-february-28-2017-one-typo-four-hours)) all learned this.
- **Alert on the absence of good things.** "Backups succeeded in the last 25 hours", "the nightly job ran", "the queue consumer processed something in the last 10 minutes". Failures that produce no errors produce no alerts unless you alert on the missing success. GitLab's 2017 data loss is the canonical example (§4.2).

### 1.9 Dashboards and the debugging loop

**Dashboards are for orientation, not discovery.** A good set has a hierarchy:

1. **Service overview (one per service):** the SLOs and their budgets, RED per endpoint, and saturation. Readable in 10 seconds during an incident.
2. **Dependency views:** each downstream's latency and errors *as seen by the caller* (Snip's `snip_db_call_duration_seconds{op, outcome}`).
3. **Resource views (USE):** hosts, pools, queues.
4. **Deploy and change markers** on every graph. Most incidents start with a change; "what changed at 14:05?" should be answerable at a glance.

Anti-patterns: 40-panel dashboards nobody can read under stress; averages instead of percentiles; per-host p99 lines averaged together; graphs of causes with no symptom graph; dashboards that were built for one incident and never deleted.

**The core analysis loop** (Majors et al. [7]) is how observability is used once a dashboard runs out:

```mermaid
flowchart LR
    A["1. Start from the symptom<br/>(alert: /links burning budget)"] --> B["2. Slice: what's different<br/>about the bad requests?<br/>(host? route? version? tenant?)"]
    B --> C["3. Form a hypothesis<br/>(only creates fail; breaker open)"]
    C --> D["4. Verify with detail<br/>(log lines, one trace)"]
    D -->|not explained| B
    D -->|explained| E["5. Mitigate first,<br/>then fix the cause"]
```

Step 2 is where cardinality matters: you can only slice by a dimension you kept. Metrics let you slice by the labels you chose in advance; wide events and traces let you slice by anything you recorded.

### 1.10 Cost: observability is a budget line

Observability commonly costs a noticeable share of infrastructure spend, and it grows with traffic, services, cardinality and retention, often faster than the product does. The most-discussed public data point is a **$65 million Datadog bill for 2021**, which Gergely Orosz reported was Coinbase's (the company hasn't confirmed it on the record); Coinbase then started a migration to an in-house Grafana, Prometheus and ClickHouse stack, before Datadog renegotiated and they stayed [23].

Levers, in order of how much they usually save:

| Lever | How | Trade-off |
|---|---|---|
| **Cut cardinality** | Drop or bucket unbounded labels; route templates; status classes | Can't slice metrics by the dropped label (use logs/traces) |
| **Sample** | Head/tail sample traces; sample success logs, keep errors | The rare request may be gone; must re-weight counts |
| **Aggregate early** | Recording rules, rollups at ingestion (Uber's M3 [16]) | Raw data gone |
| **Tier retention** | High resolution for days, downsampled for months, archive to object storage | Old incidents less detailed |
| **Drop unused telemetry** | Find metrics nobody queries; debug logs in prod | Someone needed it once |
| **Own the pipeline** | OTel Collector in front of any vendor | Engineering time to run it |

### 1.11 Trade-offs summary

| Option | Gains | Costs | Use when |
|---|---|---|---|
| Metrics (Prometheus-style) | Cheap alerting and trends at any traffic | No per-request detail; cardinality limits | Always: RED, USE, SLOs |
| Structured logs / canonical lines | Full detail of each event; easy to search | Volume cost; needs sampling at scale | Always; one wide line per request |
| Distributed tracing | Critical path across services | Instrumentation of every hop; sampling misses rare cases | More than a handful of services, or fan-out |
| Wide events in a columnar store | Slice by any dimension after the fact | A specialised store; volume | Many services, many tenants, frequent novel failures |
| Continuous profiling | Function-level CPU and memory cost | Agent overhead (small); another tool | CPU-bound services, cost optimisation |
| Black-box probes | User's view; catches failures outside your code | Only the paths you probe | Every user-facing SLO |
| Head sampling | Cheapest tracing | Misses rare errors | High traffic, early stage |
| Tail sampling | Keeps errors and slow traces | Collector memory and routing | When the rare cases matter (usually) |
| Burn-rate alerts | High precision and recall, fast reset | Needs an SLO and enough traffic | Paging for any service with an SLO |
| Threshold alerts on causes | Simple | Noisy, misses unknown causes | Tickets and capacity, not pages |
| Vendor (SaaS) | Fast to adopt, little to run | Per-series/per-GB cost grows with you; lock-in | Small teams, early stage |
| Self-hosted (Prometheus, Grafana, Loki, Tempo, Jaeger) | Cost control, data stays in-house | People to run it, and to keep *it* available | Large scale or strict data residency |

---

## 2. Factors to consider

> Use this to decide *what* to observe and *how much to spend* on it, before picking tools.

### 2.1 Think in levels

```mermaid
flowchart TB
    L1["1. Business: which journeys need SLOs, what an outage costs, who is on call"] --> L2["2. Application: services, hops, sync vs async, where requests can fail unseen"]
    L2 --> L3["3. Traffic: volume (sets sampling), burstiness, tenants"]
    L3 --> L4["4. Data: what is high-cardinality, what is sensitive, retention"]
    L4 --> L5["5. Infrastructure: where telemetry runs, failure domains, dynamic discovery"]
    L5 --> L6["6. Operations: alert routing, runbooks, deploy markers, incident process"]
    L6 --> L7["7. Team and cost: who builds and runs it, budget, vendor vs self-host"]
```

**Questions to ask the interviewer:**
1. Which user journeys matter most, and what's the SLO for each (availability, latency, at which percentile)?
2. How many services and how much traffic? (Sets whether tracing is essential and how much to sample.)
3. Are there tenants or customers whose experience must be visible separately?
4. Is there sensitive data (PII, payments, health) that must not reach logs, or must stay in a region?
5. Who is on call, and how big is the team? (Sets how many alerts are affordable.)
6. Build or buy? Any existing stack?

### 2.2 Business level

| Factor | Question | Strategies | Example |
|---|---|---|---|
| **Critical journeys** | What must work, and how would a user notice? | One SLO per journey, measured near the user | Snip: redirect availability and latency; create availability |
| **Cost of an outage** | Per minute, in revenue or trust? | Tighter SLO, faster detection (shorter windows), more on-call | Payments justify a 24/7 rota; an internal tool doesn't |
| **Contractual SLAs** | Refunds or penalties? | SLO stricter than SLA; SLI measured the same way as the SLA | |
| **Per-customer visibility** | Do big customers need their own view? | Tenant as a log/trace field; per-tenant SLOs only for the few that pay for it | Tenant id as a metric label is fine for 50 tenants, not 5 million |

### 2.3 Application level

| Factor | Question | Strategies | Example |
|---|---|---|---|
| **Number of hops** | One service or a call graph? | Tracing becomes essential past a few services; propagate context everywhere | Dapper was built because no one could explain slow search requests across dozens of services [5] |
| **Async boundaries** | Queues, thread pools, callbacks, batch jobs? | Carry trace context in message headers and across executors; link spans | Snip's DB thread pool broke context until it was copied by hand |
| **Where can requests fail unseen?** | Load balancer, gateway, client, DNS? | Measure SLIs at the LB or with probes, not only in the app | Snip: nginx 502s on a killed replica are invisible to app metrics (§6) |
| **Dependencies** | Which downstreams can be slow? | Per-dependency latency and errors *from the caller's side*; breaker state | `snip_db_call_duration_seconds{op, outcome}` |
| **Things that must happen** | Backups, cron jobs, consumers | Alert on missing success (heartbeat / dead man's switch) | GitLab's backups (§4.2) |

### 2.4 Traffic level

| Factor | Question | Strategies | Example |
|---|---|---|---|
| **Volume** | Requests per second? | Metrics from 100%; sample traces and success logs; keep all errors | Dapper: 1/1024 was enough at Google's volume [5] |
| **Low traffic** | Only a few requests a minute? | Burn-rate alerts get noisy (one error = 10%); use synthetic traffic, longer windows, or count-based alerts | The Workbook discusses low-traffic services explicitly [2] |
| **Spikes** | Viral links, launches? | Telemetry pipeline sized for peak, with bounded buffers that drop instead of block | |
| **Tenants and skew** | One customer = most traffic? | Top-N by tenant in logs/events; per-tenant quotas | Topic 02's hot keys |

### 2.5 Data level

| Factor | Question | Strategies | Example |
|---|---|---|---|
| **Cardinality** | Which fields are unbounded? | Unbounded → logs/traces; bounded → metric labels; cardinality limits in the pipeline | Snip §6: raw path label, 1,000 → 80,000 series |
| **Sensitivity** | PII, secrets, payment data? | Redact at the source or in the collector; allow-lists of fields; access control on logs | Logs often outlive and out-replicate the database |
| **Retention** | How far back do you need detail? | Hot (days, full resolution), warm (weeks, downsampled), cold (archive) | Uber's M3 downsamples at ingestion [16] |
| **Clock skew** | Are timestamps comparable across hosts? | NTP; trust span durations (one clock) more than cross-host ordering | |

### 2.6 Infrastructure and network level

| Factor | Question | Strategies | Example |
|---|---|---|---|
| **Failure domain** | Does monitoring depend on what it monitors? | Separate infrastructure, region or provider for the alerting path; an external probe | Roblox's telemetry depended on Consul (§4.1) |
| **Dynamic targets** | Containers, autoscaling, pods? | Service discovery; alert on expected count, not `up == 0`; watch churn-driven cardinality | Snip's DNS-discovered replicas vanish when killed |
| **Overhead** | CPU and memory of instrumentation and agents? | Sampling, batching, async export; measure it | Dapper's 16.3% at 100% sampling [5]; Cloudflare's error enrichment (§4.4) |
| **Egress cost** | Telemetry crossing zones/regions or to a SaaS? | Collect and aggregate locally; compress; filter before export | |

### 2.7 Operations level

| Factor | Question | Strategies | Example |
|---|---|---|---|
| **Detection** | How fast must we know? | Burn-rate windows sized to the budget; black-box probes for total outages | |
| **Actionability** | Does every page have a runbook and an owner? | Alert reviews; delete or downgrade unactionable alerts | |
| **Change correlation** | Can we see deploys and config changes on graphs? | Deploy markers, version as a label/field, feature-flag state in events | Most incidents follow a change (Topic 03 §4.6) |
| **Incident tooling** | Do the tools work during the outage? | Status page and chat off the main infrastructure; break-glass access | Meta 2021: internal tools depended on the broken network (Topic 03 §4.3) |

### 2.8 Team and cost

| Factor | Question | Strategies | Example |
|---|---|---|---|
| **Team size** | Who runs the observability stack? | Small team: SaaS or managed; large: self-host core, OTel everywhere | |
| **Skills** | Can people write PromQL / query events? | Shared dashboards and runbooks; training; "observability office hours" | |
| **Budget** | What share of infra spend? | Cardinality and sampling policies; cost per service shown to its owners | Coinbase / Datadog [23] |
| **Lock-in** | Can we switch backends? | Instrument with OpenTelemetry, export via a Collector | |

### 2.9 Symptom → cause → first fix

| Symptom (of the observability itself) | Likely cause | First fix |
|---|---|---|
| Customers report outages before alerts fire | Alerts on causes, not symptoms; SLI measured in the app only | Burn-rate alerts on an SLI measured at the LB or by probes |
| On-call is paged constantly, mostly for nothing | Threshold alerts on causes; no windows; duplicate alerts | Delete unactionable pages; burn-rate alerts; grouping and inhibition |
| Alert keeps firing long after the fix | Long window without a short window | Add the short window (≈1/12) |
| Metrics bill or Prometheus memory jumps | A high-cardinality label (ids, raw paths), or pod churn | Find the top metrics by series count; drop or template the label |
| Traces are broken into pieces | Context not propagated across a thread pool, queue or proxy | Propagate `traceparent`; copy context into executors; message headers |
| The slow request you need isn't in the tracing tool | Head sampling dropped it | Tail sampling for errors and slow traces; exemplars |
| p99 graph looks wrong when aggregated | Averaging per-host percentiles, or summaries | Histograms, merged before the quantile |
| A dead instance shows no alert | Target vanished from discovery, so `up == 0` never fires | Alert on expected count / `absent()` |
| Logs missing during the incident | Logging pipeline overloaded or depended on the broken system | Bounded async logging that drops; separate pipeline; local buffering |
| A job silently stopped weeks ago | Nobody alerts on missing success | Heartbeat metrics and dead man's switches |
| Monitoring went down with the outage | Shared failure domain | Monitor from outside; separate infrastructure for alerting |

### 2.10 Worked example: Snip

| Factor | Snip | So we choose |
|---|---|---|
| Business | Redirects are the product; creates matter less | SLOs: redirect availability 99.9%, redirect latency 99% < 100 ms, create availability 99.9% |
| Hops | nginx → API (3 replicas × 2 processes) → DB thread pool → Postgres | Request id from nginx; OTel traces in the API; context copied into the DB pool |
| Unseen failures | nginx can fail or retry without the API knowing | `probe.py` (black-box) and nginx JSON logs alongside app metrics |
| Dependencies | One: Postgres, behind a breaker | DB latency by `op` and `outcome`; breaker state per process; stale redirects served |
| Traffic | Read-heavy, spiky | Metrics on 100%; traces at 100% in the lab, `TRACE_SAMPLE_RATIO` to sample |
| Cardinality | Millions of short codes | Route template `/{code}` as the label; the code only in logs and spans |
| Processes | 2 uvicorn workers per container | Prometheus multiprocess mode, so a scrape sums both workers |
| Discovery | `docker compose --scale` | DNS service discovery; alert on expected replica count |
| Team | One learner | Self-hosted Prometheus + Jaeger in compose; everything readable in one repo |

---

## 3. Real products

### 3.1 Google: Dapper, Monarch and the SRE practice

**Dapper (2010)** introduced the trace/span model and showed that tracing can be always-on at Google's scale if it is (a) built into the few shared libraries every service uses, so application developers don't have to instrument anything, and (b) sampled. The paper reports latency overhead of 16.3% at 100% sampling, falling into measurement noise at 1/1024, and more than 1 TB of sampled traces per day [5]. Zipkin (Twitter), Jaeger (Uber) and OpenTelemetry descend from it.

**Monarch (VLDB 2020)** is Google's planet-scale, in-memory time-series database behind most internal monitoring and Google Cloud Monitoring. The paper describes ingesting **terabytes of time-series data per second into memory** and serving **millions of queries per second**, with a **regionalised** architecture: regional zones collect and store data close to where it is produced, and global planes integrate them into one system, so a problem in one region doesn't take down monitoring for every region [6]. It prioritises availability of monitoring and alerting over perfect consistency, a deliberate choice for a system that must work *during* outages.

**The SRE practice** turned this into an operating model: SLOs per service, error budgets agreed with product, paging on symptoms and burn rates, blameless postmortems [1][2][3].

**Why it matters:** the two big ideas, sampled tracing built into shared libraries and monitoring that is regional and independent of what it watches, are now industry defaults.

Sources: [Dapper](https://research.google/pubs/dapper-a-large-scale-distributed-systems-tracing-infrastructure/) [5]; [Monarch](https://research.google/pubs/pub50652/) [6]; [SRE book ch. 6](https://sre.google/sre-book/monitoring-distributed-systems/) [1].

### 3.2 Uber: M3 and Jaeger

Uber's first metrics stack was Graphite with Whisper files on a sharded Carbon cluster: expanding it meant manual resharding, and with no replication a single disk failure permanently lost that node's metrics. A later Cassandra-based store needed heavy operational attention and its compaction consumed a lot of CPU, memory and disk I/O. Uber built **M3**, open-sourced in 2018. At the time it stored **over 6.6 billion time series**, aggregated **500 million metrics per second** and persisted **20 million** resulting metrics per second globally. The key design choice is **downsampling and rollups at ingestion**, so the expensive raw volume is never written in full [16]. Uber also built **Jaeger**, now a CNCF graduated project and the tracing backend Snip uses.

**Why it matters:** at scale, the metrics system is a distributed database with its own scaling and cost problems, and aggregation *before* storage is the main lever.

Source: [Uber Engineering, "M3: Uber's Open Source, Large-scale Metrics Platform for Prometheus"](https://www.uber.com/blog/m3/) [16].

### 3.3 Netflix: Atlas, dimensional metrics in memory

By May 2011 Netflix was tracking about **2 million distinct time series** on its previous system, Epic, which was "regularly failing to keep up with the volume of data," and the cloud migration (red/black deploys, autoscaling, international expansion) was multiplying the number of series. Epic only supported a metric name plus cluster and node; everything else was packed into dotted names that needed regex to query. **Atlas** made **key-value dimensions** the core of the data model and keeps recent data **in memory**, sharded, with mirrors in separate AWS zones, flushing to S3 for longer history [17].

**Why it matters:** the move from hierarchical names (`app.region.host.metric`) to **dimensional labels** is what lets you slice by dimension; it is also what made cardinality the thing to manage.

Source: [Netflix Atlas documentation, "Overview"](https://netflix.github.io/atlas-docs/overview) [17].

### 3.4 Meta: Scuba and the case for wide events

**Scuba** (VLDB 2013) is Facebook's in-memory database for real-time analysis of events. The paper describes **hundreds of servers** with 144 GB of RAM each holding about **70 TB** of compressed data across more than 1,000 tables, ingesting **millions of rows per second**, answering almost **a million queries a day**, typically in **under a second**, with data queryable **within a minute**. Rows can carry a **sample rate** (often 1 in 100 up to 1 in 1,000,000) that queries compensate for. It is used for performance monitoring, ad-hoc analysis, code regression analysis, bug report monitoring and site reliability [18].

**Why it matters:** Scuba is the origin of the "wide events, sliced arbitrarily, fast" approach to observability. Honeycomb, founded by people who had used Scuba, built a product on the same idea, which is the lineage of Majors et al.'s *Observability Engineering* [7].

Source: [Abraham et al., "Scuba: Diving into Data at Facebook," VLDB 2013](https://doi.org/10.14778/2536222.2536231) [18].

### 3.5 Stripe: canonical log lines

Stripe emits one **canonical log line** at the end of every API request: a single structured line with the key facts about it (who, which endpoint, status, duration, rate limiting, database time, and more), alongside normal logs. Most operational questions become a query over one line type; the same lines feed aggregate dashboards [24].

**Why it matters:** you don't need a dedicated observability product to start doing wide events. One well-designed log line per request, with consistent field names and ids, gets you most of the way. Snip's `snip.access` line is this pattern.

Source: [Stripe, "Fast and flexible observability with canonical log lines"](https://stripe.com/blog/canonical-log-lines) [24].

### 3.6 The cost side: Coinbase and Datadog

As covered in §1.10, a $65M bill for one year of a SaaS observability product (reported by The Pragmatic Engineer as Coinbase's, 2021) led to a planned move to in-house Grafana, Prometheus and ClickHouse, double-written for months, until a renegotiated contract kept them on the vendor [23]. The interview takeaway isn't "vendors are bad"; it is that **telemetry volume is a design decision with a price**, and that vendor-neutral instrumentation (OpenTelemetry) is what makes a migration, or a credible threat of one, possible.

Source: [The Pragmatic Engineer, "Datadog's $65M/year customer mystery solved"](https://blog.pragmaticengineer.com/datadog-65m-year-customer-mystery/) [23].

---

## 4. Production incidents

### 4.1 Roblox, October 28–31, 2021: 73 hours, and the telemetry depended on the broken system

**Context:** Roblox ran its own infrastructure: over **18,000 servers and 170,000 containers**, with HashiCorp **Consul** for service discovery, health checks and key-value storage. Most services depended on Consul.

**What broke:** the whole platform was down for **73 hours**. Consul's performance degraded until its leaders couldn't keep up, which took down everything that depended on it.

**Root cause:** two Consul problems combined. A relatively new **streaming** feature, enabled under very high read and write load, caused excessive contention. And the specific load pattern triggered a pathological performance issue in **BoltDB**, the embedded store underneath Consul, where its freelist handling made 16 kB writes become much larger [19].

**Why it took so long:** in Roblox's words, "critical monitoring systems that would have provided better visibility into the cause of the outage relied on affected systems, such as Consul. This combination severely hampered the triage process." They "lacked the telemetry data that would have made it easier for us to figure out what was wrong." The team spent many hours on plausible hypotheses (hardware, load) that turned out not to be the cause. The BoltDB root cause was only understood fully after service was restored, with HashiCorp's engineers [19].

**Fix:** disabling streaming, rebuilding the Consul cluster, and a controlled cold start of the platform. Long-term: "Our telemetry systems no longer depend on the systems that they are configured to monitor"; better visibility into Consul and BoltDB performance; and more targeted alerts on the signs of the issue [19].

**Lessons:**
- **Monitoring must not share a failure domain with what it monitors.** If your telemetry needs service discovery to work, it fails exactly when service discovery fails.
- **Observability shortens the time from "it's broken" to "we know why".** The 73 hours were mostly diagnosis without data.
- **Instrument your infrastructure dependencies** (the coordination service, its storage engine), not just your applications.

Source: [Roblox, "Roblox Return to Service 10/28–10/31 2021"](https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021) [19].

### 4.2 GitLab.com, January 31, 2017: five backup methods, none working, nobody alerted

**Context:** GitLab.com ran on a primary PostgreSQL database with a replica.

**What broke:** while fighting replication lag caused by a spam-driven load spike, an engineer ran a directory removal on what they believed was the secondary. It was the primary. About **300 GB** of production data was deleted before it was stopped. GitLab.com was **down for about 18 hours**, and roughly **six hours of data** were lost for good: an estimated **5,000 projects, 5,000 comments and 700 new user accounts** [20].

**Root cause, from an observability point of view:** recovery should have been routine, but the backups didn't work, and **nothing told anyone**. The `pg_dump` backups ran with version 9.2 against a 9.6 database and failed. The cron job's failure emails were sent, but "DMARC was not enabled for the cronjob emails, resulting in them being rejected by the receiver. This means we were never aware of the backups failing, until it was too late." Recovery came from a staging snapshot taken about six hours earlier, by luck [20].

**Fix:** among the follow-ups, **Prometheus monitoring for backups**, a dashboard for the backup procedure, and assigning ownership: "Because there was no ownership, as a result nobody was responsible for testing this procedure" [20].

**Lessons:**
- **Alert on the absence of success**, not only on errors. "Last successful backup was more than 25 hours ago" would have fired weeks earlier. Error emails are a terrible alerting channel: they can be filtered, bounced or ignored, and silence looks like health.
- **Durability is an SLI you can only measure by restoring.** A backup is a hypothesis until a restore is tested.
- **Every alert and every safety net needs an owner.**

Source: [GitLab, "Postmortem of database outage of January 31"](https://about.gitlab.com/blog/postmortem-of-database-outage-of-january-31/) [20].

### 4.3 Datadog, March 8, 2023: when the monitoring provider is the outage

**Context:** Datadog, a monitoring SaaS, runs regions on multiple cloud providers, on Kubernetes with the **Cilium** network plugin.

**What broke:** starting at **06:03 UTC**, the US1, EU1, US3, US4 and US5 regions were affected across all services. Customers "could not access the platform or various Datadog services via the browser or APIs and monitors were unavailable and not alerting." Services were restored by **08:58 UTC the next day**, and historical data was backfilled by March 10 [21].

**Root cause:** an automatically applied **security update to systemd** restarted `systemd-networkd` on a large number of VMs at about the same time. On restart, `systemd-networkd` **deleted the routes managed by the container network plugin**, so containers lost network connectivity. It "affected tens of thousands of nodes in our fleet between 06:00 and 07:00." Because the update came through a legacy automatic security-update channel, it reached many regions and cloud providers at about the same time, bypassing their regional isolation [21].

**Fix:** disabled the legacy automatic update channel in every affected region, configured `systemd-networkd` to leave the routing table alone on restart, and committed to proving the platform can keep working in degraded conditions like these [21].

**Lessons:**
- **For the customer: your monitoring is a dependency like any other.** If it shares a provider (or vendor) with nothing else you run, good; but have a second, independent path for the alerts that matter most (an external probe, a dead man's switch) so "no alerts" doesn't silently mean "monitoring is down."
- **Region isolation can be defeated by anything that changes every region at once:** OS updates, base images, config pushes, certificates. The same lesson as staged rollouts in Topic 03.
- **Telemetry pipelines need graceful degradation too:** being able to serve live data and alerts while history is still being backfilled is the difference between "degraded" and "down".

Source: [Datadog, "2023-03-08 Incident: Infrastructure Connectivity Issue Affecting Multiple Regions"](https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/) [21].

### 4.4 Cloudflare, November 18, 2025: a bad file, a misleading status page, and observability using the CPU

**Context:** Cloudflare's proxy runs a Bot Management module that loads a "feature file" generated every few minutes from a ClickHouse query and pushed across the network.

**What broke:** from **11:20 UTC**, Cloudflare's network failed to deliver core traffic, returning 5xx errors for a large share of the internet; main impact was resolved at 14:30 and all services by **17:06 UTC** [22].

**Root cause:** a change to database **permissions** in ClickHouse made the query return duplicate rows, so the feature file **doubled in size**, past a hard limit of **200 features** (normal use was about 60). The new proxy's Rust code hit that limit and **panicked** (`called Result::unwrap() on an Err value`) [22].

**What made diagnosis hard (the observability part):**
- **The failure flickered.** The file was regenerated every five minutes, and only some ClickHouse nodes had the permission change, so "every five minutes there was a chance of either a good or a bad set of configuration files being generated." The system recovered and failed repeatedly, which looked like an attack, not a bad deploy.
- **A coincidence pointed the wrong way.** Cloudflare's **status page**, hosted entirely off Cloudflare's infrastructure, went down at the same time by coincidence. That led some of the team to believe an attacker was targeting both, and the team initially suspected a hyper-scale DDoS.
- **Observability added load.** During the incident, latency rose because "large amounts of CPU [were] being consumed by our debugging and observability systems, which automatically enhance uncaught errors with additional debugging information" [22].

**Fix:** stop the generation and propagation of the bad file, push a known-good one, restart the proxy. Follow-ups include treating internally generated configuration files with the same validation as user input, more global **kill switches**, and "eliminating the ability for core dumps or other error reports to overwhelm system resources" [22].

**Lessons:**
- **Correlation is not causation, especially under stress.** Two failures at once invite a single story. Verify a hypothesis (step 4 of the analysis loop) before acting on it.
- **Your telemetry has a cost per error, and errors come in storms.** Error capture, stack-trace enrichment and logging must be bounded and degrade, or they amplify the incident.
- **Flapping is a diagnostic clue.** A failure that comes and goes on a fixed period points at something periodic: a generated file, a cron job, a TTL.

Source: [Cloudflare, "Cloudflare outage on November 18, 2025"](https://blog.cloudflare.com/18-november-2025-outage/) [22].

### 4.5 Patterns across these incidents

| Pattern | Roblox 2021 | GitLab 2017 | Datadog 2023 | Cloudflare 2025 |
|---|---|---|---|---|
| **Monitoring shared a failure domain** | Telemetry depended on Consul | | Customers' monitoring *was* the outage | |
| **Silent failure, no alert** | | Backups failed for a long time; emails bounced | Monitors "unavailable and not alerting" | |
| **Hard to diagnose, not hard to fix** | Most of 73 hours was diagnosis | | | Hours spent on a DDoS hypothesis |
| **Telemetry made things worse** | | | | Error enrichment consumed CPU |
| **Something changed everywhere at once** | Streaming enabled under load | | OS update across regions | Permission change + file pushed fleet-wide |

The recurring lesson: **observability is part of the system's availability, not an accessory to it.** If you can't see, you can't fix; if your eyes depend on the patient, you go blind when it gets sick; and if your eyes are expensive, they can make the patient sicker.

---

## 5. Interview angle

### 5.1 Common questions and how to answer

**Q1. "How would you monitor this system?"** (Asked at the end of almost every design.)
1. **Start from users:** name the 2–3 critical journeys and an SLO for each (availability + latency at a percentile), measured at the load balancer or by probes.
2. **RED** for every service, **USE** for every resource and pool, **dependency** latency/errors from the caller's side, **saturation** signals (queue depth, pool wait).
3. **Alerting:** page on SLO burn rate (multi-window), ticket on causes; runbooks; a dead man's switch; monitoring outside the failure domain.
4. **Debugging:** structured logs with request and trace ids; distributed tracing with propagation across queues and pools; tail sampling for errors.
5. **Cost:** low-cardinality metric labels; sampling; retention tiers.

**Q2. "What's the difference between monitoring and observability?"**
Monitoring: predefined questions (known unknowns), dashboards and alerts. Observability: being able to ask new questions of rich telemetry without shipping code (unknown unknowns). Monitoring tells you *that*, observability tells you *why*. You need both. Mention cardinality: observability needs high-cardinality data, which metrics can't afford.

**Q3. "Metrics, logs or traces: when do you use which?"**
Metrics for alerting and trends (cheap, aggregated, low cardinality). Logs for the full detail of a single event (expensive per byte; structured; sampled). Traces for where time goes across services (sampled; needs propagation). Link them with shared ids. A metric tells you the error rate jumped; a log tells you which requests; a trace tells you which hop.

**Q4. "How would you set up alerting so on-call isn't woken up for nothing?"**
Symptoms not causes; SLO-based multi-window, multi-burn-rate alerts (14.4x over 1 h with a 5 m confirmation; 6x over 6 h with 30 m); everything else is a ticket; grouping and inhibition; every page actionable with a runbook; review pages weekly and delete noise. Give the precision/recall/detection/reset framing.

**Q5. "Why can't you put user_id in a Prometheus label?"**
Each unique label combination is a separate time series held in memory and billed; series multiply across labels. A million users turns a few thousand series into billions. Put user id in logs, trace attributes or wide events; use bounded labels in metrics (route template, status class).

**Q6. "How does distributed tracing work? What's hard about it?"**
Trace id + span id + parent id, propagated in headers (W3C `traceparent`); each service reports spans; a backend assembles the tree. Hard parts: propagating context across every boundary (queues, thread pools, third-party proxies); overhead and volume, hence sampling; head sampling loses rare errors, tail sampling costs memory; clock skew between hosts.

**Q7. "Your p99 latency alert fired. Walk me through debugging it."**
Confirm the symptom (which route, since when, all users or some); check what changed (deploy markers); slice by host/AZ/version/tenant; check dependencies' latency from the caller and saturation (pools, queues); pull traces from the slow bucket (exemplars), find the span that grew; mitigate (roll back, shed, fail over) before root-causing. Mention you can't average per-host p99s.

**Q8. "How do you know your monitoring is working?"**
Dead man's switch; synthetic probes from outside; alert on missing success (backups, jobs); game days that verify alerts fire; monitoring on separate infrastructure. Cite GitLab, Roblox.

**Q9. "Design the metrics system itself (e.g. Prometheus/Datadog at scale)."**
Ingestion (push via agents or pull via scrapers), sharding by series hash, in-memory head + compressed blocks (Gorilla-style delta-of-delta timestamps and XOR floats), replication, downsampling/rollups at ingestion (M3), query fan-out and merge, cardinality limits per tenant, regional isolation (Monarch), and the monitoring system's own monitoring.

### 5.2 Mistakes that cost points
- Saying "we'll add monitoring" with no SLIs, no SLOs and no alerting strategy.
- **Paging on causes** (CPU > 80%) instead of user-facing symptoms.
- Measuring the SLI only inside the app, missing failures at the load balancer, DNS or client.
- Putting **unbounded values in metric labels**, or not knowing why that's a problem.
- Averaging percentiles, or using summaries across instances.
- Proposing tracing without mentioning **propagation** or **sampling**.
- Forgetting that the monitoring system can fail, and can share a failure domain with the system.
- Treating logs as free: no sampling, no retention policy, no PII handling.
- Forgetting **deploy markers** and change correlation: most incidents start with a change.

### 5.3 Follow-ups an interviewer will push with
- "Your monitoring vendor is down. How do you know if your service is?" (Independent black-box probe; dead man's switch; status from another provider.)
- "You have 1% trace sampling and a customer reports one failed request. Can you find it?" (Probably not in traces; logs with request id; tail sampling to keep all errors; let customers send a request id.)
- "The error-rate alert fires every night at 2 AM for 3 minutes." (Batch job or backup; fix the cause or exclude it from the SLI only if users aren't affected; burn-rate windows.)
- "Metrics costs doubled last month. What do you look at?" (Top metrics by series count; new labels; pod churn; debug metrics left on; per-team cost attribution.)
- "How do you measure availability for a service with 10 requests a day?" (Synthetic traffic; longer windows; count-based alerts; time-based SLI.)
- "How do you trace through a Kafka topic?" (Context in message headers; consumer span linked to the producer span; batch consumers use span links.)
- "Should the health check call the database?" (Liveness: no. Readiness: maybe, carefully. [Topic 03 §1.6](../03-availability/README.md#16-health-checks-liveness-vs-readiness).)

---

## 6. Build piece: Snip stage 09

### 6.1 What this stage adds

```mermaid
flowchart LR
    C[Client / probe.py] --> N[nginx<br/>JSON access log<br/>X-Request-ID]
    N --> A1[api-1]
    N --> A2[api-2]
    N --> A3[api-3]
    A1 & A2 & A3 --> DB[(Postgres)]
    P[Prometheus<br/>slo-rules.yml] -->|scrape /metrics<br/>every 5 s, DNS discovery| A1 & A2 & A3
    A1 & A2 & A3 -->|OTLP spans| J[Jaeger]
    S[slo.py] -->|PromQL| P
```

1. **Metrics** (`app/snip/observability.py`, `GET /metrics`):
   - `snip_http_requests_total{method, route, status}` and `snip_http_request_duration_seconds{method, route}`: **RED per route template** (`/{code}`, never the code). Buckets include 0.1 s, the latency SLO threshold.
   - `snip_http_requests_in_flight`: saturation.
   - `snip_db_call_duration_seconds{op, outcome}`: each database call as the **caller** sees it, including pool and queue waits, by outcome (`ok`, `timeout`, `unavailable`, `conflict`).
   - `snip_circuit_breaker_open{dependency, pid}`: one series per worker process, because each process has its own breaker (Topic 03).
   - `snip_redirects_stale_total`: how often degraded mode is saving a redirect.
   - **Multiprocess mode:** each container runs 2 uvicorn worker processes with separate counters. `PROMETHEUS_MULTIPROC_DIR` makes them write to shared files that a scrape adds up; without it, each scrape would see one random process's numbers.
2. **Logs:** every line is JSON; one **wide line per request** (`logger: snip.access`) with route, path, status, duration and any annotations (`db_error`, `degraded`), plus `request_id` and `trace_id`. nginx writes its own JSON line with `request_time`, `upstream_addr`, `upstream_status` and the same `request_id`.
3. **Traces:** OpenTelemetry for FastAPI and SQLAlchemy, exported over OTLP to **Jaeger**; a manual `db <op>` span around each call on the DB thread pool with the outcome and an error status on timeout. The trace context is **copied into the pool's threads** (`contextvars.copy_context()`), which is what keeps SQL spans in the request's trace. Responses carry `X-Request-ID` and `X-Trace-ID`.
4. **SLOs as code** (`app/slo-rules.yml`): recording rules for the error ratio per route over 5m/30m/1h/6h and the share of slow redirects; **multi-window, multi-burn-rate** paging alerts from the Workbook; ticket alerts for missing replicas and open breakers; a `Watchdog` dead man's switch.
5. **`slo.py`:** a terminal report from Prometheus (SLI, burn rate, p50/p99, stale rate, DB outcomes, breakers, replicas, firing alerts), and `slo.py cardinality`.
6. **A real bug, fixed.** The first run of the new logs showed `circuit postgres: closed -> open` right after a few `409 alias already taken` responses. `DB_UNAVAILABLE` was `DBAPIError`, which is also the parent class of `IntegrityError`, so three taken aliases in a row **opened the circuit breaker**, and the next creates on that process got `503`. It is now `(OperationalError, InterfaceError, PoolTimeoutError, DBCallTimeout)`, with a regression test. Nobody had noticed in Topic 11 because nothing showed breaker transitions next to the requests that caused them.

### 6.2 How to run it

```bash
cd app
docker compose up --build --scale api=3
# Prometheus: http://localhost:9090  (Alerts tab, Graph, Status > Targets)
# Jaeger:     http://localhost:16686 (service "snip")

curl -si localhost:8080/<code> | grep -i '^x-'     # x-request-id, x-trace-id, x-served-by
curl -s localhost:9090/api/v1/targets | head -c 400 # three api targets, discovered via DNS
docker compose logs -f api | grep snip.access       # one JSON line per request
docker compose logs -f lb                           # nginx's view of the same requests

python3 loadtest.py --requests 6000 --concurrency 30
python3 slo.py --window 1m                          # or --watch 5 during an experiment
python3 slo.py cardinality

# Tests (includes the new tests/test_observability.py)
pip install -r requirements.txt pytest httpx
python -m pytest -q tests
```

### 6.3 Results

Measured on a 4-vCPU cloud VM with 3 API replicas (2 workers each), 4 probe workers at about 150 requests/s (90% redirects, 10% creates). Your numbers will differ; the shapes shouldn't.

**Experiment A: baseline under load.** `loadtest.py --requests 6000 --concurrency 30` ran at about 670 req/s with 0 errors. The 2-minute report:

```
route         req/s      good    burn   p50 ms   p99 ms
/links          0.3 100.000%     0.0      2.8     19.9
/{code}        36.8 100.000%     0.0     27.1    232.5
redirects under 100 ms:  91.619%  (SLO 99%, burn 8.4)
```

Zero errors, and yet the latency SLO is burning at 8.4x: pushing a small VM to its limit made 8% of redirects slower than 100 ms (p99 232 ms, against 10 ms at the probe's steady load). Availability and latency are separate SLOs for a reason.

**Experiment B: kill a replica (`docker kill`).** The probe saw **100% for both GETs and POSTs**. Prometheus's SLI also said 100%. The nginx log shows what actually happened:

```json
{"method":"GET","uri":"/wYJ7LYC","status":302,
 "upstream_addr":"172.18.0.6:8000, 172.18.0.5:8000","upstream_status":"502, 302"}
```

The dead replica returned a 502 to nginx, nginx retried on another replica, and the client got a 302. **None of this is visible in the API's own metrics**: the failed attempt never reached a live API process. And `up{job="snip"} == 0` **never fired**: the killed container dropped out of Docker's DNS, Prometheus stopped scraping it, and its `up` series disappeared. `SnipReplicasMissing`, which counts healthy targets against the expected 3, fired after its 30-second `for:`.

**Experiment C: stop the database for 30 s.** Probe summary for the run:

| | Redirects (GET) | Creates (POST) |
|---|---|---|
| Probe (black-box) | **100.000%** (10,807; 5,197 served stale) | 52.2% |
| `slo.py`, 1-minute window during the outage | 100.000%, 72.6 stale/s | 33.4%, **burn rate 666** |

`SnipErrorBudgetFastBurn{route="/links"}` fired. Degraded mode kept the redirect SLO intact, so **no redirect alert fired**: the alerting agrees with the user's experience, which is the point of choosing "stale 302 = good" in the SLI. `SnipCircuitBreakerOpen` (a cause) fired as a ticket. The alert-timing run (§6.4) has the detection and reset times.

**Experiment D: freeze the database (`docker compose pause db`).** The logs show each process's breaker opening, with the trace id of the request that tipped it. That trace in Jaeger:

```
GET /{code}            +0.0 ms   504.5 ms   snip.db_error=DBCallTimeout, snip.degraded=true
└─ db lookup_link      +1.8 ms   501.3 ms   error: client-side deadline, outcome=timeout
   └─ connect          +2.1 ms  2007.8 ms   error: OperationalError (connection timeout expired)
```

The request gave up at 500 ms (Topic 03's client-side deadline) and served a stale redirect. Its child `connect` span **kept running for 2 seconds after its parent finished**: the thread was still stuck on the socket until the 2-second connect timeout. Timeouts stop the waiting, not the work. This is why Topic 03 bounded the DB thread pool (a bulkhead), and it is very hard to see without a trace.

**Experiment E: the cardinality bomb.** `METRICS_LABEL_BY_RAW_PATH=1` labels requests by path instead of route template. One load test over 2,000 links:

| | Route template (default) | Raw path |
|---|---|---|
| Distinct `route` values | 2 | 2,001 |
| Prometheus head series | ~1,000 | **80,124** |
| Samples per scrape, per replica | 58 | **~26,000** |
| Scrape duration | 4–5 ms | **~530 ms** |
| `/metrics` response size | 5.6 KB | **2.2 MB** |

That's 2,000 links. Snip's design target is billions. The histogram is the worst offender (`_bucket` × 11 buckets per path), which is why high-cardinality data belongs in the log line, where the path already is.

### 6.4 Alert detection and reset time

A clean run: `probe.py` steady, the database stopped at 01:45:40 UTC for 30 seconds, `slo.py` sampled every 5 seconds.

| Event | Time (UTC) | After the cause |
|---|---|---|
| Database stopped | 01:45:40 | |
| `SnipErrorBudgetFastBurn{route="/links"}` fires | 01:45:58 | **18 s** (5 s scrape + 5 s rule evaluation + two samples for `rate`) |
| `SnipCircuitBreakerOpen` fires (cause, ticket) | 01:46:03 | 23 s (it has `for: 15s`) |
| Database started; last `503` seen | 01:46:10 / ~01:46:28 | breakers close one by one |
| Fast-burn alert resolves | ~01:51:15 | **~4 min 45 s after the last error**: the 5-minute short window emptying |
| Slow-burn alert resolves | ~02:16 | ~30 min: its 30-minute short window |

What it shows:
- **Detection is fast** because both windows saw a 100% error rate on creates for a while.
- **Reset time equals the short window.** Without the short window, the fast-burn alert would have kept firing for an hour after the database came back, and the slow-burn one for six. That's why the Workbook adds it [2].
- **Caveat: the lab exaggerates.** Prometheus had only about 20 minutes of data, so `rate(...[1h])` covered 20 minutes, not an hour, and the 1-hour error ratio was 3x what it would be in steady production. With a full hour of history, a 30-second outage of creates is under 1% of the hour and **would not page** (§1.8). Run the experiment after Snip has been up for an hour and compare.

### 6.5 What to observe

1. **Compare the three views of one request.** Make a request, take its `x-request-id`, and find it in the nginx log, the API log and (via `x-trace-id`) in Jaeger. Which one shows the time spent in nginx?
2. **Watch a cause without a symptom.** Kill one replica during `probe.py`. Which alerts fire? Which should page? (Only symptom alerts should, and here users saw nothing.)
3. **Break context propagation on purpose.** In `run_db`, replace `db_executor.submit(ctx.run, guarded)` with `db_executor.submit(guarded)`. Restart and look at a trace in Jaeger: the SQL spans are now separate traces, and DB-thread log lines lose their `request_id`. Put it back.
4. **Sample.** `TRACE_SAMPLE_RATIO=0.01 docker compose up -d --scale api=3`, freeze the DB for 5 seconds during `probe.py`, then try to find a trace of a timed-out request in Jaeger. How many are there? What would tail sampling keep?
5. **See why percentiles don't average.** In Prometheus, compare `histogram_quantile(0.99, sum by (le) (rate(snip_http_request_duration_seconds_bucket{route="/{code}"}[1m])))` with `avg(histogram_quantile(0.99, sum by (instance, le) (rate(snip_http_request_duration_seconds_bucket{route="/{code}"}[1m]))))` during a load test with one slow replica (`docker compose pause` one api container for a few seconds).
6. **Find the absent-series gotcha.** Query `snip:request_errors:ratio_rate5m` before any 5xx has ever happened. It returns nothing, not 0. What does that do to an alert written as `ratio < 0.001`? (`slo.py` treats a missing error series as zero for this reason.)

### 6.6 Exercises

1. **Measure the SLI where the user is.** nginx's open-source build has no Prometheus metrics. Add an nginx log-based SLI (e.g. parse the JSON log with a small exporter, or switch to an OpenTelemetry-enabled nginx build) and compare it to the API's SLI during Experiment B.
2. **Tail sampling.** Put an OpenTelemetry Collector between Snip and Jaeger with a `tail_sampling` processor: keep 100% of traces with errors or longer than 250 ms, 1% of the rest. What's the memory cost per second of traffic?
3. **Exemplars.** Prometheus's multiprocess mode doesn't support exemplars. Export metrics through OpenTelemetry instead and attach trace ids to histogram buckets. Click from a p99 spike to a trace.
4. **Backup heartbeat.** Add a `pg_dump` cron job that pushes `snip_backup_last_success_timestamp_seconds` and an alert when it's older than 25 hours (§4.2).
5. **Per-tenant visibility.** Snip adds API keys. Where does the tenant id go: metric label, log field, span attribute? What changes if there are 20 tenants, or 2 million?
6. **Error budget policy.** Write the one-page policy for Snip: what happens when the redirect budget is 50% spent, and when it's exhausted? Who signs it?

**What comes next for Snip:** read replicas whose lag becomes a freshness SLI (05), cache hit ratio and stampede metrics (06), per-shard RED to find hot shards (07), and consumer lag plus trace context in message headers for click events (08).

---

## 7. Sources and further reading

**Books and guides**

- **[1]** Rob Ewaschuk, in Beyer, Jones, Petoff, Murphy (eds.), *Site Reliability Engineering*, O'Reilly, 2016. Ch. 6, "Monitoring Distributed Systems." https://sre.google/sre-book/monitoring-distributed-systems/
- **[2]** Beyer et al. (eds.), *The Site Reliability Workbook*, O'Reilly, 2018. "Alerting on SLOs." https://sre.google/workbook/alerting-on-slos/
- **[3]** *The Site Reliability Workbook*, "Implementing SLOs" and "Example Error Budget Policy." https://sre.google/workbook/implementing-slos/ and https://sre.google/workbook/error-budget-policy/
- **[4]** *Site Reliability Engineering*, ch. 4, "Service Level Objectives." https://sre.google/sre-book/service-level-objectives/
- **[7]** Charity Majors, Liz Fong-Jones, George Miranda, *Observability Engineering*, O'Reilly, 2022.
- **[8]** Cindy Sridharan, *Distributed Systems Observability*, O'Reilly, 2018.
- **[10]** Brendan Gregg, "The USE Method." https://www.brendangregg.com/usemethod.html
- **[11]** Tom Wilkie, Grafana Labs, "The RED Method: How to instrument your services" (2018). https://grafana.com/blog/2018/08/02/the-red-method-how-to-instrument-your-services/

**Papers**

- **[5]** Benjamin H. Sigelman, Luiz André Barroso, Mike Burrows, Pat Stephenson, Manoj Plakal, Donald Beaver, Saul Jaspan, Chandan Shanbhag, "Dapper, a Large-Scale Distributed Systems Tracing Infrastructure," Google Technical Report, 2010. https://research.google/pubs/dapper-a-large-scale-distributed-systems-tracing-infrastructure/
- **[6]** Colin Adams et al., "Monarch: Google's Planet-Scale In-Memory Time Series Database," VLDB 2020. https://research.google/pubs/pub50652/
- **[18]** Lior Abraham et al., "Scuba: Diving into Data at Facebook," VLDB 2013. https://doi.org/10.14778/2536222.2536231

**Standards and documentation**

- **[12]** Prometheus documentation, "Histograms and summaries," "Metric and label naming," "Instrumentation." https://prometheus.io/docs/practices/histograms/ , https://prometheus.io/docs/practices/naming/ , https://prometheus.io/docs/practices/instrumentation/
- **[13]** Prometheus Python client, "Multiprocess mode." https://prometheus.github.io/client_python/multiprocess/
- **[14]** W3C, "Trace Context" (Recommendation). https://www.w3.org/TR/trace-context/
- **[15]** OpenTelemetry, "Specification status summary," "Signals," "Sampling." https://opentelemetry.io/docs/specs/status/ , https://opentelemetry.io/docs/concepts/signals/ , https://opentelemetry.io/docs/concepts/sampling/

**Engineering articles**

- **[16]** Uber Engineering, "M3: Uber's Open Source, Large-scale Metrics Platform for Prometheus" (August 2018). https://www.uber.com/blog/m3/
- **[17]** Netflix, Atlas documentation, "Overview." https://netflix.github.io/atlas-docs/overview
- **[23]** Gergely Orosz, The Pragmatic Engineer, "Datadog's $65M/year customer mystery solved" (2023). https://blog.pragmaticengineer.com/datadog-65m-year-customer-mystery/
- **[24]** Brandur Leach, Stripe, "Fast and flexible observability with canonical log lines" (2019). https://stripe.com/blog/canonical-log-lines

**Incidents**

- **[19]** Roblox, "Roblox Return to Service 10/28–10/31 2021" (January 2022). https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021
- **[20]** GitLab, "Postmortem of database outage of January 31" (February 2017). https://about.gitlab.com/blog/postmortem-of-database-outage-of-january-31/
- **[21]** Datadog, "2023-03-08 Incident: Infrastructure Connectivity Issue Affecting Multiple Regions" (2023). https://www.datadoghq.com/blog/2023-03-08-multiregion-infrastructure-connectivity-issue/
- **[22]** Matthew Prince, Cloudflare, "Cloudflare outage on November 18, 2025." https://blog.cloudflare.com/18-november-2025-outage/
