# NN. Topic Name

> One-sentence definition of the topic, in plain words.

**You should be able to, after this topic:**
- ...
- ...

---

## 1. Concept in depth

### 1.1 The core idea
What problem it solves and why it exists.

### 1.2 Mental models and key numbers
Laws, formulas and numbers worth memorising (with units).

### 1.3 Techniques
Each technique: how it works, when to use it, what it costs.

### 1.4 Trade-offs
| Option | Gains | Costs | Use when |
|--------|-------|-------|----------|

---

## 2. Factors to consider
How to diagnose a problem in this topic before choosing a design. Cover every level, and for each factor say which strategies fit:

| Level | Factors |
|---|---|
| Application and workload | Read/write heavy, CPU/IO/memory bound, connection heavy, where state lives |
| Traffic | Volume, peak-to-average, predictable vs viral spikes, geography |
| Data | Size, growth, skew, access pattern, latency and consistency needs |
| Infrastructure and network | Hardware ceilings, IOPS, bandwidth, distance, cloud/OS limits, shared control plane |
| Operations and cost | Observability, deploy safety, capacity planning, recovery, cost per request |
| Team and business | Team skills and size, SLA/SLO, compliance and data residency, tenants, time to market, budget |

Finish with a **symptom → cause → first fix** table and a worked example applying the factors to Snip.

---

## 3. Real products
For each company: what they did, why, and the outcome. Link the primary source.

---

## 4. Production incidents
For each incident:

- **Context:** the system and the scale.
- **What broke:** the visible symptoms.
- **Root cause:** the actual mechanism.
- **Fix:** the immediate mitigation and the long-term fix.
- **Lesson:** the general principle to take away.
- **Source:** link to the postmortem or engineering blog.

---

## 5. Interview angle
- **Common questions** and a strong answer outline for each.
- **Mistakes that cost points.**
- **Follow-up questions** an interviewer will push with.

---

## 6. Build piece (Snip)
- **What this stage adds** and why.
- **How to run it.**
- **What to observe:** experiments that show the concept working, and breaking.

---

## 7. Sources
Numbered list of every source used.
