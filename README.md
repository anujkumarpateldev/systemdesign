# System Design: From Fundamentals to Production

A study repo with two goals:

1. **Interview prep.** Understand each concept deeply enough to defend trade-offs in a senior system design interview.
2. **A real, shareable build.** Every topic adds a working feature to one running application, **Snip**, so the concepts end up in code and not only in notes.

Every topic is grounded in **real products and real production incidents**. Incidents come from public postmortems and engineering blogs, and each one is cited. Nothing is invented.

---

## Roadmap

| # | Topic | Status | What Snip gains |
|---|-------|--------|-----------------|
| 01 | [Fundamentals](topics/01-fundamentals/) | Planned | Back-of-envelope estimates, API contract, data model |
| 02 | [Scalability](topics/02-scalability/) | **Done** | Stateless API, load balancer, N replicas, load test |
| 03 | [Availability](topics/03-availability/) | **Done** | Timeouts, circuit breaker, jittered retries, degraded mode, availability probe |
| 04 | [Performance](topics/04-performance/) | **Done** | Study topic, no new code: latency budget, round-trip audit, diagnosis exercises |
| 05 | [Consistency & CAP](topics/05-consistency-and-cap/) | Planned | Read replicas and read-your-writes |
| 06 | [Caching](topics/06-caching/) | Planned | Redis cache-aside for redirects, stampede protection |
| 07 | [Databases & Sharding](topics/07-databases-and-sharding/) | Planned | Snowflake-style IDs, sharding by short code |
| 08 | [Queues & Streaming](topics/08-queues-and-streaming/) | Planned | Click events through a queue, async analytics |
| 09 | [Observability](topics/09-observability/) | **Done** | Prometheus metrics (RED, saturation, breaker state), JSON logs with request/trace ids, OpenTelemetry tracing to Jaeger, SLO burn-rate alerts, `slo.py` |
| 10 | [Security](topics/10-security/) | Planned | Rate limiting, abuse/malware link checks, auth |
| 11 | [Concurrency & Coordination](topics/11-concurrency-and-coordination/) | **Done** | Idempotency keys on create, race-safe custom aliases, `race.py` experiments (lost updates, check-then-act, fencing tokens) |

The order is deliberate. Scalability, availability and performance are the "-ilities" that every later topic trades off against. Consistency explains why the data-layer topics are hard. Caching, databases and queues are the tools. Observability and security make it production-grade.

Topic 11 (Concurrency & Coordination) was added after the original ten. It covers races and locks, leases and fencing tokens, leader election, consensus (Raft, Paxos, ZooKeeper, etcd), idempotency, and distributed transactions (2PC, sagas, the outbox). It builds on 02 and 03 (more replicas and more retries mean more races) and can be read any time after them; 05, 07 and 08 refer back to it for replicas, ID generation and idempotent consumers.

> Topic 01 (Fundamentals) is a short primer and will be written after Scalability, because the Scalability doc already covers the core vocabulary.

---

## How every topic is structured

Each topic lives in `topics/NN-name/README.md` and follows the same template ([TEMPLATE.md](TEMPLATE.md)):

1. **Concept in depth**: the core idea, the mental models, the key numbers, and the trade-offs.
2. **Factors to consider**: how to diagnose a problem before designing, at every level (application and workload, traffic, data, infrastructure and network, operations and cost, team and business), with the strategies that fit each factor. This is the section to use for answering in real time in an interview.
3. **Real products**: which companies use it, how, and why.
4. **Production incidents**: what broke, the root cause, how it was fixed, and the lesson. Each incident is sourced.
5. **Interview angle**: common questions, a strong answer structure, and the mistakes that cost points.
6. **Build piece**: the feature this topic adds to Snip, with how to run it and what to observe.
7. **Sources**: every claim about a real company links to the primary source.

Diagrams are written in [Mermaid](https://mermaid.js.org/), so they render directly on GitHub and stay editable as text.

---

## The running app: Snip

**Snip** starts as a URL shortener and grows into a link analytics platform. It is a good vehicle because it is:

- **Simple at first.** Two endpoints: create a short link, and redirect.
- **Read-heavy.** Redirects outnumber creates by roughly 100:1, which makes caching, replicas and sharding meaningful.
- **Spiky.** One viral link can create a hot key, the same problem Discord had with hot partitions.
- **Rich in follow-on problems.** Unique ID generation, click analytics (queues and streaming), abuse prevention (rate limiting), and global latency (CDN, multi-region).

```mermaid
flowchart LR
    subgraph Now["Stage 02: Scalability"]
        C[Client] --> LB[nginx load balancer]
        LB --> A1[api-1]
        LB --> A2[api-2]
        LB --> A3[api-3]
        A1 & A2 & A3 --> DB[(Postgres)]
    end
```

```mermaid
flowchart LR
    subgraph Later["Where it is heading"]
        C[Client] --> CDN[CDN / edge]
        CDN --> LB[Load balancer + rate limiter]
        LB --> API[Stateless API x N]
        API --> R[(Redis cache)]
        API --> S1[(Shard 1)]
        API --> S2[(Shard 2)]
        API --> Q[[Click event queue]]
        Q --> W[Analytics workers]
        W --> OLAP[(Analytics store)]
    end
```

Code lives in [`app/`](app/). It is deliberately small: Python + FastAPI, Postgres, nginx, Docker Compose. Each stage is a small, readable diff, so the git history doubles as a tutorial.

---

## Repo layout

```
.
├── README.md                 # this file: roadmap and conventions
├── TEMPLATE.md               # the per-topic template
├── topics/
│   ├── 01-fundamentals/
│   ├── 02-scalability/       # README.md = the full study doc
│   └── ...
├── app/                      # Snip, grows one topic at a time
└── web/                      # the web app, built from the READMEs
```

## The web app

The topics are also published as a learning site, **Field Manual** ([`web/`](web/)): a transit-map route through the topics, lesson progress, notes, diagrams and "ticket check" interview cards. It is built from these same README files, so editing the markdown updates the site. See [web/README.md](web/README.md) to run it locally or deploy it.

## How to use this repo

- **Studying:** read a topic top to bottom, then answer its interview questions out loud without looking.
- **Building:** run the topic's build piece and do the "what to observe" experiments. Breaking things on purpose is the point.
- **Sharing later:** each topic is self-contained, so a single folder can be shared as an article.
