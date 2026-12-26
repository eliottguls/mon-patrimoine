# Braquet : API FastAPI + interface déjà construite (frontend/dist)
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Europe/Paris HOME=/tmp PATRIMOINE_DATA=/data
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/app backend/app
COPY templates templates
COPY frontend/dist frontend/dist
COPY serveur/synchro.py serveur/synchro.py
WORKDIR /app/backend
# 127.0.0.1 : seul Tailscale, qui partage ce réseau, peut joindre l'app
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8765"]
