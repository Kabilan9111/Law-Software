
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries 5 -r requirements.txt

COPY backend/ ./backend/
COPY frontend/ ./frontend/
COPY demo_samples/ ./demo_samples/

ENV TESSERACT_CMD=/usr/bin/tesseract
ENV PYTHONPATH=/app/backend

CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
