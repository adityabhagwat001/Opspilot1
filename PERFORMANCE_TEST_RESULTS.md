# OpsPilot Load & Stress Test Results

**Test Environment:** Isolated local single-process Uvicorn (`127.0.0.1:8010`, 1 worker, Windows), SQLite WAL (`opspilot_system.db`), `API_RATE_LIMIT_PER_MIN=100000` (to measure application/DB capacity without artificial rate-limit 429s).  
**Workload Mix:** Authenticated `GET` rotation across `/health`, `/readyz`, `/api/auth/me`, `/api/approvals`, and `/api/audit`. No external third-party APIs (GitHub/LLM) were hit during load generation.  
**Acceptance Stop Conditions:** Error rate `> 5.0%` or `p95 > 2000.0 ms`.

---

## 1. Progressive Load Test Results (Measured)

| Concurrent VUs | Total Requests | Duration (s) | Throughput (RPS) | Avg (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Error Rate | Status |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **10** | 100 | 0.55 | 182.64 | 50.74 | 31.69 | 137.22 | 160.31 | 0.0% | **PASS** |
| **50** | 300 | 1.44 | 208.65 | 176.02 | 109.02 | 559.87 | 818.16 | 0.0% | **PASS** |
| **100** | 400 | 5.52 | 72.41 | 1059.86 | 680.13 | 3373.16 | 4096.19 | 0.0% | **STOP (`p95 > 2000ms`)** |
| **500–10,000** | — | — | — | — | — | — | — | — | **NOT RUN** (stopped at 100 VU threshold) |

---

## 2. Recovery After Overload (Measured)

| Phase | Concurrent VUs | Total Requests | Throughput (RPS) | Avg (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Error Rate |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Post-100-VU Recovery** | 10 | 50 | 119.00 | 77.94 | 64.74 | 175.39 | 231.19 | 0.0% |

---

## 3. Maximum Demonstrated Stable Capacity & Bottlenecks

- **Maximum Demonstrated Stable Capacity (Current Single-Node SQLite Setup):** **50 concurrent virtual users** at **208.65 RPS** (`p95 = 559.87 ms`, `0.0%` errors).
- **Measured Bottleneck at 100 VUs:** Single Uvicorn worker + single-writer `aiosqlite` (`opspilot_system.db`) + `GET /api/approvals` issuing an `UPDATE` on every read to expire stale approvals caused `p95` latency to spike from `559.87 ms` to `3373.16 ms`.
- **Requirements for 1,000–10,000 Concurrent Users:**
  1. Replace SQLite with **PostgreSQL** (`asyncpg` + PgBouncer connection pooling) and move approval expiration to a periodic background job rather than every `GET /api/approvals`.
  2. Run **multiple stateless FastAPI/Uvicorn workers** behind a load balancer (Nginx/ALB).
  3. Add **Redis** for distributed rate limiting, token-revocation caching, and per-workspace AI concurrency quotas.
  4. Offload LangGraph/GitHub analysis to dedicated **background workers** with a Postgres-backed LangGraph checkpointer.

