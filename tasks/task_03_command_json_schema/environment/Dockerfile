FROM python:3.11.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    patch \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

RUN git clone https://github.com/pallets/click.git /workspace/click \
    && cd /workspace/click \
    && git checkout --force cf19179e8e2fd54c601378cec9e0d21bb12b6fb1 \
    && pip install --no-cache-dir flit-core==3.12.0 pytest==9.2.0 \
    && pip install --no-cache-dir --no-build-isolation -e .

WORKDIR /workspace/click
