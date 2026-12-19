#!/usr/bin/env bash
# CS489 – end-to-end deployment + experiments on AWS (run in AWS CloudShell, us-east-1):
#   git clone https://github.com/moramadan01/cost-aware-llm-router && cd cost-aware-llm-router && bash deploy/run_all.sh
# [1] CloudFormation stack, phase 1: VPC (2 AZs, public/private subnets, IGW, NAT, S3 endpoint), security groups,
#     versioned private S3 bucket, log groups, SNS alarm topic
# [2] dataset + code to S3 (raw/ code/)
# [3] EC2 training job in a PRIVATE subnet (t3.medium, own least-privilege instance profile, user data, self-terminates)
# [4] CloudFormation stack, phase 2: ALB + Auto Scaling group of router instances (2 AZs), Lambda + Function URL,
#     CloudWatch dashboard and alarms
# [5] experiments: Lambda load test, ALB load test, sustained ALB load to show scaling; results to s3://BUCKET/results/RUN/
set -euo pipefail
export AWS_DEFAULT_REGION=${AWS_DEFAULT_REGION:-${AWS_REGION:-us-east-1}}
IAM_MODE=${IAM_MODE:-own}                     # own = least-privilege roles + IAM users (normal account); lab = AWS Academy sandbox
[ "$IAM_MODE" = "own" ] && CONTAINERS=${CONTAINERS:-1}
CAPS="--capabilities CAPABILITY_NAMED_IAM"
STACK=${STACK:-cs489-router}
RUN=$(date -u +%Y%m%dT%H%M%SZ)
SOAK_SECONDS=${SOAK_SECONDS:-600}
cd "$(dirname "$0")/.."
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)

KEY=${KEY:-$(aws ec2 describe-key-pairs --query 'KeyPairs[0].KeyName' --output text 2>/dev/null || true)}
if [ -z "$KEY" ] || [ "$KEY" = "None" ]; then
  KEY=cs489-key
  aws ec2 create-key-pair --key-name $KEY --query KeyMaterial --output text > ~/cs489-key.pem && chmod 400 ~/cs489-key.pem
fi
echo "== account $ACCOUNT  stack $STACK  key pair $KEY  run $RUN"

out() { aws cloudformation describe-stacks --stack-name $STACK --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

ST=$(aws cloudformation describe-stacks --stack-name $STACK --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
if [ "$ST" = "ROLLBACK_COMPLETE" ]; then aws cloudformation delete-stack --stack-name $STACK; aws cloudformation wait stack-delete-complete --stack-name $STACK; fi
echo "== [1] CloudFormation phase 1: network, storage, monitoring"
aws cloudformation deploy --stack-name $STACK --template-file cfn/stack.yaml \
  --parameter-overrides DeployApp=false KeyName=$KEY IamMode=$IAM_MODE --no-fail-on-empty-changeset $CAPS
BUCKET=$(out BucketName); SUBNET=$(out PrivateSubnet1); SG=$(out TrainerSecurityGroup)
echo "bucket $BUCKET  private subnet $SUBNET  trainer SG $SG"

echo "== [2] dataset and code to S3"
if ! aws s3 ls "s3://$BUCKET/raw/routerbench_0shot.pkl" >/dev/null 2>&1; then
  curl -sL -o /tmp/routerbench_0shot.pkl https://huggingface.co/datasets/withmartian/routerbench/resolve/main/routerbench_0shot.pkl
  aws s3 cp /tmp/routerbench_0shot.pkl "s3://$BUCKET/raw/routerbench_0shot.pkl"
fi
tar -czf /tmp/src.tgz src && aws s3 cp /tmp/src.tgz "s3://$BUCKET/code/src.tgz"
rm -rf /tmp/app && mkdir -p /tmp/app && cp app/server.py app/Dockerfile lambda_router/handler.py lambda_router/features.py /tmp/app/
tar -czf /tmp/app.tgz -C /tmp/app . && aws s3 cp /tmp/app.tgz "s3://$BUCKET/code/app.tgz"
(cd lambda_router && zip -q -j /tmp/lambda_router.zip handler.py features.py) && aws s3 cp /tmp/lambda_router.zip "s3://$BUCKET/code/lambda_router.zip"

IMAGE=""
if [ "${CONTAINERS:-0}" = "1" ]; then   # not in the Cloud Foundations sandbox: ECR/ECS are denied there
  echo "== [2b] container image: docker build in CloudShell, push to Amazon ECR"
  aws cloudformation deploy --stack-name $STACK --template-file cfn/stack.yaml \
    --parameter-overrides DeployApp=false KeyName=$KEY IamMode=$IAM_MODE EnableContainers=true --no-fail-on-empty-changeset $CAPS
  REPO=$(out RepositoryUri)
  aws ecr get-login-password | docker login --username AWS --password-stdin "${REPO%%/*}"
  docker build -t "$REPO:$RUN" -f app/Dockerfile /tmp/app && docker push "$REPO:$RUN"
  IMAGE="$REPO:$RUN"; echo "image $IMAGE"
else
  echo "== [2b] container image: local docker build only (set CONTAINERS=1 where ECR/ECS are allowed)"
  docker build -q -t cs489-router:$RUN -f app/Dockerfile /tmp/app || true
fi

echo "== [3] EC2 training job in a private subnet"
if aws s3 ls "s3://$BUCKET/models/router/router_weights.bin" >/dev/null 2>&1 && [ "${RETRAIN:-0}" != "1" ]; then
  echo "model already in S3 (set RETRAIN=1 to retrain)"; IID=reused
else
  AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 --query Parameter.Value --output text)
  sed -e "s/__BUCKET__/$BUCKET/" -e "s/__RUN__/$RUN/" deploy/ec2_job.sh > /tmp/userdata.sh
  for try in 1 2 3 4 5 6; do   # a new instance profile can take a few seconds to become usable
  IID=$(aws ec2 run-instances --image-id "$AMI" --instance-type ${INSTANCE:-t3.medium} --key-name $KEY \
    --subnet-id $SUBNET --security-group-ids $SG \
    --iam-instance-profile Name=$(out TrainerInstanceProfileName) --user-data file:///tmp/userdata.sh \
    --instance-initiated-shutdown-behavior terminate --metadata-options HttpTokens=required \
    --block-device-mappings '[{"DeviceName":"/dev/xvda","Ebs":{"VolumeSize":16,"VolumeType":"gp3","Encrypted":true}}]' \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=cs489-router-trainer},{Key=Project,Value=CS489}]" \
    --query 'Instances[0].InstanceId' --output text) && break
  sleep 10; done
  echo "instance $IID (AMI $AMI) – waiting for s3://$BUCKET/results/$RUN/_DONE"
  for i in $(seq 1 90); do
    aws s3 ls "s3://$BUCKET/results/$RUN/_DONE" >/dev/null 2>&1 && break
    sleep 20; printf "."
  done; echo
  aws s3 ls "s3://$BUCKET/results/$RUN/_DONE" >/dev/null || { echo "EC2 job did not finish"; aws ec2 get-console-output --instance-id $IID --latest --output text | tail -40; exit 1; }
fi
mkdir -p /tmp/out/results && aws s3 sync "s3://$BUCKET/processed/" /tmp/out/processed/ --quiet
if [ "$IID" != "reused" ]; then aws s3 sync "s3://$BUCKET/results/$RUN/" /tmp/out/results/ --quiet; fi

echo "== [4] CloudFormation phase 2: ALB + Auto Scaling group, Lambda, dashboard, alarms"
aws cloudformation deploy --stack-name $STACK --template-file cfn/stack.yaml \
  --parameter-overrides DeployApp=true KeyName=$KEY IamMode=$IAM_MODE EnableContainers=$([ -n "$IMAGE" ] && echo true || echo false) ${IMAGE:+ImageUri=$IMAGE} --no-fail-on-empty-changeset $CAPS
ALB=$(out AlbUrl); FURL=$(out FunctionUrl); ASG=$(out AutoScalingGroup)
aws lambda add-permission --function-name cs489-llm-router --statement-id url-invoke --action lambda:InvokeFunction \
  --principal '*' >/dev/null 2>&1 || true
aws lambda update-function-code --function-name cs489-llm-router --s3-bucket $BUCKET --s3-key code/lambda_router.zip >/dev/null
echo "ALB $ALB   Lambda $FURL   ASG $ASG"
TG=$(aws elbv2 describe-target-groups --names cs489-router-tg --query 'TargetGroups[0].TargetGroupArn' --output text)
for i in $(seq 1 40); do
  H=$(aws elbv2 describe-target-health --target-group-arn $TG --query "length(TargetHealthDescriptions[?TargetHealth.State=='healthy'])" --output text)
  [ "$H" -ge 2 ] && break; sleep 15; printf "."
done; echo " healthy targets: $H"
if [ -n "$IMAGE" ]; then
FTG=$(aws elbv2 describe-target-groups --names cs489-router-fargate-tg --query 'TargetGroups[0].TargetGroupArn' --output text)
for i in $(seq 1 40); do
  F=$(aws elbv2 describe-target-health --target-group-arn $FTG --query "length(TargetHealthDescriptions[?TargetHealth.State=='healthy'])" --output text)
  [ "$F" -ge 2 ] && break; sleep 15; printf "."
done; echo " healthy Fargate tasks: $F"
fi

echo "== [5] experiments"
python3 deploy/loadtest.py --url "$FURL" --test /tmp/out/processed/test.jsonl.gz --n 400 --out /tmp/out/results/loadtest_lambda.json > /dev/null
python3 deploy/loadtest.py --url "$ALB/route" --test /tmp/out/processed/test.jsonl.gz --n 400 --out /tmp/out/results/loadtest_alb.json --cost ec2 > /dev/null
[ -n "$IMAGE" ] && python3 deploy/loadtest.py --url "$ALB/fargate/route" --test /tmp/out/processed/test.jsonl.gz --n 400 --out /tmp/out/results/loadtest_fargate.json --cost fargate > /dev/null
[ "${SOAK_SECONDS}" -gt 0 ] && python3 deploy/soak.py --url "$ALB/route" --test /tmp/out/processed/test.jsonl.gz --asg $ASG --seconds $SOAK_SECONDS --out /tmp/out/results/soak_alb.json
aws autoscaling describe-scaling-activities --auto-scaling-group-name $ASG --max-items 20 --output json > /tmp/out/results/asg_activities.json
aws cloudformation describe-stack-resources --stack-name $STACK --output json > /tmp/out/results/stack_resources.json
echo "{\"image\":\"$IMAGE\",\"alb_url\":\"$ALB\",\"function_url\":\"$FURL\",\"bucket\":\"$BUCKET\",\"asg\":\"$ASG\",\"trainer\":\"$IID\",\"key_pair\":\"$KEY\",\"run\":\"$RUN\",\"stack\":\"$STACK\"}" > /tmp/out/results/deployment.json
aws s3 sync /tmp/out/results "s3://$BUCKET/results/$RUN/" --quiet

python3 - <<'PY'
import json, os
R='/tmp/out/results/'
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
