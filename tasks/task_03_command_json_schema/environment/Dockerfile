FROM python:3.11.11-slim@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    patch \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory /workspace/click

WORKDIR /workspace

RUN git clone https://github.com/pallets/click.git /workspace/click \
    && cd /workspace/click \
    && git checkout --force cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
    && pip install --no-cache-dir flit-core==3.12.0 pytest==9.2.0 \
    && pip install --no-cache-dir --no-build-isolation -e . \
    && useradd --create-home --uid 1000 --shell /bin/bash agent \
    && chown -R agent:agent /workspace/click

WORKDIR /workspace/click
USER agent
