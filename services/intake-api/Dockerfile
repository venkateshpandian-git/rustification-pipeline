FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir psycopg2-binary==2.9.10 boto3==1.36.26
COPY services/intake-api/app.py /app/app.py
COPY services/admin-ui /app/admin-ui
ENV ADMIN_UI_DIR=/app/admin-ui
ENV SQLITE_PATH=/data/rustify.db
ENV STORAGE_ROOT=/data/s3
RUN mkdir -p /data/s3
EXPOSE 8080
CMD ["python3", "/app/app.py"]
