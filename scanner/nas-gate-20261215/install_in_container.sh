#!/bin/bash
# Runs INSIDE fli-scheduler (via docker exec) from the unpacked bundle dir.
# Installs the throttle gate into /data and /install; restores on any error.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DIRS="${GATE_DIRS:-/data /install}"
NEW="scan_gate.py proxy_rotator.py fli_queue_orchestrator.py"
ORIG="proxy_rotator.py fli_queue_orchestrator.py airline_scanner_base.py"
SFX=.bak-20261215-gate
md5() { md5sum "$1" | cut -d' ' -f1; }

(cd "$SRC" && sha256sum -c --quiet SHA256SUMS) || { echo "bundle checksum failed"; exit 1; }
echo "running as $(id -un)"
for D in $DIRS; do
  ls -ld "$D"; (cd "$D" && ls -l $ORIG)
  [ "$(md5 "$D/proxy_rotator.py")" = cbc518c73818c4ba1d53933c6fec5898 ] || { echo "$D/proxy_rotator.py not the expected original"; exit 1; }
  [ "$(md5 "$D/fli_queue_orchestrator.py")" = b9e358014067555121d430f56b1a401c ] || { echo "$D/fli_queue_orchestrator.py not the expected original"; exit 1; }
  [ "$(md5 "$D/airline_scanner_base.py")" = "${AIRLINE_MD5:-816be95e87aa46c0a04daaa913c120bd}" ] || { echo "$D/airline_scanner_base.py not the expected original"; exit 1; }
  for f in $ORIG; do [ -w "$D/$f" ] || { echo "$D/$f not writable"; exit 1; }; done
done
echo "originals verified in: $DIRS"
for D in $DIRS; do
  for f in $ORIG; do cp -p "$D/$f" "$D/$f$SFX"; cmp -s "$D/$f" "$D/$f$SFX" || { echo "backup failed $D/$f"; exit 1; }; done
done
echo "backups OK ($SFX)"

restore() {
  trap - ERR; set +e
  for D in $DIRS; do
    for f in $ORIG; do cat "$D/$f$SFX" > "$D/$f"; cmp -s "$D/$f" "$D/$f$SFX" || echo "RESTORE PROBLEM $D/$f"; done
  done
  echo "RESTORED originals (scan_gate.py may remain; unused by the originals)"
}
trap 'echo "failed at line $LINENO"; restore; exit 1' ERR

for D in $DIRS; do
  for f in $NEW; do cat "$SRC/$f" > "$D/$f"; cmp -s "$SRC/$f" "$D/$f"; done
  python3 - "$D/airline_scanner_base.py" <<'PY'
import sys
p = sys.argv[1]
s = open(p, encoding='utf-8').read()
old = '            if cycle_duration < 300:\n'
new = '            if cycle_duration < 300 and not os.environ.get("SINGLE_ROUTE"):  # Claude 2026-12-15: 1-route queue runs are short by design\n'
assert s.count(old) == 1, s.count(old)
open(p, 'w', encoding='utf-8').write(s.replace(old, new))
PY
  for f in $NEW airline_scanner_base.py; do python3 -m py_compile "$D/$f"; done
  python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import scan_gate; print("gate check:", scan_gate.scan_block("nas"))' "$D"
  echo "$D installed"
done
trap - ERR
echo INSTALL_OK
