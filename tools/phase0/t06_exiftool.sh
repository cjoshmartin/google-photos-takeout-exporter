#!/bin/sh
# Phase 0 test 0.6: exiftool ImageDataHash speed (read-only). Runs ON THE NAS HOST as root:
# it drops the page cache before each run, then runs exiftool inside the takeout-app image with the
# photo share mounted read-only.  Usage: sh t06_exiftool.sh LIST_DIR
set -eu
L=${1:?list dir}
run() {  # label list procs
  sync; echo 3 > /proc/sys/vm/drop_caches
  n=$(wc -l < "$2"); bytes=$(tr '\n' '\0' < "$2" | xargs -0 stat -c %s | awk '{s+=$1} END {print s}')
  t0=$(date +%s.%N)
  docker run --rm -v /volume1/photo:/volume1/photo:ro -v "$L":/lists:ro takeout-app:latest sh -c "
    split -n l/$3 /lists/$(basename "$2") /tmp/part.
    for f in /tmp/part.*; do exiftool -q -q -m -api imagehashtype=MD5 -ImageDataHash -T -@ \$f > \$f.out & done; wait
    cat /tmp/part.*.out | grep -c -v -- '^-\$' >&2" 2>/tmp/t06.ok
  t1=$(date +%s.%N)
  awk -v l="$1" -v p="$3" -v n="$n" -v b="$bytes" -v s="$t0" -v e="$t1" -v ok="$(cat /tmp/t06.ok)" \
    'BEGIN {d=e-s; printf "%-8s %d proc: %4d files, %6.0f MB in %5.1f s = %5.1f files/s, %5.1f MB/s (hashes: %s)\n", l, p, n, b/1e6, d, n/d, b/1e6/d, ok}'
}
run images "$L/img.txt" 1
run images "$L/img.txt" 4
run videos "$L/videos.txt" 1
run videos "$L/videos.txt" 4
