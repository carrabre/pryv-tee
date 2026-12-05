ARG PYTHON_BASE_IMAGE=python:3.12-slim-bookworm
FROM ${PYTHON_BASE_IMAGE}

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NITRO_ENCLAVE_MODE=0 \
    SPACY_MODEL_NAME=en_core_web_md

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        ffmpeg \
        libglib2.0-0 \
        libimage-exiftool-perl \
        tesseract-ocr && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . .
RUN useradd --create-home --uid 1000 appuser && \
    chown -R appuser:appuser /app

USER appuser
EXPOSE 5000
CMD ["gunicorn", "--workers=1", "--worker-class=gthread", "--threads=4", "--timeout=300", "--graceful-timeout=60", "--keep-alive=75", "--max-requests=1000", "--max-requests-jitter=100", "--log-level=warning", "--bind=0.0.0.0:5000", "wsgi:app"]
