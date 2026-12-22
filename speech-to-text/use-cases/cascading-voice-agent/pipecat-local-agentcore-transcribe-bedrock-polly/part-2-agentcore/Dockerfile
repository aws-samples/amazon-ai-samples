# Amazon Bedrock AgentCore Runtime requires ARM64 (Graviton) images.
# Always build with:  docker buildx build --platform linux/arm64 ...
# Base image is pulled from Amazon ECR Public (the official Docker Hub "python"
# image, mirrored to ECR) rather than from Docker Hub directly.
FROM --platform=linux/arm64 public.ecr.aws/docker/library/python:3.13-slim

# Silero VAD runs on onnxruntime; no system audio libs are needed because audio
# arrives over the WebSocket rather than a microphone.
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY agent.py tools.py observability.py guardrails.py ./

# AgentCore Runtime routes traffic to port 8080.
EXPOSE 8080

CMD ["python", "agent.py"]
