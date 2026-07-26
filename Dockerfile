# Runtime image for the textbook MCP server.
# The SQLite db is NOT baked in; it is bind-mounted at /data at runtime.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY mcp_server/ mcp_server/

ENV DB_PATH=/data/textbook.db \
    MCP_TRANSPORT=streamable-http \
    PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3).status==200 else 1)"

CMD ["uv", "run", "--no-dev", "--no-sync", "mcp_server/server.py"]
