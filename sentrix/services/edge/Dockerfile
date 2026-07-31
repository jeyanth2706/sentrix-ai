FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 SENTRIX_STATE_DIR=/var/lib/sentrix
WORKDIR /opt/sentrix
RUN apt-get update && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN groupadd -r sentrix && useradd -r -g sentrix -u 10004 sentrix \
 && mkdir -p /var/lib/sentrix && chown sentrix:sentrix /var/lib/sentrix
COPY --chown=sentrix:sentrix . .
USER sentrix
VOLUME ["/var/lib/sentrix"]
HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
  CMD python -m agent.agent --status || exit 1
CMD ["python", "-m", "agent.agent", "--run"]
