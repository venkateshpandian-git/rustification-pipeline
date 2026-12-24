FROM rust:1.85-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY openapi.yaml /app/openapi.yaml
COPY k6-smoke.js /app/k6-smoke.js
COPY run.py /app/run.py
ENTRYPOINT ["python3", "/app/run.py"]
