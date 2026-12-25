# pIES job_runner 容器代理服务镜像
ARG DOCKER_REGISTRY=""
ARG PYTHON_BASE_IMAGE="python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
ARG DOCKER_CLI_IMAGE="docker:27-cli"

# 静态 Docker CLI 与 Compose 插件（供一次性 pies-updater 容器执行宿主机栈升级，零动态库依赖）
FROM ${DOCKER_REGISTRY}${DOCKER_CLI_IMAGE} AS docker-cli

# 仅提取纯依赖清单，避免 pyproject.toml 版本号变化击穿依赖缓存层
FROM ${DOCKER_REGISTRY}${PYTHON_BASE_IMAGE} AS dep-specs
COPY pyproject.toml /tmp/pyproject.toml
RUN python -c "import tomllib; p=tomllib.load(open('/tmp/pyproject.toml','rb')); open('/tmp/jr-deps.txt','w').write('\n'.join(p['project']['dependencies'])+'\n')"

FROM ${DOCKER_REGISTRY}${PYTHON_BASE_IMAGE}

ARG PIP_INDEX_URL=""

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose

COPY --from=dep-specs /tmp/jr-deps.txt /tmp/jr-deps.txt
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} -r /tmp/jr-deps.txt \
    && rm -f /tmp/jr-deps.txt

COPY pyproject.toml ./
COPY pies_job_runner ./pies_job_runner
RUN pip install --no-cache-dir --no-deps .

EXPOSE 8090

CMD ["uvicorn", "pies_job_runner.app:app", "--host", "0.0.0.0", "--port", "8090"]

ARG PIES_VERSION="2.1.0"
ARG PIES_BUILD_CREATED=""

LABEL org.opencontainers.image.title="pIES Job Runner" \
      org.opencontainers.image.description="pIES Container Orchestration Proxy Service" \
      org.opencontainers.image.url="https://pies.maopao.fun" \
      org.opencontainers.image.source="https://github.com/ThermalEng/pIES" \
      org.opencontainers.image.licenses="MPL-2.0" \
      org.opencontainers.image.version="${PIES_VERSION}" \
      org.opencontainers.image.created="${PIES_BUILD_CREATED}"
