# takeout-app: controller + workers + dashboard. Debian 13 slim, Python 3.12.
FROM python:3.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY src /app/src
WORKDIR /app
ENV PYTHONPATH=/app/src
CMD ["python", "-m", "takeout.downloader"]
