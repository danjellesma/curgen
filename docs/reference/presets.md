<!-- GENERATED FILE -- do not edit. Run `uv run python scripts/gen_docs.py`. -->

# Presets

Monthly spend and resource counts are measured from a real 30-day run, rounded in the
catalog, and checked by `tests/test_preset_catalog.py`. Resources counts everything
created during the run, including short-lived instances.

| Preset | Kind | Looks like | Monthly spend | Resources | What it is |
|---|---|---|---|---|---|
| `solo` | size | 1-2 people | $460 | 99 | A tiny paid web app run by its founders: a few small servers, one database, a little waste. |
| `startup` | size | ~10 people | $14,000 | 239 | One product with prod and staging accounts, a real database tier, a CDN and a weekly rhythm. |
| `small` | size | ~50 people | $38,000 | 672 | Three product teams in dev and prod accounts, with nightly batch and a database migration. |
| `medium` | size | ~250 people | $200,000 | 2,048 | Six teams across six accounts and three regions, with a warehouse, log search and an EU expansion. |
| `large` | size | ~1,500 people | $1,100,000 | 4,243 | Four business groups across 14 accounts and four regions, with a petabyte-scale lake. |
| `enterprise` | size | ~10,000 people | $7,100,000 | 15,832 | A global group across 29 accounts and five regions, with GPU fleets and large warehouses. |
| `serverless` | workload | ~15 people | $15,000 | 432 | No servers: API Gateway, DynamoDB, CloudFront, SQS, SNS, Lambda and S3 carry the bill. |
| `kubernetes` | workload | ~25 people | $36,000 | 265 | Everything on EKS: managed and self-managed nodes, persistent volumes, load balancers and NAT. |
| `data-platform` | workload | ~40 people | $41,000 | 366 | An analytics business where Redshift, the S3 lake and OpenSearch dominate the bill. |
| `cost-spike` | workload | ~50 people | $36,000 | 474 | A normal small company plus four labelled anomalies, so a detector has an answer key. |
| `ai-app` | workload | ~20 people | $14,000 | 45 | An AI-first product using Amazon Bedrock for foundation model inference, with daily rhythms and a model swap. |
