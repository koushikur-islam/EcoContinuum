# This initial image is for validating the FFmpeg execution path. Record the
# resulting image ID; pin the base digest and packages for final experiments.
FROM ubuntu:24.04
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
ENTRYPOINT ["ffmpeg"]
