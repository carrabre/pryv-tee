FROM python:3.11-slim-bullseye
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install essential build tools so dependencies like NumPy can compile if wheels are unavailable,
# and add Tesseract OCR which the app requires at startup.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential gcc g++ \
        ffmpeg \
        tesseract-ocr \
        # Runtime libs commonly required by opencv-python on slim images
        libgl1 \
        libglib2.0-0 \
        libsm6 \
        libxext6 \
        libxrender1 && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --upgrade pip
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m spacy download en_core_web_lg
COPY . .
RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app
USER appuser
EXPOSE 5000
CMD ["gunicorn", "-w", "4", "--worker-class", "gthread", "--threads", "16", "--timeout", "300", "--graceful-timeout", "60", "--keep-alive", "75", "-b", "0.0.0.0:5000", "wsgi:app"]
