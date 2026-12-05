# Python 서비스 공용 이미지. PACKAGE에 simulator / collector / backend를 넣는다.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim
ARG PACKAGE
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
# 의존성 먼저 설치(코드만 바뀌면 이 층은 캐시를 쓴다)
COPY pyproject.toml uv.lock ./
COPY simulator/pyproject.toml simulator/
COPY collector/pyproject.toml collector/
COPY backend/pyproject.toml backend/
RUN uv sync --frozen --no-dev --package ${PACKAGE} --no-install-workspace
COPY simulator simulator
COPY collector collector
COPY backend backend
RUN uv sync --frozen --no-dev --package ${PACKAGE}
ENV PATH="/app/.venv/bin:$PATH"
