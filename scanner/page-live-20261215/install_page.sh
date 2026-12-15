#!/bin/bash
# Runs INSIDE fli-scheduler (docker exec) from the unpacked bundle. Restores everything on any error.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"; DIRS="/data /install"; SFX=.bak-20261215-page
EX="export_all_dates_hkg_v2.py export_all_dates_szx.py export_all_dates_airline.py"
(cd "$SRC" && sha256sum -c --quiet SHA256SUMS) || { echo "bundle checksum failed"; exit 1; }
for D in $DIRS; do python3 - "$D" <<'PY'
import hashlib, re, sys
s = open(f'{sys.argv[1]}/fli_queue_orchestrator.py', encoding='utf-8').read()
s = re.sub(r"def _ensure_phase15_applied\(scanner_script_path\):\n.*?(?=^def )", '', s, flags=re.S | re.M).replace("    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter\n", '')
h = hashlib.sha256(s.encode()).hexdigest()[:12]
sys.exit(0 if h == '7a404c89b598' else f'{sys.argv[1]}/fli_queue_orchestrator.py: unexpected content {h}')
PY
done
[ -d /data/pagecheck/lib/fli ] || { echo "fli 0.11.1 folder missing"; exit 1; }
for D in $DIRS; do for f in fli_queue_orchestrator.py $EX; do if [ -f "$D/$f" ]; then cp -p "$D/$f" "$D/$f$SFX"; cmp -s "$D/$f" "$D/$f$SFX" || exit 1; fi; done; done
echo "verified, backups OK ($SFX)"
restore() { trap - ERR; set +e; for D in $DIRS; do for f in fli_queue_orchestrator.py $EX; do [ -f "$D/$f$SFX" ] && cat "$D/$f$SFX" > "$D/$f"; done; done; echo "RESTORED originals"; }
trap 'echo "failed at line $LINENO"; restore; exit 1' ERR
for D in $DIRS; do
  for f in page_overlay.py fli_queue_orchestrator.py; do cat "$SRC/$f" > "$D/$f"; cmp -s "$SRC/$f" "$D/$f"; python3 -m py_compile "$D/$f"; done
  python3 "$SRC/patch_exporters.py" "$D"
done
cat "$SRC/page_check.py" > /data/pagecheck/page_check.py; python3 -m py_compile /data/pagecheck/page_check.py
run() { local o; o="$("$@" 2>&1)" || { echo "$o" | tail -5; return 1; }; echo "$o" | grep page_overlay; ! echo "$o" | grep -q "page_overlay\] skipped"; }
run python3 /data/export_all_dates_hkg_v2.py
run python3 /data/export_all_dates_szx.py
run python3 /data/export_all_dates_airline.py uo cx
python3 - <<'PY'
import json
for f, least in (('all_dates.json', 40), ('all_dates_szx.json', 35), ('all_dates_uo.json', 25), ('all_dates_cx.json', 35)):
    r = json.load(open('/data/' + f))['results']
    print(f, len(r), 'routes,', sum(bool(c.get('confirmed')) for x in r for c in x['cheapestDates']), 'confirmed dates')
    assert len(r) >= least and all(x['price'] == x['cheapestDates'][0]['price'] for x in r if x['cheapestDates']), f
PY
trap - ERR
echo INSTALL_OK
