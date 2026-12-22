import contextlib
import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import yaml

from snapvault.extractors import extract
from snapvault.models import Context, default_user_agent
from snapvault.render import (
    BLOCK_LIMIT,
    OUTPUT_LIMIT,
    TRUNCATED,
    Link,
    Paragraph,
    attachment_link,
    break_templates,
    clean_text,
    escape_text,
    one_line,
    render_blocks,
)
from snapvault.sanitize import yaml_value

DEFAULTS = {
    "notes_dir": "notes",
    "attachments_dir": "notes/attachments",
    "template": "templates/default.md",
    "filename_pattern": "{date}-{slug}.md",
    "user_agent": default_user_agent(),
    "after_process": "delete",
    "max_file_mb": 25,
    "max_capture_mb": 200,
    "max_attachments": 100,
    "embed_remote_images": False,
}

MANIFEST_LIMIT = 1_000_000
RESERVED_NAMES = {"capture.json", "ready", "error.md"}
FORBIDDEN_NAME = re.compile(r"[/\\\x00-\x1f\x7f]")
URL_PATTERN = re.compile(r"https?://(?:[^\s/?#@]+@)?(?:\[[0-9a-fA-F:.]+\]|[^\s/?#:@\[\]]+)(?::[0-9]+)?(?:[/?#]\S*)?")
PROTECTED_DIRS = {".git", ".github", ".snapvault", "inbox", "processed"}
SLUG_BYTES = 80
# Letters that Unicode does not decompose into an ASCII letter plus an accent.
SLUG_LETTERS = str.maketrans({
    "\u0131": "i", "\u00f8": "o", "\u00d8": "O", "\u0142": "l", "\u0141": "L",
    "\u0111": "d", "\u0110": "D", "\u00f0": "d", "\u00d0": "D", "\u00fe": "th", "\u00de": "Th",
    "\u00df": "ss", "\u1e9e": "SS", "\u00e6": "ae", "\u00c6": "AE", "\u0153": "oe", "\u0152": "OE",
})
NAME_BYTES = 255
# A template field alone on its line, with the blank line that separates it from its neighbour.
FIELD_LINE = re.compile(r"^\{\{(\w+)\}\}\n\n", re.MULTILINE)
LAST_FIELD_LINE = re.compile(r"\n\{\{(\w+)\}\}\n\Z")


def check_no_symlinks(root, path):
    """Raise if any existing component of path below root is a symbolic link."""
    root = Path(root)
    current = root
    for part in Path(path).relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Symbolic links are not allowed: {current.relative_to(root)}")


def inside(root, path):
    """Join path onto root, refusing escapes, absolute paths and symlinks."""
    root = Path(root)
    if not isinstance(path, (str, Path)) or Path(path).is_absolute():
        raise ValueError("Path must be a relative path")
    candidate = Path(os.path.normpath(root / path))
    if candidate == root or not candidate.is_relative_to(root):
        raise ValueError(f"Path must stay inside {root.name}")
    check_no_symlinks(root, candidate)
    return candidate


def make_dirs(root, path):
    check_no_symlinks(root, path)
    path.mkdir(parents=True, exist_ok=True)
    check_no_symlinks(root, path)


@contextlib.contextmanager
def open_regular(path):
    """Open an existing regular file for reading without following symlinks."""
    try:
        absolute = Path(path).absolute()
        with contextlib.ExitStack() as stack:
            directory = os.open(absolute.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, directory)
            for part in absolute.parts[1:-1]:
                directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                    dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(absolute.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory)
    except OSError as exc:
        raise ValueError(f"Missing or unsafe file: {Path(path).name}") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Not a regular file: {Path(path).name}")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as stream:
        yield stream


LOG_UNSAFE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def log_text(value):
    """Escape control characters so untrusted text cannot start a new log line.

    GitHub Actions reads workflow commands (::warning::, ::add-mask::, ...) from
    the start of a line, so a folder name containing a newline could forge one.
    """
    return LOG_UNSAFE.sub(lambda match: f"\\x{ord(match[0]):02x}", str(value))


def truncate_bytes(text, limit):
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def valid_name(name):
    return (
        isinstance(name, str) and bool(name) and name not in {".", ".."}
        and name.casefold() not in RESERVED_NAMES and not FORBIDDEN_NAME.search(name)
        and len(name.encode("utf-8")) <= NAME_BYTES
    )


def parse_limit(value, key="max_file_mb"):
    try:
        if isinstance(value, bool):
            raise InvalidOperation
        limit = Decimal(str(value)) * 1_000_000
    except InvalidOperation:
        raise ValueError(f"Invalid {key}") from None
    if not limit.is_finite() or limit <= 0:
        raise ValueError(f"Invalid {key}")
    return int(limit)


def parse_count(value, key):
    if type(value) is not int or value <= 0:
        raise ValueError(f"Invalid {key}")
    return value


def validate(folder, maximum, max_total=None, max_count=None):
    max_total = parse_limit(DEFAULTS["max_capture_mb"]) if max_total is None else max_total
    max_count = DEFAULTS["max_attachments"] if max_count is None else max_count
    with open_regular(folder / "READY") as stream:
        if os.fstat(stream.fileno()).st_size:
            raise ValueError("Expected an empty READY file")
    with open_regular(folder / "capture.json") as stream:
        raw = stream.read(MANIFEST_LIMIT + 1)
    if len(raw) > MANIFEST_LIMIT:
        raise ValueError("capture.json is too large")
    capture = json.loads(raw.decode("utf-8"))
    if not isinstance(capture, dict):
        raise TypeError("capture.json must contain an object")
    if type(capture["schema_version"]) is not int or capture["schema_version"] != 1:
        raise ValueError("Unsupported schema version")
    identifier = capture["id"]
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{8}", identifier):
        raise ValueError("Invalid capture id")
    created = capture["created_at"]
    if not isinstance(created, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created):
        raise ValueError("created_at must be UTC ISO8601")
    timestamp = datetime.fromisoformat(created)
    if folder.name != timestamp.strftime("%Y%m%dT%H%M%SZ") + "-" + identifier:
        raise ValueError("Folder name does not match capture")
    client = capture["client"]
    if not isinstance(client, dict):
        raise TypeError("Invalid client")
    for key in ("name", "version", "platform"):
        if not isinstance(client[key], str) or not client[key]:
            raise ValueError(f"Invalid client {key}")
    for key in ("url", "text", "note", "source_app"):
        if key in capture and not isinstance(capture[key], str):
            raise ValueError(f"Invalid {key}")
    kind = capture["kind"]
    if kind not in {"url", "text", "file"}:
        raise ValueError("Invalid kind")
    if kind == "url" or "url" in capture:
        url = capture.get("url", "")
        if not URL_PATTERN.fullmatch(url) or not urlsplit(url).hostname:
            raise ValueError("Expected HTTP(S) URL")
    if kind == "text" and "text" not in capture:
        raise ValueError("Missing text")
    files = capture["files"]
    if not isinstance(files, list) or (kind == "file" and not files):
        raise ValueError("Invalid files list")
    if len(files) > max_count:
        raise ValueError(f"Too many attachments: {len(files)} (limit {max_count})")
    seen = set()
    total = 0
    for item in files:
        if not isinstance(item, dict):
            raise TypeError("Invalid attachment entry")
        name = item["name"]
        if not valid_name(name) or name.casefold() in seen:
            raise ValueError("Invalid or duplicate attachment name")
        seen.add(name.casefold())
        with open_regular(folder / name) as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > maximum:
                raise ValueError(f"Attachment exceeds size limit: {name}")
            total += size
            if total > max_total:
                raise ValueError(
                    f"Attachments exceed the total size limit of {max_total} bytes: {name}"
                )
            if type(item["size"]) is not int or size != item["size"]:
                raise ValueError(f"Attachment size mismatch: {name}")
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != item["sha256"]:
            raise ValueError(f"Attachment checksum mismatch: {name}")
        if not isinstance(item["mime"], str) or not item["mime"]:
            raise ValueError("Invalid attachment MIME type")
    return capture


def clean_metadata(value):
    if isinstance(value, dict):
        return {clean_metadata(str(key)): clean_metadata(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_metadata(item) for item in value]
    if isinstance(value, str):
        return break_templates(clean_text(value))
    return value


def render(template, capture, note, source, links, embed_remote_images=False):
    url = capture.get("url", "")
    attachments = "\n".join(markdown_link for markdown_link, _ in links)
    title = clean_text(note.title)[:300]
    metadata = clean_metadata(note.metadata)
    if len(yaml_value(metadata).encode("utf-8")) > BLOCK_LIMIT:
        metadata = {"truncated": True}
    is_text = capture.get("kind") == "text"
    values = {
        "id": capture["id"],
        "title": one_line(title),
        "created_at": capture["created_at"],
        "source_type": source,
        "platform": one_line(capture["client"]["platform"]),
        "url": render_blocks([Paragraph([Link(url, url)])]),
        "user_note": escape_text(capture.get("note", "")).strip(),
        "body": (escape_text(capture["text"]).strip() if is_text
                 else render_blocks(note.blocks, embed_remote_images)),
        "attachment_urls": json.dumps([target for _, target in links]),
        "attachments": attachments,
        "metadata": one_line(json.dumps(metadata, ensure_ascii=False, default=str)),
        "warnings": one_line(json.dumps(note.warnings)),
    }
    values["source_section"] = f"## Source\n\n{values['url']}" if url else ""
    values["files_section"] = f"## Files\n\n{attachments}" if links else ""
    values["obsidian_source_section"] = f"## Kaynak\n\n{values['url']}" if url else ""
    values["obsidian_files_section"] = f"## Dosyalar\n\n{attachments}" if links else ""
    raw = dict(values)
    raw.update({
        "title": title,
        "platform": capture["client"]["platform"],
        "url": url,
        "user_note": capture.get("note", ""),
        "body": capture["text"] if is_text else values["body"],
        "attachment_urls": [target for _, target in links],
        "metadata": metadata,
        "warnings": note.warnings,
    })
    values["obsidian_url_field"] = f"url: {yaml_value(clean_metadata(url))}\n" if url else ""
    values["obsidian_attachments_field"] = (
        f"ek_urller: {yaml_value(raw['attachment_urls'])}\n" if links else ""
    )
    raw["obsidian_url_field"] = values["obsidian_url_field"]
    raw["obsidian_attachments_field"] = values["obsidian_attachments_field"]

    fields = set(re.findall(r"\{\{(\w+)\}\}", template))
    # Leave no run of blank lines behind for fields that have nothing to show.
    for pattern in (LAST_FIELD_LINE, FIELD_LINE):
        template = pattern.sub(
            lambda match: "" if values.get(match[1]) == "" else match[0], template
        )

    def replace(match):
        name = match[1]
        if name.endswith("_yaml"):
            return yaml_value(clean_metadata(raw[name[:-5]]))
        return str(values[name])

    output = re.sub(r"\{\{(\w+)\}\}", replace, template)
    for field, content in (("body", capture.get("text") if is_text else None),
                           ("user_note", capture.get("note"))):
        if content and not fields.intersection({field, f"{field}_yaml"}):
            raise ValueError(f"Template must include {{{{{field}}}}} or {{{{{field}_yaml}}}} "
                             "to preserve user content")
    if not is_text and len(output.encode("utf-8")) > OUTPUT_LIMIT:
        # Repeat template substitution with a smaller body, preserving block boundaries.
        values["body"] = raw["body"] = TRUNCATED
        base = re.sub(r"\{\{(\w+)\}\}", replace, template)
        remaining = OUTPUT_LIMIT - len(base.encode("utf-8"))
        if remaining > len(TRUNCATED):
            values["body"] = raw["body"] = render_blocks(
                note.blocks, embed_remote_images, remaining
            )
            output = re.sub(r"\{\{(\w+)\}\}", replace, template)
        if len(output.encode("utf-8")) > OUTPUT_LIMIT:
            output = (base if capture.get("note") or len(base.encode("utf-8")) <= OUTPUT_LIMIT
                      else TRUNCATED)
    return output


def _atomic(path, root, fill, exclusive=False):
    """Write a file through a unique O_EXCL temporary file in the same directory."""
    check_no_symlinks(root, path.parent)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".snapvault-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            fill(stream)
        os.chmod(temporary, 0o644)
        if exclusive:
            try:
                os.link(temporary, path)
            except FileExistsError:
                raise ValueError(f"Note filename already exists: {path.name}") from None
        else:
            os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def atomic_write(path, content, root, exclusive=False):
    _atomic(path, root, lambda stream: stream.write(content.encode("utf-8")), exclusive)


def copy_regular(source, destination, root):
    def fill(stream):
        with open_regular(source) as handle:
            shutil.copyfileobj(handle, stream)
    _atomic(destination, root, fill, exclusive=True)


def cleanup(root, folder, mode):
    if mode == "move":
        destination = inside(root, Path("processed") / folder.name)
        make_dirs(root, destination.parent)
        if os.path.lexists(destination):
            # Already archived by an earlier run: the resubmitted copy is redundant.
            shutil.rmtree(folder)
            return
        (folder / "ERROR.md").unlink(missing_ok=True)
        folder.rename(destination)
    else:
        shutil.rmtree(folder)


@dataclass
class Settings:
    root: Path
    config: dict
    template: str
    notes: Path
    attachments: Path
    maximum: int
    dry_run: bool
    http: Any
    changes: set
    max_total: int | None = None
    max_count: int | None = None


def load_config(root):
    config = DEFAULTS.copy()
    config_path = root / "snapvault.yml"
    if config_path.exists():
        loaded = yaml.safe_load(inside(root, "snapvault.yml").read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ValueError("snapvault.yml must contain a mapping")
        config.update(loaded)
        for key in loaded.keys() - DEFAULTS.keys():
            similar = difflib.get_close_matches(str(key), DEFAULTS, 1)
            hint = f" (did you mean {similar[0]}?)" if similar else ""
            print(f"::warning::Unknown setting in snapvault.yml: {log_text(key)}{hint}")
    if type(config["embed_remote_images"]) is not bool:
        raise ValueError("Invalid embed_remote_images")
    if config["after_process"] not in {"delete", "move"}:
        raise ValueError("Invalid after_process")
    if not isinstance(config["filename_pattern"], str):
        raise TypeError("Invalid filename_pattern")
    agent = config["user_agent"]
    if not isinstance(agent, str) or not agent.strip() or not agent.isascii() or not agent.isprintable():
        raise ValueError("Invalid user_agent")
    for key in ("notes_dir", "attachments_dir"):
        relative = inside(root, config[key]).relative_to(root)
        if relative.parts[0] in PROTECTED_DIRS:
            raise ValueError(f"{key} must not be inside {relative.parts[0]}")
        config[key] = str(relative)
    return config


def read_pending(path, settings):
    try:
        with open_regular(path) as stream:
            record = json.load(stream)
        note = record["note"]
        digest = record.get("sha256")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"Unreadable pending record {path.name}; delete it to retry") from exc
    target = inside(settings.root, note)
    if not target.is_relative_to(settings.notes):
        raise ValueError("Pending record points outside the notes directory")
    files = record.get("files")
    if files is not None and (
        not isinstance(files, dict) or files.get(note) != digest
        or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
               for value in files.values())
    ):
        raise ValueError("Invalid pending output hashes")
    return target, digest, files


def file_digest(path):
    with open_regular(path) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def commit(settings, folder, capture, note, source, marker):
    root, identifier = settings.root, capture["id"]
    title = truncate_bytes(re.sub(r"[^\w-]+", "-", note.title).strip("-"), SLUG_BYTES)
    title = title.strip("-") or "capture"
    ascii_title = unicodedata.normalize("NFKD", note.title.translate(SLUG_LETTERS))
    ascii_title = ascii_title.encode("ascii", "ignore").decode()
    slug = truncate_bytes(re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-"), SLUG_BYTES)
    slug = slug.rstrip("-") or identifier
    filename = settings.config["filename_pattern"].format(
        id=identifier, title=title, slug=slug, date=capture["created_at"][:10], source_type=source
    )
    if any(len(part.encode("utf-8")) > NAME_BYTES for part in Path(filename).parts):
        raise ValueError("Generated note filename is too long")
    target = inside(settings.notes, filename)
    if target.suffix != ".md":
        raise ValueError("filename_pattern must produce a Markdown file")
    pending = marker.with_suffix(".pending")
    owned = False
    previous = None
    had_pending = os.path.lexists(pending)
    if had_pending:
        pending_record = require_capture_digest(pending, capture)
        target, recorded, previous = read_pending(pending, settings)
        if os.path.lexists(target):
            if recorded is None or file_digest(target) != recorded:
                raise ValueError("Note exists but is not owned by this capture")
            require_preserved_user_content(pending_record, capture, target)
            owned = True
    else:
        reserved = set()
        for record in marker.parent.glob("*.pending"):
            try:
                reserved.add(read_pending(record, settings)[0])
            except ValueError:
                continue
        if os.path.lexists(target) or target in reserved:
            suffix = f"-{identifier}.md"
            stem = truncate_bytes(target.stem, NAME_BYTES - len(suffix))
            target = inside(settings.notes, target.parent.relative_to(settings.notes) / (stem + suffix))
            if os.path.lexists(target) or target in reserved:
                raise ValueError("Note filename already exists or is reserved")
    links = []
    for item in capture["files"]:
        name = item["name"]
        destination = inside(settings.attachments, Path(identifier) / name)
        url = quote(os.path.relpath(destination, target.parent), safe="/")
        links.append((attachment_link(name, url, item["mime"].startswith("image/")), url))
    output = render(settings.template, capture, note, source, links,
                    settings.config["embed_remote_images"])
    if settings.dry_run:
        print(f"Would process {log_text(folder.name)} -> {log_text(target.relative_to(root))}")
        return
    entries = {str(target.relative_to(root)): (
        recorded if owned else hashlib.sha256(output.encode("utf-8")).hexdigest()
    )}
    copies = []
    for item in capture["files"]:
        destination = inside(settings.attachments, Path(identifier) / item["name"])
        relative = str(destination.relative_to(root))
        entries[relative] = item["sha256"]
        copies.append((folder / item["name"], destination))
        if os.path.lexists(destination) and (
            previous is None or previous.get(relative) != file_digest(destination)
        ):
            raise ValueError("Attachment exists but is not owned by this capture")
    if previous is not None and any(
        key != str(target.relative_to(root)) and entries.get(key) != digest
        for key, digest in previous.items()
    ):
        raise ValueError("Pending record does not match capture outputs")
    record = json.dumps({
        "note": str(target.relative_to(root)),
        "sha256": entries[str(target.relative_to(root))],
        "files": entries,
        "capture_sha256": capture_digest(capture),
        "user_content_complete": True,
    })
    created = []
    try:
        make_dirs(root, marker.parent)
        atomic_write(pending, record, root)
        for source_file, destination in copies:
            if not os.path.lexists(destination):
                make_dirs(root, destination.parent)
                copy_regular(source_file, destination, root)
                created.append(destination)
        if not owned:
            make_dirs(root, target.parent)
            atomic_write(target, output, root, exclusive=True)
            created.append(target)
        os.replace(pending, marker)
    except BaseException:
        for path in created:
            with contextlib.suppress(ValueError, FileNotFoundError):
                if file_digest(path) == entries[str(path.relative_to(root))]:
                    path.unlink()
        if not had_pending:
            pending.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            (settings.attachments / identifier).rmdir()
        raise
    settings.changes.update(created)
    settings.changes.add(marker)
    if had_pending:
        settings.changes.add(pending)
    return target


def capture_digest(capture):
    """Hash the whole manifest, which includes every attachment name, size and SHA-256."""
    canonical = json.dumps(capture, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def require_capture_digest(marker, capture):
    """Require explicit ownership of the complete manifest before recovery."""
    try:
        with open_regular(marker) as stream:
            record = json.load(stream)
            digest = record.get("capture_sha256")
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"Unreadable capture record {marker.name}") from exc
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"Missing or invalid capture digest in {marker.name}")
    if digest != capture_digest(capture):
        raise ValueError(
            f"Capture id {capture['id']} has a record with different content; "
            "submit it again with a new id"
        )
    return record


def require_preserved_user_content(record, capture, target):
    """Check notes written by older versions before allowing capture cleanup."""
    if record.get("user_content_complete") is True:
        return
    fields = [("user_note", capture.get("note", ""), capture.get("note", ""))]
    if capture["kind"] == "text":
        fields.append(("body", capture["text"], escape_text(capture["text"]).strip()))
    if not any(content for _, content, _ in fields):
        return
    with open_regular(target) as stream:
        output = stream.read().decode("utf-8")
    for field, content, raw in fields:
        if not content:
            continue
        escaped = escape_text(content).strip()
        if escaped not in output and yaml_value(clean_metadata(raw)) not in output:
            raise ValueError(f"Existing note is missing complete {field}; "
                             "preserving capture for recovery")


def cleanup_capture(settings, folder):
    files = [path for path in folder.rglob("*") if path.is_file() or path.is_symlink()]
    destination = settings.root / "processed" / folder.name
    moving = settings.config["after_process"] == "move" and not destination.exists()
    try:
        cleanup(settings.root, folder, settings.config["after_process"])
    finally:
        settings.changes.update(path for path in files if not os.path.lexists(path))
        if moving:
            settings.changes.update(
                destination / path.relative_to(folder) for path in files
                if os.path.lexists(destination / path.relative_to(folder))
            )


def handle(settings, folder):
    capture = validate(folder, settings.maximum, settings.max_total, settings.max_count)
    identifier = capture["id"]
    marker = inside(settings.root, Path(".snapvault/processed") / f"{identifier}.json")
    if os.path.lexists(marker):
        record = require_capture_digest(marker, capture)
        if record.get("user_content_complete") is not True:
            target, _, _ = read_pending(marker, settings)
            require_preserved_user_content(record, capture, target)
        if not settings.dry_run:
            cleanup_capture(settings, folder)
        return
    ctx = Context(folder, settings.http, user_agent=settings.config["user_agent"])
    note, source = extract(capture, ctx)
    if not isinstance(note.title, str) or not isinstance(note.blocks, list):
        raise TypeError("Extractor returned an invalid note")
    for warning in note.warnings:
        print(f"::warning::{log_text(warning)}")
    target = commit(settings, folder, capture, note, source, marker)
    if settings.dry_run:
        return
    cleanup_capture(settings, folder)
    print(f"Processed {log_text(folder.name)} -> {log_text(target.relative_to(settings.root))}")


def describe(exc):
    if isinstance(exc, KeyError):
        return f"Missing or invalid field {exc}"
    return str(exc) or exc.__class__.__name__


def error_report(settings, folder, message):
    # Keep the fingerprint stable across checkouts. Bound hashing by the same
    # payload limits as validation, including for malformed captures.
    entries = []
    remaining = settings.max_total + MANIFEST_LIMIT
    for path in sorted(folder.iterdir()):
        if path.name == "ERROR.md":
            continue
        try:
            with open_regular(path) as stream:
                size = os.fstat(stream.fileno()).st_size
                limit = MANIFEST_LIMIT if path.name == "capture.json" else settings.maximum
                digest = None
                if size <= min(limit, remaining):
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    remaining -= size
                entries.append((path.name, size, digest))
        except (OSError, ValueError):
            entries.append((path.name, None, None))
    fingerprint = hashlib.sha256(json.dumps(entries).encode()).hexdigest()
    return f"# Processing failed\n\n{one_line(message)}\n\n<!-- capture: {fingerprint} -->\n"


def report_error(settings, folder, message):
    """Return whether this failure has already been reported."""
    path = folder / "ERROR.md"
    try:
        content = error_report(settings, folder, message)
        try:
            with open_regular(path) as stream:
                previous = stream.read(len(content.encode("utf-8")) + 1)
            if previous == content.encode("utf-8"):
                return True
        except (OSError, ValueError):
            pass
        atomic_write(path, content, settings.root)
        settings.changes.add(path)
    except Exception as exc:  # noqa: BLE001 - never let reporting stop other captures
        print(f"Could not write ERROR.md for {log_text(folder.name)}: {log_text(exc)}")
    return False


def process(root, dry_run=False, http=None, changes=None):
    root = Path(root).resolve()
    if not root.is_dir():
        print(f"Invalid --repo-root: directory does not exist: {log_text(root)}")
        return 1
    config = load_config(root)
    template = inside(root, config["template"]).read_text(encoding="utf-8")
    settings = Settings(
        root, config, template, inside(root, config["notes_dir"]),
        inside(root, config["attachments_dir"]), parse_limit(config["max_file_mb"]),
        dry_run, http, set() if changes is None else changes,
        parse_limit(config["max_capture_mb"], "max_capture_mb"),
        parse_count(config["max_attachments"], "max_attachments"),
    )
    inbox = root / "inbox"
    if inbox.is_symlink() or (inbox.exists() and not inbox.is_dir()):
        print("Failed inbox: inbox must be a regular directory, not a symbolic link")
        return 1
    folders = sorted(inbox.iterdir()) if inbox.is_dir() else []
    if not any(folder.is_symlink() or os.path.lexists(folder / "READY") for folder in folders):
        print("Nothing to process: the inbox has no READY captures.")
        return 0
    failures = 0
    for folder in folders:
        if folder.is_symlink():
            failures += 1
            print(f"Failed {log_text(folder.name)}: symbolic links are not allowed in the inbox")
            continue
        if not folder.is_dir() or not os.path.lexists(folder / "READY"):
            continue
        try:
            handle(settings, folder)
        except Exception as exc:  # noqa: BLE001 - isolate failures per capture
            message = describe(exc)
            if not dry_run and report_error(settings, folder, message):
                print(f"::warning::{log_text(folder.name)}: {log_text(message)}")
            else:
                failures += 1
                print(f"Failed {log_text(folder.name)}: {log_text(message)}")
    return failures
