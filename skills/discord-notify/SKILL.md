---
name: discord-notify
description: Post a markdown message or summary to a Discord channel via a configured webhook through a guarded helper. Use when sending notifications, summaries, or briefings to Discord using a named section in the shared credentials file.
---

## Outcome

Post a markdown message to a Discord webhook configured in the shared credentials file, automatically rewriting local `~/.local/state/...` file paths into clickable local file-server URLs, splitting messages that exceed Discord's 2,000-character limit, and returning a JSON delivery report.

## Connection

Pass `--target <env>.<section>` on every call to choose which webhook entry to read from the shared credentials file (for example `--target work.discord` for `[work.discord]`, or `--target pr-reviews.discord` for `[pr-reviews.discord]`).

The helper reads its own `webhook_url` (and optional `username` / `avatar_url`) from the shared credentials file. Never look for, open, print, or source that file, and never pass webhook URLs as arguments or environment variables. If the helper reports that the file, section, or key is missing, tell the user the exact message and wait for them to fix it.

## Run

```sh
python3 scripts/discord_notify.py --target work.discord \
  --message "Daily briefing ready."

python3 scripts/discord_notify.py --target work.discord \
  --message-file "$SCRATCH/briefing.md"

python3 scripts/discord_notify.py --target work.discord \
  --message-file "$SCRATCH/briefing.md" --dry-run

python3 scripts/discord_notify.py --target pr-reviews.discord \
  --message-file "$SCRATCH/review-summary.md" \
  --file-server-url "http://localhost:3901"
```

- `--target`: required `<env>.<section>` key in `credentials.toml` (for example `work.discord`).
- `--message` / `--message-file`: message text to post. Pass `--message-file -` to read from stdin.
- `--username`: optional display name override for the webhook post (otherwise uses `username` from credentials if set, or the webhook's default).
- `--mention-user`: mention the Discord user whose numeric id is in the section's optional `user_id` at the start of the first message; only that user can be pinged.
- `--file-server-url`: base HTTP/HTTPS URL used to rewrite local state-directory paths (such as `/home/<user>/.local/state/...`, `~/.local/state/...`, or `file:///...`) into clickable links (default `http://localhost:3901`; pass `""` to disable rewriting).
- `--state-dir`: local directory served by `--file-server-url` (default `~/.local/state`).
- `--dry-run`: validate arguments, rewrite links, split the message into Discord-sized chunks, and print the JSON report without sending an HTTP request.
- `--timeout`: HTTP timeout in seconds per request (default 30).

The output is JSON with `target`, `chunks_sent`, `chunks_prepared`, `characters`, `links_rewritten`, `file_server_url`, and `dry_run`.

## Bounds

The helper only posts to Discord webhook URLs (`https://discord.com/api/webhooks/...` and official Discord webhook hosts). It disables mention parsing (`allowed_mentions: {"parse": []}`, plus only the configured `user_id` with `--mention-user`) so untrusted summarized content cannot trigger `@everyone` or `@here`, caps a single run at 10 chunks (20,000 characters), and never prints the webhook URL in stdout or error messages.
