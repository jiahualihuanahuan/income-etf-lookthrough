# income-etf-lookthrough — Python standard library only (no pip install, no API keys).
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8093 HOST=0.0.0.0 TZ=America/Toronto
WORKDIR /app
COPY app ./app
COPY web ./web
COPY scripts ./scripts
COPY config ./config
COPY tests ./tests
RUN python -m unittest discover -s tests -t . -q
EXPOSE 8093
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8093/healthz', timeout=4)"
CMD ["python", "-m", "app.server"]
