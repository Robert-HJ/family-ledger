FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LEDGER_DB=/var/lib/family-ledger/ledger.sqlite3
WORKDIR /srv/app
COPY requirements.txt .
RUN --mount=type=secret,id=pip_ca \
    if [ -f /run/secrets/pip_ca ]; then export PIP_CERT=/run/secrets/pip_ca; fi; \
    pip install --no-cache-dir -r requirements.txt \
    && python -c "from zoneinfo import ZoneInfo; ZoneInfo('Asia/Seoul')" \
    && install -d -m 0700 -o 65532 -g 65532 /var/lib/family-ledger /backups
COPY ledger ./ledger
COPY web ./web
COPY tools/backup.py ./tools/backup.py
RUN chmod -R a+rX /srv/app
USER 65532:65532
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "ledger.server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
