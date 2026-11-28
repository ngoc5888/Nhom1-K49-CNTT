FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN addgroup --system lms && adduser --system --ingroup lms lms \
    && mkdir -p /app/instance /app/uploads /app/backups \
    && chown -R lms:lms /app

USER lms

EXPOSE 5000

CMD ["gunicorn", "--workers", "4", "--threads", "2", "--bind", "0.0.0.0:5000", "--access-logfile", "-", "wsgi:app"]
