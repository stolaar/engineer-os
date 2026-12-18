"""Local-only HTTP server for the Engineer OS graph and movement dashboard."""

from __future__ import annotations

import json
import mimetypes
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from engineer_os.config import ConfigError, load_global_config, load_workspace_config
from engineer_os.paths import AppPaths, PathSecurityError, validate_workspace_name
from engineer_os.scheduling.clock import Clock, SystemClock
from engineer_os.storage.sqlite_store import StorageError, WorkspaceStore
from engineer_os.web.graph_data import build_workspace_graph


STATIC_DIR = Path(__file__).resolve().parent / "static"


class DashboardServer(ThreadingHTTPServer):
    """Localhost-bound HTTP server holding shared Engineer OS read-only state."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        app_paths: AppPaths,
        default_workspace: str,
        clock: Clock | None = None,
        static_dir: Path | None = None,
    ) -> None:
        self.app_paths = app_paths
        self.default_workspace = validate_workspace_name(default_workspace)
        self.clock: Clock = clock or SystemClock()
        self.static_dir = static_dir or STATIC_DIR
        super().__init__(server_address, DashboardRequestHandler)


class DashboardRequestHandler(BaseHTTPRequestHandler):
    """Serves static UI files and read-only JSON graph API endpoints."""

    server: DashboardServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep stdout/stderr clean when launched from CLI or background service.
        return

    def _send_bytes(self, body: bytes, content_type: str, status: int = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "script-src 'self'; "
            "img-src 'self' data:;",
        )
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, default=str).encode("utf-8")
        self._send_bytes(raw, "application/json; charset=utf-8", status=status)

    def _available_workspaces(self) -> list[str]:
        ws_dir = self.server.app_paths.workspaces_config_dir
        if not ws_dir.is_dir():
            return [self.server.default_workspace]
        names = sorted(p.stem for p in ws_dir.glob("*.toml") if p.is_file())
        return names or [self.server.default_workspace]

    def _handle_api_graph(self, query: dict[str, list[str]]) -> None:
        requested = (query.get("workspace") or [self.server.default_workspace])[0]
        try:
            ws_name = validate_workspace_name(requested)
            ws_paths = self.server.app_paths.workspace(ws_name)
            if not ws_paths.config_file.is_file():
                self._send_json({"error": f"Workspace {ws_name!r} does not exist."}, HTTPStatus.NOT_FOUND)
                return
            cfg = load_workspace_config(ws_paths)
            store = WorkspaceStore(ws_paths.db_file, clock=self.server.clock)
            today = self.server.clock.today_local(cfg.schedule.timezone)
            payload = build_workspace_graph(
                store,
                cfg,
                today=today,
                available_workspaces=self._available_workspaces(),
            )
            self._send_json(payload)
        except (ConfigError, PathSecurityError, StorageError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def _handle_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        target = (self.server.static_dir / clean).resolve()
        static_root = self.server.static_dir.resolve()
        if static_root not in target.parents and target != static_root:
            self._send_json({"error": "Invalid asset path."}, HTTPStatus.FORBIDDEN)
            return
        if not target.is_file():
            self._send_json({"error": "Not found."}, HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"
        self._send_bytes(target.read_bytes(), ctype)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({"ok": True, "workspace": self.server.default_workspace})
            return
        if path == "/api/workspaces":
            default_ws = self.server.default_workspace
            try:
                default_ws = load_global_config(self.server.app_paths).default_workspace
            except ConfigError:
                pass
            self._send_json({"default": default_ws, "workspaces": self._available_workspaces()})
            return
        if path == "/api/graph":
            self._handle_api_graph(query)
            return
        if path == "/" or path == "/index.html":
            self._handle_static("index.html")
            return
        if path.startswith("/static/"):
            self._handle_static(path[len("/static/") :])
            return
        self._send_json({"error": "Not found."}, HTTPStatus.NOT_FOUND)


def create_dashboard_server(
    app_paths: AppPaths,
    workspace_name: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    clock: Clock | None = None,
) -> DashboardServer:
    """Create a configured local DashboardServer bound to `host:port`."""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError(
            f"Refusing to bind Engineer OS web dashboard to non-loopback host {host!r}. Use 127.0.0.1 or localhost."
        )
    return DashboardServer(
        (host, port),
        app_paths=app_paths,
        default_workspace=workspace_name,
        clock=clock,
    )
