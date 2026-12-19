# AWS run 20261219T093708Z (19 Dec 2026, us-east-1, account 2111-2577-9493)

Full deployment with `bash deploy/run_all.sh` in AWS CloudShell (CloudFormation stack `cs489-router`, 40 resources).
Values below are copied from the run's CloudShell output; the raw JSON files were written to
`s3://cs489-router-211125779493-us-east-1/results/20261219T093708Z/`, which the AWS Academy sandbox deleted at session end.
Console screenshots of this run are in the submission zip (`evidence/run_20261219/`).

## Router quality and cost (test split, 5,470 prompts) - identical to run 20261212T170337Z
| Approach | Quality | Cost per 1k queries ($) |
|---|---|---|
| Always-large (GPT-4) | 0.7796 | 3.298 |
| Always-small (Mistral-7B) | 0.3129 | 0.046 |
| Random router (mean of 20 seeds) | 0.5197 | 0.825 |
| Proposed: quality mode | 0.7834 | 2.840 |
| Proposed: balanced | 0.7793 | 1.979 |
| Oracle (upper bound) | 0.9099 | 0.241 |

AIQ: router 0.7604, small/large mix 0.5463, best single-model frontier 0.6551.
EC2 job (t3.medium, private subnet): setup 123 s, preprocessing 7 s, training + evaluation 223 s.

## Serving (`deploy/loadtest.py`, 400 sequential requests, then 200 per concurrency level)
| Path | p50 (ms) | p95 (ms) | first call (ms) | 1 / 2 / 4 / 8 clients (req/s) | router cost per 1k ($) |
|---|---|---|---|---|---|
| ALB + 2 x t3.micro | 6.93 | 12.18 | 20.9 | 134.1 / 257.7 / 428.7 / 460.6 | 0.000031 |
| Lambda (512 MB) | 31.67 | 39.93 | 1676.1 | 33.1 / 46.5 / 107.7 / 114.7 | 0.00022 |

## Auto Scaling under load (`deploy/soak.py`, 24 clients, 10 minutes, 192,528 requests)
| t (s) | req/s | p50 (ms) | desired | instances serving |
|---|---|---|---|---|
| 30 | 366.3 | 32.9 | 2 | 2 |
| 159 | 397.8 | 32.4 | 2 | 2 |
| 323 | 365.7 | 32.1 | 2 | 2 |
| 356 | 370.9 | 32.5 | 4 | 2 |
| 451 | 402.0 | 19.0 | 4 | 4 |
| 517 | 410.3 | 15.1 | 4 | 4 |

The target-tracking alarm fired at 09:54:51 UTC (about 5.5 minutes into the load) and raised desired capacity from 2 to 4.
ALB: 193,734 requests, 3 ELB 5xx, 0 target 5xx. Client side: 682 failed requests (0.35%), time-outs in the single
CloudShell load generator; its last minute was slowed by the CloudShell environment itself.
