# Cost-Aware Query Routing Across LLMs for Cloud Inference Services (CS489)

For each incoming prompt, a lightweight router predicts how well each of 11 LLMs would answer it and what it would cost,
then sends it to the model with the best quality − λ·cost trade-off. Data: RouterBench (36,497 prompts × 11 LLMs with
recorded quality and cost). Everything runs on AWS; nothing runs on a laptop.

Team: Mohamed Ramadan Sobhi (246813) · Yasmin Hamada (247057) — MSA University, CS489 Cloud Computing, Dr. Rabab Nabawy. Project 57, Lab C1.

## Architecture (us-east-1, built by `cfn/stack.yaml`)
- **VPC 10.0.0.0/16 across 2 Availability Zones**: public subnets 10.0.0.0/24 and 10.0.2.0/24 (ALB, NAT gateway),
  private subnets 10.0.1.0/24 and 10.0.3.0/24 (all EC2 instances). Internet gateway for the public subnets; NAT gateway
  for outbound package installs from the private subnets; S3 gateway endpoint so S3 traffic never leaves the VPC.
- **Security groups**: ALB allows only TCP 80 from the internet; router instances allow only TCP 8080 from the ALB's
  security group; the training instance has no inbound rules. No SSH is open anywhere.
- **S3** `cs489-router-<account>-us-east-1`: versioned, SSE-S3 encrypted, Block Public Access on, lifecycle rules
  (old versions expire after 30 days; `raw/` moves to Standard-IA after 30 days because it is read once per training run).
  Layout: `raw/` `processed/` `code/` `models/router/` `results/<run>/`.
- **EC2 training job** (t3.medium, Amazon Linux 2023, private subnet, LabInstanceProfile, key pair attached but no SSH,
  16 GB encrypted gp3 EBS, user data `deploy/ec2_job.sh`): preprocess, train, evaluate, write to S3, then self-terminate.
- **EC2 Auto Scaling group** `cs489-router-asg` (launch template, t3.micro, 2–4 instances in both private subnets) behind the
  **Application Load Balancer** `cs489-router-alb`; target tracking on ALB requests per target.
- **AWS Lambda** `cs489-llm-router` + Function URL: the same router code, serverless.
- **CloudWatch**: dashboard `cs489-router`, log groups `/cs489/router-app`, `/cs489/trainer`, `/aws/lambda/cs489-llm-router`,
  alarms on 5xx, unhealthy hosts, p95 latency and Lambda errors (SNS topic `cs489-router-alarms`).
- **IAM and access control**: EC2 uses the instance profile `LabInstanceProfile`, Lambda uses the role `LabRole`; all calls use
  temporary role credentials and there are no access keys in the code or this repository. Least privilege is enforced with the
  controls the sandbox allows: the **S3 gateway endpoint policy** lets anything inside the VPC reach only our bucket (plus the
  read-only Amazon Linux package and ECR layer buckets); the **bucket policy** denies non-TLS requests and any principal outside
  this account; security groups open only the needed ports. Each team member works under their own AWS Academy federated
  identity (`voclabs/user…=<student e-mail>`), so CloudTrail attributes every action to a person. The AWS Academy sandbox denies
  `iam:CreateUser`, `iam:CreateRole`, `iam:CreatePolicy` and `iam:PutRolePolicy` (tested, screenshots in the submission), so
  per-member IAM users and a dedicated Lambda role cannot be created there; the least-privilege policy we would attach in a
  normal account is `cfn/least_privilege_policy.json`.
- **Containers (optional)**: `app/Dockerfile` packages the same router; with `EnableContainers=true` the template adds an ECR
  repository and an ECS Fargate service behind the ALB (path `/fargate/*`). Run with `CONTAINERS=1 bash deploy/run_all.sh` in an
  account that allows ECR and ECS; the Cloud Foundations sandbox denies `ecr:CreateRepository` and `ecs:CreateCluster`.
  The AWS Academy sandbox does not allow creating roles, users or policies, so a least-privilege policy is documented in
  `cfn/least_privilege_policy.json` but cannot be attached there.

## Layout
- `cfn/stack.yaml` – CloudFormation template for the whole stack (two phases via `DeployApp`)
- `src/features.py` – hashed text features (shared by training, EC2 server and Lambda)
- `src/prepare_data.py` – cleaning, de-duplication, stratified 70/15/15 split (seed 42)
- `src/train_eval.py` – baselines + proposed router, λ/α tuned on validation, metrics and model files
- `deploy/ec2_job.sh` – EC2 user data for the training job
- `app/server.py` – router web server for the Auto Scaling group (wraps `lambda_router/handler.py`)
- `app/Dockerfile` – container image of the same server (ECR / ECS Fargate, optional)
- `lambda_router/` – Lambda handler (standard library + boto3)
- `deploy/run_all.sh` – end-to-end deployment and every experiment
- `deploy/loadtest.py` – latency, throughput (1/2/4/8 clients) and serving cost
- `deploy/soak.py` – sustained load on the ALB while recording the Auto Scaling group's capacity

## Reproduce everything (AWS CloudShell, us-east-1, about 30 minutes)
```bash
git clone https://github.com/moramadan01/cost-aware-llm-router && cd cost-aware-llm-router
bash deploy/run_all.sh                     # SOAK_SECONDS=600 by default; RETRAIN=1 forces a new training run
```
Each result and the command that produces it:

| Result | Produced by | File in `s3://<bucket>/results/<run>/` |
|---|---|---|
| Baselines vs. router table, quality–cost curve, AIQ | `src/train_eval.py` on EC2 (step 3) | `metrics.json`, `curve_router_test.csv`, `single_models_test.csv` |
| EC2 job timings | `deploy/ec2_job.sh` | `job_timing.json`, `ec2_job.log` |
| Lambda latency / throughput / cost | `deploy/loadtest.py --url $FUNCTION_URL` | `loadtest_lambda.json` |
| ALB + EC2 latency / throughput / cost | `deploy/loadtest.py --url $ALB/route --cost ec2` | `loadtest_alb.json` |
| Auto Scaling under load | `deploy/soak.py --url $ALB/route --asg cs489-router-asg` | `soak_alb.json`, `asg_activities.json` |

Call the router:
```bash
curl -X POST "$ALB_URL/route" -H 'Content-Type: application/json' -d '{"prompt": "Solve 12*17 and explain", "mode": "balanced"}'
curl -X POST "$FUNCTION_URL"  -H 'Content-Type: application/json' -d '{"prompt": "Solve 12*17 and explain"}'
```
`mode`: `balanced` (match GPT-4 quality at the lowest cost) or `quality`; or pass `"lambda": <float>`.

Clean up: `aws cloudformation delete-stack --stack-name cs489-router` (the bucket is retained; empty it first to delete it).

## Results (test split, 5,470 prompts; identical in runs 20261212T170337Z and 20261219T093708Z)
| Approach | Quality | Cost per 1k queries |
|---|---|---|
| Always GPT-4 | 0.780 | $3.30 |
| Always Mistral-7B | 0.313 | $0.05 |
| Random router | 0.520 | $0.83 |
| **Router – Balanced** | **0.779** | **$1.98 (−40%)** |
| **Router – Quality mode** | **0.783** | **$2.84 (−14%)** |
| Oracle (upper bound) | 0.910 | $0.24 |

Cloud performance (run 20261219T093708Z, details in `results/aws_run_20261219T093708Z/summary.md`):

| Serving path | p50 latency | p95 latency | Throughput, 8 clients | Router cost per 1k queries |
|---|---|---|---|---|
| ALB + Auto Scaling group (2 x t3.micro) | 6.9 ms | 12.2 ms | 461 req/s | $0.00003 |
| Lambda + Function URL (512 MB) | 31.7 ms | 39.9 ms | 115 req/s | $0.0002 |

Under 24 concurrent clients for 10 minutes, the Auto Scaling group grew from 2 to 4 instances and median latency fell from 32 ms to 15 ms.

Reproducibility: seed 42 for the split and the random baseline; λ and the ridge α are chosen on validation only;
the test split is used once. Library versions and timings are written to `metrics.json` and `job_timing.json`.
