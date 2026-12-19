# Cost-Aware Query Routing Across LLMs for Cloud Inference Services (CS489)

For each incoming prompt, a lightweight router predicts how well each of 11 LLMs would answer it and what it would cost,
then sends it to the model with the best quality − λ·cost trade-off. Data: RouterBench (36,497 prompts × 11 LLMs with
recorded quality and cost). Everything runs on AWS; nothing runs on a laptop.

Team: Mohamed Ramadan Sobhi (246813) · Yasmin Hamada (247057) — MSA University, CS489 Cloud Computing, Dr. Rabab Nabawy. Project 57, Lab C1.

## Architecture (built by `cfn/stack.yaml`; main deployment in our own AWS account, eu-north-1)
- **VPC 10.0.0.0/16 across 2 Availability Zones**: public subnets 10.0.0.0/24 and 10.0.2.0/24 (ALB, NAT gateway),
  private subnets 10.0.1.0/24 and 10.0.3.0/24 (all EC2 instances and Fargate tasks). Internet gateway for the public subnets;
  NAT gateway for outbound package installs from the private subnets; S3 gateway endpoint so S3 traffic never leaves the VPC.
- **Security groups**: ALB allows only TCP 80 from the internet; router instances and Fargate tasks allow only TCP 8080 from the
  ALB's security group; the training instance has no inbound rules. No SSH is open anywhere.
- **S3** `cs489-router-<account>-<region>`: versioned, SSE-S3 encrypted, Block Public Access on, lifecycle rules
  (old versions expire after 30 days; `raw/` moves to Standard-IA after 30 days because it is read once per training run).
  Layout: `raw/` `processed/` `code/` `models/router/` `results/<run>/`.
- **EC2 training job** (m7i-flex.large, Amazon Linux 2023, private subnet, own instance profile `cs489-trainer-profile`, key pair
  attached but no SSH, 16 GB encrypted gp3 EBS, user data `deploy/ec2_job.sh`): preprocess, train, evaluate, write to S3,
  then self-terminate. (`INSTANCE=` overrides the type; free-plan accounts only allow free-tier types.)
- **EC2 Auto Scaling group** `cs489-router-asg` (launch template, t3.micro, 2–4 instances in both private subnets) behind the
  **Application Load Balancer** `cs489-router-alb`; target tracking on ALB requests per target.
- **Containers**: `app/Dockerfile` packages the same router; the image is built in CloudShell and pushed to **Amazon ECR**
  (`cs489-router`, scan on push). An **ECS Fargate** service `cs489-router-fargate` (cluster `cs489-router-cluster`,
  2 tasks of 0.25 vCPU / 0.5 GB in the private subnets) sits behind the same ALB on path `/fargate/*`.
- **AWS Lambda** `cs489-llm-router` + Function URL: the same router code, serverless, with its own role.
- **CloudWatch**: dashboard `cs489-router`, log groups `/cs489/router-app`, `/cs489/router-fargate`, `/cs489/trainer`,
  `/aws/lambda/cs489-llm-router`, alarms on 5xx, unhealthy hosts, p95 latency and Lambda errors (SNS topic `cs489-router-alarms`).
- **IAM and least privilege** (`IamMode=own`, the default):
  - One IAM user per member: `cs489-mohamed-246813` and `cs489-yasmin-247057`, each with `ReadOnlyAccess` plus an inline
    `cs489-project-operator` policy scoped to this stack, the `code/` and `results/` prefixes, and scaling actions.
    (Our AWS Organization's service control policy denies `iam:CreateGroup`, so the policy is attached to each user directly.)
    Console passwords and MFA are set by each member; no access keys exist.
  - Five service roles, each with an inline least-privilege policy: `cs489-trainer-role` (read `raw/`, `code/`; write
    `processed/`, `models/`, `results/`; its own log group), `cs489-app-role` (read the model and app code; its own log group),
    `cs489-lambda-role` (read `models/router/*`; its own log group), `cs489-ecs-execution-role` (pull from our ECR repository
    only; write the Fargate log group), `cs489-ecs-task-role` (read `models/router/*`).
  - A second layer: the **S3 gateway endpoint policy** lets anything in the VPC reach only our bucket (plus the read-only
    Amazon Linux package and ECR layer buckets), and the **bucket policy** denies non-TLS requests and other accounts.
  - In the AWS Academy sandbox, `IamMode=lab` uses `LabRole`/`LabInstanceProfile` instead, because the sandbox denies
    `iam:CreateUser`, `iam:CreateRole`, `ecr:CreateRepository` and `ecs:CreateCluster` (tested).

## Layout
- `cfn/stack.yaml` – CloudFormation template for the whole stack (two phases via `DeployApp`)
- `src/features.py` – hashed text features (shared by training, EC2 server and Lambda)
- `src/prepare_data.py` – cleaning, de-duplication, stratified 70/15/15 split (seed 42)
- `src/train_eval.py` – baselines + proposed router, λ/α tuned on validation, metrics and model files
- `deploy/ec2_job.sh` – EC2 user data for the training job
- `app/server.py` – router web server for the Auto Scaling group (wraps `lambda_router/handler.py`)
- `app/Dockerfile` – container image of the same server (ECR / ECS Fargate)
- `lambda_router/` – Lambda handler (standard library + boto3)
- `deploy/run_all.sh` – end-to-end deployment and every experiment
- `deploy/experiments.sh` – re-runs only the experiments against an existing stack
- `deploy/loadtest.py` – latency, throughput (1/2/4/8 clients) and serving cost
- `deploy/soak.py` – sustained load on the ALB while recording the Auto Scaling group's capacity

## Reproduce everything (AWS CloudShell, any region, about 35 minutes)
```bash
git clone https://github.com/moramadan01/cost-aware-llm-router && cd cost-aware-llm-router
bash deploy/run_all.sh                     # own IAM roles + ECR/Fargate; IAM_MODE=lab for the AWS Academy sandbox
# INSTANCE=m7i-flex.large for free-plan accounts; SOAK_SECONDS=600 runs the 10-minute scaling test
```
Each result and the command that produces it:

| Result | Produced by | File in `s3://<bucket>/results/<run>/` |
|---|---|---|
| Baselines vs. router table, quality–cost curve, AIQ | `src/train_eval.py` on EC2 (step 3) | `metrics.json`, `curve_router_test.csv`, `single_models_test.csv` |
| EC2 job timings | `deploy/ec2_job.sh` | `job_timing.json`, `ec2_job.log` |
| Lambda latency / throughput / cost | `deploy/loadtest.py --url $FUNCTION_URL` | `loadtest_lambda.json` |
| ALB + EC2 latency / throughput / cost | `deploy/loadtest.py --url $ALB/route --cost ec2` | `loadtest_alb.json` |
| ALB + Fargate latency / throughput / cost | `deploy/loadtest.py --url $ALB/fargate/route --cost fargate` | `loadtest_fargate.json` |
| Auto Scaling under load | `deploy/soak.py --url $ALB/route --asg cs489-router-asg` | `soak_alb.json`, `asg_activities.json` |

Call the router:
```bash
curl -X POST "$ALB_URL/route" -H 'Content-Type: application/json' -d '{"prompt": "Solve 12*17 and explain", "mode": "balanced"}'
curl -X POST "$FUNCTION_URL"  -H 'Content-Type: application/json' -d '{"prompt": "Solve 12*17 and explain"}'
```
`mode`: `balanced` (match GPT-4 quality at the lowest cost) or `quality`; or pass `"lambda": <float>`.

Clean up: `aws cloudformation delete-stack --stack-name cs489-router` (the bucket is retained; empty it first to delete it).
The running stack costs roughly $0.15 per hour (NAT gateway, ALB, 2 EC2 instances, 2 Fargate tasks).

## Results (test split, 5,470 prompts; identical in all four runs: 20261212T170337Z, 20261219T093708Z, 20261219T165959Z, 20261219T173736Z)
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

Final deployment in our own AWS account (eu-north-1, run 20261219T173736Z, own IAM roles and users, containers enabled;
details in `results/aws_run_20261219T173736Z/summary.md`):

| Serving path | p50 latency | p95 latency | Throughput (1 / 2 / 4 / 8 clients, req/s) | Router cost per 1k queries |
|---|---|---|---|---|
| ALB + Auto Scaling group (2 x t3.micro) | 7.8 ms | 13.3 ms | 122 / 235 / 417 / 463 | $0.00003 |
| ALB + ECS Fargate (2 tasks, 0.25 vCPU / 0.5 GB) | 6.2 ms | 11.8 ms | 139 / 160 / 156 / 90 | $0.0001 |
| Lambda + Function URL (512 MB) | 23.2 ms | 38.7 ms | 42 / 81 / 106 / 61* | $0.0002 |

\* the new account allows 10 concurrent Lambda executions; the Function URL answered HTTP 429 and the client retried 145 requests.
Under sustained load the target-tracking alarm scaled the Auto Scaling group from 2 to 4 instances (first at 17:51 UTC; again in the
8-minute soak with 16 clients: 159,263 requests, desired 2 -> 4 after ~5.5 min, median 26 ms -> 21 ms).


Reproducibility: seed 42 for the split and the random baseline; λ and the ridge α are chosen on validation only;
the test split is used once. Library versions and timings are written to `metrics.json` and `job_timing.json`.
