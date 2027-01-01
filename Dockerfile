FROM python:3.15-slim

LABEL org.opencontainers.image.title="Laadplanner" \
      org.opencontainers.image.licenses="MIT"

# only the standard library; tzdata so the time zone is always right
RUN pip install --no-cache-dir tzdata==2025.2 && mkdir /data

WORKDIR /app
COPY app/ /app/
COPY homey/Accu-Uitvoerder.js /app/Accu-Uitvoerder.js

ENV DASHBOARD_DB=/data/accu.db \
    DASHBOARD_PORT=8080 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('DASHBOARD_PORT', '8080'), timeout=4)"
CMD ["python", "server.py"]
