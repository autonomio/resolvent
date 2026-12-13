"""Bounded storage for one verified submission, at its ordinary RUN JSON path or at its edition copy's path."""
from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Callable, Iterable
from pathlib import Path
import re

from scripts.model import MAX_FILE_BYTES, Invalid, fail, parse_data
from scripts.verified_admission import verdicts, verified

SENT = r'input-artefacts/(?:RUN-[0-9a-f]{32}|editions/RUN-[0-9a-f]{32}/[1-9][0-9]*)'
PART = re.compile(rf'({SENT})\.part-[0-9]{{2}}')
MANIFEST = re.compile(rf'{SENT}\.json')
SHA256 = re.compile(r'[0-9a-f]{64}')
MAX_PARTS = 99  # The highest index in the two-digit part filename format.


def part_owner(path: str) -> str | None:
    match = PART.fullmatch(path)
    return match[1] + '.json' if match else None


def part_path(manifest: str, index: int) -> str:
    return f'{manifest.removesuffix(".json")}.part-{index:02d}'


def multipart_parts(paths: Iterable[str]) -> dict[str, set[str]]:
    runs: dict[str, set[str]] = {}
    for path in paths:
        if (owner := part_owner(path)) is not None:
            runs.setdefault(owner, set()).add(path)
    return runs


def checksum(value: object) -> bool:
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def manifest_parts(relative: str, manifest: dict) -> dict[str, str]:
    """Return the manifest's required part paths and decoded checksums in order."""
    fail(MANIFEST.fullmatch(relative) is not None and
         set(manifest) == {'multipart_version', 'sha256', 'parts'} and
         type(manifest['multipart_version']) is int and manifest['multipart_version'] == 1 and
         checksum(manifest['sha256']) and isinstance(manifest['parts'], list),
         f'{relative}: invalid multipart manifest')
    checksums = manifest['parts']
    fail(2 <= len(checksums) <= MAX_PARTS, f'A multipart contribution needs 2 to {MAX_PARTS} parts')
    fail(all(checksum(value) for value in checksums), f'{relative}: invalid multipart checksum')
    return {part_path(relative, index): value for index, value in enumerate(checksums, 1)}


def read_multipart(relative: str, manifest: dict, parts: set[str], read_part: Callable[[str], bytes]) -> dict:
    """Decode a manifest using a reader that returns bounded bytes for each part file."""
    checksums = manifest_parts(relative, manifest)
    fail(parts == checksums.keys(), f'{relative}: missing or unexpected multipart files')
    raw = bytearray()
    for part, expected in checksums.items():
        encoded = read_part(part)
        fail(len(encoded) <= MAX_FILE_BYTES, f'File exceeds the 10 MiB contribution limit: {part}')
        try:
            chunk = base64.b64decode(encoded, validate=True)
        except binascii.Error as exc:
            raise Invalid(f'{part}: expected base64 without whitespace') from exc
        fail(bool(chunk) and hashlib.sha256(chunk).hexdigest() == expected, f'{part}: multipart checksum mismatch')
        raw.extend(chunk)
    fail(len(raw) > MAX_FILE_BYTES, f'{relative}: multipart payload must exceed 10 MiB')
    fail(hashlib.sha256(raw).hexdigest() == manifest['sha256'], f'{relative}: multipart payload checksum mismatch')
    submission = parse_data(raw.decode('utf-8'), Path(relative))
    run = Path(relative).parent.name if relative.startswith('input-artefacts/editions/') else Path(relative).stem
    fail(submission.get('id') == run, f'{relative}: multipart run ID does not match filename')
    fail(verified(submission), f'{relative}: multipart requires a verified source_material contribution')
    verdicts(submission)
    return submission
