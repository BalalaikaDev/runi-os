# PrusaSlicer CLI behind a tiny FastAPI wrapper (see app.py).
# Ubuntu 24.04 ships PrusaSlicer 2.7.2 + the PrusaResearch vendor bundle (MINI/MINI+
# presets included). Everything from apt — no pip step, so no TLS-proxy CA dance.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        prusa-slicer python3-fastapi python3-uvicorn python3-multipart ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY app.py /srv/app.py
RUN mkdir -p /profiles /data/out

EXPOSE 7010
CMD ["python3", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7010"]
