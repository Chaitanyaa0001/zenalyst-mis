# Mini MIS Dashboard

The pipeline imports SAP invoices, Tally vouchers, and bank statement lines
into SQLite, resolves party aliases, matches records, classifies exceptions,
calculates monthly MIS, and exports assessment files.

## Reviewer quick start

1. Clone or download this repository and open a terminal at its root,
   where the `run` file is located. Use Python 3.10 or later. The pipeline
   runs with the Python standard library.
2. Use the assessment data folder containing `sap_invoices.csv`,
   `tally_vouchers.csv`, and `bank_statement.csv`. An
   `opening_balances.json` file in the same folder is optional.
3. Run the command below, replacing the example path with the folder
   containing those CSVs. Use a fresh output directory for each different
   dataset. Paths with spaces work when quoted.

```bash
./run --input "/path/to/assessment-data" --output reviewer-output
```

On Windows, run the same entry point with the Python launcher:

```powershell
py -3 run --input "C:\path\to\assessment-data" --output reviewer-output
```

## Verify the results

- Inspect `reviewer-output/matches.csv` for reconciliation links and reasons,
  `reviewer-output/exceptions.csv` for flagged records, and
  `reviewer-output/mis_summary.json` for the figures by month.
- Open `reviewer-output/dashboard.html` in a browser. Select a reporting
  month and compare its metrics and vendor list with that month's JSON
  entry. The dashboard works offline and also shows the month's exceptions
  and a trend across all exported months.
- Rerun the same command with the same input and output paths. Source IDs
  are upserted in `reviewer-output/mis.sqlite`, and the three scored exports
  should be identical. The run also writes `dashboard_data.json` alongside
  the HTML.

The submitted July–September exports are in `output/`. With the supplied
July–September pack, the command reports three MIS periods, 823 SAP-to-Tally
links, 1,002 Tally-to-bank links, and 20 exceptions. Counts depend on the input
data.

## Tests

To run the full test suite, put the supplied July–September pack in
`data/Zenalyst_MIS_Assignment_Data/` and the July key in
`data/answer_key_july/`. Use the original supplied pack for these tests
because some assertions use its exact row counts.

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
