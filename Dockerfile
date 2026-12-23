ARG PYTHON_BASE_IMAGE=python:3.12-slim-trixie
FROM ${PYTHON_BASE_IMAGE}

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NITRO_ENCLAVE_MODE=0 \
    SPACY_MODEL_NAME=en_core_web_md

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ffmpeg \
        libglib2.0-0t64 \
        libimage-exiftool-perl && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

# Debian 12 has OpenSSL 3.0, which cannot do post-quantum key exchange. 3.5.6 also has the fix for
# CVE-2026-2673. Python reports it as (3, 5, 0, 6, 0).
RUN python -c "import ssl, sys; sys.exit(ssl.OPENSSL_VERSION_INFO < (3, 5, 0, 6))"

# The base image has no bytecode of the standard library, so every media_decoder.py process would compile it again.
RUN python -m compileall -q -x site-packages /usr/local/lib/python3.12

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# With the local models, which python3 pii_model_files.py puts into pii-models/ before the build. Without those
# for text the server finds names, places and dates with the rules and an English model, much less well. Without
# those for pictures it does not start.
COPY . .
RUN useradd --create-home --uid 1000 appuser && \
    chown -R appuser:appuser /app

# Outgoing connections prefer hybrid key exchange, as in a compatibility release of the enclave.
ENV OPENSSL_CONF=/app/deployment/nitro/tls/compatibility.cnf
USER appuser
EXPOSE 5000
CMD ["gunicorn", "--workers=1", "--worker-class=scripts.nitro.gunicorn_worker.DeadlineThreadWorker", "--threads=4", "--timeout=300", "--graceful-timeout=60", "--keep-alive=75", "--max-requests=1000", "--max-requests-jitter=100", "--log-level=warning", "--bind=0.0.0.0:5000", "wsgi:app"]
