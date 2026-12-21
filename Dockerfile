# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS web
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN --mount=type=bind,target=/src \
    useradd --system --uid 10001 --create-home dash2 \
    && install -d -o dash2 -g dash2 -m 0750 /previews \
    && pip install --no-cache-dir -r /src/requirements.txt \
    && cp -R /src/manage.py /src/dash2 /src/library /app/ \
    && DASH_SECRET_KEY=collectstatic python manage.py collectstatic --noinput \
    && chmod -R a+rX /app
USER dash2
EXPOSE 8080
CMD ["gunicorn", "dash2.wsgi:application", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "4", "--timeout", "60"]

FROM mwader/static-ffmpeg:8.1.1@sha256:735f84b905e00d5c618b667f0b053f83b1096f5fc404c607e6134bf2275a0e0a AS ffmpeg
FROM web AS media
COPY --from=ffmpeg /ffmpeg /ffprobe /usr/local/bin/
