#!/usr/bin/env python3
"""Build disposable knowledge views from a pinned, structurally closed Git revision."""
from __future__ import annotations

import argparse
import hashlib
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.model import (
    CANONICAL_ROOTS, DATA_ROOTS, MAX_FILE_BYTES, Invalid, digest, family,
    CLOSURES, admitted_input_path, indexes, load_state, provenance_items, safe_relative, validate_state,
)
from scripts.multipart import multipart_parts
from scripts.studies import named_studies
from scripts.temporal import point

ROOT = Path(__file__).resolve().parent.parent
FORMAT_VERSION = '1.0'
MULTIPART_FORMAT_VERSION = '1.2'
# Submissions kept by reference to the pinned Git objects: for readers that hold the repository.
PINNED_FORMAT_VERSION = '1.3'
PINNED = '$pinned'
# What readers select runs by; any other field is read from the submission itself.
SUBMISSION_FIELDS = ('id', 'input_method', 'created_at', 'researcher', 'parent_run_id', 'brief')
# Fields provenance selection reads from any record, kept whenever a submission holds them.
SELECTION_FIELDS = ('model_operations', 'follow_up_gaps', 'deferred', 'submission_id',
                    'touched_files', 'claim_ids', 'status')
COMPILER_VERSION = '1.12.0'
EDITION_FORMATS = {FORMAT_VERSION: '1.4', MULTIPART_FORMAT_VERSION: '1.5', PINNED_FORMAT_VERSION: '1.6'}


def json_bytes(value: object) -> bytes:
    """The package encoding: sorted keys, UTF-8, two-space indent, final newline."""
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False,
                       allow_nan=False) + '\n').encode('utf-8')


def sha256(contents: bytes) -> str:
    return hashlib.sha256(contents).hexdigest()


def git_environment() -> dict[str, str]:
    # Block transports even on Git versions predating GIT_NO_LAZY_FETCH.
    return {**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': '', 'GIT_TERMINAL_PROMPT': '0'}


def git(repo: Path, *args: str) -> bytes:
    result = subprocess.run(['git', '--no-replace-objects', '-C', str(repo), *args],
                            capture_output=True, env=git_environment())
    if result.returncode:
        raise Invalid(result.stderr.decode('utf-8', errors='replace').strip())
    return result.stdout


class ObjectReader:
    """Local blobs through one `git cat-file --batch`, under the same no-fetch, no-replace rules.

    Each request is answered before the next is written, so neither pipe can fill and block.
    """

    def __init__(self, repo: Path):
        self.process = subprocess.Popen(
            ['git', '--no-replace-objects', '-C', str(repo), 'cat-file', '--batch'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=git_environment())

    def read(self, oid: str, path: str) -> bytes:
        self.process.stdin.write(oid.encode('ascii') + b'\n')
        self.process.stdin.flush()
        header = self.process.stdout.readline().split()
        if len(header) != 3 or header[0].decode('ascii', errors='replace') != oid or header[1] != b'blob':
            raise Invalid(f'Missing local Git object: {path}')
        size = int(header[2])
        contents = self.process.stdout.read(size)
        if len(contents) != size or self.process.stdout.read(1) != b'\n':
            raise Invalid(f'Incomplete local Git object: {path}')
        return contents

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.process.stdin.close()
        self.process.stdout.close()
        self.process.wait()


def knowledge_revision(repo: Path, revision: str, known_at: str) -> str:
    """Select first-parent history by recorded Git committer time, never source date."""
    kind, at = point(known_at)
    if kind != 'instant':
        raise Invalid('Knowledge time requires a full timestamp with timezone')
    elapsed = at - datetime(1970, 1, 1, tzinfo=timezone.utc)
    cutoff = elapsed.days * 86400 + elapsed.seconds
    commit = git(repo, 'rev-parse', '--verify', '--end-of-options', revision + '^{commit}').decode().strip()
    history = git(repo, 'log', '--first-parent', '--format=%H %ct', commit).decode().splitlines()
    for line in history:
        candidate, recorded_time = line.split()
        if int(recorded_time) <= cutoff:
            return candidate
    raise Invalid('No local first-parent revision is recorded by the requested knowledge time')


def snapshot(repo: Path, revision: str, destination: Path) -> tuple[str, dict[str, str]]:
    """Read Git objects only; never check out or execute code from the revision."""
    commit = git(repo, 'rev-parse', '--verify', '--end-of-options',
                 revision + '^{commit}').decode().strip()
    entries = git(repo, 'ls-tree', '-r', '-l', '-z', '--full-tree', commit,
                  '--', *DATA_ROOTS)
    hashes = {}
    with ObjectReader(repo) as objects:
        for entry in entries.split(b'\0'):
            snapshot_file(entry, objects, destination, hashes)
    return commit, hashes


def snapshot_file(entry: bytes, objects: ObjectReader, destination: Path, hashes: dict[str, str]) -> None:
    """Check one `ls-tree -l` entry, then write its blob into the snapshot and record its hash."""
    if not entry:
        return
    metadata, raw_path = entry.split(b'\t', 1)
    mode, kind, oid, size = metadata.split()
    path = raw_path.decode('utf-8')
    if kind != b'blob' or mode not in (b'100644', b'100755'):
        raise Invalid(f'Only regular data files are accepted: {path}')
    if not safe_relative(path):
        raise Invalid(f'Unsafe data path: {path}')
    if Path(path).name in ('.gitkeep', 'README.md'):
        return
    if not size.isdigit():
        raise Invalid(f'Missing local Git object: {path}')
    if int(size) > MAX_FILE_BYTES:
        raise Invalid(f'File exceeds the 10 MiB contribution limit: {path}')
    contents = objects.read(oid.decode(), path)
    target = destination / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(contents)
    hashes[path] = sha256(contents)


def submission_reference(record: dict, input_hash: str) -> dict:
    """A submission's selection fields and its pinned input hash; readers load the rest from Git."""
    stub = {key: record[key] for key in SUBMISSION_FIELDS + SELECTION_FIELDS if key in record}
    stub[PINNED] = {'sha256': input_hash, 'keys': sorted(record)}
    return stub


def input_key(path: str, run_id: str) -> str:
    """Keep legacy run keys and distinguish the inputs admitted under each edition."""
    return f'{run_id}/{Path(path).stem}' if family(path) == 'edition' else run_id


def pinned_index(state: dict[str, dict], claims: dict[str, dict], reference_pointers=()) -> dict:
    """Derived reads that need every full submission, worked out once while the build holds them.

    Each named submission JSON pointer is resolved for every run, so a reader selecting runs by an
    external reference at that pointer needs no submission. Other pointers read the submissions.
    """
    from scripts.research_state import pointer
    from scripts.uncertainty_review import reviewed_claims, supplied_assessments

    def canonical(value):  # As a reader holds a packaged record: its sorted encoding, read back.
        return json.loads(json_bytes(value))

    provenance = {path: record for path, record in state.items() if family(path) not in CANONICAL_ROOTS}
    references = {}
    for path_pointer in reference_pointers:
        values = references[path_pointer] = {}
        for receipt_path, receipt in provenance_items(provenance):
            if family(receipt_path) not in CLOSURES:
                continue
            path = admitted_input_path(receipt)
            record = provenance[path]
            try:
                value = pointer(record, path_pointer)
            except (KeyError, IndexError, ValueError, TypeError):
                continue
            if isinstance(value, str):
                values[input_key(path, record['id'])] = value
    return {'supplied_assessments': supplied_assessments(provenance, canonical(claims), canonical),
            'reviewed_claims': {cid: sorted(runs) for cid, runs in reviewed_claims(indexes(state)).items()},
            'references': references}


def projection(state: dict[str, dict], multipart_files: dict[str, str] | None = None, *,
               input_files: dict[str, str] | None = None, reference_pointers=()) -> dict:
    """Preserve canonical fields and provenance; derive only explicit reverse links.

    With `input_files`, the package is pinned: each submission is kept by reference to its
    input hash, and readers load it from the pinned revision in their repository.
    """
    idx = indexes(state)
    records = {group: idx.get(group, {}) for group in CANONICAL_ROOTS}
    if 'edition' not in idx:
        records.pop('studies')
    reverse = {
        'sources': {sid: {'evidence_ids': []} for sid in records['sources']},
        'evidence': {eid: {'claim_ids': [], 'connector_ids': []}
                     for eid in records['evidence']},
        'claims': {cid: {'incoming_connector_ids': [], 'outgoing_connector_ids': [],
                         'premise_evidence_ids': [], 'question_ids': []}
                   for cid in records['claims']},
    }
    if 'studies' in records:
        reverse['studies'] = {sid: {'claim_ids': []} for sid in records['studies']}
    for cid, claim in records['claims'].items():
        for sid in named_studies(claim) or ():
            reverse['studies'][sid]['claim_ids'].append(cid)
        for eid in claim['evidence_ids']:
            reverse['evidence'][eid]['claim_ids'].append(cid)
    for eid, evidence in records['evidence'].items():
        for sid in evidence['source_ids']:
            reverse['sources'][sid]['evidence_ids'].append(eid)
        for cid in evidence['premise_claim_ids']:
            reverse['claims'][cid]['premise_evidence_ids'].append(eid)
    for rid, connector in records['graph'].items():
        reverse['claims'][connector['from']]['outgoing_connector_ids'].append(rid)
        reverse['claims'][connector['to']]['incoming_connector_ids'].append(rid)
        for eid in connector['evidence_ids']:
            reverse['evidence'][eid]['connector_ids'].append(rid)
    for qid, question in records['questions'].items():
        for cid in question['claim_ids']:
            reverse['claims'][cid]['question_ids'].append(qid)
    for group in reverse.values():
        for record in group.values():
            for key, values in record.items():
                record[key] = sorted(set(values))
    result: dict = {
        'format_version': FORMAT_VERSION,
        'derived': True,
        'records': records,
        'record_paths': {record['id']: path for path, record in state.items()
                         if family(path) in CANONICAL_ROOTS},
        'reverse_links': reverse,
        'provenance': {path: record for path, record in state.items()
                       if family(path) not in CANONICAL_ROOTS},
    }
    if input_files is not None:
        result['format_version'] = PINNED_FORMAT_VERSION
        result['pinned'] = pinned_index(state, records['claims'], reference_pointers)
        result['provenance'] = {path: submission_reference(record, input_files[path])
                                if family(path) in ('submission', 'edition') else record
                                for path, record in result['provenance'].items()}
    elif multipart_files:
        result['format_version'] = MULTIPART_FORMAT_VERSION
        result['multipart_files'] = multipart_files
    if 'edition' in idx:
        result['format_version'] = EDITION_FORMATS[result['format_version']]
    return result


def compile_revision(repo: Path, revision: str, *, known_at: str | None = None,
                     provenance: str = 'inline', reference_pointers=(), research_index=False) -> dict[str, bytes]:
    """Return versioned package bytes after the existing closure gate passes.

    `provenance='pinned'` keeps each submission by reference to its pinned input hash instead of
    inline; the closure gate and every other record are the same. `reference_pointers` names the
    submission JSON pointers a pinned package resolves for every run at build time.

    Validation uses this installed compiler and its schemas, not code in the
    selected revision. The manifest fingerprints both data and validation policy.
    Structural closure does not establish independent semantic approval.
    """
    if research_index and provenance != 'pinned':
        raise Invalid('The research index needs a pinned package')
    if provenance not in ('inline', 'pinned'):
        raise Invalid('Provenance must be inline or pinned')
    reference_pointers = tuple(dict.fromkeys(reference_pointers))
    if reference_pointers and provenance != 'pinned':
        raise Invalid('Reference pointers are resolved only for a pinned package')
    for path_pointer in reference_pointers:
        from scripts.research_state import pointer
        try:
            pointer({}, path_pointer)
        except KeyError:
            pass
        except (ValueError, IndexError, TypeError) as error:
            raise Invalid('Invalid submission reference pointer') from error
    if known_at is not None:
        revision = knowledge_revision(repo, revision, known_at)
    with tempfile.TemporaryDirectory(prefix='resolvent-snapshot-') as temporary:
        root = Path(temporary)
        commit, input_files = snapshot(repo, revision, root)
        state = load_state(root)
        counts = validate_state(state, ROOT, require_closure=True)
        multipart_files = {path: (root / path).read_bytes().decode('utf-8')
                           for run, parts in multipart_parts(input_files).items()
                           for path in (run, *parts)} if provenance == 'inline' else None
    projected = projection(state, multipart_files,
                           input_files=input_files if provenance == 'pinned' else None,
                           reference_pointers=reference_pointers)
    format_version = projected['format_version']
    knowledge = json_bytes(projected)
    policy_paths = ['scripts/model.py', 'scripts/model_operations.py', 'scripts/temporal.py', 'scripts/answers.py',
                    'scripts/signal_contract.py', 'scripts/uncertainty_review.py', 'scripts/multipart.py',
                    'scripts/verified_admission.py', 'scripts/build_knowledge.py', 'scripts/editions.py',
                    'scripts/envelopes.py', 'scripts/studies.py', 'scripts/worth.py', 'requirements.txt']
    policy_paths += sorted(path.relative_to(ROOT).as_posix()
                           for path in (ROOT / 'docs/schemas').glob('*.schema.json'))
    manifest = {
        'artifact_format': 'resolvent.knowledge',
        'artifact_format_version': format_version,
        'schema_version': format_version,
        'compiler_version': COMPILER_VERSION,
        'derived': True,
        'source_revision': commit,
        'input_files': input_files,
        'input_tree_sha256': digest(input_files),
        'validation': {
            'structural_validation': 'passed',
            'require_closure': True,
            'semantic_review': 'not established by compilation',
            'records': counts,
            'policy_files': {path: sha256((ROOT / path).read_bytes())
                             for path in policy_paths},
            'dependencies': {name: version(name) for name in ('PyYAML', 'jsonschema')},
        },
        'artifacts': {'knowledge.json': {'sha256': sha256(knowledge),
                                         'bytes': len(knowledge)}},
    }
    artifacts = {'knowledge.json': knowledge}
    if research_index:
        from scripts.research_index import ARTIFACT, HEADER, compile_index, header_bytes
        header, data = compile_index(projected, manifest)
        manifest['research_index'] = header
        artifacts[ARTIFACT] = data
        artifacts[HEADER] = header_bytes(manifest)
    return {**artifacts, 'manifest.json': json_bytes(manifest)}


def build(repo: Path, revision: str, output: Path, *, known_at: str | None = None,
          provenance: str = 'inline', reference_pointers=(), research_index=False) -> dict:
    """Write a new package directory; refuse canonical or tracked output locations."""
    if output.exists() or output.is_symlink():
        raise Invalid('Build output must be a new directory')
    repository = Path(git(repo, 'rev-parse', '--show-toplevel').decode().strip()).resolve()
    output = output.resolve()
    if output.is_relative_to(repository):
        relative = output.relative_to(repository)
        if not relative.parts or relative.parts[0] != '.resolvent':
            raise Invalid('Build output inside the repository must be under .resolvent/')
    package = compile_revision(repository, revision, known_at=known_at, provenance=provenance,
                               reference_pointers=reference_pointers, research_index=research_index)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.knowledge-', dir=output.parent) as temporary:
        staged = Path(temporary) / 'package'
        staged.mkdir()
        for filename, contents in package.items():
            (staged / filename).write_bytes(contents)
        staged.rename(output)
    return json.loads(package['manifest.json'])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path('.'))
    parser.add_argument('--revision', required=True, help='Local Git commit/ref, resolved once')
    parser.add_argument('--known-at', help='Select first-parent revision by recorded Git committer timestamp')
    parser.add_argument('--output', type=Path, required=True, help='New directory under .resolvent/ or outside the repository')
    parser.add_argument('--provenance', choices=('inline', 'pinned'), default='inline',
                        help='pinned: keep submissions by reference for readers that hold this repository')
    parser.add_argument('--reference-pointer', action='append', default=[], dest='reference_pointers',
                        help='Pinned only: a submission JSON pointer to resolve for every run (repeatable)')
    parser.add_argument('--research-index', action='store_true',
                        help='Pinned only: build an authenticated index for scoped research-state reads')
    args = parser.parse_args()
    try:
        manifest = build(args.repo, args.revision, args.output, known_at=args.known_at,
                         provenance=args.provenance, reference_pointers=args.reference_pointers,
                         research_index=args.research_index)
    except (Invalid, OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f'FAIL: {exc}\n')
    result = {'source_revision': manifest['source_revision'],
              'input_tree_sha256': manifest['input_tree_sha256'],
              'manifest_sha256': sha256(json_bytes(manifest))}
    if args.research_index:
        from scripts.research_index import header_bytes
        result['research_index_sha256'] = sha256(header_bytes(manifest))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
