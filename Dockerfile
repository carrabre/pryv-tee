FROM python:3.11-slim-bullseye
WORKDIR /app

# Install essential build tools so dependencies like NumPy can compile if wheels are unavailable.
RUN apt-get update && \
    apt-get install -y build-essential gcc g++ && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --upgrade pip
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m spacy download en_core_web_lg
COPY . .
EXPOSE 5000
CMD ["gunicorn", "-w", "4", "--worker-class", "gthread", "--threads", "16", "--timeout", "300", "--graceful-timeout", "60", "--keep-alive", "75", "-b", "0.0.0.0:5000", "wsgi:app"]
