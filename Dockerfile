FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends git postgresql-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace/core
COPY pyproject.toml ./
COPY argus ./argus
RUN pip install ".[collect,quant]"

COPY scripts/docker-entrypoint.sh /usr/local/bin/argus-entrypoint
RUN chmod +x /usr/local/bin/argus-entrypoint

ENTRYPOINT ["argus-entrypoint"]
CMD ["python", "-m", "argus"]
