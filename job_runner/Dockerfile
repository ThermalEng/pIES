# pIES job_runner 容器代理服务镜像
ARG DOCKER_REGISTRY=""
FROM ${DOCKER_REGISTRY}python:3.12-slim

LABEL org.opencontainers.image.title="pIES Job Runner" \
      org.opencontainers.image.description="pIES Container Orchestration Proxy Service" \
      org.opencontainers.image.url="https://pies.maopao.fun" \
      org.opencontainers.image.source="https://github.com/ThermalEng/pIES" \
      org.opencontainers.image.licenses="MPL-2.0"

ARG PIP_INDEX_URL=""

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml ./
RUN python -c "import tomllib; p=tomllib.load(open('pyproject.toml','rb')); open('/tmp/jr-deps.txt','w').write('\n'.join(p['project']['dependencies']))" \
    && pip install --no-cache-dir ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} -r /tmp/jr-deps.txt \
    && rm -f /tmp/jr-deps.txt

COPY pies_job_runner ./pies_job_runner
RUN pip install --no-cache-dir --no-deps .

EXPOSE 8010

CMD ["uvicorn", "pies_job_runner.app:app", "--host", "0.0.0.0", "--port", "8010"]
