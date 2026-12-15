#!/usr/bin/env python3
"""Materialize a reviewed handoff on a PR branch, never merge it.

Default is a dry run. --apply writes only after the complete proposed state passes
validation. Decisions must be supplied by the admission agent, not invented here,
except where resolvent.yaml opts in: there --verified admits a contribution with a
producer verification receipt mechanically (scripts/verified_admission.py).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.model import (MAX_FILE_BYTES, REVIEWED_RECORDS, Invalid, SentCopy, admission_closures, digest,
                           edition_number, edition_path, exact_copy, fail, family, indexes, keeps_editions, linkage_ids,
                           load_state, parse_data, read_data, validate_state)
from scripts.gap_finder import reviewed_editions
from scripts.multipart import part_path, read_multipart
from scripts.editions import Admission, canonical_id, dependents, local_ids, study_plan, transfers
from scripts.model_operations import (MAX_SUBJECTS, GroupedCycle, apply_operations, check_merges, current_assessments, equivalence_groups,
                                     model_digest, operation_records)
from scripts.recent_recovery import cycle_blocks, pending_recoveries, replay_operations
from scripts.studies import (admission_uncertainty, admitted_grade, answering_grades, claim_worth_report,
                             lowered_claims, revealed_sharing)

FAMILIES = ('claims', 'evidence', 'sources', 'graph', 'questions', 'studies', 'briefs')


class RecordDumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True  # The reader deliberately rejects YAML anchors and aliases.


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def plan_admission(state: dict[str, dict], submission_id: str, decisions: dict, policy_root: Path) -> dict[str, dict]:
    """Validate the proposed contribution and the state produced by its admission."""
    validate_state(state, policy_root)
    changes = admission_changes(state, submission_id, decisions, now())
    validate_state(state | changes, policy_root)
    return changes


def _review_counts(idx: dict) -> Counter[str]:
    """Count each immutable review receipt once, including direct maintenance edits."""
    folders = {folder for _, folder, _ in REVIEWED_RECORDS}
    reviews: Counter[str] = Counter()
    for receipt in admission_closures(idx):
        reviews.update(linkage_ids(receipt.get('model_operations', [])))
    for review in idx.get('maintenance', {}).values():
        if review['status'] == 'completed':
            touched = {Path(path).stem for path in review['touched_files'] if family(path) in folders}
            touched.update(linkage_ids(review.get('model_operations', [])))
            reviews.update(touched)
    return reviews


def _state_before_omission(idx: dict, sent: dict, group: str, local: str, path: str, reviews: Counter[str]) -> str | None:
    """Restore the last state only when no review superseded the omission."""
    run = sent['id']
    closure = run.replace('RUN-', 'BC-')
    for number in range(edition_number(sent) - 1, 0, -1):
        previous = idx['edition'][f'{run}/{number}']
        if any(item['id'] == local for item in previous[group]):
            return None
        receipt = idx['edition_closure'][f'{closure}/{number}']
        if path in receipt['updated'][path.split('/')[0]]:
            rid = Path(path).stem
            saved = receipt.get('retired_by_omission', {}).get(rid)
            return saved['state'] if saved and saved['reviews'] == reviews[rid] else None
    return None


def _claim_ids(values: list[str], claim_ref: Callable[[str], str]) -> list[str]:
    """Keep the first reference when distinct candidates resolve to the same claim."""
    fail(isinstance(values, list) and len(values) == len(set(values)), 'Claim references must be a list of distinct IDs')
    return list(dict.fromkeys(map(claim_ref, values)))


def _reviewed_records(state, idx, p, previous, maps, claim_ref, omitted):
    """A resend may change producer records, but never overrides an explicit review."""
    reviews = _review_counts(idx)
    for group, folder, initial in REVIEWED_RECORDS:
        old = {item['id']: item for item in previous.get(group, [])}
        for local in old.keys() - maps[folder].keys():
            path = f"{folder}/{canonical_id(p['id'], folder, local)}.yaml"
            if state[path]['state'] != 'retired':
                rid = state[path]['id']
                omitted[rid] = {'state': state[path]['state'], 'reviews': reviews[rid]}
            yield path, dict(state[path], state='retired')
        for item in p[group]:
            local = item['id']
            rid = maps[folder][local]
            path = f'{folder}/{rid}.yaml'
            prior = state.get(path)
            retired = prior and prior['state'] == 'retired'
            restore = _state_before_omission(idx, p, group, local, path, reviews) if retired else None
            rec = dict(item, id=rid, state=initial)
            if folder == 'questions':
                rec['claim_ids'] = _claim_ids(item['claim_ids'], claim_ref)
                if prior:
                    rec = dict(prior, claim_ids=rec['claim_ids'])
            else:
                rec['from'], rec['to'] = claim_ref(item['from']), claim_ref(item['to'])
                rec['evidence_ids'] = [maps['evidence'][v] for v in item['evidence_ids']]
                fail(rec['from'] != rec['to'], 'Duplicate resolution collapses a connector onto itself; revise the handoff')
                if prior and (rid in reviews or (retired and not restore)):
                    rec = dict(prior)
            if restore:
                rec['state'] = restore
            yield path, rec


def admission_changes(state: dict[str, dict], submission_id: str, decisions: dict, completed_at: str) -> dict[str, dict]:
    """The deterministic part of admission, shared with the PR check."""
    idx = indexes(state)
    fail(submission_id in idx.get('submission', {}), f'Unknown contribution: {submission_id}')
    p = idx['submission'][submission_id]
    closed_path = f"briefs/closed/{submission_id.replace('RUN-', 'BC-')}.yaml"
    edition = edition_number(p)
    keeps = keeps_editions(p)
    previous = None
    if closed_path in state:
        prior = state[closed_path]
        later = (keeps and edition_number(prior) == edition - 1
                 and p['edition']['replaces_sha256'] == prior['submission_sha256'])
        if not later:
            fail(prior['submission_sha256'] == digest(p), 'Existing closure refers to different input')
            if 'model_decisions_sha256' in prior:
                fail(prior['model_decisions_sha256'] == digest(decisions), 'Closed model decisions are immutable')
            return {}
        previous = idx['edition'][f'{submission_id}/{edition - 1}'], prior
    required = {'claims', 'connection_review', 'follow_up_gaps'}
    fail(required <= set(decisions) <= required | {'model_operations', 'expected_model_sha256'},
         'Decisions need claims, connection_review, follow_up_gaps and supported model operations only')
    extended = 'model_operations' in decisions
    base_digest = decisions.get('expected_model_sha256')
    if extended or 'expected_model_sha256' in decisions:
        fail(base_digest == model_digest(state), 'Stale model snapshot')
    expected = {c['id'] for c in p['claims']}
    fail(set(decisions['claims']) == expected, 'Decisions must cover every candidate exactly once')
    after = dict(state)
    changes: dict[str, dict] = {}
    maps = {group: local_ids(p, group) for group in ('graph', 'questions')}
    maps['studies'], planned = study_plan(idx.get('studies', {}), p)
    after_studies = {**idx.get('studies', {}), **planned}
    admission = Admission(idx.get('claims', {}), p, previous, maps, decisions['claims'],
                          answering_grades(idx.get('claims', {}), after_studies),
                          lambda claim: admitted_grade(claim, after_studies))
    maps['claims'] = admission.targets
    current_claims, dispositions, released = admission.claims, admission.dispositions, admission.released

    def claim_ref(value: str) -> str:
        if value in maps['claims']:
            fail(maps['claims'][value] is not None, f'Relationship/premise depends on rejected or deferred candidate {value}; revise handoff')
            return maps['claims'][value]
        fail(value in current_claims, f'Unresolved canonical claim {value}')
        return value

    def set_record(path: str, record: dict) -> None:
        if state.get(path) != record:
            changes[path] = record
        else:
            changes.pop(path, None)
        after[path] = record

    for source in p['sources']:
        rec = copy.deepcopy(source)
        rec['id'] = maps['sources'][source['id']]
        if 'ancestry' in rec:
            rec['ancestry']['parent_source_ids'] = [maps['sources'].get(parent, parent)
                                                   for parent in rec['ancestry']['parent_source_ids']]
        set_record(f"sources/{rec['id']}.yaml", rec)
    for record_id, record in planned.items():
        set_record(f'studies/{record_id}.yaml', record)
    for evidence in p['evidence']:
        rec = copy.deepcopy(evidence)
        rec['id'] = maps['evidence'][evidence['id']]
        rec['source_ids'] = [maps['sources'][v] for v in evidence['source_ids']]
        rec['premise_claim_ids'] = _claim_ids(evidence['premise_claim_ids'], claim_ref)
        rec['claim_ids'] = []
        set_record(f"evidence/{rec['id']}.yaml", rec)
    backlinks: dict[str, list[str]] = {eid: [] for eid in admission.evidence}
    for cid, claim in current_claims.items():
        if cid in admission.touched:
            set_record(f'claims/{cid}.yaml', claim)
        for eid in claim['evidence_ids']:
            if eid in backlinks:
                backlinks[eid].append(cid)
    for eid, linked in backlinks.items():
        path = f'evidence/{eid}.yaml'
        set_record(path, {**after[path], 'claim_ids': sorted(linked)})
    omitted: dict[str, dict] = {}
    for path, record in _reviewed_records(state, idx, p, previous[0] if previous else {}, maps, claim_ref, omitted):
        set_record(path, record)
    if p['input_method'] == 'research':
        bid = submission_id.replace('RUN-', 'BR-')
        set_record(f'briefs/open/done/{bid}.yaml', {'id': bid, 'submission_id': submission_id, 'brief': p['brief']})
        set_record(f'briefs/ready/{bid}.yaml', {'id': bid, 'submission_id': submission_id, 'result': p['result']})
    canonical_claims = {r['id']: r for path, r in after.items() if family(path) == 'claims'}
    canonical_studies = {r['id']: r for path, r in after.items() if family(path) == 'studies'}
    current = current_assessments(operation_records(state))
    reassessments, existing = [], []
    for claim_id in lowered_claims(canonical_claims, canonical_studies):
        claim = canonical_claims[claim_id]
        report = claim_worth_report(claim, canonical_studies.__getitem__)
        assert report is not None
        counted = {s['id']: canonical_studies[s['id']] for s in report['studies']}
        item = {'claim_id': claim_id, 'operation_id': None, 'submission_id': submission_id,
                'edition': edition, 'uncertainty_before': claim['uncertainty'], 'uncertainty_after': 'medium',
                'worth': report,
                'sharing': revealed_sharing(claim, p.get('studies', []), maps['studies'], counted)}
        reassessments.append(item)
        if claim_id in idx.get('claims', {}):
            existing.append(item)
        else:
            set_record(f'claims/{claim_id}.yaml', {**claim, 'uncertainty': item['uncertainty_after'],
                                                   'admission_uncertainty': copy.deepcopy(admission_uncertainty(item))})
    worth_operations = []
    for start in range(0, len(existing), MAX_SUBJECTS):
        batch = existing[start:start + MAX_SUBJECTS]
        subjects = [item['claim_id'] for item in batch]
        operation_id = 'worth-' + subjects[0].lower()
        for item in batch:
            item['operation_id'] = operation_id
        worth_operations.append({
            'id': operation_id, 'kind': 'reassessment', 'subject_ids': subjects, 'basis_ids': [submission_id],
            'uncertainty': 'medium', 'predecessors': {cid: current.get(cid) for cid in subjects},
            'reason': (f'After run {submission_id} edition {edition}, the studies of each listed claim are worth less '
                       'than 1.8, from sharing this run reveals or from the current worth rules. '
                       'Hold uncertainty at medium until maintenance reviews the evidence.')})
    operations = []
    if worth_operations:
        operations, worth_changes = apply_operations(after, worth_operations, read_state=state)
        for path, record in worth_changes.items():
            set_record(path, record)
    if 'model_operations' in decisions:
        fail(isinstance(decisions['model_operations'],list), 'Model operations must be a list')
        selected = {v for mapping in maps.values() for v in mapping.values() if v is not None}
        for review in decisions['connection_review'].values():
            selected.update(claim_ref(v) for v in review.get('considered_claim_ids', []))
        for op in decisions['model_operations']:
            fail(isinstance(op,dict) and isinstance(op.get('subject_ids'),list) and all(isinstance(v,str) for v in op['subject_ids']) and
                 set(op['subject_ids']).intersection(selected), 'Operation is outside the selected contribution')
            if op.get('kind') == 'reassessment':
                fail(set(op['subject_ids']) <= set(idx.get('claims',{})).intersection(selected),
                     'Reassess only admitted claims in the selected context')
        supplied, operation_changes = apply_operations(after, decisions['model_operations'], read_state=state)
        operations = operations + supplied
        for path, record in operation_changes.items():
            set_record(path, record)
    categorized = {mode: {g: [] for g in FAMILIES} for mode in ('created', 'updated')}
    for path in sorted(changes):
        categorized['updated' if path in state else 'created'][path.split('/')[0]].append(path)
    assessments = []
    admitted = {d['candidate_id'] for d in dispositions if d['claim_id'] is not None}
    fail(set(decisions['connection_review']) == admitted, 'Each admitted candidate needs a connection assessment')
    for local in sorted(admitted):
        r = copy.deepcopy(decisions['connection_review'][local])
        r['candidate_id'] = local
        r['considered_claim_ids'] = _claim_ids(r.get('considered_claim_ids', []), claim_ref)
        assessments.append(r)
    closure = {
        'schema_version': '1.0', 'id': submission_id.replace('RUN-', 'BC-'), 'submission_id': submission_id,
        'input_method': p['input_method'], 'submission_sha256': digest(p), 'completed_at': completed_at,
        'claim_dispositions': dispositions, **categorized, 'touched_files': sorted(changes),
        'connection_review': assessments, 'follow_up_gaps': decisions['follow_up_gaps'],
        'counts': {f'{n}_claims': sum(d['disposition'] == n for d in dispositions) for n in ('created', 'merged', 'rejected', 'deferred')}
    }
    closure['counts']['created_connectors'] = len(categorized['created']['graph'])
    if extended or operations or keeps:
        closure.update(schema_version='1.1', model_operations=operations,
                       model_base_sha256=base_digest or model_digest(state),
                       model_decisions_sha256=digest(decisions), admission_decisions=copy.deepcopy(decisions))
    if reassessments:
        closure.update(schema_version='1.2', worth_reassessments=reassessments)
    if keeps:
        releases = []
        moved = transfers(previous[1] if previous else {}, dispositions)
        closure['follow_up_gaps'] = list(closure['follow_up_gaps'])
        for rid in linkage_ids(operations):
            omitted.pop(rid, None)
        if omitted:
            closure['retired_by_omission'] = omitted
        if admission.answer_rechecks:
            closure['answer_rechecks'] = sorted(admission.answer_rechecks)
            closure['follow_up_gaps'].extend(
                f'{cid}: review the answers that lost evidence in this edition.'
                for cid in closure['answer_rechecks'])
        users = dependents(canonical_claims, indexes(after).get('evidence', {})) if released else {}
        for target, reason in sorted(released.items()):
            linked = sorted(users[target])
            withdrawn = current_claims[target]['state'] == 'withdrawn'
            releases.append({'claim_id': target, 'reason': reason, 'withdrawn': withdrawn,
                             'replaced_by': current_claims[target].get('replaced_by'), 'dependents': linked})
            work = [] if withdrawn else ['maintenance reassesses its grade']
            if linked:
                work.append('maintenance rechecks the claims using it as a premise: ' + ', '.join(linked))
            closure['follow_up_gaps'].append(
                f"{target}: run {submission_id} edition {edition} " + ('withdrew it' if withdrawn else
                'no longer supports it; it keeps other runs\' evidence') + f" ({reason.replace('_', ' ')})"
                + ''.join('; ' + item for item in work))
        for target in sorted(moved):
            for successor in sorted(moved[target]):
                action = f'replaces {target} and gains' if current_claims[target]['state'] == 'withdrawn' else f'gains support from {target} through'
                closure['follow_up_gaps'].append(
                    f"{successor}: {action} run {submission_id} edition {edition}'s evidence; maintenance reassesses its grade")
        closure.update(schema_version='1.3', edition=edition)
        closure['counts'].update(updated_claims=sum(d['disposition'] == 'updated' for d in dispositions),
                                 withdrawn_claims=sum(r['withdrawn'] for r in releases),
                                 released_claims=sum(not r['withdrawn'] for r in releases))
        if releases:
            closure['releases'] = releases
        set_record(edition_path('edition_closure', closure['id'], edition), closure)
    set_record(closed_path, closure)
    if keeps and edition_path('edition', submission_id, edition) not in state:
        changes[edition_path('edition', submission_id, edition)] = SentCopy(p, f'input-artefacts/{submission_id}.json')
    check_merges(state, after)
    return changes


def plan_maintenance(state, maintenance_id, decisions, policy_root):
    validate_state(state, policy_root)
    idx = indexes(state)
    fail(maintenance_id in idx.get('maintenance', {}), 'Unknown maintenance record')
    record = idx['maintenance'][maintenance_id]
    if record['status'] == 'completed':
        fail(record.get('model_decisions_sha256') == digest(decisions), 'Completed maintenance decisions are immutable')
        return {}
    required = {'expected_model_sha256', 'model_operations', 'reviewed_claim_ids'}
    fail(required <= set(decisions) <= required | {'findings', 'deferred', 'no_change_reason', 'nightly_brief',
                                                  'resume_pending'},
         'Unsupported maintenance decisions')
    recent = 'window' in record
    fail(recent == ('nightly_brief' in decisions), 'A recent pass writes a nightly brief; other maintenance does not')
    fail(decisions['expected_model_sha256'] == model_digest(state), 'Stale model snapshot')
    selected = set(record['claim_ids']) | set(record.get('subject_ids',[]))
    fail(isinstance(decisions['model_operations'],list), 'Model operations must be a list')
    proposed = decisions['model_operations']
    if 'resume_pending' in decisions:
        fail(not recent and not proposed, 'Replay in independently reviewed maintenance with no other operations')
        proposed = replay_operations(state, decisions['resume_pending'])
    groups, joined = equivalence_groups(state), set()
    for op in proposed:
        fail(isinstance(op,dict) and isinstance(op.get('subject_ids'),list) and all(isinstance(v,str) for v in op['subject_ids']),
             'Operation is outside the selected maintenance workset')
        if op.get('kind') == 'comparison' and op.get('outcome') == 'equivalent' and set(op['subject_ids']) & selected:
            # A merge may settle differing grades across every claim of the group it forms.
            joined.update(member for subject in op['subject_ids'] for member in groups.get(subject, [subject]))
    for op in proposed:
        if op.get('kind') == 'reassessment':
            fail(set(op['subject_ids']) <= selected | joined, 'Reassessment is outside the selected maintenance workset')
        else:
            fail(set(op['subject_ids']) & selected, 'Operation is outside the selected maintenance workset')
    path = f'maintenance/{maintenance_id}.yaml'
    pending = []
    remaining = proposed
    while True:
        after = dict(state)
        operations, changes = apply_operations(after, remaining)
        changes = {rel: value for rel, value in changes.items() if state.get(rel) != value}
        result = dict(record, schema_version='1.3' if recent else '1.2', status='completed',
                      model_operations=operations, model_base_sha256=decisions['expected_model_sha256'],
                      model_decisions_sha256=digest(decisions), reviewed_claim_ids=decisions['reviewed_claim_ids'],
                      touched_files=sorted(changes),
                      findings=decisions.get('findings', list(dict.fromkeys(op['reason'] for op in operations))),
                      deferred=decisions.get('deferred', []), no_change_reason=decisions.get('no_change_reason'))
        if editions := reviewed_editions(idx, result):
            result['reviewed_editions'] = editions
        if pending:
            result['pending_operations'] = sorted(pending, key=lambda block: block['operations'][0]['id'])
        if 'resume_pending' in decisions:
            result['resume_pending'] = decisions['resume_pending']
        after[path] = changes[path] = result
        blocked_by_cycle = False
        try:
            validate_state(after, policy_root, require_closure=True)
        except GroupedCycle as error:
            if not recent:
                if 'resume_pending' in decisions:
                    raise Invalid(f'{error}. The recorded judgments remain pending. Review the recorded cycle edges.') from None
                raise
            blocked_by_cycle = True
        if recent:
            from scripts.recent_additions import pass_scope
            pass_scope(record, operations, idx.get('claims', {}), equivalence_groups(after))
        check_merges(state, after)
        if not blocked_by_cycle:
            break
        by_id = {op['id']: op for op in operations}
        for blocked, edges in cycle_blocks(state, after, maintenance_id, operations):
            pending.append({'operations': [by_id[local] for local in sorted(blocked)],
                            'cycle_edges': [edges[rid] for rid in sorted(edges)]})
            remaining = [op for op in remaining if op['id'] not in blocked]
    if recent:
        # The numbers and headings are generated here; the pass supplies only its two sections.
        from scripts.nightly_brief import SECTIONS, brief_date, brief_path, recent_pass, render, verify
        fail(not any(recent_pass(other) and brief_date(other) == brief_date(result)
                     for other in idx['maintenance'].values()),
             'A recent pass for ' + brief_date(result) + ' has completed; the next window is prepared the next night')
        texts = decisions['nightly_brief']
        fail(isinstance(texts, dict) and set(texts) == set(SECTIONS) and all(isinstance(v, str) for v in texts.values()),
             'A recent pass supplies nightly_brief text for what_moved and course')
        text = render(result, {key: value.replace('\r\n', '\n').strip() for key, value in texts.items()})
        verify(result, text, after)
        changes[brief_path(result)] = text
    return changes


def check_sent(root: Path, state: dict[str, dict], submission_id: str) -> None:
    """Refuse, after planning and before anything is written, what the delta gate would refuse later: a later edition
    of a run split into parts, and a contribution whose bytes differ from its edition's copy, whether the copy was sent
    with it or written by an earlier admission."""
    found = indexes(state)
    p = found.get('submission', {}).get(submission_id)
    if p is None or not keeps_editions(p):
        return
    number = edition_number(p)
    sent, kept = f'input-artefacts/{submission_id}.json', edition_path('edition', submission_id, number)
    folder = root / 'input-artefacts'
    split = [*folder.glob(f'{submission_id}.part-*'), *(folder / 'editions' / submission_id).glob('*.part-*')]
    fail(number == 1 or not split,
         f'{submission_id}: a later edition of a run split into parts is not supported yet (autonomio/resolvent#93)')
    if kept in state:
        files = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).digest()
                 for path in (root / sent, root / kept, *split) if path.is_file()}
        closure = found.get('closure', {}).get(submission_id.replace('RUN-', 'BC-'))
        if closure is not None and edition_number(closure) >= number:
            fail(exact_copy(files, kept, sent), f'{sent}: its bytes differ from {kept}, the copy admission wrote for '
                                                f'edition {number}; restore them')
        fail(exact_copy(files, kept, sent), f'{kept}: the copy sent with edition {number} differs from {sent}; '
                                            'remove it and admission writes the exact copy')


def sent_files(root: Path, submission_id: str) -> dict[str, bytes]:
    """The SHA-256 of a contribution's file and of each of its multipart parts, as they are now."""
    folder = root / 'input-artefacts'
    paths = [folder / f'{submission_id}.json', *folder.glob(f'{submission_id}.part-*')]
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).digest()
            for path in paths if path.is_file()}


def encode_changes(root: Path, changes: dict[str, dict | str]) -> dict[str, bytes]:
    """The bytes of every file the changes write: records as YAML, nightly briefs as text, and each edition admitted
    as the exact bytes of its contribution with its parts."""
    encoded: dict[str, bytes] = {}
    for rel, value in changes.items():
        if isinstance(value, SentCopy):
            fail(value.planned in (None, sent_files(root, Path(value.source).stem)),
                 f'{value.source} changed after its admission was planned')
            sent = (root / value.source).read_bytes()
            encoded[rel] = sent
            record = parse_data(sent.decode('utf-8'), Path(value.source))
            if 'multipart_version' in record:
                parts = {part_path(value.source, i): (root / part_path(value.source, i)).read_bytes()
                         for i in range(1, len(record['parts']) + 1)}
                record = read_multipart(value.source, record, set(parts), parts.__getitem__)
                encoded.update({part_path(rel, i): data for i, data in enumerate(parts.values(), 1)})
            else:
                parts = {}
            read = {path: hashlib.sha256(data).digest() for path, data in {value.source: sent, **parts}.items()}
            fail(digest(record) == digest(value) and value.planned in (None, read),
                 f'{value.source} changed after its admission was planned')
        else:
            encoded[rel] = (value.encode('utf-8') if isinstance(value, str) else
                            yaml.dump(value, Dumper=RecordDumper, sort_keys=False, allow_unicode=True).encode('utf-8'))
    fail(all(len(data)<=MAX_FILE_BYTES for data in encoded.values()), 'Planned record exceeds the 10 MiB file limit')
    return encoded


def apply_changes(root: Path, changes: dict[str, dict | str]) -> list[str]:
    """Write the encoded changes and return every path written. Roll back already written files on ordinary I/O
    failure."""
    originals: dict[Path, bytes | None] = {}
    encoded = encode_changes(root, changes)
    try:
        for rel, data in encoded.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            originals[path] = path.read_bytes() if path.exists() else None
            temporary = path.with_suffix(path.suffix + '.tmp')
            temporary.write_bytes(data)
            os.replace(temporary, path)
    except OSError:
        for path, original in originals.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(original)
            path.with_suffix(path.suffix + '.tmp').unlink(missing_ok=True)
        raise
    return sorted(encoded)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('submission', help='RUN-ID, M-ID or its input/maintenance file')
    parser.add_argument('--root', type=Path, default=Path('.'))
    supplied = parser.add_mutually_exclusive_group(required=True)
    supplied.add_argument('--decisions', type=Path, help='Admission-agent decisions JSON, see docs/AGENT_JOBS.md')
    supplied.add_argument('--verified', action='store_true',
                          help='Mechanical admission of a contribution with a producer verification receipt, where '
                               'resolvent.yaml sets verified_contributions: true; takes no decisions')
    parser.add_argument('--apply', action='store_true', help='Apply validated changes; default is dry run')
    args = parser.parse_args()
    try:
        decisions = None if args.verified else read_data(args.decisions)
        root = args.root.resolve()
        if args.verified:
            from scripts.verified_admission import enabled
            fail(enabled(root), 'Mechanical admission is off in this world: resolvent.yaml must set '
                                'verified_contributions: true through a governance PR. Use admission-agent decisions.')
        lockdir = root / '.resolvent'
        lockdir.mkdir(exist_ok=True)
        lock = lockdir / 'admission.lock'
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise Invalid('Another admission is running in this checkout; use a separate worktree')
        try:
            os.close(fd)
            identity = Path(args.submission).stem
            planned = sent_files(root, identity)
            state = load_state(root)
            if args.verified:
                from scripts.verified_admission import plan_verified
                changes = plan_verified(state, identity, root)
            else:
                fail(not (root / part_path(f'input-artefacts/{identity}.json', 1)).is_file(),
                     'Multipart contributions require mechanical admission with --verified')
                planner = plan_maintenance if identity.startswith('M-') else plan_admission
                changes = planner(state, identity, decisions, root)
            for value in changes.values():
                if isinstance(value, SentCopy):
                    value.planned = planned
            check_sent(root, state, identity)
            files = apply_changes(root, changes) if args.apply else sorted(encode_changes(root, changes))
            report = {'mode': 'applied' if args.apply else 'dry_run', 'files': files,
                      'already_processed': not bool(changes)}
            if identity.startswith('M-'):
                receipts = indexes(state)['maintenance']
                path = f'maintenance/{identity}.yaml'
                receipts[identity] = changes.get(path, receipts[identity])
                pending = {ref: block for ref, block in pending_recoveries(receipts.values()).items()
                           if block['workset_id'] == identity}
                if pending:
                    report['pending_operations'] = pending
            print(json.dumps(report, indent=2))
        finally:
            lock.unlink(missing_ok=True)
    except (Invalid, OSError, ValueError, TypeError, KeyError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
