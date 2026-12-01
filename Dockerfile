# ---- UI build ----
FROM node:24-slim AS ui
ARG http_proxy
ARG https_proxy
ARG HRS_BASE_PATH=/
ENV HRS_BASE_PATH=${HRS_BASE_PATH}
# Fleet proxy MITMs TLS with the corporate CA — trust it for npm inside the image
COPY secds-ca.crt /usr/local/share/ca-certificates/secds-ca.crt
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
 && update-ca-certificates && rm -rf /var/lib/apt/lists/*
ENV NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npx vite build

# ---- API + static UI ----
FROM python:3.13-slim
ARG WITH_DOCLING=0
ARG http_proxy
ARG https_proxy
COPY secds-ca.crt /usr/local/share/ca-certificates/secds-ca.crt
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg ca-certificates && update-ca-certificates && rm -rf /var/lib/apt/lists/*
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
WORKDIR /app
COPY backend/requirements*.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt \
 && if [ "$WITH_DOCLING" = "1" ]; then \
      pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu \
      && pip install --no-cache-dir -r backend/requirements-docling.txt; fi
COPY backend/ backend/
COPY samples/ samples/
COPY --from=ui /ui/dist frontend/dist
ENV HRS_DATA_DIR=/data HRS_DATABASE_URL=sqlite:////data/hackathon.db
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "--app-dir", "backend", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
