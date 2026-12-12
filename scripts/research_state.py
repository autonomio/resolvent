"""Read-only question exports from a pinned, closed Knowledge package.

Selection follows recorded links, not semantic relevance. Producer material stays
producer material; inspection, citation and hashes never establish paper review.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from scripts.build_knowledge import git, input_key, json_bytes, sha256
from scripts.editions import canonical_id
from scripts.model import (CANONICAL_ROOTS, CLOSURES, MAX_FILE_BYTES, Invalid, admitted_input_path,
                           digest, family, parse_data, provenance_items, unique_pairs)
from scripts.studies import claim_worth_report, named_studies
from scripts.model_context import context_record_ids, text_page
from scripts.multipart import multipart_parts, read_multipart

MAX_EXPANDED_BYTES = 128 * 1024 * 1024


class ArchiveReconstructionError(ValueError):
    """A reconstruction failure whose message is safe to include in the export."""


def parse(text):
    return json.loads(text, object_pairs_hook=unique_pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON')))


def pointer(value, path):
    """Resolve an in-document JSON pointer only; never a URI or filesystem path."""
    if not isinstance(path, str) or not path.startswith('/'):
        raise ValueError('Expected a submission JSON pointer')
    parts = path[1:].split('/')
    for part in parts:
        if '~' in part.replace('~0', '').replace('~1', ''):
            raise ValueError('Invalid JSON pointer escape')
    for part in parts:
        part = part.replace('~1', '/').replace('~0', '~')
        if isinstance(value, list) and part.isascii() and part.isdigit():
            value = value[int(part)]
        elif isinstance(value, dict):
            value = value[part]
        else:
            raise ValueError('Missing JSON pointer')
    return value


def research_artifact(run):
    """Decode the existing Canary extension, without importing a producer runtime.

    Only local references are supported. Reconstruction checksums check transport,
    not truth, admission, source independence or completion of research.
    """
    artifacts = run['result']['artifacts']
    matches = [(i, a) for i, a in enumerate(artifacts) if a['name'] == 'canary-research.json']
    if len(matches) != 1:
        raise ValueError('Missing or ambiguous preserved research artifact')
    index, artifact = matches[0]
    encoding = run['method_metadata'].get('canary_encoding')
    result = None
    if encoding is not None:
        if (not isinstance(encoding, dict) or encoding.get('format') != 'canary.references'
                or type(encoding.get('version')) is not int or encoding['version'] != 1):
            raise ValueError('Unsupported preserved artifact encoding')
        active = set()
        remaining = MAX_EXPANDED_BYTES
        native_encoder = json.JSONEncoder(sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)

        def account(size):
            nonlocal remaining
            remaining -= size
            if remaining < 0:
                raise ArchiveReconstructionError(
                    f'Preserved artifact expansion exceeds the {MAX_EXPANDED_BYTES // (1024 * 1024)} MiB budget')

        def unpack(node):
            account(64)  # Charge per node as well as for serialized strings and keys.
            if isinstance(node, list):
                return [unpack(v) for v in node]
            if not isinstance(node, dict):
                account(len(json.dumps(node, ensure_ascii=False, allow_nan=False).encode('utf-8')))
                return node
            if set(node) == {'$canary_ref'}:
                path = node['$canary_ref']
                # Native fields only: encoded extensions cannot reference themselves.
                if not isinstance(path, str):
                    raise ValueError('Invalid native reference')
                parts = path.split('/')
                if len(parts) < 2 or (parts[1] == 'result' and (len(parts) < 3 or parts[2] == 'artifacts')) or (
                        parts[1] == 'method_metadata' and (len(parts) < 3 or parts[2] in ('canary_view', 'canary_encoding'))):
                    raise ValueError('Reference targets encoded content')
                value = pointer(run, path)
                for chunk in native_encoder.iterencode(value):
                    account(len(chunk.encode('utf-8')))
                account(1)  # Trailing newline in the native JSON budget.
                return value  # Reconstruction and projection only read native values.
            if set(node) == {'$canary_value'}:
                i = node['$canary_value']
                if type(i) is not int or not 0 <= i < len(encoding['values']) or i in active:
                    raise ValueError('Invalid or cyclic artifact value reference')
                active.add(i)
                try:
                    return unpack(encoding['values'][i])
                finally:
                    active.remove(i)
            if set(node) == {'$canary_number'}:
                number = parse(node['$canary_number'])
                if type(number) not in (int, float) or (type(number) is float and not math.isfinite(number)):
                    raise ValueError('Invalid encoded number')
                account(len(str(number)))
                return number
            if set(node) == {'$canary_object'}:
                result = {}
                for key, value in node['$canary_object']:
                    if not isinstance(key, str) or key in result:
                        raise ValueError('Invalid encoded object')
                    account(len(json.dumps(key, ensure_ascii=False).encode('utf-8')) + 4)
                    result[key] = unpack(value)
                return result
            if set(node) == {'$canary_literal'}:
                node = node['$canary_literal']
                if not isinstance(node, dict):
                    raise ValueError('Invalid encoded literal')
            account(sum(len(json.dumps(key, ensure_ascii=False).encode('utf-8')) + 4 for key in node))
            return {key: unpack(value) for key, value in node.items()}

        checksum = hashlib.sha256(b'{"artifacts":[')
        seen = set()
        for entry in encoding['artifacts']:
            i = entry['index']
            if (type(i) is not int or not 0 <= i < len(artifacts) or i in seen
                    or entry['name'] not in ('canary-bundle.json', 'canary-research.json')
                    or artifacts[i]['name'] != entry['name'] or entry['style'] not in ('default', 'compact')):
                raise ValueError('Invalid encoded artifact descriptor')
            if seen:
                checksum.update(b',')
            seen.add(i)
            decoded = unpack(parse(artifacts[i]['content']))
            separators = (',', ':') if entry['style'] == 'compact' else None
            encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=separators)
            # The checksum covers an array of JSON strings. Escape each serialized
            # chunk as part of the outer string, without materializing either copy.
            checksum.update(b'"')
            for chunk in encoder.iterencode(decoded):
                checksum.update(json.dumps(chunk, ensure_ascii=False)[1:-1].encode('utf-8'))
            checksum.update(b'"')
            if i == index:
                result = decoded
            del decoded
        checksum.update(b']')
        if encoding['view']:
            checksum.update(b',"view":')
            encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
            for chunk in encoder.iterencode(unpack(run['method_metadata']['canary_view'])):
                checksum.update(chunk.encode('utf-8'))
        checksum.update(b'}')
        if checksum.hexdigest() != encoding['sha256']:
            raise ArchiveReconstructionError('Preserved artifact reconstruction checksum mismatch')
    if result is None:
        result = parse(artifact['content'])
        # The unencoded path still rejects non-finite numbers and malformed UTF-8.
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if not isinstance(result, dict):
        raise ValueError('Preserved research artifact must be an object')
    return index, result


def usable_id(value):
    """The one identity rule for reference/review joins: a non-empty string, else None."""
    return value if isinstance(value, str) and value else None


def producer_submission(knowledge, hashes, path, source_repo):
    from scripts.query_knowledge import read_json

    repo = source_repo if source_repo is not None else knowledge.source_repo
    if repo is None:
        raise Invalid('Reading a pinned submission needs the source repository (--source-repo)')

    def read_file(name):
        object_ref = knowledge.build['source_revision'] + ':' + name
        size = git(Path(repo), 'cat-file', '-s', object_ref).strip()
        if not size.isdigit() or int(size) > MAX_FILE_BYTES:
            raise Invalid(f'File exceeds the 10 MiB contribution limit: {name}')
        raw = git(Path(repo), 'show', object_ref)
        if sha256(raw) != hashes[name]:
            raise Invalid(f'{name}: differs from the pinned input-file hash')
        return raw

    raw = read_file(path)
    original = read_json(raw) if source_repo is not None else parse_data(raw.decode('utf-8'), Path(path))
    parts = hashes.keys() - {path}
    if parts or 'multipart_version' in original:
        original = read_multipart(path, original, parts, read_file)
    return original if source_repo is not None else read_json(json_bytes(original))


def submission_path(rid):
    return 'input-artefacts/' + rid + '.json'


class FullResearchScope:
    """Resolve scope from a legacy package, using the same export assembly as the index."""

    def __init__(self, knowledge):
        self.knowledge = knowledge
        self.runs = {}
        self.receipts = []
        self.by_run = {}
        self.parts = None
        for path, item in provenance_items(knowledge.knowledge['provenance']):
            kind = family(path)
            if kind == 'submission':
                self.runs[item['id']] = (path, item)
            if kind == 'edition':
                self.by_run.setdefault(item['id'], {})[path] = item
            if kind in CLOSURES:
                self.receipts.append(item)
            if 'submission_id' in item:
                self.by_run.setdefault(item['submission_id'], {})[path] = item

    def matching_inputs(self, reference: str, reference_pointer: str | None, question_paths: set[str],
                        source_repo: Path | None) -> set[str]:
        """Return the runs for a canonical question or the editions matching an external reference."""
        if reference_pointer is None:
            return {item['submission_id'] for item in self.receipts
                    if question_paths.intersection(item['touched_files'])}
        matches = set()
        for receipt in self.receipts:
            path = admitted_input_path(receipt)
            run = self.knowledge.knowledge['provenance'][path]
            if self.knowledge.submission_reference(path, run, reference_pointer, source_repo) == reference:
                matches.add(input_key(path, run['id']))
        return matches

    def run_provenance(self, rid):
        path, run = self.runs[rid]
        return {path: run, **self.by_run.get(rid, {})}

    def submission_inputs(self, path):
        hashes = self.knowledge.input_hashes
        if self.parts is None:
            self.parts = multipart_parts(hashes)
        return {name: hashes[name] for name in (path, *self.parts.get(path, ()))}


def with_lineage(history: dict, scope: Any, direct_runs: dict | None = None,
                 selected_receipts: set[str] | None = None) -> dict:
    """Follow the parents of matching editions and the current parent of other contributing runs."""
    direct = set(direct_runs or {})
    pending = direct | {item['submission_id'] for path, item in history.items() if family(path) in CLOSURES}
    visited = set()
    while pending:
        rid = pending.pop()
        visited.add(rid)
        linked = scope.run_provenance(rid)
        history.update(linked)
        if selected_receipts is not None and rid in direct:
            inputs = {admitted_input_path(item) for path, item in linked.items() if path in selected_receipts}
        else:
            inputs = {submission_path(rid)}
        for path in inputs:
            parent = linked[path]['parent_run_id']
            if parent is not None and parent not in visited:
                pending.add(parent)
    if selected_receipts is None:
        return history
    return {path: item for path, item in history.items() if family(path) not in CLOSURES
            or item['submission_id'] not in direct or path in selected_receipts}


def _select_editions(knowledge, scope, matches, selected, source_repo):
    """Use the latest matching input per run and keep all decisions made for this question."""
    if not matches:
        raise Invalid('No preserved submission matches this exact external question reference')
    direct, receipts = {}, set()
    questions: dict[str, set[str]] = {}
    for rid in {key.partition('/')[0] for key in matches}:
        inputs = {}
        history = scope.run_provenance(rid)
        for path, receipt in history.items():
            if family(path) not in CLOSURES:
                continue
            source = admitted_input_path(receipt)
            if input_key(source, rid) not in matches:
                continue
            receipts.add(path)
            inputs[receipt.get('edition', 1)] = source
            targets = {d['candidate_id']: d['claim_id'] for d in receipt['claim_dispositions'] if d['claim_id']}
            selected.update(targets.values())
            if 'edition' not in receipt:
                selected.update(Path(p).stem for p in receipt['touched_files'] if family(p) == 'questions')
                continue
            run = history[source]
            if knowledge.pinned:
                run = producer_submission(knowledge, scope.submission_inputs(source), source, source_repo)
            for question in run['questions']:
                qid = canonical_id(rid, 'questions', question['id'])
                links = questions.setdefault(qid, set())
                links.update(targets.get(cid, cid) for cid in question['claim_ids'])
        if not inputs:
            raise Invalid(f'{rid}: question reference has no matching admission')
        direct[rid] = inputs[max(inputs)]
    return direct, receipts, questions


def export_state(knowledge, reference, *, repository, reference_pointer=None, source_repo=None):
    if not isinstance(repository, str) or not repository.strip() or len(repository) > 2048:
        raise Invalid('Supply the selected repository identity (not inferred from package data)')
    if not isinstance(reference, str) or not reference:
        raise Invalid('Supply a question ID or persisted external reference')
    scope = knowledge.research_scope()
    selected, question_paths = set(), set()
    if reference_pointer is None:
        try:
            kind, _ = knowledge.by_id[reference]
        except KeyError:
            kind = None
        if kind != 'questions':
            raise Invalid('Select a canonical question, or provide its persisted reference pointer')
        selected.update(context_record_ids(knowledge, reference))
        question_paths = {f'questions/{qid}.yaml' for qid in knowledge.groups[reference]}
        selection_kind = 'canonical_question'
    else:
        # Validate syntax even in an empty model. Absent fields simply do not match.
        try:
            pointer({}, reference_pointer)
        except KeyError:
            pass
        except (ValueError, IndexError, TypeError) as error:
            raise Invalid('Invalid external question reference pointer') from error
        selection_kind = 'persisted_external_reference'
    matches = scope.matching_inputs(reference, reference_pointer, question_paths, source_repo)
    selected_receipts = None
    edition_questions: dict[str, set[str]] = {}
    if reference_pointer is None:
        direct_runs = {rid: submission_path(rid) for rid in matches}
    else:
        direct_runs, selected_receipts, edition_questions = _select_editions(
            knowledge, scope, matches, selected, source_repo)
    for qid in sorted(identity for identity in selected if knowledge.by_id[identity][0] == 'questions'):
        selected.update(context_record_ids(knowledge, qid))
    selected.update(edition_questions)
    for links in edition_questions.values():
        selected.update(links)
    # Retain relationships within the question's claims, rather than importing
    # other questions through graph neighbours. Premise support still closes below.
    seed_claims = {identity for identity in selected if knowledge.by_id[identity][0] == 'claims'}
    selected.difference_update(identity for identity in list(selected)
        if knowledge.by_id[identity][0] == 'graph' and not
        {knowledge.by_id[identity][1]['from'], knowledge.by_id[identity][1]['to']} <= seed_claims)
    for member in {member for cid in seed_claims for member in knowledge.groups[cid]}:
        for identity, predecessor, successor in knowledge.research_links(member):
            if predecessor in seed_claims and successor in seed_claims:
                selected.add(identity)
    # Retain complete support/premise chains for the selected neighbourhood.
    pending = list(selected)
    while pending:
        identity = pending.pop()
        if identity in edition_questions:
            continue
        kind, record = knowledge.by_id[identity]
        linked = set(knowledge.groups[identity])
        if kind == 'questions':
            linked.update(record['claim_ids'])
        elif kind == 'claims':
            linked.update(record['evidence_ids'])
            linked.update(named_studies(record) or ())
        elif kind == 'evidence':
            linked.update(record['premise_claim_ids'])
            linked.update(knowledge.source_ancestors(record['source_ids']))
        elif kind == 'graph':
            linked.update([record['from'], record['to']] + record['evidence_ids'])
        for item in linked - selected:
            selected.add(item); pending.append(item)
    grouped = {kind: set() for kind in CANONICAL_ROOTS}
    for identity in selected:
        grouped[knowledge.by_id[identity][0]].add(identity)
    history = with_lineage(knowledge.record_history(grouped), scope, direct_runs, selected_receipts)
    contributing = {item['id']: item for path, item in history.items() if family(path) == 'submission'}
    contributing.update({rid: history[path] for rid, path in direct_runs.items()})
    question_texts = ([{'id': reference, 'text': knowledge.by_id[reference][1]['question'],
                       'basis': f'questions/{reference}.yaml'}] if reference_pointer is None else
        [{'id': rid, 'text': contributing[rid]['brief']['question'], 'basis': direct_runs[rid] + '#/brief/question'}
         for rid in sorted(direct_runs) if contributing[rid]['brief'] is not None])
    if knowledge.pinned or source_repo is not None:
        for rid in sorted(direct_runs):
            path = direct_runs[rid]
            original = producer_submission(knowledge, scope.submission_inputs(path), path, source_repo)
            if not knowledge.pinned and original != contributing[rid]:
                raise Invalid('Original producer JSON differs from the compiled values')
            contributing[rid] = history[path] = original
    papers, coverage, findings = [], [], []
    for rid, run in sorted(contributing.items()):
        if rid not in direct_runs:
            coverage.append({'submission_id': rid, 'status': 'lineage_only',
                             'reason': 'Scientific payload outside the explicitly selected question is omitted.'})
            continue
        try:
            index, artifact = research_artifact(run)
            anchor = direct_runs[rid] + '#/result/artifacts/' + str(index) + '/content'
            if rid in direct_runs and isinstance(artifact.get('question'), str) and artifact['question']:
                question_texts.append({'id': rid, 'text': artifact['question'], 'basis': anchor + '#/question'})
            references = artifact['references']
            reviews = artifact['reviewed_papers']
            if (not isinstance(references, list) or not all(isinstance(r, dict) for r in references)
                    or not isinstance(reviews, list) or not all(isinstance(r, dict) for r in reviews)):
                raise ValueError('Invalid publication coverage arrays')
            # Keep observations per submission. Never deduplicate reviews by DOI or hash.
            selection = artifact.get('selection', {})
            if not isinstance(selection, dict):
                raise ValueError('Invalid preserved paper selection')
            selected_ids = selection.get('selected_for_review_ids', [])
            if not isinstance(selected_ids, list) or not all(isinstance(v, str) for v in selected_ids):
                raise ValueError('Invalid preserved selected paper IDs')
            run_papers = []
            for i, ref in enumerate(references):
                paper_id = usable_id(ref.get('id'))
                related = [r for r in reviews if paper_id is not None and r.get('work_id') == paper_id]
                documented = [r for r in related if r.get('eligibility') in ('core', 'supporting')
                    and isinstance(r.get('passage_ids_read'), list) and r['passage_ids_read']
                    and all(isinstance(v, str) and v for v in r['passage_ids_read'])
                    and isinstance(r.get('investigated_sections'), list) and r['investigated_sections']
                    and all(isinstance(v, str) and v for v in r['investigated_sections'])
                    and isinstance(r.get('substantive_review_note'), str) and r['substantive_review_note'].strip()]
                preview = ref.get('preview_marker_detected') or ref.get('full_text_status') == 'preview_suspected'
                run_papers.append({'submission_id': rid, 'basis': anchor + '#/references/' + str(i),
                    'paper_id': paper_id,
                    'doi': ref.get('doi') if isinstance(ref.get('doi'), str) else None,
                    'url': ref.get('url') if isinstance(ref.get('url'), str) else None,
                    'reference': ref, 'review_records': related,
                    'review_basis': [anchor + '#/reviewed_papers/' + str(j) for j, row in enumerate(reviews) if paper_id is not None and row.get('work_id') == paper_id],
                    'stages': {'discovered': 'recorded_reference',
                        'cited': 'producer_reported' if any(r.get('incorporated_in_output') is True for r in related) else 'unknown',
                        'retrieved': 'producer_reported' if isinstance(ref.get('fresh_download_at'), str) and ref['fresh_download_at'] and not preview else 'unknown',
                        'substantively_reviewed': 'producer_reported' if documented and paper_id in selected_ids
                            and not preview else 'unknown'},
                    'limitations': ['Producer declarations; review depth and source independence are not independently established.']})
            # Orphan reviews remain visible instead of disappearing in an identity join.
            known = {paper['paper_id'] for paper in run_papers} - {None}
            orphan = [r for r in reviews if usable_id(r.get('work_id')) not in known]
            coverage.append({'submission_id': rid, 'status': 'preserved_producer_report',
                             'artifact': anchor, 'unmatched_review_records': orphan})
            papers.extend(run_papers)
            findings.append({'submission_id': rid, 'basis': anchor,
                             'fields': {key: artifact[key] for key in ('contradictions', 'gaps', 'caveats', 'residue', 'next_questions', 'scope_note') if key in artifact}})
        except ArchiveReconstructionError as error:
            coverage.append({'submission_id': rid, 'status': 'unknown',
                             'reason': f'{error}. Original is available at the pinned provenance path.'})
        except (ValueError, Invalid, KeyError, IndexError, TypeError, RecursionError, OverflowError):
            coverage.append({'submission_id': rid, 'status': 'unknown',
                             'reason': 'Missing, unsupported or invalid preserved research artifact; original is available at the pinned provenance path.'})
    result = continuation_view(knowledge, scope, reference, repository, reference_pointer, source_repo,
                               selection_kind, direct_runs, grouped, history, contributing,
                               question_texts, papers, coverage, findings)
    for question in result['questions']:
        if question['id'] in edition_questions:
            question['claim_ids'] = sorted(edition_questions[question['id']])
    return result


def aggregate(store, record, origin):
    """Compact exact duplicate display records, retaining every occurrence's origin."""
    key = digest(record)
    if key not in store:
        store[key] = dict(copy.deepcopy(record), provenance=[])
    if origin not in store[key]['provenance']:
        store[key]['provenance'].append(origin)


def continuation_view(knowledge: Any, scope: Any, reference: str, repository: str, reference_pointer: str | None,
                      source_repo: Path | None, selection_kind: str, direct_runs: dict, grouped: dict, history: dict,
                      contributing: dict, question_texts: list, papers: list, coverage: list, findings: list) -> dict:
    """Assemble the selected records and their admission history for continued research."""
    references, unidentified, reviewed, other_reviews = {}, {}, {}, {}
    for paper in papers:
        ref = paper['reference']
        origin = {'submission_id': paper['submission_id'], 'basis': paper['basis']}
        identity = {k: ref[k] for k in ('id', 'title', 'doi', 'url', 'year', 'source_kind', 'full_text_status', 'preview_marker_detected') if k in ref}
        if paper['paper_id'] is None:
            # Explicit unknown coverage, located only by its row. Never joined by DOI or URL.
            identity.pop('id', None)
            aggregate(unidentified, dict(identity, stages=paper['stages']), origin)
        else:
            aggregate(references, dict(identity, stages=paper['stages']), origin)
        for row, basis in zip(paper['review_records'], paper['review_basis']):
            review_origin = {'submission_id': paper['submission_id'], 'basis': basis}
            record = {k: row[k] for k in ('work_id', 'eligibility', 'reason', 'investigated_sections',
                'passage_ids_read', 'substantive_review_note', 'related_study_ids') if k in row}
            documented = (paper['stages']['substantively_reviewed'] == 'producer_reported'
                and row.get('eligibility') in ('core', 'supporting')
                and isinstance(row.get('passage_ids_read'), list) and row['passage_ids_read']
                and all(isinstance(v, str) and v for v in row['passage_ids_read'])
                and isinstance(row.get('investigated_sections'), list) and row['investigated_sections']
                and all(isinstance(v, str) and v for v in row['investigated_sections'])
                and isinstance(row.get('substantive_review_note'), str) and row['substantive_review_note'].strip())
            aggregate(reviewed if documented else other_reviews, record, review_origin)
    for report in coverage:
        for record in report.pop('unmatched_review_records', []):
            aggregate(other_reviews, {k: record[k] for k in ('work_id', 'eligibility', 'reason',
                'investigated_sections', 'passage_ids_read', 'substantive_review_note') if k in record},
                {'submission_id': report['submission_id'], 'basis': report['artifact'], 'status': 'unmatched_reference'})
    sections = {k: {} for k in ('contradictions', 'gaps', 'caveats', 'next_questions')}
    for item in findings:
        for kind, value in item['fields'].items():
            target = 'gaps' if kind == 'residue' else 'caveats' if kind == 'scope_note' else kind
            if target not in sections:
                continue
            values = value if isinstance(value, list) else [value]
            for record in values:
                aggregate(sections[target], {'record': record},
                          {'submission_id': item['submission_id'], 'basis': item['basis'] + '#/' + kind})
    submissions, receipts, proposals = [], [], []
    selected_ids = set().union(*grouped.values())
    for rid, run in sorted(contributing.items()):
        path = direct_runs.get(rid, submission_path(rid))
        submissions.append({k: run[k] for k in ('id', 'input_method', 'created_at', 'researcher', 'parent_run_id')}
            | {'path': path, 'sha256': knowledge.input_sha256(path)})
        if rid not in direct_runs:
            continue
        for field, values in (('/origin/limitations', run['origin']['limitations']),
                              ('/result/limitations', run['result']['limitations']),
                              ('/handoff/suggested_follow_up', run['handoff']['suggested_follow_up'])):
            target = 'gaps' if 'follow_up' in field else 'caveats'
            for record in values:
                aggregate(sections[target], {'record': record}, {'submission_id': rid, 'basis': path + '#' + field})
    for path, receipt in sorted(history.items()):
        if family(path) not in (*CLOSURES, 'maintenance'):
            continue
        record_ids = sorted({Path(p).stem for p in receipt.get('touched_files', [])
                             if family(p) in CANONICAL_ROOTS and Path(p).stem in selected_ids})
        meta = {k: receipt[k] for k in ('id', 'submission_id', 'completed_at', 'created_at') if k in receipt}
        receipts.append(dict(meta, path=path, sha256=knowledge.input_sha256(path), record_ids=record_ids))
        gap_fields = ('follow_up_gaps', 'deferred') if family(path) == 'maintenance' or receipt.get('submission_id') in direct_runs else ()
        for field in gap_fields:
            for record in receipt.get(field, []):
                aggregate(sections['gaps'], {'record': record}, {'basis': path + '#/' + field})
        if family(path) in CLOSURES and receipt['submission_id'] in direct_runs:
            dispositions = [d for d in receipt['claim_dispositions'] if d['disposition'] in ('rejected', 'deferred')]
            if dispositions:
                source = admitted_input_path(receipt)
                run = history[source]
                if 'edition' in receipt and (knowledge.pinned or source_repo is not None):
                    run = producer_submission(knowledge, scope.submission_inputs(source), source, source_repo)
                claims = [c for c in run['claims'] if c['id'] in {d['candidate_id'] for d in dispositions}]
                eids = {eid for c in claims for eid in c['evidence_ids']}
                evidence = [e for e in run['evidence'] if e['id'] in eids]
                sids = {sid for e in evidence for sid in e['source_ids']}
                proposals.append({'submission_id': run['id'], 'basis': path,
                    'dispositions': dispositions, 'claims': claims, 'evidence': evidence,
                    'sources': [{k: v[k] for k in ('id', 'kind', 'title', 'uri', 'locator', 'access')} for v in run['sources'] if v['id'] in sids]})
    return copy.deepcopy({'schema_version': '1.2', 'kind': 'resolvent.research-state',
        'repository': repository, 'build': dict(knowledge.build), 'model_sha256': knowledge.model_sha256,
        'question': {'reference': reference, 'recorded_texts': question_texts},
        'selection': {'kind': selection_kind, 'reference': reference, 'reference_pointer': reference_pointer,
                      'matched_submission_ids': sorted(direct_runs), 'rule': 'question_claims_and_support_chains'},
        **{kind: [knowledge.by_id[i][1] for i in sorted(grouped[kind])] for kind in CANONICAL_ROOTS},
        'assessments': {cid: knowledge.assessment(cid) for cid in sorted(grouped['claims'])},
        'worth': {cid: report for cid in sorted(grouped['claims'])
                  if (report := claim_worth_report(knowledge.by_id[cid][1], lambda i: knowledge.by_id[i][1])) is not None},
        'references': list(references.values()), 'reviewed_papers': list(reviewed.values()),
        'review_coverage': {'submissions': coverage, 'unidentified_references': list(unidentified.values()),
            'other_reviews': list(other_reviews.values()),
            'interpretation': 'reviewed_papers contains producer-reported substantive coverage only. Other reviews remain partial or uncertain. unidentified_references are recorded publications without a usable ID: their coverage is unknown and they cannot join a review. Research validity and independence are not established by this export.'},
        'rejected_deferred_findings': proposals, 'provenance': {'submissions': submissions, 'receipts': receipts},
        **{kind: list(values.values()) for kind, values in sections.items()},
        'coverage': {'exhaustive': False, 'omissions': [
            'Graph neighbours outside the question claims and material absent from the selected revision.',
            'Full producer submissions, display/encoding payloads, file inventories, download metadata and rejected-proposal source excerpts are omitted; pinned provenance identifies the originals.',
            'Exact duplicate reference, review and gap display records are combined with all occurrence origins; this establishes no independent evidence.',
            'No semantic contradiction discovery or verification of producer research was performed.'],
            'omitted_record_counts': {kind: knowledge.record_counts[kind] - len(grouped[kind]) for kind in CANONICAL_ROOTS},
            'review_scope': 'explicit_question_submissions_only',
            'producer_material_input': 'original_git_json' if source_repo is not None else 'compiled_json_values',
            'unknown_paper_coverage': 'Absence of a review record never means a paper was not reviewed.',
            'source_identity': 'Native source IDs, URIs, locators, passages and access are retained; inspection and hashes do not establish substantive review or independence.'}})


def research_state(knowledge, reference, *, repository, reference_pointer=None, source_repo=None, complete=False, offset=0, max_bytes=32768):
    if type(complete) is not bool:
        raise Invalid('complete must be boolean')
    state = export_state(knowledge, reference, repository=repository, reference_pointer=reference_pointer, source_repo=source_repo)
    if complete:
        if offset != 0:
            raise Invalid('Complete export cannot resume at an offset')
        return state
    text = json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2)
    return text_page(knowledge, 'research_state', text, offset=offset, max_bytes=max_bytes,
                       include_truncated=True,
                       research_state_schema='1.2', state_sha256=sha256(text.encode()))
