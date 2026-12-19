# AWS run 20261219T165959Z (19 Dec 2026, 19:00 Cairo, us-east-1) - security-hardened stack

Same pipeline as run 20261219T093708Z, redeployed from scratch (`SOAK_SECONDS=0 bash deploy/run_all.sh`) after adding:
- S3 gateway endpoint policy (inside the VPC only our bucket, plus read-only Amazon Linux package and ECR layer buckets),
- bucket policy (deny non-TLS requests and principals outside the account),
- `app/Dockerfile` built in CloudShell (pushing to ECR / running on ECS is denied in this sandbox).

Training ran in the private subnet through the restricted endpoint without errors.

Test-set results: identical to both earlier runs (balanced 0.7793 at $1.979 per 1k; GPT-4 0.7796 at $3.298; AIQ 0.7604).

| Path | p50 (ms) | p95 (ms) | 1 / 2 / 4 / 8 clients (req/s) |
|---|---|---|---|
| ALB + 2 x t3.micro | 6.5 | 11.4 | 135.7 / 264.0 / 429.8 / 499.5 |
| Lambda | 33.3 | 47.0 | 32.5 / ... / ... / 105.3 |

Sandbox checks in this session (AccessDenied): iam:CreateUser, iam:CreateRole, iam:CreatePolicy, iam:PutRolePolicy,
ecs:CreateCluster, ecr:CreateRepository.
