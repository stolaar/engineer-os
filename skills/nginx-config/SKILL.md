---
name: nginx-config
description: Manage nginx site configurations through a deterministic helper that renders validated JSON site specs into canonical server blocks, applies changes with automatic backups and nginx -t rollback, enables/disables sites, inspects existing configs, and reloads nginx safely. Use whenever creating, editing, enabling, disabling, validating, or inspecting nginx virtual host configurations.
---

## Outcome

Manage nginx virtual host configurations safely and deterministically through `scripts/nginx_config.py`. Prefer generating configs from a validated JSON spec rather than hand-editing raw nginx blocks, always validate with `nginx -t` before reloading, and let the helper roll back automatically if a syntax check fails.

## Commands

```sh
# List sites in sites-available / sites-enabled
python3 scripts/nginx_config.py list

# Inspect a single site's parsed directives and raw config
python3 scripts/nginx_config.py inspect app.example.com

# Validate a JSON site spec and render its nginx config without writing
python3 scripts/nginx_config.py render --input "$SCRATCH/site.json" --validate-only
python3 scripts/nginx_config.py render --input "$SCRATCH/site.json" --output "$SCRATCH/app.conf"

# Preview applying a site spec (unified diff, no disk writes)
python3 scripts/nginx_config.py apply --input "$SCRATCH/site.json" --enable --dry-run

# Apply a site spec, enable symlink, test with nginx -t (rolls back on failure), and reload
python3 scripts/nginx_config.py apply --input "$SCRATCH/site.json" --enable --reload

# Enable, disable, or delete an existing site
python3 scripts/nginx_config.py enable app.example.com --reload
python3 scripts/nginx_config.py disable app.example.com --reload
python3 scripts/nginx_config.py delete app.example.com --reload

# Test or reload nginx directly
python3 scripts/nginx_config.py test
python3 scripts/nginx_config.py reload
```

Global flags (place before the subcommand):
- `--sites-available <dir>`: directory for site config files (default `/etc/nginx/sites-available`).
- `--sites-enabled <dir>`: directory for enabled site symlinks (default `/etc/nginx/sites-enabled`).
- `--backup-dir <dir>`: where timestamped backups of overwritten/deleted configs are saved (default `~/.local/state/nginx-config/backups`).
- `--nginx-bin <path>`: nginx executable (default `nginx`).
- `--config <path>`: optional `-c <path>` passed to `nginx -t`.
- `--sudo`: run `nginx` test/reload commands through `sudo -n` (never prompts for a password).
- `--no-test`: skip `nginx -t` validation (useful for offline or sandboxed config generation; cannot be combined with `--reload`).

## Site Spec Format

Write the site spec as one JSON object matching the schema below. For a worked reverse-proxy example with TLS and extra locations, read [`references/example-site.json`](references/example-site.json).

Top-level keys (unknown keys are rejected):
- `name` (required string): site config filename (`[A-Za-z0-9][A-Za-z0-9._-]{0,127}`), e.g. `"app.example.com"`.
- `server_names` (required non-empty array of strings): hostnames or wildcards for `server_name`.
- `mode` (required): `"proxy"`, `"static"`, or `"redirect"`.
- `listen_http` (optional integer `1..65535` or `false`, default `80`): HTTP listen port, or `false` to disable plain HTTP.
- `ipv6` (optional boolean, default `true`): emit `[::]:<port>` listen directives alongside IPv4.
- `tls` (optional object):
  - `enabled` (boolean, default `true`)
  - `port` (integer `1..65535`, default `443`)
  - `cert` (required string when enabled): absolute path to SSL certificate (`ssl_certificate`).
  - `key` (required string when enabled): absolute path to SSL private key (`ssl_certificate_key`).
  - `http2` (boolean, default `true`)
  - `redirect_http` (boolean, default `true`): emit a dedicated HTTP `301` redirect server block to HTTPS when `listen_http` is set.
  - `hsts` (boolean, default `false`): add `Strict-Transport-Security` header.
- `upstream` (required when `mode` is `"proxy"`): `http://` or `https://` upstream URL (e.g. `"http://127.0.0.1:8080"`).
- `websocket` (optional boolean, default `false`, `proxy` mode): add WebSocket upgrade headers (`Upgrade`, `Connection`).
- `client_max_body_size` (optional string, e.g. `"20m"`, `proxy` mode).
- `proxy_read_timeout` (optional string, e.g. `"60s"`, `proxy` mode).
- `root` (required when `mode` is `"static"`): absolute path to document root.
- `index` (optional string, default `"index.html"`, `static` mode).
- `spa` (optional boolean, default `false`, `static` mode): use `try_files $uri $uri/ /index.html;` instead of `=404`.
- `target_url` (required when `mode` is `"redirect"`): `http://` or `https://` redirect destination.
- `redirect_code` (optional integer: `301`, `302`, `307`, `308`; default `301`, `redirect` mode).
- `preserve_path` (optional boolean, default `true`, `redirect` mode): append `$request_uri` to `target_url`.
- `locations` (optional array, `proxy`/`static` modes): extra `location` blocks, each with `path` (starting with `/` or `= /`) and one of `proxy_pass`, `root`, or `return` (`{ "code": 200, "body": "ok" }`), plus optional `websocket`, `try_files`, and `headers`.
- `headers` (optional object): extra response headers (`add_header <Name> "<Value>" always;`).
- `access_log` / `error_log` (optional strings): absolute log file path or `"off"`.

## Bounds

- Site names are strictly validated to prevent path traversal outside `sites-available` / `sites-enabled`.
- All spec values are validated against newlines, semicolons, braces, and control characters to prevent nginx directive injection.
- `disable` refuses to delete a regular file in `sites-enabled` (only removes symlinks).
- `apply`, `enable`, `disable`, and `delete` automatically run `nginx -t` (unless `--no-test`) and roll back file and symlink changes if validation fails.
- `reload` always runs `nginx -t` first and aborts without reloading if validation fails.
- Uses only the Python 3.11+ standard library.
