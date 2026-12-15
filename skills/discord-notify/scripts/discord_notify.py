#!/usr/bin/env python3
"""Post a markdown message to a Discord webhook configured in the shared credentials file."""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlparse
from urllib.request import Request, urlopen

from credentials import load_credentials


TARGET_PART = re.compile(r"^[A-Za-z0-9_-]+$")
ALLOWED_HOSTS = frozenset({
    "discord.com",
    "discordapp.com",
    "canary.discord.com",
    "ptb.discord.com",
})
MAX_CONTENT_LENGTH = 2_000
MAX_CHUNKS = 10
DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 120.0
DEFAULT_FILE_SERVER_URL = "http://localhost:3901"
USER_AGENT = "discord-notify/1.0"
TRAILING_PUNCTUATION = ".,;:!?"
USER_ID = re.compile(r"^[0-9]{5,25}$")


def parse_target(value: str) -> tuple[str, str]:
    parts = value.split(".")
    if len(parts) != 2 or not all(TARGET_PART.fullmatch(part) for part in parts):
        raise argparse.ArgumentTypeError(
            "target must be '<environment>.<section>' using letters, digits, '-' or '_' (for example 'work.discord')"
        )
    return parts[0], parts[1]


def validate_webhook_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS or not parsed.path.startswith("/api/webhooks/"):
        raise ValueError("webhook_url must be an HTTPS Discord webhook URL (https://discord.com/api/webhooks/...)")
    return url


def validate_file_server_url(url: str) -> str:
    stripped = url.strip()
    if not stripped:
        return ""
    parsed = urlparse(stripped)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("file_server_url must be an http:// or https:// URL (or empty to disable link rewriting)")
    if parsed.query or parsed.fragment:
        raise ValueError("file_server_url must not include a query string or fragment")
    return stripped.rstrip("/")


def default_state_dir() -> Path:
    return Path.home() / ".local" / "state"


def _state_prefixes(state_dir: Path) -> list[str]:
    expanded = state_dir.expanduser()
    resolved = expanded.resolve()
    prefixes: list[str] = []
    for candidate in (str(resolved), str(expanded)):
        trimmed = candidate.rstrip("/")
        if trimmed and trimmed not in prefixes:
            prefixes.append(trimmed)

    home = Path.home().resolve()
    for base in (resolved, expanded):
        try:
            rel = base.relative_to(home).as_posix()
        except ValueError:
            continue
        for shorthand in (f"~/{rel}", f"$HOME/{rel}"):
            trimmed = shorthand.rstrip("/")
            if trimmed not in prefixes:
                prefixes.append(trimmed)

    prefixes.sort(key=len, reverse=True)
    return prefixes


def rewrite_state_paths(
    text: str,
    file_server_url: str | None = DEFAULT_FILE_SERVER_URL,
    state_dir: Path | None = None,
) -> tuple[str, int]:
    """Rewrite local state directory file paths in text into local file-server HTTP URLs."""
    if not file_server_url:
        return text, 0
    base_url = validate_file_server_url(file_server_url)
    if not base_url:
        return text, 0

    root = state_dir if state_dir is not None else default_state_dir()
    prefixes = _state_prefixes(root)
    if not prefixes:
        return text, 0

    prefix_alt = "|".join(re.escape(prefix) for prefix in prefixes)
    pattern = re.compile(
        rf"(?P<open_tick>(?<!`)`)?"
        rf"(?<![A-Za-z0-9_./:-])"
        rf"(?P<file_scheme>file://(?:localhost)?)?"
        rf"(?:{prefix_alt})/"
        rf"(?P<rel>[^\s`<>\"'()\]]+)"
        rf"(?P<close_tick>`(?!`))?"
    )

    rewritten_count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal rewritten_count
        open_tick = match.group("open_tick") or ""
        close_tick = match.group("close_tick") or ""
        if bool(open_tick) != bool(close_tick):
            # Only strip backticks when they form a balanced inline code span around the path.
            leading = open_tick
            trailing_tick = close_tick
        else:
            leading = ""
            trailing_tick = ""

        raw_rel = match.group("rel")
        trailing = ""
        while raw_rel and raw_rel[-1] in TRAILING_PUNCTUATION:
            trailing = raw_rel[-1] + trailing
            raw_rel = raw_rel[:-1]

        if not raw_rel:
            return match.group(0)

        decoded_rel = unquote(raw_rel) if match.group("file_scheme") else raw_rel
        normalized = posixpath.normpath(decoded_rel)
        if normalized in ("", ".") or normalized.startswith("../") or normalized == ".." or normalized.startswith("/"):
            return match.group(0)

        rewritten_count += 1
        encoded = quote(normalized, safe="/-_.~")
        return f"{leading}{base_url}/{encoded}{trailing}{trailing_tick}"

    return pattern.sub(replace, text), rewritten_count


def split_message(text: str, limit: int = MAX_CONTENT_LENGTH) -> list[str]:
    remaining = text.strip()
    if not remaining:
        raise ValueError("the message is empty")

    chunks: list[str] = []
    while len(remaining) > limit:
        cut = _find_split_index(remaining, limit)
        chunk = remaining[:cut].rstrip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)

    if len(chunks) > MAX_CHUNKS:
        raise ValueError(
            f"message splits into {len(chunks)} chunks, exceeding the limit of {MAX_CHUNKS} ({MAX_CHUNKS * limit} characters)"
        )
    return chunks


def _find_split_index(text: str, limit: int) -> int:
    window = text[: limit + 1]
    for separator in ("\n\n", "\n", " "):
        index = window.rfind(separator)
        if index > 0:
            return index
    return limit


def build_payload(
    content: str,
    username: str | None = None,
    avatar_url: str | None = None,
    mention_user_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "content": content,
        "allowed_mentions": {"parse": []},
    }
    if mention_user_id:
        if not USER_ID.fullmatch(mention_user_id):
            raise ValueError("user_id must be a numeric Discord user id")
        payload["content"] = f"<@{mention_user_id}> {content}"
        payload["allowed_mentions"] = {"parse": [], "users": [mention_user_id]}
    if username:
        payload["username"] = username
    if avatar_url:
        payload["avatar_url"] = avatar_url
    return payload


def post_chunks(
    environment: str,
    store: str,
    chunks: list[str],
    username_override: str | None,
    timeout: float,
    mention_user: bool = False,
) -> int:
    creds = load_credentials(environment, store, ("webhook_url",), ("username", "avatar_url", "user_id"))
    webhook_url = validate_webhook_url(creds["webhook_url"])
    username = username_override or creds.get("username")
    avatar_url = creds.get("avatar_url")
    mention_user_id = creds.get("user_id") if mention_user else None

    for index, chunk in enumerate(chunks, 1):
        payload = build_payload(
            chunk,
            username=username,
            avatar_url=avatar_url,
            mention_user_id=mention_user_id if index == 1 else None,
        )
        request = Request(
            webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                response.read()
        except HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"Discord returned HTTP {error.code} on chunk {index}/{len(chunks)}: {body}") from None
        except URLError as error:
            raise RuntimeError(f"Could not reach Discord on chunk {index}/{len(chunks)}: {error.reason}") from None
    return len(chunks)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        required=True,
        type=parse_target,
        help="Credentials section as '<environment>.<section>' (for example 'work.discord')",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--message", help="Markdown message text to send")
    source.add_argument("--message-file", help="Path to a file containing the message, or '-' for stdin")
    parser.add_argument("--username", help="Override the webhook display name")
    parser.add_argument(
        "--mention-user",
        action="store_true",
        help="Mention the Discord user in the section's optional user_id at the start of the first message",
    )
    parser.add_argument(
        "--file-server-url",
        default=DEFAULT_FILE_SERVER_URL,
        help=(
            f"Base URL for rewriting local state-directory file paths into clickable links "
            f"(default: {DEFAULT_FILE_SERVER_URL}; pass '' to disable)"
        ),
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help="Local state root served by --file-server-url (default: ~/.local/state)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate and split the message without posting to Discord")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"HTTP timeout in seconds (1-{int(MAX_TIMEOUT)})")
    args = parser.parse_args(argv)

    if not 1 <= args.timeout <= MAX_TIMEOUT:
        parser.error(f"--timeout must be between 1 and {int(MAX_TIMEOUT)}")

    try:
        args.file_server_url = validate_file_server_url(args.file_server_url)
    except ValueError as error:
        parser.error(f"--file-server-url: {error}")

    if args.message_file is not None:
        if args.message_file == "-":
            args.message = sys.stdin.read()
        else:
            args.message = Path(args.message_file).read_text(encoding="utf-8")

    if not args.message or not args.message.strip():
        parser.error("the message is empty")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    environment, store = args.target
    try:
        message, links_rewritten = rewrite_state_paths(
            args.message,
            file_server_url=args.file_server_url,
            state_dir=args.state_dir,
        )
        chunks = split_message(message)
        sent = 0 if args.dry_run else post_chunks(
            environment, store, chunks, args.username, args.timeout, mention_user=args.mention_user
        )
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    report: dict[str, Any] = {
        "target": f"{environment}.{store}",
        "chunks_sent": sent,
        "chunks_prepared": len(chunks),
        "characters": sum(len(chunk) for chunk in chunks),
        "links_rewritten": links_rewritten,
        "file_server_url": args.file_server_url or None,
        "dry_run": args.dry_run,
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
