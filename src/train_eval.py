"""Step 2 – train the cost-aware router and compare it with the baselines.

Proposed router (CARROT-style plug-in rule, Somerstep et al. 2025):
    for query x and model m, predict quality q_m(x) and cost c_m(x), then
    route to  argmax_m  q_m(x) - lambda * c_m(x)
q_m: multi-output ridge regression on hashed text features.
c_m: multi-output ridge regression on log(cost).
lambda is chosen on the validation split only; the test split is used once.

Outputs (in --out): metrics.json, curve_*.csv, figures, router_weights.bin,
router_meta.json (the artifact served by AWS Lambda).
"""
import argparse, gzip, json, os, time, platform
import numpy as np
import scipy.sparse as sp
import sklearn
from sklearn.linear_model import Ridge
from features import featurize, N_BUCKETS

SEED = 42
BIG = "gpt-4-1106-preview"
SMALL = "mistralai/mistral-7b-chat"


def load(path):
    rows = [json.loads(l) for l in gzip.open(path, "rt", encoding="utf-8")]
    return rows


def to_matrix(rows):
    data, ind, ptr = [], [], [0]
    for r in rows:
        f = featurize(r["prompt"])
        ind.extend(f.keys()); data.extend(f.values()); ptr.append(len(ind))
    X = sp.csr_matrix((np.array(data, np.float32), np.array(ind), np.array(ptr)),
                      shape=(len(rows), N_BUCKETS))
    P = np.array([r["perf"] for r in rows], float)
    C = np.array([r["cost"] for r in rows], float)
    return X, P, C


def evaluate(choice, P, C):
    i = np.arange(len(choice))
    return float(P[i, choice].mean()), float(C[i, choice].sum())


def sweep(qhat, chat, P, C, lambdas):
    out = []
    for lam in lambdas:
        ch = np.argmax(qhat - lam * chat, axis=1)
        q, c = evaluate(ch, P, C)
        out.append((lam, q, c))
    return out


def hull_auc(points, cmin, cmax):
    """Area under the non-decreasing quality-vs-cost frontier, normalised by
    the cost range (RouterBench AIQ)."""
    pts = sorted(points)
    xs, ys, best = [], [], -1
    for c, q in pts:
        best = max(best, q); xs.append(c); ys.append(best)
    grid = np.linspace(cmin, cmax, 400)
    yi = np.interp(grid, xs, ys, left=np.nan, right=ys[-1])
    yi = np.nan_to_num(yi, nan=0.0)
    return float((np.trapezoid(yi, grid) if hasattr(np, "trapezoid") else np.trapz(yi, grid)) / (cmax - cmin))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="../data/processed")
    ap.add_argument("--out", default="../results")
    ap.add_argument("--alphas", default="3,10,30,100",
                    help="ridge regularisation grid, selected on the validation split")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    meta = json.load(open(f"{a.data}/meta.json"))
    models = meta["models"]; M = len(models)
    ib, ism = models.index(BIG), models.index(SMALL)
    timings = {}

    t = time.perf_counter()
    Xtr, Ptr, Ctr = to_matrix(load(f"{a.data}/train.jsonl.gz"))
    Xva, Pva, Cva = to_matrix(load(f"{a.data}/val.jsonl.gz"))
    Xte, Pte, Cte = to_matrix(load(f"{a.data}/test.jsonl.gz"))
    timings["featurize_s"] = time.perf_counter() - t

    lambdas = np.concatenate([[0.0], np.logspace(0, 5, 60)])
    big_va = Pva[:, ib].mean()
    t = time.perf_counter()
    cmod = Ridge(alpha=1.0, solver="sparse_cg", random_state=SEED).fit(Xtr, np.log(Ctr + 1e-7))
    cva_tmp = np.exp(cmod.predict(Xva))
    alpha_search, best = [], None
    for al in [float(x) for x in a.alphas.split(",")]:
        q = Ridge(alpha=al, solver="sparse_cg", random_state=SEED).fit(Xtr, Ptr)
        sv_al = sweep(np.clip(q.predict(Xva), 0, 1), cva_tmp, Pva, Cva, lambdas)
        feas = [r for r in sv_al if r[1] >= big_va]
        # criterion: lowest validation cost that reaches GPT-4 validation quality
        key = (min(r[2] for r in feas) if feas else float("inf"), -max(r[1] for r in sv_al))
        alpha_search.append({"alpha": al, "val_best_quality": max(r[1] for r in sv_al),
                             "val_cost_at_gpt4_quality": key[0] if feas else None})
        if best is None or key < best[0]:
            best = (key, al, q)
    alpha, qmod = best[1], best[2]
    timings["train_s"] = time.perf_counter() - t

    def predict(X):
        q = np.clip(qmod.predict(X), 0, 1)
        c = np.exp(cmod.predict(X)) - 1e-7
        return q, np.maximum(c, 0)

    t = time.perf_counter()
    qva, cva = predict(Xva); qte, cte = predict(Xte)
    timings["batch_predict_test_s"] = time.perf_counter() - t
    timings["batch_predict_per_query_ms"] = 1000 * timings["batch_predict_test_s"] / (len(Pva) + len(Pte))

    # predictor quality on test
    pred_metrics = {
        "quality_mae": float(np.abs(qte - Pte).mean()),
        "cost_mape": float(np.median(np.abs(cte - Cte) / (Cte + 1e-9))),
    }

    sv = sweep(qva, cva, Pva, Cva, lambdas)
    # operating points chosen on VALIDATION only
    lam_quality = max(sv, key=lambda r: (r[1], -r[2]))[0]
    feas = [r for r in sv if r[1] >= big_va]
    lam_bal = min(feas, key=lambda r: r[2])[0] if feas else lam_quality

    rng = np.random.default_rng(SEED)
    n = len(Pte); idx = np.arange(n)
    res = {}
    for name, m in (("Always-large (GPT-4)", ib), ("Always-small (Mistral-7B)", ism)):
        res[name] = evaluate(np.full(n, m), Pte, Cte)
    rq = [evaluate(rng.integers(0, M, n), Pte, Cte) for _ in range(20)]
    res["Random router (mean of 20 seeds)"] = (float(np.mean([r[0] for r in rq])), float(np.mean([r[1] for r in rq])))
    for lab, lam in (("Proposed: cost-aware router (quality mode)", lam_quality),
                     ("Proposed: cost-aware router (balanced)", lam_bal)):
        res[lab] = evaluate(np.argmax(qte - lam * cte, 1), Pte, Cte)
    res["Oracle (upper bound)"] = evaluate(np.argmax(Pte - 1e-6 * Cte, 1), Pte, Cte)

    # curves on test
    st = sweep(qte, cte, Pte, Cte, lambdas)
    single = [(float(Cte[:, m].sum()), float(Pte[:, m].mean())) for m in range(M)]
    cmin, cmax = min(s[0] for s in single), max(s[0] for s in single)
    aiq_router = hull_auc([(c, q) for _, q, c in st] + [single[ism]], cmin, cmax)
    # baseline curve: random mixing between always-small and always-large
    mix = [(single[ism][0] * (1 - p) + single[ib][0] * p, single[ism][1] * (1 - p) + single[ib][1] * p)
           for p in np.linspace(0, 1, 21)]
    aiq_mix = hull_auc(mix, cmin, cmax)
    aiq_single = hull_auc(single, cmin, cmax)

    with open(f"{a.out}/curve_router_test.csv", "w") as f:
        f.write("lambda,quality,total_cost_usd\n")
        for lam, q, c in st: f.write(f"{lam},{q},{c}\n")
    with open(f"{a.out}/single_models_test.csv", "w") as f:
        f.write("model,quality,total_cost_usd\n")
        for m in range(M): f.write(f"{models[m]},{single[m][1]},{single[m][0]}\n")

    # model share of the balanced router
    ch = np.argmax(qte - lam_bal * cte, 1)
    share = {models[m]: float((ch == m).mean()) for m in range(M)}

    out = {
        "n_test": n, "n_train": Xtr.shape[0], "n_val": Xva.shape[0],
        "lambda_quality_mode": float(lam_quality), "lambda_balanced": float(lam_bal),
        "results_test": {k: {"quality": v[0], "total_cost_usd": v[1],
                             "cost_per_1k_queries_usd": v[1] / n * 1000} for k, v in res.items()},
        "aiq": {"proposed_router": aiq_router, "small_large_mixing_baseline": aiq_mix,
                "best_single_model_frontier": aiq_single},
        "predictor_metrics_test": pred_metrics, "balanced_model_share": share,
        "timings": timings,
        "env": {"python": platform.python_version(), "numpy": np.__version__,
                "scipy": sp.__name__ and __import__("scipy").__version__,
                "sklearn": sklearn.__version__, "machine": platform.machine(),
                "node": platform.node(), "seed": SEED, "alpha_selected": alpha},
        "alpha_search_val": alpha_search,
    }
    json.dump(out, open(f"{a.out}/metrics.json", "w"), indent=2)
    print(json.dumps(out, indent=2))

    # router artifact for Lambda: [bucket][2*M] float32 + intercepts
    W = np.hstack([qmod.coef_.T, cmod.coef_.T]).astype(np.float32)  # (N_BUCKETS, 2M)
    W.tofile(f"{a.out}/router_weights.bin")
    json.dump({"models": models, "n_buckets": N_BUCKETS,
               "q_intercept": qmod.intercept_.tolist(), "c_intercept": cmod.intercept_.tolist(),
               "lambda_balanced": float(lam_bal), "lambda_quality": float(lam_quality),
               "alpha": alpha},
              open(f"{a.out}/router_meta.json", "w"), indent=2)

    try:
        import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(6.4, 4.2))
        ax.plot([c * 1000 / n for _, _, c in st], [q for _, q, _ in st], "-", color="#1f77b4", lw=2, label="Proposed cost-aware router (λ sweep)")
        ax.plot([c * 1000 / n for c, _ in mix], [q for _, q in mix], "--", color="#7f7f7f", label="Baseline: random small/large mix")
        for m in range(M):
            ax.scatter(single[m][0] * 1000 / n, single[m][1], s=18, color="#d62728" if m in (ib, ism) else "#bbbbbb", zorder=3)
        ax.annotate("GPT-4", (single[ib][0] * 1000 / n, single[ib][1]), textcoords="offset points", xytext=(-38, 4), fontsize=8)
        ax.annotate("Mistral-7B", (single[ism][0] * 1000 / n, single[ism][1]), textcoords="offset points", xytext=(4, -10), fontsize=8)
        ax.set_xscale("log"); ax.set_xlabel("Inference cost per 1,000 queries (USD, log scale)")
        ax.set_ylabel("Mean response quality (test set)"); ax.grid(alpha=.3); ax.legend(fontsize=8, loc="lower right")
        fig.tight_layout(); fig.savefig(f"{a.out}/fig_quality_cost.png", dpi=200)
    except Exception as e:
        print("plot skipped:", e)


if __name__ == "__main__":
    main()
