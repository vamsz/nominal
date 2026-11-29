FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml .
COPY app app
RUN pip install --no-cache-dir . && useradd -r app
COPY alembic.ini .
COPY migrations migrations
USER app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*' --root-path /api"]
# ^ api has no published port; only the web proxy can reach it, so trusting X-Forwarded-For is safe.
