# takeout-app: controller + workers + dashboard. Debian 13 slim, Python 3.12.

# The dashboard's web app (Next.js, static export): built here so the NAS needs no Node.
FROM node:24.22.2-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN NEXT_TELEMETRY_DISABLED=1 npm run build

FROM python:3.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# exiftool: pinned release (exiftool.org links its tarballs to SourceForge), verified against the SHA-256 published at https://exiftool.org/checksums.txt
ARG EXIFTOOL_VERSION=13.65
ARG EXIFTOOL_SHA256=bf3b7b3ab7da81a22245f53b77929cddcb1c5d22aeb9d77bb55905e265338b01
RUN apt-get update && apt-get install -y --no-install-recommends perl curl ca-certificates \
 && curl -fsSL -o /tmp/et.tgz "https://sourceforge.net/projects/exiftool/files/Image-ExifTool-${EXIFTOOL_VERSION}.tar.gz/download" \
 && echo "${EXIFTOOL_SHA256}  /tmp/et.tgz" | sha256sum -c - \
 && mkdir -p /opt/exiftool && tar -xzf /tmp/et.tgz -C /opt/exiftool --strip-components=1 \
 && ln -s /opt/exiftool/exiftool /usr/local/bin/exiftool \
 && rm /tmp/et.tgz && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/* \
 && exiftool -ver

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY src /app/src
COPY --from=web /web/out /app/web/out
WORKDIR /app
ENV PYTHONPATH=/app/src
CMD ["python", "-m", "takeout.downloader"]
