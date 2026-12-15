"""Authenticated, keyed reads for research-state from a closed pinned build."""
from collections import defaultdict
from functools import cache
import io
import json
import re
from pathlib import Path

from scripts.build_knowledge import json_bytes, sha256
from scripts.model import CANONICAL_ROOTS, CLOSURES, Invalid, family, provenance_items
from scripts.model_context import claim_graph_links, source_ancestors
from scripts.model_operations import current_assessments, equivalence_groups, model_digest, operation_records
from scripts.multipart import multipart_parts
from scripts.query_knowledge import claim_assessment, read_json
from scripts.studies import below_floor, counted_claims

HEADER = 'research-index.json'
ARTIFACT = 'research-index.data'


def key(*parts):
    return sha256(json_bytes(parts))


class IndexWriter:
    """Pack keyed JSON values and a radix index in one file. Each range authenticates its children."""

    def __init__(self):
        self.data = io.BytesIO()
        self.rows = {}

    def write(self, value):
        raw = json_bytes(value)
        offset = self.data.tell()
        self.data.write(raw)
        return offset, len(raw), sha256(raw)

    def put(self, value, *parts):
        self.rows[key(*parts)] = self.write(value)

    def tree(self, rows, depth=0):
        if len(rows) == 1:
            address, location = next(iter(rows.items()))
            return self.write({'key': address, 'value': location})
        children = defaultdict(dict)
        for address, location in rows.items():
            children[address[depth]][address] = location
        return self.write({'children': {prefix: self.tree(members, depth + 1)
                                        for prefix, members in children.items()}})


def header_bytes(manifest):
    return json_bytes(dict(manifest['research_index'], manifest_sha256=sha256(json_bytes(manifest))))


def compile_index(projected, manifest):
    """Build the index after closure validation, without expanding any producer payload."""
    writer = IndexWriter()
    records = dict(projected['records'])
    paths = projected['record_paths']
    provenance = projected['provenance']
    inputs = manifest['input_files']
    parts = multipart_parts(inputs)
    state = {paths[identity]: record for group in records.values() for identity, record in group.items()}
    state.update(provenance)
    operations = operation_records(state)
    groups = equivalence_groups(state, ops=operations)
    active = current_assessments(operations)
    supplied = projected['pinned']['supplied_assessments']
    records['claims'], held = counted_claims(records['claims'], records.get('studies', {}))
    below = below_floor(records['claims'], records.get('studies', {}))

    @cache
    def assessment(group_id):
        return claim_assessment(groups[group_id], records['claims'], active, supplied, 100, 0, held, below)

    related, by_run = defaultdict(set), defaultdict(list)
    for path, record in provenance_items(provenance):
        kind = family(path)
        if kind in ('submission', 'edition'):
            by_run[record['id']].append(path)
        if 'submission_id' in record:
            by_run[record['submission_id']].append(path)
        if kind in (*CLOSURES, 'maintenance'):
            for touched in record['touched_files']:
                if family(touched) in CANONICAL_ROOTS:
                    related[Path(touched).stem].add(path)
        if kind == 'maintenance':
            for identity in record['claim_ids']:
                related[identity].add(path)
        for op in record.get('model_operations', []):
            for identity in op['subject_ids']:
                related[identity].add(path)
        writer.put({'record': record, 'sha256': inputs[path],
                    'parts': {part: inputs[part] for part in sorted(parts.get(path, ()))}},
                   'provenance', path)
    for rid, locations in by_run.items():
        writer.put(sorted(locations), 'run', rid)
    for kind, members in records.items():
        for identity, record in members.items():
            reverse = projected['reverse_links'].get(kind, {}).get(identity)
            row = {'kind': kind, 'record': record, 'group': groups[identity],
                   'reverse': reverse, 'provenance': sorted(related[identity])}
            if kind == 'claims':
                row['assessment'] = dict(assessment(groups[identity][0]))
                if identity in held:
                    row['assessment']['awaiting_reassessment'] = held[identity]
                row['graph'] = list(claim_graph_links(reverse, records['graph']))
            writer.put(row, 'record', identity)
    pointers = projected['pinned']['references']
    for pointer, by_id in pointers.items():
        references = defaultdict(list)
        for rid, value in by_id.items():
            references[value].append(rid)
        for value, ids in references.items():
            writer.put(sorted(ids), 'reference', pointer, value)
    header = {'version': 1, 'root': writer.tree(writer.rows), 'pointers': sorted(pointers),
              'build': {name: manifest[name] for name in ('source_revision', 'input_tree_sha256')},
              'model_sha256': model_digest(state),
              'counts': {kind: len(members) for kind, members in records.items()}}
    return header, writer.data.getvalue()


class IndexedRows:
    def __init__(self, lookup):
        self.lookup = lookup

    def __getitem__(self, identity):
        return self.lookup(identity)


def read_header(package, index_sha256, manifest_sha256):
    path = package / HEADER
    if path.is_symlink() or not path.is_file():
        raise Invalid('Research index header must be a regular file')
    raw = path.read_bytes()
    if sha256(raw) != index_sha256:
        raise Invalid('Pinned research index header hash does not match this build')
    header = read_json(raw)
    if header['manifest_sha256'] != manifest_sha256:
        raise Invalid('Research index does not belong to the pinned manifest')
    if header['version'] != 1:
        raise Invalid('Unsupported research index format')
    return header


class ScopedResearch:
    """Read only the indexed question and its dependencies, verified by the caller's build pins."""

    def __init__(self, package, manifest_sha256, index_sha256):
        if not (manifest_sha256 and re.fullmatch(r'[0-9a-f]{64}', manifest_sha256)):
            raise Invalid('Scoped research-state needs the validated package manifest digest')
        self.header = read_header(package, index_sha256, manifest_sha256)
        self.package = package
        self.source_repo = None

    def research_state(self, reference, **options):
        from scripts.research_state import research_state
        path = self.package / ARTIFACT
        if path.is_symlink() or not path.is_file():
            raise Invalid('Research index data must be a regular file')
        with path.open('rb') as data:
            return research_state(ResearchReader(self.header, data, self.source_repo), reference, **options)


class ResearchReader:
    """A query owns its file handle and decoded ranges."""

    def __init__(self, header, data, source_repo):
        self.header = header
        self.data = data
        self.source_repo = source_repo
        self.build = dict(header['build'], manifest_sha256=header['manifest_sha256'])
        self.model_sha256 = header['model_sha256']
        self.record_counts = {'studies': 0, **header['counts']}
        self.pinned = True
        self.rows = {}
        self.ranges = {}
        self.by_id = IndexedRows(self.by_identity)
        self.groups = IndexedRows(lambda identity: self.record(identity)['group'])

    def read(self, location):
        location = tuple(location)
        if location not in self.ranges:
            offset, size, expected = location
            self.data.seek(offset)
            raw = self.data.read(size)
            if len(raw) != size or sha256(raw) != expected:
                raise Invalid('Research index data integrity check failed')
            self.ranges[location] = json.loads(raw)
        return self.ranges[location]

    def row(self, *parts):
        address = key(*parts)
        if address not in self.rows:
            location = self.header['root']
            for digit in address + ' ':  # Check the leaf after the last branch.
                node = self.read(location)
                if 'key' in node:
                    self.rows[address] = self.read(node['value']) if node['key'] == address else None
                    break
                location = node['children'].get(digit)
                if location is None:
                    self.rows[address] = None
                    break
        return self.rows[address]

    def record(self, identity):
        return self.row('record', identity)

    def by_identity(self, identity):
        row = self.record(identity)
        if row is None:
            raise KeyError(identity)
        return row['kind'], row['record']

    def reverse_links(self, kind, identity):
        return self.record(identity)['reverse']

    def research_links(self, identity):
        row = self.record(identity)
        if 'graph' in row:
            return row['graph']
        # The first scoped index kept connector endpoints only in their record rows.
        connectors = IndexedRows(lambda connector: self.by_id[connector][1])
        return claim_graph_links(row['reverse'], connectors)

    def source_ancestors(self, source_ids):
        return source_ancestors(self.by_id, source_ids)

    def research_scope(self):
        return self

    def matching_inputs(self, reference: str, reference_pointer: str | None, question_paths: set[str],
                        source_repo: Path | None) -> set[str]:
        """Return the runs for a canonical question or the editions matching an external reference."""
        if reference_pointer is not None:
            if reference_pointer not in self.header['pointers']:
                raise Invalid('Question reference pointer was not indexed by the build')
            return set(self.row('reference', reference_pointer, reference) or ())
        paths = {path for question in question_paths
                 for path in self.record(Path(question).stem)['provenance']}
        receipts = (self.provenance(path) for path in paths if family(path) in CLOSURES)
        return {item['submission_id'] for item in receipts
                if question_paths.intersection(item['touched_files'])}

    def provenance(self, path):
        return self.row('provenance', path)['record']

    def run_provenance(self, rid):
        return {path: self.provenance(path) for path in self.row('run', rid)}

    def provenance_for(self, grouped: dict) -> dict:
        """Include the current ancestry for a canonical neighbourhood."""
        from scripts.research_state import with_lineage
        return with_lineage(self.record_history(grouped), self)

    def record_history(self, grouped: dict) -> dict:
        """Read receipts for the selected records before expanding parent submissions."""
        paths = {path for ids in grouped.values() for identity in ids
                 for path in self.record(identity)['provenance']}
        return {path: self.provenance(path) for path in paths}

    def input_sha256(self, path):
        return self.row('provenance', path)['sha256']

    def submission_inputs(self, path):
        row = self.row('provenance', path)
        return {path: row['sha256'], **row['parts']}

    def assessment(self, identity):
        return self.record(identity)['assessment']

    def envelope(self, operation, **result):
        return {'format_version': '1.1', 'build': dict(self.build), 'model_sha256': self.model_sha256,
                'operation': operation, **result}
