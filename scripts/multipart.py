"""Bounded storage for one verified submission, using its ordinary RUN JSON path."""
from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Callable, Iterable
from pathlib import Path
import re

from scripts.model import MAX_FILE_BYTES, Invalid, fail, parse_data
from scripts.verified_admission import verdicts, verified

PART = re.compile(r'(input-artefacts/RUN-[0-9a-f]{32})\.part-[0-9]{2}')
MANIFEST = re.compile(r'input-artefacts/RUN-[0-9a-f]{32}\.json')
SHA256 = re.compile(r'[0-9a-f]{64}')
MAX_PARTS = 4


def part_owner(path: str) -> str | None:
    match = PART.fullmatch(path)
    return match[1] + '.json' if match else None


def part_path(manifest: str, index: int) -> str:
    return f'{manifest.removesuffix(".json")}.part-{index:02d}'


def part_paths(manifest: str, count: int) -> set[str]:
    fail(2 <= count <= MAX_PARTS, 'A multipart contribution needs 2 to 4 parts')
    return {part_path(manifest, index) for index in range(1, count + 1)}


def multipart_parts(paths: Iterable[str]) -> dict[str, set[str]]:
    runs: dict[str, set[str]] = {}
    for path in paths:
        if (owner := part_owner(path)) is not None:
            runs.setdefault(owner, set()).add(path)
    return runs


def checksum(value: object) -> bool:
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def read_multipart(relative: str, manifest: dict, parts: set[str], read_part: Callable[[str], bytes]) -> dict:
    """Decode a manifest using a reader that returns bounded bytes for each part file."""
    fail(MANIFEST.fullmatch(relative) is not None and
         set(manifest) == {'multipart_version', 'sha256', 'parts'} and
         type(manifest['multipart_version']) is int and manifest['multipart_version'] == 1 and
         checksum(manifest['sha256']) and isinstance(manifest['parts'], list),
         f'{relative}: invalid multipart manifest')
    checksums = manifest['parts']
    fail(parts == part_paths(relative, len(checksums)), f'{relative}: missing or unexpected multipart files')
    raw = bytearray()
    for part, expected in zip(sorted(parts), checksums):
        fail(checksum(expected), f'{relative}: invalid multipart checksum')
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
    fail(submission.get('id') == Path(relative).stem, f'{relative}: multipart run ID does not match filename')
    fail(verified(submission), f'{relative}: multipart requires a verified source_material contribution')
    verdicts(submission)
    return submission
