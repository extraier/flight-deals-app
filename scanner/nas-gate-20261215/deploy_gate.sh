#!/bin/bash
# Deploy the scanner throttle gate (Claude Code, 2026-12-15). Run on the Mac.
# Usage: bash deploy_gate.sh <git_ref>
set -euo pipefail
REF="${1:?ref}"
REPO=extraier/flight-deals-app
W=/tmp/gate20261215
NAS="openclaw@192.168.50.35"
SSHK=(-i "$HOME/.ssh/ugreen_nas" -o BatchMode=yes -o ConnectTimeout=10)
mkdir -p "$W"

fetch() { gh api -H "Accept: application/vnd.github.raw" "repos/$REPO/contents/$1?ref=$REF" > "$W/$2"; }
want() { local got; got=$(shasum -a 256 "$W/$1" | cut -c1-12); [ "$got" = "$2" ] || { echo "SHA MISMATCH $1 $got"; exit 1; }; }

fetch scanner/send_flight_report.py send_flight_report.py
fetch scanner/nas-gate-20261215/scan_gate.py scan_gate.py
fetch scanner/nas-gate-20261215/proxy_rotator.py proxy_rotator.py
fetch scanner/nas-gate-20261215/fli_queue_orchestrator.py fli_queue_orchestrator.py
want send_flight_report.py 8f580a65e916
want scan_gate.py c7258c5deeda
want proxy_rotator.py 129798250888
want fli_queue_orchestrator.py 060ba0bf46bf
echo "downloads OK"

# --- Mac flight report
FR=/Users/roger/flight-deals-app/scanner/send_flight_report.py
cur=$(shasum -a 256 "$FR" | cut -c1-12)
if [ "$cur" = "8f580a65e916" ]; then echo "flight report already new"; else
  [ "$cur" = "42408083e2c9" ] || { echo "flight report unexpected sha $cur"; exit 1; }
  cp -p "$FR" "$FR.bak-20261215"
  cp "$W/send_flight_report.py" "$FR"
  /usr/bin/python3 -m py_compile "$FR"
  echo "flight report replaced (backup .bak-20261215)"
fi

# --- preflight on the NAS before touching anything
ssh "${SSHK[@]}" "$NAS" "command -v python3 >/dev/null && command -v md5sum >/dev/null && docker ps --filter name=fli-scheduler -q | grep -q ." || { echo "NAS preflight failed (python3/md5sum/docker)"; exit 1; }

# --- NAS files, both dirs
for D in /volume1/flight-scanner /tmp/fli_install_new; do
  ssh "${SSHK[@]}" "$NAS" "cd $D && md5sum proxy_rotator.py fli_queue_orchestrator.py" > "$W/md5.txt"
  grep -q '^cbc518c73818c4ba1d53933c6fec5898  proxy_rotator.py' "$W/md5.txt" || { echo "$D proxy_rotator.py not the expected original"; cat "$W/md5.txt"; exit 1; }
  grep -q '^b9e358014067555121d430f56b1a401c  fli_queue_orchestrator.py' "$W/md5.txt" || { echo "$D orchestrator not the expected original"; cat "$W/md5.txt"; exit 1; }
  ssh "${SSHK[@]}" "$NAS" "cd $D && for f in proxy_rotator.py fli_queue_orchestrator.py airline_scanner_base.py; do cp -p \$f \$f.bak-20261215-gate; done"
  scp -q "${SSHK[@]}" "$W/scan_gate.py" "$W/proxy_rotator.py" "$W/fli_queue_orchestrator.py" "$NAS:$D/"
  ssh "${SSHK[@]}" "$NAS" "cd $D && python3 - <<'PY'
p='airline_scanner_base.py'
s=open(p).read()
old='            if cycle_duration < 300:\n'
new='            if cycle_duration < 300 and not os.environ.get(\"SINGLE_ROUTE\"):  # Claude 2026-12-15: 1-route queue runs are short by design\n'
if new in s:
    print('airline already patched')
else:
    assert s.count(old)==1, s.count(old)
    open(p,'w').write(s.replace(old,new))
    print('airline patched')
PY"
  echo "$D updated"
done

restore() {
  for D in /volume1/flight-scanner /tmp/fli_install_new; do
    ssh "${SSHK[@]}" "$NAS" "cd $D && for f in proxy_rotator.py fli_queue_orchestrator.py airline_scanner_base.py; do cp -p \$f.bak-20261215-gate \$f; done"
  done
  echo "RESTORED originals, no restart"
}

if ! ssh "${SSHK[@]}" "$NAS" "docker exec fli-scheduler python3 -m py_compile /data/scan_gate.py /data/proxy_rotator.py /data/fli_queue_orchestrator.py /data/airline_scanner_base.py"; then
  restore; exit 1
fi
if ! ssh "${SSHK[@]}" "$NAS" "docker exec fli-scheduler python3 -c 'import sys; sys.path.insert(0,\"/data\"); import scan_gate; print(scan_gate.scan_block(\"nas\"))'"; then
  restore; exit 1
fi
echo "compile OK"

ssh "${SSHK[@]}" "$NAS" "docker restart fli-scheduler" >/dev/null
echo "restarted; waiting 120s"
sleep 120
ssh "${SSHK[@]}" "$NAS" "docker ps --filter name=fli-scheduler --format '{{.Names}} {{.Status}}'; echo '--- queue'; tail -n 15 /volume1/flight-scanner/fli_queue.log; echo '--- errors'; tail -n 120 /volume1/flight-scanner/fli_queue.log /volume1/flight-scanner/proxy_rotator.log | grep -n 'SCAN GATE\|scan_gate\|Traceback\|Error' | tail -20; echo '--- gate'; cat /volume1/flight-scanner/.scan_gate.json 2>/dev/null; echo; echo '--- bans'; cat /volume1/flight-scanner/.proxy_ip_bans.json"
echo DEPLOY_DONE
