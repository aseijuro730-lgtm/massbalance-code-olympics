# MassBalance

**Code Olympics Winter Championship 2026 — Precision lane.**

A strict batch mass-balance checker for chemical/process work. It reads a
CSV of streams, converts every amount to kilograms with exact `Decimal`
arithmetic, and reports whether inputs, outputs and accumulation close
within a stated tolerance. Malformed input fails loudly with the exact
line number — nothing is silently guessed, coerced or dropped.

## Run it

No dependencies. Python 3.10+ standard library only.

```bash
python3 massbalance.py examples/batch.csv
python3 massbalance.py examples/batch.csv --format json
cat examples/batch.csv | python3 massbalance.py -
python3 massbalance.py examples/batch.csv --tolerance 0.5 --warn 2
```

Example output:

```text
input        1519.75 kg
output       1519.25 kg
accumulation 0.5 kg
residual     0 kg (in - out - accumulation)
closure      0.0000% of input
uncertainty  +/-8.017287341270736817472306533 kg (RSS)
verdict      PASS
```

Exit codes: `0` PASS/WARN, `2` FAIL, `1` parse/usage error.

## Run the tests (one command)

```bash
python3 -m unittest discover -s tests
```

22 tests, no test framework to install.

## Input format

Header required, column order free, unknown columns rejected:

```csv
stream,direction,amount,unit,density_kg_per_l,molar_mass_g_per_mol,uncertainty_pct
process water,in,250,L,0.997,,0.5
caustic soda,in,500,mol,,40.00,1
dry solids,in,"1.250,5",kg,,,0.2
product slurry,out,1500.5,kg,,,0.5
```

- `direction`: `in`, `out`, `accumulation` (aliases: input/output/feed/
  product/accum/delta).
- Mass units: `kg g mg t tonne lb oz`.
- Volume units `L mL m3 gal` require `density_kg_per_l`.
- Amount units `mol kmol` require `molar_mass_g_per_mol`.
- Numbers: plain (`1234.5`), English-grouped (`1,234.5`) and
  Indonesian-grouped (`1.234,5`) are all accepted; ambiguous forms are
  rejected instead of guessed.
- `uncertainty_pct` per stream is combined root-sum-square and reported
  next to the residual, so "does it close?" is answered against the
  measurement error, not just a fixed band.

## Edge cases covered by tests

NaN/infinity/hex amounts, empty and garbage numbers, ambiguous grouping
(`1.2.3`, `12,34,5`), unknown direction/unit/column, missing columns,
wrong field count, negative input/output (negative accumulation is
legal — a tank can drain), volume without density, moles without molar
mass, BOM, blank lines, quoted commas in stream names, duplicate
streams (merged with a warning), zero amounts (warned, not fatal),
header reordering/casing, no-input closure, custom tolerance bands,
RSS uncertainty (3-4-5 triangle), and exact arithmetic on
20-digit amounts where float64 would lose the residual.

## Decisions

- **Decimal, not float.** A closure residual is a small difference of
  large numbers — exactly where binary floating point lies. All math is
  `Decimal`; conversion factors are exact definitions (lb, oz, gal).
- **Fail loud, never guess.** A mass balance that silently treats
  `1.234` as either 1.234 or 1234 depending on mood is worse than no
  tool. Ambiguity is an error with a line number.
- **Verdict bands** default to PASS ≤1% of input, WARN ≤5%, both
  configurable, because a lab batch and a plant batch do not share a
  tolerance.

## AI tools disclosure

Built during the 72-hour window with an AI coding assistant (Muse)
writing code and tests under the entrant's direction; every claim above
is backed by the shipped test suite, which the entrant can run and
explain. No code predates the kickoff window.
