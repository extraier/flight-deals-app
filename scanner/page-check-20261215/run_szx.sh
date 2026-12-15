#!/bin/bash
# Run on the Mac: bash run_szx.sh <git_ref>. Three slow page checks from the NAS. No restart.
set -euo pipefail
REF="${1:?ref}"; NAS="openclaw@192.168.50.35"
nas() { ssh -i "$HOME/.ssh/ugreen_nas" -o BatchMode=yes -o ConnectTimeout=10 "$NAS" "$@"; }
F="$(mktemp /tmp/page_check.XXXXXX)"
gh api -H "Accept: application/vnd.github.raw" "repos/extraier/flight-deals-app/contents/scanner/page-check-20261215/page_check.py?ref=$REF" > "$F"
[ "$(shasum -a 256 "$F" | cut -c1-12)" = 6859cc9ebdd0 ] || { echo "SHA MISMATCH"; exit 1; }
nas 'docker exec -i fli-scheduler sh -c "cat > /data/pagecheck/page_check.py"' < "$F"
nas 'docker exec -e PYTHONPATH=/data/pagecheck/lib -e TZ=Asia/Hong_Kong -d fli-scheduler sh -c "python3 -u /data/pagecheck/page_check.py --origin SZX --routes SZX-PUS,SZX-DEL,SZX-JFK --gap 100 >> /data/page_check.log 2>&1"'
echo STARTED
