---
name: porkbun-dns
description: Manage domains and subdomain DNS records on Porkbun through a guarded, deterministic API v3 helper using the shared credentials file. Use when listing Porkbun domains, inspecting DNS records, or creating, upserting, editing, or deleting domain/subdomain records on Porkbun.
---

## Outcome

Inspect and manage Porkbun domains and DNS records (root domains, subdomains, and wildcards) deterministically via `scripts/porkbun_dns.py`, returning structured JSON and never exposing API credentials.

## Connection

Pass `--target <env>.<section>` on every call to select the Porkbun credentials section from the shared credentials file (for example `--target personal.porkbun` for `[personal.porkbun]`).

The helper reads `api_key` and `secret_api_key` (and optional comma-separated `allowed_domains`) from the shared credentials file. Never look for, open, print, or source that file, and never pass API keys as arguments or environment variables. If the helper reports that the file, section, or key is missing, tell the user the exact message and wait for them to fix it.

## Run

```sh
# Verify API credentials and retrieve your current public IP
python3 scripts/porkbun_dns.py --target personal.porkbun ping

# List all domains on the account
python3 scripts/porkbun_dns.py --target personal.porkbun domains

# List DNS records for a domain (optionally filtered by subdomain and/or type)
python3 scripts/porkbun_dns.py --target personal.porkbun list --domain example.com
python3 scripts/porkbun_dns.py --target personal.porkbun list --domain example.com --subdomain app --type A

# Create a new subdomain record (preview first with --dry-run)
python3 scripts/porkbun_dns.py --target personal.porkbun create \
  --domain example.com --subdomain app --type A --content 203.0.113.10 --ttl 600 --dry-run

python3 scripts/porkbun_dns.py --target personal.porkbun create \
  --domain example.com --subdomain app --type A --content 203.0.113.10 --ttl 600

# Idempotently create or update a single subdomain record (upsert)
python3 scripts/porkbun_dns.py --target personal.porkbun upsert \
  --domain example.com --subdomain api --type CNAME --content target.example.net --ttl 600

# Edit an existing record by ID or by subdomain + type
python3 scripts/porkbun_dns.py --target personal.porkbun edit \
  --domain example.com --id 123456789 --subdomain app --type A --content 203.0.113.20 --ttl 600

python3 scripts/porkbun_dns.py --target personal.porkbun edit \
  --domain example.com --by-name-type --subdomain app --type A --content 203.0.113.20 --ttl 600

# Delete a record by ID or by subdomain + type
python3 scripts/porkbun_dns.py --target personal.porkbun delete \
  --domain example.com --id 123456789

python3 scripts/porkbun_dns.py --target personal.porkbun delete \
  --domain example.com --by-name-type --subdomain app --type A
```

- `--target`: required `<env>.<section>` key in `credentials.toml` (for example `personal.porkbun`).
- `--timeout`: HTTP timeout in seconds per request (default `30`, max `120`).
- `--subdomain`: subdomain label relative to `--domain` (for example `app`, `a.b`, `*`, or omit / pass `@` for the root apex). Passing the full FQDN ending in `.<domain>` is automatically stripped to the relative subdomain.
- `--type`: one of `A`, `AAAA`, `CNAME`, `ALIAS`, `TXT`, `MX`, `NS`, `SRV`, `TLSA`, `CAA`, `HTTPS`, `SVCB`.
- `--ttl`: TTL in seconds (`600` to `86400`, default `600`; Porkbun's minimum is `600`).
- `--prio`: optional priority (`0` to `65535`, used for `MX` / `SRV` records).
- `--dry-run`: validate inputs and print the planned operation without writing to Porkbun (`upsert --dry-run` still performs a read-only `retrieve` to determine whether the record would be created, edited, or left unchanged).

## Bounds

- Only communicates with `https://api.porkbun.com/api/json/v3`.
- Validates domain names, subdomain labels, record types, IPv4 (`A`) and IPv6 (`AAAA`) addresses, TTL (`600`–`86400`), and record IDs before sending any request.
- If `allowed_domains` is configured in the credentials section, refuses operations on any domain outside that allowlist.
- `upsert` refuses to overwrite when multiple records match the same `(subdomain, type)` so multi-value records (e.g. round-robin `A`, multiple `MX`/`TXT`) are never silently clobbered.
- Never prints `api_key` or `secret_api_key` in stdout, stderr, dry-run output, or error messages.
- Uses only the Python 3.11+ standard library.
