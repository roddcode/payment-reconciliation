# Synthetic statement fixtures

Everything here is synthetic. There is no real account, statement, reference,
amount, or cardholder data, and no fixture claims compatibility with a live
financial source or a specific bank export.

These files exercise the statement contract in `docs/SPEC.md` section 6: UTF-8
with an optional BOM, a header with the required `date`, `amount`, `currency`
columns (case-insensitive) and the optional `provider`, `reference`, `timestamp`
columns, `YYYY-MM-DD` calendar dates, exact positive `PEN` amounts with at most
two decimals, and one atomic import per exact file. A file's `provider` scope
is homogeneous: either absent or blank on every row (unknown scope) or the same
named provider on every row; mixing blank and named cells is rejected.

Layout:

- `v1/may-2026.csv`: three rows, one with an optional statement instant and one
  with empty optional cells.
- `v1/duplicate-rows.csv`: two byte-identical data rows that must remain two
  financial transactions; row content is never deduplicated.
- `v1/bad-amount.csv`: a row with excessive precision, which rejects the whole
  file.
- `v1/unknown-provider-scope.csv`: no `provider` column, so its rows have
  unknown reference scope.
