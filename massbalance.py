#!/usr/bin/env python3
"""MassBalance: strict batch mass-balance checker (Code Olympics, Precision).

Reads a CSV of process streams, converts every amount to kilograms with
Decimal arithmetic, and reports whether inputs, outputs and accumulation
close within a stated tolerance. Malformed input fails loudly with the
exact line number; nothing is silently guessed.

CSV columns (header required, order free, extra columns rejected):
  stream,direction,amount,unit[,density_kg_per_l][,molar_mass_g_per_mol]
  [,uncertainty_pct]

direction: in | out | accumulation   (aliases: input, output, accum, delta)
units:     kg g mg t tonne lb oz     (mass)
           L mL m3 gal               (volume, needs density_kg_per_l)
           mol kmol                  (amount, needs molar_mass_g_per_mol)

Numbers may be plain (1234.5), English-grouped (1,234.5) or
Indonesian-grouped (1.234,5). NaN, infinity, hex and empty amounts are
rejected. Negative amounts are rejected except for accumulation.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

MASS_KG = {
    "kg": Decimal("1"), "g": Decimal("0.001"), "mg": Decimal("0.000001"),
    "t": Decimal("1000"), "tonne": Decimal("1000"), "tonnes": Decimal("1000"),
    "lb": Decimal("0.45359237"), "oz": Decimal("0.028349523125"),
}
VOLUME_L = {
    "l": Decimal("1"), "ml": Decimal("0.001"), "m3": Decimal("1000"),
    "gal": Decimal("3.785411784"),
}
MOLES = {"mol": Decimal("1"), "kmol": Decimal("1000")}
DIRECTIONS = {
    "in": "in", "input": "in", "feed": "in",
    "out": "out", "output": "out", "product": "out",
    "accumulation": "accumulation", "accum": "accumulation",
    "delta": "accumulation",
}
KNOWN_COLUMNS = {
    "stream", "direction", "amount", "unit",
    "density_kg_per_l", "molar_mass_g_per_mol", "uncertainty_pct",
}
REQUIRED_COLUMNS = {"stream", "direction", "amount", "unit"}


class ParseError(ValueError):
    """Input error carrying the 1-based CSV line number."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line


def parse_number(raw: str, line: int, what: str = "amount") -> Decimal:
    """Parse a decimal in plain, en-grouped or id-grouped notation."""
    text = raw.strip().replace("\u00a0", "").replace(" ", "")
    if not text:
        raise ParseError(line, f"empty {what}")
    lowered = text.lower()
    if lowered in {"nan", "inf", "+inf", "-inf", "infinity", "-infinity"}:
        raise ParseError(line, f"{what} must be finite, got {raw!r}")
    if lowered.startswith(("0x", "0b", "0o")):
        raise ParseError(line, f"{what} must be decimal, got {raw!r}")
    sign = ""
    if text[0] in "+-":
        sign, text = text[0], text[1:]
    if not text or any(c not in "0123456789.,eE" for c in text):
        raise ParseError(line, f"unparseable {what}: {raw!r}")
    mantissa, _, exponent = text.lower().partition("e")
    if "e" in exponent or (("e" in text.lower()) and not exponent):
        raise ParseError(line, f"unparseable {what}: {raw!r}")
    if exponent and not exponent.lstrip("+-").isdigit():
        raise ParseError(line, f"unparseable {what}: {raw!r}")
    if "," in mantissa and "." in mantissa:
        # Last separator is the decimal point, the other groups thousands.
        if mantissa.rfind(",") > mantissa.rfind("."):
            mantissa = mantissa.replace(".", "").replace(",", ".")
        else:
            mantissa = mantissa.replace(",", "")
    elif "," in mantissa:
        parts = mantissa.split(",")
        if len(parts) == 2 and len(parts[1]) != 3:
            mantissa = mantissa.replace(",", ".")      # 12,5 -> 12.5
        elif all(len(p) == 3 for p in parts[1:]):
            mantissa = mantissa.replace(",", "")       # 1,234 -> 1234
        else:
            raise ParseError(line, f"ambiguous {what}: {raw!r}")
    elif mantissa.count(".") > 1:
        parts = mantissa.split(".")
        if all(len(p) == 3 for p in parts[1:]):
            mantissa = mantissa.replace(".", "")       # 1.234.567
        else:
            raise ParseError(line, f"ambiguous {what}: {raw!r}")
    if mantissa in {"", "."} or mantissa.startswith(".") and len(mantissa) == 1:
        raise ParseError(line, f"unparseable {what}: {raw!r}")
    try:
        value = Decimal(sign + mantissa + (("e" + exponent) if exponent else ""))
    except InvalidOperation:
        raise ParseError(line, f"unparseable {what}: {raw!r}") from None
    if not value.is_finite():
        raise ParseError(line, f"{what} must be finite, got {raw!r}")
    return value


@dataclass
class Stream:
    name: str
    direction: str
    kg: Decimal
    uncertainty_kg: Decimal = Decimal("0")
    lines: list[int] = field(default_factory=list)


@dataclass
class Report:
    total_in: Decimal
    total_out: Decimal
    accumulation: Decimal
    residual: Decimal
    closure_pct: Decimal | None
    uncertainty_kg: Decimal
    verdict: str
    streams: list[Stream]
    warnings: list[str]

    def as_dict(self) -> dict:
        def num(d: Decimal | None) -> float | None:
            return None if d is None else float(d)
        return {
            "total_in_kg": num(self.total_in),
            "total_out_kg": num(self.total_out),
            "accumulation_kg": num(self.accumulation),
            "residual_kg": num(self.residual),
            "closure_error_pct": num(self.closure_pct),
            "combined_uncertainty_kg": num(self.uncertainty_kg),
            "residual_within_uncertainty": abs(self.residual) <= self.uncertainty_kg,
            "verdict": self.verdict,
            "streams": [
                {"stream": s.name, "direction": s.direction,
                 "kg": num(s.kg), "lines": s.lines}
                for s in self.streams
            ],
            "warnings": self.warnings,
        }


def _optional_number(row: dict, column: str, line: int) -> Decimal | None:
    raw = (row.get(column) or "").strip()
    if not raw:
        return None
    value = parse_number(raw, line, column)
    if value <= 0:
        raise ParseError(line, f"{column} must be > 0, got {raw!r}")
    return value


def parse_csv(text: str) -> tuple[list[Stream], list[str]]:
    """Parse CSV text into merged streams plus non-fatal warnings."""
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.reader(io.StringIO(text))
    rows = [(i + 1, r) for i, r in enumerate(reader)
            if r and any(cell.strip() for cell in r)]
    if not rows:
        raise ParseError(1, "empty input: header row missing")
    header_line, header = rows[0]
    columns = [c.strip().lower() for c in header]
    if len(columns) != len(set(columns)):
        raise ParseError(header_line, f"duplicate columns in header: {header}")
    unknown = set(columns) - KNOWN_COLUMNS
    if unknown:
        raise ParseError(header_line, f"unknown column(s): {sorted(unknown)}")
    missing = REQUIRED_COLUMNS - set(columns)
    if missing:
        raise ParseError(header_line, f"missing column(s): {sorted(missing)}")
    if len(rows) == 1:
        raise ParseError(header_line, "no stream rows after header")

    merged: dict[tuple[str, str], Stream] = {}
    warnings: list[str] = []
    for line, cells in rows[1:]:
        if len(cells) != len(columns):
            raise ParseError(
                line, f"expected {len(columns)} fields, got {len(cells)}")
        row = dict(zip(columns, cells))
        name = row["stream"].strip()
        if not name:
            raise ParseError(line, "empty stream name")
        direction_raw = row["direction"].strip().lower()
        if direction_raw not in DIRECTIONS:
            raise ParseError(line, f"unknown direction {row['direction']!r} "
                                   "(use in, out or accumulation)")
        direction = DIRECTIONS[direction_raw]
        amount = parse_number(row["amount"], line)
        if amount < 0 and direction != "accumulation":
            raise ParseError(line, f"negative amount for {direction} stream")
        if amount == 0:
            warnings.append(f"line {line}: stream {name!r} has zero amount")
        unit = row["unit"].strip().lower().replace("µ", "u")
        if unit in MASS_KG:
            kg = amount * MASS_KG[unit]
        elif unit in VOLUME_L:
            density = _optional_number(row, "density_kg_per_l", line)
            if density is None:
                raise ParseError(
                    line, f"unit {unit!r} needs density_kg_per_l")
            kg = amount * VOLUME_L[unit] * density
        elif unit in MOLES:
            molar = _optional_number(row, "molar_mass_g_per_mol", line)
            if molar is None:
                raise ParseError(
                    line, f"unit {unit!r} needs molar_mass_g_per_mol")
            kg = amount * MOLES[unit] * molar / Decimal("1000")
        else:
            raise ParseError(line, f"unknown unit {row['unit']!r}")
        uncertainty_pct = _optional_number(row, "uncertainty_pct", line)
        uncertainty = (abs(kg) * uncertainty_pct / Decimal("100")
                       if uncertainty_pct is not None else Decimal("0"))
        key = (name, direction)
        if key in merged:
            merged[key].kg += kg
            merged[key].uncertainty_kg += uncertainty
            merged[key].lines.append(line)
            warnings.append(
                f"line {line}: duplicate {direction} stream {name!r} merged")
        else:
            merged[key] = Stream(name, direction, kg, uncertainty, [line])
    return list(merged.values()), warnings


def check(streams: list[Stream], warnings: list[str],
          tolerance_pct: Decimal = Decimal("1"),
          warn_pct: Decimal = Decimal("5")) -> Report:
    if tolerance_pct < 0 or warn_pct < tolerance_pct:
        raise ValueError("need 0 <= tolerance_pct <= warn_pct")
    total_in = sum((s.kg for s in streams if s.direction == "in"), Decimal("0"))
    total_out = sum((s.kg for s in streams if s.direction == "out"), Decimal("0"))
    accumulation = sum((s.kg for s in streams
                        if s.direction == "accumulation"), Decimal("0"))
    residual = total_in - total_out - accumulation
    # Root-sum-square of per-stream uncertainties (independent errors).
    variance = sum((s.uncertainty_kg ** 2 for s in streams), Decimal("0"))
    uncertainty = variance.sqrt()
    if total_in == 0:
        closure = None
        verdict = "PASS" if residual == 0 else "FAIL"
        if residual != 0:
            warnings = warnings + ["no input mass: closure % undefined"]
    else:
        closure = abs(residual) / total_in * Decimal("100")
        verdict = ("PASS" if closure <= tolerance_pct
                   else "WARN" if closure <= warn_pct else "FAIL")
    return Report(total_in, total_out, accumulation, residual, closure,
                  uncertainty, verdict, streams, warnings)


def render_text(report: Report) -> str:
    def fmt(d: Decimal) -> str:
        return f"{d.normalize():f}" if d else "0"
    lines = [
        f"input        {fmt(report.total_in)} kg",
        f"output       {fmt(report.total_out)} kg",
        f"accumulation {fmt(report.accumulation)} kg",
        f"residual     {fmt(report.residual)} kg "
        f"(in - out - accumulation)",
        "closure      " + ("undefined (no input)" if report.closure_pct is None
                           else f"{report.closure_pct:.4f}% of input"),
        f"uncertainty  +/-{fmt(report.uncertainty_kg)} kg (RSS)",
        f"verdict      {report.verdict}",
    ]
    lines += [f"warning      {w}" for w in report.warnings]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="massbalance",
        description="Strict batch mass-balance closure checker.")
    parser.add_argument("file", nargs="?", default="-",
                        help="CSV file, or - for stdin (default)")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--tolerance", default="1",
                        help="PASS threshold, %% of input (default 1)")
    parser.add_argument("--warn", default="5",
                        help="WARN threshold, %% of input (default 5)")
    args = parser.parse_args(argv)
    try:
        tolerance = parse_number(args.tolerance, 0, "tolerance")
        warn = parse_number(args.warn, 0, "warn")
        if args.file == "-":
            text = sys.stdin.read()
        else:
            with open(args.file, encoding="utf-8-sig") as handle:
                text = handle.read()
        streams, warnings = parse_csv(text)
        report = check(streams, warnings, tolerance, warn)
    except ParseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps(report.as_dict(), indent=2))
    else:
        print(render_text(report))
    return 0 if report.verdict in {"PASS", "WARN"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
