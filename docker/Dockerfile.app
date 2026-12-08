FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    GRADIO_ANALYTICS_ENABLED=false

WORKDIR /app

COPY requirements.txt requirements.lock ./
RUN python -m pip install --no-deps -r requirements.lock

COPY pyproject.toml README.md ./
COPY src ./src
COPY evaluation ./evaluation
COPY scripts ./scripts
RUN python -m pip install -e . --no-deps \
    && groupadd --system app && useradd --system --gid app --home-dir /app app \
    && mkdir -p /app/artifacts /app/reports /app/data \
    && chown -R app:app /app

USER app
EXPOSE 7860
CMD ["python", "-m", "shop_agent.ui"]
