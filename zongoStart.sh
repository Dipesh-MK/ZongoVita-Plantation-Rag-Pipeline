#!/usr/bin/env bash
# ==============================================================================
# ZongoVita Unified Multi-Service Launcher
# Launches:
#   1. Main Chat Website & Backend API  (Port 8000) -> http://localhost:8000
#   2. Observability Log Viewer          (Port 8101) -> http://127.0.0.1:8101
#   3. Knowledge Graph Visualizer        (Port 8102) -> http://127.0.0.1:8102
#   4. Live State & Memory Visualizer    (Port 8103) -> http://127.0.0.1:8103
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIPELINE_DIR="$SCRIPT_DIR/pdf-qa-pipeline"
WEBAPP_DIR="$SCRIPT_DIR/pdf-qa-webapp/backend"
LOG_DIR="$SCRIPT_DIR/.zongo_logs"

mkdir -p "$LOG_DIR"

# Resolve Python Virtual Environment
if [ -f "$PIPELINE_DIR/zongovita/bin/python" ]; then
    PYTHON_BIN="$PIPELINE_DIR/zongovita/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
else
    echo "ERROR: Could not find Python binary." >&2
    exit 1
fi

echo "================================================================================"
echo " Starting ZongoVita Services"
echo " Python binary: $PYTHON_BIN"
echo " Log directory: $LOG_DIR"
echo "================================================================================"

# Check if ports are available
check_port() {
    local port=$1
    if command -v lsof >/dev/null 2>&1; then
        if lsof -Pi :"$port" -sTCP:LISTEN -t >/dev/null 2>&1; then
            echo "WARNING: Port $port is already in use by process $(lsof -Pi :"$port" -sTCP:LISTEN -t | tr '\n' ' ')" >&2
        fi
    elif command -v nc >/dev/null 2>&1; then
        if nc -z 127.0.0.1 "$port" 2>/dev/null; then
            echo "WARNING: Port $port appears to be in use." >&2
        fi
    fi
}

check_port 8000
check_port 8101
check_port 8102
check_port 8103

# Service PIDs
PID_WEBAPP=""
PID_LOGGER=""
PID_GRAPH=""
PID_STATE=""

cleanup() {
    echo ""
    echo "Shutting down ZongoVita services..."
    
    if [ -n "$PID_WEBAPP" ] && kill -0 "$PID_WEBAPP" 2>/dev/null; then
        echo " - Stopping Main Chat Website (PID: $PID_WEBAPP)..."
        kill -TERM "$PID_WEBAPP" 2>/dev/null || true
    fi
    if [ -n "$PID_LOGGER" ] && kill -0 "$PID_LOGGER" 2>/dev/null; then
        echo " - Stopping Log Viewer (PID: $PID_LOGGER)..."
        kill -TERM "$PID_LOGGER" 2>/dev/null || true
    fi
    if [ -n "$PID_GRAPH" ] && kill -0 "$PID_GRAPH" 2>/dev/null; then
        echo " - Stopping Knowledge Graph Visualizer (PID: $PID_GRAPH)..."
        kill -TERM "$PID_GRAPH" 2>/dev/null || true
    fi
    if [ -n "$PID_STATE" ] && kill -0 "$PID_STATE" 2>/dev/null; then
        echo " - Stopping Live State & Memory Visualizer (PID: $PID_STATE)..."
        kill -TERM "$PID_STATE" 2>/dev/null || true
    fi

    # Wait for all processes to finish terminating
    wait 2>/dev/null || true
    echo "All ZongoVita services stopped cleanly."
}

trap cleanup SIGINT SIGTERM EXIT

# 1. Main Chat Website & Backend API (Port 8000)
echo "-> Starting Main Chat Website on http://localhost:8000 ..."
(
    cd "$WEBAPP_DIR"
    PYTHONPATH="$PIPELINE_DIR:$WEBAPP_DIR" "$PYTHON_BIN" -m uvicorn main:app --host 0.0.0.0 --port 8000
) > "$LOG_DIR/webapp.log" 2>&1 &
PID_WEBAPP=$!

# 2. Observability Log Viewer (Port 8101)
echo "-> Starting Observability Log Viewer on http://127.0.0.1:8101 ..."
(
    cd "$PIPELINE_DIR"
    PYTHONPATH="$PIPELINE_DIR" "$PYTHON_BIN" -m observability.log_server
) > "$LOG_DIR/logger.log" 2>&1 &
PID_LOGGER=$!

# 3. Knowledge Graph Visualizer (Port 8102)
echo "-> Starting Knowledge Graph Visualizer on http://127.0.0.1:8102 ..."
(
    cd "$PIPELINE_DIR"
    PYTHONPATH="$PIPELINE_DIR" "$PYTHON_BIN" -m graph.viz
) > "$LOG_DIR/graph.log" 2>&1 &
PID_GRAPH=$!

# 4. Live State & Memory Visualizer (Port 8103)
echo "-> Starting Live State & Memory Visualizer on http://127.0.0.1:8103 ..."
(
    cd "$PIPELINE_DIR"
    PYTHONPATH="$PIPELINE_DIR" "$PYTHON_BIN" state_viewer.py --port 8103 --host 127.0.0.1
) > "$LOG_DIR/state_viewer.log" 2>&1 &
PID_STATE=$!

# Give services a brief moment to bind ports
sleep 1.5

echo ""
echo "================================================================================"
echo " All ZongoVita Services are Running!"
echo "================================================================================"
echo " 1. Main Chat Website:             http://localhost:8000     [PID: $PID_WEBAPP]"
echo " 2. Observability Log Viewer:      http://127.0.0.1:8101     [PID: $PID_LOGGER]"
echo " 3. Knowledge Graph Visualizer:    http://127.0.0.1:8102     [PID: $PID_GRAPH]"
echo " 4. Live State & Memory Viewer:    http://127.0.0.1:8103     [PID: $PID_STATE]"
echo "================================================================================"
echo " Service logs are available in: $LOG_DIR/"
echo " Press [Ctrl+C] to stop all services simultaneously."
echo "================================================================================"

# Wait indefinitely until interrupted
wait
