#!/bin/sh
# Start the one-time Google password form as a temporary container (exits after saving or 30 min).
# Run on the NAS as root. The link is sent to your phone via ntfy.
set -eu
docker rm -f takeout-pwform >/dev/null 2>&1 || true
docker run -d --rm --name takeout-pwform --network deploy_default \
  --env-file /volume1/takeout-work/secrets/app.env \
  -e WORK=/work -e NTFY_URL=http://ntfy:80/takeout -e TZ=America/Chicago \
  -p 8766:8766 -v /volume1/takeout-work:/work \
  takeout-app:latest python -m takeout.pwform
