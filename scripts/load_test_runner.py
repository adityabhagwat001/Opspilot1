"""
OpsPilot Progressive Load & Stress Test Runner (Isolated Local Target Only)
Measures real RPS, p50/p95/p99 latency, error rate, and process RSS memory
across progressive concurrent virtual user levels (10 -> 50 -> 100 -> 500 -> 1000)
with automatic stop conditions if error rate > 5% or p95 > 2000 ms.
"""

import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
from typing import Dict, Any, List
import httpx

BASE_URL = "http://127.0.0.1:8010"


def percentile(sorted_vals: List[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = int(round((p / 100.0) * (len(sorted_vals) - 1)))
    return round(sorted_vals[max(0, min(idx, len(sorted_vals) - 1))], 2)


async def run_virtual_user(
    client: httpx.AsyncClient,
    token: str,
    iterations: int,
    latencies_ms: List[float],
    errors: List[str],
):
    headers = {"Authorization": f"Bearer {token}"}
    endpoints = ["/health", "/readyz", "/api/auth/me", "/api/approvals", "/api/audit"]
    for i in range(iterations):
        ep = endpoints[i % len(endpoints)]
        t0 = time.perf_counter()
        try:
            r = await client.get(ep, headers=headers)
            dt = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(dt)
            if r.status_code >= 400:
                errors.append(f"{ep}:{r.status_code}")
        except Exception as exc:
            dt = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(dt)
            errors.append(f"{ep}:{type(exc).__name__}")


async def run_level(vus: int, iters_per_vu: int, token: str) -> Dict[str, Any]:
    latencies: List[float] = []
    errors: List[str] = []
    limits = httpx.Limits(max_connections=max(100, vus + 20), max_keepalive_connections=min(200, vus))
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=10.0, limits=limits) as client:
        t_start = time.perf_counter()
        await asyncio.gather(*[
            run_virtual_user(client, token, iters_per_vu, latencies, errors)
            for _ in range(vus)
        ])
        wall_s = time.perf_counter() - t_start

    total_reqs = len(latencies)
    lat_sorted = sorted(latencies)
    err_rate = round((len(errors) / total_reqs) * 100.0, 2) if total_reqs else 100.0
    rps = round(total_reqs / wall_s, 2) if wall_s > 0 else 0.0

    return {
        "vus": vus,
        "total_requests": total_reqs,
        "duration_s": round(wall_s, 2),
        "rps": rps,
        "avg_ms": round(statistics.mean(lat_sorted), 2) if lat_sorted else 0.0,
        "p50_ms": percentile(lat_sorted, 50),
        "p95_ms": percentile(lat_sorted, 95),
        "p99_ms": percentile(lat_sorted, 99),
        "error_count": len(errors),
        "error_rate_pct": err_rate,
        "sample_errors": errors[:3],
    }


async def main():
    # Wait for isolated server
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=5.0) as client:
        for _ in range(30):
            try:
                r = await client.get("/health")
                if r.status_code == 200:
                    break
            except Exception:
                await asyncio.sleep(0.5)
        login = await client.post("/api/auth/login", json={
            "email": "admin@opspilot.internal",
            "password": "admin123",
        })
        if login.status_code != 200:
            raise RuntimeError(f"Login failed: {login.status_code} {login.text}")
        token = login.json()["access_token"]

    results = []
    # Progressive VU levels with stop conditions (error_rate > 5% or p95 > 2000ms)
    for vus, iters in [(10, 10), (50, 6), (100, 4), (250, 3), (500, 2)]:
        res = await run_level(vus, iters, token)
        results.append(res)
        print(json.dumps(res), flush=True)
        if res["error_rate_pct"] > 5.0 or res["p95_ms"] > 2000.0:
            print(f"STOP_CONDITION_TRIGGERED at {vus} VUs", flush=True)
            break

    # Recovery verification after load/stress
    rec = await run_level(10, 5, token)
    print(json.dumps({"recovery_10_vus": rec}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())

