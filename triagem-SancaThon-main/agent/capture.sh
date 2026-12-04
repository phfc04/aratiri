#!/usr/bin/env bash
# Capture raw tool outputs into a mock fixture dir for the Triagem agent.
# Run on real hardware (as root for dmidecode/smartctl), then REDACT
# identifiers (see fixtures/README.md) before committing.
#
# Usage: ./capture.sh agent/fixtures/friend-pc
set -u
OUT="${1:?usage: capture.sh <fixture-dir>}"
mkdir -p "$OUT"

capture() { # <name> <cmd...>
  local name="$1"; shift
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "MISSING: $1 not installed on captured machine" >"$OUT/$name.err"
    : >"$OUT/$name.out"
    echo "MISSING" >"$OUT/$name.rc"
    return 0
  fi
  local rc=0
  if command -v timeout >/dev/null 2>&1; then
    timeout 30 "$@" >"$OUT/$name.out" 2>"$OUT/$name.err" || rc=$?
  else
    "$@" >"$OUT/$name.out" 2>"$OUT/$name.err" || rc=$?
  fi
  if [ "$rc" -eq 124 ]; then echo "TIMEOUT" >"$OUT/$name.rc"; else echo "$rc" >"$OUT/$name.rc"; fi
}

capture lshw lshw -json -sanitize -notime -quiet
capture lsblk lsblk -J -b -o NAME,PKNAME,SIZE,TYPE,TRAN,ROTA,MODEL,SERIAL
capture dmidecode_memory dmidecode -t memory
capture dmidecode_baseboard dmidecode -t baseboard
capture smartctl_scan smartctl --scan -j

# Per-disk SMART, mirroring collect.py (scan-provided -d types honored).
if command -v smartctl >/dev/null 2>&1; then
  smartctl --scan 2>/dev/null | while read -r dev dash dtype _rest; do
    case "$dev" in /dev/*) ;; *) continue ;; esac
    base="$(basename "$dev")"
    if [ "$dash" = "-d" ] && [ -n "$dtype" ]; then
      capture "smartctl_$base" smartctl -j -H -i -A -l error -l selftest -d "$dtype" "$dev"
    else
      capture "smartctl_$base" smartctl -j -H -i -A -l error -l selftest "$dev"
    fi
  done
  # Cover lsblk disks that --scan skipped (same union collect.py builds).
  if command -v lsblk >/dev/null 2>&1; then
    lsblk -dn -o NAME,TYPE 2>/dev/null | awk '$2=="disk"{print $1}' | while read -r disk; do
      if [ ! -e "$OUT/smartctl_$disk.rc" ]; then
        capture "smartctl_$disk" smartctl -j -H -i -A -l error -l selftest "/dev/$disk"
      fi
    done
  fi
fi

if cp /proc/cpuinfo "$OUT/cpuinfo.out" 2>"$OUT/cpuinfo.err"; then echo 0 >"$OUT/cpuinfo.rc"; else echo "MISSING" >"$OUT/cpuinfo.rc"; fi
if cp /proc/self/mountinfo "$OUT/mountinfo.out" 2>"$OUT/mountinfo.err"; then echo 0 >"$OUT/mountinfo.rc"; else echo "MISSING" >"$OUT/mountinfo.rc"; fi

cat >"$OUT/meta.json" <<EOF
{
  "hostname": "$(hostname 2>/dev/null || echo captured-machine)",
  "architecture": "$(uname -m 2>/dev/null || echo unknown)",
  "captured_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "note": "REDACT BEFORE COMMIT: replace hostname, scrub serials (see fixtures/README.md)"
}
EOF
echo "captured fixture in $OUT -- redact identifiers before committing"
