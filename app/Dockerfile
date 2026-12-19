# Router container for Amazon ECS on AWS Fargate (same code as the EC2 and Lambda versions)
FROM public.ecr.aws/docker/library/python:3.12-slim
RUN pip install --no-cache-dir boto3==1.35.99 && useradd --create-home router
WORKDIR /opt/router
COPY server.py handler.py features.py ./
USER router
ENV MODEL_PREFIX=models/router/ PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=60s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2)"
# logs go to stdout -> awslogs driver -> CloudWatch Logs /cs489/router-fargate
CMD ["python", "server.py", "--port", "8080", "--log", "/dev/stdout"]
