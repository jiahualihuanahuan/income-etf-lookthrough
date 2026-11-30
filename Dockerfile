# income-etf-lookthrough — one image for the web app, the weekly scheduler and the refresh job.
# The web app is standard-library Python; the refresh job adds Playwright (headless Chromium, for
# the Cboe screener API), openpyxl (xlsx holdings) and poppler-utils (pdftotext, Mulvihill fact sheets).
# libatomic1 is needed by the Node driver bundled with Playwright.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8093 HOST=0.0.0.0 TZ=America/Toronto \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /app
COPY requirements-refresh.txt ./
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils libatomic1 \
 && pip install --no-cache-dir -r requirements-refresh.txt \
 && python -m playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/* /root/.cache
COPY app ./app
COPY web ./web
COPY scripts ./scripts
COPY refresh ./refresh
COPY config ./config
COPY tests ./tests
RUN python -m unittest discover -s tests -t . -q
EXPOSE 8093
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8093/healthz', timeout=4)"
CMD ["python", "-m", "app.server"]
