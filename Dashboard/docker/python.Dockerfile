# Python 서비스 공용 이미지. PACKAGE에 simulator / collector / backend / gateway를 넣는다(backend는 ml을 포함, history 단계도 backend 이미지).
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
ARG PACKAGE
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
# 의존성 먼저 설치(코드만 바뀌면 이 층은 캐시를 쓴다)
COPY pyproject.toml uv.lock ./
COPY simulator/pyproject.toml simulator/
COPY collector/pyproject.toml collector/
COPY backend/pyproject.toml backend/
COPY ml/pyproject.toml ml/
COPY gateway/pyproject.toml gateway/
RUN uv sync --frozen --no-dev --package ${PACKAGE} --no-install-workspace
COPY simulator simulator
COPY collector collector
COPY backend backend
COPY ml ml
COPY gateway gateway
RUN uv sync --frozen --no-dev --package ${PACKAGE}
ENV PATH="/app/.venv/bin:$PATH"
