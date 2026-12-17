# Mini MIS Dashboard

The pipeline imports SAP invoices, Tally vouchers, and bank statement lines
into SQLite, resolves party aliases, matches records, classifies exceptions,
calculates monthly MIS, and exports assessment files.

## Run

Use Python 3.10+ and run from the repository root. The application uses
only the Python standard library. Put the supplied CSVs in the input folder
and optionally include `opening_balances.json` for opening-balance validation.

```bash
./run --input data/Zenalyst_MIS_Assignment_Data --output output
```

The command is repeatable. Source IDs are upserted, then reconciliation links
and exceptions are rebuilt from the imported records. It creates:

- `output/mis.sqlite`
- `output/matches.csv`
- `output/exceptions.csv`
- `output/mis_summary.json`
- `output/dashboard_data.json`
- `output/dashboard.html`

## Dashboard

Open `dashboard.html` from the output folder in a browser. It embeds the
same MIS and exception data as the exports and works offline. Change the
reporting month to update the figures, vendor list, and exceptions. The trend
shows all exported months. Rerun the command to refresh the dashboard.

## Tests

Put the supplied pack in `data/Zenalyst_MIS_Assignment_Data/` and the
July key in `data/answer_key_july/`.

```bash
python3 -m pip install -r requirements.txt
python3 -m pytest -q
```

The tests check parsing, idempotent imports and bank balances, party
resolution, July MIS values, and July match/exception F1 against the supplied
answer key.

## Matching and accounting assumptions

- The database retains source CSV fields by source ID for auditing.
- Dates are normalized to ISO and money is stored as integer paise.
- Party aliases are resolved only when the name score and winner margin clear
  configured thresholds. Salary, statutory, bank-charge, and interest labels
  are classified as non-party items; ambiguous aliases remain unresolved and
  are flagged for review.
- TDS rates are inferred from fully settled, referenced invoice/voucher pairs
  where the cash amount identifies one of the observed rates. Unobserved rates
  use 2% for customers and 0.1% for vendors until more evidence is available.
- SAP-to-Tally matching prioritizes invoice references, then supported
  one-character reference errors, party plus TDS-adjusted amount, and
  unambiguous multi-invoice/part-payment cases. Ambiguous amount-only choices
  are not forced.
- Tally-to-bank matching uses direction, party, amount, reference, and a
  five-day date window; exact cheque references may cross that date window.
  Monthly bank-charge and interest journal entries are matched to their
  statement lines; cheque-book issuance and ECS return fees are excluded from
  the recurring bank-charge journal grouping. Small same-party cash differences
  are linked and flagged. A combined voucher payment within fee tolerance is
  linked only when its same-party voucher group is unique. The reason and
  voucher exceptions document the difference.
- Invoices count as outstanding at full gross value until matched Tally
  allocations cover gross less TDS by the month end. Revenue and expenses use
  SAP net amounts; bank cash flow and closing balance use bank statement
  records.
- `unreconciled_count` and `unreconciled_amount` describe unmatched bank lines
  for that calendar month.

The local data and July answer key are for development only; do not include
them in the submission.
