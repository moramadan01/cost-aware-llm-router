# Cost-Aware Query Routing Across LLMs for Cloud Inference Services (CS489 – Phase 2)

For each incoming prompt, a lightweight router predicts how well each of 11 LLMs would
answer it and what it would cost, then sends it to the model with the best
quality − λ·cost trade-off. Routing uses the RouterBench dataset (36,497 prompts × 11 LLMs
with recorded quality and cost). The router is served on AWS as a Lambda function behind
a Lambda Function URL (HTTPS endpoint).

## Architecture (AWS, us-east-1)
- **Amazon S3**: `raw/` (RouterBench pickle), `processed/` (train/val/test JSONL), `models/router/` (router weights), `results/` (metrics, logs)
- **Amazon EC2 job** (t3.medium, Amazon Linux 2023, LabInstanceProfile; self-terminates): preprocessing, training, λ/α selection on the validation split, test evaluation
- **AWS Lambda** (Python 3.12, 512 MB) with a **Lambda Function URL**: `POST` → routing decision
- **Amazon CloudWatch**: Lambda duration/invocations and logs

## Layout
```
src/features.py       dependency-free hashed text features (shared by training and Lambda)
src/prepare_data.py   cleaning, de-duplication, stratified 70/15/15 split (seed 42)
src/train_eval.py     baselines + proposed router, λ/α tuned on validation, metrics and router artifact
deploy/ec2_job.sh     EC2 user-data: install libs, run the two steps above, upload to S3, terminate
lambda_router/        Lambda handler (standard library + boto3 only)
deploy/run_all.sh     end-to-end deployment and experiments (run in AWS CloudShell)
deploy/loadtest.py    latency / throughput / router-cost measurement
```

## Run on AWS
In AWS CloudShell (us-east-1), from the repository root:
```bash
bash deploy/run_all.sh          # uses the LabRole IAM role; set ROLE_ARN=... to use another
```
The script creates the private, encrypted S3 bucket `cs489-llm-router-<account-id>`, uploads the data,
runs the EC2 training job, deploys the Lambda + Function URL, runs the load test and stores everything
under `s3://cs489-llm-router-<account-id>/results/<timestamp>/`.

## Call the router
```bash
curl -X POST "$ROUTER_URL" -H 'Content-Type: application/json' \
     -d '{"prompt": "Solve 12*17 and explain", "mode": "balanced"}'
```
`mode`: `balanced` (match GPT-4 quality at the lowest cost) or `quality`; or pass `"lambda": <float>`.

## Reproducibility
Seed 42 for the split and the random baseline; λ and the ridge α are chosen on the validation split only;
the test split is used once. Library versions and timings are written to `results/metrics.json`.

## Results (AWS run 20261212T170337Z, 5,470 test prompts)
| Approach | Quality | Cost per 1k queries |
|---|---|---|
| Always GPT-4 | 0.780 | $3.30 |
| Always Mistral-7B | 0.313 | $0.05 |
| Random router | 0.520 | $0.83 |
| **Router – Balanced** | **0.779** | **$1.98 (−40%)** |
| **Router – Quality mode** | **0.783** | **$2.84 (−14%)** |
| Oracle (upper bound) | 0.910 | $0.24 |

Lambda: 1,200 requests, 0 errors, 28.9 ms median end-to-end latency, 116 req/s with 8 concurrent clients,
about $0.0003 per 1,000 routed queries. Raw outputs: `results/aws_run_20261212T170337Z/`.

## Team
Mohamed Ramadan Sobhi (246813) · Yasmin Hamada (247057) — MSA University, CS489 Cloud Computing, supervised by Dr. Rabab Nabawy.
