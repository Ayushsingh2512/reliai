FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN --network=none --mount=type=bind,from=wheelhouse,source=/,target=/wheelhouse,ro \
    python -m pip install --no-cache-dir --no-index --only-binary=:all: --find-links=/wheelhouse -r requirements.txt

COPY main.py .
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
