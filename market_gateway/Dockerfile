ARG DOCKER_REGISTRY=""

FROM ${DOCKER_REGISTRY}python:3.12-slim

LABEL org.opencontainers.image.title="pIES Market Submission Gateway" \
      org.opencontainers.image.description="Stateless OTP and GitHub PR Submission Gateway for pIES Market" \
      org.opencontainers.image.url="https://pies.maopao.fun" \
      org.opencontainers.image.source="https://github.com/ThermalEng/pIES" \
      org.opencontainers.image.licenses="MPL-2.0"

ARG PIP_INDEX_URL=""

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --gid 10001 pies \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin pies

COPY contracts/__init__.py contracts/public_format.py /app/contracts/
COPY contracts/schemas/publishers-1.0.0.schema.json contracts/schemas/market-submission-1.0.0.schema.json /app/contracts/schemas/
COPY LICENSE NOTICE TRADEMARKS.md /usr/share/licenses/pies/
ENV PYTHONPATH=/app
COPY market_gateway /tmp/market_gateway

RUN if [ -n "$PIP_INDEX_URL" ]; then \
        pip install --no-cache-dir -i "$PIP_INDEX_URL" /tmp/market_gateway; \
    else \
        pip install --no-cache-dir /tmp/market_gateway; \
    fi \
    && rm -rf /tmp/market_gateway \
    && chown -R pies:pies /app

USER 10001:10001

EXPOSE 8020

CMD ["uvicorn", "pies_market_gateway.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8020"]
