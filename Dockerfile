# Mealie Companion
# Builds on any x86-64 or ARM machine; no library needs AVX2 or newer CPU features.
# A fixed version, so a build today is the same as one next month. Raise it now and then for security fixes.
FROM python:3.12.16-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    DATA_DIR=/data \
    PUID=99 \
    PGID=100 \
    WEB_PORT=9926

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY companion/ ./companion/
# The release notes, for the Version page
COPY CHANGELOG.md ./companion/
# `docker exec mealie-companion companion status` (and the other commands)
RUN printf '#!/bin/sh\nexec python -m companion "$@"\n' > /usr/local/bin/companion \
    && chmod 755 /usr/local/bin/companion

VOLUME /data
# The web page. Change WEB_PORT only if the container has no port mapping (host network).
EXPOSE 9926

# What this build is, for the Version page. CI fills these in; without them Companion says that it does not know.
ARG BUILD_REPO=""
ARG BUILD_REF=""
ARG BUILD_COMMIT=""
ARG BUILD_DATE=""
ARG BUILD_RUN=""
RUN printf '{"repo":"%s","ref":"%s","commit":"%s","date":"%s","run":"%s"}\n' \
    "$BUILD_REPO" "$BUILD_REF" "$BUILD_COMMIT" "$BUILD_DATE" "$BUILD_RUN" > companion/build.json

# Starts as root only to hand /data to PUID:PGID, then drops to that user.
# Healthy = status.json shows a recent good cycle and no hard problem (token, self-test,
# writing stopped, lost cutoff). A short Mealie outage stays healthy for STALE_SECONDS.
HEALTHCHECK --interval=60s --timeout=15s --start-period=90s --retries=2 \
    CMD ["python", "-m", "companion", "healthcheck"]

ENTRYPOINT ["python", "-m", "companion"]
CMD ["run"]
