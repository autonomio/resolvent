from __future__ import annotations

import copy
import unittest

from test_claim_envelope import submission
from test_envelope_admission import enveloped, records
from test_model import ROOT, contribution, decisions, state_for

from scripts.model import Invalid, digest, edition_number, edition_path, validate_state
from scripts.world_control import canonical_id, plan_admission

RUN = 'RUN-' + '1' * 32
CLOSURE = 'briefs/closed/BC-' + '1' * 32 + '.yaml'


def first():
    p = submission()
    p['id'] = RUN
    p['edition'] = {'number': 1, 'replaces_sha256': None}
    p['evidence'] = [{**p['evidence'][0], 'id': f'e{n}', 'summary': f'Synthetic statement {n}.'} for n in (1, 2, 3, 4)]
    p['claims'] = [{'id': f'c{n}', 'class': 'hypothesis', 'statement': statement, 'uncertainty': 'high', 'evidence_ids': [f'e{n}']}
                   for n, statement in ((1, 'The synthetic value is 7.'), (2, 'The synthetic value is 8.'),
                                        (3, 'The synthetic value is 9.'))]
    return p


def following(p, change):
    q = copy.deepcopy(p)
    change(q)
    q['edition'] = {'number': edition_number(p) + 1, 'replaces_sha256': digest(p)}
    return q


def sent(state, p):
    state.update(state_for(p))
    return state


def admit(state, p):
    sent(state, p)
    state.update(plan_admission(state, p['id'], decisions(p), ROOT))
    return state


def claim(state, run, local):
    return state[f"claims/{canonical_id(run, 'claims', local)}.yaml"]


def leaning_on(state, local, token='2' * 32):
    p = contribution(token=token)
    p['evidence'][0]['premise_claim_ids'] = [claim(state, RUN, local)['id']]
    p['claims'][0]['statement'] = f'A synthetic consequence of {local}.'
    return p


def second(p):
    p['evidence'][0]['summary'] = 'Synthetic statement 1, read again.'
    p['claims'][0]['evidence_ids'] = ['e4']
    p['claims'][1]['statement'] = 'The synthetic value is 8.5.'
    del p['claims'][2]


class EditionAdmissionTests(unittest.TestCase):
    def test_the_first_edition_keeps_its_input_and_its_closure_under_editions(self):
        s = admit({}, first())
        validate_state(s, ROOT, True)
        closure = s[CLOSURE]
        self.assertEqual((closure['schema_version'], closure['edition']), ('1.3', 1))
        self.assertEqual(s[edition_path('edition_closure', closure['id'], 1)], closure)
        self.assertEqual(s[edition_path('edition', RUN, 1)], s[f'input-artefacts/{RUN}.json'])
        self.assertEqual(claim(s, RUN, 'c1')['edition'], {'submission_id': RUN, 'number': 1})

    def test_a_later_edition_updates_withdraws_and_replaces_claims(self):
        s = admit({}, first())
        admit(s, leaning_on(s, 'c3'))
        before = {local: copy.deepcopy(claim(s, RUN, local)) for local in ('c1', 'c2', 'c3')}
        ed2 = following(s[f'input-artefacts/{RUN}.json'], second)
        admit(s, ed2)
        validate_state(s, ROOT, True)
        closure = s[CLOSURE]
        self.assertEqual(closure['edition'], 2)
        self.assertEqual(s[edition_path('edition_closure', closure['id'], 2)], closure)
        self.assertEqual(s[edition_path('edition_closure', closure['id'], 1)]['edition'], 1)
        updated = claim(s, RUN, 'c1')
        self.assertEqual((updated['state'], updated['evidence_ids']), ('active', [canonical_id(RUN, 'evidence', 'e4')]))
        self.assertEqual(updated['edition'], {'submission_id': RUN, 'number': 2})
        self.assertEqual(updated['history'], [{'submission_id': RUN, 'edition': 1,
                                               'evidence_ids': before['c1']['evidence_ids']}])
        old = claim(s, RUN, 'c2')
        new = s[f"claims/{old['replaced_by']}.yaml"]
        self.assertEqual((old['state'], old['statement'], old['evidence_ids']),
                         ('withdrawn', before['c2']['statement'], before['c2']['evidence_ids']))
        self.assertEqual((new['state'], new['statement'], new['replaces']), ('active', 'The synthetic value is 8.5.', old['id']))
        self.assertNotEqual(new['id'], old['id'])
        gone = claim(s, RUN, 'c3')
        self.assertEqual(gone['state'], 'withdrawn')
        dependent = claim(s, 'RUN-' + '2' * 32, 'c1')['id']
        releases = {r['claim_id']: r for r in closure['releases']}
        self.assertEqual(releases[gone['id']], {'claim_id': gone['id'], 'reason': 'missing', 'withdrawn': True,
                                                'replaced_by': None, 'dependents': [dependent]})
        self.assertEqual(releases[old['id']]['reason'], 'statement_changed')
        self.assertEqual({d['candidate_id']: d['disposition'] for d in closure['claim_dispositions']},
                         {'c1': 'updated', 'c2': 'created'})
        self.assertEqual({k: closure['counts'][k] for k in ('updated_claims', 'withdrawn_claims', 'released_claims')},
                         {'updated_claims': 1, 'withdrawn_claims': 2, 'released_claims': 0})
        self.assertTrue(any(dependent in gap for gap in closure['follow_up_gaps']))
        dropped = s[f"evidence/{canonical_id(RUN, 'evidence', 'e1')}.yaml"]
        self.assertEqual(dropped['claim_ids'], [])

    def test_a_claim_another_run_supports_stays_active_when_an_edition_drops_it(self):
        s = admit({}, first())
        other = contribution(token='3' * 32)
        other['claims'][0]['statement'] = 'The synthetic value is 7.'
        other['claims'][0]['class'] = 'hypothesis'
        admit(s, other)
        shared = claim(s, RUN, 'c1')
        self.assertEqual(len(shared['evidence_ids']), 2)
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].pop(0)))
        validate_state(s, ROOT, True)
        kept = claim(s, RUN, 'c1')
        self.assertEqual((kept['state'], kept['evidence_ids']), ('active', [canonical_id('RUN-' + '3' * 32, 'evidence', 'e1')]))
        [release] = s[CLOSURE]['releases']
        self.assertEqual((release['claim_id'], release['withdrawn'], release['reason']), (kept['id'], False, 'missing'))
        self.assertEqual(s[CLOSURE]['counts']['released_claims'], 1)

    def test_an_unchanged_edition_updates_each_claim_without_history(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: None))
        validate_state(s, ROOT, True)
        self.assertNotIn('history', claim(s, RUN, 'c1'))
        self.assertEqual(claim(s, RUN, 'c1')['edition']['number'], 2)
        self.assertNotIn('releases', s[CLOSURE])

    def test_admitting_the_same_edition_again_changes_nothing(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], second))
        p = s[f'input-artefacts/{RUN}.json']
        self.assertEqual(plan_admission(s, RUN, decisions(p), ROOT), {})

    def test_a_later_edition_replaces_the_runs_record_of_a_study_and_updates_the_envelope(self):
        p = enveloped()
        s = admit({}, p)
        [before] = records(s, 'studies')

        def corrected(q):
            q['studies'][0]['sharing'][0]['outcomes'][0]['shared'] = 12
            q['claims'][0]['envelope']['outcome']['metric'] = 'mean change'
        admit(s, following(p, corrected))
        validate_state(s, ROOT, True)
        [after] = records(s, 'studies')
        self.assertEqual(after['id'], before['id'])
        self.assertEqual([(r['submission_id'], r['edition']) for r in after['records']], [(p['id'], 2)])
        self.assertEqual(after['records'][0]['study']['sharing'][0]['outcomes'][0]['shared'], 12)
        self.assertEqual(after['matches'], [])
        updated = claim(s, p['id'], 'c1')
        self.assertEqual(updated['envelope']['outcome']['metric'], 'mean change')
        self.assertEqual(updated['history'][0]['envelope']['outcome']['metric'], 'mean difference')


class EditionStateTests(unittest.TestCase):
    def test_a_sent_edition_awaits_admission_after_the_closure_of_the_one_before(self):
        s = admit({}, first())
        sent(s, following(s[f'input-artefacts/{RUN}.json'], second))
        validate_state(s, ROOT)
        with self.assertRaisesRegex(Invalid, 'Awaiting admission'):
            validate_state(s, ROOT, True)

    def test_every_edition_is_kept_and_chained_by_digest(self):
        s = admit({}, first())
        ed2 = following(s[f'input-artefacts/{RUN}.json'], second)
        cases = {
            'edition 1 is missing': lambda t: t.pop(edition_path('edition', RUN, 1)),
            'does not replace edition 1': lambda t: t.update({
                f'input-artefacts/{RUN}.json': {**ed2, 'edition': {'number': 2, 'replaces_sha256': '0' * 64}},
                edition_path('edition', RUN, 2): {**ed2, 'edition': {'number': 2, 'replaces_sha256': '0' * 64}}}),
            'differs from its edition 2': lambda t: t.update({edition_path('edition', RUN, 2): {**ed2, 'title': 'Changed'}}),
            'closure of edition 1 is missing': lambda t: t.pop(edition_path('edition_closure', 'BC-' + '1' * 32, 1)),
        }
        for name, change in cases.items():
            with self.subTest(name):
                t = sent(copy.deepcopy(s), ed2)
                change(t)
                with self.assertRaisesRegex(Invalid, name):
                    validate_state(t, ROOT)

    def test_an_edition_must_sit_at_its_own_number(self):
        s = admit({}, first())
        moved = copy.deepcopy(s)
        moved['input-artefacts/editions/' + RUN + '/2.json'] = moved.pop(edition_path('edition', RUN, 1))
        with self.assertRaisesRegex(Invalid, 'Unexpected record location'):
            validate_state(moved, ROOT)

    def test_only_a_schema_1_4_contribution_keeps_editions(self):
        p = contribution()
        s = state_for(p)
        s[edition_path('edition', p['id'], 1)] = p
        with self.assertRaisesRegex(Invalid, 'only a schema 1.4 contribution keeps editions'):
            validate_state(s, ROOT)


if __name__ == '__main__':
    unittest.main()
