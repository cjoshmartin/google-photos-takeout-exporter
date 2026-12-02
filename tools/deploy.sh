#!/bin/sh
# Deploy src/ + docker/ + deploy/ to the NAS and rebuild/restart the app container.
# Refuses to deploy if any Python file fails to compile. Usage: tools/deploy.sh SSH_CONFIG
set -eu
CFG=${1:?ssh config path}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
python3 -m py_compile src/takeout/*.py
sh -n agent/takeout-agent.sh
tar -cf - src docker deploy requirements.txt | ssh -F "$CFG" nas 'tar -xf - -C /volume1/takeout-work/app' 2>/dev/null
OUT=$(ssh -F "$CFG" nas 'sudo -n env PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin sh -c "set -e; cp /volume1/takeout-work/app/deploy/docker-compose.yml /volume1/takeout-work/deploy/; cd /volume1/takeout-work/deploy; docker-compose build -q app; docker-compose up -d app"' 2>&1) || { echo "$OUT" | grep -v -E 'post-quantum|store now|pq.html'; echo "DEPLOY FAILED"; exit 1; }
echo "$OUT" | grep -v -E 'post-quantum|store now|pq.html' || true
echo "deployed"
