#!/bin/bash
# Run on the Mac: bash deploy_page.sh <git_ref>. Page-checked prices and flights for HKG, SZX, UO, CX. One restart.
set -euo pipefail
REF="${1:?ref}"; P=scanner/page-live-20261215; W="$(mktemp -d /tmp/page20261215.XXXXXX)"; NAS="openclaw@192.168.50.35"
nas() { ssh -i "$HOME/.ssh/ugreen_nas" -o BatchMode=yes -o ConnectTimeout=10 "$NAS" "$@"; }
FILES="page_overlay.py page_check.py patch_exporters.py fli_queue_orchestrator.py install_page.sh SHA256SUMS"
for f in $FILES; do gh api -H "Accept: application/vnd.github.raw" "repos/extraier/flight-deals-app/contents/$P/$f?ref=$REF" > "$W/$f"; done
(cd "$W" && shasum -a 256 -c SHA256SUMS >/dev/null) || { echo "SHA MISMATCH"; exit 1; }
echo "downloads OK"
T="$(nas "docker exec fli-scheduler mktemp -d /tmp/page.XXXXXX")"
case "$T" in /tmp/page.*) ;; *) echo "no temp dir: $T"; exit 1;; esac
(cd "$W" && COPYFILE_DISABLE=1 tar cf - $FILES) | nas "docker exec -i fli-scheduler tar xf - --no-same-owner -C $T 2>/dev/null"
nas "docker exec fli-scheduler bash $T/install_page.sh" || { echo "INSTALL FAILED - not restarted"; exit 1; }
nas "docker restart fli-scheduler" >/dev/null
echo "restarted; waiting 150s"; sleep 150
nas "docker ps --filter name=fli-scheduler --format '{{.Names}} {{.Status}}'; echo '--- queue'; tail -n 10 /volume1/flight-scanner/fli_queue.log; echo '--- page check'; tail -n 4 /volume1/flight-scanner/page_check.log; docker exec fli-scheduler grep -c page_overlay /data/export_all_dates_hkg_v2.py /data/export_all_dates_szx.py /data/export_all_dates_airline.py"
echo DEPLOY_DONE
