# Multi-architecture Dockerfile for ZongoVita (supports linux/amd64 and linux/arm64 / Apple Silicon)
FROM python:3.11-slim

ARG TARGETARCH

LABEL org.opencontainers.image.source="https://github.com/Dipesh-MK/ZongoVita-Plantation-Rag-Pipeline" \
      org.opencontainers.image.description="ZongoVita Enterprise Multimodal RAG and Regulatory Intelligence Platform" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    EMBEDDER_DEVICE=cpu \
    ZONGOVITA_HOST=0.0.0.0 \
    ZONGOVITA_LOCAL_HOST=0.0.0.0 \
    OLLAMA_BASE_URL=http://host.docker.internal:11434

WORKDIR /app

# Install minimal system dependencies (tesseract-ocr for scanned PDF OCR, curl for healthchecks)
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    libtesseract-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install CPU-lean PyTorch on amd64 (avoids multi-GB CUDA wheels); standard ARM64 wheel on Apple Silicon
RUN if [ "$TARGETARCH" = "amd64" ]; then \
        pip install --no-cache-dir "torch>=2.3.0" --index-url https://download.pytorch.org/whl/cpu; \
    else \
        pip install --no-cache-dir "torch>=2.3.0"; \
    fi

# Install remaining ZongoVita Python dependencies without overwriting the CPU torch wheel on amd64
COPY pdf-qa-pipeline/requirements.txt /tmp/pipeline-requirements.txt
COPY pdf-qa-webapp/backend/requirements.txt /tmp/webapp-requirements.txt
RUN grep -vE '^torch(>=|==|$)' /tmp/pipeline-requirements.txt > /tmp/pipeline-no-torch.txt && \
    pip install --no-cache-dir -r /tmp/pipeline-no-torch.txt -r /tmp/webapp-requirements.txt && \
    rm -f /tmp/pipeline-requirements.txt /tmp/pipeline-no-torch.txt /tmp/webapp-requirements.txt

# Copy project source and ensure writable runtime data/log directories exist
COPY . /app
RUN mkdir -p \
    /app/.zongo_logs \
    /app/pdf-qa-pipeline/data/qdrant \
    /app/pdf-qa-pipeline/data/uploads \
    /app/pdf-qa-pipeline/data/images \
    /app/pdf-qa-webapp/backend/data/uploads \
    /app/pdf-qa-webapp/backend/data/staging \
    /app/pdf-qa-webapp/backend/data/images

EXPOSE 8000 8088 8101 8102 8103 8104

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["python", "start_zongovita.py", "--no-ollama", "--host", "0.0.0.0", "--local-host", "0.0.0.0"]
