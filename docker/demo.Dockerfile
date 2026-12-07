FROM python:3.11-slim
ARG SERVICE_DIR=.
WORKDIR /app
COPY ${SERVICE_DIR}/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ${SERVICE_DIR} .
COPY shared ./shared
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
