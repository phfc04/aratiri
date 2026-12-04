# Fixtures (mock captures)

Each subdirectory is a set of raw tool outputs captured on a real machine
by `../capture.sh`, replayed by `collect.py --mock <dir>` through the same
pipeline as live collection. Mock output always carries
`source: "simulated"`.

## Layout

- `meta.json` — our own format: `hostname`, `architecture`, `captured_at`,
  `note`. Everything else is a verbatim tool capture.
- `<name>.out` — tool stdout (or `/proc` file copy).
- `<name>.rc` — exit code, or `MISSING` (tool absent) / `TIMEOUT`.
- `<name>.err` — stderr tail (may be absent).
- Names: `lshw`, `lsblk`, `dmidecode_memory`, `dmidecode_baseboard`,
  `smartctl_scan`, `smartctl_<dev>` (e.g. `smartctl_sda`), `cpuinfo`,
  `mountinfo`. A missing triple means "not captured" (same as tool absent).

## Capture

On the real machine (live USB, as root):

```
./capture.sh agent/fixtures/friend-pc
```

## REDACT BEFORE COMMIT (mandatory)

`lshw` is captured with `-sanitize`, but other files contain identifiers:

1. `meta.json`: replace `hostname` with something like `mock-friend-pc`.
2. `lsblk.out`: every `"serial"` value → `"REDACTED"`.
3. `smartctl_*.out`: every `"serial_number"` value → `"REDACTED"`.
4. Grep the whole dir for leftover `serial`, MACs (`[0-9a-f:]{17}`) and
   user names; partition labels/UUIDs are never captured (we don't query
   them), mountpoints can leak user names — check `mountinfo.out`.

Never commit a fixture that still identifies a real machine or person.
