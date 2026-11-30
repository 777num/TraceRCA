FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TRACERCA_DB=/data/tracerca.db

WORKDIR /app
COPY pyproject.toml README.md LICENSE requirements.lock ./
COPY src ./src
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock \
    && python -m pip install --no-cache-dir --no-deps . \
    && useradd --create-home --uid 10001 tracerca \
    && mkdir -p /data \
    && chown -R tracerca:tracerca /data

USER tracerca
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=2).read()"
ENTRYPOINT ["python", "-m", "tracerca.cli"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8765"]
