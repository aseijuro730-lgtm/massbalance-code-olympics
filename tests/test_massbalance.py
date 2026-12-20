"""Hostile-input tests for MassBalance. Run: python3 -m unittest discover -s tests"""
import subprocess
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from massbalance import ParseError, check, parse_csv, parse_number  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HEADER = "stream,direction,amount,unit\n"


def run(text, **kw):
    streams, warnings = parse_csv(text)
    return check(streams, warnings, **kw)


class NumberParsing(unittest.TestCase):
    def test_plain_and_scientific(self):
        self.assertEqual(parse_number("1234.5", 1), Decimal("1234.5"))
        self.assertEqual(parse_number("1.5e3", 1), Decimal("1500"))
        self.assertEqual(parse_number("+42", 1), Decimal("42"))
        self.assertEqual(parse_number("-0.5", 1), Decimal("-0.5"))

    def test_grouped_english_and_indonesian(self):
        self.assertEqual(parse_number("1,234.5", 1), Decimal("1234.5"))
        self.assertEqual(parse_number("1.234,5", 1), Decimal("1234.5"))
        self.assertEqual(parse_number("1,234", 1), Decimal("1234"))
        self.assertEqual(parse_number("12,5", 1), Decimal("12.5"))
        self.assertEqual(parse_number("1.234.567", 1), Decimal("1234567"))

    def test_rejects_non_finite_and_garbage(self):
        for bad in ["", " ", "NaN", "inf", "-infinity", "0x10", "1;2",
                    "abc", "1.2.3", "12,34,5", ".", "1e", "1ee3", "--5"]:
            with self.assertRaises(ParseError, msg=bad):
                parse_number(bad, 7)

    def test_error_carries_line(self):
        with self.assertRaises(ParseError) as ctx:
            parse_number("bogus", 9)
        self.assertEqual(ctx.exception.line, 9)
        self.assertIn("line 9", str(ctx.exception))


class CsvParsing(unittest.TestCase):
    def test_basic_closure_pass(self):
        r = run(HEADER + "feed,in,100,kg\nproduct,out,98,kg\nloss,out,2,kg\n")
        self.assertEqual(r.verdict, "PASS")
        self.assertEqual(r.residual, Decimal("0"))

    def test_unit_conversions(self):
        r = run(HEADER + "a,in,1,t\nb,out,500000,g\nc,out,500,kg\n")
        self.assertEqual(r.total_in, Decimal("1000"))
        self.assertEqual(r.verdict, "PASS")

    def test_volume_needs_and_uses_density(self):
        with self.assertRaises(ParseError):
            parse_csv(HEADER + "water,in,10,L\n")
        r = run("stream,direction,amount,unit,density_kg_per_l\n"
                "water,in,10,L,0.997\nout,out,9.97,kg,\n")
        self.assertEqual(r.verdict, "PASS")

    def test_moles_need_and_use_molar_mass(self):
        with self.assertRaises(ParseError):
            parse_csv(HEADER + "naoh,in,10,mol\n")
        r = run("stream,direction,amount,unit,molar_mass_g_per_mol\n"
                "naoh,in,1000,mol,40\nout,out,40,kg,\n")
        self.assertEqual(r.verdict, "PASS")

    def test_accumulation_and_negative_accumulation(self):
        r = run(HEADER + "feed,in,100,kg\nprod,out,110,kg\n"
                         "tank,accumulation,-10,kg\n")
        self.assertEqual(r.verdict, "PASS")

    def test_negative_input_rejected(self):
        with self.assertRaises(ParseError):
            parse_csv(HEADER + "feed,in,-5,kg\n")

    def test_unknown_direction_unit_column(self):
        for bad in [HEADER + "x,sideways,1,kg\n",
                    HEADER + "x,in,1,furlong\n",
                    "stream,direction,amount,unit,evil\nx,in,1,kg,2\n",
                    "stream,amount,unit\nx,1,kg\n",
                    HEADER,
                    "",
                    HEADER + "x,in,1\n",
                    HEADER + ",in,1,kg\n"]:
            with self.assertRaises(ParseError, msg=bad):
                parse_csv(bad)

    def test_bom_blank_lines_and_quoted_commas(self):
        r = run("\ufeff" + HEADER + "\n\"feed, main\",in,\"1,000\",kg\n"
                "out,out,1000,kg\n\n")
        self.assertEqual(r.verdict, "PASS")
        self.assertEqual(r.streams[0].name, "feed, main")

    def test_duplicate_streams_merged_with_warning(self):
        r = run(HEADER + "feed,in,60,kg\nfeed,in,40,kg\nout,out,100,kg\n")
        self.assertEqual(r.verdict, "PASS")
        self.assertTrue(any("merged" in w for w in r.warnings))

    def test_zero_amount_warns_not_fails(self):
        r = run(HEADER + "feed,in,100,kg\nvent,out,0,kg\nout,out,100,kg\n")
        self.assertEqual(r.verdict, "PASS")
        self.assertTrue(any("zero" in w for w in r.warnings))

    def test_header_order_and_case(self):
        r = run("Unit,Amount,Direction,Stream\nkg,5,IN,feed\nkg,5,Output,out\n")
        self.assertEqual(r.verdict, "PASS")


class Verdicts(unittest.TestCase):
    def test_warn_and_fail_bands(self):
        warn = run(HEADER + "a,in,100,kg\nb,out,97,kg\n")
        fail = run(HEADER + "a,in,100,kg\nb,out,90,kg\n")
        self.assertEqual(warn.verdict, "WARN")
        self.assertEqual(fail.verdict, "FAIL")
        self.assertEqual(fail.closure_pct, Decimal("10"))

    def test_custom_tolerance(self):
        r = run(HEADER + "a,in,100,kg\nb,out,97,kg\n",
                tolerance_pct=Decimal("5"), warn_pct=Decimal("10"))
        self.assertEqual(r.verdict, "PASS")

    def test_no_input(self):
        self.assertEqual(run(HEADER + "b,out,0,kg\n").verdict, "PASS")
        r = run(HEADER + "b,out,5,kg\n")
        self.assertEqual(r.verdict, "FAIL")
        self.assertIsNone(r.closure_pct)

    def test_uncertainty_rss(self):
        r = run("stream,direction,amount,unit,uncertainty_pct\n"
                "a,in,100,kg,3\nb,out,100,kg,4\n")
        self.assertEqual(r.uncertainty_kg, Decimal("5"))  # 3-4-5 triangle

    def test_huge_numbers_exact(self):
        r = run(HEADER + "a,in,12345678901234567890,mg\n"
                         "b,out,12345678901234.567890,kg\n")
        self.assertEqual(r.residual, Decimal("0"))


class Cli(unittest.TestCase):
    def cli(self, text, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "massbalance.py"), "-", *args],
            input=text, capture_output=True, text=True, timeout=30)

    def test_exit_codes(self):
        self.assertEqual(self.cli(HEADER + "a,in,1,kg\nb,out,1,kg\n").returncode, 0)
        self.assertEqual(self.cli(HEADER + "a,in,1,kg\nb,out,0.5,kg\n").returncode, 2)
        bad = self.cli(HEADER + "a,in,oops,kg\n")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("line 2", bad.stderr)

    def test_json_output(self):
        import json
        out = self.cli(HEADER + "a,in,2,kg\nb,out,2,kg\n", "--format", "json")
        data = json.loads(out.stdout)
        self.assertEqual(data["verdict"], "PASS")
        self.assertEqual(data["total_in_kg"], 2.0)


if __name__ == "__main__":
    unittest.main()
