#!/bin/bash
# Run on the Mac: bash deploy_slow.sh <git_ref>. Slower page checker. No container restart.
set -euo pipefail
REF="${1:?ref}"; P=scanner/page-live-20261215; W="$(mktemp -d /tmp/pageslow.XXXXXX)"; NAS="openclaw@192.168.50.35"
nas() { ssh -i "$HOME/.ssh/ugreen_nas" -o BatchMode=yes -o ConnectTimeout=10 "$NAS" "$@"; }
FILES="page_overlay.py page_check.py install_slow.sh SHA256SUMS.slow"
for f in $FILES; do gh api -H "Accept: application/vnd.github.raw" "repos/extraier/flight-deals-app/contents/$P/$f?ref=$REF" > "$W/$f"; done
(cd "$W" && shasum -a 256 -c SHA256SUMS.slow >/dev/null) || { echo "SHA MISMATCH"; exit 1; }
T="$(nas "docker exec fli-scheduler mktemp -d /tmp/pageslow.XXXXXX")"
case "$T" in /tmp/pageslow.*) ;; *) echo "no temp dir: $T"; exit 1;; esac
(cd "$W" && COPYFILE_DISABLE=1 tar cf - $FILES) | nas "docker exec -i fli-scheduler tar xf - --no-same-owner -C $T 2>/dev/null"
nas "docker exec fli-scheduler bash $T/install_slow.sh"
echo DEPLOY_DONE
