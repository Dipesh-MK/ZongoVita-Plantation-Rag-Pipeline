"""Cross-platform compatibility tests for launcher, device selection, OCR, and Ollama config."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pymupdf
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_ROOT = REPO_ROOT / "pdf-qa-pipeline"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

import start_zongovita
from ingestion.extractors import ocr_extractor
from ingestion.layout.detector import Region
from observability import llm_client
from retrieval import embedder


# ---------------------------------------------------------------------------
# Launcher (start_zongovita.py)
# ---------------------------------------------------------------------------

def test_launcher_build_pythonpath_uses_os_pathsep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONPATH", "/existing/path")
    joined = start_zongovita.build_pythonpath(Path("/a"), Path("/b"))
    expected = os.pathsep.join([str(Path("/a")), str(Path("/b")), "/existing/path"])
    assert joined == expected


def test_launcher_resolves_windows_and_posix_venvs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start_zongovita, "_is_env_ready", lambda _: False)

    # Simulate Windows venv layout
    win_py = tmp_path / ".venv" / "Scripts" / "python.exe"
    win_py.parent.mkdir(parents=True)
    win_py.write_text("", encoding="utf-8")
    monkeypatch.setattr(start_zongovita.platform, "system", lambda: "Windows")
    assert start_zongovita.resolve_python_executable(tmp_path) == str(win_py)

    # Simulate macOS / Linux venv layout
    unix_py = tmp_path / "pdf-qa-pipeline" / "zongovita" / "bin" / "python"
    unix_py.parent.mkdir(parents=True)
    unix_py.write_text("", encoding="utf-8")
    monkeypatch.setattr(start_zongovita.platform, "system", lambda: "Darwin")
    assert start_zongovita.resolve_python_executable(tmp_path) == str(unix_py)


def test_launcher_port_probe_detects_bound_socket() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        bound_port = srv.getsockname()[1]
        assert start_zongovita.is_port_in_use(bound_port) is True

    # Port should be closed now
    assert start_zongovita.is_port_in_use(bound_port) is False


def test_launcher_service_specs_and_dry_run(tmp_path: Path) -> None:
    specs = start_zongovita.build_service_specs(
        repo_root=REPO_ROOT,
        python_bin=sys.executable,
        log_dir=tmp_path,
        reload=False,
    )
    ports = {s.port for s in specs}
    assert {8000, 8088, 8101, 8102, 8103}.issubset(ports)
    webapp_spec = next(s for s in specs if s.port == 8000)
    assert "--reload" not in webapp_spec.cmd
    assert webapp_spec.cwd == REPO_ROOT / "pdf-qa-webapp" / "backend"
    assert start_zongovita.main(["--dry-run"]) == 0


def test_launcher_ollama_url_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "host.docker.internal:11434/")
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    assert start_zongovita.resolve_ollama_url() == "http://host.docker.internal:11434"


# ---------------------------------------------------------------------------
# Compute Device Auto-Detection (CUDA -> Apple MPS -> CPU)
# ---------------------------------------------------------------------------

def test_embedder_detect_device_supports_mps_and_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMBEDDER_DEVICE", raising=False)
    monkeypatch.setattr(embedder.torch.cuda, "is_available", lambda: False)

    # Apple Silicon MPS available
    monkeypatch.setattr(
        embedder.torch,
        "backends",
        SimpleNamespace(mps=SimpleNamespace(is_available=lambda: True)),
        raising=False,
    )
    assert embedder._detect_device() == "mps"

    # Neither CUDA nor MPS available -> CPU
    monkeypatch.setattr(
        embedder.torch,
        "backends",
        SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
        raising=False,
    )
    assert embedder._detect_device() == "cpu"

    # Explicit override always wins
    monkeypatch.setenv("EMBEDDER_DEVICE", "cpu")
    assert embedder._detect_device() == "cpu"


# ---------------------------------------------------------------------------
# Cross-Platform OCR Extractor (Digital PDF + Tesseract + RapidOCR Fallback)
# ---------------------------------------------------------------------------

def _create_temp_pdf(pdf_path: Path, text: str = "", scanned_blank: bool = False) -> tuple[Path, Region]:
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=200)
    if not scanned_blank and text:
        page.insert_text((40, 60), text, fontsize=14)
    else:
        # Draw a solid shape with no text layer to simulate a scanned image page
        page.draw_rect(pymupdf.Rect(20, 20, 300, 120), color=(0, 0, 0), fill=(0.95, 0.95, 0.95))
    doc.save(str(pdf_path))
    doc.close()
    return pdf_path, Region(page=0, block_type="text", bbox=[0.0, 0.0, 400.0, 200.0])


def test_ocr_extractor_digital_pdf_exact_text(tmp_path: Path) -> None:
    pdf_path, region = _create_temp_pdf(tmp_path / "digital.pdf", text="ISO Class 5 Cleanroom Airflow")
    result = ocr_extractor.extract_text_region(str(pdf_path), region)
    assert "ISO Class 5 Cleanroom Airflow" in result["content"]
    assert result["ocr_confidence"] == 1.0


def test_ocr_extractor_uses_rapidocr_fallback_when_tesseract_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_path, region = _create_temp_pdf(tmp_path / "scanned.pdf", scanned_blank=True)
    monkeypatch.setattr(ocr_extractor, "find_tesseract_binary", lambda: None)

    fake_rapidocr = MagicMock(return_value=([[[[0, 0], [10, 0], [10, 10], [0, 10]], "Boiler Pressure 120 PSI", 0.94]], 0.1))
    monkeypatch.setattr(ocr_extractor, "_rapidocr_engine", fake_rapidocr)

    # Inject lightweight stub module so rapidocr_onnxruntime import succeeds cleanly in tests
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", SimpleNamespace(RapidOCR=lambda: fake_rapidocr))

    result = ocr_extractor.extract_text_region(str(pdf_path), region)
    assert result["content"] == "Boiler Pressure 120 PSI"
    assert result["ocr_confidence"] == pytest.approx(0.94)


def test_ocr_extractor_graceful_when_no_ocr_backend_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf_path, region = _create_temp_pdf(tmp_path / "scanned_no_ocr.pdf", scanned_blank=True)
    monkeypatch.setattr(ocr_extractor, "find_tesseract_binary", lambda: None)
    monkeypatch.setattr(ocr_extractor, "_ocr_with_rapidocr", MagicMock(side_effect=ImportError("no rapidocr")))

    result = ocr_extractor.extract_text_region(str(pdf_path), region)
    assert result == {"content": "", "ocr_confidence": 0.0}


# ---------------------------------------------------------------------------
# Dynamic OLLAMA_BASE_URL Resolution
# ---------------------------------------------------------------------------

def test_llm_client_respects_ollama_base_url_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODEL", "qwen2.5:7b")
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434/")
    cfg = llm_client.get_active_llm_config()
    assert cfg["provider"] == "ollama"
    assert cfg["model"] == "qwen2.5:7b"
    assert cfg["base_url"] == "http://host.docker.internal:11434"
