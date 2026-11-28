# syntax=docker/dockerfile:1
# Pin the base image by digest in the release pipeline:
#   docker build --build-arg PYTHON_IMAGE=python:3.13-slim@sha256:<digest> .
# infra/main.tf only accepts the resulting image by digest.
ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOG_STDOUT=true \
    LOG_PATH= \
    HEARTBEAT_PATH=/tmp/pacer-heartbeat.json

WORKDIR /app
RUN groupadd --system --gid 10001 pacer \
 && useradd --system --uid 10001 --gid pacer --no-create-home --shell /usr/sbin/nologin pacer

# The service is standard library only; pytest is a test dependency and is not installed here.
COPY --chown=root:root pacer/ ./pacer/

USER 10001:10001
STOPSIGNAL SIGTERM
# ECS uses the task definition's healthCheck; this one covers `docker run` and local compose.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["python", "-m", "pacer.health"]
CMD ["python", "-m", "pacer.main"]
