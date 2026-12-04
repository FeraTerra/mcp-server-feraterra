FROM ubuntu:24.04

LABEL io.modelcontextprotocol.server.name="io.github.FeraTerra/mcp-server-feraterra"
LABEL org.opencontainers.image.source="https://github.com/FeraTerra/mcp-server-feraterra"
LABEL org.opencontainers.image.description="C++23 L3 FIFO orderbook backtester & paper-trading simulator for Polymarket and Hyperliquid."
LABEL org.opencontainers.image.licenses="MIT"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    ca-certificates \
    && apt-get clean

RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir .

ENTRYPOINT ["mcp-server-feraterra"]
