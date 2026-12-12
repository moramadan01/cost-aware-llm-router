#!/usr/bin/env bash
# CS489 Phase 2 – end-to-end deployment + experiments on AWS (run in AWS CloudShell, us-east-1).
# [1] S3 data lake  [2] EC2 job: preprocess + train + evaluate  [3] Lambda router + Function URL
# [4] load test from CloudShell  [5] everything saved under s3://$BUCKET/results/$RUN/
set -euo pipefail
export AWS_DEFAULT_REGION=us-east-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET=${BUCKET:-cs489-llm-router-$ACCOUNT}
ROLE_ARN=arn:aws:iam::$ACCOUNT:role/LabRole
FN=cs489-llm-router
RUN=$(date -u +%Y%m%dT%H%M%SZ)
cd "$(dirname "$0")/.."
echo "== account $ACCOUNT  bucket $BUCKET  run $RUN"

echo "== [1] S3 bucket (private, SSE-S3) + data upload"
aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null || aws s3 mb "s3://$BUCKET"
aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-encryption --bucket "$BUCKET" --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
if ! aws s3 ls "s3://$BUCKET/raw/routerbench_0shot.pkl" >/dev/null 2>&1; then
  curl -sL -o /tmp/routerbench_0shot.pkl https://huggingface.co/datasets/withmartian/routerbench/resolve/main/routerbench_0shot.pkl
  aws s3 cp /tmp/routerbench_0shot.pkl "s3://$BUCKET/raw/routerbench_0shot.pkl"
fi
tar -czf /tmp/src.tgz src && aws s3 cp /tmp/src.tgz "s3://$BUCKET/code/src.tgz"

echo "== [2] EC2 training job (t3.medium, LabInstanceProfile)"
AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 --query Parameter.Value --output text)
sed -e "s/__BUCKET__/$BUCKET/" -e "s/__RUN__/$RUN/" deploy/ec2_job.sh > /tmp/userdata.sh
IID=$(aws ec2 run-instances --image-id "$AMI" --instance-type ${INSTANCE:-t3.medium} \
  --iam-instance-profile Name=LabInstanceProfile --user-data file:///tmp/userdata.sh \
  --instance-initiated-shutdown-behavior terminate \
  --block-device-mappings '[{"DeviceName":"/dev/xvda","Ebs":{"VolumeSize":16,"VolumeType":"gp2"}}]' \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=cs489-router-trainer},{Key=Project,Value=CS489}]" \
  --query 'Instances[0].InstanceId' --output text)
echo "instance $IID – waiting for s3://$BUCKET/results/$RUN/_DONE"
for i in $(seq 1 90); do
  aws s3 ls "s3://$BUCKET/results/$RUN/_DONE" >/dev/null 2>&1 && break
  sleep 20; printf "."
done; echo
aws s3 ls "s3://$BUCKET/results/$RUN/_DONE" >/dev/null || { echo "EC2 job did not finish"; aws ec2 get-console-output --instance-id $IID --latest --output text | tail -40; exit 1; }
mkdir -p /tmp/out && aws s3 sync "s3://$BUCKET/results/$RUN/" /tmp/out/results/ && aws s3 sync "s3://$BUCKET/processed/" /tmp/out/processed/

echo "== [3] Lambda router + Function URL"
(cd lambda_router && zip -q -j /tmp/router.zip handler.py features.py)
if aws lambda get-function --function-name $FN >/dev/null 2>&1; then
  aws lambda update-function-code --function-name $FN --zip-file fileb:///tmp/router.zip >/dev/null
else
  aws lambda create-function --function-name $FN --runtime python3.12 --handler handler.lambda_handler \
    --role "$ROLE_ARN" --zip-file fileb:///tmp/router.zip --memory-size 512 --timeout 15 \
    --environment "Variables={MODEL_BUCKET=$BUCKET,MODEL_PREFIX=models/router/}" \
    --tags Project=CS489 >/dev/null
fi
aws lambda wait function-active-v2 --function-name $FN
if ! URL=$(aws lambda get-function-url-config --function-name $FN --query FunctionUrl --output text 2>/dev/null); then
  URL=$(aws lambda create-function-url-config --function-name $FN --auth-type NONE --query FunctionUrl --output text)
  aws lambda add-permission --function-name $FN --statement-id url-public --action lambda:InvokeFunctionUrl \
    --principal '*' --function-url-auth-type NONE >/dev/null
  aws lambda add-permission --function-name $FN --statement-id url-invoke --action lambda:InvokeFunction \
    --principal '*' >/dev/null 2>&1 || true
fi
echo "Router URL: $URL"; sleep 5

echo "== [4] load test"
python3 deploy/loadtest.py --url "$URL" --test /tmp/out/processed/test.jsonl.gz --n 400 --out /tmp/out/results/loadtest.json
START=$(date -u -d '-40 min' +%Y-%m-%dT%H:%M:%SZ); END=$(date -u +%Y-%m-%dT%H:%M:%SZ)
aws cloudwatch get-metric-statistics --namespace AWS/Lambda --metric-name Duration --dimensions Name=FunctionName,Value=$FN \
  --start-time $START --end-time $END --period 2400 --statistics Average Maximum SampleCount --output json > /tmp/out/results/cloudwatch_lambda_duration.json
aws lambda get-function-configuration --function-name $FN --output json > /tmp/out/results/lambda_config.json
echo "{\"router_url\":\"$URL\",\"bucket\":\"$BUCKET\",\"ec2_instance\":\"$IID\",\"run\":\"$RUN\",\"region\":\"us-east-1\",\"lambda\":\"$FN\"}" > /tmp/out/results/deployment.json
aws s3 sync /tmp/out/results "s3://$BUCKET/results/$RUN/"

python3 - <<'PY'
import json; d=json.load(open('/tmp/out/results/metrics.json')); l=json.load(open('/tmp/out/results/loadtest.json')); t=json.load(open('/tmp/out/results/job_timing.json'))
print("\n================ RESULTS (test split) ================")
for k,v in d['results_test'].items(): print(f"{k:45s} quality={v['quality']:.4f}  cost/1k=${v['cost_per_1k_queries_usd']:.3f}")
print('AIQ', {k: round(v,4) for k,v in d['aiq'].items()})
print('EC2 job', t)
s=l['sequential']; print(f"router latency p50={s['client_p50_ms']:.1f} ms p95={s['client_p95_ms']:.1f} ms; compute={s['router_compute_mean_ms']:.2f} ms; cold start first call={s['first_call_ms']:.0f} ms")
for w in (1,2,4,8): c=l[f'concurrency_{w}']; print(f"concurrency {w}: {c['throughput_rps']:.1f} req/s p95 {c['p95_ms']:.0f} ms")
print('router cost per 1k queries $', l['router_cost_per_1k_usd_upper_bound'])
PY
echo "ALL DONE – results in s3://$BUCKET/results/$RUN/"
