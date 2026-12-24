#!/bin/bash
# Deploy the scanner throttle gate (Claude Code, 2026-12-15). Run on the Mac.
# Usage: bash deploy_gate.sh <git_ref>
# Writes go through docker exec in fli-scheduler: the NAS login cannot overwrite these files.
set -euo pipefail
REF="${1:?ref}"
REPO=extraier/flight-deals-app
P=scanner/nas-gate-20261215
W="$(mktemp -d /tmp/gate20261215.XXXXXX)"
NAS="openclaw@192.168.50.35"
nas() { ssh -i "$HOME/.ssh/ugreen_nas" -o BatchMode=yes -o ConnectTimeout=10 "$NAS" "$@"; }
fetch() { gh api -H "Accept: application/vnd.github.raw" "repos/$REPO/contents/$1?ref=$REF" > "$W/$2"; }

FILES="scan_gate.py proxy_rotator.py fli_queue_orchestrator.py install_in_container.sh SHA256SUMS"
for f in $FILES; do fetch "$P/$f" "$f"; done
(cd "$W" && shasum -a 256 -c SHA256SUMS >/dev/null) || { echo "SHA MISMATCH"; exit 1; }
echo "downloads OK"

FR=/Users/roger/flight-deals-app/scanner/send_flight_report.py
if [ "$(shasum -a 256 "$FR" | cut -c1-12)" = 8f580a65e916 ]; then echo "Mac flight report: new version in place"; else echo "WARNING: Mac flight report is not the new version"; fi

T="$(nas "docker exec fli-scheduler mktemp -d /tmp/gate.XXXXXX")"
case "$T" in /tmp/gate.*) ;; *) echo "no temp dir in container: $T"; exit 1;; esac
(cd "$W" && COPYFILE_DISABLE=1 tar cf - $FILES) | nas "docker exec -i fli-scheduler tar xf - --no-same-owner -C $T"
if ! nas "docker exec fli-scheduler bash $T/install_in_container.sh"; then
  echo "INSTALL FAILED - not restarted"; exit 1
fi
nas "docker restart fli-scheduler" >/dev/null
echo "restarted; waiting 120s"
sleep 120
nas "docker ps --filter name=fli-scheduler --format '{{.Names}} {{.Status}}'; echo '--- queue'; tail -n 12 /volume1/flight-scanner/fli_queue.log; echo '--- rotator'; tail -n 6 /volume1/flight-scanner/proxy_rotator.log; echo '--- gate'; cat /volume1/flight-scanner/.scan_gate.json 2>/dev/null; echo; echo '--- bans'; cat /volume1/flight-scanner/.proxy_ip_bans.json"
echo
echo DEPLOY_DONE
