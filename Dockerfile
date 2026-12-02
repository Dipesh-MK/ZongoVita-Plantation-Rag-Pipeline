# Multi-architecture Dockerfile for ZongoVita (supports linux/amd64 and linux/arm64 / Apple Silicon)
FROM python:3.11-slim

ARG TARGETARCH

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ZONGOVITA_HOST=0.0.0.0 \
    ZONGOVITA_LOCAL_HOST=0.0.0.0 \
    OLLAMA_BASE_URL=http://host.docker.internal:11434

WORKDIR /app

# Install minimal system dependencies (tesseract-ocr for scanned PDF fallback)
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    libtesseract-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install CPU-lean PyTorch first to avoid pulling multi-GB CUDA runtime wheels
RUN if [ "$TARGETARCH" = "amd64" ]; then \
        pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu; \
    else \
        pip install --no-cache-dir torch; \
    fi

# Install ZongoVita Python dependencies
COPY pdf-qa-pipeline/requirements.txt /app/pdf-qa-pipeline/requirements.txt
COPY pdf-qa-webapp/backend/requirements.txt /app/pdf-qa-webapp/backend/requirements.txt
RUN pip install --no-cache-dir \
    -r /app/pdf-qa-pipeline/requirements.txt \
    -r /app/pdf-qa-webapp/backend/requirements.txt

# Copy project source
COPY . /app

EXPOSE 8000 8088 8101 8102 8103 8104

CMD ["python", "start_zongovita.py", "--no-ollama", "--host", "0.0.0.0", "--local-host", "0.0.0.0"]
