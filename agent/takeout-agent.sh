#!/bin/sh
# takeout-agent: runs on DSM as root (Task Scheduler, Boot-up trigger) and performs a small
# ALLOW-LIST of host actions requested by the takeout-app container via JSON files in
# /volume1/takeout-work/agent/queue. Anything not listed below is rejected and logged.
#
# Request file: {"action": "...", ...}  -> result written to agent/done/<same name>.result
set -u
W=/volume1/takeout-work/agent
Q=$W/queue; D=$W/done; LOG=$W/agent.log
PATH=/usr/syno/sbin:/usr/syno/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
mkdir -p "$Q" "$D"

log() { echo "$(date '+%Y-%m-%dT%H:%M:%S') $*" >> "$LOG"; }
# Tiny JSON string getter (values we accept are simple strings; no nested objects).
jget() { sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$1" | head -1; }

ALLOWED_SHARES="photo homes takeout-work"
ALLOWED_PKGS="SynologyDrive CloudSync"

in_list() { for x in $2; do [ "$x" = "$1" ] && return 0; done; return 1; }

handle() {
  f=$1; a=$(jget "$f" action)
  case "$a" in
    snapshot.create)
      s=$(jget "$f" share); in_list "$s" "$ALLOWED_SHARES" || { echo "error: share not allowed"; return; }
      desc=$(jget "$f" desc | tr -cd '[:alnum:] .,:()/-')
      synowebapi --exec api=SYNO.Core.Share.Snapshot method=create version=1 name="\"$s\"" \
        snapinfo="{\"desc\":\"$desc\",\"lock\":true}" 2>/dev/null | sed -n 's/.*"data" : "\(GMT[^"]*\)".*/ok \1/p' ;;
    snapshot.delete)
      s=$(jget "$f" share); n=$(jget "$f" name | tr -cd '[:alnum:].-')
      in_list "$s" "$ALLOWED_SHARES" || { echo "error: share not allowed"; return; }
      case "$n" in GMT*) ;; *) echo "error: bad snapshot name"; return;; esac
      synowebapi --exec api=SYNO.Core.Share.Snapshot method=delete version=1 name="\"$s\"" snapshots="[\"$n\"]" 2>/dev/null \
        | grep -q '"success" : true' && echo ok || echo "error: delete failed" ;;
    pkg.stop|pkg.start)
      p=$(jget "$f" package); in_list "$p" "$ALLOWED_PKGS" || { echo "error: package not allowed"; return; }
      synopkg "${a#pkg.}" "$p" 2>/dev/null | grep -q '"success":true' && echo ok || echo "error: synopkg" ;;
    pkg.status)
      p=$(jget "$f" package); in_list "$p" "$ALLOWED_PKGS" || { echo "error: package not allowed"; return; }
      synopkg status "$p" 2>/dev/null | sed -n 's/.*"status":"\([a-z]*\)".*/ok \1/p' ;;
    ping) echo "ok pong" ;;
    *) echo "error: action not allowed: $a" ;;
  esac
}

log "agent started (pid $$)"
while :; do
  date +%s > "$W/heartbeat"
  for f in "$Q"/*.json; do
    [ -e "$f" ] || continue
    name=$(basename "$f")
    res=$(handle "$f" 2>&1 | head -5)
    log "$name action=$(jget "$f" action) -> $res"
    printf '%s\n' "$res" > "$D/$name.result"
    rm -f "$f"
  done
  sleep 3
done
