FROM python:3.12-slim

WORKDIR /app

COPY requirements-relay.txt .
RUN pip install --no-cache-dir -r requirements-relay.txt

COPY relay_server.py .

RUN mkdir -p /data
ENV HOST=0.0.0.0 \
    PORT=8766 \
    RELAY_SECRETS_FILE=/data/relay_secrets.json

VOLUME ["/data"]
EXPOSE 8766

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", 8766)}/', timeout=3)"

CMD ["python", "-u", "relay_server.py"]
