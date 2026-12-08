FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY snip ./snip
EXPOSE 8000
# Stage 09: 2 uvicorn workers = 2 processes, each with its own metric counters. Prometheus'
# multiprocess mode merges them through files in this directory, which must start empty.
ENV PROMETHEUS_MULTIPROC_DIR=/tmp/snip-metrics
CMD ["sh", "-c", "rm -rf \"$PROMETHEUS_MULTIPROC_DIR\" && mkdir -p \"$PROMETHEUS_MULTIPROC_DIR\" && exec uvicorn snip.main:app --host 0.0.0.0 --port 8000 --workers 2 --no-access-log"]
