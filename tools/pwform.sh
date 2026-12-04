#!/bin/sh
# OPTIONAL (only with AUTO_SIGNIN=1; see README "Automatic sign-in"): start the one-time Google password
# form as a temporary container. It exits after saving or after 30 min; the link is sent via ntfy.
# Run on the NAS as root. NAS_HOSTS (in secrets/app.env) lists the addresses your phone can reach.
set -eu
docker rm -f takeout-pwform >/dev/null 2>&1 || true
docker run -d --rm --name takeout-pwform --network deploy_default \
  --env-file /volume1/takeout-work/secrets/app.env \
  -e WORK=/work -e NTFY_URL=http://ntfy:80/takeout -e TZ="${TZ:-UTC}" \
  -p 8766:8766 -v /volume1/takeout-work:/work \
  takeout-app:latest python -m takeout.pwform
