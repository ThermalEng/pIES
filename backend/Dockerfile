# pIES 后端镜像 (控制面 API + 调度器 + 离线官方基础套件)
# 构建上下文为仓库根目录 (docker build -f backend/Dockerfile .)

ARG DOCKER_REGISTRY=""

FROM ${DOCKER_REGISTRY}python:3.12-slim AS official-suite-builder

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

FROM ${DOCKER_REGISTRY}python:3.12-slim

LABEL org.opencontainers.image.title="pIES Backend" \
      org.opencontainers.image.description="pIES Integrated Energy System Planning & Financial Workbench Backend" \
      org.opencontainers.image.url="https://pies.maopao.fun" \
      org.opencontainers.image.source="https://github.com/ThermalEng/pIES" \
      org.opencontainers.image.licenses="MPL-2.0"

ARG DEBIAN_MIRROR=""
ARG PIP_INDEX_URL=""

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIES_OFFICIAL_SUITE_DIR=/app/official-suite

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

# Cache Python dependencies independently of application source changes.
# Still install the real package wheel with bundled catalogs and schemas.
COPY backend/pyproject.toml backend/LICENSE ./
RUN python -c "import tomllib; p=tomllib.load(open('pyproject.toml','rb')); open('/tmp/pies-deps.txt','w').write('\n'.join(p['project']['dependencies']+p['project']['optional-dependencies']['dev']))" \
    && pip install ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} --upgrade pip \
    && pip install ${PIP_INDEX_URL:+--index-url "$PIP_INDEX_URL"} -r /tmp/pies-deps.txt
COPY backend/iesplan ./iesplan
# 统一部署配置默认值（可被挂载文件通过 PIES_DEPLOY_CONFIG_FILE 覆盖）
COPY backend/deploy ./deploy
RUN pip install --no-deps .

# 单源契约 JSON Schema（contracts/schemas/）与正式帮助文档（manual/）
COPY contracts ./contracts
ENV PYTHONPATH=/app
COPY manual ./manual

# 离线官方基础套件包（冷启动首启由标准生态链路构建并断网自检）
COPY --from=official-suite-builder /app/official-suite /app/official-suite

# 许可证、版权来源声明与品牌使用政策
COPY LICENSE NOTICE TRADEMARKS.md /usr/share/licenses/pies/

COPY backend/tests ./tests

EXPOSE 8000

CMD ["uvicorn", "iesplan.main:app", "--host", "0.0.0.0", "--port", "8000"]
