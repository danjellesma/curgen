# Use the data with your tool

CURGen writes standard Parquet in the layout of an AWS CUR 2.0 export, so anything that reads a
real export should need little or no change. In the examples below, `<run_dir>` is the directory
printed at the end of a run.

## DuckDB

`curgen query` is the shortest route. To use your own DuckDB session or script, read the files
directly. `BILLING_PERIOD` comes from the directory name when you turn on Hive partitioning. All
[timestamps are UTC](../OUTPUT_FORMAT_SPEC.md#timestamp-formats): CUR 2.0 stores the UTC wall-clock
value in a timestamp without a time zone, while FOCUS tags its timestamps as UTC. Set the session
to UTC too so timezone-aware data (FOCUS and ground truth JSON) is displayed in UTC:

```sql
SET TimeZone='UTC';

SELECT BILLING_PERIOD,
       line_item_product_code,
       ROUND(SUM(line_item_unblended_cost), 2) AS cost
FROM read_parquet('<run_dir>/cur2/data/*/*.parquet', hive_partitioning = true)
GROUP BY 1, 2
ORDER BY 3 DESC;
```

To keep a copy in a table:

```sql
CREATE TABLE cur AS
SELECT * FROM read_parquet('<run_dir>/cur2/data/*/*.parquet');
```

## CURViz

To browse a run rather than query it, [CURViz](https://github.com/danjellesma/curviz) opens the
`cur2/` data in a local cost explorer: `uvx curviz <run_dir>`.

## Polars

```python
import polars as pl

top_services = (
    pl.scan_parquet("<run_dir>/cur2/data/**/*.parquet", hive_partitioning=False)
    .group_by("line_item_product_code")
    .agg(pl.col("line_item_unblended_cost").sum())
    .sort("line_item_unblended_cost", descending=True)
    .collect()
)
```

## pyarrow

```python
import pyarrow.parquet as pq

table = pq.read_table(
    "<run_dir>/cur2/data",
    partitioning=None,
    filters=[("line_item_product_code", "=", "AmazonEC2")],
    columns=["line_item_resource_id", "line_item_unblended_cost"],
)
```

## Athena and other S3-based query engines

We have not tested this end to end against Athena, so treat it as a starting point:

1. Copy `cur2/data/` to S3, keeping the `BILLING_PERIOD=YYYY-MM/` prefixes.
2. Define a table over that location with `BILLING_PERIOD` as a partition column, the way you
   would for a real CUR 2.0 export. The [schema reference](../reference/schema.md) has every column
   and type, and `schemas/cur2_columns.json` is the machine-readable copy.
3. If your pipeline reads the export manifest, it's under
   `cur2/metadata/BILLING_PERIOD=YYYY-MM/`.

## Things that catch people out

- **Every column is present, but many are null.** A column being in the schema doesn't mean it
  has data, and columns marked non-nullable carry `0.0` or `""` rather than null. Blank strings are
  null and map columns are empty maps, never null. See [Limitations](../limitations.md#cost-model).
- **Net columns need a declared `discount`.** Without one, every `line_item_net_*`,
  `reservation_net_*` and `savings_plan_net_*` column is null.
- **The per-period CUR manifest lists full data-file URIs.** The part after `curgen-cur2/` in each
  `dataFiles` entry is the path under the run's `cur2/` directory; the period itself is the folder
  name, not a manifest key.
- **Everything is on-demand unless a scenario says otherwise.** Reserved Instances, Savings Plans,
  capacity reservations, Marketplace subscriptions, a negotiated discount, credits, refunds and tax only appear when a
  scenario declares them, so a default run exercises none of those code paths.
- **A charge keeps its `identity_line_item_id` across hours.** The ID identifies the charge, not
  the row, and a second identical charge in the same interval gets its own ID. Join or deduplicate
  on `(identity_line_item_id, identity_time_interval)`.
- **Usage types, operations, units and product codes are AWS's spellings.** Filter on the values
  in the [output spec](../OUTPUT_FORMAT_SPEC.md#usage-type-examples-line_item_usage_type) rather
  than on earlier CURGen spellings.
- **A discount is two rows in CUR 2.0 and one netted row in FOCUS.** CUR 2.0 keeps the gross in
  `line_item_unblended_cost` and adds a negative `EdpDiscount`/`PrivateRateDiscount` line item, so
  gross plus discount is what the account pays; FOCUS bills the reduced price in `BilledCost` and
  leaves `ListCost` alone. Match them on totals, not per row.
- **Savings Plan rows don't pair one to one.** `SavingsPlanCoveredUsage` is one row per resource,
  while `SavingsPlanNegation` is aggregated per hour, account and SKU. Compare their sums, not
  rows, and take resource IDs and tags from the covered rows.
- **An upfront reservation `Fee` spans the whole term.** Its `line_item_usage_end_date` can be a
  year or more past its billing period, so filter by period on the usage start date or
  `bill_billing_period_start_date`.
- **Dates are real dates in the simulated period**, not today's. Use `--start` to set them.
- **Use `--seed` in test fixtures** so a fixture regenerates identically.
