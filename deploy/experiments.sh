#!/usr/bin/env bash
# Re-run only the experiments ([5] of run_all.sh) against an existing cs489-router stack, e.g. after a time-out.
#   RUN=<run id of the training job> bash deploy/experiments.sh
set -euo pipefail
export AWS_DEFAULT_REGION=${AWS_DEFAULT_REGION:-${AWS_REGION:-us-east-1}}
STACK=${STACK:-cs489-router}; SOAK_SECONDS=${SOAK_SECONDS:-600}; RUN=${RUN:?set RUN}
cd "$(dirname "$0")/.."
out() { aws cloudformation describe-stacks --stack-name $STACK --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
BUCKET=$(out BucketName); ALB=$(out AlbUrl); FURL=$(out FunctionUrl); ASG=$(out AutoScalingGroup)
IMAGE=$(aws ecs describe-task-definition --task-definition cs489-router --query 'taskDefinition.containerDefinitions[0].image' --output text 2>/dev/null || true)
[ "$IMAGE" = "None" ] && IMAGE=""
KEY=$(aws ec2 describe-key-pairs --query 'KeyPairs[0].KeyName' --output text); IID=${IID:-reused}
mkdir -p $HOME/out/results && aws s3 sync "s3://$BUCKET/processed/" $HOME/out/processed/ --quiet
aws s3 sync "s3://$BUCKET/results/$RUN/" $HOME/out/results/ --quiet
echo "== [5] experiments"
python3 deploy/loadtest.py --url "$FURL" --test $HOME/out/processed/test.jsonl.gz --n 400 --out $HOME/out/results/loadtest_lambda.json > /dev/null
python3 deploy/loadtest.py --url "$ALB/route" --test $HOME/out/processed/test.jsonl.gz --n 400 --out $HOME/out/results/loadtest_alb.json --cost ec2 > /dev/null
[ -n "$IMAGE" ] && python3 deploy/loadtest.py --url "$ALB/fargate/route" --test $HOME/out/processed/test.jsonl.gz --n 400 --out $HOME/out/results/loadtest_fargate.json --cost fargate > /dev/null
[ "${SOAK_SECONDS}" -gt 0 ] && python3 deploy/soak.py --url "$ALB/route" --test $HOME/out/processed/test.jsonl.gz --asg $ASG --seconds $SOAK_SECONDS --workers ${SOAK_WORKERS:-24} --out $HOME/out/results/soak_alb.json
aws autoscaling describe-scaling-activities --auto-scaling-group-name $ASG --max-items 20 --output json > $HOME/out/results/asg_activities.json
aws cloudformation describe-stack-resources --stack-name $STACK --output json > $HOME/out/results/stack_resources.json
echo "{\"image\":\"$IMAGE\",\"alb_url\":\"$ALB\",\"function_url\":\"$FURL\",\"bucket\":\"$BUCKET\",\"asg\":\"$ASG\",\"trainer\":\"$IID\",\"key_pair\":\"$KEY\",\"run\":\"$RUN\",\"stack\":\"$STACK\"}" > $HOME/out/results/deployment.json
aws s3 sync $HOME/out/results "s3://$BUCKET/results/$RUN/" --quiet

python3 - <<'PY'
import json, os
R='$HOME/out/results/'
if os.path.exists(R+'metrics.json'):
    d=json.load(open(R+'metrics.json')); print("\n=========== ROUTER RESULTS (test split) ===========")
    for k,v in d['results_test'].items(): print(f"{k:45s} quality={v['quality']:.4f}  cost/1k=${v['cost_per_1k_queries_usd']:.3f}")
    print('AIQ', {k: round(v,4) for k,v in d['aiq'].items()})
for name in [n for n in ('lambda','alb','fargate') if os.path.exists(R+f'loadtest_{n}.json')]:
    l=json.load(open(R+f'loadtest_{name}.json')); s=l['sequential']
    print(f"\n[{name}] p50={s['client_p50_ms']:.1f} ms p95={s['client_p95_ms']:.1f} ms first call={s['first_call_ms']:.0f} ms")
    for w in (1,2,4,8): c=l[f'concurrency_{w}']; print(f"[{name}] {w} clients: {c['throughput_rps']:.1f} req/s p95 {c['p95_ms']:.0f} ms")
if not os.path.exists(R+'soak_alb.json'): raise SystemExit
s=json.load(open(R+'soak_alb.json')); print("\n[soak] max instances in service:", s['max_in_service'], " total requests:", s['total_requests'])
for x in s['samples']: print(f"  t={x['t_s']:4d}s  {x['rps']:6.1f} req/s  p95={x['p95_ms']} ms  desired={x.get('desired')} in_service={x.get('in_service')}")
PY
echo "ALL DONE – results in s3://$BUCKET/results/$RUN/  dashboard: CloudWatch > Dashboards > cs489-router"
