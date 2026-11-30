FROM python:3.12-slim
# ffmpeg: STANAG 4609 transport streams are remuxed (stream copy, no re-encode) to MP4 so browsers can play them
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml .
COPY app app
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir . && useradd -r app  # pip: base-image CVEs
COPY alembic.ini .
COPY migrations migrations
USER app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${API_WORKERS:-4} --proxy-headers --forwarded-allow-ips '*' --root-path /api"]
# ^ api has no published port; only the web proxy can reach it, so trusting X-Forwarded-For is safe.
