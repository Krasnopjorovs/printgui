# docker build -t printgui .
# docker run -d --name printgui --restart unless-stopped -p 8077:8077 \
#   -e PRINTER_HOST=192.168.1.50 -v printgui:/data printgui
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir "pillow>=8" qrcode cryptography \
 && mkdir /data && chown nobody /data

COPY printgui /app/printgui

ENV STATE_DIRECTORY=/data \
    LISTEN_PORT=8077 \
    PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8077
USER nobody
CMD ["python3", "/app/printgui/server.py"]
