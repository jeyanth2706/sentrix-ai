# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
      curl build-essential libpq-dev \
 && rm -rf /var/lib/apt/lists/*

FROM base AS deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

FROM deps AS runtime
# Never run as root.
RUN groupadd -r sentrix && useradd -r -g sentrix -u 10001 sentrix
COPY --chown=sentrix:sentrix . .
USER sentrix
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://localhost:8000/live || exit 1
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--workers","4","--proxy-headers","--forwarded-allow-ips","*"]
