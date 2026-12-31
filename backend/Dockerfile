FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Reads the videos that creators upload.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Installed before the code is copied so code changes reuse this cached layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# For setting up the database. The server itself never runs migrations.
COPY alembic.ini ./
COPY migrations ./migrations

# Do not run the server as root.
RUN useradd --system --no-create-home creatoros
# A new volume takes over the owner of the directory where it is mounted.
RUN install -d -m 700 -o creatoros /data/media
USER creatoros

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
