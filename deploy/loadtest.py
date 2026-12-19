"""Measure the router service on AWS: latency (cold/warm), throughput at
1/2/4/8 concurrent clients, and its own cost per 1,000 routed queries.
Standard library only (runs in AWS CloudShell)."""
import argparse, gzip, json, statistics, threading, time, urllib.error, urllib.request

THROTTLED = [0]   # HTTP 429 answers (Lambda concurrency limit of the account); the request is retried

def call(url, prompt):
    data = json.dumps({"prompt": prompt}).encode()
    t = time.perf_counter()
    for attempt in range(20):
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = json.loads(r.read())
            return (time.perf_counter() - t) * 1000, body
        except urllib.error.HTTPError as e:
            if e.code != 429: raise
            THROTTLED[0] += 1; time.sleep(min(2.0, 0.05 * 2 ** attempt))
    raise RuntimeError("still throttled after 20 retries")

def pct(xs, p):
    xs = sorted(xs); return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True); ap.add_argument("--test", required=True)
    ap.add_argument("--n", type=int, default=400); ap.add_argument("--out", default="loadtest.json")
    ap.add_argument("--memory_mb", type=int, default=512)
    ap.add_argument("--cost", choices=["lambda", "ec2", "fargate"], default="lambda")
    a = ap.parse_args()
    prompts = [json.loads(l)["prompt"] for l in gzip.open(a.test, "rt", encoding="utf-8")][:a.n]
    res = {}
    lat, rms, colds, models = [], [], 0, {}
    for p in prompts:                       # sequential run
        ms, b = call(a.url, p)
        lat.append(ms); rms.append(b["router_ms"]); colds += b["cold_start"]
        models[b["model"]] = models.get(b["model"], 0) + 1
    warm_lat = lat[1:] if colds else lat
    res["sequential"] = {"n": len(lat), "client_p50_ms": pct(warm_lat, 50), "client_p95_ms": pct(warm_lat, 95),
                         "client_mean_ms": statistics.mean(warm_lat), "first_call_ms": lat[0],
                         "router_compute_mean_ms": statistics.mean(rms[1:] if colds else rms),
                         "router_compute_p95_ms": pct(rms, 95), "cold_starts": colds, "routed_to": models}
    for workers in (1, 2, 4, 8):           # scalability
        sub = prompts[:200]; out = []; lock = threading.Lock(); it = iter(sub)
        def worker():
            while True:
                with lock:
                    p = next(it, None)
                if p is None: return
                ms, _ = call(a.url, p)
                with lock: out.append(ms)
        t = time.perf_counter(); th = [threading.Thread(target=worker) for _ in range(workers)]
        [x.start() for x in th]; [x.join() for x in th]; wall = time.perf_counter() - t
        res[f"concurrency_{workers}"] = {"requests": len(out), "wall_s": wall, "throughput_rps": len(out) / wall,
                                         "p50_ms": pct(out, 50), "p95_ms": pct(out, 95)}
    # cost of the routing service itself (us-east-1 list prices)
    if a.cost == "lambda":
        gb_s = a.memory_mb / 1024 * max(1.0, res["sequential"]["router_compute_mean_ms"]) / 1000
        per_req = gb_s * 0.0000166667 + 0.20 / 1e6   # Lambda compute + request price (Function URLs add no charge)
    elif a.cost == "fargate":
        hourly = 2 * (0.25 * 0.04048 + 0.5 * 0.004445) + 0.0225 + 0.008   # 2 tasks (0.25 vCPU, 0.5 GB) + ALB
        best_rps = max(res[f"concurrency_{w}"]["throughput_rps"] for w in (1, 2, 4, 8))
        per_req = hourly / 3600 / best_rps
    else:
        hourly = 2 * 0.0104 + 0.0225 + 0.008          # 2 x t3.micro + ALB hour + 1 LCU (us-east-1 list prices)
        best_rps = max(res[f"concurrency_{w}"]["throughput_rps"] for w in (1, 2, 4, 8))
        per_req = hourly / 3600 / best_rps            # at the measured throughput of the minimum fleet
    res["router_cost_per_1k_usd_upper_bound"] = per_req * 1000
    res["cost_model"] = a.cost
    res["throttled_retries"] = THROTTLED[0]
    json.dump(res, open(a.out, "w"), indent=2); print(json.dumps(res, indent=2))

if __name__ == "__main__":
    main()
