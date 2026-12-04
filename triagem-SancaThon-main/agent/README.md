# Triagem agent (collector)

Single-file, stdlib-only Python collector. Runs as root on Linux (live
USB), reads hardware metadata, prints one JSON document per machine.

## Usage

```
sudo python3 collect.py                         # JSON to stdout
sudo python3 collect.py --anonymize -o pc.json  # hashed ids, to file
sudo python3 collect.py --mock fixtures/wsl-partial
sudo python3 collect.py --active-tests          # also starts short self-tests
sudo python3 collect.py --boot-device /dev/sdb  # override boot detection
sudo python3 collect.py --send http://<IP-DO-LAPTOP>:8000/api/v1/machines
```

## Flags

- `--mock DIR` — replay a captured fixture; output gets
  `source: "simulated"`. Live runs get `source: "real"`.
- `--anonymize` — SHA-256 hash of hostname and all serial numbers.
  Always use before saving/sharing real-machine data.
- `--active-tests` — start `smartctl -t short` (non-destructive) in the
  background on SMART-capable disks and report "started" at once, without
  waiting. Default is read-only: only the existing self-test log is read.
- `--send URL` — POST the report to the API after emitting it locally.
  Exit 3 if collection worked but the POST failed (JSON still printed).
- `--output/-o`, `--boot-device`, `--compact` — as named.
- `--no-progress` — hide the progress bar. By default, when stderr is a
  terminal, a bar with elapsed time runs on stderr and a per-step timing
  summary is printed at the end (stdout/JSON untouched). The same
  per-step times always go into the report as `step_timings_ms`.

## Privacy model

- Only allowlisted fields are emitted; raw tool output never leaves the
  machine. MACs, filesystem UUIDs/labels and mountpoints are not collected.
- `--anonymize` covers hostname + disk/motherboard serials.
- `lshw` runs with `-sanitize` (with automatic fallback if unsupported).
- Repo fixtures must be redacted (see `fixtures/README.md`).

## Notes

- Every subprocess has a timeout (15 s, 30 s for smartctl); a dying disk
  degrades to an error entry, never a hang or a crash.
- `smartctl` exit codes are a bitmask: non-zero output is still parsed and
  the status is stored (`exit_status` + `exit_meanings`).
- Disks are enumerated from `lsblk` ∪ `smartctl --scan -j`; scan-provided
  `-d` types are honored (NVMe/SAS/USB), with one retry without `-d`.
- The boot pendrive is flagged `is_boot_media: true` (rootfs detection or
  `--boot-device` override); later stages must exclude it from parts.
- `collection_duration_ms` feeds the step-6 timing comparison.

## Tests

```
cd agent && python3 -m unittest test_collect -v
```
