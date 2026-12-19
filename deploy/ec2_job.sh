#!/bin/bash
# EC2 user-data: preprocessing + training + evaluation on an EC2 t3.medium, results to S3, then self-terminate.
set -x
exec > >(tee /var/log/cs489-job.log) 2>&1
BUCKET=__BUCKET__; RUN=__RUN__
T0=$(date +%s)
dnf install -y amazon-cloudwatch-agent
cat > /opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json <<'CW'
{"logs":{"logs_collected":{"files":{"collect_list":[{"file_path":"/var/log/cs489-job.log","log_group_name":"/cs489/trainer","log_stream_name":"{instance_id}"}]}}}}
CW
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json || true
python3 -m venv /opt/venv
/opt/venv/bin/pip install --quiet "numpy==2.0.2" "scipy==1.13.1" "pandas==2.2.3" "scikit-learn==1.6.1" "matplotlib==3.9.4"
mkdir -p /opt/job && cd /opt/job
aws s3 cp s3://$BUCKET/code/src.tgz . && tar -xzf src.tgz
aws s3 cp s3://$BUCKET/raw/routerbench_0shot.pkl /opt/job/raw.pkl
T1=$(date +%s)
cd /opt/job/src
/opt/venv/bin/python prepare_data.py --raw /opt/job/raw.pkl --out /opt/job/processed
T2=$(date +%s)
/opt/venv/bin/python train_eval.py --data /opt/job/processed --out /opt/job/results
T3=$(date +%s)
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
IT=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/instance-type)
IID=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/instance-id)
echo "{\"instance_type\":\"$IT\",\"instance_id\":\"$IID\",\"setup_s\":$((T1-T0)),\"preprocess_s\":$((T2-T1)),\"train_eval_s\":$((T3-T2)),\"python\":\"$(python3 -V 2>&1)\"}" > /opt/job/results/job_timing.json
aws s3 sync /opt/job/processed s3://$BUCKET/processed/
aws s3 sync /opt/job/results s3://$BUCKET/results/$RUN/
aws s3 cp /opt/job/results/router_weights.bin s3://$BUCKET/models/router/router_weights.bin
aws s3 cp /opt/job/results/router_meta.json s3://$BUCKET/models/router/router_meta.json
aws s3 cp /var/log/cs489-job.log s3://$BUCKET/results/$RUN/ec2_job.log
echo done | aws s3 cp - s3://$BUCKET/results/$RUN/_DONE
sleep 20
shutdown -h now
