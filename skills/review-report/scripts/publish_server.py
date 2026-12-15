#!/usr/bin/env python3
"""Local service that posts the approved comments of rendered review reports to Bitbucket pull requests."""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

from credentials import CredentialsError, load_credentials


API_BASE = "https://api.bitbucket.org/2.0"
HOST = "127.0.0.1"
DEFAULT_PORT = 3902
DEFAULT_ORIGINS = ("http://localhost:3901", "http://127.0.0.1:3901")
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 120.0
MAX_REQUEST_BYTES = 1_000_000
MAX_COMMENT_CHARS = 32_000
USER_AGENT = "review-report-publisher/1.0"
REQUIRED_HEADER = "X-Review-Publish"
TARGET_PART = re.compile(r"^[A-Za-z0-9_-]+$")
PR_URL = re.compile(
    r"^https://bitbucket\.org/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull-requests/([0-9]+)(?:[/?#].*)?$"
)
DATA_RE = re.compile(r'<script type="application/json" id="publish-data">(.*?)</script>', re.S)


class PublishError(RuntimeError):
    pass


class RequestError(ValueError):
    pass


def default_reports_dir() -> Path:
    return Path.home() / ".local" / "state"


def parse_target(value: str) -> tuple[str, str]:
    parts = value.split(".")
    if len(parts) != 2 or not all(TARGET_PART.fullmatch(part) for part in parts):
        raise argparse.ArgumentTypeError(
            "target must be '<environment>.<section>' using letters, digits, '-' or '_' (for example 'work.bitbucket')"
        )
    return parts[0], parts[1]


def parse_timeout(value: str) -> float:
    try:
        timeout = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a number of seconds") from None
    if not 0 < timeout <= MAX_TIMEOUT:
        raise argparse.ArgumentTypeError(f"timeout must be between 0 and {MAX_TIMEOUT:g} seconds")
    return timeout


def parse_origin(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.path not in ("", "/"):
        raise argparse.ArgumentTypeError("origin must be a scheme and host such as http://localhost:3901")
    if parsed.query or parsed.fragment:
        raise argparse.ArgumentTypeError("origin must not include a query string or fragment")
    return f"{parsed.scheme}://{parsed.netloc}"


def load_report_data(path: Path) -> dict[str, Any]:
    match = DATA_RE.search(path.read_text(encoding="utf-8"))
    if not match:
        raise RequestError("Report has no publish data; re-render it with render_review.py")
    data = json.loads(match.group(1))
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        raise RequestError("Report publish data is malformed; re-render it with render_review.py")
    return data


def parse_pr_url(url: Any) -> tuple[str, str, int]:
    match = PR_URL.fullmatch(url) if isinstance(url, str) else None
    if not match:
        raise PublishError(
            "Pull request has no Bitbucket Cloud URL (https://bitbucket.org/<workspace>/<repo>/pull-requests/<id>)"
        )
    return match.group(1), match.group(2), int(match.group(3))


def bitbucket_message(error: HTTPError) -> str:
    try:
        payload = json.loads(error.read().decode("utf-8", errors="replace"))
    except (ValueError, OSError):
        return error.reason or "request failed"
    detail = payload.get("error", {}) if isinstance(payload, dict) else {}
    message = detail.get("message") if isinstance(detail, dict) else None
    text = str(message) if message else str(error.reason or "request failed")
    extra = detail.get("detail") if isinstance(detail, dict) else None
    if isinstance(extra, str) and extra.strip():
        return f"{text} {extra.strip()}"
    if isinstance(extra, dict):
        parts = [
            f"{key}: {', '.join(str(scope) for scope in extra[key]) or 'none'}"
            for key in ("required", "granted")
            if isinstance(extra.get(key), list)
        ]
        if parts:
            return f"{text} ({'; '.join(parts)})"
    return text


class BitbucketClient:
    def __init__(
        self,
        email: str,
        api_token: str,
        timeout: float = DEFAULT_TIMEOUT,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        self._authorization = "Basic " + base64.b64encode(f"{email}:{api_token}".encode()).decode()
        self._timeout = timeout
        self._opener = opener

    def post_inline_comment(self, pr_url: str | None, path: str, line: int, body: str) -> str:
        workspace, repo, pr_id = parse_pr_url(pr_url)
        endpoint = f"{API_BASE}/repositories/{quote(workspace)}/{quote(repo)}/pullrequests/{pr_id}/comments"
        payload = {"content": {"raw": body}, "inline": {"path": path, "to": line}}
        request = Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": self._authorization,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            raise PublishError(f"Bitbucket returned HTTP {error.code}: {bitbucket_message(error)}") from None
        except URLError as error:
            raise PublishError(f"Could not reach Bitbucket: {error.reason}") from None
        except (ValueError, OSError):
            raise PublishError("Bitbucket returned an unreadable response") from None
        links = result.get("links", {}) if isinstance(result, dict) else {}
        html_link = links.get("html", {}) if isinstance(links, dict) else {}
        href = html_link.get("href") if isinstance(html_link, dict) else None
        return href if isinstance(href, str) else f"https://bitbucket.org/{workspace}/{repo}/pull-requests/{pr_id}"


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries: dict[str, dict[str, str]] = {}
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.entries = {key: value for key, value in loaded.items() if isinstance(value, dict)}

    def record(self, finding_id: str, url: str, body: str) -> None:
        self.entries[finding_id] = {
            "url": url,
            "body": body,
            "posted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        scratch = self.path.with_suffix(self.path.suffix + ".tmp")
        scratch.write_text(json.dumps(self.entries, indent=2, ensure_ascii=False), encoding="utf-8")
        scratch.replace(self.path)


def ledger_path(report: Path) -> Path:
    return report.with_name(f"{report.stem}.published.json")


class Publisher:
    def __init__(self, data: dict[str, Any], client: BitbucketClient | None, ledger: Ledger) -> None:
        self.comments = {
            item["finding_id"]: item
            for item in data["comments"]
            if isinstance(item, dict) and isinstance(item.get("finding_id"), str)
        }
        self.client = client
        self.ledger = ledger

    def validate(self, comments: Any) -> list[tuple[str, str]]:
        if not isinstance(comments, list) or not comments:
            raise RequestError("comments must be a non-empty list")
        requested: list[tuple[str, str]] = []
        seen: set[str] = set()
        for idx, item in enumerate(comments):
            if not isinstance(item, dict):
                raise RequestError(f"comments[{idx}] must be an object")
            finding_id = item.get("finding_id")
            body = item.get("body")
            if not isinstance(finding_id, str) or finding_id not in self.comments:
                raise RequestError(f"comments[{idx}].finding_id is not a finding of this report")
            if finding_id in seen:
                raise RequestError(f"comments[{idx}].finding_id {finding_id} is repeated")
            if not isinstance(body, str) or not body.strip():
                raise RequestError(f"comments[{idx}].body must be a non-empty string")
            if len(body) > MAX_COMMENT_CHARS:
                raise RequestError(f"comments[{idx}].body exceeds {MAX_COMMENT_CHARS} characters")
            seen.add(finding_id)
            requested.append((finding_id, body.strip()))
        return requested

    def publish(self, comments: Any) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for finding_id, body in self.validate(comments):
            posted = self.ledger.entries.get(finding_id)
            if posted:
                results.append({"finding_id": finding_id, "status": "already_posted", "url": posted.get("url")})
                continue
            comment = self.comments[finding_id]
            pull_request = comment.get("pull_request") or {}
            if self.client is None:
                results.append({"finding_id": finding_id, "status": "dry_run", "error": self._check_target(pull_request)})
                continue
            try:
                url = self.client.post_inline_comment(pull_request.get("url"), comment["file"], comment["line"], body)
            except PublishError as error:
                results.append({"finding_id": finding_id, "status": "failed", "error": str(error)})
                continue
            self.ledger.record(finding_id, url, body)
            results.append({"finding_id": finding_id, "status": "posted", "url": url})
        return results

    @staticmethod
    def _check_target(pull_request: dict[str, Any]) -> str | None:
        try:
            parse_pr_url(pull_request.get("url"))
        except PublishError as error:
            return str(error)
        return None


class PublishService:
    def __init__(self, reports_dir: Path, client: BitbucketClient | None) -> None:
        self.reports_dir = reports_dir.expanduser().resolve()
        self.client = client
        self._lock = threading.Lock()

    @property
    def dry_run(self) -> bool:
        return self.client is None

    def resolve_report(self, value: Any) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise RequestError("report must be the report's absolute path")
        candidate = Path(value)
        if not candidate.is_absolute():
            raise RequestError("report must be the report's absolute path")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.reports_dir):
            raise RequestError("report is outside the reports directory this service serves")
        if resolved.suffix != ".html" or not resolved.is_file():
            raise RequestError("report does not exist")
        return resolved

    def _publisher(self, payload: Any) -> Publisher:
        if not isinstance(payload, dict):
            raise RequestError("request must be a JSON object")
        report = self.resolve_report(payload.get("report"))
        return Publisher(load_report_data(report), self.client, Ledger(ledger_path(report)))

    def status(self, payload: Any) -> dict[str, Any]:
        with self._lock:
            publisher = self._publisher(payload)
            return {"dry_run": self.dry_run, "posted": publisher.ledger.entries}

    def publish(self, payload: Any) -> dict[str, Any]:
        with self._lock:
            publisher = self._publisher(payload)
            return {"dry_run": self.dry_run, "results": publisher.publish(payload.get("comments"))}


def make_handler(service: PublishService, origins: frozenset[str], port: int) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = {f"{HOST}:{port}", f"localhost:{port}"}
    routes: dict[str, Callable[[Any], dict[str, Any]]] = {
        "/api/status": service.status,
        "/api/publish": service.publish,
    }

    class Handler(BaseHTTPRequestHandler):
        server_version = "review-report-publisher"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _allowed_origin(self) -> str | None:
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in allowed_hosts or origin not in origins:
                return None
            return origin

        def _send_json(self, status: int, payload: Any, origin: str | None) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Vary", "Origin")
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            origin = self._allowed_origin()
            if not origin or self.path not in ("/api/health", *routes):
                self._send_json(403, {"error": "forbidden"}, None)
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST")
            self.send_header("Access-Control-Allow-Headers", f"Content-Type, {REQUIRED_HEADER}")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _trusted(self) -> str | None:
            origin = self._allowed_origin()
            if not origin or self.headers.get(REQUIRED_HEADER) != "1":
                return None
            return origin

        def do_GET(self) -> None:
            origin = self._trusted()
            if not origin:
                self._send_json(403, {"error": "forbidden"}, None)
            elif self.path == "/api/health":
                self._send_json(200, {"ok": True, "dry_run": service.dry_run}, origin)
            else:
                self._send_json(404, {"error": "not found"}, origin)

        def do_POST(self) -> None:
            origin = self._trusted()
            if not origin:
                self._send_json(403, {"error": "forbidden"}, None)
                return
            route = routes.get(self.path)
            if route is None:
                self._send_json(404, {"error": "not found"}, origin)
                return
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._send_json(415, {"error": "Content-Type must be application/json"}, origin)
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_REQUEST_BYTES:
                self._send_json(413, {"error": "request body is empty or too large"}, origin)
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                result = route(payload)
            except (ValueError, OSError) as error:
                self._send_json(400, {"error": str(error)}, origin)
                return
            self._send_json(200, result, origin)

    return Handler


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        type=parse_target,
        help="'<environment>.<section>' holding email and api_token in the credentials file (for example work.bitbucket).",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Local port (default {DEFAULT_PORT}).")
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=default_reports_dir(),
        help="Only reports under this directory can be published (default ~/.local/state).",
    )
    parser.add_argument(
        "--allow-origin",
        action="append",
        type=parse_origin,
        help="Origin allowed to call the service, repeatable (default http://localhost:3901 and http://127.0.0.1:3901).",
    )
    parser.add_argument("--timeout", type=parse_timeout, default=DEFAULT_TIMEOUT, help="Bitbucket request timeout in seconds.")
    parser.add_argument("--dry-run", action="store_true", help="Accept requests but post nothing to Bitbucket.")
    args = parser.parse_args(argv)
    if not args.dry_run and args.target is None:
        parser.error("--target is required unless --dry-run is set")
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    return args


def build_server(args: argparse.Namespace) -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    reports_dir = args.reports_dir.expanduser()
    if not reports_dir.is_dir():
        raise PublishError(f"Reports directory does not exist: {reports_dir}")
    client: BitbucketClient | None = None
    if not args.dry_run:
        environment, section = args.target
        creds = load_credentials(environment, section, ("email", "api_token"))
        client = BitbucketClient(creds["email"], creds["api_token"], timeout=args.timeout)
    service = PublishService(reports_dir, client)
    origins = frozenset(args.allow_origin or DEFAULT_ORIGINS)
    server = ThreadingHTTPServer((HOST, args.port), make_handler(service, origins, args.port))
    port = server.server_address[1]
    if port != args.port:
        server.RequestHandlerClass = make_handler(service, origins, port)
    info = {
        "url": f"http://{HOST}:{port}",
        "reports_dir": str(service.reports_dir),
        "allowed_origins": sorted(origins),
        "dry_run": service.dry_run,
    }
    return server, info


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        server, info = build_server(args)
    except (OSError, PublishError, CredentialsError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(json.dumps(info, indent=2), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
