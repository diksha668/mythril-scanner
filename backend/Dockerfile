# Mythril + solc + Z3 come from the official image; we add a thin API layer on top.
# Build from the repo root so the web page is included (docker-compose.yml does this).
FROM mythril/myth:latest

USER root
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /srv
COPY backend/requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt \
    || pip3 install --no-cache-dir --break-system-packages -r requirements.txt

COPY backend/app ./app
COPY frontend ./frontend

# Unprivileged runtime user.
RUN useradd --create-home --uid 10001 api \
    && mkdir -p /tmp/mythril-jobs \
    && chown -R api:api /tmp/mythril-jobs
USER api

# Pre-fetch common solc versions so analyses work without outbound network.
# Override at build time:  --build-arg SOLC_VERSIONS="0.8.24 0.8.19"
ARG SOLC_VERSIONS="0.8.20 0.7.6 0.6.12 0.5.17 0.4.26"
RUN for v in $SOLC_VERSIONS; do \
      python3 -c "import solcx,sys; solcx.install_solc(sys.argv[1])" "$v" || exit 1; \
    done

ENV MYTH_BIN=myth WORK_DIR=/tmp/mythril-jobs FRONTEND_DIR=/srv/frontend
EXPOSE 8000

# The base image's entrypoint is `myth`; reset it.
ENTRYPOINT []
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
