FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Nur Abhängigkeiten zuerst -> nutzt den Docker-Layer-Cache.
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

# WebSocket-Protokoll (v2.2), Admin-Weboberflaeche und Firmware-HTTP (OTA-Download).
EXPOSE 8443 8010 8080

CMD ["python", "run_server.py"]
