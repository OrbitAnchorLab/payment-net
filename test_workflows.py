import json
import subprocess
import sys
import unittest
from pathlib import Path

import report
from stellar_payment_net import statement


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path("example.json").read_text())
        self.rows = self.data.get("_embedded", {}).get("records", [])

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "report.py", *args],
            check=False,
            input=json.dumps(self.data),
            text=True,
            capture_output=True,
        )

    def test_invalid_input_writes_no_report(self):
        self.data = {}
        result = self.cli()
        self.assertEqual(result.returncode, 1)
        self.assertFalse(result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_cursor_escaping_and_empty_page(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return {
                "_embedded": {
                    "records": [{"paging_token": "a&b"}] if len(calls) == 1 else []
                }
            }

        result = report.fetch_pages(3, fetch)
        self.assertEqual(len(report.records(result)), 1)
        self.assertEqual(calls, [report.URL, report.URL + "&cursor=a%26b"])

    def test_stalled_cursor(self):
        with self.assertRaisesRegex(ValueError, "stalled"):
            report.fetch_pages(
                3, lambda url: {"_embedded": {"records": [{"paging_token": "a"}]}}
            )

    def test_offline_pagination_rejected(self):
        self.assertEqual(self.cli("--pages", "2").returncode, 2)

    def test_duplicate_and_conflicting_identity(self):
        row = self.rows[0]
        row["id"] = "same"
        expected = report.analyze(self.data)
        self.rows.append(row.copy())
        self.assertEqual(report.analyze(self.data), expected)
        self.rows[-1]["other"] = True
        with self.assertRaisesRegex(ValueError, "conflicting"):
            report.analyze(self.data)

    def test_amount_precision(self):
        self.assertEqual(report.units("922337203685.4775807"), 2**63 - 1)
        for value in (
            "922337203685.4775808",
            "0.00000001",
            "-1",
            "Infinity",
            "1e3",
            0.2,
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                report.units(value)

    def test_muxed_reconciliation(self):
        self.rows[0]["to_muxed"] = "M1"
        self.rows.append(dict(self.rows[0], to_muxed="M2"))
        self.assertEqual(report.analyze(self.data)["flows"]["XLM"]["B"], 20000002)
        balances = json.loads(self.cli("--muxed").stdout)["flows"]["XLM"]
        self.assertEqual(sum(balances.values()), 0)
        self.assertEqual(balances["M2"], 10000001)

    def test_exclude_failed(self):
        self.rows[0]["transaction_successful"] = False
        self.assertEqual(report.analyze(self.data), {"flows": {}, "skipped": 2})

    def test_separate_issuers(self):
        self.rows[0].update(
            asset_type="credit_alphanum4", asset_code="USD", asset_issuer="A"
        )
        self.rows.append(dict(self.rows[0], asset_issuer="B"))
        self.assertEqual(set(report.analyze(self.data)["flows"]), {"USD:A", "USD:B"})

    def test_gross_totals_reconcile_and_preserve_identifiers(self):
        self.data = json.loads(Path("gross.json").read_text())
        self.rows = self.data["_embedded"]["records"]

        default = report.analyze(self.data, muxed=True)
        self.assertNotIn("gross", default)

        result = json.loads(self.cli("--gross", "--muxed").stdout)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(
            set(result["flows"]), {"XLM", "USD:ISSUER1", "USD:ISSUER2"}
        )
        self.assertEqual(result["flows"]["XLM"], {"A": 0, "B": 0})
        self.assertEqual(
            result["gross"]["XLM"],
            {
                "A": {"incoming": 50_000_000, "outgoing": 50_000_000},
                "B": {"incoming": 62_500_000, "outgoing": 62_500_000},
            },
        )
        self.assertEqual(result["gross"]["USD:ISSUER1"]["M1"]["incoming"], 10_000_000)
        self.assertEqual(result["gross"]["USD:ISSUER1"]["M2"]["incoming"], 20_000_000)
        self.assertEqual(result["gross"]["USD:ISSUER2"]["M1"]["incoming"], 30_000_000)
        for key, accounts in result["gross"].items():
            for account, totals in accounts.items():
                self.assertEqual(
                    totals["incoming"] - totals["outgoing"],
                    result["flows"][key][account],
                )

    def test_account_statement_includes_optional_gross_totals(self):
        self.data = json.loads(Path("gross.json").read_text())
        result = statement(self.data, "B", gross=True)
        self.assertEqual(result["net"]["XLM"], 0)
        self.assertEqual(
            result["gross"]["XLM"],
            {"incoming": 62_500_000, "outgoing": 62_500_000},
        )

    def test_expected_deposit_reconciliation(self):
        self.data = json.loads(Path("reconcile-payments.json").read_text())
        result = self.cli(
            "--muxed", "--expected-deposits", "expected-deposits.json"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "matched": ["deposit-match"],
                "missing": [],
                "failed": [],
                "mismatched": [
                    {"id": "deposit-mismatch", "fields": ["recipient", "asset"]}
                ],
            },
        )

    def test_expected_deposit_failed_and_missing(self):
        data = json.loads(Path("reconcile-payments.json").read_text())
        data["_embedded"]["records"].append(
            {
                "id": "deposit-failed",
                "type": "payment",
                "transaction_successful": False,
                "asset_type": "credit_alphanum4",
                "asset_code": "USD",
                "asset_issuer": "ISSUER1",
                "from": "A",
                "to": "B",
                "to_muxed": "M1",
                "amount": "1.25",
            }
        )
        result = report.reconcile(
            data,
            [
                {
                    "id": "deposit-failed",
                    "recipient": "M1",
                    "asset": "USD:ISSUER1",
                    "amount": "1.25",
                },
                {
                    "id": "not-in-sample",
                    "recipient": "M1",
                    "asset": "USD:ISSUER1",
                    "amount": "1.25",
                },
            ],
            muxed=True,
        )
        self.assertEqual(result["failed"], ["deposit-failed"])
        self.assertEqual(result["missing"], ["not-in-sample"])

    def test_expected_deposit_validation_and_muxed_matching(self):
        self.data = json.loads(Path("reconcile-payments.json").read_text())
        expected = json.loads(Path("expected-deposits.json").read_text())
        without_muxed = report.reconcile(self.data, expected)
        self.assertIn("recipient", without_muxed["mismatched"][0]["fields"])
        with self.assertRaisesRegex(ValueError, "duplicate expected"):
            report.reconcile(self.data, [expected[0], expected[0]], muxed=True)
        malformed = [dict(expected[0], amount="1e3")]
        with self.assertRaises(ValueError):
            report.reconcile(self.data, malformed, muxed=True)

    def test_expected_deposits_reject_incompatible_options(self):
        for args in (("--gross",), ("--account", "A"), ("--testnet",), ("--mainnet",)):
            with self.subTest(args=args):
                result = self.cli("--expected-deposits", "expected-deposits.json", *args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
                self.assertIn("--expected-deposits", result.stderr)

    def test_expected_deposit_asset_and_exact_amount(self):
        data = json.loads(Path("reconcile-payments.json").read_text())
        deposit = json.loads(Path("expected-deposits.json").read_text())[0]
        for asset in ("USD:A:B", "USD:", ":ISSUER1"):
            with self.subTest(asset=asset), self.assertRaisesRegex(ValueError, "asset"):
                report.reconcile(data, [dict(deposit, asset=asset)])
        result = report.reconcile(data, [dict(deposit, amount="1.2500001")], muxed=True)
        self.assertEqual(
            result["mismatched"], [{"id": deposit["id"], "fields": ["amount"]}]
        )
