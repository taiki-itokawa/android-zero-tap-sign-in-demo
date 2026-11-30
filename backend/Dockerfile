FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DB_PATH=/data/zerotap.db
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 demo && install -d -o demo /data
COPY *.py schema.sql ./
USER demo
EXPOSE 8080
CMD ["python", "app.py"]
