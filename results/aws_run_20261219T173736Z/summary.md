# Run 20261219T173736Z – our own AWS account, eu-north-1 (final deployment)

Deployed from scratch with `INSTANCE=m7i-flex.large bash deploy/run_all.sh` (IamMode=own, containers enabled);
experiments re-run with `RUN=20261219T173736Z SOAK_SECONDS=480 SOAK_WORKERS=16 bash deploy/experiments.sh`
after the first attempt stopped on Lambda HTTP 429 (account limit: 10 concurrent executions).

Resources created by CloudFormation (57): VPC in 2 AZs, ALB, Auto Scaling group, ECR repository `cs489-router`,
ECS cluster `cs489-router-cluster` with Fargate service `cs489-router-fargate` (2 tasks), Lambda `cs489-llm-router`,
IAM users `cs489-mohamed-246813` and `cs489-yasmin-247057`, roles `cs489-trainer-role`, `cs489-app-role`,
`cs489-lambda-role`, `cs489-ecs-execution-role`, `cs489-ecs-task-role`, CloudWatch dashboard and alarms.

## Router (test split) – identical to the sandbox runs
| Approach | Quality | Cost per 1k queries |
|---|---|---|
| Always GPT-4 | 0.7796 | $3.298 |
| Always Mistral-7B | 0.3129 | $0.046 |
| Random | 0.5197 | $0.825 |
| Router – Balanced | 0.7793 | $1.979 |
| Router – Quality mode | 0.7834 | $2.840 |
| Oracle | 0.9099 | $0.241 |

AIQ: router 0.7604, small/large mix 0.5463, best single models 0.6551.
Training job (m7i-flex.large): setup 45 s, preprocessing 4 s, training + evaluation 108 s.

## Serving
| Path | p50 | p95 | req/s at 1 / 2 / 4 / 8 clients | Router cost per 1k |
|---|---|---|---|---|
| ALB + ASG (2 x t3.micro) | 7.8 ms | 13.3 ms | 122 / 235 / 417 / 463 | $0.00003 |
| ALB + ECS Fargate (2 x 0.25 vCPU) | 6.2 ms | 11.8 ms | 139 / 160 / 156 / 90 | $0.0001 |
| Lambda + Function URL (512 MB) | 23.2 ms | 38.7 ms | 42 / 81 / 106 / 61 | $0.0002 |

Lambda: 145 requests got HTTP 429 (concurrency limit 10) and were retried by the client.

## Auto Scaling
17:51:23 UTC: target-tracking alarm `TargetTracking-cs489-router-asg-AlarmHigh` changed desired capacity 2 -> 4;
both instances in service at 17:53:39. After resetting to 2, the 8-minute soak (16 clients, 159,263 requests, ~400 req/s) raised desired capacity to 4 again
after ~5.5 min; 4 instances served from ~6.7 min and median latency fell from ~26 ms to ~21 ms.
