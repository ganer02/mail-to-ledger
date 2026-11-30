FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    M2L_DATA_DIR=/data \
    M2L_CONFIG_DIR=/app/config \
    M2L_HOST=0.0.0.0 \
    M2L_PORT=8000 \
    M2L_KEYRING=0

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY mail_to_ledger/ mail_to_ledger/
COPY config/ config/
RUN pip install --no-cache-dir ".[ai]" \
    && useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin m2l \
    && mkdir /data && chown m2l /data

USER m2l
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]

CMD ["python", "-m", "mail_to_ledger", "serve"]
