FROM rust:1.85-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY features /app/features
COPY run.py /app/run.py
ENTRYPOINT ["python3", "/app/run.py"]
