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
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.model import (MAX_FILE_BYTES, Invalid, digest, edition_number, edition_path, fail, family, indexes, load_state,
                           read_data, validate_state)
from scripts.multipart import part_path
from scripts.temporal import merge_temporal, temporal_scope
from scripts.model_operations import (GroupedCycle, apply_operations, check_merges, current_assessments, equivalence_groups,
                                     model_digest, operation_records)
from scripts.recent_recovery import cycle_blocks, pending_recoveries, replay_operations
from scripts.studies import (canonical_envelope, claim_worth_report, comparable, joined_envelope, lowered_claims,
                             planned_studies, revealed_sharing, spans_fit)

NAMESPACE = uuid.UUID('f546a1e4-a5b6-4a1d-9b85-d348abf54b03')
FAMILIES = ('claims', 'evidence', 'sources', 'graph', 'questions', 'studies', 'briefs')
PREFIX = {'claims': 'C', 'evidence': 'E', 'sources': 'S', 'graph': 'R', 'questions': 'Q', 'studies': 'T'}


class RecordDumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True  # The reader deliberately rejects YAML anchors and aliases.


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def canonical_id(run: str, group: str, local: str) -> str:
    return PREFIX[group] + '-' + uuid.uuid5(NAMESPACE, f'{run}/{group}/{local}').hex


def normalized(statement: str) -> str:
    # Only whitespace is normalized. Case, punctuation, units and scope may matter.
    return ' '.join(statement.split())


def plan_admission(state: dict[str, dict], submission_id: str, decisions: dict, policy_root: Path,
                   check_states: bool = True) -> dict[str, dict]:
    """The changes admitting `submission_id` with `decisions`. Unless `check_states` is false, the state before and
    after must both be valid; a caller re-deriving an admission whose result is validated anyway skips that."""
    if check_states:
        validate_state(state, policy_root)
    idx = indexes(state)
    fail(submission_id in idx.get('submission', {}), f'Unknown contribution: {submission_id}')
    p = idx['submission'][submission_id]
    closed_path = f"briefs/closed/{submission_id.replace('RUN-', 'BC-')}.yaml"
    edition = edition_number(p)
    is_1_4 = p['schema_version'] == '1.4'
    previous = None
    if closed_path in state:
        prior = state[closed_path]
        later = (is_1_4 and edition_number(prior) == edition - 1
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
    if extended:
        fail(decisions.get('expected_model_sha256') == model_digest(state), 'Stale model snapshot')
    expected = {c['id'] for c in p['claims']}
    fail(set(decisions['claims']) == expected, 'Decisions must cover every candidate exactly once')
    after = dict(state)
    changes: dict[str, dict] = {}
    maps = {group: {} for group in PREFIX}
    for group in ('sources', 'evidence', 'graph', 'questions'):
        input_group = 'connectors' if group == 'graph' else group
        maps[group] = {v['id']: canonical_id(submission_id, group, v['id']) for v in p[input_group]}
    maps['studies'], planned = planned_studies(idx.get('studies', {}), p.get('studies', []),
                                               lambda key: canonical_id(submission_id, 'studies', key), submission_id, edition)

    def envelope_of(candidate: dict) -> dict | None:
        if 'envelope' not in candidate:
            return None
        return canonical_envelope(candidate['envelope'], maps['studies'], maps['evidence'], maps['sources'], candidate['id'])

    joined: dict[str, tuple[dict | None, str]] = {}

    def differs(candidate: dict, cid: str, owned: bool = False) -> str | None:
        """Why the candidate cannot join the claim: its envelope's spans do not fit the claim's statement, or its
        envelope or time scope differs from what this admission has already given the claim, or, before that, from
        the claim itself unless this run is the claim's only support; else None."""
        envelope, scope = comparable(envelope_of(candidate)), temporal_scope(candidate.get('valid_time'))
        if envelope is not None and not spans_fit(candidate['envelope'], current_claims[cid]['statement']):
            return 'envelope_differs'
        if cid in joined:
            other, other_scope = joined[cid]
        elif owned:
            return None
        else:
            other = comparable(current_claims[cid].get('envelope'))
            other_scope = temporal_scope(current_claims[cid].get('valid_time'))
        if envelope is not None and other is not None and envelope != other:
            return 'envelope_differs'
        return 'scope_differs' if scope != other_scope else None

    def remember(candidate: dict, cid: str) -> None:
        envelope = comparable(envelope_of(candidate))
        found = joined.get(cid)
        joined[cid] = (envelope if found is None or found[0] is None else found[0],
                       found[1] if found else temporal_scope(candidate.get('valid_time')))

    def mapped_temporal(candidate: dict) -> dict:
        value = copy.deepcopy(candidate['valid_time'])
        for interval in value['intervals']:
            interval['evidence_ids'] = [maps['evidence'][eid] for eid in interval['evidence_ids']]
        return value
    current_claims = copy.deepcopy(idx.get('claims', {}))
    # Retired claims are not silently revived by duplicate matching.
    exact = {}
    for c in current_claims.values():
        if c['state'] == 'active':
            exact.setdefault((normalized(c['statement']), c['class']), []).append(c['id'])
    dispositions = []
    earlier: dict[str, str] = {}
    sent_before: dict[str, dict] = {}
    run_evidence: set[str] = set()
    base: dict[str, list[str]] = {}
    before: dict[str, dict] = {}
    released: dict[str, str] = {}
    if previous is not None:
        prior_input, prior_closure = previous
        earlier = {d['candidate_id']: d['claim_id'] for d in prior_closure['claim_dispositions'] if d['claim_id']}
        sent_before = {c['id']: c for c in prior_input['claims']}
        run_evidence = {canonical_id(submission_id, 'evidence', e['id']) for e in prior_input['evidence']}
        for cid in set(earlier.values()):
            before[cid] = copy.deepcopy(current_claims[cid])
            base[cid] = [e for e in current_claims[cid]['evidence_ids'] if e not in run_evidence]
    kept: set[str] = set()

    def new_claim_id(local: str) -> str:
        found = canonical_id(submission_id, 'claims', local)
        return canonical_id(submission_id, 'claims', f'{local}@{edition}') if found in current_claims else found

    run_sources = ({canonical_id(submission_id, 'sources', s['id']) for s in previous[0]['sources']}
                   if previous is not None else set())

    def without_run(claim: dict) -> None:
        provenance = claim.get('envelope', {}).get('provenance')
        for name, own in (('evidence_ids', run_evidence), ('source_ids', run_sources)):
            if provenance and name in provenance:
                provenance[name] = [v for v in provenance[name] if v not in own]
                if not provenance[name]:
                    provenance.pop(name)
        if 'valid_time' in claim:
            for interval in claim['valid_time']['intervals']:
                interval['evidence_ids'] = [v for v in interval['evidence_ids'] if v not in run_evidence]
            claim['valid_time']['intervals'] = [i for i in claim['valid_time']['intervals'] if i['evidence_ids']]
            if not claim['valid_time']['intervals'] and claim['valid_time']['status'] != 'unknown':
                claim.pop('valid_time')

    for cid in before:
        current_claims[cid]['evidence_ids'] = list(base[cid])
        without_run(current_claims[cid])

    for c in p['claims']:
        d = decisions['claims'][c['id']]
        fail(isinstance(d, dict) and set(d) <= {'action', 'target', 'reason'} and bool(d.get('reason')), 'Each decision requires a reason')
        action = d.get('action')
        fail(action in ('accept', 'merge', 'reject', 'defer'), f"Invalid disposition for {c['id']}")
        cid = None
        if c['id'] in earlier:
            target, sent = earlier[c['id']], sent_before.get(c['id'])
            same = sent is not None and normalized(sent['statement']) == normalized(c['statement'])
            owned = not base[target]
            changed = ('statement_changed' if not same else 'class_changed' if sent['class'] != c['class'] else
                       'uncertainty_changed' if sent['uncertainty'] != c['uncertainty'] else differs(c, target, owned))
            if action in ('accept', 'merge') and changed is None:
                fail(action == 'accept' or d.get('target') == target,
                     f"{c['id']}: a later edition updates its own claim; merge it into no other")
                kept.add(target)
                if owned:
                    current_claims[target].pop('envelope', None)
                    current_claims[target].pop('valid_time', None)
                    if 'valid_time' in c:
                        current_claims[target]['valid_time'] = mapped_temporal(c)
                remember(c, target)
                maps['claims'][c['id']] = target
                dispositions.append({'candidate_id': c['id'], 'disposition': 'updated', 'claim_id': target,
                                     'reason': d['reason']})
                continue
            released.setdefault(target, 'not_admitted' if action in ('reject', 'defer') else changed)
        if action == 'merge':
            cid = d.get('target')
            fail(cid in current_claims and current_claims[cid]['state'] == 'active', 'Merge target must be an active canonical claim')
            fail(c['class'] == current_claims[cid]['class'] and c['uncertainty'] == current_claims[cid]['uncertainty'] and
                 temporal_scope(c.get('valid_time')) == temporal_scope(current_claims[cid].get('valid_time')),
                 'Class, uncertainty or temporal scope differs; preserve a separate claim and compare it')
            reason = differs(c, cid)
            fail(reason is None, f"{c['id']}: its {'envelope' if reason == 'envelope_differs' else 'time scope'} differs "
                                 "from the merge target's; preserve a separate claim")
            disposition = 'merged'
        elif action == 'accept':
            match = exact.get((normalized(c['statement']), c['class']), [])
            match = [target for target in match if current_claims[target]['uncertainty'] == c['uncertainty'] and
                     temporal_scope(current_claims[target].get('valid_time')) == temporal_scope(c.get('valid_time')) and
                     differs(c, target) is None]
            fail(len(match) <= 1, f"Ambiguous existing duplicates for {c['id']}; choose merge target explicitly")
            cid = match[0] if match else new_claim_id(c['id'])
            disposition = 'merged' if match else 'created'
            exact.setdefault((normalized(c['statement']), c['class']), []).append(cid) if not match else None
            if cid not in current_claims:
                current_claims[cid] = {**copy.deepcopy(c), 'id': cid, 'evidence_ids': [], 'state': 'active'}
                if 'envelope' in c:
                    current_claims[cid]['envelope'] = envelope_of(c)
                if 'valid_time' in c:
                    current_claims[cid]['valid_time'] = mapped_temporal(c)
        else:
            disposition = 'rejected' if action == 'reject' else 'deferred'
        if cid is not None:
            remember(c, cid)
        maps['claims'][c['id']] = cid
        dispositions.append({'candidate_id': c['id'], 'disposition': disposition, 'claim_id': cid, 'reason': d['reason']})
    for local, target in earlier.items():
        if local not in maps['claims']:
            released.setdefault(target, 'missing')
    for target in kept | {cid for cid in maps['claims'].values() if cid}:
        released.pop(target, None)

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
        rec['premise_claim_ids'] = [claim_ref(v) for v in evidence['premise_claim_ids']]
        rec['claim_ids'] = []
        set_record(f"evidence/{rec['id']}.yaml", rec)
    for candidate in p['claims']:
        cid = maps['claims'][candidate['id']]
        if cid is None:
            continue
        rec = current_claims[cid]
        new_eids = [maps['evidence'][v] for v in candidate['evidence_ids']]
        rec['evidence_ids'] = sorted(set(rec['evidence_ids']) | set(new_eids))
        if 'valid_time' in candidate:
            rec['valid_time'] = merge_temporal(rec.get('valid_time'), mapped_temporal(candidate))
        if 'envelope' in candidate:
            found = envelope_of(candidate)
            fail('envelope' not in rec or comparable(rec['envelope']) == comparable(found),
                 f"{candidate['id']}: its envelope differs from the one {cid} already holds; preserve a separate claim")
            rec['envelope'] = joined_envelope(rec['envelope'], found) if 'envelope' in rec else found
        if is_1_4:
            rec['edition'] = {'submission_id': submission_id, 'number': edition}
        # A merge adds evidence, never automatically changes class/uncertainty.
        set_record(f'claims/{cid}.yaml', copy.deepcopy(rec))
        for eid in new_eids:
            e = copy.deepcopy(after[f'evidence/{eid}.yaml'])
            e['claim_ids'] = sorted(set(e['claim_ids']) | {cid})
            set_record(f'evidence/{eid}.yaml', e)
    replacement = {earlier[d['candidate_id']]: d['claim_id'] for d in dispositions
                   if d['candidate_id'] in earlier and d['disposition'] in ('created', 'merged')
                   and released.get(earlier[d['candidate_id']]) not in (None, 'missing', 'not_admitted')}
    restated = {earlier[c['id']]: c['statement'] != sent_before[c['id']]['statement']
                for c in p['claims'] if c['id'] in earlier and c['id'] in sent_before}
    moved: dict[str, str] = {}
    for target, reason in released.items():
        rec = current_claims[target]
        rec['edition'] = {'submission_id': submission_id, 'number': edition}
        if not base[target]:
            rec['evidence_ids'] = list(before[target]['evidence_ids'])
            for name in ('envelope', 'valid_time'):
                if name in before[target]:
                    rec[name] = copy.deepcopy(before[target][name])
            rec['state'] = 'withdrawn'
            if target in replacement:
                rec['replaced_by'] = replacement[target]
                successor = current_claims[replacement[target]]
                successor['replaces'] = sorted({*successor.get('replaces', []), target})
        elif target in replacement:
            moved[target] = replacement[target]
    for target, rec in before.items():
        now_ = current_claims[target]
        held = ('evidence_ids', 'envelope', 'valid_time')
        if any(now_.get(k) != rec.get(k) for k in held) and now_['state'] != 'withdrawn':
            stamp = rec.get('edition', {'submission_id': submission_id, 'number': edition - 1})
            entry = {'submission_id': stamp['submission_id'], 'edition': stamp['number'],
                     **{k: copy.deepcopy(rec[k]) for k in held if k in rec}}
            if target in moved:
                entry.update(submission_id=submission_id, edition=edition, moved_to=moved[target],
                             statement_changed=restated.get(target, False))
            now_['history'] = [*rec.get('history', []), entry]
    for target, successor in sorted(moved.items()):
        rec = current_claims[successor]
        stood = idx.get('claims', {}).get(successor)
        entry = {'submission_id': submission_id, 'edition': edition, 'moved_from': target}
        if stood is not None:
            entry.update({k: copy.deepcopy(stood[k]) for k in ('evidence_ids', 'envelope', 'valid_time') if k in stood})
        rec['history'] = [*rec.get('history', []), entry]
    for target in [*before, *(cid for cid in replacement.values())]:
        set_record(f'claims/{target}.yaml', copy.deepcopy(current_claims[target]))
    if previous is not None:
        linked = run_evidence | {maps['evidence'][e['id']] for e in p['evidence']}
        for eid in sorted(linked):
            e = copy.deepcopy(after[f'evidence/{eid}.yaml'])
            e['claim_ids'] = sorted(cid for cid, claim in current_claims.items() if eid in claim['evidence_ids'])
            set_record(f'evidence/{eid}.yaml', e)
        prior_input = previous[0]
        sent_now = {group: {x['id'] for x in p[group]} for group in ('connectors', 'questions')}
        for group, folder, closed_state in (('connectors', 'graph', 'retired'), ('questions', 'questions', 'retired')):
            for item in prior_input[group]:
                if item['id'] not in sent_now[group]:
                    rid = canonical_id(submission_id, folder, item['id'])
                    rec = copy.deepcopy(after[f'{folder}/{rid}.yaml'])
                    rec['state'] = closed_state
                    set_record(f'{folder}/{rid}.yaml', rec)
    for connector in p['connectors']:
        rec = copy.deepcopy(connector)
        rec['id'] = maps['graph'][connector['id']]
        rec['from'], rec['to'] = claim_ref(connector['from']), claim_ref(connector['to'])
        rec['evidence_ids'] = [maps['evidence'][v] for v in connector['evidence_ids']]
        rec['state'] = 'active'
        fail(rec['from'] != rec['to'], 'Duplicate resolution collapses a connector onto itself; revise the handoff')
        set_record(f"graph/{rec['id']}.yaml", rec)
    for question in p['questions']:
        rec = copy.deepcopy(question)
        rec['id'] = maps['questions'][question['id']]
        rec['claim_ids'] = [claim_ref(v) for v in question['claim_ids']]
        rec['state'] = 'open'
        set_record(f"questions/{rec['id']}.yaml", rec)
    if p['input_method'] == 'research':
        bid = submission_id.replace('RUN-', 'BR-')
        set_record(f'briefs/open/done/{bid}.yaml', {'id': bid, 'submission_id': submission_id, 'brief': p['brief']})
        set_record(f'briefs/ready/{bid}.yaml', {'id': bid, 'submission_id': submission_id, 'result': p['result']})
    canonical_claims = {r['id']: r for path, r in after.items() if family(path) == 'claims'}
    canonical_studies = {r['id']: r for path, r in after.items() if family(path) == 'studies'}
    current = current_assessments(operation_records(state))
    reassessments, worth_operations = [], []
    for claim_id in lowered_claims(canonical_claims, canonical_studies):
        claim = canonical_claims[claim_id]
        report = claim_worth_report(claim, canonical_studies.__getitem__)
        operation_id = 'worth-' + claim_id.lower()
        worth_operations.append({
            'id': operation_id, 'kind': 'reassessment', 'subject_ids': [claim_id], 'basis_ids': [submission_id],
            'uncertainty': 'medium', 'predecessors': {claim_id: current.get(claim_id)},
            'reason': (f"Run {submission_id} edition {edition} puts this claim's studies at a worth of {report['decimal']}, "
                       'below the 1.8 that low uncertainty needs; it is held at medium until maintenance reassesses it.')})
        reassessments.append({'claim_id': claim_id, 'operation_id': operation_id, 'submission_id': submission_id,
                              'edition': edition, 'uncertainty_before': 'low', 'uncertainty_after': 'medium',
                              'worth': report,
                              'sharing': revealed_sharing(claim, p.get('studies', []), maps['studies'], canonical_studies)})
    operations = []
    if worth_operations:
        operations, worth_changes = apply_operations(after, worth_operations, read_state=state)
        changes.update({path: record for path, record in worth_changes.items() if state.get(path) != record})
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
        changes.update({path: record for path, record in operation_changes.items() if state.get(path) != record})
    categorized = {mode: {g: [] for g in FAMILIES} for mode in ('created', 'updated')}
    for path in sorted(changes):
        categorized['updated' if path in state else 'created'][path.split('/')[0]].append(path)
    assessments = []
    admitted = {d['candidate_id'] for d in dispositions if d['claim_id'] is not None}
    fail(set(decisions['connection_review']) == admitted, 'Each admitted candidate needs a connection assessment')
    for local in sorted(admitted):
        r = copy.deepcopy(decisions['connection_review'][local])
        r['candidate_id'] = local
        r['considered_claim_ids'] = [claim_ref(v) for v in r.get('considered_claim_ids', [])]
        assessments.append(r)
    closure = {
        'schema_version': '1.0', 'id': submission_id.replace('RUN-', 'BC-'), 'submission_id': submission_id,
        'input_method': p['input_method'], 'submission_sha256': digest(p), 'completed_at': now(),
        'claim_dispositions': dispositions, **categorized, 'touched_files': sorted(changes),
        'connection_review': assessments, 'follow_up_gaps': decisions['follow_up_gaps'],
        'counts': {f'{n}_claims': sum(d['disposition'] == n for d in dispositions) for n in ('created', 'merged', 'rejected', 'deferred')}
    }
    closure['counts']['created_connectors'] = len(categorized['created']['graph'])
    if extended or operations:
        closure.update(schema_version='1.1', model_operations=operations,
                       model_base_sha256=decisions.get('expected_model_sha256', model_digest(state)),
                       model_decisions_sha256=digest(decisions))
    if reassessments:
        closure.update(schema_version='1.2', worth_reassessments=reassessments)
    if is_1_4:
        releases = []
        created_ids = {d['claim_id'] for d in dispositions if d['disposition'] == 'created'}
        for target, reason in sorted(released.items()):
            dependents = sorted({claim['id'] for path, claim in after.items() if family(path) == 'claims' and claim['state'] == 'active'
                                 for eid in claim['evidence_ids']
                                 if target in after[f'evidence/{eid}.yaml']['premise_claim_ids']})
            withdrawn = current_claims[target]['state'] == 'withdrawn'
            releases.append({'claim_id': target, 'reason': reason, 'withdrawn': withdrawn,
                             'replaced_by': current_claims[target].get('replaced_by'), 'dependents': dependents})
            work = [] if withdrawn else ['maintenance reassesses its grade']
            if dependents:
                work.append('maintenance rechecks the claims using it as a premise: ' + ', '.join(dependents))
            closure['follow_up_gaps'] = [*closure['follow_up_gaps'], (
                f"{target}: run {submission_id} edition {edition} " + ('withdrew it' if withdrawn else
                'no longer supports it; it keeps other runs\' evidence') + f' ({reason.replace("_", " ")})'
                + ''.join('; ' + item for item in work))]
            successor = current_claims[target].get('replaced_by')
            if successor is not None and successor not in created_ids:
                closure['follow_up_gaps'] = [*closure['follow_up_gaps'], (
                    f"{successor}: replaces {target} and gains run {submission_id} edition {edition}'s evidence; "
                    'maintenance reassesses its grade')]
        closure.update(schema_version='1.3', edition=edition)
        closure['counts'].update(updated_claims=sum(d['disposition'] == 'updated' for d in dispositions),
                                 withdrawn_claims=sum(r['withdrawn'] for r in releases),
                                 released_claims=sum(not r['withdrawn'] for r in releases))
        if releases:
            closure['releases'] = releases
        set_record(edition_path('edition_closure', closure['id'], edition), closure)
    set_record(closed_path, closure)
    if check_states:
        validate_state(after, policy_root)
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
        verify(result, text, {item['id'] for item in after.values()})  # The same check the gate applies.
        changes[brief_path(result)] = text
    return changes


def apply_changes(root: Path, changes: dict[str, dict | str]) -> None:
    """Write validated data and nightly briefs (text). Roll back already written files on ordinary I/O failure."""
    originals: dict[Path, bytes | None] = {}
    encoded={rel:value.encode('utf-8') if isinstance(value,str) else
             yaml.dump(value,Dumper=RecordDumper,sort_keys=False,allow_unicode=True).encode('utf-8')
             for rel,value in changes.items()}
    fail(all(len(data)<=MAX_FILE_BYTES for data in encoded.values()), 'Planned record exceeds the 10 MiB file limit')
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
            state = load_state(root)
            identity = Path(args.submission).stem
            if args.verified:
                from scripts.verified_admission import plan_verified
                changes = plan_verified(state, identity, root)
            else:
                fail(not (root / part_path(f'input-artefacts/{identity}.json', 1)).is_file(),
                     'Multipart contributions require mechanical admission with --verified')
                planner = plan_maintenance if identity.startswith('M-') else plan_admission
                changes = planner(state, identity, decisions, root)
            if args.apply:
                apply_changes(root, changes)
            report = {'mode': 'applied' if args.apply else 'dry_run', 'files': sorted(changes),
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
