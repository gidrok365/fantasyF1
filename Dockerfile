FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 F1F_CACHE_DIR=/data/cache PORT=8080
WORKDIR /app
COPY f1fantasy ./f1fantasy
COPY webapp ./webapp
RUN useradd -r -u 10001 app && mkdir -p /data/cache && chown -R app /data
USER app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3)"
CMD ["python", "-m", "f1fantasy.app"]
