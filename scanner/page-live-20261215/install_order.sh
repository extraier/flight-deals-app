#!/bin/bash
# Runs INSIDE fli-scheduler. Installs the new page order and ends only the old page_check.py process
# (the orchestrator thread starts the new one 10 min later). Restores the old file on any error.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"; F=/data/pagecheck/page_check.py; B=$F.bak-20261216-order
(cd "$SRC" && sha256sum -c --quiet SHA256SUMS.order) || { echo "bundle checksum failed"; exit 1; }
[ "$(sha256sum $F | cut -c1-12)" = 5f3475bc078a ] || { echo "unexpected live file; nothing changed"; exit 1; }
cp -p "$F" "$B"; cmp -s "$F" "$B"
trap 'echo "failed at line $LINENO"; cat "$B" > "$F"; echo "RESTORED original"; exit 1' ERR
cat "$SRC/page_check.py" > "$F"; python3 -m py_compile "$F"
PYTHONPATH=/data/pagecheck/lib python3 -c "
import sys; sys.path.insert(0,'/data/pagecheck'); import page_check as p
from datetime import datetime
t=p.next_target(); u,n=p.pace(1800)
print('next page not before', datetime.fromtimestamp(u,p.HKT).strftime('%H:%M'), 'HKT, refusals in a row', n, '| next:', t); assert t['source'] in ('UO','CX')"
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
