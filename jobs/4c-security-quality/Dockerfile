FROM rust:1.85-slim
RUN rustup component add clippy && apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY run.py /app/run.py
ENTRYPOINT ["python3", "/app/run.py"]
