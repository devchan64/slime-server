FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SLIME_DATABASE_PATH=/var/lib/slime/world.sqlite3
WORKDIR /srv/slime
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 slime && install -d -o slime /var/lib/slime
COPY app/ ./app/
COPY slime_core/ ./slime_core/
COPY config/community-world.yaml ./config/community-world.yaml
USER slime
EXPOSE 18080
CMD ["python", "-m", "uvicorn", "app.community_api:create_community_api", "--factory", "--host", "0.0.0.0", "--port", "18080"]
