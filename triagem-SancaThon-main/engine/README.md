# Triagem verdict engine

Transparent, tweakable rules: agent report JSON in, machine passport out.
Edit `rules.yaml`, re-run, verdicts change — no code edits. Every verdict
cites the rule id that produced it.

## Run

```
source .venv/bin/activate
python3 agent/collect.py --mock agent/fixtures/wsl-partial | python3 engine/verdict.py
python3 engine/verdict.py report.json --compact
```

(`verdict.py` also runs as a library: `from engine.verdict import judge`.
The API judges every ingested report and stores the passport.)

## Rules (`rules.yaml`)

- Targets: `disk`, `ram`, `cpu`, `motherboard`, `machine`.
- **First matching rule per target wins**; every target ends in a catch-all.
- Part fates: `reusar`, `revender`, `reciclar`, `testar`. Machine fates:
  `reusar_inteira`, `desmontar`, `pendente`.
- Conditions read dotted fields of the part data
  (e.g. `smart.reallocated_sectors`, `size_mb`, `counts.reciclar`).
- Ops: `eq ne gt gte lt lte` (`gt/gte/lt/lte` need numbers, `None`
  never matches), `exists`, `missing`, `contains` (case-insensitive
  substring, or list membership), `bit_set` (for smartctl exit bitmask).
- `all:` = AND of conditions; `any:` = OR of condition groups.
- Values starting with `$` resolve from `thresholds:` (tune numbers there).
- `{placeholders}` in reasons resolve from part data, then thresholds.
- Boot media (`is_boot_media`) never enters the rules; it is listed under
  `excluded_boot_media` in the passport.

## Prices (`data/prices.csv`) and mass (`data/mass.csv`)

First matching row wins (order matters). `match` holds comma-separated
substrings, ALL of which must appear in the part descriptor
(`ram`→`DDR4 DIMM_A1 ECC`, `disk`→`ssd 2.5 inches ... sata`, ...);
empty `match` matches every part of that component.

- prices columns: `component,match,min_brl,max_brl,unit,price_source,collected_at,note`.
  `unit` is `unit` or `gb` (× size). No match → `"status": "sem preço"`.
  Every value carries `estimate: true` plus source/date: estimates, never
  quotes.
- mass columns: `component,match,kg,source,note`. Typical datasheet
  weights (estimate). No match → mass unknown for that part (counted in
  `totals.unknown_mass_parts`, excluded from `diverted_kg`).
- `diverted_kg` sums every diagnosed part, including `reciclar`:
  recycling still diverts from landfill. Only procedure, no scale needed.

## Tests

```
source .venv/bin/activate
python -m unittest engine.test_verdict -v
```
