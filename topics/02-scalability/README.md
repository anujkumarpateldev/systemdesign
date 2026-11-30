# 02. Scalability

> **Scalability** is a system's ability to handle more load by adding resources, while keeping performance and cost per request acceptable.

The key words are *by adding resources*. A fast system is not necessarily scalable. A scalable system is one where doubling the hardware gets you close to double the capacity, and where nothing collapses on the way there.

**After this topic you should be able to:**
- Estimate load and capacity with back-of-envelope maths, and explain *why* a system stops scaling (Little's Law, Amdahl, USL).
- Choose between vertical and horizontal scaling, and explain the AKF scale cube (clone, split by function, split by data).
- Explain how to scale the **stateless tier** (load balancers, autoscaling) and the **stateful tier** (replicas, partitioning, sharding, cells).
- Tell five real stories: how Shopify, Notion, Figma, Discord and Instagram scaled, and how Slack and Roblox broke under load.
- Run Snip with 3 replicas behind a load balancer and measure what happens.

---

## Table of contents
1. [Concept in depth](#1-concept-in-depth)
2. [Real products](#2-real-products)
3. [Production incidents](#3-production-incidents)
4. [Interview angle](#4-interview-angle)
5. [Build piece: Snip stage 02](#5-build-piece-snip-stage-02)
6. [Sources](#6-sources)

---

## 1. Concept in depth

### 1.1 Scalability is not performance

| | Performance | Scalability |
|---|---|---|
| Question | How fast is *one* request? | What happens when there are 10x more requests? |
| Metric | Latency (p50, p99) | Throughput vs. resources, and latency *under load* |
| Symptom when bad | Slow even with one user | Fast with one user, slow or failing with many |

A useful one-line test: **if you have a performance problem, the system is slow for a single user. If you have a scalability problem, the system is fast for a single user but slow under heavy load.**

Two kinds of growth to plan for:
- **Load growth:** more requests per second (QPS), more concurrent connections.
- **Data growth:** more rows, larger indexes, longer vacuum and backup times. Notion and Figma (below) were pushed to shard mostly by *data* growth, not request growth.

### 1.2 Mental models and key numbers

#### Little's Law: how much concurrency you need

```
L = λ × W
in-flight requests = arrival rate × time in system
```

If Snip serves **10,000 req/s** at **50 ms** average latency, it has **500 requests in flight** at any moment. If each app worker handles one request at a time, you need at least 500 workers, plus headroom.

The dangerous corollary: **if latency doubles (a slow dependency), the concurrency you need doubles too**, even though traffic did not change. Thread pools and connection pools then exhaust, and the slowdown turns into an outage. This is exactly what happened to Slack in 2021 (see [§3.1](#31-slack-january-4-2021-autoscaling-into-a-saturated-network)).

#### Amdahl's Law: the serial part caps you

```
speedup(N) = 1 / ((1 - p) + p / N)
```

`p` is the fraction of work that can run in parallel. If 5% of each request is serialized (a global lock, a single DB primary, one counter row), **the maximum speedup is 20x, no matter how many servers you add.**

#### Universal Scalability Law (USL): why adding servers can make things *worse*

Neil Gunther's USL adds a second penalty to Amdahl:

```
C(N) = N / (1 + α(N − 1) + βN(N − 1))
```

- **α (contention):** waiting on shared resources (locks, a single primary, a queue).
- **β (coherency):** the cost of nodes keeping each other in sync (cache invalidation, cluster gossip, distributed consensus). It grows with N², so past a peak **throughput goes down** as you add nodes.

```mermaid
xychart-beta
    title "Throughput vs nodes (illustrative)"
    x-axis "Nodes" [1, 2, 4, 8, 16, 32]
    y-axis "Relative throughput" 0 --> 32
    line [1, 2, 4, 8, 16, 32]
    line [1, 1.9, 3.5, 5.9, 9.1, 12.5]
    line [1, 1.9, 3.4, 5.5, 7.2, 7.1]
```

*Top line: linear (ideal). Middle: contention only, α = 0.05 (Amdahl). Bottom: contention plus coherency, α = 0.05 and β = 0.002 (USL), which flattens around 16 nodes and then declines.*

**Interview takeaway:** "Add more servers" only works if the added servers don't share something. Scalable design is mostly the work of **removing shared things**: shared state, shared locks, shared databases.

#### Back-of-envelope numbers worth memorising

| Quantity | Approximate value |
|---|---|
| Seconds in a day | ~86,400 (≈ 10⁵) |
| Seconds in a month | ~2.6 million |
| 1 million requests/day | ≈ 12 req/s average |
| Peak-to-average ratio | 2x to 10x is typical; plan for it |
| Read from memory | ~100 ns |
| Round trip within a data center | ~0.5 ms |
| SSD random read | ~100 µs |
| Cross-continent round trip | ~100–150 ms |

**Worked example (Snip):** 100 M new links per month, 100:1 read-to-write.
- Writes: 100 M / 2.6 M s ≈ **40 writes/s** average.
- Reads: 40 × 100 ≈ **4,000 redirects/s** average, so plan for **~12,000/s** at a 3x peak.
- Storage: 100 M × 12 months × 5 years × ~500 bytes ≈ **3 TB** over 5 years.

Conclusion: the write path is trivial; the read path and the data size are where scaling effort goes. That steers us to stateless app servers plus caching (Topic 06) and eventually sharding (Topic 07).

### 1.3 Vertical vs horizontal scaling

```mermaid
flowchart LR
    subgraph V["Vertical (scale up)"]
        S1[4 vCPU / 16 GB] -->|bigger box| S2[64 vCPU / 512 GB]
    end
    subgraph H["Horizontal (scale out)"]
        LB[Load balancer] --> N1[Node]
        LB --> N2[Node]
        LB --> N3[Node]
        LB --> N4[Node ...]
    end
```

| | Vertical | Horizontal |
|---|---|---|
| How | Bigger machine | More machines |
| Code changes | None | App must be stateless, or data must be partitioned |
| Ceiling | Hard: the largest instance available | Soft: limited by shared components (USL) |
| Failure | One big single point of failure | Lose one node, lose 1/N of capacity |
| Cost curve | Gets super-linear at the top end | Roughly linear, plus coordination overhead |
| Ops complexity | Low | Higher: deploys, discovery, distributed debugging |

**Vertical scaling is underrated.** Stack Overflow famously ran one of the busiest sites on the internet on a small number of powerful, well-tuned servers rather than a large fleet ([source](https://nickcraver.com/blog/2016/02/17/stack-overflow-the-architecture-2016-edition/)). Figma ran on a single Postgres instance on AWS's largest physical instance until 2020 ([source](https://www.figma.com/blog/how-figmas-databases-team-lived-to-tell-the-scale/)). Start vertical, and go horizontal when you hit a real ceiling: hardware, IOPS, vacuum time, or blast radius.

### 1.4 The AKF scale cube

A framework from *The Art of Scalability* (Abbott & Fisher) for the three independent ways to scale:

```mermaid
flowchart TB
    X["X-axis: Clone<br/>Run N identical copies behind a load balancer.<br/>Example: N stateless API servers, read replicas."]
    Y["Y-axis: Split by function<br/>Different services own different responsibilities.<br/>Example: Figma's vertical partitioning by table group."]
    Z["Z-axis: Split by data (customer / key)<br/>Each node owns a subset of the data.<br/>Example: Notion sharding by workspace, Shopify pods."]
    X --- Y --- Z
```

| Axis | Scales | Doesn't fix | Real example |
|---|---|---|---|
| **X (clone)** | Stateless compute, read traffic | Write volume, data size | Web tiers everywhere; read replicas |
| **Y (function)** | Team and codebase size; isolates workloads | One huge table | Figma split "files" and "organizations" tables into their own databases |
| **Z (data)** | Write volume and data size; limits blast radius | Cross-partition queries become hard | Notion (workspace ID), Shopify (shop → pod), Instagram (user → logical shard) |

Real systems use all three. A good interview answer names which axis each component scales on.

### 1.5 Scaling the stateless tier

**Rule: make app servers stateless.** Any server must be able to handle any request. Move all state out of the process:
- Sessions → signed tokens (JWT) or a shared store (Redis).
- Uploaded files → object storage (S3), not local disk.
- In-process caches → acceptable only as an optimization that can be lost at any time.

Then scale on the X-axis behind a load balancer.

**Load balancing basics** (covered more deeply in Topics 03 and 04):
- **L4** (TCP) is fast and protocol-agnostic. **L7** (HTTP) can route by path or header, terminate TLS and retry.
- Algorithms: round robin, least connections, and **consistent hashing** (to pin a key to a node, as Discord's data services do for request coalescing, see [§2.4](#24-discord-hot-partitions-request-coalescing-and-a-database-swap)).
- Health checks remove dead nodes. Watch out: if *every* node looks unhealthy, many load balancers enter "panic mode" and send traffic to all of them anyway. Slack relied on this during its 2021 outage.

**Autoscaling:**

| Type | Trigger | Weakness |
|---|---|---|
| Reactive | CPU, request rate, latency, queue depth | Lags: new instances take minutes to boot and warm up |
| Scheduled | Known peaks (9 a.m. Monday, a sale, a match) | Needs you to know the calendar |
| Predictive | Forecast from history | Misses one-off spikes |

Autoscaling pitfalls that show up in real postmortems:
1. **The wrong signal.** CPU drops when servers are *waiting* on a slow dependency, so the autoscaler removes capacity at the worst moment (Slack 2021).
2. **Scaling the bottleneck's clients, not the bottleneck.** Adding 1,000 app servers in front of a saturated network or database adds load to the thing that is already failing.
3. **The control plane doesn't scale either.** The system that *provisions* instances can itself fall over (Slack's provision-service hit Linux open-file limits and AWS quotas).
4. **Cold starts.** New instances arrive with empty caches and cold JIT, so they are slower than the ones they replace.

### 1.6 Scaling the stateful tier (the hard part)

Stateless compute is easy. **Databases are where scaling projects actually happen.** The usual escalation ladder, cheapest first:

```mermaid
flowchart TD
    A[1. Tune: indexes, queries, connection pooling] --> B[2. Scale up: bigger instance]
    B --> C[3. Cache hot reads: Redis / CDN]
    C --> D[4. Read replicas: offload reads]
    D --> E[5. Vertical partitioning: split tables into separate DBs]
    E --> F[6. Horizontal sharding: split rows by a key]
    F --> G[7. Cells / pods: shard the whole stack, not just the DB]
```

Each step buys runway and adds complexity:

- **Read replicas** scale reads but not writes, and introduce replication lag (stale reads, see Topic 05).
- **Vertical partitioning** (Y-axis) is relatively cheap, but it cannot split *one* large table. Figma hit exactly this wall.
- **Horizontal sharding** (Z-axis) scales writes and data size. The cost: cross-shard joins, transactions and unique constraints get hard or impossible, and resharding is a project in itself.
- **Cells / pods** apply the shard idea to the *entire stack*: each cell has its own databases, caches and workers. The main win is **blast radius**: one cell failing affects only its tenants.

#### Choosing a shard key

The shard key decides everything. A good key:
1. **Has high cardinality** (many distinct values), so data spreads out.
2. **Matches the access pattern**, so most queries hit one shard. Notion used workspace ID because nearly every query is scoped to one workspace.
3. **Spreads load, not just data.** A key can spread data evenly and still create a **hot partition** if one value gets most of the traffic (a celebrity user, a huge Discord server, a viral Snip link).

Two common techniques:
- **Logical shards ≫ physical machines.** Notion created 480 logical shards on 32 physical databases. Instagram mapped thousands of logical shards onto far fewer physical servers. You can later move logical shards to new machines without rehashing data.
- **Hash the key** to avoid hotspots from sequential IDs (Figma hashes its sharding keys), at the cost of efficient range scans.

#### Hot partitions: the problem sharding doesn't solve

Sharding spreads *keys*. It does not help when **a single key** is hot. Fixes, in increasing effort:
- Cache the hot key (Topic 06), ideally with **request coalescing** so concurrent identical reads hit the database once.
- Replicate hot keys to more readers.
- Split the key (for example, append a suffix `key#0..N` for writes and merge on read).

### 1.7 Trade-offs summary

| Technique | Gains | Costs | Use when |
|---|---|---|---|
| Scale up | Zero code change | Hard ceiling, SPOF, expensive at top end | First, always, until a real limit |
| Stateless + LB | Near-linear compute scaling | State must move out of process | Every web/API tier |
| Autoscaling | Pay for what you use | Lag, wrong-signal risk, cold starts | Variable traffic; pre-scale for known peaks |
| Caching | Huge read offload | Staleness, invalidation, stampedes | Read-heavy with a hot set |
| Read replicas | Read scaling | Replication lag | Reads ≫ writes, staleness tolerable |
| Vertical partitioning | Cheap DB split | Cross-DB joins, doesn't split big tables | Distinct table groups |
| Sharding | Write and data scaling | Cross-shard queries, resharding, ops load | One DB can't hold the data or writes |
| Cells / pods | Scale *and* blast-radius isolation | Heavy infra investment, routing layer | Multi-tenant SaaS at large scale |
| Async / queues | Absorbs spikes, decouples | Eventual consistency, more moving parts | Work that need not finish in-request |

---

## 2. Real products

### 2.1 Shopify: pods (cells) for scale *and* isolation

- **Problem:** By 2015, "it was no longer possible to continue buying a larger database server." Shopify sharded MySQL, but code that looped over every shard meant **one shard outage made the action unavailable platform-wide**. Sharding fixed capacity but hurt resilience.
- **Solution:** **Pods.** "A pod consists of a set of shops that live on a fully isolated set of datastores." Shared stateless resources (app servers, job workers, load balancers) talk to only one pod per unit of work. Cross-pod actions are not allowed.
- **Routing:** "Sorting Hat," running in the load balancers, matches each request to its pod using a list of rules and adds a header. App servers use that header to pick the datastores.
- **Disaster recovery:** each pod has an active and a recovery data center. "Pod Mover" moves a pod to its recovery data center "in a minute without dropping requests or jobs."
- **Lesson:** Z-axis partitioning of the *whole stack* gives you both capacity and a bounded blast radius.

```mermaid
flowchart LR
    U[Request for shop X] --> SH[Sorting Hat<br/>in load balancer]
    SH -->|header: pod 7| APP[Shared app servers]
    APP --> P7[(Pod 7 datastores<br/>MySQL, Redis, Memcached)]
    APP -.not this request.-> P1[(Pod 1)]
    APP -.not this request.-> P2[(Pod 2)]
```

Source: [Shopify Engineering, "A Pods Architecture To Allow Shopify To Scale" (2018)](https://shopify.engineering/a-pods-architecture-to-allow-shopify-to-scale)

### 2.2 Notion: application-level sharding of Postgres

- **Signals it was time:** on-call engineers "often woke up to database CPU spikes"; schema migrations became "unsafe and uncertain"; Postgres **VACUUM began to stall consistently**; and the looming risk of **transaction ID (TXID) wraparound** "would pose an existential threat."
- **Shard key:** **workspace ID**, since each block belongs to exactly one workspace. Every table reachable from `block` was sharded with it.
- **Layout:** **480 logical shards on 32 physical databases** (15 per database). Logical shards are Postgres schemas (`schema001.block`, ...). 480 was chosen because it has many divisors, so they can grow to 40 or 48 hosts evenly.
- **Migration:** double-write (via an audit log and a catch-up script), backfill (about three days on a 96-CPU machine), verification (sampled comparisons plus "dark reads" against both databases), then a switch-over with **five minutes of scheduled downtime**.
- **Their own lessons:** shard earlier; aim for zero downtime.

Source: [Notion, "Herding elephants: Lessons learned from sharding Postgres at Notion" (2021)](https://www.notion.com/blog/sharding-postgres-at-notion)

### 2.3 Figma: from one Postgres to vertical partitions to horizontal shards

- **Growth:** the database stack grew "almost 100x since 2020." In 2020 it was one Postgres on AWS's largest physical instance. By end of 2022: caching, read replicas and "a dozen vertically partitioned databases."
- **Why vertical partitioning ran out:** some tables had "several terabytes and billions of rows"; vacuum hurt; the highest-write tables would exceed RDS's maximum IOPS; and vertical partitioning cannot split one table.
- **Options rejected:** CockroachDB, TiDB, Spanner and Vitess, mainly because of migration risk and losing their Postgres expertise.
- **What they built:** in-house horizontal sharding on Postgres.
  - **Colos:** groups of tables sharing a shard key (UserID, FileID or OrgID), so joins and transactions within one key still work.
  - **Logical sharding first:** per-shard Postgres views, rolled out by percentage behind feature flags, with rollback "within seconds." **Physical sharding** (actually moving data) came after.
  - **DBProxy:** a Go service between the app and PgBouncer that parses queries and routes them, with load shedding and scatter-gather.
- **Outcome:** about nine months to shard the first table, shipped September 2023, with "only ten seconds of partial availability on database primaries."
- **Trade-offs they accepted:** no atomic cross-shard transactions, no global unique indexes or foreign keys, and support for "the most common 90% of queries" rather than all SQL.

Source: [Figma, "How Figma's databases team lived to tell the scale" (2024)](https://www.figma.com/blog/how-figmas-databases-team-lived-to-tell-the-scale/)

### 2.4 Discord: hot partitions, request coalescing and a database swap

- **Scale:** from 12 Cassandra nodes storing billions of messages in 2017 to **177 nodes storing trillions** by early 2022.
- **Partitioning:** messages are partitioned by **channel + time bucket**. A very busy channel in a large server becomes a **hot partition**, and with quorum reads the nodes holding it slowed down queries for everyone else.
- **Fix part 1, data services (Rust):** a thin layer between the API and the database. **Request coalescing:** "If multiple users are requesting the same row at the same time, we'll only query the database once." Requests are routed by **consistent hashing on channel ID**, so all requests for one channel land on the same data-service instance, which maximizes coalescing.
- **Fix part 2, ScyllaDB:** moved off Cassandra to avoid JVM garbage-collection pauses. Result: **72 ScyllaDB nodes replaced 177 Cassandra nodes**; historical message fetch p99 dropped from **40–125 ms to 15 ms**; insert p99 from **5–70 ms to a steady 5 ms**.
- **Migration:** a custom Rust migrator ran at up to 3.2 M rows/s; the original estimate with an off-the-shelf tool was three months, the Rust one about nine days.
- **Stress test:** the 2022 World Cup final produced sharp traffic spikes at each goal, and the new system handled them.

```mermaid
flowchart LR
    U1[User A] --> API[API]
    U2[User B] --> API
    U3[User C] --> API
    API -->|hash channel_id| DS[Data service instance<br/>for channel 123]
    DS -->|ONE query for 3 identical reads| DB[(ScyllaDB)]
```

Sources: [Discord, "How Discord Stores Trillions of Messages" (2023)](https://discord.com/blog/how-discord-stores-trillions-of-messages); earlier history in [Discord, "How Discord Stores Billions of Messages" (2017)](https://discord.com/blog/how-discord-stores-billions-of-messages)

### 2.5 Instagram: logical shards and IDs that carry the shard

- Instagram sharded PostgreSQL into **thousands of logical shards** mapped onto far fewer physical servers, so shards could be moved without rehashing data.
- To generate unique IDs across shards without a central service, each ID is a 64-bit integer: **41 bits of timestamp, 13 bits of logical shard ID, 10 bits of per-shard sequence.** IDs sort by time, and the shard is encoded in the ID itself, so no lookup is needed.
- We will use this idea for Snip in Topic 07.

Source: [Instagram Engineering, "Sharding & IDs at Instagram" (2012)](https://instagram-engineering.com/1cf5a71e5a5c)

### 2.6 Stack Overflow: the case for scaling up

A counterexample worth knowing for interviews. Stack Overflow served enormous traffic from a small number of powerful, heavily tuned servers, with a strong focus on caching and efficient queries, rather than a large microservice fleet.

**Lesson:** horizontal scaling is a tool, not a goal. If your workload fits on one well-tuned machine, that is cheaper and simpler.

Source: [Nick Craver, "Stack Overflow: The Architecture – 2016 Edition"](https://nickcraver.com/blog/2016/02/17/stack-overflow-the-architecture-2016-edition/)

---

## 3. Production incidents

### 3.1 Slack, January 4, 2021: autoscaling into a saturated network

**Context:** The first working day after the holidays. Holiday traffic had been low; Monday brought cold client caches and heavier data pulls than usual.

**What broke:** During the Americas morning, error rates rose. At 6:57 a.m. PST, 99% of messages were sending, versus a normal rate "over 99.999%." Errors kept climbing through the morning peak; by about 9:15 a.m. PST Slack was "degraded, not down," and the network fully recovered at 10:40 a.m. PST.

**Root cause (a chain):**
1. Slack's VPCs were connected through **AWS Transit Gateways (TGWs)**, which are meant to "scale transparently." Under the sudden traffic surge, "our TGWs did not scale fast enough," and one became overloaded and dropped packets.
2. Slack's web tier autoscaled on **two signals: CPU and Apache worker-thread utilization.** Packet loss made threads wait on the network, so **CPU dropped, and the autoscaler scaled *down***.
3. Then thread utilization rose as waits grew, so the autoscaler scaled *up* hard: "We attempted to add 1,200 servers to our web tier between 7:01am PST and 7:15am PST."
4. The **provisioning service** that sets up new instances, running over the same degraded network, hit "the Linux open files limit" and "an AWS quota limit." Many instances were left half-provisioned, and autoscaling groups hit their max sizes.

```mermaid
sequenceDiagram
    participant Users
    participant TGW as AWS Transit Gateway
    participant Web as Web tier
    participant AS as Autoscaler
    participant Prov as provision-service
    Users->>Web: Monday morning surge
    Web->>TGW: Cross-VPC traffic spikes
    TGW--xWeb: Packet loss (not scaling fast enough)
    Note over Web: Threads wait on network, CPU falls
    AS->>Web: CPU low, so scale DOWN
    Note over Web: Thread utilization climbs
    AS->>Prov: Add ~1,200 servers
    Prov--xProv: Open-files limit + AWS quota hit
    Note over Web: Half-provisioned instances, ASG at max
```

**Fix:**
- *Immediate:* AWS manually increased TGW capacity. Slack disabled downscaling. Recovery leaned on load-balancer "panic mode," retries and circuit breakers. Provision-service was fixed around 8:15 a.m.
- *Long-term:* AWS reviewed TGW scaling for large packets-per-second jumps; Slack now requests **pre-emptive TGW upscaling before holidays**; dashboards and alerting moved into the same VPC as their databases (monitoring had depended on the failing TGWs); and provision-service gets load testing plus a review of health-check and autoscaling configs.

**Lessons:**
- **Managed services that "scale automatically" still have a scaling rate.** A step change in load can outrun them. Pre-warm for known peaks.
- **CPU is a misleading autoscaling signal when you are I/O-bound.** Low CPU can mean "waiting," not "idle."
- **Scaling the clients of a bottleneck makes it worse.**
- **Your scaling machinery is a system that must itself scale**, and it should not depend on the thing that is failing. The same goes for monitoring.

Source: [Slack Engineering, "Slack's Outage on January 4th 2021"](https://slack.engineering/slacks-outage-on-january-4th-2021/)

### 3.2 Roblox, October 28–31, 2021: a 73-hour outage from contention in the control plane

**Context:** Roblox runs "over 18,000 servers and 170,000 containers" for about fifty million daily players. HashiCorp **Consul** provides service discovery, health checks, locking and a key-value store. Nomad and Vault depend on it, which made Consul "a single point of failure."

**What broke:** Consul became too slow to serve, and everything that depended on it stopped. Roblox was down for **73 hours**.

**Root cause (two issues compounding):**
1. **Contention under load.** Roblox had upgraded Consul to use a new *streaming* feature that was meant to *reduce* CPU and network use. Under very high read and write load, it contended on a **single Go channel** (fewer concurrency-control points than the old long-polling design). Shortly before, a traffic-routing service had enabled streaming and had its node count raised by 50%, adding load. This is the USL's **α (contention)** term in real life.
2. **A pathological storage behavior.** Consul's Raft log used **BoltDB**, whose freelist kept growing because the file never shrinks after deletes. In one example a 4.2 GB store held only 489 MB of data, with a freelist of "nearly a million free page ids," and **every append rewrote the whole freelist**.

**Why recovery took three days:**
- Diagnosis followed several wrong theories (hardware, load, then core count: they moved to 128-core machines and then back to 64-core).
- **Monitoring depended on Consul**, so telemetry disappeared along with the system it was supposed to observe.
- Restarting services made them all reconnect to Consul at once, adding load; health-check frequency was cut from 60 seconds to 10 minutes to survive.
- The **caching system** (normally "1B requests-per-second") had to be rebuilt from scratch, and the deploy tooling was built for incremental changes, not cold starts.
- With **cold caches**, letting everyone back at once would have caused a flood of traffic. They used DNS steering to readmit a random percentage of players in roughly **10% increments**, checking health at each step.

**Fixes:** removed the telemetry-to-Consul circular dependency; added Consul and BoltDB metrics and alerts; split critical services onto dedicated Consul clusters; moved KV data elsewhere; replaced BoltDB with bbolt; redesigned cache deployment to start from zero; added multiple availability zones and a geographically separate data center.

**Lessons:**
- **The control plane needs a scaling plan too.** Discovery, config and scheduling systems are shared by everything, so they are the ultimate α term.
- **A feature that improves average efficiency can create a new contention point.** Load test upgrades at production scale.
- **Cold start is a scaling event.** Caches and clients coming back all at once can be bigger than normal peak load. Plan **gradual re-admission**.
- **Monitoring must not depend on what it monitors** (the same lesson as Slack).

Source: [Roblox, "Roblox Return to Service 10/28–10/31 2021"](https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021)

### 3.3 Discord: chronic hot partitions and GC pauses (a slow-burn incident)

Not a single outage, but a recurring production problem worth studying because hot keys are an interview favourite.

- **What broke:** latency spikes and on-call toil. A heavily read channel-bucket overloaded the nodes holding it; quorum reads made those slow nodes slow down unrelated queries. Cassandra's JVM **garbage-collection pauses** caused "significant latency spikes," some needing manual reboots. Compaction backlogs forced an operational "gossip dance" of rotating nodes in and out.
- **Root cause:** a partitioning scheme that spreads data well but cannot spread load for a single hot key, plus a runtime (JVM GC) with unpredictable pauses at large heap sizes.
- **Fix:** request coalescing plus consistent-hash routing in a Rust data-service layer, then migrating to ScyllaDB (no GC, shard-per-core).
- **Lesson:** **even sharding by a good key leaves you exposed to hot keys.** Put protection (coalescing, caching) in front of the hot path.

Source: [Discord, "How Discord Stores Trillions of Messages"](https://discord.com/blog/how-discord-stores-trillions-of-messages)

### 3.4 Notion and Figma: scaling limits that show up as operational pain, not outages

Both companies describe warning signs that arrived *before* a visible outage. Learn to recognize them:

| Warning sign | Notion | Figma |
|---|---|---|
| CPU spikes paging on-call | Yes | |
| Vacuum can't keep up | VACUUM "began to stall consistently" | Vacuum impact on multi-TB tables |
| Approaching a hard limit | TXID wraparound risk ("existential threat") | Highest-write tables would exceed RDS max IOPS |
| Schema changes become risky | Migrations "unsafe and uncertain" | |

**Lesson:** scaling work takes many months (Figma: about nine months for the first table). Start when these signals appear, not when the database is already failing. Notion's own retrospective: shard earlier.

---

## 4. Interview angle

### 4.1 Common questions and how to answer

**Q1. "How would you scale this system from 1,000 to 10 million users?"**

Walk the ladder, and tie each step to a *measured* bottleneck:
1. Single server → separate the database from the app.
2. Make the app stateless; add a load balancer and N replicas (X-axis).
3. Add a cache for hot reads, and a CDN for static content.
4. Add read replicas for read-heavy load.
5. Move slow work to queues (async).
6. Split by function where team or workload boundaries justify it (Y-axis).
7. Shard by a key that matches access patterns (Z-axis); consider cells for blast radius.

Strong candidates say *why* each step is needed ("at 12k reads/s a single Postgres primary is fine for writes but we want reads off it") instead of reciting the list.

**Q2. "Vertical or horizontal?"**
Start vertical; it is simpler. Go horizontal when you hit a hard ceiling (hardware, IOPS, vacuum time), need fault tolerance, or need to limit blast radius. Mention Stack Overflow and Figma's single-instance era.

**Q3. "How do you choose a shard key? What's a hot partition?"**
High cardinality, aligned with the main query pattern, spreads *load* as well as data. Give Notion (workspace ID) and Discord (channel + time bucket, and why busy channels still ran hot). Mitigations: caching, coalescing, key splitting.

**Q4. "Your autoscaler is adding servers but latency keeps rising. What's going on?"**
The bottleneck is downstream (database, network, a dependency), so more clients add load to it. Check the dependency's saturation, not the app's CPU. Use the Slack 2021 story.

**Q5. "What stops a system from scaling linearly?"**
Contention and coherency (USL). Name concrete examples: a single DB primary, global locks, a shared config service (Roblox's Consul), cache invalidation fan-out.

**Q6. "How would you migrate a live database to a sharded one?"**
Double-write → backfill → verify (dark reads, sampled comparisons) → gradual cut-over behind flags → keep a rollback path. Notion and Figma both followed this shape.

### 4.2 Mistakes that cost points
- Jumping straight to microservices and Kafka for a system that fits on one machine. Do the estimate first.
- Saying "add more servers" without saying what is shared between them.
- Picking a shard key without checking the main query pattern, or ignoring hot keys.
- Forgetting that the database, not the app tier, is usually the bottleneck.
- Treating autoscaling as instant. Mention boot time, cold caches, and pre-scaling for known peaks.
- Never mentioning cost. Senior answers weigh cost per request.

### 4.3 Follow-ups an interviewer will push with
- "What happens when one shard is 10x hotter than the rest?"
- "How do you add shards later without downtime?" (Logical shards ≫ physical; consistent hashing.)
- "How does a request know which shard to go to?" (Routing in app code, a proxy like Figma's DBProxy, or a router like Shopify's Sorting Hat.)
- "What breaks first if traffic suddenly jumps 50x?" (Think: connection pools, DB, caches, control plane, provider limits.)

---

## 5. Build piece: Snip stage 02

**Goal:** prove the X-axis works. Run a stateless API as 3 replicas behind nginx, sharing one Postgres, and load test it.

```mermaid
flowchart LR
    LT[loadtest.py] --> NG[nginx :8080<br/>round robin]
    NG --> A1[api-1]
    NG --> A2[api-2]
    NG --> A3[api-3]
    A1 & A2 & A3 --> PG[(Postgres)]
```

**What this stage adds** (see [`app/`](../../app/)):
- `POST /links` creates a short code; `GET /{code}` redirects.
- **Stateless by design:** no in-process state. Short codes are random base62 strings, so any replica can create them without coordinating. Collisions are handled by the database's unique constraint plus a retry.
- Every response carries an `X-Served-By` header with the replica's hostname, so you can *see* load balancing.
- `GET /healthz` for the load balancer.
- `loadtest.py`: a dependency-free load generator that reports throughput, p50/p95/p99 latency and the per-replica split.

**Run it:**
```bash
cd app
docker compose up --build --scale api=3
python3 loadtest.py --url http://localhost:8080 --requests 5000 --concurrency 50
```

**What to observe (do these experiments):**
1. **Load balancing:** the replica split in the load test output should be roughly even (about one third each).
2. **Scale out:** run with `--scale api=1`, then `--scale api=3`. Does throughput triple? It usually won't. Write down why. (Hint: the shared Postgres and your laptop's CPU are the α term.)
3. **Kill a replica mid-test:** `docker compose stop` one api container while the load test runs. nginx should route around it. Count the errors.
4. **Find the bottleneck:** raise `--concurrency` until p99 latency climbs sharply. Check `docker stats`: is it the API containers or Postgres that saturates?
5. **Little's Law check:** throughput × average latency should roughly equal your concurrency setting.

**What's deliberately missing** (and which topic adds it): retries and graceful degradation (03), connection pooling and latency budgets (04), caching redirects (06), Snowflake IDs and sharding (07), async click analytics (08), metrics and tracing (09), rate limiting (10).

---

## 6. Sources

1. Slack Engineering, "Slack's Outage on January 4th 2021." https://slack.engineering/slacks-outage-on-january-4th-2021/
2. Roblox, "Roblox Return to Service 10/28–10/31 2021." https://about.roblox.com/newsroom/2022/01/roblox-return-to-service-10-28-10-31-2021
3. Discord, "How Discord Stores Trillions of Messages" (2023). https://discord.com/blog/how-discord-stores-trillions-of-messages
4. Discord, "How Discord Stores Billions of Messages" (2017). https://discord.com/blog/how-discord-stores-billions-of-messages
5. Notion, "Herding elephants: Lessons learned from sharding Postgres at Notion" (2021). https://www.notion.com/blog/sharding-postgres-at-notion
6. Figma, "How Figma's databases team lived to tell the scale" (2024). https://www.figma.com/blog/how-figmas-databases-team-lived-to-tell-the-scale/
7. Shopify Engineering, "A Pods Architecture To Allow Shopify To Scale" (2018). https://shopify.engineering/a-pods-architecture-to-allow-shopify-to-scale
8. Instagram Engineering, "Sharding & IDs at Instagram" (2012). https://instagram-engineering.com/1cf5a71e5a5c
9. Nick Craver, "Stack Overflow: The Architecture – 2016 Edition." https://nickcraver.com/blog/2016/02/17/stack-overflow-the-architecture-2016-edition/
10. Neil J. Gunther, Universal Scalability Law (Guerrilla Capacity Planning). Background reading on contention and coherency.
11. Martin L. Abbott & Michael T. Fisher, *The Art of Scalability* (AKF scale cube).
