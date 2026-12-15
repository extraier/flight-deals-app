#!/bin/bash
# Run on the Mac: bash deploy_night.sh <git_ref>
# 1) flight report 8h age fix on the Mac  2) night schedule in fli-scheduler + one restart
set -euo pipefail
REF="${1:?ref}"; REPO=extraier/flight-deals-app; P=scanner/nas-night-20261215
W="$(mktemp -d /tmp/night20261215.XXXXXX)"; NAS="openclaw@192.168.50.35"
nas() { ssh -i "$HOME/.ssh/ugreen_nas" -o BatchMode=yes -o ConnectTimeout=10 "$NAS" "$@"; }
fetch() { gh api -H "Accept: application/vnd.github.raw" "repos/$REPO/contents/$1?ref=$REF" > "$W/$2"; }
FILES="scan_gate.py proxy_rotator.py fli_queue_orchestrator.py install_night.sh SHA256SUMS"
for f in $FILES; do fetch "$P/$f" "$f"; done
(cd "$W" && shasum -a 256 -c SHA256SUMS >/dev/null) || { echo "SHA MISMATCH"; exit 1; }
fetch scanner/send_flight_report.py send_flight_report.py
[ "$(shasum -a 256 "$W/send_flight_report.py" | cut -c1-12)" = cafa40d3f6f8 ] || { echo "report SHA MISMATCH"; exit 1; }
echo "downloads OK"
FR=/Users/roger/flight-deals-app/scanner/send_flight_report.py
case "$(shasum -a 256 "$FR" | cut -c1-12)" in
  8f580a65e916) python3 -m py_compile "$W/send_flight_report.py"; cp -p "$FR" "$FR.bak-20261215-utc"; cat "$W/send_flight_report.py" > "$FR"; cmp "$W/send_flight_report.py" "$FR"; echo "flight report updated";;
  cafa40d3f6f8) echo "flight report already updated";;
  *) echo "flight report on the Mac is not the expected version; left unchanged";;
esac
T="$(nas "docker exec fli-scheduler mktemp -d /tmp/night.XXXXXX")"
case "$T" in /tmp/night.*) ;; *) echo "no temp dir in container: $T"; exit 1;; esac
(cd "$W" && COPYFILE_DISABLE=1 tar cf - $FILES) | nas "docker exec -i fli-scheduler tar xf - --no-same-owner -C $T"
nas "docker exec fli-scheduler bash $T/install_night.sh" || { echo "INSTALL FAILED - not restarted"; exit 1; }
nas "docker restart fli-scheduler" >/dev/null
echo "restarted; waiting 120s"; sleep 120
nas "docker ps --filter name=fli-scheduler --format '{{.Names}} {{.Status}}'; echo '--- queue'; tail -n 8 /volume1/flight-scanner/fli_queue.log; echo '--- rotator'; tail -n 5 /volume1/flight-scanner/proxy_rotator.log; echo '--- gate'; cat /volume1/flight-scanner/.scan_gate.json"
echo; echo DEPLOY_DONE
