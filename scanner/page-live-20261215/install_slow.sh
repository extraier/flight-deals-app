#!/bin/bash
# Runs INSIDE fli-scheduler. Installs the slower checker and ends only the old page_check.py process
# (the orchestrator thread starts the new one 10 min later). Restores everything on any error.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"; SFX=.bak-20261215-slow
T="/data/pagecheck/page_check.py /data/page_overlay.py /install/page_overlay.py"
(cd "$SRC" && sha256sum -c --quiet SHA256SUMS.slow) || { echo "bundle checksum failed"; exit 1; }
old() { sha256sum "$1" | cut -c1-12; }
[ "$(old /data/pagecheck/page_check.py)" = 85db3bc80e9d ] && [ "$(old /data/page_overlay.py)" = d0caa9cf92da ] && [ "$(old /install/page_overlay.py)" = d0caa9cf92da ] || { echo "unexpected live files; nothing changed"; exit 1; }
for f in $T; do cp -p "$f" "$f$SFX"; cmp -s "$f" "$f$SFX"; done
restore() { trap - ERR; set +e; for f in $T; do cat "$f$SFX" > "$f"; done; echo "RESTORED originals"; }
trap 'echo "failed at line $LINENO"; restore; exit 1' ERR
for f in $T; do cat "$SRC/$(basename "$f")" > "$f"; python3 -m py_compile "$f"; done
run() { local o; o="$("$@" 2>&1)" || { echo "$o" | tail -5; return 1; }; echo "$o" | grep page_overlay; ! echo "$o" | grep -q "page_overlay\] skipped"; }
run python3 /data/export_all_dates_hkg_v2.py
run python3 /data/export_all_dates_szx.py
python3 - <<'PY'
import json
for f, least in (('all_dates.json', 40), ('all_dates_szx.json', 35)):
    r = json.load(open('/data/' + f))['results']
    print(f, len(r), 'routes'); assert len(r) >= least, f
PY
PYTHONPATH=/data/pagecheck/lib python3 -c "
import sys; sys.path.insert(0,'/data/pagecheck'); import page_check as p
from datetime import datetime
u,n=p.pace(1800); print('next page not before', datetime.fromtimestamp(u,p.HKT).strftime('%H:%M'), 'HKT, refusals in a row', n, '| next:', p.next_target())"
trap - ERR
python3 - <<'PY'
import os, signal
for p in filter(str.isdigit, os.listdir('/proc')):
    try: a = open(f'/proc/{p}/cmdline', 'rb').read().split(b'\0')
    except OSError: continue
    if b'/data/pagecheck/page_check.py' in a and b'python' in a[0]:
        os.kill(int(p), signal.SIGTERM); print('ended old page_check pid', p)
PY
echo INSTALL_OK
