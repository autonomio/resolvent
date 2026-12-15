#!/usr/bin/env python3
"""Read pinned compiled knowledge with bounded, provenance-preserving queries."""
from __future__ import annotations

import argparse
from collections import Counter, deque
import copy
import json
from pathlib import Path
import re
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.build_knowledge import (
    EDITION_FORMATS, PINNED, PINNED_FORMAT_VERSION, ROOT, git, input_key, json_bytes, projection,
    sha256,
)
from scripts.model import (
    CANONICAL_ROOTS, CLOSURES, MAX_FILE_BYTES, Invalid, digest, family, parse_data, provenance_items,
    safe_relative, unique_pairs, validate_state,
)
from scripts.model_operations import current_assessments, equivalence_groups, model_digest, operation_records
from scripts.studies import below_floor, claim_worth_report, counted_claims, named_studies
from scripts.multipart import multipart_parts, read_multipart
from scripts.temporal import applicability, point
from scripts.uncertainty_review import reviewed_claims, supplied_assessments


def read_json(contents: bytes) -> dict:
    value = json.loads(contents, object_pairs_hook=unique_pairs,
                       parse_constant=lambda value: (_ for _ in ()).throw(Invalid(f'Non-finite number: {value}')))
    if not isinstance(value, dict):
        raise Invalid('Expected a package object')
    return value


def bound(value: int, low: int, high: int, name: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise Invalid(f'{name} must be between {low} and {high}')


def page(items: list, limit: int, offset: int = 0) -> dict:
    return {'items': copy.deepcopy(items[offset:offset + limit]), 'total': len(items),
            'offset': offset, 'next_offset': offset + limit if offset + limit < len(items) else None}


def claim_assessment(members, claims, current, supplied, limit, offset, held=None, below=frozenset()):
    held = held or {}
    ratings = [{'claim_id': cid, 'uncertainty': claims[cid]['uncertainty'],
                'assessment': current.get(cid)} for cid in members]
    for cid in members:
        if cid in current:
            continue
        initial = claims[cid].get('admission_uncertainty')
        for item in supplied[cid]:
            if initial and item['id'].startswith(initial['submission_id'] + '/') and item['uncertainty'] == initial['requested']:
                continue
            recorded = held[cid]['recorded_uncertainty'] if cid in held else claims[cid]['uncertainty']
            if item['uncertainty'] == 'low' and recorded == 'medium' and cid in below:
                continue
            if item['uncertainty'] != recorded:
                ratings.append({'claim_id': cid, 'uncertainty': item['uncertainty'], 'assessment': item['id']})
    values = {item['uncertainty'] for item in ratings}
    return {'status': 'agreed' if len(values) == 1 else 'disputed',
            'uncertainty': next(iter(values)) if len(values) == 1 else None,
            'members': page(ratings, limit, offset)}


def tokens(text: str) -> list[str]:
    return re.findall(r'\w+', text.casefold())


class Knowledge:
    def __init__(self, package: Path, manifest_sha256: str | None = None, *, source_repo: Path | None = None):
        for name in ('manifest.json', 'knowledge.json'):
            if (package / name).is_symlink():
                raise Invalid('Package files must be regular files')
        manifest_bytes = (package / 'manifest.json').read_bytes()
        manifest_hash = sha256(manifest_bytes)
        if manifest_sha256 is not None and manifest_hash != manifest_sha256:
            raise Invalid('Pinned manifest hash does not match this build')
        manifest = read_json(manifest_bytes)
        format_version = manifest['artifact_format_version']
        if manifest['artifact_format'] == 'resolvent.knowledge' and format_version == '1.1':
            raise Invalid('Rebuild format 1.1 packages to verify multipart input bytes')
        self.pinned = format_version in (PINNED_FORMAT_VERSION, EDITION_FORMATS[PINNED_FORMAT_VERSION])
        if self.pinned and manifest_sha256 is None:
            raise Invalid('A pinned package is read only with its pinned manifest digest')
        if (manifest['artifact_format'] != 'resolvent.knowledge' or
                format_version not in (*EDITION_FORMATS, *EDITION_FORMATS.values()) or
                manifest['schema_version'] != format_version or
                manifest['derived'] is not True):
            raise Invalid('Unsupported compiled package format')
        if not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', manifest['source_revision']):
            raise Invalid('Package revision must be a full Git commit ID')
        knowledge_bytes = (package / 'knowledge.json').read_bytes()
        integrity = manifest['artifacts']['knowledge.json']
        if sha256(knowledge_bytes) != integrity['sha256'] or len(knowledge_bytes) != integrity['bytes']:
            raise Invalid('Knowledge artifact integrity check failed')
        self.knowledge = read_json(knowledge_bytes)
        records = self.knowledge['records']
        groups = set(CANONICAL_ROOTS)
        if format_version in EDITION_FORMATS:
            groups.remove('studies')
        if set(records) != groups:
            raise Invalid('Unexpected canonical projection groups')
        self.records = {'studies': {}, **records}
        state = {}
        for group, records in self.records.items():
            for record_id, record in records.items():
                if record_id != record['id']:
                    raise Invalid('Projection key differs from record ID')
                state[f'{group}/{record_id}.yaml'] = record
        for path, record in self.knowledge['provenance'].items():
            if not safe_relative(path) or family(path) in CANONICAL_ROOTS or path in state:
                raise Invalid('Invalid provenance path')
            state[path] = record
        self.source_repo = None if source_repo is None else Path(source_repo)
        self.loaded = {}
        if self.pinned:
            self.pinned_setup(manifest, manifest_hash, state)
            return
        counts = validate_state(state, ROOT, require_closure=True)
        multipart_files = self.knowledge.get('multipart_files', {})
        if not isinstance(multipart_files, dict):
            raise Invalid('Expected a map of multipart input files')
        projected = projection(state, multipart_files)
        if projected['format_version'] != format_version:
            raise Invalid('Compiled package format disagrees with its projection')
        if projected != self.knowledge:
            raise Invalid('Compiled projection or reverse links disagree with canonical records')
        input_files = manifest['input_files']
        multipart_runs = multipart_parts(input_files)
        expected_multipart_files = {path for run, parts in multipart_runs.items()
                                    for path in (run, *parts)}
        if set(multipart_files) != expected_multipart_files:
            raise Invalid('Multipart files disagree with the input-tree manifest')
        if (set(input_files) != set(state) | expected_multipart_files or
                digest(input_files) != manifest['input_tree_sha256'] or
                any(not re.fullmatch(r'[0-9a-f]{64}', value) for value in input_files.values())):
            raise Invalid('Input-tree manifest is inconsistent')

        def read_multipart_file(path: str) -> bytes:
            text = multipart_files[path]
            if not isinstance(text, str) or len(text) > MAX_FILE_BYTES:
                raise Invalid(f'{path}: expected bounded multipart file text')
            raw = text.encode('utf-8')
            if len(raw) > MAX_FILE_BYTES or sha256(raw) != input_files[path]:
                raise Invalid(f'{path}: multipart file differs from the recorded input-file hash')
            return raw

        for path, parts in multipart_runs.items():
            if path not in state:
                raise Invalid(f'{path}: missing multipart submission provenance')
            run_manifest = parse_data(read_multipart_file(path).decode('utf-8'), Path(path))
            submission = read_multipart(path, run_manifest, parts, read_multipart_file)
            if digest(submission) != digest(state[path]):
                raise Invalid(f'{path}: multipart payload differs from the projected submission')
        validation = manifest['validation']
        if (validation['structural_validation'] != 'passed' or validation['require_closure'] is not True or
                validation['records'] != counts):
            raise Invalid('Package does not record closed structural validation')
        self.build = {'source_revision': manifest['source_revision'], 'manifest_sha256': manifest_hash,
                       'input_tree_sha256': manifest['input_tree_sha256']}
        self.input_hashes = dict(manifest['input_files'])
        self.finish(state, supplied_assessments(self.knowledge['provenance'], self.records['claims']))

    def finish(self, state: dict, supplied: dict) -> None:
        self.state = state
        self.record_counts = {kind: len(records) for kind, records in self.records.items()}
        self.model_sha256 = model_digest(state)
        self.operations = operation_records(state)
        self.groups = equivalence_groups(state, ops=self.operations)
        self.current_assessments = current_assessments(self.operations)
        self.supplied_assessments = supplied
        self.records['claims'], self.awaiting = counted_claims(self.records['claims'], self.records['studies'])
        self.below_floor = below_floor(self.records['claims'], self.records['studies'])
        self.by_id = {record_id: (group, record) for group, records in self.records.items()
                       for record_id, record in records.items()}
        self.rebuild_index()

    def pinned_setup(self, manifest: dict, manifest_hash: str, state: dict) -> None:
        """Trust a pinned package by its manifest digest; its build ran the closure gate.

        The caller's pin and the artifact hash bind these bytes to that validated build. Each
        submission is read from the pinned revision when a query needs it, checked against its
        recorded input hash, so the package never has to hold the full submissions.
        """
        validation = manifest['validation']
        if validation['structural_validation'] != 'passed' or validation['require_closure'] is not True:
            raise Invalid('Package does not record closed structural validation')
        input_files = manifest['input_files']
        parts = {path for run_parts in multipart_parts(input_files).values() for path in run_parts}
        if (set(input_files) != set(state) | parts or
                digest(input_files) != manifest['input_tree_sha256'] or
                any(not re.fullmatch(r'[0-9a-f]{64}', value) for value in input_files.values())):
            raise Invalid('Input-tree manifest is inconsistent')
        for path, record in self.knowledge['provenance'].items():
            if family(path) in ('submission', 'edition') and (not isinstance(record, dict) or
                                                 record.get(PINNED, {}).get('sha256') != input_files[path]):
                raise Invalid(f'{path}: pinned submission reference disagrees with the input-tree manifest')
        index = self.knowledge['pinned']
        self.build = {'source_revision': manifest['source_revision'], 'manifest_sha256': manifest_hash,
                      'input_tree_sha256': manifest['input_tree_sha256']}
        self.input_hashes = dict(input_files)
        self.reviewed = {cid: set(runs) for cid, runs in index['reviewed_claims'].items()}
        self.references = index['references']
        self.finish(state, index['supplied_assessments'])

    def pinned_file(self, path: str, repo: Path | None = None) -> bytes:
        """One input file of the pinned revision, by its recorded hash and the 10 MiB limit."""
        repo = repo if repo is not None else self.source_repo
        if repo is None:
            raise Invalid('Reading a pinned submission needs the source repository (--source-repo)')
        object_ref = self.build['source_revision'] + ':' + path
        size = git(Path(repo), 'cat-file', '-s', object_ref).strip()
        if not size.isdigit() or int(size) > MAX_FILE_BYTES:
            raise Invalid(f'File exceeds the 10 MiB contribution limit: {path}')
        raw = git(Path(repo), 'show', object_ref)
        if sha256(raw) != self.input_hashes[path]:
            raise Invalid(f'{path}: differs from the pinned input-file hash')
        return raw

    def provenance_record(self, path: str, repo: Path | None = None, *, cache: bool = True) -> dict:
        """A provenance record in full: as packaged, or a pinned submission read from Git."""
        record = self.knowledge['provenance'][path]
        if not (self.pinned and PINNED in record):
            return record
        if cache and path in self.loaded:
            return self.loaded[path]
        submission = parse_data(self.pinned_file(path, repo).decode('utf-8'), Path(path))
        parts = multipart_parts(self.input_hashes).get(path)
        if parts is not None or 'multipart_version' in submission:
            submission = read_multipart(path, submission, parts or set(),
                                        lambda part: self.pinned_file(part, repo))
        # Exactly as an inline package holds it: its canonical encoding, read back.
        submission = read_json(json_bytes(submission))
        if cache:
            self.loaded[path] = submission
        return submission

    def reviewed_claims(self) -> dict:
        """Admitted claims whose candidates carried an uncertainty review, with those runs."""
        if self.pinned:
            return {cid: set(runs) for cid, runs in self.reviewed.items()}
        from scripts.model import indexes
        return reviewed_claims(indexes(self.state))

    def submission_reference(self, path: str, run: dict, reference_pointer: str, repo: Path | None = None):
        """Resolve a reference, returning None when the pointer does not select a value."""
        from scripts.research_state import pointer
        if self.pinned and PINNED in run:
            known = self.references.get(reference_pointer)
            if known is not None:
                return known.get(input_key(path, run['id']))
            run = self.provenance_record(path, repo, cache=False)
        try:
            return pointer(run, reference_pointer)
        except (KeyError, IndexError, ValueError, TypeError):
            return None

    def rebuild_index(self) -> None:
        """Replace an in-memory keyword index without changing records or package bytes."""
        self.documents = {}
        for cid, claim in self.records['claims'].items():
            texts = {cid: claim['statement']}
            for eid in claim['evidence_ids']:
                evidence = self.records['evidence'][eid]
                texts[eid] = evidence['summary'] + ' ' + ' '.join(evidence['limitations'])
                for sid in self.source_ancestors(evidence['source_ids']):
                    source = self.records['sources'][sid]
                    texts[sid] = ' '.join(source[key] or '' for key in ('title', 'uri', 'date', 'locator', 'excerpt'))
            self.documents[cid] = {record_id: Counter(tokens(text)) for record_id, text in texts.items()}

    def source_ancestors(self, source_ids) -> set[str]:
        from scripts.model_context import source_ancestors
        return source_ancestors(self.by_id, source_ids)

    def reverse_links(self, kind, identity):
        return self.knowledge['reverse_links'][kind][identity]

    def research_links(self, identity):
        from scripts.model_context import claim_graph_links
        return claim_graph_links(self.reverse_links('claims', identity), self.records['graph'])

    def research_scope(self):
        from scripts.research_state import FullResearchScope
        return FullResearchScope(self)

    def input_sha256(self, path):
        return self.input_hashes[path]

    def assessment(self, identity):
        return self.view(identity, 0, 100, 0)['current_assessment']

    def envelope(self, operation: str, **result) -> dict:
        return {'format_version': '1.1', 'build': dict(self.build), 'model_sha256':self.model_sha256,
                'operation': operation, **result}

    def relevant(self, record_id: str) -> tuple[dict, dict]:
        group, record = self.by_id[record_id]
        ids = {name: set() for name in CANONICAL_ROOTS}
        ids[group].add(record_id)
        if group == 'claims':
            ids['evidence'].update(record['evidence_ids'])
            reverse = self.knowledge['reverse_links']['claims'][record_id]
            ids['graph'].update(reverse['incoming_connector_ids'] + reverse['outgoing_connector_ids'])
        elif group == 'evidence':
            ids['claims'].update(record['claim_ids'])
            ids['graph'].update(self.knowledge['reverse_links']['evidence'][record_id]['connector_ids'])
        elif group == 'sources':
            ids['evidence'].update(self.knowledge['reverse_links']['sources'][record_id]['evidence_ids'])
        elif group == 'graph':
            ids['claims'].update([record['from'], record['to']])
        elif group == 'questions':
            ids['claims'].update(record['claim_ids'])
        elif group == 'studies':
            ids['claims'].update(self.reverse_links(group, record_id)['claim_ids'])
        for connector_id in ids['graph']:
            connector = self.records['graph'][connector_id]
            ids['claims'].update([connector['from'], connector['to']])
            ids['evidence'].update(connector['evidence_ids'])
        for eid in ids['evidence']:
            evidence = self.records['evidence'][eid]
            ids['sources'].update(evidence['source_ids'])
            ids['claims'].update(evidence['claim_ids'])
        ids['sources'] = self.source_ancestors(ids['sources'])
        for cid in ids['claims']:
            ids['studies'].update(named_studies(self.records['claims'][cid]) or ())
            ids['questions'].update(self.knowledge['reverse_links']['claims'][cid]['question_ids'])
        return ids, self.provenance_for(ids)

    def provenance_for(self, ids: dict) -> dict:
        """Preserved receipts/runs for an explicitly selected canonical neighbourhood."""
        from scripts.research_state import with_lineage
        return with_lineage(self.record_history(ids), self.research_scope())

    def record_history(self, ids: dict) -> dict:
        """Select records before following their submissions and parents."""
        paths = {f'{kind}/{item_id}.yaml' for kind, values in ids.items() for item_id in values}
        provenance = self.knowledge['provenance']
        selected = {}
        relevant_ids=set().union(*ids.values())
        for path, item in provenance_items(provenance):
            kind = family(path)
            if ((kind in CLOSURES and paths.intersection(item['touched_files'])) or
                    (kind == 'maintenance' and (paths.intersection(item['touched_files']) or
                                               ids['claims'].intersection(item['claim_ids']))) or
                    any(relevant_ids.intersection(op['subject_ids']) for op in item.get('model_operations',[]))):
                selected[path] = item
        return selected

    def view(self, record_id: str, level: int, related_limit: int, related_offset: int) -> dict:
        if record_id not in self.by_id:
            return {'found': False, 'record': None}
        group, record = self.by_id[record_id]
        result = {'found': True, 'kind': group, 'record': copy.deepcopy(record)}
        members = self.groups[record_id]
        result['equivalence_group'] = {'id':members[0], 'members':page(members,related_limit,related_offset)}
        if 'state' in record:
            states={self.by_id[cid][1]['state'] for cid in members}
            result['equivalence_group']['states']=sorted(states)
        if group == 'claims' and (worth := claim_worth_report(record, lambda i: self.by_id[i][1])) is not None:
            result['worth'] = worth
        if group == 'claims':
            result['current_assessment'] = claim_assessment(
                members, self.records['claims'], self.current_assessments, self.supplied_assessments,
                related_limit, related_offset, self.awaiting, self.below_floor)
            if record_id in self.awaiting:
                result['current_assessment']['awaiting_reassessment'] = copy.deepcopy(self.awaiting[record_id])
        if level == 0:
            return result
        ids, provenance = self.relevant(record_id)
        for member in members:
            if member != record_id:
                more_ids, more_provenance=self.relevant(member)
                for kind,values in more_ids.items():
                    ids[kind].update(values)
                provenance.update(more_provenance)
        ids[group].difference_update(members)
        related = {}
        for kind, values in ids.items():
            if kind == 'sources' and level < 2:
                continue
            items, seen = [], set()
            for item_id in sorted(values):
                identity=self.groups[item_id][0]
                if identity in seen:
                    continue
                seen.add(identity)
                view=self.view(item_id,0,related_limit,related_offset)
                item=view['record']
                item['equivalence_group']=view['equivalence_group']
                if 'current_assessment' in view:
                    item['current_assessment']=view['current_assessment']
                if 'worth' in view:
                    item['worth']=view['worth']
                items.append(item)
            if kind == 'evidence' and level < 2:
                for item in items:
                    item.pop('premise_claim_ids')
            related[kind] = page(items, related_limit, related_offset)
        gaps = []
        for path, item in sorted(provenance.items()):
            values = item.get('follow_up_gaps', []) + item.get('deferred', [])
            if values:
                gaps.append({'path': path, 'gaps': values})
        result.update(related=related, gaps=page(gaps, related_limit, related_offset))
        if level == 2:
            provenance_page = page(sorted(provenance), related_limit, related_offset)
            provenance_page['items'] = [{'path': path, 'record': copy.deepcopy(self.provenance_record(path))}
                                        for path in provenance_page['items']]
            result['provenance'] = provenance_page
        return result

    def lookup(self, record_id: str, *, level=0, related_limit=50, related_offset=0) -> dict:
        bound(level, 0, 2, 'level')
        bound(related_limit, 1, 1000, 'related_limit')
        bound(related_offset, 0, sys.maxsize, 'related_offset')
        return self.envelope('lookup', **self.view(record_id, level, related_limit, related_offset))

    def search(self, text='', *, claim_class=None, uncertainty=None, state=None,
               limit=20, offset=0, level=0, related_limit=50, kind='claims') -> dict:
        if kind != 'claims':
            if any(v is not None for v in (claim_class,uncertainty,state)):
                raise Invalid('Claim filters require the claims record kind')
            return self.candidates(text,kind=kind,limit=limit,offset=offset,grouped=True)
        bound(limit, 1, 100, 'limit')
        bound(offset, 0, sys.maxsize, 'offset')
        bound(level, 0, 2, 'level')
        bound(related_limit, 1, 1000, 'related_limit')
        query = set(tokens(text))
        hits = []
        for cid, document in self.documents.items():
            claim = self.records['claims'][cid]
            if any(value is not None and claim[field] != value for field, value in
                   (('class', claim_class), ('uncertainty', uncertainty), ('state', state))):
                continue
            counts = sum(document.values(), Counter())
            if not query <= counts.keys():
                continue
            score = sum(counts[word] for word in query)
            matched = sorted(record_id for record_id, terms in document.items() if query.intersection(terms))
            hits.append((score, cid, matched))
        hits.sort(key=lambda hit: (-hit[0], hit[1]))
        seen, grouped = set(), []
        for hit in hits:
            identity = self.groups[hit[1]][0]
            if identity not in seen:
                seen.add(identity)
                grouped.append(hit)
        hits = grouped
        results = page(hits, limit, offset)
        results['items'] = [dict(self.view(cid, level, related_limit, 0), relevance=score,
                                 matched_record_ids=matched) for score, cid, matched in results['items']]
        return self.envelope('search', query=text, filters={'class': claim_class, 'uncertainty': uncertainty,
                             'state': state}, ranking='keyword_relevance_only', **results)

    def walk(self, seed: str, *, reverse: bool, direction='both', connector_type=None,
             include_retired=False, depth=1, limit=20, level=0, related_limit=50) -> dict:
        bound(depth, 0, 10, 'depth')
        bound(limit, 1, 100, 'limit')
        bound(level, 0, 2, 'level')
        bound(related_limit, 1, 1000, 'related_limit')
        if seed not in self.records['claims']:
            raise Invalid('Traversal requires a canonical claim ID')
        if direction not in ('incoming', 'outgoing', 'both') or connector_type not in (None, 'dependency', 'coupling'):
            raise Invalid('Unsupported traversal filter')
        adjacency = {}

        def edge(start, end, relation, via, **extra):
            adjacency.setdefault(start, []).append({'from': start, 'to': end, 'relation': relation,
                                                     'via': via, **extra})

        for connector in self.records['graph'].values():
            if connector['state'] == 'retired' and not include_retired:
                continue
            if reverse and connector['type'] != 'dependency':
                continue
            if not reverse and connector_type is not None and connector['type'] != connector_type:
                continue
            a, b = connector['from'], connector['to']
            extra = {'connector_state': connector['state'], 'evidence_ids': connector['evidence_ids']}
            if reverse or direction in ('incoming', 'both'):
                edge(b, a, connector['type'], connector['id'], **extra)
            if reverse:
                for eid in connector['evidence_ids']:
                    evidence = self.records['evidence'][eid]
                    for premise in evidence['premise_claim_ids']:
                        edge(premise, a, 'connector_evidence_premise', eid,
                             connector_id=connector['id'], connector_state=connector['state'],
                             premise_claim_ids=evidence['premise_claim_ids'])
            if not reverse and direction in ('outgoing', 'both'):
                edge(a, b, connector['type'], connector['id'], **extra)
        if reverse:
            for evidence in self.records['evidence'].values():
                for premise in evidence['premise_claim_ids']:
                    for consumer in evidence['claim_ids']:
                        edge(premise, consumer, 'evidence_premise', evidence['id'],
                             premise_claim_ids=evidence['premise_claim_ids'])
        for edges in adjacency.values():
            edges.sort(key=lambda item: (item['relation'], item['via'], item['to']))
        seen, queue, hits = {seed}, deque([(seed, [])]), []
        truncated = False
        while queue:
            node, path = queue.popleft()
            if len(path) >= depth:
                continue
            for step in adjacency.get(node, []):
                if step['to'] in seen:
                    continue
                if len(hits) == limit:
                    truncated = True
                    queue.clear()
                    break
                target = step['to']
                seen.add(target)
                extended = path + [step]
                hits.append({'claim': self.view(target, level, related_limit, 0), 'path': copy.deepcopy(extended)})
                queue.append((target, extended))
        return self.envelope('dependents' if reverse else 'traverse', seed=seed, depth=depth,
                             filters={'direction': 'reverse_dependency' if reverse else direction,
                                      'connector_type': 'dependency_and_premises' if reverse else connector_type,
                                      'include_retired_connectors': include_retired},
                             items=hits, truncated=truncated)

    def traverse(self, seed: str, **options) -> dict:
        return self.walk(seed, reverse=False, **options)

    def dependents(self, seed: str, **options) -> dict:
        return self.walk(seed, reverse=True, **options)

    def valid_at(self, at: str, *, limit=20, offset=0, level=0, related_limit=50) -> dict:
        bound(limit, 1, 100, 'limit')
        bound(offset, 0, sys.maxsize, 'offset')
        bound(level, 0, 2, 'level')
        bound(related_limit, 1, 1000, 'related_limit')
        try:
            query = point(at)
        except ValueError as exc:
            raise Invalid(str(exc)) from exc
        groups = {'matches': [], 'unresolved': []}
        outside = 0
        for cid, claim in sorted(self.records['claims'].items()):
            status, reason = applicability(claim.get('valid_time'), query)
            if status == 'outside':
                outside += 1
            else:
                groups[status].append((cid, reason))
        result = {}
        for status, items in groups.items():
            seen,unique=set(),[]
            for item in items:
                identity=self.groups[item[0]][0]
                if identity not in seen:
                    seen.add(identity);unique.append(item)
            items=unique
            collection = page(items, limit, offset)
            collection['items'] = [dict(self.view(cid, level, related_limit, 0), temporal_status=status,
                                        temporal_reason=reason) for cid, reason in collection['items']]
            result[status] = collection
        return self.envelope('valid_at', at=at, interpretation='recorded_applicability_only',
                             outside_recorded_intervals=outside, **result)

    def lineage(self, evidence_id: str | None = None, *, limit=20, offset=0, max_bytes=32768) -> dict:
        from scripts.source_lineage import source_lineage
        report = source_lineage(self, evidence_id, include_peer_lists=limit is None)
        if limit is None:
            return report  # Retain the native programmatic report for existing callers.
        from scripts.model_context import bounded_page, card
        items=[]
        for kind in ('sources','evidence','claims','connectors'):
            for node in report[kind].values():
                record=node.get('record',node)
                items.append(card('graph' if kind=='connectors' else kind,record))
        for flag in report['flags']:
            items.append({'id':flag['id'],'kind':'lineage_flag','flag_kind':flag['kind'],
                          'basis':flag['basis'],'evidence_count':len(flag['evidence_ids']),
                          'source_count':len(flag['source_ids'])})
        return bounded_page(self,'lineage',items,focus_evidence_id=evidence_id,
                            interpretation=report['interpretation'],limit=limit,offset=offset,max_bytes=max_bytes)

    def candidates(self, text='', **options):
        from scripts.model_context import candidates
        return candidates(self,text,**options)

    def context(self, record_id, **options):
        from scripts.model_context import context
        return context(self,record_id,**options)

    def research_state(self, reference, **options):
        from scripts.research_state import research_state
        return research_state(self, reference, **options)

    def recent(self, repo=Path('.'), **options):
        from scripts.recent_additions import recent
        return recent(self, repo, **options)

    def passage(self, record_id, **options):
        from scripts.model_context import passage
        return passage(self,record_id,**options)

    def assessments(self, record_id, **options):
        from scripts.model_context import assessment_history
        return assessment_history(self,record_id,**options)

    def changes(self, before_package, **options):
        from scripts.model_context import changes
        return changes(self,before_package,**options)

    def lineage_flag(self, flag_id, *, limit=20, offset=0, max_bytes=32768):
        from scripts.source_lineage import source_lineage
        from scripts.model_context import bounded_page, card
        report=source_lineage(self,include_peer_lists=False)
        flag=next((f for f in report['flags'] if f['id']==flag_id),None)
        if flag is None:
            raise Invalid('Unknown lineage flag')
        ids=sorted(set(flag['source_ids']+flag['evidence_ids']+flag['associated_claim_ids']))
        return bounded_page(self,'lineage_flag',[card(*self.by_id[v]) for v in ids],
                            flag_id=flag_id,flag_kind=flag['kind'],basis=flag['basis'],
                            independence_assessment=flag['independence_assessment'],
                            limit=limit,offset=offset,max_bytes=max_bytes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--manifest-sha256', help='Require this exact build manifest digest')
    parser.add_argument('--source-repo', dest='package_source_repo', type=Path,
                        help='Local repository holding the package revision; pinned packages read submissions from it')
    sub = parser.add_subparsers(dest='command', required=True)
    lookup = sub.add_parser('lookup')
    lookup.add_argument('record_id')
    lookup.add_argument('--related-offset', type=int, default=0)
    search = sub.add_parser('search')
    search.add_argument('text', nargs='?', default='')
    search.add_argument('--class', dest='claim_class')
    search.add_argument('--uncertainty', choices=('low', 'medium', 'high'))
    search.add_argument('--state', choices=('active', 'retired', 'withdrawn'))
    search.add_argument('--offset', type=int, default=0)
    search.add_argument('--kind',choices=CANONICAL_ROOTS,default='claims')
    temporal = sub.add_parser('valid-at')
    temporal.add_argument('at')
    temporal.add_argument('--offset', type=int, default=0)
    lineage = sub.add_parser('lineage')
    lineage.add_argument('--evidence', dest='evidence_id')
    candidate = sub.add_parser('candidates')
    candidate.add_argument('text',nargs='?',default='')
    candidate.add_argument('--kind',choices=CANONICAL_ROOTS,default='claims')
    context = sub.add_parser('context')
    context.add_argument('record_id')
    context.add_argument('--purpose',choices=('comparison','linkage','reassessment'),default='comparison')
    research = sub.add_parser('research-state')
    research.add_argument('reference')
    research.add_argument('--repository', required=True)
    research.add_argument('--reference-pointer', help='Persisted submission JSON pointer for an external question reference')
    research.add_argument('--source-repo', type=Path, help='Local repository containing the pinned original producer JSON objects')
    research.add_argument('--research-index-sha256', help='Use the validated build’s scoped research index digest')
    research.add_argument('--complete', action='store_true', help='Explicit full portable object instead of bounded JSON text pages')
    research.add_argument('--offset', type=int, default=0)
    research.add_argument('--max-bytes', type=int, default=32768)
    recent = sub.add_parser('recent')
    recent.add_argument('--repo', type=Path, default=Path('.'),
                        help='Local repository holding the package revision and its full first-parent history')
    recent.add_argument('--hours', type=int, default=24,
                        help="Window when no recent workset has completed; a recent workset's window.hours reproduces it")
    recent.add_argument('--at', help="Timezone-qualified instant for --hours; a recent workset's created_at reproduces it")
    recent.add_argument('--to', help="Ancestor revision ending the window, such as a recent workset's base_commit")
    recent.add_argument('--overlap-limit', type=int, default=20, help='Claims related only by wording to keep per addition')
    assessment = sub.add_parser('assessments')
    assessment.add_argument('record_id')
    change=sub.add_parser('changes')
    change.add_argument('--before-package',required=True,type=Path)
    change.add_argument('--before-manifest-sha256',help='The earlier package\'s manifest digest (required for a pinned package)')
    flag=sub.add_parser('lineage-flag')
    flag.add_argument('flag_id')
    passage = sub.add_parser('passage')
    passage.add_argument('record_id')
    passage.add_argument('--field')
    passage.add_argument('--offset',type=int,default=0)
    passage.add_argument('--max-bytes',type=int,default=32768)
    for command in (candidate,context,assessment,lineage,change,flag):
        command.add_argument('--limit',type=int,default=20)
        command.add_argument('--offset',type=int,default=0)
        command.add_argument('--max-bytes',type=int,default=32768)
    for name in ('traverse', 'dependents'):
        walk = sub.add_parser(name)
        walk.add_argument('seed')
        walk.add_argument('--depth', type=int, default=1)
        walk.add_argument('--include-retired', action='store_true')
        if name == 'traverse':
            walk.add_argument('--direction', choices=('incoming', 'outgoing', 'both'), default='both')
            walk.add_argument('--connector-type', choices=('dependency', 'coupling'))
    for command in (lookup, search, temporal, *[sub.choices[name] for name in ('traverse', 'dependents')]):
        command.add_argument('--level', type=int, choices=(0, 1, 2), default=0)
        command.add_argument('--related-limit', type=int, default=50)
        if command != lookup:
            command.add_argument('--limit', type=int, default=20)
    args = vars(parser.parse_args())
    command = args.pop('command').replace('-', '_')
    try:
        source = args.pop('package_source_repo') or args.get('source_repo')
        package, manifest_pin = args.pop('package'), args.pop('manifest_sha256')
        index_pin = args.pop('research_index_sha256', None)
        if index_pin is None:
            knowledge = Knowledge(package, manifest_pin)
        else:
            from scripts.research_index import ScopedResearch
            knowledge = ScopedResearch(package, manifest_pin, index_pin)
        if source is not None:
            # Set after construction: a caller's Knowledge subclass keeps its existing constructor.
            knowledge.source_repo = Path(source)
        result = getattr(knowledge, command)(**args)
    except (Invalid, OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f'FAIL: {exc}\n')
    sys.stdout.buffer.write(json_bytes(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
