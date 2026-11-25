"""Main FastAPI application for PDF Q&A Pipeline Webapp.

Treats ../pdf-qa-pipeline/ as a read-only library and imports tested modules:
- DedupService (exact hash + near-duplicate fuzzy matching)
- detect_regions (layout detection)
- OCR / table / figure VLM extractors
- Hierarchy assembler & chunker
- Storage Pydantic models (Document, Chunk)

Exposes REST and streaming APIs for:
- /documents: Upload, deduplication, live progress, revision confirmation, and chunk listing
- /llm: Local Ollama discovery, cloud provider connection, validation, and persistence
- /chat: Session management, SQLite pre-persistence, and token streaming
"""

import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# Add sibling pdf-qa-pipeline to Python path
CURRENT_DIR = Path(__file__).resolve().parent
PIPELINE_ROOT = CURRENT_DIR.parent.parent / "pdf-qa-pipeline"

if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from chat_store import chat_store
from routes import admin, auth, chat, documents, llm
from routes.review import router as review_router
from routes.web_sources import router as web_sources_router

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pdf_qa_webapp")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager: sets up SQLite tables and initial state."""
    logger.info("Starting up PDF QA Webapp backend...")
    logger.info("Connected SQLite database at: %s", chat_store.db_path)
    # Ensure tables exist
    chat_store._init_db()
    yield
    logger.info("Shutting down PDF QA Webapp backend...")


app = FastAPI(
    title="PDF Q&A Pipeline Webapp API",
    version="1.0.0",
    description="FastAPI backend integrating PDF ingestion, deduplication, VLM captioning, and chat sessions.",
    lifespan=lifespan,
)

# Enable CORS for frontend development and production
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allows all origins during development
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_no_cache_headers(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.endswith((".js", ".html", ".css")) or path == "/" or "/js/" in path:
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

# Register route modules
app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(documents.router, prefix="/documents", tags=["documents"])
app.include_router(llm.router, prefix="/llm", tags=["llm"])
app.include_router(chat.router, prefix="/chat", tags=["chat"])
app.include_router(review_router, prefix="/review", tags=["review"])
app.include_router(web_sources_router, prefix="/web", tags=["web_sources"])
app.include_router(admin.router, prefix="/admin", tags=["admin"])
app.include_router(admin.router, prefix="/api/admin", tags=["admin"])


@app.get("/health", tags=["system"])
async def health_check():
    """Health check endpoint to verify backend status and database connectivity."""
    db_ok = True
    try:
        with chat_store._get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception as e:
        logger.error("Database health check failed: %s", e)
        db_ok = False

    return {
        "status": "healthy" if db_ok else "degraded",
        "database": "connected" if db_ok else "unreachable",
        "pipeline_library_path": str(PIPELINE_ROOT),
    }


# Mount frontend static files and dedicated page routes
FRONTEND_DIR = CURRENT_DIR.parent / "frontend"
if FRONTEND_DIR.exists():
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    @app.get("/admin", include_in_schema=False)
    @app.get("/admin/", include_in_schema=False)
    async def serve_admin_page():
        return FileResponse(FRONTEND_DIR / "admin.html")

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")



if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
