FROM python:3.12-slim
# libgomp1 : calcul parallèle de LightGBM
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml .
COPY src ./src
RUN pip install --no-cache-dir .
ENV DATA_DIR=/app/data MODELS_DIR=/app/models
