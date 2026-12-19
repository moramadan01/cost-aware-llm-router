"""Sustained load on the load balancer to show the Auto Scaling group scaling out.
Every 30 s it records throughput, latency, which instances answered, and the group's
desired / in-service capacity. Standard library + the AWS CLI (runs in AWS CloudShell)."""
import argparse, gzip, json, subprocess, threading, time, urllib.request


def asg_state(name):
    try:
        out = subprocess.run(["aws", "autoscaling", "describe-auto-scaling-groups", "--auto-scaling-group-names", name,
                              "--query", "AutoScalingGroups[0].[DesiredCapacity,length(Instances[?LifecycleState=='InService'])]",
                              "--output", "json"], capture_output=True, text=True, timeout=20).stdout
        d, s = json.loads(out)
        return {"desired": d, "in_service": s}
    except Exception as e:
        return {"error": str(e)[:200]}


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--test", required=True)
    ap.add_argument("--asg", required=True)
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--seconds", type=int, default=600)
    ap.add_argument("--out", default="soak.json")
    a = ap.parse_args()
    prompts = [json.loads(l)["prompt"] for l in gzip.open(a.test, "rt", encoding="utf-8")][:2000]
    lock = threading.Lock()
    window = {"lat": [], "err": 0, "by": {}}
    stop = time.time() + a.seconds
    counter = [0]

    def worker(k):
        i = k
        while time.time() < stop:
            p = prompts[i % len(prompts)]; i += a.workers
            req = urllib.request.Request(a.url, data=json.dumps({"prompt": p}).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            t = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    b = json.loads(r.read())
                ms = (time.perf_counter() - t) * 1000
                with lock:
                    window["lat"].append(ms); counter[0] += 1
                    who = b.get("served_by", "?"); window["by"][who] = window["by"].get(who, 0) + 1
            except Exception:
                with lock:
                    window["err"] += 1

    th = [threading.Thread(target=worker, args=(k,), daemon=True) for k in range(a.workers)]
    t0 = time.time(); [x.start() for x in th]
    samples = []
    while time.time() < stop:
        time.sleep(30)
        with lock:
            lat, err, by = window["lat"], window["err"], window["by"]
            window.update(lat=[], err=0, by={})
        s = {"t_s": round(time.time() - t0), "rps": round(len(lat) / 30, 1), "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95),
             "errors": err, "instances_answering": len(by), **asg_state(a.asg)}
        samples.append(s); print(json.dumps(s), flush=True)
    [x.join(timeout=15) for x in th]
    res = {"workers": a.workers, "seconds": a.seconds, "total_requests": counter[0], "samples": samples,
           "max_in_service": max((s.get("in_service") or 0) for s in samples) if samples else None}
    json.dump(res, open(a.out, "w"), indent=2)
    print(json.dumps({k: v for k, v in res.items() if k != "samples"}))


if __name__ == "__main__":
    main()
