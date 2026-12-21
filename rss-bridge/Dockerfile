FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    BRIDGE_CONFIG=/config/bridge.json \
    BRIDGE_CACHE_DIR=/cache

WORKDIR /app

COPY app.py /app/app.py
COPY xhs_importer.py /app/xhs_importer.py

RUN mkdir -p /cache \
    && addgroup -S bridge \
    && adduser -S -G bridge -H bridge \
    && chown -R bridge:bridge /app /cache

USER bridge

EXPOSE 8080

CMD ["python", "/app/app.py"]