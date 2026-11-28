FROM python:3.12.12-slim-bookworm

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/ecocontinuum
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/

# A fixed input makes matched policy runs repeatable. The first artifact uses
# pre-staged input; transfer experiments will use a separate data path.
RUN ffmpeg -hide_banner -loglevel error -f lavfi \
    -i "testsrc2=size=1280x720:rate=24" -t 12 \
    -c:v libx264 -preset veryfast -pix_fmt yuv420p sample.mp4

ENV PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["gunicorn", "--workers", "1", "--threads", "4", "--timeout", "180", "--bind", "0.0.0.0:8080", "app.service:app"]
