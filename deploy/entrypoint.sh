#!/usr/bin/env bash
# Seed the demo cases (idempotent) then start the requested role.
# $SERVICE = "voice" -> FastAPI Gemini-voice server; anything else -> Streamlit dashboard.
# Cloud Run provides $PORT.
set -euo pipefail

python /app/deploy/seed_demo.py || echo "[entrypoint] seed step skipped"

PORT="${PORT:-8080}"

if [ "${SERVICE:-dashboard}" = "voice" ]; then
  echo "[entrypoint] starting VOICE server on :$PORT"
  exec uvicorn gemini_live:app --host 0.0.0.0 --port "$PORT"
else
  echo "[entrypoint] starting DASHBOARD on :$PORT"
  exec streamlit run app.py \
    --server.port "$PORT" --server.address 0.0.0.0 \
    --server.headless true --browser.gatherUsageStats false \
    --server.enableCORS false --server.enableXsrfProtection false
fi
