# Build from the repo root: docker build -f backend/Dockerfile .
FROM python:3.11-slim

WORKDIR /app
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/app backend/app
RUN pip install --no-cache-dir ./backend

COPY data data
ENV DATA_DIR=/app/data RUNTIME_DIR=/app/runtime LLM_PROVIDER=mock
EXPOSE 8000
WORKDIR /app/backend
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
