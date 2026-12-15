---
name: review-report
description: Render a structured pull request review into the canonical styled HTML report through a deterministic helper script. Use whenever writing a review deliverable from the reviewer agent or turning structured PR review findings into a shareable HTML report.
---

## Outcome

Produce a standalone, validated HTML review report rendered from `assets/review_template.html` via `scripts/render_review.py`. Every review follows the same layout, semantic status styling, and interactive filtering.

## Steps

1. Assemble the review data as a single JSON object matching the payload contract below. For a complete worked example, read [`references/example-review.json`](references/example-review.json).
2. Save the JSON to a temporary or scratch file and render the report through the helper script:

```sh
python3 scripts/render_review.py \
  --input "$SCRATCH/review.json" \
  --output /path/to/review-report.html
```

Pass `--input -` to read JSON from stdin, or `--validate-only` to check the payload without writing HTML. `--publish-url` sets the publish service the report posts through (default `http://127.0.0.1:3902`; `""` disables posting). The report also records its own absolute output path, which the service uses to find it.

3. Confirm the script exits `0` and inspect its stdout JSON summary (`output`, `verdict`, and section counts). If validation fails, fix every reported field error and re-run until `render_review.py` exits `0`.

## Payload contract

Required top-level fields:

- `title` (string): concise review title.
- `verdict` (enum): `"pass"` | `"changes_required"` | `"blocked"` | `"incomplete"`.
- `summary` (string): overall verdict covering ticket fit, scope discipline, and integration safety.

Optional top-level fields (unknown top-level keys are rejected):

- `reviewed_at` (string): review timestamp (defaults to current UTC time).
- `ticket` (`null` or object): `{ "key", "title"?, "url"? }`.
- `pull_requests` (array): `{ "repo", "id", "title", "url"?, "branch"?, "author"? }`.
- `requirements` (array): `{ "id"?, "requirement", "source", "explicit"?: bool, "status": "met" | "partially_met" | "not_met" | "cannot_verify", "evidence": string | string[] }`.
- `findings` (array, auto-sorted by severity then category, then numbered `F1`, `F2`, ...): `{ "severity": "critical" | "high" | "medium" | "low", "title", "category": "confirmed_issue" | "potential_risk", "affected": string | string[], "explanation", "evidence", "recommended_action", "location", "comment" }`.
  - `location` (required): where the review comment is posted, `{ "pr", "file", "line", "line_end"? }`. `pr` must equal `"<repo> <id>"` of an entry in `pull_requests` (for example `"billing-worker #204"`), `file` is the path in that PR's diff, and `line` / `line_end` are 1-based line numbers in the PR's new version of the file.
  - `comment` (required): the ready-to-post PR comment, written to the PR author: what is wrong at that line, why, and what to change.
- `out_of_scope` (array): `{ "pr", "files": string | string[], "description", "reason", "risk": "harmless" | "risky" | "separate_ticket", "recommendation": "keep" | "split" | "revert" }`.
- `relationships` (array): `{ "from_pr", "to_pr", "boundary": "api_contract" | "event_schema" | "database" | "shared_dependency" | "configuration" | "deployment_order" | "other", "description", "status"?: "compatible" | "needs_coordination" | "breaking" }`.
- `missing_changes` (array): `{ "description", "repo"?, "related_requirement"?, "impact"? }`.
- `unverified_assumptions` (array): `{ "assumption", "owner_question" }`.
- `sources` (array): `{ "type": "ticket" | "subtask" | "linked_issue" | "confluence" | "pull_request" | "other", "title", "ref"?, "url"?, "status"?: "read" | "unreadable", "note"? }`.

## Approving and posting comments

Each finding in the report shows its target (`<pr> / <file>:<line>`) and its draft comment in an editable box, with **Approve**, **Skip** and **Reset text** buttons. The **Publish review comments** section lists the approved comments with their final text. Decisions and edits are kept in the browser's local storage for that report.

Posting goes through the publish service, a long-running local helper that posts approved comments for any report under its reports directory. It is started once (see the repository README for a systemd unit), not per report:

```sh
python3 scripts/publish_server.py --target work.bitbucket
```

- `--target`: required `<env>.<section>` in the shared credentials file holding `email` (the Atlassian account email) and `api_token` (a Bitbucket API token with the `read:pullrequest:bitbucket` and `write:pullrequest:bitbucket` scopes). The helper reads them itself; never look for, open or print that file. If it reports the file, section or key missing, tell the user the exact message.
- `--port`: local port (default `3902`). The service listens on `127.0.0.1` only.
- `--reports-dir`: only reports under this directory can be published (default `~/.local/state`, the directory the local file server serves).
- `--allow-origin`: origin allowed to call the service, repeatable (default `http://localhost:3901` and `http://127.0.0.1:3901`, the local file server).
- `--dry-run`: accept requests and simulate posting without credentials or Bitbucket calls.

When the report is opened through the local file server and the service answers, the page shows **Post to Bitbucket**. After a confirmation, the service posts each approved comment as an inline comment on its pull request (`pull_requests[].url` must be a `https://bitbucket.org/<workspace>/<repo>/pull-requests/<id>` URL), on `location.file` at `location.line` in the new version of the file, with the edited text. File, line and pull request always come from the report on disk; the page only sends which findings to post and their text. Posted comments are recorded in `<report>.published.json` next to the report and are never posted twice; reopening the report shows them as posted, with links. Per-comment Bitbucket errors (for example a line outside the diff) are shown on the finding.

Opened as a plain file (`file://`), or when the service is not running, the report cannot post. It instead offers **Copy publish request** (a prompt plus JSON to paste into Claude, so the reviewer agent posts the comments through the Bitbucket MCP) and **Download JSON**. The JSON is `{ "ticket", "review_title", "reviewed_at", "approved_at", "comments": [{ "finding_id", "title", "severity", "category", "pull_request": { "ref", "repo", "id", "url" }, "file", "line", "line_end", "body", "edited" }] }`.

## Bounds

- Always generate the HTML through `scripts/render_review.py`; write structured JSON rather than raw HTML.
- Every text field is HTML-escaped automatically, and every `url` must be `http://` or `https://`.
- The publish service answers only requests from its allowed origins (never `null`, so `file://` pages and sandboxed frames are refused) that carry the `X-Review-Publish` header, only for reports inside its reports directory, and only for findings present in that report.
- The rendered HTML is self-contained (embedded CSS and client-side filter controls, print-ready via `@media print`) with no runtime dependencies.
