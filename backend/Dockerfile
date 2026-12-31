FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Installed before the code is copied so code changes reuse this cached layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# For setting up the database. The server itself never runs migrations.
COPY alembic.ini ./
COPY migrations ./migrations

# Do not run the server as root.
RUN useradd --system --no-create-home creatoros
USER creatoros

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
