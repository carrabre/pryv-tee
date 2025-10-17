# syntax=docker/dockerfile:1
FROM python:3.13.6-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --upgrade pip
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m spacy download en_core_web_lg
COPY . .
EXPOSE 5000
CMD ["gunicorn", "-w", "4", "--worker-class", "gthread", "--threads", "16", "--timeout", "300", "--graceful-timeout", "60", "--keep-alive", "75", "-b", "0.0.0.0:5000", "wsgi:app"]
