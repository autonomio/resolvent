"""Resolve candidates against the support that remains after replacing one run's contribution."""
from __future__ import annotations

import copy
import uuid
from collections import defaultdict

from scripts.model import PREFIXES, edition_number, fail
from scripts.envelopes import canonical_envelope, comparable, joined_envelope, spans_fit
from scripts.studies import planned_studies
from scripts.temporal import merge_temporal, temporal_scope

NAMESPACE = uuid.UUID('f546a1e4-a5b6-4a1d-9b85-d348abf54b03')
SUPPORT = ('evidence_ids', 'envelope', 'valid_time')


def canonical_id(run: str, group: str, local: str) -> str:
    return PREFIXES[group] + '-' + uuid.uuid5(NAMESPACE, f'{run}/{group}/{local}').hex


def local_ids(sent: dict, group: str) -> dict:
    records = sent['connectors' if group == 'graph' else group]
    return {v['id']: canonical_id(sent['id'], group, v['id']) for v in records}


def study_plan(existing: dict, sent: dict) -> tuple[dict, dict]:
    run = sent['id']
    return planned_studies(existing, sent.get('studies', []), lambda key: canonical_id(run, 'studies', key),
                           run, edition_number(sent))


def dependents(claims: dict, evidence: dict) -> dict:
    index = defaultdict(set)
    for cid, claim in claims.items():
        if claim['state'] == 'active':
            for eid in claim['evidence_ids']:
                for premise in evidence[eid]['premise_claim_ids']:
                    index[premise].add(cid)
    return index


def identity(claim: dict) -> tuple[str, str]:
    return ' '.join(claim['statement'].split()), claim['class']


def change_reason(before: dict, after: dict) -> str | None:
    if identity(before)[0] != identity(after)[0]:
        return 'statement_changed'
    for field in ('class', 'uncertainty'):
        if before[field] != after[field]:
            return field + '_changed'
    return None


def mapped(candidate: dict, maps: dict) -> dict:
    result = copy.deepcopy(candidate)
    result['evidence_ids'] = [maps['evidence'][v] for v in candidate['evidence_ids']]
    for interval in result.get('valid_time', {}).get('intervals', []):
        interval['evidence_ids'] = [maps['evidence'][v] for v in interval['evidence_ids']]
    if 'envelope' in result:
        result['envelope'] = canonical_envelope(candidate['envelope'], maps['studies'], maps['evidence'],
                                                maps['sources'], candidate['id'])
    return result


def detach(claim: dict, evidence: set, sources: set) -> None:
    claim['evidence_ids'] = sorted(set(claim['evidence_ids']) - evidence)
    for interval in claim.get('valid_time', {}).get('intervals', []):
        interval['evidence_ids'] = sorted(set(interval['evidence_ids']) - evidence)
    provenance = claim.get('envelope', {}).get('provenance', {})
    for name, removed in (('evidence_ids', evidence), ('source_ids', sources)):
        if name in provenance:
            remaining = [v for v in provenance.pop(name) if v not in removed]
            if remaining:
                provenance[name] = remaining


def difference(claim: dict, candidate: dict, *, exact: bool = False, updating: bool = False) -> str | None:
    incoming, held = candidate.get('envelope'), claim.get('envelope')
    if incoming is not None and not spans_fit(incoming, claim['statement']):
        return 'envelope_differs'
    if updating and not claim['evidence_ids']:
        return None
    if exact or (incoming is not None and held is not None):
        if comparable(incoming) != comparable(held):
            return 'envelope_differs'
    if temporal_scope(candidate.get('valid_time')) != temporal_scope(claim.get('valid_time')):
        return 'scope_differs'
    return None


def attach(claim: dict, candidate: dict) -> None:
    if not claim['evidence_ids']:
        claim.pop('valid_time', None)
        claim.pop('envelope', None)
    claim['evidence_ids'] = sorted(set(claim['evidence_ids']) | set(candidate['evidence_ids']))
    if 'valid_time' in candidate:
        claim['valid_time'] = merge_temporal(claim.get('valid_time'), candidate['valid_time'])
    if 'envelope' in candidate:
        value = candidate['envelope']
        claim['envelope'] = joined_envelope(claim['envelope'], value) if 'envelope' in claim else value


class Admission:
    """Resolve each candidate once. Later candidates see exactly what earlier ones contributed."""

    def __init__(self, claims: dict, sent: dict, previous: tuple | None, maps: dict, decisions: dict):
        self.run, self.number = sent['id'], edition_number(sent)
        self.claims = copy.deepcopy(claims)
        self.matches = defaultdict(list)
        for cid, claim in self.claims.items():
            if claim['state'] == 'active':
                self.matches[identity(claim)].append(cid)

        self.previous, earlier = {}, {}
        self.evidence = set(maps['evidence'].values())
        if previous:
            prior, closure = previous
            self.previous = {v['id']: v for v in prior['claims']}
            earlier = {d['candidate_id']: d['claim_id'] for d in closure['claim_dispositions'] if d['claim_id']}
            evidence = set(local_ids(prior, 'evidence').values())
            sources = set(local_ids(prior, 'sources').values())
            self.evidence.update(evidence)
            for cid in set(earlier.values()):
                detach(self.claims[cid], evidence, sources)

        self.dispositions, self.targets = [], {}
        departures, moved = {}, defaultdict(set)
        for raw in sent['claims']:
            local = raw['id']
            decision, prior_id = decisions[local], earlier.get(local)
            cid, action, reason = self.resolve(mapped(raw, maps), decision, prior_id)
            self.targets[local] = cid
            self.dispositions.append(dict(candidate_id=local, disposition=action, claim_id=cid, reason=decision['reason']))
            if prior_id and cid != prior_id:
                departures.setdefault(prior_id, (reason, cid))
                if cid:
                    moved[prior_id].add(cid)

        self.released = {}
        supported = set(earlier.values())
        held = set(self.targets.values()) - {None}
        for cid in supported - held:
            reason, successor = departures.get(cid, ('missing', None))
            self.released[cid] = reason
            if not self.claims[cid]['evidence_ids']:
                self.claims[cid] = {**claims[cid], 'state': 'withdrawn'}
                if successor:
                    self.claims[cid]['replaced_by'] = successor
                    target = self.claims[successor]
                    target['replaces'] = sorted({*target.get('replaces', []), cid})

        self.touched = held | self.released.keys()
        if sent['schema_version'] == '1.4':
            for cid in self.touched:
                self.stamp(self.claims[cid], claims.get(cid) if cid in supported else None, moved.get(cid))

    def stamp(self, claim: dict, old: dict | None, moved: set | None) -> None:
        claim['edition'] = dict(submission_id=self.run, number=self.number)
        if old and claim['state'] != 'withdrawn' and any(old.get(k) != claim.get(k) for k in SUPPORT):
            stamp = old['edition']
            entry = dict(submission_id=stamp['submission_id'], edition=stamp['number'],
                         **{k: old[k] for k in SUPPORT if k in old})
            if moved:
                entry['support_moved'] = dict(submission_id=self.run, edition=self.number, claim_ids=sorted(moved))
            claim.setdefault('history', []).append(entry)

    def resolve(self, candidate: dict, decision: dict, prior_id: str | None) -> tuple:
        local = candidate['id']
        fail(isinstance(decision, dict) and set(decision) <= {'action', 'target', 'reason'} and bool(decision.get('reason')),
             'Each decision requires a reason')
        action = decision.get('action')
        if action in ('reject', 'defer'):
            return None, 'rejected' if action == 'reject' else 'deferred', 'not_admitted'
        fail(action in ('accept', 'merge'), f'Invalid disposition for {local}')

        reason, strict = None, False
        if prior_id:
            prior = self.claims[prior_id]
            reason = change_reason(self.previous[local], candidate)
            strict = 'envelope' in self.previous[local] or 'envelope' in candidate
            reason = reason or difference(prior, candidate, exact=strict, updating=True)
            if not reason:
                fail(action == 'accept' or decision.get('target') == prior_id,
                     f'{local}: a later edition updates its own claim; merge it into no other')
                attach(prior, candidate)
                return prior_id, 'updated', None

        def matches(target: dict) -> bool:
            return (target['uncertainty'] == candidate['uncertainty']
                    and difference(target, candidate, exact=strict) is None)

        if action == 'merge':
            cid = decision.get('target')
            target = self.claims.get(cid)
            fail(target and target['state'] == 'active', 'Merge target must be an active canonical claim')
            fail(target['class'] == candidate['class'] and target['uncertainty'] == candidate['uncertainty']
                 and temporal_scope(target.get('valid_time')) == temporal_scope(candidate.get('valid_time')),
                 'Class, uncertainty or temporal scope differs; preserve a separate claim and compare it')
            fail(cid != prior_id and matches(target),
                 f"{local}: its envelope differs from the merge target's; preserve a separate claim")
        else:
            choices = [cid for cid in self.matches[identity(candidate)] if cid != prior_id and matches(self.claims[cid])]
            fail(len(choices) <= 1, f'Ambiguous existing duplicates for {local}; choose merge target explicitly')
            if not choices:
                cid = canonical_id(self.run, 'claims', local)
                if cid in self.claims:
                    cid = canonical_id(self.run, 'claims', f'{local}@{self.number}')
                fail(cid not in self.claims, f'{local}: canonical claim ID already in use')
                self.matches[identity(candidate)].append(cid)
                self.claims[cid] = {**candidate, 'id': cid, 'evidence_ids': [], 'state': 'active'}
                attach(self.claims[cid], candidate)
                return cid, 'created', reason
            cid = choices[0]
        attach(self.claims[cid], candidate)
        return cid, 'merged', reason


def transfers(previous: dict, dispositions: list[dict]) -> dict:
    """Existing claims that gained support when a candidate moved between claims."""
    prior = {d['candidate_id']: d['claim_id'] for d in previous.get('claim_dispositions', [])}
    created = {d['claim_id'] for d in dispositions if d['disposition'] == 'created'}
    destinations = defaultdict(set)
    for d in dispositions:
        old, new = prior.get(d['candidate_id']), d['claim_id']
        if old and old != new and d['disposition'] == 'merged' and new not in created:
            destinations[old].add(new)
    return destinations


def check_support(base: dict, index: dict, record: dict) -> None:
    """Reapply the recorded decisions to the trusted claims, including their provenance."""
    run, number = record['submission_id'], record['edition']
    sent = index['edition'][f'{run}/{number}']
    previous = None
    if number > 1:
        previous = (index['edition'][f'{run}/{number - 1}'],
                    index['edition_closure'][f"{record['id']}/{number - 1}"])
    maps = {group: local_ids(sent, group) for group in ('sources', 'evidence')}
    maps['studies'], written = study_plan(base.get('studies', {}), sent)
    for rid, study in written.items():
        fail(index.get('studies', {}).get(rid) == study, f'{run}: edition {number} does not preserve the study match for {rid}')
    actions = {'rejected': 'reject', 'deferred': 'defer', 'merged': 'merge'}
    decisions = {d['candidate_id']: dict(action=actions.get(d['disposition'], 'accept'), target=d['claim_id'],
                                         reason=d['reason']) for d in record['claim_dispositions']}
    expected = Admission(base.get('claims', {}), sent, previous, maps, decisions)
    label = f'{run}: edition {number}'
    fail(expected.dispositions == record['claim_dispositions'], f'{label} does not follow its recorded decisions')
    users = dependents(index.get('claims', {}), index.get('evidence', {})) if expected.released else {}
    for release in record.get('releases', []):
        cid = release['claim_id']
        withdrawn = expected.claims[cid]['state'] == 'withdrawn'
        linked = sorted(users[cid])
        fail(release['dependents'] == linked, f"{label} releases {cid} naming dependents {release['dependents']}; "
                                              f"the claims using it as a premise are {linked}")
        fail(release['withdrawn'] == withdrawn,
             f"{label} releases {cid} as " + ("active, but it has no" if withdrawn else "withdrawn, but it keeps")
             + " other runs' evidence")
        if withdrawn:
            fail(all(index['claims'][cid].get(k) == expected.claims[cid].get(k) for k in ('evidence_ids', 'envelope')),
                 f"{label} withdraws {cid} but changes its evidence or envelope")
        else:
            fail(expected.evidence.isdisjoint(index['claims'][cid]['evidence_ids']),
                 f"{label} releases {cid} while it still holds the run's evidence")
    for cid in expected.touched:
        actual, wanted = index['claims'][cid], expected.claims[cid]
        for key, name in (('envelope', 'an envelope'), ('valid_time', 'a valid time')):
            fail(actual.get(key) == wanted.get(key), f'{label} leaves {cid} with {name} other than the one admission derives')
        for key in ('statement', 'class', 'state', 'evidence_ids', 'history', 'edition', 'replaced_by', 'replaces'):
            fail(actual.get(key) == wanted.get(key), f'{label} leaves {cid} with inconsistent {key}')
