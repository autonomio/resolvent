"""Resolve candidates against the support that remains after replacing one run's contribution."""
from __future__ import annotations

import copy
import uuid
from collections import defaultdict
from collections.abc import Callable
from graphlib import TopologicalSorter

from scripts.model import PREFIXES, Invalid, digest, edition_number, fail, keeps_editions
from scripts.envelopes import canonical_envelope, comparable, joined_envelope, spans_fit, writes_forms
from scripts.studies import planned_studies
from scripts.temporal import merge_temporal, temporal_scope

NAMESPACE = uuid.UUID('f546a1e4-a5b6-4a1d-9b85-d348abf54b03')
SUPPORT = ('evidence_ids', 'envelope', 'valid_time', 'answers')


def canonical_id(run: str, group: str, local: str) -> str:
    """Derive a stable record ID within one run and record family."""
    return PREFIXES[group] + '-' + uuid.uuid5(NAMESPACE, f'{run}/{group}/{local}').hex


def local_ids(sent: dict, group: str) -> dict:
    """Map local record names to canonical IDs."""
    records = sent['connectors' if group == 'graph' else group]
    return {v['id']: canonical_id(sent['id'], group, v['id']) for v in records}


def support_ids(sent: dict, claims: dict) -> dict:
    """Keep the same IDs for unchanged support. A change to the record or a reference gives it a new ID."""
    if not keeps_editions(sent):
        return {group: local_ids(sent, group) for group in ('sources', 'evidence')}
    sources = {s['id']: s for s in sent['sources']}
    parents = {sid: s.get('ancestry', {}).get('parent_source_ids', []) for sid, s in sources.items()}
    source_ids: dict[str, str] = {}
    evidence_ids: dict[str, str] = {}
    for sid in TopologicalSorter(parents).static_order():
        if sid in sources:
            refs = [source_ids.get(parent, parent) for parent in parents[sid]]
            source_ids[sid] = canonical_id(sent['id'], 'sources', digest([sources[sid], refs]))
    for evidence in sent['evidence']:
        refs = [source_ids[sid] for sid in evidence['source_ids']]
        premises = [claims.get(cid, cid) for cid in evidence['premise_claim_ids']]
        evidence_ids[evidence['id']] = canonical_id(sent['id'], 'evidence', digest([evidence, refs, premises]))
    return {'sources': source_ids, 'evidence': evidence_ids}


def study_plan(existing: dict, sent: dict) -> tuple[dict, dict]:
    """Resolve the study IDs and prepare the records this edition will write."""
    run = sent['id']
    return planned_studies(existing, sent.get('studies', []), lambda key: canonical_id(run, 'studies', key),
                           run, edition_number(sent))


def dependents(claims: dict, evidence: dict) -> dict:
    """Index active claims by the premises their evidence uses."""
    index = defaultdict(set)
    for cid, claim in claims.items():
        if claim['state'] == 'active':
            for eid in claim['evidence_ids']:
                for premise in evidence[eid]['premise_claim_ids']:
                    index[premise].add(cid)
    return index


def identity(claim: dict) -> tuple[str, str]:
    """Return the normalized statement and claim class used for matching."""
    return ' '.join(claim['statement'].split()), claim['class']


def change_reason(before: dict, after: dict) -> str | None:
    """Identify the first change that prevents an in-place update."""
    if identity(before)[0] != identity(after)[0]:
        return 'statement_changed'
    for field in ('class', 'uncertainty'):
        if before[field] != after[field]:
            return field + '_changed'
    return None


def release_candidates(earlier: dict, targets: dict) -> dict[str, str]:
    """Choose the first admitted successor in submission order, falling back to a refusal."""
    chosen: dict[str, str] = {}
    for local, destination in targets.items():
        prior = earlier.get(local)
        if prior and (prior not in chosen or (destination and not targets[chosen[prior]])):
            chosen[prior] = local
    return chosen


def mapped(candidate: dict, maps: dict) -> dict:
    """Resolve local references in the candidate without changing the submission."""
    result = copy.deepcopy(candidate)
    result['evidence_ids'] = [maps['evidence'][v] for v in candidate['evidence_ids']]
    for interval in result.get('valid_time', {}).get('intervals', []):
        interval['evidence_ids'] = [maps['evidence'][v] for v in interval['evidence_ids']]
    if 'envelope' in result:
        result['envelope'] = canonical_envelope(candidate['envelope'], maps['studies'], maps['evidence'],
                                                maps['sources'], candidate['id'])
    return result


def detach(claim: dict, evidence: set, sources: set) -> None:
    """Remove one run’s support before applying its next edition."""
    claim['evidence_ids'] = sorted(set(claim['evidence_ids']) - evidence)
    for interval in claim.get('valid_time', {}).get('intervals', []):
        interval['evidence_ids'] = sorted(set(interval['evidence_ids']) - evidence)
    provenance = claim.get('envelope', {}).get('provenance', {})
    for name, removed in (('evidence_ids', evidence), ('source_ids', sources)):
        if name in provenance:
            remaining = [v for v in provenance.pop(name) if v not in removed]
            if remaining:
                provenance[name] = remaining


def difference(claim: dict, candidate: dict, *, exact: bool = False, updating: bool = False,
               forms: bool = False) -> str | None:
    """Explain why the incoming scope or envelope cannot join this claim; its spans are read as the sending protocol
    reads them, with `forms` from 1.6."""
    incoming, held = candidate.get('envelope'), claim.get('envelope')
    if incoming is not None and not spans_fit(incoming, claim['statement'], forms=forms):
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
    """Add the candidate’s evidence and provenance to the receiving claim."""
    if not claim['evidence_ids']:
        claim.pop('valid_time', None)
        claim.pop('envelope', None)
    claim['evidence_ids'] = sorted(set(claim['evidence_ids']) | set(candidate['evidence_ids']))
    if 'valid_time' in candidate:
        claim['valid_time'] = merge_temporal(claim.get('valid_time'), candidate['valid_time'])
    if 'envelope' in candidate:
        value = candidate['envelope']
        claim['envelope'] = joined_envelope(claim['envelope'], value) if 'envelope' in claim else value


def history_links(previous: tuple, sent: dict, dispositions: list[dict], withdrawn: set) -> dict:
    """Link both ends of each transfer that leaves the original claim active."""
    prior, closure = previous
    earlier = {d['candidate_id']: d['claim_id'] for d in closure['claim_dispositions']}
    before = {c['id']: c for c in prior['claims']}
    after = {c['id']: c for c in sent['claims']}
    links = defaultdict(set)
    for disposition in dispositions:
        local = disposition['candidate_id']
        old, new = earlier.get(local), disposition['claim_id']
        if old and new and old != new and old not in withdrawn:
            changed = change_reason(before[local], after[local]) == 'statement_changed'
            links[old].add(('moved_to', new, changed))
            links[new].add(('moved_from', old, changed))
    return links


class Admission:
    """Resolve each candidate once. Later candidates see exactly what earlier ones contributed."""

    def __init__(self, claims: dict, sent: dict, previous: tuple | None, maps: dict, decisions: dict,
                 grades: dict[str, set[str]] | None = None, admitted: Callable[[dict], str] | None = None):
        self.run, self.number = sent['id'], edition_number(sent)
        self.forms = writes_forms(sent)
        self.grades = grades or {}
        self.admitted = admitted or (lambda claim: claim['uncertainty'])
        self.claims = dict(claims)
        self.matches = defaultdict(list)
        for cid, claim in self.claims.items():
            if claim['state'] == 'active':
                self.matches[identity(claim)].append(cid)

        earlier = self._detach(previous)
        departures = self._destinations(sent, maps['studies'], decisions, earlier)
        self._attach(sent, maps, claims)
        self._finish(sent, claims, previous, set(earlier.values()), departures)

    def _detach(self, previous: tuple | None) -> dict:
        self.previous, earlier = {}, {}
        self.evidence = set()
        if previous:
            prior, closure = previous
            self.previous = {v['id']: v for v in prior['claims']}
            earlier = {d['candidate_id']: d['claim_id'] for d in closure['claim_dispositions'] if d['claim_id']}
            support = support_ids(prior, earlier)
            evidence = set(support['evidence'].values())
            sources = set(support['sources'].values())
            self.evidence.update(evidence)
            for cid in set(earlier.values()):
                self.claims[cid] = copy.deepcopy(self.claims[cid])
                detach(self.claims[cid], evidence, sources)

        return earlier

    def _destinations(self, sent: dict, studies: dict, decisions: dict, earlier: dict) -> dict:
        """Match statements and scope before resolving any evidence that cites a local premise."""
        self.profiles = dict(self.claims)
        self.dispositions, self.targets = [], {}
        reasons = {}
        for raw in sent['claims']:
            local = raw['id']
            decision, prior_id = decisions[local], earlier.get(local)
            profile = dict(raw)
            envelope = comparable(raw.get('envelope'))
            if envelope is not None:
                profile['envelope'] = canonical_envelope(envelope, studies, {}, {}, local)
            cid, action, reason = self.resolve(profile, decision, prior_id)
            if cid:
                if cid in self.profiles:
                    target = dict(self.profiles[cid])
                    attach(target, profile)
                    self.profiles[cid] = target
                else:
                    self.profiles[cid] = dict(profile, id=cid, state='active')
            self.targets[local] = cid
            self.dispositions.append(dict(candidate_id=local, disposition=action, claim_id=cid, reason=decision['reason']))
            reasons[local] = reason

        return {prior: (reasons[local], self.targets[local])
                for prior, local in release_candidates(earlier, self.targets).items()}

    def _attach(self, sent: dict, maps: dict, claims: dict) -> None:
        maps.update(support_ids(sent, self.targets))
        self.evidence.update(maps['evidence'].values())
        for raw in sent['claims']:
            cid = self.targets[raw['id']]
            if cid is None:
                continue
            candidate = mapped(raw, maps)
            if cid not in self.claims:
                self.claims[cid] = dict(candidate, id=cid, evidence_ids=[], state='active')
            elif self.claims[cid] is claims.get(cid):
                self.claims[cid] = copy.deepcopy(claims[cid])
            attach(self.claims[cid], candidate)

    def _finish(self, sent: dict, claims: dict, previous: tuple | None, supported: set, departures: dict) -> None:
        self.released = {}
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
        self.answer_rechecks: set[str] = set()
        withdrawn = {cid for cid in self.released if self.claims[cid]['state'] == 'withdrawn'}
        links = history_links(previous, sent, self.dispositions, withdrawn) if previous else {}
        for cid in self.touched:
            claim = self.claims[cid]
            if keeps_editions(sent):
                claim['edition'] = dict(submission_id=self.run, number=self.number)
            if 'edition' in claim:
                self._record_support(claim, claims.get(cid), links.get(cid))

    def _record_support(self, claim: dict, old: dict | None, links: set | None) -> None:
        """Save the previous support and any transfers in the claim’s history."""
        if claim['state'] == 'withdrawn':
            return
        if 'answers' in claim:
            evidence = set(claim['evidence_ids'])
            kept = [a for a in claim['answers'] if evidence.issuperset(a['evidence_ids'])]
            if len(kept) != len(claim['answers']):
                self.answer_rechecks.add(claim['id'])
                if kept:
                    claim['answers'] = kept
                else:
                    del claim['answers']
        if not links and (not old or all(old.get(k) == claim.get(k) for k in SUPPORT)):
            return
        snapshot = old or claim
        stamp = snapshot.get('edition', claim['edition'])
        entry = dict(submission_id=stamp['submission_id'], edition=stamp['number'],
                     **{k: snapshot[k] for k in SUPPORT if k in snapshot})
        history = claim.setdefault('history', [])
        if links:
            for direction, other, changed in sorted(links):
                history.append(copy.deepcopy({**entry, direction: other, 'moved_in': claim['edition'],
                                              'statement_changed': changed}))
        else:
            history.append(entry)

    def resolve(self, candidate: dict, decision: dict, prior_id: str | None) -> tuple:
        """Choose the destination, disposition and reason for a candidate."""
        local = candidate['id']
        fail(isinstance(decision, dict) and set(decision) <= {'action', 'target', 'reason'} and bool(decision.get('reason')),
             'Each decision requires a reason')
        action = decision.get('action')
        if action in ('reject', 'defer'):
            return None, 'rejected' if action == 'reject' else 'deferred', 'not_admitted'
        fail(action in ('accept', 'merge'), f'Invalid disposition for {local}')

        reason, strict = None, False
        if prior_id:
            prior = self.profiles[prior_id]
            reason = change_reason(self.previous[local], candidate)
            strict = 'envelope' in self.previous[local] or 'envelope' in candidate
            reason = reason or difference(prior, candidate, exact=strict, updating=True, forms=self.forms)
            if not reason:
                fail(action == 'accept' or decision.get('target') == prior_id,
                     f'{local}: a later edition updates its own claim; merge it into no other')
                return prior_id, 'updated', None
            strict = bool(prior['evidence_ids']) and comparable(prior.get('envelope')) != comparable(candidate.get('envelope'))

        def answers(target: dict) -> bool:
            return self.admitted(candidate) in self.grades.get(target['id'], {self.admitted(target)})

        def matches(target: dict) -> bool:
            return (answers(target)
                    and difference(target, candidate, exact=strict, forms=self.forms) is None)

        if action == 'merge':
            cid = decision.get('target')
            target = self.profiles.get(cid)
            if target is None or target['state'] != 'active':
                raise Invalid('Merge target must be an active canonical claim')
            fail(target['class'] == candidate['class'] and answers(target)
                 and temporal_scope(target.get('valid_time')) == temporal_scope(candidate.get('valid_time')),
                 'Class, uncertainty or temporal scope differs; preserve a separate claim and compare it')
            fail(cid != prior_id and matches(target),
                 f"{local}: its envelope differs from the merge target's; preserve a separate claim")
        else:
            choices = [cid for cid in self.matches[identity(candidate)] if cid != prior_id and matches(self.profiles[cid])]
            fail(len(choices) <= 1, f'Ambiguous existing duplicates for {local}; choose merge target explicitly')
            if not choices:
                cid = canonical_id(self.run, 'claims', local)
                if cid in self.profiles:
                    cid = canonical_id(self.run, 'claims', f'{local}@{self.number}')
                fail(cid not in self.profiles, f'{local}: canonical claim ID already in use')
                self.matches[identity(candidate)].append(cid)
                return cid, 'created', reason
            cid = choices[0]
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
