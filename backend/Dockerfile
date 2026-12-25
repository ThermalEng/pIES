# pIES 后端镜像 (控制面 API + 调度器 + 离线官方基础套件)
# 构建上下文为仓库根目录 (docker build -f backend/Dockerfile .)
# 多阶段目标：
#   - runtime: 仅含运行期依赖与业务代码（用于生产/预构建分发镜像）
#   - test (默认最终目标): 从 runtime-base 并行分叉，叠加 dev 依赖与 tests/（用于本地开发与 CI）

ARG DOCKER_REGISTRY=""
ARG PYTHON_BASE_IMAGE="python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"

FROM ${DOCKER_REGISTRY}${PYTHON_BASE_IMAGE} AS official-suite-builder

ARG PIP_INDEX_URL=""

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /src
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} "PyYAML>=6.0" "jsonschema>=4.0"
COPY contracts ./contracts
COPY market ./market
RUN PYTHONPATH="/src:/src/market" \
    python -m pies_market.official_suite \
      --market-root /src/market \
      --out-dir /app/official-suite

# 仅提取纯依赖清单，避免 pyproject.toml 版本号或非依赖字段变动击穿大体积依赖缓存层
FROM ${DOCKER_REGISTRY}${PYTHON_BASE_IMAGE} AS dep-specs
COPY backend/pyproject.toml /tmp/pyproject.toml
RUN python -c "import tomllib, re; \
p=tomllib.load(open('/tmp/pyproject.toml','rb')); \
deps=p['project']['dependencies']; \
dev=p['project']['optional-dependencies']['dev']; \
heavy_names={'numpy','scipy','psycopg','openpyxl'}; \
heavy=[d for d in deps if re.split(r'[<>=!~;\[\s]',d,1)[0].lower() in heavy_names]; \
app=[d for d in deps if re.split(r'[<>=!~;\[\s]',d,1)[0].lower() not in heavy_names]; \
open('/tmp/heavy.txt','w').write('\n'.join(heavy)+'\n'); \
open('/tmp/app.txt','w').write('\n'.join(app)+'\n'); \
open('/tmp/dev.txt','w').write('\n'.join(dev)+'\n')"

FROM ${DOCKER_REGISTRY}${PYTHON_BASE_IMAGE} AS runtime-base

ARG DEBIAN_MIRROR=""
ARG PIP_INDEX_URL=""

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIES_OFFICIAL_SUITE_DIR=/app/official-suite \
    PYTHONPATH=/app

WORKDIR /app

# 系统依赖 (psycopg 二进制运行依赖)
RUN if [ -n "$DEBIAN_MIRROR" ]; then \
      DEBIAN_MIRROR_TRIMMED="${DEBIAN_MIRROR%/}"; \
      for f in /etc/apt/sources.list.d/debian.sources /etc/apt/sources.list; do \
        if [ -f "$f" ]; then sed -i "s|http://deb.debian.org|${DEBIAN_MIRROR_TRIMMED}|g; s|https://deb.debian.org|${DEBIAN_MIRROR_TRIMMED}|g" "$f"; fi; \
      done; \
    fi \
    && apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

# 按变更频率拆分 Python 依赖层（禁止 pip install --upgrade pip 击穿整层缓存）：
# 1) 重型稳定科学计算/驱动依赖 -> 2) 轻量应用框架依赖
COPY --from=dep-specs /tmp/heavy.txt /tmp/heavy.txt
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} -r /tmp/heavy.txt \
    && rm -f /tmp/heavy.txt

COPY --from=dep-specs /tmp/app.txt /tmp/app.txt
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} -r /tmp/app.txt \
    && rm -f /tmp/app.txt

# 低频静态资产：许可证、单源契约 JSON Schema、正式帮助文档与离线官方基础套件
COPY LICENSE NOTICE TRADEMARKS.md /usr/share/licenses/pies/
COPY contracts ./contracts
COPY manual ./manual
COPY --from=official-suite-builder /app/official-suite /app/official-suite

FROM runtime-base AS runtime

# 高频变更的业务源码与默认部署配置置顶（小版本升级仅拉取此层增量）
COPY backend/pyproject.toml backend/LICENSE ./
COPY backend/deploy ./deploy
COPY backend/iesplan ./iesplan
RUN pip install --no-cache-dir --no-deps .

EXPOSE 8000

CMD ["uvicorn", "iesplan.main:app", "--host", "0.0.0.0", "--port", "8000"]

# 版本与构建元数据置底，确保不污染任何 RUN/COPY 层的 BuildKit 缓存键
ARG PIES_VERSION="2.1.0"
ARG PIES_RELEASE_TAG=""
ARG PIES_BUILD_CREATED=""
ARG PIES_COMPOSE_SCHEMA="1"
ARG PIES_MIN_UPGRADE_FROM="2.0.0"

LABEL org.opencontainers.image.title="pIES Backend" \
      org.opencontainers.image.description="pIES Integrated Energy System Planning & Financial Workbench Backend" \
      org.opencontainers.image.url="https://pies.maopao.fun" \
      org.opencontainers.image.source="https://github.com/ThermalEng/pIES" \
      org.opencontainers.image.licenses="MPL-2.0" \
      org.opencontainers.image.version="${PIES_VERSION}" \
      org.opencontainers.image.created="${PIES_BUILD_CREATED}" \
      fun.maopao.pies.release-tag="${PIES_RELEASE_TAG}" \
      fun.maopao.pies.compose-schema="${PIES_COMPOSE_SCHEMA}" \
      fun.maopao.pies.min-upgrade-from="${PIES_MIN_UPGRADE_FROM}"

# 测试目标从 runtime-base 并行分叉：dev 依赖先于业务源码安装，避免改动 iesplan/ 时重装 dev 依赖
FROM runtime-base AS test

ARG PIP_INDEX_URL=""

COPY --from=dep-specs /tmp/dev.txt /tmp/dev.txt
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} -r /tmp/dev.txt \
    && rm -f /tmp/dev.txt

COPY backend/pyproject.toml backend/LICENSE ./
COPY backend/deploy ./deploy
COPY backend/iesplan ./iesplan
RUN pip install --no-cache-dir --no-deps .

COPY backend/tests ./tests

EXPOSE 8000

CMD ["uvicorn", "iesplan.main:app", "--host", "0.0.0.0", "--port", "8000"]
