"""Step 1 – clean and split RouterBench (0-shot) into train/val/test.

Input : RouterBench pickle (local path or downloaded from S3 by the caller)
Output: data/processed/{train,val,test}.jsonl.gz + data/processed/meta.json
"""
import argparse, gzip, json, os
import numpy as np
import pandas as pd
from features import normalise_prompt

SEED = 42


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", required=True)
    ap.add_argument("--out", default="data/processed")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    df = pd.read_pickle(a.raw)
    models = [c for c in df.columns if "|" not in c and c not in
              ("sample_id", "prompt", "eval_name", "oracle_model_to_route_to")]
    n_raw = len(df)

    df["prompt"] = df["prompt"].map(normalise_prompt)
    perf = df[models].astype(float)
    cost = df[[m + "|total_cost" for m in models]].astype(float)
    cost.columns = models
    ok = perf.notna().all(axis=1) & cost.notna().all(axis=1) & (df["prompt"].str.strip() != "")
    df, perf, cost = df[ok], perf[ok], cost[ok]
    n_missing = int((~ok).sum())
    dup = df.duplicated(subset=["prompt", "eval_name"])
    df, perf, cost = df[~dup], perf[~dup], cost[~dup]
    n_dup = int(dup.sum())

    # stratified 70/15/15 split by source benchmark
    rng = np.random.default_rng(SEED)
    split = pd.Series("train", index=df.index)
    for _, idx in df.groupby("eval_name").groups.items():
        idx = np.array(idx); rng.shuffle(idx)
        n = len(idx); n_te = int(round(0.15 * n)); n_va = int(round(0.15 * n))
        split[idx[:n_te]] = "test"; split[idx[n_te:n_te + n_va]] = "val"

    counts = {}
    for s in ("train", "val", "test"):
        m = split == s
        counts[s] = int(m.sum())
        with gzip.open(f"{a.out}/{s}.jsonl.gz", "wt", encoding="utf-8") as f:
            for i in df.index[m]:
                f.write(json.dumps({
                    "id": df.at[i, "sample_id"], "eval": df.at[i, "eval_name"],
                    "prompt": df.at[i, "prompt"],
                    "perf": [round(float(x), 4) for x in perf.loc[i].values],
                    "cost": [float(x) for x in cost.loc[i].values]}, ensure_ascii=False) + "\n")

    meta = {"models": models, "n_raw": n_raw, "n_missing_dropped": n_missing,
            "n_duplicates_dropped": n_dup, "n_clean": int(len(df)), "split": counts,
            "n_benchmarks": int(df["eval_name"].nunique()), "seed": SEED,
            "mean_perf": dict(zip(models, perf.mean().round(4).tolist())),
            "mean_cost_usd": dict(zip(models, cost.mean().tolist())),
            "binary_perf_share": float(perf.isin([0, 1]).all(axis=1).mean())}
    json.dump(meta, open(f"{a.out}/meta.json", "w"), indent=2)
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    main()
