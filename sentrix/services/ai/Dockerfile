FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN groupadd -r sentrix && useradd -r -g sentrix -u 10002 sentrix
COPY --chown=sentrix:sentrix . .
USER sentrix
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -fsS http://localhost:8100/health || exit 1
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8100"]
