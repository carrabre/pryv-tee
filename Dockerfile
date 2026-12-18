ARG PYTHON_BASE_IMAGE=python:3.12-slim-trixie
FROM ${PYTHON_BASE_IMAGE}
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NITRO_ENCLAVE_MODE=1 \
    OPENSSL_CONF=/app/deployment/nitro/tls/compatibility.cnf \
    SPACY_MODEL_NAME=en_core_web_md

# Keep the enclave image lean so Nitro builds can fit on the small parent host.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ffmpeg \
        iproute2 \
        libimage-exiftool-perl \
        openssl \
        tesseract-ocr \
        libglib2.0-0t64 && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

RUN python -c "import ssl, sys; sys.exit(ssl.OPENSSL_VERSION_INFO < (3, 5))"

COPY requirements-enclave.txt requirements-enclave-redactor.txt ./
RUN pip install --upgrade pip
RUN pip install --no-cache-dir -r requirements-enclave.txt
RUN pip install --no-cache-dir -r requirements-enclave-redactor.txt
RUN pip install --no-cache-dir --no-deps presidio_image_redactor==0.0.62
RUN python -m spacy download "${SPACY_MODEL_NAME}"
COPY . .
RUN install -m 0755 /app/deployment/nitro/release/kmstool_enclave_cli /usr/local/bin/kmstool_enclave_cli && \
    chmod +x /app/scripts/nitro/entrypoint.sh /app/scripts/nitro/run_enclave.sh /app/scripts/nitro/run_parent_bridge.sh /app/scripts/nitro/terminate_enclave.sh
RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app
ENV NITRO_APP_USER=appuser
EXPOSE 5000
CMD ["/usr/local/bin/python3", "/app/scripts/nitro/enclave_bootstrap.py", "/usr/local/bin/gunicorn", "--chdir", "/app", "-w", "4", "--worker-class", "gthread", "--threads", "16", "--timeout", "300", "--graceful-timeout", "60", "--keep-alive", "75", "--log-level", "critical", "--access-logfile", "/dev/null", "--error-logfile", "/dev/null", "-b", "127.0.0.1:5000", "wsgi:app"]
