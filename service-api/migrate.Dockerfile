FROM postgres:17-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/migrate \
    && /opt/migrate/bin/pip install --no-cache-dir 'psycopg[binary]==3.3.3'
COPY tools/restore_service_postgres.py /opt/restore_service_postgres.py
ENTRYPOINT ["/opt/migrate/bin/python", "/opt/restore_service_postgres.py"]
