<h1 align="center">payment-reconciliation</h1>

<p align="center"><b>A payment notification is not a payment.</b></p>

<p align="center">
  <a href="https://github.com/roddcode/payment-reconciliation/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/roddcode/payment-reconciliation/ci.yml?branch=main&style=for-the-badge&labelColor=1B2A30&color=0F6B4F&label=CI" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12+-0F6B4F?style=for-the-badge&labelColor=1B2A30" alt="Python 3.12+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-0F6B4F?style=for-the-badge&labelColor=1B2A30" alt="Apache-2.0 license"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#guarantees-and-their-tests">Guarantees</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#limits-of-v01">Limits</a> ·
  <a href="docs/SPEC.md">Specification</a>
</p>

<p align="center">English · <a href="README.es.md">Español</a></p>

A wallet app says "you received S/ 25.00". That message can arrive twice, arrive late, be edited, or
look exactly like another customer's payment. `payment-reconciliation` treats it as a claim, compares
it with an independent bank or wallet statement, and reports only what the evidence supports.

Use it at closing time to answer two questions: **Which notifications have statement evidence?
Which ones still need a person to check?** It cannot authorize a sale, identify an order or move
money. If the statement only shows one deposit for two identical alerts, check the wallet before
handing over goods.

The demo shows the difference. It sends **106 notifications that add up to S/ 2,783.00**, against a
statement that holds S/ 70.00. The result:

| Amount | What the evidence supports |
| --- | --- |
| **S/ 50.00** | Proven: two payments, each tied to its own statement row |
| **S/ 20.00** | The money is there, but nothing shows who paid which row |
| **S/ 40.00** | Notified, with no corresponding deposit in this statement |

![Local dashboard after the demo: S/ 50.00 corroborated, S/ 40.00 pending evidence, 99 retries without effect and S/ 20.00 ambiguous](docs/assets/dashboard.png)

*The local dashboard after the demo. All data is synthetic.*

It is a Python command-line tool with an authenticated webhook, a SQLite database and a local
dashboard. The matching is deterministic and never calls an LLM.

## Quick start

You need Python 3.12+ and [`uv`](https://docs.astral.sh/uv/). The package is not on PyPI yet, so
install it from the repository:

```bash
git clone https://github.com/roddcode/payment-reconciliation.git
cd payment-reconciliation
uv sync --locked --python 3.12
uv run payment-reconciliation demo
```

Open `http://127.0.0.1:8000/`. The demo needs no configuration and no credentials. To print the
result in the terminal without starting a server, add `--no-serve`.

The demo covers five situations where "notification = sale" goes wrong:

| Situation | What arrives | What it reports |
| --- | --- | --- |
| Retry storm | The same S/ 25.00 notification, delivered 100 times concurrently | One payment, 99 retries without effect |
| Two real payments, same amount | Another S/ 25.00 with a different reference | A second payment, not a duplicate |
| Notification without money | S/ 40.00 that the statement does not contain | `UNMATCHED`, shown as "Uncorroborated" |
| Indistinguishable payments | Two S/ 10.00 notifications, two S/ 10.00 rows, no reference | `AGGREGATE_AMBIGUOUS`: S/ 20.00 balances, nobody is paired |
| Bad input | An unknown format, and a known event with edited content | Two recorded exceptions, never counted as money |

## What it can answer

Every result belongs to one of four classes. Being deterministic does not make it certain, so
"I cannot tell" is a valid answer.

| Class | Meaning |
| --- | --- |
| `UNAMBIGUOUS_MATCH` | One notification and one statement row from the same provider share a unique reference, amount and currency within the accepted time window |
| `AGGREGATE_AMBIGUOUS` | The totals balance as a group, but nothing shows who paid which row |
| `UNMATCHED` | One side is missing, or several explanations compete |
| `CONTRADICTORY` | The evidence disagrees, for example the same reference with another amount |

The full decision rules and reason codes are in the [specification](docs/SPEC.md#8-reconciliation-contract).

## Guarantees and their tests

| Guarantee | Test |
| --- | --- |
| 100 simultaneous HTTP deliveries of one event store one payment | [`test_webhook.py`](tests/test_webhook.py) |
| The same event with different content returns `409` and is recorded | [`test_webhook.py`](tests/test_webhook.py) |
| Importing the same CSV file twice adds nothing | [`test_csv_import.py`](tests/test_csv_import.py) |
| Equal payments without a reference are never paired | [`test_reconciliation.py`](tests/test_reconciliation.py) |
| Reconciling one day keeps a match that crosses midnight | [`test_scoped_reconciliation.py`](tests/test_scoped_reconciliation.py) |
| The dashboard never mixes two database states | [`test_dashboard_snapshot.py`](tests/test_dashboard_snapshot.py) |
| In simulated worlds with unique references, no notification is tied to another payment | [`test_evidence_simulator.py`](tests/test_evidence_simulator.py) |
| Outside the local machine, the dashboard requires a token | [`test_dashboard_auth.py`](tests/test_dashboard_auth.py) |

## How often is the wrong payment confirmed?

The repository includes a simulator that knows which payments really happened. It loses, repeats and
delays notifications, removes statement rows and references, and then checks every confirmation
against the truth. All methods receive the same evidence.

Rough scenario, 4,000 simulated payments in a small shop with only eight prices:

| Method | Right | Wrong payment confirmed | Not confirmed |
|---|---:|---:|---:|
| Amount and date | 1,611 | 1,725 | 1,641 |
| Reference first, then amount and date | 2,493 | 861 | 759 |
| `payment-reconciliation` | 1,391 | 0 | 1,861 |

The cost is visible: this project leaves more payments for a person to review. "Not confirmed" counts
only payments that had both a notification and a statement row. The fault rates are
[assumptions chosen to stress the methods](benchmarks/evidence_simulator.py), so read the table as a
comparison and not as a prediction for a real shop. Zero is also not a guarantee: when the bank reuses
a reference and the evidence that would reveal it is lost, the project can be wrong, as it was twice in
the third scenario. See [Limitations](docs/LIMITATIONS.md).

### When the message has no reference

Other public projects report that real Yape and Plin messages carry no operation number. In the same
shop, with no references but a time on every statement row:

| Method | Right | Wrong payment confirmed | Not confirmed |
|---|---:|---:|---:|
| Amount and date | 2,208 | 1,128 | 1,044 |
| Only candidate by amount and time | 2,346 | 16 | 906 |
| `payment-reconciliation` | 0 | 0 | 3,252 |

The third row has zero errors because the engine confirms nothing without a reference.
The second row is a baseline that accepts a unique pair by amount and time. Of its 16 wrong
confirmations, 12 involve a payment missing from the statement.

### What would a person review?

After reconciliation, `review-candidates` only shows ambiguous groups with one notification and one
timed row, both without a reference. Neither can have another candidate within 15 minutes.
Suggestions never change a confirmed total.

Suppose two customers pay S/ 25.00 a minute apart. The first payment is missing from the statement;
the second notification never arrives. The surviving notification and row look unique, but they
belong to different payments. [Run this exact case](tests/test_evidence_simulator.py):

```bash
uv run pytest -q tests/test_evidence_simulator.py -k review_queue
```

In the no-reference scenario, **639 of 645 suggestions** paired evidence from the same payment
(99.07% precision). Six were wrong. In four of those six, the notified payment was missing from the
statement. The other three scenarios produced no suggestions. This measures suggested pairs, not
coverage of the 4,000 payments or the accuracy of a store's decisions. Reproduce all four scenarios:

```bash
uv run python benchmarks/evidence_simulator.py
```

## Use it with your own data

```bash
# 1. Receive notifications. The server does not start without a token.
export PAYRECON_WEBHOOK_TOKEN="replace-with-a-strong-secret"
uv run payment-reconciliation serve --db payments.sqlite3

# 2. Import the statement
uv run payment-reconciliation import-csv fixtures/statements/v1/may-2026.csv --db payments.sqlite3

# Or import the spreadsheet Yape emails you
uv run payment-reconciliation import-yape-report ReporteTransacciones.xlsx --db payments.sqlite3

# 3. Reconcile, optionally for one provider or date range
uv run payment-reconciliation reconcile --db payments.sqlite3 --provider yape --date-from 2026-05-01 --date-to 2026-05-31

# Review suggestions separately (optional)
uv run payment-reconciliation review-candidates --db payments.sqlite3

# 4. Export the results as JSON or CSV
uv run payment-reconciliation export --db payments.sqlite3 --format json --output outcomes.json
```

In PowerShell, set the token with `$env:PAYRECON_WEBHOOK_TOKEN = "replace-with-a-strong-secret"`.

- The [Android collector guide](examples/android-message487/README.md) explains how to send
  notifications to the webhook.
- A statement belongs to one provider: name it on every row or leave it blank on every row. A file
  that mixes both is rejected.
- Yape workbook limits: 4 MiB on disk, 16 MiB of declared uncompressed data, 256 ZIP entries, and 10,000 rows by 64 columns on the first worksheet.
- `import-yape-report` keeps only the payments you received. Names, messages and your phone number are
  not stored. Replaying the same converted report adds nothing. If a different report repeats an
  amount in the same second, the whole import stops at `yape_report_overlap`. Check the indicated
  row and request a non-overlapping period. A collision does not prove a duplicate.
- `reconcile` with a filter replaces only results that are entirely inside it. A result that crosses
  the boundary stays as it was, even if new evidence contradicts it, and the command tells you so.
  Run it without filters to check everything.
- `demo --db <path>` creates a new file and refuses to overwrite an existing one.

## How it works

```mermaid
flowchart LR
    N["Wallet notification"] -->|"authenticated webhook"| O["Observation"]
    C["Bank or wallet statement"] -->|"CSV import"| T["Transaction"]
    O --> R["Deterministic reconciliation"]
    T --> R
    R --> D["Dashboard, JSON and CSV"]
```

Notifications and statement rows are stored separately, and no notification can confirm itself.
Amounts are integer cents. Writes run in `BEGIN IMMEDIATE` transactions, so simultaneous retries wait
their turn. See [Architecture](docs/ARCHITECTURE.md).

The arithmetic comes from [`tieout`](https://pypi.org/project/tieout/) 0.1.0, copied into the
repository with its license and every local change recorded. Its matches are only candidates. `tieout`
breaks some ties by date, which is reasonable for ledgers and wrong as proof of payment, so this
project decides what each candidate is allowed to prove.

## Prior art

Good reconciliation tools already exist. If you only need to match two sets of records, look at
these first:

| Project | License | What it does |
| --- | --- | --- |
| [`tieout`](https://pypi.org/project/tieout/) 0.1.0 | Apache-2.0 | Matches bank, payment-provider, ledger and invoice records, and explains every match |
| [`reconcile-py`](https://pypi.org/project/reconcile-py/) 0.1.0 | MIT | Deterministic, explainable fuzzy reconciliation of financial record sets |
| [OpenRecon](https://github.com/Naresh-Paturi-Community/openrecon) | MIT | Matches processor, gateway and internal ledger transactions, and checks fees and amounts |

This project covers an earlier step: receiving unreliable phone notifications, making retries
harmless, and keeping them separate from financial evidence until a statement supports them.

## Limits of v0.1

[Release checks](docs/SPEC.md#next-step) are still open. Back up older databases before upgrading:
initialization adds a nullable source column. Keep [CSV and Yape reporting periods separate](docs/LIMITATIONS.md).

| Area | Current state |
| --- | --- |
| Android | Tested from an [Android 15 emulator](examples/android-message487/README.md#run-the-whole-path-on-an-emulator) with synthetic messages, not with a physical phone or real Yape notifications. Android 15 can hide texts that contain codes |
| Wallets | Three message formats: a synthetic one (`yape/v1`), and the Yape and Plin (BBVA) messages other projects report. The reported ones have no reference and we have not verified them on a phone |
| Currency | PEN only |
| Scale | One machine and one SQLite file. No accounts or multi-tenant use |
| Data | Every fixture, test and demo is synthetic |

More detail in [Limitations](docs/LIMITATIONS.md).

## Security and stored data

- The webhook token proves who sent a notification, not that money arrived.
- The dashboard is open when the server listens on your own machine only, which is the default. On any
  other address it requires the same token, which a browser cannot send by itself. To view it from
  another computer, keep the default address and connect through an SSH tunnel.
- Notification text, sender names and clear-text references are not stored. References are stored as
  unsalted SHA-256, which does **not** make a short reference anonymous: it can be guessed by trying
  every value. Event identifiers and CSV file names are stored as received.

Read [SECURITY.md](SECURITY.md) before exposing the server to a network.

## Verify it yourself

```bash
uv run ruff check .
uv run mypy src tests
uv run pytest
uv run python benchmarks/bench_reconciliation.py
```

The tests run offline and need no credentials. One of them generates random sets of amounts, counts by
brute force how many ways they balance, and fails if the engine calls a set ambiguous when more than
one explanation fits. The benchmark reconciles 1,250 synthetic records (650
notifications and 600 statement rows) and must produce 500 matches, 50 ambiguous groups and 50
unmatched results. It prints the elapsed time, which depends on your machine.

The [evidence simulator](https://github.com/roddcode/payment-reconciliation/pull/1) also had to be
tested, because its first version passed with a known bug in the engine:
[My simulator was green and proved nothing](https://www.roddcode.com/en/writing/my-simulator-was-green-and-proved-nothing).

## License

[Apache-2.0](LICENSE). Reused code, versions and licenses are listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
