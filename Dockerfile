# ---- UI build ----
FROM node:24-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
RUN npx vite build

# ---- API + static UI ----
FROM python:3.13-slim
ARG WITH_DOCLING=0
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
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
