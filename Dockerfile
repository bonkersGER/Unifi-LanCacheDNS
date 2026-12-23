FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && rm -rf /app/* \
    && useradd --uid 1000 --no-create-home app \
    && install -d -o app -g app /data

USER app
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=4s --start-period=10s \
  CMD ["python", "-c", "import os, urllib.request as r; r.urlopen('http://127.0.0.1:' + (os.environ.get('UI_PORT') or '8080') + '/healthz', timeout=3)"]

ENTRYPOINT ["lancache-dns-sync"]
CMD ["serve"]
