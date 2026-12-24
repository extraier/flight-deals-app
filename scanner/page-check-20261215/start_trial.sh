#!/bin/bash
# Run on the Mac: bash start_trial.sh <git_ref>. Installs fli 0.11.1 in its own folder inside
# fli-scheduler's data volume and starts a 12-route trial in the background. No restart.
set -euo pipefail
REF="${1:?ref}"; NAS="openclaw@192.168.50.35"
nas() { ssh -i "$HOME/.ssh/ugreen_nas" -o BatchMode=yes -o ConnectTimeout=10 "$NAS" "$@"; }
F="$(mktemp /tmp/page_check.XXXXXX)"
gh api -H "Accept: application/vnd.github.raw" "repos/extraier/flight-deals-app/contents/scanner/page-check-20261215/page_check.py?ref=$REF" > "$F"
[ "$(shasum -a 256 "$F" | cut -c1-12)" = e4130cf434c1 ] || { echo "SHA MISMATCH"; exit 1; }
B="$(nas 'docker exec fli-scheduler python3 -c "import importlib.metadata as m;print(m.version(\"flights\"))"')"
nas 'docker exec fli-scheduler sh -c "python3 --version; df -h /data | tail -1; mkdir -p /data/pagecheck && python3 -m pip install -q --no-cache-dir --disable-pip-version-check --root-user-action=ignore --target /data/pagecheck/lib flights==0.11.1 2>&1 | tail -5"'
nas 'docker exec -i fli-scheduler sh -c "cat > /data/pagecheck/page_check.py"' < "$F"
A="$(nas 'docker exec fli-scheduler python3 -c "import importlib.metadata as m;print(m.version(\"flights\"))"')"
echo "scanner fli before=$B after=$A"; [ "$A" = "$B" ] || { echo "SCANNER FLI CHANGED"; exit 1; }
nas 'docker exec -e PYTHONPATH=/data/pagecheck/lib -e TZ=Asia/Hong_Kong -d fli-scheduler sh -c "python3 -u /data/pagecheck/page_check.py --limit 12 --gap 300 >> /data/page_check.log 2>&1"'
sleep 25; nas 'tail -n 5 /volume1/flight-scanner/page_check.log'
echo TRIAL_STARTED
