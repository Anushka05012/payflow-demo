FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY migrations ./migrations
ARG PAYFLOW_VERSION=dev
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 PAYFLOW_VERSION=$PAYFLOW_VERSION
EXPOSE 8080
CMD ["python", "-m", "payflow.api"]
