FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=5001 \
    PLANNER_STORAGE_FILE=/data/planner-storage.json \
    STORAGE_FILE=/data/cnvs-storage.json \
    BACKUP_DIR=/data/backups

WORKDIR /app

COPY requirements.txt ./
COPY requirements ./requirements
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt

COPY .python-version run.py .env ./
COPY app ./app
COPY scripts ./scripts

RUN mkdir -p /data

EXPOSE 5001

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5001/api/health', timeout=3)" || exit 1

CMD ["python", "run.py", "--production"]
