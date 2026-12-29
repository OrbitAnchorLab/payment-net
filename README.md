# payment-net

Reconcile signed flows for successful direct payments by asset and account in units of 10^-7. Other operations are counted as skipped. This is a partial flow report and excludes fees.

## Reconcile a payment account

[Try the interactive demo](https://orbitanchorlab.github.io/.github/#demo/payment-net) · [Open issues](https://github.com/OrbitAnchorLab/payment-net/issues)

Select SHOP. Two successful payments leave a net credit of 2.5 XLM (25,000,000 units). The failed payment is excluded.

Choose **Download JSON** in the demo. From this repository, run the following with the downloaded file in your current directory. This example uses synthetic records and requires only Python 3.11 or newer.

```sh
python3 report.py --account SHOP < payment-net-demo.snapshot.json
```

## Install the preview

From a source checkout on Python 3.11 or newer, run these commands in a virtual environment. The installed command has no runtime dependencies beyond Python.

```sh
python -m pip install .
stellar-payment-net --version
stellar-payment-net --testnet --save-input testnet.snapshot.json > first.json
stellar-payment-net < testnet.snapshot.json > replay.json
diff -u first.json replay.json
```

The last command should produce no differences. Use a fresh filename for each capture. The CLI refuses to replace an existing snapshot. A snapshot contains the input to the analysis, including any identifiers in the response. Keep it private when processing customer data.

Use `--mainnet` for read-only access to the public Stellar network. Without a network option the command reads stdin. Snapshots do not record the network, so keep the network name in your filename.

## Trace one account through a sample

```sh
stellar-payment-net --account B < example.json
stellar-payment-net --account M1 --muxed < workflow.json
```

The first example credits B with 10,000,001 integer units of XLM (1.0000001 XLM). Entries preserve input order and include the operation ID when supplied. The net for each asset equals the sum of its signed entries. A self-transfer produces one zero entry. Failed transactions and non-payment operations are excluded.

The account filter runs locally after retrieval. It only covers the supplied snapshot or selected network pages. For an account history, supply that account’s Horizon payments export on stdin. An empty result means there were no matches in the sample. With `--muxed`, use the exact muxed identifier when present.

## Python integration

```python
import json
from pathlib import Path
from stellar_payment_net import analyze

snapshot = json.loads(Path("testnet.snapshot.json").read_text())
print(analyze(snapshot))
```

## Try it offline

Use Python 3.11 or newer with the standard library. Run from the repository root. The sample identifiers are synthetic.

```sh
python3 report.py < example.json
```

```json
{
  "flows": {
    "XLM": {
      "A": -10000001,
      "B": 10000001
    }
  },
  "skipped": 1
}
```

## Reconcile muxed payment destinations without losing asset identity

```sh
python3 report.py --muxed < workflow.json
```

An anchor receiving payments for two customers through account B can separate them with this option. M1 receives 1.0000001 XLM and M2 receives 2 XLM. The default view combines both under B. Each asset sums to zero across senders and recipients.

```json
{
  "flows": {
    "XLM": {
      "A": -30000001,
      "M1": 10000001,
      "M2": 20000000
    }
  },
  "skipped": 0
}
```

Only successful direct payments enter the totals. The skipped count includes other operation types and failed direct payments present in the input. Path payments, account creation, contract events and transaction fees are outside the calculation. A net flow does not establish an ending balance.

## Add gross inflow and outflow totals

Use `--gross` to add incoming and outgoing amounts beside the signed net flows. The totals use the same asset issuer and account/muxed-identifier keys as `flows`. A self-transfer counts once as incoming and once as outgoing, so it increases gross activity but leaves net unchanged. Failed transfers remain excluded.

```sh
python3 report.py --gross --muxed < gross.json
```

In the synthetic sample, A and B exchange equal XLM amounts and B also self-transfers. Their net XLM flows are zero despite gross movement of 50,000,000 units for A and 62,500,000 for B. The failed transfer is skipped. The two USD issuers remain separate, and B's muxed IDs M1 and M2 are reported independently. For each account and asset, incoming minus outgoing equals net.

```json
{
  "flows": {
    "USD:ISSUER1": {"A": -30000000, "M1": 10000000, "M2": 20000000},
    "USD:ISSUER2": {"A": -30000000, "M1": 30000000},
    "XLM": {"A": 0, "B": 0}
  },
  "gross": {
    "USD:ISSUER1": {
      "A": {"incoming": 0, "outgoing": 30000000},
      "M1": {"incoming": 10000000, "outgoing": 0},
      "M2": {"incoming": 20000000, "outgoing": 0}
    },
    "USD:ISSUER2": {
      "A": {"incoming": 0, "outgoing": 30000000},
      "M1": {"incoming": 30000000, "outgoing": 0}
    },
    "XLM": {
      "A": {"incoming": 50000000, "outgoing": 50000000},
      "B": {"incoming": 62500000, "outgoing": 62500000}
    }
  },
  "skipped": 1
}
```

## Reconcile expected deposits

Use `--expected-deposits FILE` to compare a local JSON array of expected operation IDs, recipients, asset identities, and decimal amounts with the payment records on stdin. The example runs offline and uses `--muxed` to match the exact recipient identifier. Repeated identical Horizon records count once. Unrelated payments are ignored. Missing means the operation ID is absent from the supplied sample.

```sh
python3 report.py --expected-deposits expected-deposits.json --muxed < reconcile-payments.json
```

The two-deposit example has one match and one mismatch. The second payment has the expected amount but the wrong muxed recipient and issuer-qualified asset, so both differing fields are named.

```json
{
  "failed": [],
  "matched": ["deposit-match"],
  "mismatched": [
    {"fields": ["recipient", "asset"], "id": "deposit-mismatch"}
  ],
  "missing": []
}
```

Failed direct payments are classified as failed even when their other fields agree. Only successful direct `payment` operations are eligible to match. Other operation types with an expected ID are mismatched by `type`. Duplicate expected IDs and malformed amounts are rejected. Use `XLM` or `CODE:ISSUER` for the asset. This offline report cannot be combined with `--account`, `--gross` or network options.

## Read Stellar Testnet

```sh
python3 report.py --testnet --pages 2
```

[Inspect the raw Horizon response](https://horizon-testnet.stellar.org/payments?order=desc&limit=100). The offline command expects the same JSON structure. Save the raw response to replay an observation later. Report output has a different structure.

Live reads default to one page. Use `--pages N` with either network for 1 to 20 pages, each containing up to 100 rows. The last paging token selects the next page. An empty page stops the scan. Pages can change during collection. Identical records sharing a `id` count once. Conflicting copies cause an error. Rows without this field count individually. Input amounts are nonnegative decimal strings with up to seven fractional digits. Integer amounts in the output use units of 0.0000001 of the corresponding asset.

The CLI writes JSON to stdout. Input and network errors return status 1 with a diagnostic on stderr. Invalid command options return status 2. The tool reads public data and never needs a wallet or signing key.

## Development

Run `python3 -m unittest -v` for the offline suite. See [contributing](CONTRIBUTING.md) for a project idea and how to report an unexpected result.

Licensed under [Apache-2.0](LICENSE).
