FROM python:3.12-slim

LABEL org.opencontainers.image.title="Karken" \
      org.opencontainers.image.version="1.2"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    DATABASE_URL=sqlite:////app/instance/kraken.db \
    UPLOAD_FOLDER=/app/instance/uploads

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/instance/uploads \
    && chown -R appuser:appuser /app

COPY --chown=appuser:appuser . .

USER appuser
EXPOSE 5000
VOLUME ["/app/instance"]

CMD ["sh", "-c", "flask --app app db upgrade && gunicorn --bind 0.0.0.0:${PORT:-5000} --workers 2 --access-logfile - --error-logfile - app:app"]
