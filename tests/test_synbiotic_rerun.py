from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from test_claim_envelope import schema_validator
from test_model import ROOT, state_for, write_state
from test_model_operations import QueryFixture

from scripts.model import digest, edition_path, validate_delta, validate_state
from scripts import verified_admission
from scripts.verified_admission import plan_verified, verified

FIXTURES = ROOT / 'tests/fixtures/synbiotic-rerun'


def joined() -> dict:
    """Canary's latest real edition of the synbiotic rerun, sent as schema 1.4: the contribution with each claim's
    envelope from the claim-envelopes route and its study records, with Canary's own IDs mapped to the contribution's.
    Canary names evidence items (E-U-ITT.3) and papers (W2620644795); the contribution names their evidence groups
    (e1) and the passages it cites from each paper (s1 to s10)."""
    p = json.loads((FIXTURES / 'contribution-edition-3.json').read_bytes())
    envelopes = json.loads((FIXTURES / 'claim-envelopes-3.json').read_bytes())
    names = p['method_metadata']['id_map']
    passages: dict[str, list[str]] = {}
    for passage, source in names['passages'].items():
        passages.setdefault(passage.rsplit('-', 1)[0], []).append(source)

    def evidence(value: str) -> str:
        return names['evidence'][value.rsplit('.', 1)[0]]

    def sources(values: list[str]) -> list[str]:
        return list(dict.fromkeys(s for paper in values for s in passages[paper]))

    p['schema_version'] = '1.4'
    p['edition'] = {'number': 1, 'replaces_sha256': None}
    claims = {c['id']: c for c in p['claims']}
    for item in envelopes['claims']:
        envelope = copy.deepcopy(item['envelope'])
        provenance = envelope.get('provenance', {})
        if 'evidence_ids' in provenance:
            provenance['evidence_ids'] = list(dict.fromkeys(evidence(e) for e in provenance['evidence_ids']))
        if 'source_ids' in provenance:
            provenance['source_ids'] = sources(provenance['source_ids'])
        claims[names['claims'][item['claim_id']]]['envelope'] = envelope
    p['studies'] = copy.deepcopy(envelopes['studies'])
    for study in p['studies']:
        for report in study['identifiers']['reports']:
            if 'source_ids' in report:
                report['source_ids'] = sources(report['source_ids'])
    return p


def sendable() -> dict:
    """The edition as Canary must send it under the worth rule: C-W-DIRECT, graded low on one study, at medium."""
    p = joined()
    direct = p['method_metadata']['id_map']['claims']['C-W-DIRECT']
    next(c for c in p['claims'] if c['id'] == direct)['uncertainty'] = 'medium'
    return p


def from_canary() -> dict:
    """The edition as Canary prepares it for 1.4: each claim's envelope and grade and the study records, from
    Canary's contribution_envelopes.prepare at autonomio/canary 2da0b0d, numbered as the run's first 1.4 edition."""
    p = json.loads((FIXTURES / 'contribution-edition-3.json').read_bytes())
    prepared = json.loads((FIXTURES / 'canary-prepared-3.json').read_bytes())
    for claim in p['claims']:
        claim.update(prepared['claims'].get(claim['id'], {}))
    p['studies'] = prepared['studies']
    p['schema_version'] = '1.4'
    p['edition'] = {'number': 1, 'replaces_sha256': None}
    return p


def restored(q: dict, p: dict) -> dict:
    """A third edition: the claim the second edition withdrew, sent again as the first edition sent it."""
    r = copy.deepcopy(q)
    exclusions = p['method_metadata']['id_map']['claims']['C-S-EXCLUSIONS']
    r['claims'].append(copy.deepcopy(next(c for c in p['claims'] if c['id'] == exclusions)))
    r['method_metadata']['verification']['supported_claims'] += 1
    r['edition'] = {'number': 3, 'replaces_sha256': digest(q)}
    return r


def admitted(p: dict, state: dict | None = None) -> dict:
    state = dict(state or {})
    state.update(state_for(p))
    state.update(plan_verified(state, p['id'], ROOT))
    return state


def corrected(p: dict) -> dict:
    """A next edition: C-S-EXCLUSIONS withdrawn, C-H-SENSITIVITY reworded, and the rest as sent."""
    q = copy.deepcopy(p)
    names = q['method_metadata']['id_map']['claims']
    q['claims'] = [c for c in q['claims'] if c['id'] != names['C-S-EXCLUSIONS']]
    q['method_metadata']['verification']['supported_claims'] -= 1
    reworded = next(c for c in q['claims'] if c['id'] == names['C-H-SENSITIVITY'])
    reworded['statement'] = reworded['statement'] + ' The comparator denominator counts every randomized patient.'
    bound = hashlib.sha256(reworded['statement'].encode()).hexdigest()
    entry = q['method_metadata']['claim_metadata'][reworded['id']]
    entry['statement_sha256'] = entry['final_check']['statement_sha256'] = bound
    q['edition'] = {'number': 2, 'replaces_sha256': digest(p)}
    return q


class SynbioticRerunTests(unittest.TestCase):
    def test_the_edition_as_canary_sends_it_today_is_admitted_under_each_earlier_version(self):
        sent = json.loads((FIXTURES / 'contribution-edition-3.json').read_bytes())
        for version in ('1.0', '1.1', '1.2', '1.3'):
            p = dict(sent, schema_version=version)
            with self.subTest(version=version):
                s = admitted(p)
                self.assertEqual(validate_state(s, ROOT, True)['claims'], 12)
                claims = [r for k, r in s.items() if k.startswith('claims/')]
                self.assertFalse(any('envelope' in c or 'edition' in c for c in claims))
                self.assertFalse(any(k.startswith('studies/') for k in s))
                self.assertNotIn('edition', s['briefs/closed/' + p['id'].replace('RUN-', 'BC-') + '.yaml'])

    def test_the_latest_real_edition_is_a_valid_verified_1_4_contribution(self):
        p = joined()
        self.assertEqual(list(schema_validator().iter_errors(p)), [])
        self.assertTrue(verified(p))

    def test_a_claim_graded_low_on_one_study_is_admitted_at_medium(self):
        p = joined()
        direct = p['method_metadata']['id_map']['claims']['C-W-DIRECT']
        statement = next(c['statement'] for c in p['claims'] if c['id'] == direct)
        validate_state(state_for(p), ROOT)
        s = admitted(p)
        validate_state(s, ROOT, True)
        closure = s['briefs/closed/' + p['id'].replace('RUN-', 'BC-') + '.yaml']
        held = {item['claim_id']: item for item in closure['worth_reassessments']}
        [claim] = [r for k, r in s.items() if k.startswith('claims/') and r['statement'] == statement]
        self.assertEqual((claim['uncertainty'], claim['admission_uncertainty']['requested']), ('medium', 'low'))
        self.assertEqual(held[claim['id']]['worth']['decimal'], '1.0000')

    def test_runs_sending_the_held_claim_again_join_it_at_either_grade(self):
        p = joined()
        direct = p['method_metadata']['id_map']['claims']['C-W-DIRECT']
        statement = next(c['statement'] for c in p['claims'] if c['id'] == direct)
        s: dict = {}
        for n, grade in ((1, 'low'), (2, 'low'), (3, 'medium'), (4, 'low')):
            with self.subTest(run=n, grade=grade):
                q = copy.deepcopy(p)
                q['id'] = 'RUN-' + str(n) * 32
                next(c for c in q['claims'] if c['id'] == direct)['uncertainty'] = grade
                s = admitted(q, s)
                validate_state(s, ROOT, True)
                same = [r for k, r in s.items() if k.startswith('claims/') and r['statement'] == statement]
                self.assertEqual([c['uncertainty'] for c in same], ['medium'])
                fixture = QueryFixture(s)
                self.addCleanup(fixture.temp.cleanup)
                assessment = fixture.query.lookup(same[0]['id'])['current_assessment']
                self.assertEqual((assessment['status'], assessment['uncertainty']), ('agreed', 'medium'))

    def test_it_is_admitted_mechanically_with_every_envelope_and_study(self):
        p = sendable()
        s = admitted(p)
        counts = validate_state(s, ROOT, True)
        claims = [r for k, r in s.items() if k.startswith('claims/')]
        self.assertEqual((counts['claims'], counts['studies']), (12, 3))
        self.assertEqual(sum('envelope' in c for c in claims), 12)
        self.assertTrue(all(c['edition'] == {'submission_id': p['id'], 'number': 1} for c in claims))

    @mock.patch.object(verified_admission, 'POLICY_ROOT', ROOT)
    def test_a_corrected_edition_updates_withdraws_and_replaces_as_a_verified_delta(self):
        p = sendable()
        base = admitted(p)
        q = corrected(p)
        after = admitted(q, base)
        validate_state(after, ROOT, True)
        closure = after['briefs/closed/' + p['id'].replace('RUN-', 'BC-') + '.yaml']
        self.assertEqual(closure['edition'], 2)
        self.assertEqual({k: closure['counts'][k] for k in ('created_claims', 'updated_claims', 'withdrawn_claims')},
                         {'created_claims': 1, 'updated_claims': 10, 'withdrawn_claims': 2})
        self.assertEqual(sorted(r['reason'] for r in closure['releases']), ['missing', 'statement_changed'])
        self.assertIn(edition_path('edition', p['id'], 2), after)
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            for root, state in ((Path(a), base), (Path(b), after)):
                write_state(root, state)
                (root / 'resolvent.yaml').write_text('verified_contributions: true\n')
            validate_delta(Path(b), Path(a), after)


    def test_canary_prepares_the_edition_resolvent_admits(self):
        self.assertEqual(from_canary(), sendable())

    @mock.patch.object(verified_admission, 'POLICY_ROOT', ROOT)
    def test_three_editions_from_canary_each_admit_as_a_verified_delta(self):
        p = from_canary()
        q = corrected(p)
        r = restored(q, p)
        states = [{}]
        for edition in (p, q, r):
            states.append(admitted(edition, states[-1]))
            validate_state(states[-1], ROOT, True)
        closure = states[-1]['briefs/closed/' + p['id'].replace('RUN-', 'BC-') + '.yaml']
        self.assertEqual(closure['edition'], 3)
        self.assertEqual({k: closure['counts'][k] for k in ('created_claims', 'updated_claims', 'withdrawn_claims')},
                         {'created_claims': 1, 'updated_claims': 11, 'withdrawn_claims': 0})
        for number in (1, 2, 3):
            self.assertIn(edition_path('edition', p['id'], number), states[-1])
        for before, after in zip(states, states[1:]):
            with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
                for root, state in ((Path(a), before), (Path(b), after)):
                    write_state(root, state)
                    (root / 'resolvent.yaml').write_text('verified_contributions: true\n')
                validate_delta(Path(b), Path(a), after)


if __name__ == '__main__':
    unittest.main()
