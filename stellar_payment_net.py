"""Reconcile signed flows for successful direct payments by asset and account in units of 10^-7."""

import argparse
import json
import re
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

URL = "https://horizon-testnet.stellar.org/payments?order=desc&limit=100"


def units(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{1,12}(?:[.][0-9]{1,7})?", value
    ):
        raise ValueError(
            "expected a nonnegative decimal string with up to seven fractional digits"
        )
    whole, _, fraction = value.partition(".")
    result = int(whole) * 10_000_000 + int(fraction.ljust(7, "0"))
    if result > 2**63 - 1:
        raise ValueError("amount exceeds signed 64-bit range")
    return result


def records(data):
    rows = data["_embedded"]["records"]
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("expected an array of Horizon records")
    return rows


def fetch_pages(count, fetch, endpoint=URL):
    combined = []
    cursors = set()
    url = endpoint
    for index in range(count):
        batch = records(fetch(url))
        if not batch:
            break
        combined.extend(batch)
        if index + 1 < count:
            cursor = batch[-1]["paging_token"]
            if not cursor or cursor in cursors:
                raise ValueError("missing or stalled Horizon cursor")
            cursors.add(cursor)
            url = endpoint + "&" + urlencode({"cursor": cursor})
    return {"_embedded": {"records": combined}}


def unique(rows):
    seen = {}
    for record in rows:
        key = record.get("id")
        if key is not None:
            if not isinstance(key, str) or not key:
                raise ValueError("invalid id")
            if key in seen:
                if seen[key] != record:
                    raise ValueError(f"conflicting records for {key}")
                continue
            seen[key] = record
        yield record


def participants(row, muxed):
    return tuple(
        (row.get(k + "_muxed") if muxed else None) or row[k] for k in ("from", "to")
    )


def asset(row):
    return (
        "XLM"
        if row["asset_type"] == "native"
        else row["asset_code"] + ":" + row["asset_issuer"]
    )


def analyze(data, muxed=False, gross=False):
    rows = records(data)
    flows = {}
    gross_flows = {}
    skipped = 0
    for row in unique(rows):
        if row["type"] == "payment" and type(row["transaction_successful"]) is not bool:
            raise ValueError("expected boolean transaction status")
        if row["type"] != "payment" or not row["transaction_successful"]:
            skipped += 1
            continue
        key = asset(row)
        balances = flows.setdefault(key, {})
        gross_accounts = gross_flows.setdefault(key, {}) if gross else None
        amount = units(row["amount"])
        for account, sign in zip(participants(row, muxed), (-1, 1), strict=True):
            balances[account] = balances.get(account, 0) + sign * amount
            if gross:
                totals = gross_accounts.setdefault(
                    account, {"incoming": 0, "outgoing": 0}
                )
                totals["outgoing" if sign < 0 else "incoming"] += amount
    result = {"flows": flows, "skipped": skipped}
    if gross:
        result["gross"] = gross_flows
    return result


def statement(data, account, muxed=False, gross=False):
    """Return payment deltas for one exact identifier within the supplied window."""
    if not isinstance(account, str) or not account.strip():
        raise ValueError("expected an account identifier")
    assets = {}
    gross_assets = {}
    entries = []
    for row in unique(records(data)):
        if row["type"] != "payment":
            continue
        if type(row["transaction_successful"]) is not bool:
            raise ValueError("expected boolean transaction status")
        if not row["transaction_successful"]:
            continue
        sender, recipient = participants(row, muxed)
        if account not in (sender, recipient):
            continue
        key = asset(row)
        amount = units(row["amount"])
        delta = amount * ((recipient == account) - (sender == account))
        assets[key] = assets.get(key, 0) + delta
        if gross:
            totals = gross_assets.setdefault(
                key, {"incoming": 0, "outgoing": 0}
            )
            if sender == account:
                totals["outgoing"] += amount
            if recipient == account:
                totals["incoming"] += amount
        entries.append(
            {
                "id": row.get("id"),
                "asset": key,
                "delta": delta,
                "counterparty": sender if recipient == account else recipient,
            }
        )
    result = {"account": account, "net": assets, "entries": entries}
    if gross:
        result["gross"] = gross_assets
    return result


def reconcile(data, expected, muxed=False):
    if not isinstance(expected, list):
        raise TypeError("expected an array of deposit expectations")

    normalized = []
    seen = set()
    fields = {"id", "recipient", "asset", "amount"}
    for item in expected:
        if not isinstance(item, dict) or set(item) != fields:
            raise ValueError(
                "each expectation must contain id, recipient, asset and amount"
            )
        operation_id = item["id"]
        recipient = item["recipient"]
        asset_id = item["asset"]
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("expected a non-empty operation id")
        if operation_id in seen:
            raise ValueError(f"duplicate expected operation id {operation_id}")
        seen.add(operation_id)
        if not isinstance(recipient, str) or not recipient.strip():
            raise ValueError("expected a recipient identifier")
        if not isinstance(asset_id, str) or not (
            asset_id == "XLM"
            or (
                asset_id.count(":") == 1
                and all(
                    part and part.strip() == part
                    for part in asset_id.split(":", 1)
                )
            )
        ):
            raise ValueError("expected an asset identity such as XLM or CODE:ISSUER")
        normalized.append(
            (operation_id, recipient, asset_id, units(item["amount"]))
        )

    operations = {
        row["id"]: row for row in unique(records(data)) if row.get("id") is not None
    }
    matched, missing, failed, mismatched = [], [], [], []
    for operation_id, recipient, asset_id, amount in normalized:
        row = operations.get(operation_id)
        if row is None:
            missing.append(operation_id)
            continue
        if row["type"] != "payment":
            mismatched.append({"id": operation_id, "fields": ["type"]})
            continue
        if type(row["transaction_successful"]) is not bool:
            raise ValueError("expected boolean transaction status")
        if not row["transaction_successful"]:
            failed.append(operation_id)
            continue

        actual_recipient = participants(row, muxed)[1]
        differing = []
        if actual_recipient != recipient:
            differing.append("recipient")
        if asset(row) != asset_id:
            differing.append("asset")
        if units(row["amount"]) != amount:
            differing.append("amount")
        if differing:
            mismatched.append({"id": operation_id, "fields": differing})
        else:
            matched.append(operation_id)
    return {
        "matched": matched,
        "missing": missing,
        "failed": failed,
        "mismatched": mismatched,
    }


def fetch(url):
    with urlopen(url, timeout=20) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="%(prog)s 0.2.0")
    parser.add_argument(
        "--save-input", metavar="PATH", help="write replayable input JSON to a new file"
    )
    network = parser.add_mutually_exclusive_group()
    network.add_argument(
        "--mainnet",
        action="store_true",
        help="read public Stellar network data via Horizon",
    )
    network.add_argument(
        "--testnet",
        action="store_true",
        help="read from Stellar Testnet instead of stdin",
    )
    parser.add_argument(
        "--muxed",
        action="store_true",
        help="separate muxed account identifiers when present",
    )
    parser.add_argument(
        "--gross",
        action="store_true",
        help="include incoming and outgoing totals alongside net flows",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=None,
        help="fetch 1 to 20 Horizon pages of up to 100 records each",
    )
    parser.add_argument(
        "--account",
        help="show one account's entries and net amounts within this sample",
    )
    parser.add_argument(
        "--expected-deposits",
        metavar="FILE",
        help="reconcile a local expected-deposits JSON list against stdin payments",
    )
    args = parser.parse_args()
    if args.pages is not None and (
        not (args.testnet or args.mainnet) or not 1 <= args.pages <= 20
    ):
        parser.error("--pages requires --testnet or --mainnet and a value from 1 to 20")
    if args.expected_deposits is not None and (
        args.account is not None
        or args.gross
        or args.testnet
        or args.mainnet
        or args.pages is not None
    ):
        parser.error(
            "--expected-deposits is offline and cannot be combined with "
            "--account, --gross or network options"
        )
    try:
        endpoint = (
            URL.replace("horizon-testnet.stellar.org", "horizon.stellar.org")
            if args.mainnet
            else URL
        )
        data = (
            fetch_pages(args.pages or 1, fetch, endpoint)
            if args.testnet or args.mainnet
            else json.load(sys.stdin)
        )
        if args.expected_deposits is not None:
            with open(args.expected_deposits, encoding="utf-8") as stream:
                expected = json.load(stream)
            result = reconcile(data, expected, muxed=args.muxed)
        elif args.account is not None:
            result = statement(data, args.account, args.muxed, args.gross)
        else:
            result = analyze(data, muxed=args.muxed, gross=args.gross)

        output = json.dumps(result, indent=2, sort_keys=True)
        if args.save_input:
            with open(args.save_input, "x", encoding="utf-8") as stream:
                json.dump(data, stream)
                stream.write("\n")
        print(output)
        return 0
    except (OSError, KeyError, ValueError, TypeError, ArithmeticError) as error:
        print(f"Cannot process Horizon data: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
