FROM node:24-bookworm-slim AS frontend
WORKDIR /build/bridge/web-push
COPY bridge/web-push/package*.json ./
RUN npm ci
COPY bridge/web-push/ ./
COPY bridge/static/firebase-web-config.json ../static/firebase-web-config.json
RUN npm test && npm run build

FROM python:3.11-slim
# LibreOffice нужен только для чтения .doc, .rtf и .odt (bridge/doc_formats.py).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core libreoffice-writer-nogui && rm -rf /var/lib/apt/lists/*
WORKDIR /app/bridge
COPY bridge/requirements.txt bridge/push-requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r push-requirements.txt
COPY bridge/*.py ./
COPY bridge/static ./static
COPY --from=frontend /build/bridge/static/ ./static/
COPY process /app/process
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
EXPOSE 8787
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8787"]
