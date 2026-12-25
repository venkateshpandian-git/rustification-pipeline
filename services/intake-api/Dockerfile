FROM python:3.12-slim
WORKDIR /app
COPY services/intake-api/app.py /app/app.py
COPY services/admin-ui /app/admin-ui
ENV ADMIN_UI_DIR=/app/admin-ui
ENV SQLITE_PATH=/data/rustify.db
ENV STORAGE_ROOT=/data/s3
RUN mkdir -p /data/s3
EXPOSE 8080
CMD ["python3", "/app/app.py"]
