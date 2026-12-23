#!/usr/bin/env python3
"""Manage domains and subdomain DNS records on Porkbun via API v3."""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from credentials import load_credentials


API_BASE = "https://api.porkbun.com/api/json/v3"
USER_AGENT = "porkbun-dns/1.0"
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 120.0
MIN_TTL = 600
MAX_TTL = 86_400
DEFAULT_TTL = 600

TARGET_PART = re.compile(r"^[A-Za-z0-9_-]+$")
DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
SUBDOMAIN_LABEL_RE = re.compile(r"^(?:\*|[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?)$")
RECORD_ID_RE = re.compile(r"^[0-9]{1,20}$")

RECORD_TYPES = frozenset({
    "A",
    "AAAA",
    "CNAME",
    "ALIAS",
    "TXT",
    "MX",
    "NS",
    "SRV",
    "TLSA",
    "CAA",
    "HTTPS",
    "SVCB",
})


class PorkbunError(RuntimeError):
    """Raised when a Porkbun API call or input validation fails."""


def parse_target(value: str) -> tuple[str, str]:
    parts = value.split(".")
    if len(parts) != 2 or not all(TARGET_PART.fullmatch(part) for part in parts):
        raise argparse.ArgumentTypeError(
            "target must be '<environment>.<section>' using letters, digits, '-' or '_' "
            "(for example 'personal.porkbun')"
        )
    return parts[0], parts[1]


def normalize_domain(domain: str) -> str:
    cleaned = domain.strip().lower().rstrip(".")
    if not cleaned or len(cleaned) > 253 or not DOMAIN_RE.fullmatch(cleaned):
        raise ValueError(f"invalid domain name: {domain!r}")
    return cleaned


def normalize_subdomain(subdomain: str | None, domain: str) -> str:
    """Normalize a subdomain relative to domain ('' represents the root apex)."""
    if subdomain is None:
        return ""
    cleaned = subdomain.strip().lower().rstrip(".")
    if cleaned in ("", "@", domain):
        return ""
    suffix = f".{domain}"
    if cleaned.endswith(suffix):
        cleaned = cleaned[: -len(suffix)]
    if not cleaned:
        return ""
    labels = cleaned.split(".")
    for idx, label in enumerate(labels):
        if label == "*" and idx != 0:
            raise ValueError(f"wildcard '*' is only allowed as the leftmost label: {subdomain!r}")
        if not SUBDOMAIN_LABEL_RE.fullmatch(label):
            raise ValueError(f"invalid subdomain label {label!r} in {subdomain!r}")
    fqdn = f"{cleaned}.{domain}"
    if len(fqdn) > 253:
        raise ValueError(f"full hostname exceeds 253 characters: {fqdn!r}")
    return cleaned


def normalize_record_type(record_type: str) -> str:
    cleaned = record_type.strip().upper()
    if cleaned not in RECORD_TYPES:
        raise ValueError(f"unsupported record type {record_type!r}; expected one of {', '.join(sorted(RECORD_TYPES))}")
    return cleaned


def validate_record_id(record_id: str) -> str:
    cleaned = str(record_id).strip()
    if not RECORD_ID_RE.fullmatch(cleaned):
        raise ValueError(f"record id must be numeric: {record_id!r}")
    return cleaned


def validate_ttl(ttl: int) -> int:
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not (MIN_TTL <= ttl <= MAX_TTL):
        raise ValueError(f"ttl must be between {MIN_TTL} and {MAX_TTL} seconds")
    return ttl


def validate_prio(prio: int | None) -> int | None:
    if prio is None:
        return None
    if isinstance(prio, bool) or not isinstance(prio, int) or not (0 <= prio <= 65535):
        raise ValueError("prio must be between 0 and 65535")
    return prio


def validate_content(record_type: str, content: str) -> str:
    cleaned = content.strip()
    if not cleaned:
        raise ValueError("record content must not be empty")
    if record_type == "A":
        try:
            ipaddress.IPv4Address(cleaned)
        except ipaddress.AddressValueError:
            raise ValueError(f"A record content must be a valid IPv4 address: {cleaned!r}") from None
    elif record_type == "AAAA":
        try:
            ipaddress.IPv6Address(cleaned)
        except ipaddress.AddressValueError:
            raise ValueError(f"AAAA record content must be a valid IPv6 address: {cleaned!r}") from None
    return cleaned


def parse_allowed_domains(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    domains = {normalize_domain(item) for item in raw.split(",") if item.strip()}
    return frozenset(domains)


def check_domain_allowed(domain: str, allowed_domains: frozenset[str]) -> None:
    if allowed_domains and domain not in allowed_domains:
        allowed_list = ", ".join(sorted(allowed_domains))
        raise PorkbunError(f"domain {domain!r} is not in allowed_domains ({allowed_list})")


def _sanitize_error_text(text: str, secrets: tuple[str, ...]) -> str:
    sanitized = text
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    return sanitized


def _load_porkbun_creds(environment: str, store: str) -> tuple[str, str, frozenset[str]]:
    creds = load_credentials(
        environment,
        store,
        ("api_key", "secret_api_key"),
        ("allowed_domains",),
    )
    allowed = parse_allowed_domains(creds.get("allowed_domains"))
    return creds["api_key"], creds["secret_api_key"], allowed


def api_post(
    path: str,
    api_key: str,
    secret_api_key: str,
    payload: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    if not path.startswith("/"):
        raise ValueError("API path must start with '/'")
    url = f"{API_BASE}{path}"
    body_dict: dict[str, Any] = {
        "apikey": api_key,
        "secretapikey": secret_api_key,
    }
    if payload:
        body_dict.update(payload)

    request = Request(
        url,
        data=json.dumps(body_dict).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    secrets = (api_key, secret_api_key)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except HTTPError as error:
        err_body = _sanitize_error_text(error.read().decode("utf-8", errors="replace")[:500], secrets)
        raise PorkbunError(f"Porkbun API returned HTTP {error.code} on {path}: {err_body}") from None
    except URLError as error:
        reason = _sanitize_error_text(str(error.reason), secrets)
        raise PorkbunError(f"Could not reach Porkbun API on {path}: {reason}") from None

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise PorkbunError(f"Porkbun API returned non-JSON response on {path}") from None

    if not isinstance(parsed, dict):
        raise PorkbunError(f"Porkbun API returned unexpected JSON type on {path}")
    if parsed.get("status") != "SUCCESS":
        msg = _sanitize_error_text(str(parsed.get("message", "unknown error")), secrets)
        raise PorkbunError(f"Porkbun API error on {path}: {msg}")
    return parsed


def _fqdn(subdomain: str, domain: str) -> str:
    return f"{subdomain}.{domain}" if subdomain else domain


def _record_subdomain(record_name: str, domain: str) -> str:
    cleaned = record_name.strip().lower().rstrip(".")
    if cleaned == domain or cleaned == "":
        return ""
    suffix = f".{domain}"
    if cleaned.endswith(suffix):
        return cleaned[: -len(suffix)]
    return cleaned


def _format_record(record: dict[str, Any], domain: str) -> dict[str, Any]:
    name = str(record.get("name", ""))
    return {
        "id": str(record.get("id", "")),
        "name": name,
        "subdomain": _record_subdomain(name, domain),
        "type": str(record.get("type", "")),
        "content": str(record.get("content", "")),
        "ttl": int(record["ttl"]) if str(record.get("ttl", "")).isdigit() else record.get("ttl"),
        "prio": str(record.get("prio", "")) if record.get("prio") not in (None, "") else None,
        "notes": record.get("notes") or None,
    }


def _build_record_payload(
    *,
    subdomain: str,
    record_type: str,
    content: str,
    ttl: int,
    prio: int | None,
    notes: str | None,
    include_name_type: bool = True,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "content": content,
        "ttl": str(ttl),
    }
    if include_name_type:
        payload["name"] = subdomain
        payload["type"] = record_type
    if prio is not None:
        payload["prio"] = str(prio)
    if notes is not None:
        payload["notes"] = notes
    return payload


def cmd_ping(env: str, store: str, timeout: float) -> dict[str, Any]:
    api_key, secret_api_key, _ = _load_porkbun_creds(env, store)
    resp = api_post("/ping", api_key, secret_api_key, timeout=timeout)
    return {
        "target": f"{env}.{store}",
        "status": resp.get("status"),
        "your_ip": resp.get("yourIp"),
    }


def cmd_domains(env: str, store: str, start: int, timeout: float) -> dict[str, Any]:
    if start < 0:
        raise ValueError("--start must be >= 0")
    api_key, secret_api_key, allowed = _load_porkbun_creds(env, store)
    payload = {"start": str(start)} if start > 0 else {}
    resp = api_post("/domain/listAll", api_key, secret_api_key, payload=payload, timeout=timeout)
    raw_domains = resp.get("domains") or []
    domains = []
    for item in raw_domains:
        if not isinstance(item, dict):
            continue
        name = str(item.get("domain", "")).lower()
        if allowed and name not in allowed:
            continue
        domains.append({
            "domain": name,
            "status": item.get("status"),
            "tld": item.get("tld"),
            "create_date": item.get("createDate"),
            "expire_date": item.get("expireDate"),
            "auto_renew": item.get("autoRenew"),
            "whois_privacy": item.get("whoisPrivacy"),
        })
    return {
        "target": f"{env}.{store}",
        "count": len(domains),
        "domains": domains,
    }


def _retrieve_records(
    domain: str,
    api_key: str,
    secret_api_key: str,
    timeout: float,
    *,
    subdomain_filter: str | None = None,
    type_filter: str | None = None,
) -> list[dict[str, Any]]:
    resp = api_post(f"/dns/retrieve/{quote(domain, safe='')}", api_key, secret_api_key, timeout=timeout)
    raw_records = resp.get("records") or []
    formatted = [_format_record(rec, domain) for rec in raw_records if isinstance(rec, dict)]
    if subdomain_filter is not None:
        formatted = [rec for rec in formatted if rec["subdomain"] == subdomain_filter]
    if type_filter is not None:
        formatted = [rec for rec in formatted if rec["type"].upper() == type_filter]
    return formatted


def cmd_list(
    env: str,
    store: str,
    domain: str,
    subdomain: str | None,
    record_type: str | None,
    timeout: float,
) -> dict[str, Any]:
    norm_domain = normalize_domain(domain)
    sub_filter = normalize_subdomain(subdomain, norm_domain) if subdomain is not None else None
    type_filter = normalize_record_type(record_type) if record_type is not None else None
    api_key, secret_api_key, allowed = _load_porkbun_creds(env, store)
    check_domain_allowed(norm_domain, allowed)
    records = _retrieve_records(
        norm_domain,
        api_key,
        secret_api_key,
        timeout,
        subdomain_filter=sub_filter,
        type_filter=type_filter,
    )
    return {
        "target": f"{env}.{store}",
        "domain": norm_domain,
        "filter": {"subdomain": sub_filter, "type": type_filter},
        "count": len(records),
        "records": records,
    }


def cmd_create(
    env: str,
    store: str,
    domain: str,
    subdomain: str | None,
    record_type: str,
    content: str,
    ttl: int,
    prio: int | None,
    notes: str | None,
    dry_run: bool,
    timeout: float,
) -> dict[str, Any]:
    norm_domain = normalize_domain(domain)
    norm_sub = normalize_subdomain(subdomain, norm_domain)
    norm_type = normalize_record_type(record_type)
    norm_content = validate_content(norm_type, content)
    norm_ttl = validate_ttl(ttl)
    norm_prio = validate_prio(prio)
    payload = _build_record_payload(
        subdomain=norm_sub,
        record_type=norm_type,
        content=norm_content,
        ttl=norm_ttl,
        prio=norm_prio,
        notes=notes,
        include_name_type=True,
    )
    endpoint = f"/dns/create/{quote(norm_domain, safe='')}"
    if dry_run:
        return {
            "target": f"{env}.{store}",
            "action": "create",
            "domain": norm_domain,
            "fqdn": _fqdn(norm_sub, norm_domain),
            "endpoint": endpoint,
            "payload": payload,
            "dry_run": True,
        }
    api_key, secret_api_key, allowed = _load_porkbun_creds(env, store)
    check_domain_allowed(norm_domain, allowed)
    resp = api_post(endpoint, api_key, secret_api_key, payload=payload, timeout=timeout)
    return {
        "target": f"{env}.{store}",
        "action": "create",
        "domain": norm_domain,
        "fqdn": _fqdn(norm_sub, norm_domain),
        "id": str(resp.get("id", "")),
        "type": norm_type,
        "content": norm_content,
        "ttl": norm_ttl,
        "prio": norm_prio,
        "dry_run": False,
    }


def cmd_upsert(
    env: str,
    store: str,
    domain: str,
    subdomain: str | None,
    record_type: str,
    content: str,
    ttl: int,
    prio: int | None,
    notes: str | None,
    dry_run: bool,
    timeout: float,
) -> dict[str, Any]:
    norm_domain = normalize_domain(domain)
    norm_sub = normalize_subdomain(subdomain, norm_domain)
    norm_type = normalize_record_type(record_type)
    norm_content = validate_content(norm_type, content)
    norm_ttl = validate_ttl(ttl)
    norm_prio = validate_prio(prio)

    api_key, secret_api_key, allowed = _load_porkbun_creds(env, store)
    check_domain_allowed(norm_domain, allowed)
    existing = _retrieve_records(
        norm_domain,
        api_key,
        secret_api_key,
        timeout,
        subdomain_filter=norm_sub,
        type_filter=norm_type,
    )

    fqdn = _fqdn(norm_sub, norm_domain)
    if len(existing) > 1:
        ids = ", ".join(rec["id"] for rec in existing)
        raise PorkbunError(
            f"refusing to upsert {fqdn} ({norm_type}): {len(existing)} existing records found (ids: {ids}); "
            "use edit --id or delete --id explicitly"
        )

    payload = _build_record_payload(
        subdomain=norm_sub,
        record_type=norm_type,
        content=norm_content,
        ttl=norm_ttl,
        prio=norm_prio,
        notes=notes,
        include_name_type=True,
    )

    if not existing:
        endpoint = f"/dns/create/{quote(norm_domain, safe='')}"
        if dry_run:
            return {
                "target": f"{env}.{store}",
                "action": "create",
                "domain": norm_domain,
                "fqdn": fqdn,
                "endpoint": endpoint,
                "payload": payload,
                "dry_run": True,
            }
        resp = api_post(endpoint, api_key, secret_api_key, payload=payload, timeout=timeout)
        return {
            "target": f"{env}.{store}",
            "action": "create",
            "domain": norm_domain,
            "fqdn": fqdn,
            "id": str(resp.get("id", "")),
            "type": norm_type,
            "content": norm_content,
            "ttl": norm_ttl,
            "prio": norm_prio,
            "dry_run": False,
        }

    current = existing[0]
    current_prio = int(current["prio"]) if current["prio"] is not None and str(current["prio"]).isdigit() else None
    same_prio = norm_prio is None or current_prio == norm_prio
    same_notes = notes is None or current["notes"] == notes
    if current["content"] == norm_content and current["ttl"] == norm_ttl and same_prio and same_notes:
        return {
            "target": f"{env}.{store}",
            "action": "unchanged",
            "domain": norm_domain,
            "fqdn": fqdn,
            "id": current["id"],
            "type": norm_type,
            "content": norm_content,
            "ttl": norm_ttl,
            "prio": current_prio,
            "dry_run": dry_run,
        }

    record_id = validate_record_id(current["id"])
    endpoint = f"/dns/edit/{quote(norm_domain, safe='')}/{record_id}"
    if dry_run:
        return {
            "target": f"{env}.{store}",
            "action": "edit",
            "domain": norm_domain,
            "fqdn": fqdn,
            "id": record_id,
            "endpoint": endpoint,
            "previous": current,
            "payload": payload,
            "dry_run": True,
        }
    api_post(endpoint, api_key, secret_api_key, payload=payload, timeout=timeout)
    return {
        "target": f"{env}.{store}",
        "action": "edit",
        "domain": norm_domain,
        "fqdn": fqdn,
        "id": record_id,
        "type": norm_type,
        "content": norm_content,
        "ttl": norm_ttl,
        "prio": norm_prio,
        "dry_run": False,
    }


def cmd_edit(
    env: str,
    store: str,
    domain: str,
    record_id: str | None,
    by_name_type: bool,
    subdomain: str | None,
    record_type: str,
    content: str,
    ttl: int,
    prio: int | None,
    notes: str | None,
    dry_run: bool,
    timeout: float,
) -> dict[str, Any]:
    norm_domain = normalize_domain(domain)
    norm_sub = normalize_subdomain(subdomain, norm_domain)
    norm_type = normalize_record_type(record_type)
    norm_content = validate_content(norm_type, content)
    norm_ttl = validate_ttl(ttl)
    norm_prio = validate_prio(prio)

    if by_name_type:
        sub_part = f"/{quote(norm_sub, safe='')}" if norm_sub else ""
        endpoint = f"/dns/editByNameType/{quote(norm_domain, safe='')}/{norm_type}{sub_part}"
        payload = _build_record_payload(
            subdomain=norm_sub,
            record_type=norm_type,
            content=norm_content,
            ttl=norm_ttl,
            prio=norm_prio,
            notes=notes,
            include_name_type=False,
        )
        norm_id = None
    else:
        assert record_id is not None
        norm_id = validate_record_id(record_id)
        endpoint = f"/dns/edit/{quote(norm_domain, safe='')}/{norm_id}"
        payload = _build_record_payload(
            subdomain=norm_sub,
            record_type=norm_type,
            content=norm_content,
            ttl=norm_ttl,
            prio=norm_prio,
            notes=notes,
            include_name_type=True,
        )

    if dry_run:
        return {
            "target": f"{env}.{store}",
            "action": "edit",
            "domain": norm_domain,
            "fqdn": _fqdn(norm_sub, norm_domain),
            "id": norm_id,
            "endpoint": endpoint,
            "payload": payload,
            "dry_run": True,
        }

    api_key, secret_api_key, allowed = _load_porkbun_creds(env, store)
    check_domain_allowed(norm_domain, allowed)
    api_post(endpoint, api_key, secret_api_key, payload=payload, timeout=timeout)
    return {
        "target": f"{env}.{store}",
        "action": "edit",
        "domain": norm_domain,
        "fqdn": _fqdn(norm_sub, norm_domain),
        "id": norm_id,
        "type": norm_type,
        "content": norm_content,
        "ttl": norm_ttl,
        "prio": norm_prio,
        "dry_run": False,
    }


def cmd_delete(
    env: str,
    store: str,
    domain: str,
    record_id: str | None,
    by_name_type: bool,
    subdomain: str | None,
    record_type: str | None,
    dry_run: bool,
    timeout: float,
) -> dict[str, Any]:
    norm_domain = normalize_domain(domain)
    if by_name_type:
        if not record_type:
            raise ValueError("--type is required with --by-name-type")
        norm_type = normalize_record_type(record_type)
        norm_sub = normalize_subdomain(subdomain, norm_domain)
        sub_part = f"/{quote(norm_sub, safe='')}" if norm_sub else ""
        endpoint = f"/dns/deleteByNameType/{quote(norm_domain, safe='')}/{norm_type}{sub_part}"
        norm_id = None
        fqdn: str | None = _fqdn(norm_sub, norm_domain)
    else:
        assert record_id is not None
        norm_id = validate_record_id(record_id)
        endpoint = f"/dns/delete/{quote(norm_domain, safe='')}/{norm_id}"
        norm_type = None
        fqdn = None

    if dry_run:
        return {
            "target": f"{env}.{store}",
            "action": "delete",
            "domain": norm_domain,
            "fqdn": fqdn,
            "id": norm_id,
            "type": norm_type,
            "endpoint": endpoint,
            "dry_run": True,
        }

    api_key, secret_api_key, allowed = _load_porkbun_creds(env, store)
    check_domain_allowed(norm_domain, allowed)
    api_post(endpoint, api_key, secret_api_key, timeout=timeout)
    return {
        "target": f"{env}.{store}",
        "action": "delete",
        "domain": norm_domain,
        "fqdn": fqdn,
        "id": norm_id,
        "type": norm_type,
        "dry_run": False,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        required=True,
        type=parse_target,
        help="Credentials section as '<environment>.<section>' (for example 'personal.porkbun')",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP timeout in seconds (1-{int(MAX_TIMEOUT)})",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("ping", help="Verify Porkbun API credentials and get public IP")

    p_domains = sub.add_parser("domains", help="List domains in the Porkbun account")
    p_domains.add_argument("--start", type=int, default=0, help="Pagination start index (default 0)")

    p_list = sub.add_parser("list", help="List DNS records for a domain")
    p_list.add_argument("--domain", required=True, help="Root domain name (e.g. example.com)")
    p_list.add_argument("--subdomain", default=None, help="Filter by subdomain (use '@' for apex)")
    p_list.add_argument("--type", dest="record_type", default=None, help="Filter by record type (e.g. A, CNAME)")

    for name, help_text in (
        ("create", "Create a new DNS record"),
        ("upsert", "Idempotently create or update a single DNS record"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--domain", required=True, help="Root domain name (e.g. example.com)")
        p.add_argument("--subdomain", default="", help="Subdomain label, '*', or '@' / empty for root apex")
        p.add_argument("--type", dest="record_type", required=True, help="DNS record type")
        p.add_argument("--content", required=True, help="Record value (IP, target hostname, TXT value, etc.)")
        p.add_argument("--ttl", type=int, default=DEFAULT_TTL, help=f"TTL in seconds ({MIN_TTL}-{MAX_TTL})")
        p.add_argument("--prio", type=int, default=None, help="Optional priority (0-65535, e.g. for MX/SRV)")
        p.add_argument("--notes", default=None, help="Optional Porkbun record notes")
        p.add_argument("--dry-run", action="store_true", help="Validate and preview without mutating DNS")

    p_edit = sub.add_parser("edit", help="Edit an existing DNS record by ID or by name+type")
    p_edit.add_argument("--domain", required=True, help="Root domain name")
    edit_mode = p_edit.add_mutually_exclusive_group(required=True)
    edit_mode.add_argument("--id", dest="record_id", help="Numeric Porkbun record ID")
    edit_mode.add_argument("--by-name-type", action="store_true", help="Edit by subdomain + record type")
    p_edit.add_argument("--subdomain", default="", help="Subdomain label, '*', or '@' / empty for root apex")
    p_edit.add_argument("--type", dest="record_type", required=True, help="DNS record type")
    p_edit.add_argument("--content", required=True, help="New record value")
    p_edit.add_argument("--ttl", type=int, default=DEFAULT_TTL, help=f"TTL in seconds ({MIN_TTL}-{MAX_TTL})")
    p_edit.add_argument("--prio", type=int, default=None, help="Optional priority (0-65535)")
    p_edit.add_argument("--notes", default=None, help="Optional Porkbun record notes")
    p_edit.add_argument("--dry-run", action="store_true", help="Validate and preview without mutating DNS")

    p_del = sub.add_parser("delete", help="Delete a DNS record by ID or by name+type")
    p_del.add_argument("--domain", required=True, help="Root domain name")
    del_mode = p_del.add_mutually_exclusive_group(required=True)
    del_mode.add_argument("--id", dest="record_id", help="Numeric Porkbun record ID")
    del_mode.add_argument("--by-name-type", action="store_true", help="Delete by subdomain + record type")
    p_del.add_argument("--subdomain", default="", help="Subdomain label, '*', or '@' / empty for root apex")
    p_del.add_argument("--type", dest="record_type", default=None, help="DNS record type (required with --by-name-type)")
    p_del.add_argument("--dry-run", action="store_true", help="Validate and preview without mutating DNS")

    args = parser.parse_args(argv)
    if not 1 <= args.timeout <= MAX_TIMEOUT:
        parser.error(f"--timeout must be between 1 and {int(MAX_TIMEOUT)}")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    env, store = args.target
    try:
        if args.command == "ping":
            result = cmd_ping(env, store, args.timeout)
        elif args.command == "domains":
            result = cmd_domains(env, store, args.start, args.timeout)
        elif args.command == "list":
            result = cmd_list(env, store, args.domain, args.subdomain, args.record_type, args.timeout)
        elif args.command == "create":
            result = cmd_create(
                env,
                store,
                args.domain,
                args.subdomain,
                args.record_type,
                args.content,
                args.ttl,
                args.prio,
                args.notes,
                args.dry_run,
                args.timeout,
            )
        elif args.command == "upsert":
            result = cmd_upsert(
                env,
                store,
                args.domain,
                args.subdomain,
                args.record_type,
                args.content,
                args.ttl,
                args.prio,
                args.notes,
                args.dry_run,
                args.timeout,
            )
        elif args.command == "edit":
            result = cmd_edit(
                env,
                store,
                args.domain,
                args.record_id,
                args.by_name_type,
                args.subdomain,
                args.record_type,
                args.content,
                args.ttl,
                args.prio,
                args.notes,
                args.dry_run,
                args.timeout,
            )
        elif args.command == "delete":
            result = cmd_delete(
                env,
                store,
                args.domain,
                args.record_id,
                args.by_name_type,
                args.subdomain,
                args.record_type,
                args.dry_run,
                args.timeout,
            )
        else:
            raise ValueError(f"unsupported command: {args.command}")
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
