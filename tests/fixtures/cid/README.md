# Cloud Intelligence Dashboards fixtures

The `.sql` files under `queries/` are copied from AWS's
[cloud-intelligence-dashboards-framework](https://github.com/aws-solutions-library-samples/cloud-intelligence-dashboards-framework)
at commit `f64aeb77b61ac26c3a06975a84ab41a0baaad583`. The vendored licence is
[`LICENSE`](LICENSE), the MIT No Attribution licence (MIT-0).

## What is copied

All 14 views are kept byte-for-byte as AWS publishes them, with line endings
fixed to LF by `.gitattributes`:

- 13 files copied from `cid/builtin/core/data/queries/`:
  `cid/compute_savings_plan_eligible_spend.sql`, `cid/ec2_running_cost.sql`,
  `cid/ri_sp_mapping.sql`, `cid/s3.sql`, `cid/summary_view.sql`,
  `cudos/hourly_view.sql`, `cudos/resource_view.sql`,
  `kpi/first_kpi_instance_mapping_view.sql`, `kpi/kpi_ebs_snap_view.sql`,
  `kpi/kpi_ebs_storage_view.sql`, `kpi/kpi_instance_all_view.sql`,
  `kpi/kpi_s3_storage_view.sql` and `shared/account_map_cur2.sql`.
- `scad_cca_summary_view.sql` is the SQL extracted from the
  `scad-containers-cost-allocation` dashboard YAML in the same commit
  (`dashboards/scad-containers-cost-allocation/scad-containers-cost-allocation.yaml`).

`scenario.yaml` is CURGen's own fixture. It is not vendored from AWS.

## What is translated

Nothing in `queries/` is edited. `tests/cid_helpers.py` translates the Athena
SQL to DuckDB at test time. The rules are dialect-only:

- CUR table and tag placeholders (`${cur2_database}.${cur2_table_name}`,
  `${cur_database}.${cur_table_name}`, `${cur_tags_json}`,
  `${athena_database_name}`, `${athena_view_name}`) become the local CUR view,
  a JSON serialization of `resource_tags`, the `main` schema and `account_map`.
- `current_timestamp` and `current_date` are pinned to the end of the simulated
  window so the views never depend on the day the tests run.
- Athena functions and syntax are rewritten to DuckDB equivalents:
  `approx_distinct` to `approx_count_distinct`, `from_iso8601_timestamp` to a
  UTC ISO parsing macro, `ARBITRARY` to `any_value`, `ROW(...)` in `VALUES`
  to plain tuples, `INTERVAL '1' DAY` to `INTERVAL 1 DAY`, and the reserved
  aliases `year` and `month` are quoted.

## Limits

DuckDB is not Athena. The translation proves that AWS's own queries find
CURGen's values and that the values reconcile with the raw CUR rows. It does
not prove that a dashboard deploys, that QuickSight renders it, or that Athena
planning, types and performance match. The fixture uses one small three-day
scenario, so values AWS's queries read that the model does not produce are
listed with reasons in `ALLOWED_BLANK` in `tests/test_cid_dashboards.py`;
`kpi_ebs_snap` is the only view declared empty because CURGen generates no EBS
snapshots.

## Refreshing

1. Check out the desired commit of
   `aws-solutions-library-samples/cloud-intelligence-dashboards-framework`.
2. Copy the 13 `.sql` files listed above unchanged, preserving their names
   relative to `cid/builtin/core/data/queries/`.
3. Extract the `CREATE OR REPLACE VIEW` statement for the SCAD view from
   `dashboards/scad-containers-cost-allocation/scad-containers-cost-allocation.yaml`
   into `queries/scad_cca_summary_view.sql` without altering it.
4. Keep `LICENSE` and the commit hash in this README in step with the copy.
5. Run `uv run --no-sync pytest tests/test_cid_dashboards.py -q`. If a query
   stops building or a newly read column is blank, fix the translation or the
   fixture in `tests/cid_helpers.py` and `tests/fixtures/cid/scenario.yaml`
   rather than editing the vendored SQL.
