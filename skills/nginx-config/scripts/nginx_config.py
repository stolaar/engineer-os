#!/usr/bin/env python3
"""Deterministically render, validate, apply, enable, disable, and test nginx site configs."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


SITE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
HOSTNAME_RE = re.compile(
    r"^(?:\*\.)?(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
SIZE_RE = re.compile(r"^[0-9]+[kKmMgG]?$")
TIMEOUT_RE = re.compile(r"^[0-9]+(?:ms|s|m|h)?$")
LOCATION_PATH_RE = re.compile(r"^(?:=\s+)?/[A-Za-z0-9._~:/@!$&'()*+,;=-]*$")
FORBIDDEN_CHARS = set(";\r\n{}")

VALID_MODES = frozenset({"proxy", "static", "redirect"})
VALID_REDIRECT_CODES = frozenset({301, 302, 307, 308})
TOP_LEVEL_KEYS = frozenset({
    "name",
    "server_names",
    "mode",
    "listen_http",
    "ipv6",
    "tls",
    "upstream",
    "websocket",
    "client_max_body_size",
    "proxy_read_timeout",
    "root",
    "index",
    "spa",
    "target_url",
    "redirect_code",
    "preserve_path",
    "locations",
    "headers",
    "access_log",
    "error_log",
})
TLS_KEYS = frozenset({"enabled", "port", "cert", "key", "http2", "redirect_http", "hsts"})
LOCATION_KEYS = frozenset({"path", "proxy_pass", "root", "return", "websocket", "try_files", "headers"})

DEFAULT_SITES_AVAILABLE = Path("/etc/nginx/sites-available")
DEFAULT_SITES_ENABLED = Path("/etc/nginx/sites-enabled")
DEFAULT_BACKUP_DIR = Path.home() / ".local" / "state" / "nginx-config" / "backups"
DEFAULT_NGINX_BIN = "nginx"
SUBPROCESS_TIMEOUT = 30


class ConfigError(ValueError):
    """Raised when a site spec or nginx operation argument is invalid."""


class NginxCommandError(RuntimeError):
    """Raised when an nginx validation or reload command fails."""


def validate_site_name(name: str) -> str:
    if not isinstance(name, str) or not SITE_NAME_RE.fullmatch(name) or ".." in name:
        raise ConfigError(
            "site name must match [A-Za-z0-9][A-Za-z0-9._-]{0,127} and must not contain '..'"
        )
    return name


def _check_safe_token(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field} must be a non-empty string")
    if any(ch in FORBIDDEN_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ConfigError(f"{field} contains forbidden characters (newlines, semicolons, braces, or control chars)")
    return value.strip()


def _validate_port(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (1 <= value <= 65535):
        raise ConfigError(f"{field} must be an integer between 1 and 65535")
    return value


def _validate_abs_path(value: Any, field: str) -> str:
    text = _check_safe_token(value, field)
    if not text.startswith("/") or ".." in Path(text).parts:
        raise ConfigError(f"{field} must be an absolute path without '..'")
    if any(ch.isspace() for ch in text):
        raise ConfigError(f"{field} must not contain whitespace")
    return text


def _validate_http_url(value: Any, field: str) -> str:
    text = _check_safe_token(value, field)
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ConfigError(f"{field} must be an http:// or https:// URL")
    if any(ch.isspace() for ch in text):
        raise ConfigError(f"{field} must not contain whitespace")
    return text


def _validate_headers(raw: Any, field: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{field} must be an object mapping header names to values")
    cleaned: dict[str, str] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not HEADER_NAME_RE.fullmatch(key):
            raise ConfigError(f"{field}: invalid header name {key!r}")
        text = _check_safe_token(val, f"{field}.{key}")
        if '"' in text:
            raise ConfigError(f"{field}.{key} must not contain double quotes")
        cleaned[key] = text
    return cleaned


def _validate_log_path(raw: Any, field: str) -> str | None:
    if raw is None:
        return None
    text = _check_safe_token(raw, field)
    if text == "off":
        return "off"
    return _validate_abs_path(text, field)


def _validate_locations(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ConfigError("locations must be an array")
    validated: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for idx, item in enumerate(raw):
        prefix = f"locations[{idx}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{prefix} must be an object")
        unknown = sorted(set(item) - LOCATION_KEYS)
        if unknown:
            raise ConfigError(f"{prefix} has unknown keys: {', '.join(unknown)}")
        path = _check_safe_token(item.get("path", ""), f"{prefix}.path")
        if not LOCATION_PATH_RE.fullmatch(path):
            raise ConfigError(f"{prefix}.path must start with '/' or '= /' and contain only URL path characters")
        if path in seen_paths:
            raise ConfigError(f"{prefix}.path duplicates {path!r}")
        seen_paths.add(path)

        actions = [k for k in ("proxy_pass", "root", "return") if k in item and item[k] is not None]
        if len(actions) != 1:
            raise ConfigError(f"{prefix} must specify exactly one of proxy_pass, root, or return")

        loc: dict[str, Any] = {
            "path": path,
            "headers": _validate_headers(item.get("headers"), f"{prefix}.headers"),
        }
        if "proxy_pass" in actions:
            loc["proxy_pass"] = _validate_http_url(item["proxy_pass"], f"{prefix}.proxy_pass")
            ws = item.get("websocket", False)
            if not isinstance(ws, bool):
                raise ConfigError(f"{prefix}.websocket must be a boolean")
            loc["websocket"] = ws
        elif "root" in actions:
            loc["root"] = _validate_abs_path(item["root"], f"{prefix}.root")
            if "try_files" in item and item["try_files"] is not None:
                loc["try_files"] = _check_safe_token(item["try_files"], f"{prefix}.try_files")
        else:
            ret = item["return"]
            if not isinstance(ret, dict):
                raise ConfigError(f"{prefix}.return must be an object with 'code' and optional 'body'")
            code = ret.get("code")
            if isinstance(code, bool) or not isinstance(code, int) or not (100 <= code <= 599):
                raise ConfigError(f"{prefix}.return.code must be an HTTP status code (100-599)")
            body = ret.get("body", "")
            if body:
                body = _check_safe_token(body, f"{prefix}.return.body")
                if '"' in body:
                    raise ConfigError(f"{prefix}.return.body must not contain double quotes")
            loc["return"] = {"code": code, "body": body}
        validated.append(loc)
    return validated


def validate_spec(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError("site spec must be a JSON object")
    unknown = sorted(set(raw) - TOP_LEVEL_KEYS)
    if unknown:
        raise ConfigError(f"unknown top-level keys: {', '.join(unknown)}")

    name = validate_site_name(raw.get("name", ""))

    raw_names = raw.get("server_names")
    if not isinstance(raw_names, list) or not raw_names:
        raise ConfigError("server_names must be a non-empty array of hostnames")
    server_names: list[str] = []
    for idx, host in enumerate(raw_names):
        text = _check_safe_token(host, f"server_names[{idx}]")
        if text != "_" and not HOSTNAME_RE.fullmatch(text):
            raise ConfigError(f"server_names[{idx}] is not a valid hostname: {text!r}")
        if text not in server_names:
            server_names.append(text)

    mode = raw.get("mode")
    if mode not in VALID_MODES:
        raise ConfigError(f"mode must be one of: {', '.join(sorted(VALID_MODES))}")

    listen_http_raw = raw.get("listen_http", 80)
    if listen_http_raw is False:
        listen_http: int | None = None
    else:
        listen_http = _validate_port(listen_http_raw, "listen_http")

    ipv6 = raw.get("ipv6", True)
    if not isinstance(ipv6, bool):
        raise ConfigError("ipv6 must be a boolean")

    tls_raw = raw.get("tls")
    tls: dict[str, Any] | None = None
    if tls_raw is not None:
        if not isinstance(tls_raw, dict):
            raise ConfigError("tls must be an object")
        unknown_tls = sorted(set(tls_raw) - TLS_KEYS)
        if unknown_tls:
            raise ConfigError(f"tls has unknown keys: {', '.join(unknown_tls)}")
        enabled = tls_raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError("tls.enabled must be a boolean")
        if enabled:
            port = _validate_port(tls_raw.get("port", 443), "tls.port")
            cert = _validate_abs_path(tls_raw.get("cert", ""), "tls.cert")
            key = _validate_abs_path(tls_raw.get("key", ""), "tls.key")
            http2 = tls_raw.get("http2", True)
            redirect_http = tls_raw.get("redirect_http", True)
            hsts = tls_raw.get("hsts", False)
            for flag_name, flag_val in (("http2", http2), ("redirect_http", redirect_http), ("hsts", hsts)):
                if not isinstance(flag_val, bool):
                    raise ConfigError(f"tls.{flag_name} must be a boolean")
            tls = {
                "enabled": True,
                "port": port,
                "cert": cert,
                "key": key,
                "http2": http2,
                "redirect_http": redirect_http,
                "hsts": hsts,
            }

    if listen_http is None and tls is None:
        raise ConfigError("at least one of listen_http or tls.enabled must be active")

    spec: dict[str, Any] = {
        "name": name,
        "server_names": server_names,
        "mode": mode,
        "listen_http": listen_http,
        "ipv6": ipv6,
        "tls": tls,
        "headers": _validate_headers(raw.get("headers"), "headers"),
        "access_log": _validate_log_path(raw.get("access_log"), "access_log"),
        "error_log": _validate_log_path(raw.get("error_log"), "error_log"),
        "locations": _validate_locations(raw.get("locations")),
    }

    if mode == "proxy":
        spec["upstream"] = _validate_http_url(raw.get("upstream", ""), "upstream")
        ws = raw.get("websocket", False)
        if not isinstance(ws, bool):
            raise ConfigError("websocket must be a boolean")
        spec["websocket"] = ws
        if "client_max_body_size" in raw and raw["client_max_body_size"] is not None:
            size = _check_safe_token(raw["client_max_body_size"], "client_max_body_size")
            if not SIZE_RE.fullmatch(size):
                raise ConfigError("client_max_body_size must match e.g. '10m', '512k', '1g'")
            spec["client_max_body_size"] = size
        if "proxy_read_timeout" in raw and raw["proxy_read_timeout"] is not None:
            timeout = _check_safe_token(raw["proxy_read_timeout"], "proxy_read_timeout")
            if not TIMEOUT_RE.fullmatch(timeout):
                raise ConfigError("proxy_read_timeout must match e.g. '60s', '5m'")
            spec["proxy_read_timeout"] = timeout
    elif mode == "static":
        spec["root"] = _validate_abs_path(raw.get("root", ""), "root")
        index = _check_safe_token(raw.get("index", "index.html"), "index")
        if any(ch in "/\\" for ch in index):
            raise ConfigError("index must be a filename, not a path")
        spec["index"] = index
        spa = raw.get("spa", False)
        if not isinstance(spa, bool):
            raise ConfigError("spa must be a boolean")
        spec["spa"] = spa
    elif mode == "redirect":
        if spec["locations"]:
            raise ConfigError("locations cannot be used with mode 'redirect'")
        spec["target_url"] = _validate_http_url(raw.get("target_url", ""), "target_url")
        code = raw.get("redirect_code", 301)
        if isinstance(code, bool) or code not in VALID_REDIRECT_CODES:
            raise ConfigError("redirect_code must be one of 301, 302, 307, 308")
        spec["redirect_code"] = code
        preserve = raw.get("preserve_path", True)
        if not isinstance(preserve, bool):
            raise ConfigError("preserve_path must be a boolean")
        spec["preserve_path"] = preserve

    return spec


def _render_headers(headers: dict[str, str], indent: str) -> list[str]:
    return [f'{indent}add_header {k} "{v}" always;' for k, v in headers.items()]


def _render_location(loc: dict[str, Any]) -> list[str]:
    lines = [f"    location {loc['path']} {{"]
    if "proxy_pass" in loc:
        lines.extend([
            f"        proxy_pass {loc['proxy_pass']};",
            "        proxy_http_version 1.1;",
            "        proxy_set_header Host $host;",
            "        proxy_set_header X-Real-IP $remote_addr;",
            "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
            "        proxy_set_header X-Forwarded-Proto $scheme;",
        ])
        if loc.get("websocket"):
            lines.extend([
                "        proxy_set_header Upgrade $http_upgrade;",
                '        proxy_set_header Connection "upgrade";',
            ])
    elif "root" in loc:
        lines.append(f"        root {loc['root']};")
        if loc.get("try_files"):
            lines.append(f"        try_files {loc['try_files']};")
    elif "return" in loc:
        code = loc["return"]["code"]
        body = loc["return"]["body"]
        if body:
            lines.append(f'        return {code} "{body}";')
        else:
            lines.append(f"        return {code};")
    lines.extend(_render_headers(loc["headers"], "        "))
    lines.append("    }")
    return lines


def render_config(spec: dict[str, Any]) -> str:
    """Render a validated site spec into canonical nginx configuration text."""
    lines: list[str] = [
        f"# Managed by nginx-config ({spec['name']})",
        "",
    ]
    names = " ".join(spec["server_names"])
    tls = spec["tls"]
    listen_http = spec["listen_http"]
    ipv6 = spec["ipv6"]

    if tls and listen_http is not None and tls["redirect_http"]:
        lines.append("server {")
        lines.append(f"    listen {listen_http};")
        if ipv6:
            lines.append(f"    listen [::]:{listen_http};")
        lines.append(f"    server_name {names};")
        lines.append("    return 301 https://$host$request_uri;")
        lines.append("}")
        lines.append("")

    lines.append("server {")
    if tls:
        lines.append(f"    listen {tls['port']} ssl;")
        if ipv6:
            lines.append(f"    listen [::]:{tls['port']} ssl;")
        if tls["http2"]:
            lines.append("    http2 on;")
    if listen_http is not None and (not tls or not tls["redirect_http"]):
        lines.append(f"    listen {listen_http};")
        if ipv6:
            lines.append(f"    listen [::]:{listen_http};")

    lines.append(f"    server_name {names};")

    if tls:
        lines.append(f"    ssl_certificate {tls['cert']};")
        lines.append(f"    ssl_certificate_key {tls['key']};")
        lines.append("    ssl_protocols TLSv1.2 TLSv1.3;")
        if tls["hsts"]:
            lines.append('    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;')

    if spec["access_log"]:
        lines.append(f"    access_log {spec['access_log']};")
    if spec["error_log"]:
        lines.append(f"    error_log {spec['error_log']};")

    lines.extend(_render_headers(spec["headers"], "    "))

    if spec["mode"] == "proxy":
        if spec.get("client_max_body_size"):
            lines.append(f"    client_max_body_size {spec['client_max_body_size']};")
        lines.append("")
        lines.append("    location / {")
        lines.append(f"        proxy_pass {spec['upstream']};")
        lines.append("        proxy_http_version 1.1;")
        lines.append("        proxy_set_header Host $host;")
        lines.append("        proxy_set_header X-Real-IP $remote_addr;")
        lines.append("        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;")
        lines.append("        proxy_set_header X-Forwarded-Proto $scheme;")
        if spec.get("websocket"):
            lines.append("        proxy_set_header Upgrade $http_upgrade;")
            lines.append('        proxy_set_header Connection "upgrade";')
        if spec.get("proxy_read_timeout"):
            lines.append(f"        proxy_read_timeout {spec['proxy_read_timeout']};")
        lines.append("    }")
    elif spec["mode"] == "static":
        lines.append(f"    root {spec['root']};")
        lines.append(f"    index {spec['index']};")
        lines.append("")
        lines.append("    location / {")
        if spec["spa"]:
            lines.append(f"        try_files $uri $uri/ /{spec['index']};")
        else:
            lines.append("        try_files $uri $uri/ =404;")
        lines.append("    }")
    elif spec["mode"] == "redirect":
        target = spec["target_url"].rstrip("/") if spec["preserve_path"] else spec["target_url"]
        suffix = "$request_uri" if spec["preserve_path"] else ""
        lines.append(f"    return {spec['redirect_code']} {target}{suffix};")

    for loc in spec["locations"]:
        lines.append("")
        lines.extend(_render_location(loc))

    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def parse_nginx_summary(content: str) -> dict[str, list[str]]:
    """Extract key directives from an nginx config file for inspection."""
    server_names: list[str] = []
    listens: list[str] = []
    proxy_passes: list[str] = []
    roots: list[str] = []
    ssl_certs: list[str] = []

    for raw_line in content.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if match := re.match(r"^server_name\s+([^;]+);", line):
            for name in match.group(1).split():
                if name not in server_names:
                    server_names.append(name)
        elif match := re.match(r"^listen\s+([^;]+);", line):
            val = " ".join(match.group(1).split())
            if val not in listens:
                listens.append(val)
        elif match := re.match(r"^proxy_pass\s+([^;]+);", line):
            val = match.group(1).strip()
            if val not in proxy_passes:
                proxy_passes.append(val)
        elif match := re.match(r"^root\s+([^;]+);", line):
            val = match.group(1).strip()
            if val not in roots:
                roots.append(val)
        elif match := re.match(r"^ssl_certificate\s+([^;]+);", line):
            val = match.group(1).strip()
            if val not in ssl_certs:
                ssl_certs.append(val)

    return {
        "server_names": server_names,
        "listen": listens,
        "proxy_pass": proxy_passes,
        "root": roots,
        "ssl_certificate": ssl_certs,
    }


def _run_nginx(
    nginx_args: list[str],
    *,
    nginx_bin: str = DEFAULT_NGINX_BIN,
    config_path: Path | None = None,
    use_sudo: bool = False,
) -> dict[str, Any]:
    cmd: list[str] = []
    if use_sudo:
        cmd.extend(["sudo", "-n"])
    cmd.append(nginx_bin)
    if config_path is not None:
        cmd.extend(["-c", str(config_path)])
    cmd.extend(nginx_args)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT,
            check=False,
        )
    except FileNotFoundError:
        raise NginxCommandError(f"nginx binary not found: {nginx_bin}") from None
    except subprocess.TimeoutExpired:
        raise NginxCommandError(f"command timed out after {SUBPROCESS_TIMEOUT}s: {' '.join(cmd)}") from None
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "command": cmd,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def test_nginx(
    *,
    nginx_bin: str = DEFAULT_NGINX_BIN,
    config_path: Path | None = None,
    use_sudo: bool = False,
) -> dict[str, Any]:
    return _run_nginx(["-t"], nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)


def reload_nginx(
    *,
    nginx_bin: str = DEFAULT_NGINX_BIN,
    config_path: Path | None = None,
    use_sudo: bool = False,
) -> dict[str, Any]:
    test_result = test_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
    if not test_result["ok"]:
        raise NginxCommandError(f"nginx -t failed; refusing to reload: {test_result['stderr'] or test_result['stdout']}")
    reload_result = _run_nginx(["-s", "reload"], nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
    if not reload_result["ok"]:
        raise NginxCommandError(f"nginx reload failed: {reload_result['stderr'] or reload_result['stdout']}")
    return {"tested": True, "reloaded": True, "test": test_result, "reload": reload_result}


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _backup_file(source: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest = backup_dir / f"{source.name}.{stamp}.bak"
    counter = 1
    while dest.exists():
        dest = backup_dir / f"{source.name}.{stamp}.{counter}.bak"
        counter += 1
    dest.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    return dest


def _unified_diff(old: str, new: str, name: str) -> str:
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
    )


def list_sites(sites_available: Path, sites_enabled: Path) -> dict[str, Any]:
    available_names = (
        sorted(p.name for p in sites_available.iterdir() if p.is_file() or p.is_symlink())
        if sites_available.is_dir()
        else []
    )
    enabled_entries = (
        {p.name: p for p in sites_enabled.iterdir() if p.is_file() or p.is_symlink()}
        if sites_enabled.is_dir()
        else {}
    )
    all_names = sorted(set(available_names) | set(enabled_entries))
    sites: list[dict[str, Any]] = []
    for name in all_names:
        avail_path = sites_available / name
        en_path = enabled_entries.get(name)
        exists_available = avail_path.is_file()
        enabled = en_path is not None
        symlink_target = str(en_path.readlink()) if en_path is not None and en_path.is_symlink() else None
        read_path = avail_path if exists_available else en_path
        summary: dict[str, list[str]] = {}
        if read_path is not None and read_path.is_file():
            summary = parse_nginx_summary(read_path.read_text(encoding="utf-8", errors="replace"))
        sites.append({
            "name": name,
            "available": exists_available,
            "enabled": enabled,
            "symlink_target": symlink_target,
            "server_names": summary.get("server_names", []),
            "listen": summary.get("listen", []),
        })
    return {
        "sites_available": str(sites_available),
        "sites_enabled": str(sites_enabled),
        "count": len(sites),
        "sites": sites,
    }


def inspect_site(name: str, sites_available: Path, sites_enabled: Path) -> dict[str, Any]:
    validate_site_name(name)
    avail_path = sites_available / name
    en_path = sites_enabled / name
    if not avail_path.is_file():
        raise ConfigError(f"site not found in {sites_available}: {name}")
    content = avail_path.read_text(encoding="utf-8")
    return {
        "name": name,
        "path": str(avail_path),
        "enabled": en_path.exists() or en_path.is_symlink(),
        "symlink_target": str(en_path.readlink()) if en_path.is_symlink() else None,
        "summary": parse_nginx_summary(content),
        "content": content,
    }


def apply_site(
    spec: dict[str, Any],
    *,
    sites_available: Path,
    sites_enabled: Path,
    backup_dir: Path,
    enable: bool = False,
    reload_after: bool = False,
    dry_run: bool = False,
    run_test: bool = True,
    nginx_bin: str = DEFAULT_NGINX_BIN,
    config_path: Path | None = None,
    use_sudo: bool = False,
) -> dict[str, Any]:
    if reload_after and not run_test:
        raise ConfigError("--reload cannot be combined with --no-test")
    rendered = render_config(spec)
    name = spec["name"]
    avail_path = sites_available / name
    en_path = sites_enabled / name

    had_previous = avail_path.is_file()
    previous_content = avail_path.read_text(encoding="utf-8") if had_previous else ""
    diff = _unified_diff(previous_content, rendered, name)
    created_symlink = enable and not (en_path.exists() or en_path.is_symlink())

    if dry_run:
        return {
            "name": name,
            "path": str(avail_path),
            "dry_run": True,
            "changed": rendered != previous_content or created_symlink,
            "would_enable": enable,
            "would_reload": reload_after,
            "diff": diff,
            "content": rendered,
        }

    backup_path = _backup_file(avail_path, backup_dir) if had_previous else None
    try:
        _atomic_write(avail_path, rendered)
        if enable and not (en_path.exists() or en_path.is_symlink()):
            sites_enabled.mkdir(parents=True, exist_ok=True)
            en_path.symlink_to(avail_path.resolve())

        test_result = None
        if run_test:
            test_result = test_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
            if not test_result["ok"]:
                raise NginxCommandError(
                    f"nginx -t failed; rolled back changes: {test_result['stderr'] or test_result['stdout']}"
                )
    except BaseException:
        if created_symlink and en_path.is_symlink():
            en_path.unlink()
        if had_previous:
            _atomic_write(avail_path, previous_content)
        elif avail_path.exists():
            avail_path.unlink()
        raise

    reloaded = False
    if reload_after:
        reload_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
        reloaded = True

    return {
        "name": name,
        "path": str(avail_path),
        "enabled": en_path.exists() or en_path.is_symlink(),
        "backup": str(backup_path) if backup_path else None,
        "changed": rendered != previous_content or created_symlink,
        "tested": run_test,
        "reloaded": reloaded,
        "dry_run": False,
    }


def enable_site(
    name: str,
    *,
    sites_available: Path,
    sites_enabled: Path,
    reload_after: bool = False,
    dry_run: bool = False,
    run_test: bool = True,
    nginx_bin: str = DEFAULT_NGINX_BIN,
    config_path: Path | None = None,
    use_sudo: bool = False,
) -> dict[str, Any]:
    validate_site_name(name)
    if reload_after and not run_test:
        raise ConfigError("--reload cannot be combined with --no-test")
    avail_path = sites_available / name
    en_path = sites_enabled / name
    if not avail_path.is_file():
        raise ConfigError(f"site not found in {sites_available}: {name}")

    already_enabled = en_path.exists() or en_path.is_symlink()
    if dry_run:
        return {
            "name": name,
            "enabled": True,
            "already_enabled": already_enabled,
            "dry_run": True,
            "would_reload": reload_after,
        }

    if not already_enabled:
        sites_enabled.mkdir(parents=True, exist_ok=True)
        en_path.symlink_to(avail_path.resolve())
        try:
            if run_test:
                test_result = test_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
                if not test_result["ok"]:
                    raise NginxCommandError(
                        f"nginx -t failed; rolled back enable: {test_result['stderr'] or test_result['stdout']}"
                    )
        except BaseException:
            if en_path.is_symlink():
                en_path.unlink()
            raise

    reloaded = False
    if reload_after:
        reload_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
        reloaded = True

    return {
        "name": name,
        "enabled": True,
        "already_enabled": already_enabled,
        "tested": run_test and not already_enabled,
        "reloaded": reloaded,
        "dry_run": False,
    }


def disable_site(
    name: str,
    *,
    sites_enabled: Path,
    reload_after: bool = False,
    dry_run: bool = False,
    run_test: bool = True,
    nginx_bin: str = DEFAULT_NGINX_BIN,
    config_path: Path | None = None,
    use_sudo: bool = False,
) -> dict[str, Any]:
    validate_site_name(name)
    if reload_after and not run_test:
        raise ConfigError("--reload cannot be combined with --no-test")
    en_path = sites_enabled / name
    if not en_path.exists() and not en_path.is_symlink():
        return {
            "name": name,
            "enabled": False,
            "already_disabled": True,
            "tested": False,
            "reloaded": False,
            "dry_run": dry_run,
        }
    if not en_path.is_symlink():
        raise ConfigError(
            f"{en_path} is a regular file, not a symlink; refusing to remove it with disable"
        )

    target = en_path.readlink()
    if dry_run:
        return {
            "name": name,
            "enabled": False,
            "already_disabled": False,
            "dry_run": True,
            "would_reload": reload_after,
        }

    en_path.unlink()
    try:
        if run_test:
            test_result = test_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
            if not test_result["ok"]:
                raise NginxCommandError(
                    f"nginx -t failed; rolled back disable: {test_result['stderr'] or test_result['stdout']}"
                )
    except BaseException:
        en_path.symlink_to(target)
        raise

    reloaded = False
    if reload_after:
        reload_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
        reloaded = True

    return {
        "name": name,
        "enabled": False,
        "already_disabled": False,
        "tested": run_test,
        "reloaded": reloaded,
        "dry_run": False,
    }


def delete_site(
    name: str,
    *,
    sites_available: Path,
    sites_enabled: Path,
    backup_dir: Path,
    reload_after: bool = False,
    dry_run: bool = False,
    run_test: bool = True,
    nginx_bin: str = DEFAULT_NGINX_BIN,
    config_path: Path | None = None,
    use_sudo: bool = False,
) -> dict[str, Any]:
    validate_site_name(name)
    if reload_after and not run_test:
        raise ConfigError("--reload cannot be combined with --no-test")
    avail_path = sites_available / name
    en_path = sites_enabled / name
    if not avail_path.is_file():
        raise ConfigError(f"site not found in {sites_available}: {name}")
    if en_path.exists() and not en_path.is_symlink():
        raise ConfigError(
            f"{en_path} is a regular file, not a symlink; refusing to remove it"
        )

    was_enabled = en_path.is_symlink()
    if dry_run:
        return {
            "name": name,
            "deleted": True,
            "was_enabled": was_enabled,
            "dry_run": True,
            "would_reload": reload_after,
        }

    previous_content = avail_path.read_text(encoding="utf-8")
    symlink_target = en_path.readlink() if was_enabled else None
    backup_path = _backup_file(avail_path, backup_dir)

    if was_enabled:
        en_path.unlink()
    avail_path.unlink()
    try:
        if run_test:
            test_result = test_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
            if not test_result["ok"]:
                raise NginxCommandError(
                    f"nginx -t failed; rolled back delete: {test_result['stderr'] or test_result['stdout']}"
                )
    except BaseException:
        _atomic_write(avail_path, previous_content)
        if symlink_target is not None:
            en_path.symlink_to(symlink_target)
        raise

    reloaded = False
    if reload_after:
        reload_nginx(nginx_bin=nginx_bin, config_path=config_path, use_sudo=use_sudo)
        reloaded = True

    return {
        "name": name,
        "deleted": True,
        "was_enabled": was_enabled,
        "backup": str(backup_path),
        "tested": run_test,
        "reloaded": reloaded,
        "dry_run": False,
    }


def _load_json_input(path_arg: str) -> Any:
    text = sys.stdin.read() if path_arg == "-" else Path(path_arg).read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ConfigError(f"invalid JSON spec: {error.msg} (line {error.lineno}, col {error.colno})") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sites-available", type=Path, default=DEFAULT_SITES_AVAILABLE)
    parser.add_argument("--sites-enabled", type=Path, default=DEFAULT_SITES_ENABLED)
    parser.add_argument("--backup-dir", type=Path, default=DEFAULT_BACKUP_DIR)
    parser.add_argument("--nginx-bin", default=DEFAULT_NGINX_BIN)
    parser.add_argument("--config", type=Path, default=None, help="Optional nginx.conf path passed as -c")
    parser.add_argument("--sudo", action="store_true", help="Run nginx -t / reload via sudo -n")
    parser.add_argument("--no-test", action="store_true", help="Skip nginx -t validation")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List available and enabled sites")

    p_inspect = sub.add_parser("inspect", help="Inspect a site config")
    p_inspect.add_argument("name", help="Site config filename")

    p_render = sub.add_parser("render", help="Validate and render a JSON site spec")
    p_render.add_argument("--input", required=True, help="JSON spec file path or '-' for stdin")
    p_render.add_argument("--output", type=Path, default=None, help="Optional file path to write rendered config")
    p_render.add_argument("--validate-only", action="store_true", help="Validate spec without writing output")

    p_apply = sub.add_parser("apply", help="Render and write a site config to sites-available")
    p_apply.add_argument("--input", required=True, help="JSON spec file path or '-' for stdin")
    p_apply.add_argument("--enable", action="store_true", help="Create symlink in sites-enabled")
    p_apply.add_argument("--reload", action="store_true", help="Reload nginx after validation")
    p_apply.add_argument("--dry-run", action="store_true", help="Preview diff without modifying disk")

    p_enable = sub.add_parser("enable", help="Enable a site via symlink in sites-enabled")
    p_enable.add_argument("name", help="Site config filename")
    p_enable.add_argument("--reload", action="store_true", help="Reload nginx after validation")
    p_enable.add_argument("--dry-run", action="store_true", help="Preview without modifying disk")

    p_disable = sub.add_parser("disable", help="Disable a site by removing its symlink")
    p_disable.add_argument("name", help="Site config filename")
    p_disable.add_argument("--reload", action="store_true", help="Reload nginx after validation")
    p_disable.add_argument("--dry-run", action="store_true", help="Preview without modifying disk")

    p_delete = sub.add_parser("delete", help="Backup, disable, and delete a site config")
    p_delete.add_argument("name", help="Site config filename")
    p_delete.add_argument("--reload", action="store_true", help="Reload nginx after validation")
    p_delete.add_argument("--dry-run", action="store_true", help="Preview without modifying disk")

    sub.add_parser("test", help="Run nginx -t configuration test")
    sub.add_parser("reload", help="Validate with nginx -t and reload nginx")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run_test = not args.no_test

    try:
        if args.command == "list":
            result = list_sites(args.sites_available, args.sites_enabled)
        elif args.command == "inspect":
            result = inspect_site(args.name, args.sites_available, args.sites_enabled)
        elif args.command == "render":
            spec = validate_spec(_load_json_input(args.input))
            rendered = render_config(spec)
            if args.output is not None and not args.validate_only:
                _atomic_write(args.output, rendered)
            result = {
                "name": spec["name"],
                "mode": spec["mode"],
                "server_names": spec["server_names"],
                "valid": True,
                "output": str(args.output) if args.output and not args.validate_only else None,
                "lines": len(rendered.splitlines()),
                "content": None if (args.output and not args.validate_only) or args.validate_only else rendered,
            }
        elif args.command == "apply":
            spec = validate_spec(_load_json_input(args.input))
            result = apply_site(
                spec,
                sites_available=args.sites_available,
                sites_enabled=args.sites_enabled,
                backup_dir=args.backup_dir,
                enable=args.enable,
                reload_after=args.reload,
                dry_run=args.dry_run,
                run_test=run_test,
                nginx_bin=args.nginx_bin,
                config_path=args.config,
                use_sudo=args.sudo,
            )
        elif args.command == "enable":
            result = enable_site(
                args.name,
                sites_available=args.sites_available,
                sites_enabled=args.sites_enabled,
                reload_after=args.reload,
                dry_run=args.dry_run,
                run_test=run_test,
                nginx_bin=args.nginx_bin,
                config_path=args.config,
                use_sudo=args.sudo,
            )
        elif args.command == "disable":
            result = disable_site(
                args.name,
                sites_enabled=args.sites_enabled,
                reload_after=args.reload,
                dry_run=args.dry_run,
                run_test=run_test,
                nginx_bin=args.nginx_bin,
                config_path=args.config,
                use_sudo=args.sudo,
            )
        elif args.command == "delete":
            result = delete_site(
                args.name,
                sites_available=args.sites_available,
                sites_enabled=args.sites_enabled,
                backup_dir=args.backup_dir,
                reload_after=args.reload,
                dry_run=args.dry_run,
                run_test=run_test,
                nginx_bin=args.nginx_bin,
                config_path=args.config,
                use_sudo=args.sudo,
            )
        elif args.command == "test":
            result = test_nginx(nginx_bin=args.nginx_bin, config_path=args.config, use_sudo=args.sudo)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["ok"] else 1
        elif args.command == "reload":
            result = reload_nginx(nginx_bin=args.nginx_bin, config_path=args.config, use_sudo=args.sudo)
        else:
            raise ConfigError(f"unsupported command: {args.command}")
    except (ConfigError, NginxCommandError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
