FROM python:3.11-slim
WORKDIR /app/bridge
COPY service-api/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && useradd --uid 10001 --create-home service
COPY bridge/service*.py bridge/business_calendar.py ./
COPY process/stages.yaml /app/process/stages.yaml
RUN mkdir /data && chown service:service /data
USER service
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SERVICE_TASKS_DB=/data/service-tasks.db
EXPOSE 8790
HEALTHCHECK --interval=20s --timeout=5s --start-period=10s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health', timeout=3)"
CMD ["uvicorn", "service_app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8790", "--no-proxy-headers"]
