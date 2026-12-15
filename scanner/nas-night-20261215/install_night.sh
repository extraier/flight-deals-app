#!/bin/bash
# Runs INSIDE fli-scheduler (docker exec) from the unpacked bundle. Installs the
# night schedule into /data and /install; restores both on any error.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DIRS="${GATE_DIRS:-/data /install}"
F="scan_gate.py proxy_rotator.py fli_queue_orchestrator.py"
SFX=.bak-20261215-night
(cd "$SRC" && sha256sum -c --quiet SHA256SUMS) || { echo "bundle checksum failed"; exit 1; }
for D in $DIRS; do
  # The start-up self-heal adds copies of one helper to the orchestrator, so compare with copies removed.
  python3 - "$D" <<'PY'
import hashlib, re, sys
d = sys.argv[1]
want = {'scan_gate.py': 'c7258c5deeda', 'proxy_rotator.py': '129798250888', 'fli_queue_orchestrator.py': 'f95039b1a09f'}
for f, w in want.items():
    s = open(f'{d}/{f}', encoding='utf-8').read()
    if f.startswith('fli_queue'):
        s = re.sub(r"def _ensure_phase15_applied\(scanner_script_path\):\n.*?(?=^def )", '', s, flags=re.S | re.M)
        s = s.replace("    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter\n", '')
    h = hashlib.sha256(s.encode()).hexdigest()[:12]
    if h != w:
        sys.exit(f'{d}/{f}: unexpected content {h}')
PY
  for f in $F; do [ -w "$D/$f" ] || { echo "$D/$f not writable"; exit 1; }; done
done
echo "originals verified: $DIRS"
for D in $DIRS; do for f in $F; do cp -p "$D/$f" "$D/$f$SFX"; cmp -s "$D/$f" "$D/$f$SFX" || { echo "backup failed"; exit 1; }; done; done
echo "backups OK ($SFX)"
restore() { trap - ERR; set +e; for D in $DIRS; do for f in $F; do cat "$D/$f$SFX" > "$D/$f"; cmp -s "$D/$f" "$D/$f$SFX" || echo "RESTORE PROBLEM $D/$f"; done; done; echo "RESTORED originals"; }
trap 'echo "failed at line $LINENO"; restore; exit 1' ERR
for D in $DIRS; do
  for f in $F; do cat "$SRC/$f" > "$D/$f"; cmp -s "$SRC/$f" "$D/$f"; python3 -m py_compile "$D/$f"; done
  python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import scan_gate as g; print("status:", {p: g.ip_status(p) for p in g.PROXIES}, "block:", g.scan_block(None))' "$D"
  echo "$D installed"
done
trap - ERR
echo INSTALL_OK
