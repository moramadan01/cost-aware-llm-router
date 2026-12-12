"""AWS Lambda router: POST {"prompt": "...", "mode": "balanced"|"quality", "lambda": optional float}
Returns the LLM the query should be sent to, plus per-model predicted quality and cost.
Pure standard library + boto3 (bundled in the Lambda Python runtime).
"""
import json, math, os, time
from array import array
import boto3
from features import featurize

BUCKET = os.environ["MODEL_BUCKET"]
PREFIX = os.environ.get("MODEL_PREFIX", "models/router/")
_W = _META = None


def _load():
    global _W, _META
    if _W is None:
        s3 = boto3.client("s3")
        _META = json.loads(s3.get_object(Bucket=BUCKET, Key=PREFIX + "router_meta.json")["Body"].read())
        w = array("f"); w.frombytes(s3.get_object(Bucket=BUCKET, Key=PREFIX + "router_weights.bin")["Body"].read())
        _W = w
    return _W, _META


def route(prompt, mode="balanced", lam=None):
    W, meta = _load()
    M = len(meta["models"]); stride = 2 * M
    q = list(meta["q_intercept"]); c = list(meta["c_intercept"])
    for idx, v in featurize(prompt).items():
        base = idx * stride
        for j in range(M):
            q[j] += v * W[base + j]
            c[j] += v * W[base + M + j]
    q = [min(1.0, max(0.0, x)) for x in q]
    c = [max(0.0, math.exp(x) - 1e-7) for x in c]
    if lam is None:
        lam = meta["lambda_quality"] if mode == "quality" else meta["lambda_balanced"]
    score = [q[j] - lam * c[j] for j in range(M)]
    best = max(range(M), key=score.__getitem__)
    return {"model": meta["models"][best], "lambda": lam,
            "predicted": {m: {"quality": round(q[j], 4), "cost_usd": c[j]} for j, m in enumerate(meta["models"])}}


def lambda_handler(event, context):
    t0 = time.perf_counter()
    cold = _W is None
    try:
        body = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            import base64; body = base64.b64decode(body).decode()
        req = json.loads(body) if isinstance(body, str) else body
        prompt = req.get("prompt", "")
        if not prompt:
            return {"statusCode": 400, "body": json.dumps({"error": "prompt is required"})}
        out = route(prompt, req.get("mode", "balanced"), req.get("lambda"))
        out["router_ms"] = round((time.perf_counter() - t0) * 1000, 3)
        out["cold_start"] = cold
        print(json.dumps({"metric": "route", "model": out["model"], "router_ms": out["router_ms"], "cold": cold}))
        return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(out)}
    except Exception as e:  # keep the API responsive
        return {"statusCode": 500, "body": json.dumps({"error": str(e)})}
