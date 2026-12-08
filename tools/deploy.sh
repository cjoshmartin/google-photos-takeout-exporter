#!/bin/sh
# Deploy src/ + web/ + docker/ + deploy/ to the NAS, rebuild the app image and restart the dashboard.
# The takeout-pipeline and takeout-dashboard containers mount src/ and serve web/out from the NAS disk.
# Refuses to deploy if any Python file fails to compile or the web app fails to build (TypeScript
# errors fail the build). Usage: tools/deploy.sh SSH_CONFIG
set -eu
CFG=${1:?ssh config path}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
python3 -m py_compile src/takeout/*.py
sh -n agent/takeout-agent.sh
(cd web && npm ci --no-audit --no-fund --silent && NEXT_TELEMETRY_DISABLED=1 npm run build >/dev/null)
tar -cf - src docker deploy requirements.txt | ssh -F "$CFG" nas 'tar --no-same-owner -xf - -C /volume1/takeout-work/app' 2>/dev/null
# the web app: unpack beside the live copy, then swap it in with one rename (no half-copied pages)
tar -C web/out -cf - . | ssh -F "$CFG" nas 'W=/volume1/takeout-work/app/web; rm -rf $W/out.new && mkdir -p $W/out.new && tar --no-same-owner -xf - -C $W/out.new && [ -f $W/out.new/index.html ] && { [ ! -d $W/out ] || mv $W/out $W/out.old; } && mv $W/out.new $W/out && rm -rf $W/out.old' 2>/dev/null
tar -cf - web/package.json web/package-lock.json web/next.config.ts web/tsconfig.json web/app web/components web/lib | ssh -F "$CFG" nas 'tar --no-same-owner -xf - -C /volume1/takeout-work/app' 2>/dev/null
OUT=$(ssh -F "$CFG" nas 'sudo -n env PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin sh -c "set -e; cp /volume1/takeout-work/app/deploy/docker-compose.yml /volume1/takeout-work/deploy/; cd /volume1/takeout-work/deploy; docker-compose build -q app; docker restart takeout-dashboard >/dev/null"' 2>&1) || { echo "$OUT" | grep -v -E 'post-quantum|store now|pq.html'; echo "DEPLOY FAILED"; exit 1; }
echo "$OUT" | grep -v -E 'post-quantum|store now|pq.html' || true
echo "deployed (the dashboard restarted; the pipeline reads src/ from disk but needs a restart to load Python changes)"
