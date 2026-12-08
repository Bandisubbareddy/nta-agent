# ── 1. build the React dashboard ─────────────────────────────────────────────
FROM node:20-alpine AS ui
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ── 2. runtime ───────────────────────────────────────────────────────────────
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends iputils-ping \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DATA_DIR=/data DEVICES_YAML=/data/devices.yaml BASELINE_DIR=/data/baselines \
    BACKUP_DIR=/data/backups LOG_DIR=/data/logs
WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn==22.0.0
COPY backend/ .
COPY --from=ui /ui/build /app/frontend/build
RUN useradd --system --uid 10001 --home /app nta \
 && mkdir -p /data /app/backend/instance \
 && chown -R nta:nta /data /app
USER nta
VOLUME ["/data", "/app/backend/instance"]
EXPOSE 5000 1162/udp 5514/udp
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5000/api/readyz', timeout=4).status==200 else 1)"
CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]