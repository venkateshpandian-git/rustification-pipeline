FROM python:3.12-slim
WORKDIR /app
COPY rustify_cli.py ollama_agent.py /app/
ENTRYPOINT ["python3", "/app/rustify_cli.py"]
