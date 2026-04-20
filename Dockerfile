FROM python:3.11-slim-bullseye
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NITRO_ENCLAVE_MODE=1 \
    SPACY_MODEL_NAME=en_core_web_md

# Install only runtime packages. Python dependencies in this repo resolve to wheels,
# so keeping compilers out of the image reduces pressure on the parent host disk.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        ffmpeg \
        iproute2 \
        libimage-exiftool-perl \
        tesseract-ocr \
        # Runtime libs commonly required by opencv-python on slim images
        libgl1 \
        libglib2.0-0 \
        libsm6 \
        libxext6 \
        libxrender1 && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

COPY requirements.txt .
RUN pip install --upgrade pip
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m spacy download "${SPACY_MODEL_NAME}"
COPY . .
RUN install -m 0755 /app/deployment/nitro/release/kmstool_enclave_cli /usr/local/bin/kmstool_enclave_cli && \
    chmod +x /app/scripts/nitro/entrypoint.sh /app/scripts/nitro/run_enclave.sh /app/scripts/nitro/run_parent_bridge.sh /app/scripts/nitro/terminate_enclave.sh
RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app
ENV NITRO_APP_USER=appuser
EXPOSE 5000
CMD ["/usr/local/bin/python3", "/app/scripts/nitro/enclave_bootstrap.py", "/usr/local/bin/gunicorn", "--chdir", "/app", "-w", "4", "--worker-class", "gthread", "--threads", "16", "--timeout", "300", "--graceful-timeout", "60", "--keep-alive", "75", "--log-level", "critical", "--access-logfile", "/dev/null", "--error-logfile", "/dev/null", "-b", "127.0.0.1:5000", "wsgi:app"]
