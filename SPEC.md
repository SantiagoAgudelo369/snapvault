# Inbox protocol (version 1)

Clients commit captures to their own repository under
`inbox/<YYYYMMDDTHHMMSSZ>-<8 lowercase hex id>/`. The timestamp is UTC and
must match `created_at` at second precision. Generate a random eight-digit
hexadecimal ID and check for collisions against existing captures and
`.snapvault/processed/<id>.json`. IDs are unique across the repository's
lifetime, including after deletion. A retry must reuse the original ID and
payload.

Each directory contains `capture.json` (UTF-8 JSON), zero or more attachments
and an empty file named `READY`. Commit the manifest and all attachments
before publishing READY, or include them in the same atomic commit. Never
publish READY before all content is present. After READY, treat the payload
as immutable.

Example manifest:

```json
{
  "schema_version": 1,
  "id": "a1b2c3d4",
  "created_at": "2026-01-01T12:30:00Z",
  "client": {"name": "Share client", "version": "1.0", "platform": "android"},
  "kind": "url",
  "url": "https://example.com/article",
  "note": "Read later",
  "source_app": "Browser",
  "files": []
}
```

The canonical machine-readable shape is [capture.schema.json](spec/capture.schema.json).
The required fields are schema_version (integer 1), id, created_at, client
(name, version and platform, all nonempty strings), kind and files.
Kind is url, text or file. URL captures require an HTTP(S) url, text captures
require text, and file captures require at least one attachment. The optional
note is the user's reason for capturing. Optional source_app identifies the
sharing application. Optional fields are strings when present.

Symbolic links are never followed: a symlinked inbox, capture directory,
manifest, READY or attachment is rejected. Names must not contain control
characters, must be at most 255 UTF-8 bytes and are unique ignoring case; this
uniqueness is extra validation that the JSON Schema cannot express.

Each files entry contains name (unique basename in the capture directory),
mime (nonempty MIME type), size (byte count), sha256 (lowercase hexadecimal
SHA-256 of the exact bytes). Names must avoid directory separators and the
reserved names capture.json, READY and ERROR.md. Any capture kind may include
attachments. The default maximum is 25 MB (25,000,000 bytes) per file,
configurable via max_file_mb. A capture may carry at most 100 attachments
(max_attachments) and 200 MB (200,000,000 bytes) of attachments in total
(max_capture_mb); a capture over either limit fails. The processor checks
sizes and hashes.

The action processes only directories containing READY. It creates a Markdown
note and copies attachments into the configured attachment directory under the
capture ID. A committed completion record in .snapvault/processed prevents
duplicate notes even if an ID is submitted again with identical content. Keep
these records. They store a digest of the manifest, so a capture that reuses a
processed ID with different content fails with ERROR.md and stays in inbox
instead of being deleted; resubmit it under a new ID. Completion and pending
records must contain a valid matching manifest digest to allow recovery or
cleanup. Missing, invalid or unreadable digests cause processing to fail.
For records created before user-content completeness was recorded, the
processor checks that the existing note contains the full rendered user
content before allowing cleanup. On
success the original capture directory is deleted by default, or moved to
processed/ when after_process is move. On failure the capture stays in inbox
with ERROR.md describing the error. Correct the failed payload or environment
and dispatch processing again. An unchanged failure already recorded in ERROR.md
produces a warning on subsequent runs while other captures are processed.
A changed payload or error is reported as a new failure. Removing ERROR.md
resets the failure report. Processing retries ready captures on each run.
A dry run previews outcomes without writing.
User-authored text in a text capture and the optional note are rendered in
full up to the 1 MB (1,000,000-byte) manifest limit, with the usual
Markdown escaping and unsafe-character sanitization. Custom templates must
include `{{body}}` (or `{{body_yaml}}`) for nonempty text captures and
`{{user_note}}` (or `{{user_note_yaml}}`) for nonempty notes. If a required
field is missing, processing fails and retains the capture. Extracted remote
content may be truncated to meet rendering budgets, with a truncation notice
in the output. User content may make the rendered note exceed 4 MB.
`snapvault new --url URL | --text TEXT [--title T] [--repo-root DIR]` writes a
validated, READY capture to the inbox and prints its path; `--title` is stored
as the optional `note`. Processing prints each created note's path, or a short
message when the inbox holds no READY capture. Both commands require the
repository root directory to exist.

The default filename pattern is `{date}-{slug}.md`, for example
`2026-01-01-markdown.md`. The date is the UTC capture date (YYYY-MM-DD).
The slug is the title converted to lowercase ASCII letters, digits and
hyphens, limited to 80 bytes, or the capture ID if empty. Accents are removed
and letters such as `ı`, `ł`, `ø` and `ß` become `i`, `l`, `o` and `ss`. Custom patterns
may use {id}, {date}, {slug}, {title} (sanitized), and {source_type}.
A collision adds `-<id>` before .md while respecting the filename byte
limit. A second collision is an error. Paths in configuration are
repository-relative.

Extraction failures that allow a fallback note produce a short, safe
warning in the action log and the note frontmatter. The fallback title
uses the URL host and a shortened path component. The default HTTP
User-Agent is `snapvault/<version> (+https://github.com/bilalfarukozdemir/snapvault)`
(version is dev when package metadata is unavailable). It can be overridden
with the user_agent configuration field.
