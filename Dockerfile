FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 AGENT_HOST=0.0.0.0 AGENT_PORT=8787 AGENT_DB_PATH=/state/chats.sqlite3
COPY requirements-agent.txt .
RUN python -m pip install --no-cache-dir -r requirements-agent.txt \
    && mkdir /state && chown 10001:10001 /state
COPY . .
USER 10001:10001
EXPOSE 8787
HEALTHCHECK --interval=25s --start-period=15s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/health',timeout=3)"
CMD ["python", "-m", "agent.app"]
