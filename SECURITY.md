# Security Policy

## Reporting a vulnerability

Please report security issues privately rather than opening a public issue. Use GitHub's
[private vulnerability reporting](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability)
on this repository, which is the fastest route to a fix.

Include what an attacker could do, and a scenario YAML or seed that reproduces it if you have
one. You should get an acknowledgement within a week.

## Threat model

CURGen is an offline data generator. It reads a YAML file you supply, simulates against
committed pricing data, and writes Parquet, JSONL and JSON locally.

**It does not** make network calls at runtime, authenticate to anything, read credentials, or
run AWS APIs. It has no server component and no web interface. Its dependencies are six
mainstream PyPI packages (`simpy`, `pydantic`, `pyyaml`, `pyarrow`, `polars`, `duckdb`).

The realistic risks are therefore:

- **Untrusted scenario YAML.** Scenarios are data, but they are parsed and drive resource
  creation, pricing lookups and file writes. Treat a scenario from an untrusted source the way
  you would treat any untrusted input file.
- **Resource exhaustion.** A scenario can request 100K resources over a year, which is
  deliberately expensive. `scenarios/scale/` and `make test-fast` exist so you need not
  discover that by accident.
- **Generated output is not trustworthy as billing data.** CURGen fabricates prices from a
  dated snapshot and models no commitments, discounts or tax. Its output must never be used for
  real financial decisions — that is true of the design, not a vulnerability.

## One out-of-band script needs credentials

`scripts/update_pricing.py` is the only thing in the repository that touches AWS, via boto3, to
refresh `pricing/aws_pricing.json`. It is never invoked by tests or by `curgen run`, it uses the
standard boto3 credential chain rather than any hardcoded credential, and it requires network
access. It should only ever be run by a maintainer against their own account.