# ARIA orchestrator — CPU service (turn graph, policy gate, tool gateway, memory read/write paths).
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml ./
COPY aria ./aria
RUN pip install ".[postgres,redis,nats,otel]" && useradd --uid 10001 --create-home aria
COPY skills ./skills
COPY data/corpus ./data/corpus
USER aria
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')"
CMD ["uvicorn", "aria.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
