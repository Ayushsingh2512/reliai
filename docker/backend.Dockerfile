FROM python:3.11-slim

WORKDIR /app

COPY backend/pyproject.toml ./
RUN mkdir app && touch app/__init__.py && pip install --no-cache-dir -e '.[dev]'
COPY backend/ /app/

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
