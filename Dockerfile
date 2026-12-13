# TrueUp AI — single image, two roles (dashboard | voice) selected by $SERVICE.
# Runs in DEMO mode (no Tally, no Bolna): Gemini runs on Vertex AI via the
# Cloud Run service account (no key file). Secrets (.env) are never copied in.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    DATA_SOURCE=demo \
    TALLY_WRITE_MODE=mock \
    GOOGLE_GENAI_USE_VERTEXAI=true \
    GOOGLE_CLOUD_LOCATION=us-central1 \
    GEMINI_TEXT_LOCATION=global \
    DEMO_TODAY=2026-12-12 \
    DB_PATH=/tmp/cfo_pulse.db

WORKDIR /app

COPY requirements-docker.txt .
RUN pip install --no-cache-dir -r requirements-docker.txt

COPY . .
RUN chmod +x /app/deploy/entrypoint.sh

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
