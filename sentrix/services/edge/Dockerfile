# Build context is the repository's `sentrix/` directory, not services/edge,
# because the image ships the cloud's UDAL adapter package verbatim. Copying
# those 29 adapters into the edge tree would fork them; shipping them keeps
# one source of truth for every camera quirk.
#   docker build -f services/edge/Dockerfile .
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 SENTRIX_STATE_DIR=/var/lib/sentrix
WORKDIR /opt/sentrix
RUN apt-get update && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*
COPY services/edge/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN groupadd -r sentrix && useradd -r -g sentrix -u 10004 sentrix \
 && mkdir -p /var/lib/sentrix && chown sentrix:sentrix /var/lib/sentrix
COPY --chown=sentrix:sentrix services/edge/ .
# The adapter bundle. udal_loader binds this directory to the `app.adapters`
# package name and shims the one cloud symbol it imports (app.core.logging),
# so the sources need no edge-specific modification.
COPY --chown=sentrix:sentrix services/api/app/adapters/ ./vendor/adapters/
USER sentrix
VOLUME ["/var/lib/sentrix"]
HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
  CMD python -m agent.agent --status || exit 1
CMD ["python", "-m", "agent.agent", "--run"]
