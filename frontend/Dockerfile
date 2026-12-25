# pIES 前端 (React + Vite 构建, nginx 托管)
# 构建上下文 = 仓库根(docker-compose 指定 context: ., dockerfile: frontend/Dockerfile)
ARG DOCKER_REGISTRY=""

FROM ${DOCKER_REGISTRY}node:20-alpine AS build
ARG NPM_REGISTRY=""
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -n "$NPM_REGISTRY" ]; then \
      NPM_REGISTRY_TRIMMED="${NPM_REGISTRY%/}"; \
      npm config set registry "$NPM_REGISTRY_TRIMMED"; \
      if [ -f package-lock.json ]; then \
        sed -i "s|https://registry.npmjs.org|${NPM_REGISTRY_TRIMMED}|g" package-lock.json; \
      fi; \
    fi \
    && if [ "$(uname -m)" != "x86_64" ]; then rm -f package-lock.json; fi \
    && npm install
COPY frontend/ ./
# contracts/diagnostics/ 在仓库根(构建上下文), 前端 i18n 与 MCP 共用单源诊断文案目录(1.11.0-S2)
COPY contracts/diagnostics/ /contracts/diagnostics/
# manual/ 在仓库根(构建上下文), 帮助中心 manifest 生成器消费(FE-DOC-01)
COPY manual/ /manual/
# skills/ 在仓库根(构建上下文), 官方 MCP 协同方法论 Skill 包生成器消费(1.5.0-S3)
COPY skills/ /skills/
ENV SKILLS_DIR=/skills
# 产品版本只从后端 pyproject 元数据读取,避免前后端重复维护版本号。
COPY backend/pyproject.toml /app/backend-pyproject.toml
ENV PRODUCT_PYPROJECT=/app/backend-pyproject.toml
RUN npm run build

FROM ${DOCKER_REGISTRY}nginx:1.27-alpine

COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY LICENSE NOTICE TRADEMARKS.md /usr/share/licenses/pies/
COPY LICENSE NOTICE TRADEMARKS.md /usr/share/nginx/html/legal/
COPY --from=build /app/dist /usr/share/nginx/html

ARG PIES_VERSION="2.1.0"
ARG PIES_BUILD_CREATED=""

LABEL org.opencontainers.image.title="pIES Web Frontend" \
      org.opencontainers.image.description="pIES Integrated Energy System Planning & Financial Workbench Web UI" \
      org.opencontainers.image.url="https://pies.maopao.fun" \
      org.opencontainers.image.source="https://github.com/ThermalEng/pIES" \
      org.opencontainers.image.licenses="MPL-2.0" \
      org.opencontainers.image.version="${PIES_VERSION}" \
      org.opencontainers.image.created="${PIES_BUILD_CREATED}"
