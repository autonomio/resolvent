from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from pathlib import Path

from test_claim_envelope import submission
from test_envelope_admission import enveloped, records
from test_worth import two_studies
from test_model import PROTOCOL_1_4 as ROOT, contribution, decisions, state_for, write_state
from test_temporal import valid

from scripts.gap_finder import awaiting_recheck
from scripts.studies import canonical_worth
from scripts.model import Invalid, digest, edition_number, edition_path, validate_delta, validate_state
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


def rechained(state, change):
    """The two-edition state with edition 1's input changed and every digest after it recomputed."""
    s = copy.deepcopy(state)
    bc = s[CLOSURE]['id']
    ed1, ed2 = s[edition_path('edition', RUN, 1)], s[edition_path('edition', RUN, 2)]
    change(ed1)
    ed2['edition']['replaces_sha256'] = digest(ed1)
    s[f'input-artefacts/{RUN}.json'] = ed2
    for number, edition in ((1, ed1), (2, ed2)):
        s[edition_path('edition_closure', bc, number)]['submission_sha256'] = digest(edition)
    s[CLOSURE] = s[edition_path('edition_closure', bc, 2)]
    return s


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
        unresolved = copy.deepcopy(s)
        unresolved[f"claims/{updated['id']}.yaml"]['history'][0]['evidence_ids'] = ['E-' + '0' * 32]
        with self.assertRaisesRegex(Invalid, 'its history of edition 1 names unresolved evidence'):
            validate_state(unresolved, ROOT, True)
        for change in (lambda c: c['edition'].update(number=3), lambda c: c['history'][0].update(edition=3),
                       lambda c: c['edition'].update(submission_id='RUN-' + '9' * 32)):
            ahead = copy.deepcopy(s)
            change(ahead[f"claims/{updated['id']}.yaml"])
            with self.assertRaisesRegex(Invalid, 'names edition [0-9] of RUN-[0-9a-f]{32}, which it has not reached'):
                validate_state(ahead, ROOT, True)
        old = claim(s, RUN, 'c2')
        new = s[f"claims/{old['replaced_by']}.yaml"]
        self.assertEqual((old['state'], old['statement'], old['evidence_ids']),
                         ('withdrawn', before['c2']['statement'], before['c2']['evidence_ids']))
        self.assertEqual((new['state'], new['statement'], new['replaces']), ('active', 'The synthetic value is 8.5.', [old['id']]))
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

    def test_a_changed_statement_on_a_claim_another_run_supports_releases_it_without_a_replacement(self):
        s = admit({}, first())
        other = contribution(token='3' * 32)
        other['claims'][0].update(statement='The synthetic value is 7.', **{'class': 'hypothesis'})
        admit(s, other)
        old = claim(s, RUN, 'c1')['id']
        admit(s, following(s[f'input-artefacts/{RUN}.json'],
                           lambda q: q['claims'][0].update(statement='The synthetic value is 7.5.')))
        validate_state(s, ROOT, True)
        kept = s[f'claims/{old}.yaml']
        [new] = [c for path, c in s.items() if path.startswith('claims/') and c['statement'] == 'The synthetic value is 7.5.']
        self.assertEqual((kept['state'], kept.get('replaced_by'), new.get('replaces')), ('active', None, None))
        self.assertNotEqual(new['id'], old)
        [release] = s[CLOSURE]['releases']
        self.assertEqual((release['reason'], release['withdrawn'], release['replaced_by']), ('statement_changed', False, None))
        self.assertEqual({k: kept['history'][-1][k] for k in ('submission_id', 'edition', 'moved_to', 'statement_changed')},
                         {'submission_id': RUN, 'edition': 2, 'moved_to': new['id'], 'statement_changed': True})
        self.assertEqual(new['history'], [{'submission_id': RUN, 'edition': 2, 'moved_from': old}])

    def test_an_earlier_release_stays_valid_after_another_run_withdraws_and_replaces_the_claim(self):
        s = admit({}, first())
        other = first()
        other['id'] = 'RUN-' + '3' * 32
        other['claims'] = other['claims'][:1]
        admit(s, other)
        old = claim(s, RUN, 'c1')['id']
        self.assertEqual([d['claim_id'] for d in s['briefs/closed/BC-' + '3' * 32 + '.yaml']['claim_dispositions']], [old])
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].pop(0)))
        self.assertEqual([(r['claim_id'], r['withdrawn'], r['replaced_by']) for r in s[CLOSURE]['releases']],
                         [(old, False, None)])
        admit(s, following(other, lambda q: q['claims'][0].update(statement='The synthetic value is 7.5.')))
        validate_state(s, ROOT, True)
        withdrawn = s[f'claims/{old}.yaml']
        self.assertEqual(withdrawn['state'], 'withdrawn')
        self.assertIsNotNone(withdrawn['replaced_by'])
        changed = copy.deepcopy(s)
        changed[CLOSURE] = {**changed[CLOSURE], 'releases': [{**changed[CLOSURE]['releases'][0],
                                                              'replaced_by': withdrawn['replaced_by']}]}
        changed[edition_path('edition_closure', 'BC-' + '1' * 32, 2)] = changed[CLOSURE]
        with self.assertRaisesRegex(Invalid, 'a release names a replacement its claim does not'):
            validate_state(changed, ROOT, True)

    def test_a_claims_history_names_only_editions_whose_closure_held_it(self):
        s = admit({}, first())
        admit(s, following(first(), second))
        updated = claim(s, RUN, 'c1')
        self.assertEqual([(h['submission_id'], h['edition']) for h in updated['history']], [(RUN, 1)])
        validate_state(s, ROOT, True)
        sent(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: None))
        other = contribution(token='2' * 32)
        admit(s, other)
        path = f"claims/{updated['id']}.yaml"
        for run, number in ((RUN, 3), (other['id'], 1)):
            with self.subTest(run=run, number=number):
                changed = copy.deepcopy(s)
                changed[path] = {**changed[path], 'history': [{**changed[path]['history'][0], 'submission_id': run,
                                                               'edition': number}]}
                with self.assertRaisesRegex(Invalid, f'keeps a history of edition {number} of {run}, whose closure '
                                                     'neither admits nor releases it'):
                    validate_state(changed, ROOT, False)

    def test_a_changed_candidate_joining_an_existing_claim_makes_it_the_replacement_and_queues_it(self):
        s = admit({}, first())
        other = contribution(token='3' * 32)
        other['claims'][0].update(statement='The synthetic value is 7.5.', **{'class': 'hypothesis'})
        admit(s, other)
        theirs = claim(s, 'RUN-' + '3' * 32, 'c1')
        olds = [claim(s, RUN, local)['id'] for local in ('c1', 'c2')]

        def both(q):
            for c in q['claims'][:2]:
                c['statement'] = 'The synthetic value is 7.5.'
        admit(s, following(s[f'input-artefacts/{RUN}.json'], both))
        validate_state(s, ROOT, True)
        joined = s[f"claims/{theirs['id']}.yaml"]
        self.assertEqual((joined['statement'], joined['uncertainty'], joined['replaces']),
                         (theirs['statement'], theirs['uncertainty'], sorted(olds)))
        self.assertEqual(len(joined['evidence_ids']), 3)
        for old in olds:
            self.assertEqual((s[f'claims/{old}.yaml']['state'], s[f'claims/{old}.yaml']['replaced_by']), ('withdrawn', theirs['id']))
        self.assertEqual([(d['candidate_id'], d['disposition'], d['claim_id']) for d in s[CLOSURE]['claim_dispositions'][:2]],
                         [('c1', 'merged', theirs['id']), ('c2', 'merged', theirs['id'])])
        self.assertEqual([r['replaced_by'] for r in s[CLOSURE]['releases'] if r['claim_id'] in olds], [theirs['id']] * 2)
        self.assertIn(theirs['id'], awaiting_recheck(s))
        self.assertIn('reassess its grade', awaiting_recheck(s)[theirs['id']])
        self.assertTrue(any(gap.startswith(f"{theirs['id']}: replaces ") for gap in s[CLOSURE]['follow_up_gaps']))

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
        for change, message in (
                (lambda e: e['assertion']['uncertainty'].update(low={'decimal': '1'}), 'as of edition 1 of RUN-[0-9a-f]{32}: its low 1'),
                (lambda e: e['design'].update(study_ids=['T-' + '0' * 32]), 'as of edition 1 .* names an unknown study record')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed[f"claims/{updated['id']}.yaml"]['history'][0]['envelope'])
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(changed, ROOT, True)
        changed = copy.deepcopy(s)
        changed[f"claims/{updated['id']}.yaml"]['history'][0]['envelope']['assertion']['value']['number']['span']['text'] = '-0.51'
        with self.assertRaisesRegex(Invalid, "as of edition 1 of RUN-[0-9a-f]{32}: span .* does not hold '-0.51'"):
            validate_state(changed, ROOT, True)
        changed = copy.deepcopy(s)
        changed[f"claims/{updated['id']}.yaml"]['history'][0]['valid_time'] = {**valid(), 'status': 'unknown'}
        with self.assertRaisesRegex(Invalid, 'as of edition 1 of RUN-[0-9a-f]{32}: Unknown valid time must not assert intervals'):
            validate_state(changed, ROOT, True)

    def test_maintenance_rechecks_released_claims_and_their_dependents_until_reviewed(self):
        s = admit({}, first())
        other = contribution(token='3' * 32)
        other['claims'][0].update(statement='The synthetic value is 7.', **{'class': 'hypothesis'})
        admit(s, other)
        admit(s, leaning_on(s, 'c3'))
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].pop(0) and q['claims'].pop(1)))
        kept, dependent = claim(s, RUN, 'c1')['id'], claim(s, 'RUN-' + '2' * 32, 'c1')['id']
        waiting = awaiting_recheck(s)
        self.assertEqual(set(waiting), {kept, dependent})
        gaps = [g for g in s[CLOSURE]['follow_up_gaps'] if g.startswith(kept)]
        self.assertEqual(len(gaps), 1)
        self.assertIn('maintenance reassesses its grade', gaps[0])
        withdrawn = [g for g in s[CLOSURE]['follow_up_gaps'] if 'withdrew it' in g]
        self.assertTrue(withdrawn)
        self.assertTrue(all('reassesses its grade' not in g for g in withdrawn))
        self.assertTrue(any(f'using it as a premise: {dependent}' in g for g in withdrawn))
        self.assertIn('no longer supports', waiting[kept])
        self.assertIn('reassess its grade', waiting[kept])
        self.assertIn('uses as a premise', waiting[dependent])
        later = '2999-01-01T00:00:00Z'
        s['maintenance/M-' + 'a' * 32 + '.yaml'] = {'id': 'M-' + 'a' * 32, 'status': 'completed', 'created_at': later,
                                                   'claim_ids': [kept], 'reviewed_claim_ids': [kept]}
        self.assertEqual(set(awaiting_recheck(s)), {dependent})

    def test_a_statement_changed_in_two_editions_gets_a_new_claim_each_time(self):
        s = admit({}, first())

        def stating(value):
            return lambda q: q['claims'][1].update(statement=f'The synthetic value is {value}.')
        admit(s, following(s[f'input-artefacts/{RUN}.json'], stating('8.5')))
        admit(s, following(s[f'input-artefacts/{RUN}.json'], stating('8.7')))
        validate_state(s, ROOT, True)
        one, two, three = (s[f"claims/{canonical_id(RUN, 'claims', local)}.yaml"] for local in ('c2', 'c2@2', 'c2@3'))
        self.assertEqual([c['state'] for c in (one, two, three)], ['withdrawn', 'withdrawn', 'active'])
        self.assertEqual(three['statement'], 'The synthetic value is 8.7.')
        self.assertEqual((one['replaced_by'], two['replaces'], two['replaced_by'], three['replaces']),
                         (two['id'], [one['id']], three['id'], [two['id']]))

    def test_a_candidate_dropped_then_sent_again_gets_a_new_claim(self):
        s = admit({}, first())
        returning = copy.deepcopy(first()['claims'][1])
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].pop(1)))
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].insert(1, returning)))
        validate_state(s, ROOT, True)
        self.assertEqual(claim(s, RUN, 'c2')['state'], 'withdrawn')
        again = s[f"claims/{canonical_id(RUN, 'claims', 'c2@3')}.yaml"]
        self.assertEqual((again['state'], again['statement']), ('active', 'The synthetic value is 8.'))

    def test_a_claim_sent_again_under_another_local_id_stays_active(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q.update(claims=[dict(q['claims'][1], id='c1')])))
        validate_state(s, ROOT, True)
        self.assertEqual([claim(s, RUN, local)['state'] for local in ('c1', 'c2', 'c3')], ['withdrawn', 'active', 'withdrawn'])
        self.assertEqual(claim(s, RUN, 'c2')['edition'], {'submission_id': RUN, 'number': 2})

    def test_a_replacement_claim_is_updated_in_place_by_the_next_edition(self):
        p = enveloped()
        s = admit({}, p)
        admit(s, following(p, lambda q: q['claims'][0].update(statement=q['claims'][0]['statement'] + ' Confirmed.')))
        replacement = canonical_id(p['id'], 'claims', 'c1@2')
        admit(s, following(s[f"input-artefacts/{p['id']}.json"],
                           lambda q: q['claims'][0]['envelope']['outcome'].update(metric='mean change')))
        validate_state(s, ROOT, True)
        updated = s[f'claims/{replacement}.yaml']
        self.assertEqual((updated['state'], updated['envelope']['outcome']['metric']), ('active', 'mean change'))
        self.assertEqual(updated['history'][-1]['envelope']['outcome']['metric'], 'mean difference')
        self.assertNotIn(f"claims/{canonical_id(p['id'], 'claims', 'c1@3')}.yaml", s)

    def test_a_later_edition_of_a_merged_claim_drops_its_earlier_provenance(self):
        s = admit({}, enveloped())
        other = enveloped(token='2' * 32)
        admit(s, other)

        def renamed(q):
            q['evidence'][0]['id'] = 'e9'
            q['claims'][0]['evidence_ids'] = ['e9']
            q['claims'][0]['envelope']['provenance']['evidence_ids'] = ['e9']
        admit(s, following(other, renamed))
        validate_state(s, ROOT, True)
        joined = claim(s, 'RUN-' + '1' * 32, 'c1')
        self.assertEqual(joined['envelope']['provenance']['evidence_ids'], joined['evidence_ids'])
        self.assertNotIn(canonical_id(other['id'], 'evidence', 'e1'), joined['evidence_ids'])

    def test_two_candidates_on_one_claim_never_merge_differing_envelopes(self):
        def twins():
            p = enveloped()
            p['claims'].append({**copy.deepcopy(p['claims'][0]), 'id': 'c2'})
            return p

        def metrics(state):
            return sorted(c['envelope']['outcome']['metric'] for c in records(state, 'claims') if c['state'] == 'active')

        for local in ('c1', 'c2'):
            with self.subTest(changed=local):
                p = twins()
                s = admit({}, p)
                self.assertEqual(len(records(s, 'claims')), 1)
                index = int(local[1]) - 1
                admit(s, following(p, lambda q: q['claims'][index]['envelope']['outcome'].update(metric='mean change')))
                validate_state(s, ROOT, True)
                self.assertEqual(metrics(s), ['mean change', 'mean difference'])
                self.assertNotIn('releases', s[CLOSURE])

        other = enveloped(token='2' * 32)
        del other['claims'][0]['envelope']
        s = admit({}, other)
        p = twins()
        p['claims'][1]['envelope']['outcome']['metric'] = 'mean change'
        admit(s, p)
        validate_state(s, ROOT, True)
        self.assertEqual(metrics(s), ['mean change', 'mean difference'])

    def test_a_later_edition_releases_a_claim_whose_grade_or_time_scope_it_changes(self):
        s = admit({}, first())
        before = claim(s, RUN, 'c1')['id']
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'][0].update(uncertainty='medium')))
        validate_state(s, ROOT, True)
        [release] = s[CLOSURE]['releases']
        self.assertEqual((release['claim_id'], release['reason'], release['withdrawn']), (before, 'uncertainty_changed', True))
        self.assertEqual(s[f'claims/{release["replaced_by"]}.yaml']['uncertainty'], 'medium')

        s = admit({}, enveloped())
        other = enveloped(token='2' * 32)
        admit(s, other)
        joined = claim(s, RUN, 'c1')['id']
        timed = following(other, lambda q: q['claims'][0].update(valid_time=valid()))
        admit(s, timed)
        validate_state(s, ROOT, True)
        [release] = s['briefs/closed/BC-' + '2' * 32 + '.yaml']['releases']
        self.assertEqual((release['claim_id'], release['reason'], release['withdrawn']), (joined, 'scope_differs', False))
        self.assertNotIn('valid_time', s[f'claims/{joined}.yaml'])

    def test_a_claim_stays_the_runs_own_after_the_run_renames_its_candidate(self):
        p = enveloped()
        s = admit({}, p)
        original = claim(s, RUN, 'c1')['id']

        def renamed(q):
            q['claims'][0]['id'] = 'c2'
        ed2 = following(p, renamed)
        admit(s, ed2)
        ed3 = following(ed2, lambda q: q['claims'][0]['envelope']['outcome'].update(metric='mean change'))
        admit(s, ed3)
        validate_state(s, ROOT, True)
        self.assertNotIn('releases', s[CLOSURE])
        [only] = [c for c in records(s, 'claims')]
        self.assertEqual((only['id'], only['state'], only['envelope']['outcome']['metric']), (original, 'active', 'mean change'))

    def test_an_earlier_editions_input_and_closure_get_every_check_the_latest_gets(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], second))
        validate_state(s, ROOT, True)
        self.assertEqual(rechained(s, lambda e: None), s)
        stray = rechained(s, lambda e: e['claims'].append({**copy.deepcopy(e['claims'][0]), 'id': 'c9',
                                                                  'evidence_ids': ['e9']}))
        with self.assertRaisesRegex(Invalid, 'c9: unresolved evidence'):
            validate_state(stray, ROOT, True)
        kept = edition_path('edition_closure', s[CLOSURE]['id'], 1)

        def older(c):
            c.update(schema_version='1.0')
            c.pop('edition')
            for name in ('updated_claims', 'withdrawn_claims', 'released_claims'):
                c['counts'].pop(name)
        for change, message in (
                (lambda c: c['counts'].update(created_claims=9), 'closure counts disagree with dispositions'),
                (lambda c: c['claim_dispositions'].pop(), 'every candidate needs a disposition'),
                (older, 'is not a closure schema 1.3 naming edition 1'),
                (lambda c: c.update(submission_id='RUN-' + '3' * 32), 'names another run or route'),
                (lambda c: c.update(input_method='conversation'), 'names another run or route')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed[kept])
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(changed, ROOT, True)

    def test_an_editions_closure_updates_and_releases_only_what_its_previous_edition_held(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], second))
        validate_state(s, ROOT, True)
        others = {d['claim_id'] for d in s[CLOSURE]['claim_dispositions'] if d['claim_id']}

        def closures(change):
            t = copy.deepcopy(s)
            change(t[CLOSURE])
            t[edition_path('edition_closure', t[CLOSURE]['id'], 2)] = t[CLOSURE]
            return t

        def retarget(c):
            d = next(d for d in c['claim_dispositions'] if d['disposition'] == 'updated')
            d['claim_id'] = next(cid for cid in others if cid != d['claim_id'])

        def unreleased(c):
            dropped = c['releases'].pop(next(i for i, r in enumerate(c['releases']) if r['reason'] == 'missing'))
            c['counts']['withdrawn_claims' if dropped['withdrawn'] else 'released_claims'] -= 1

        def admitted_instead(c):
            next(r for r in c['releases'] if r['reason'] == 'missing')['reason'] = 'not_admitted'

        for change, message in ((retarget, 'did not hold in the previous edition'),
                                (unreleased, 'releases other claims than those the previous edition held'),
                                (admitted_instead, 'as not admitted, but no candidate that held it is sent again')):
            with self.subTest(message), self.assertRaisesRegex(Invalid, message):
                validate_state(closures(change), ROOT, True)

    def test_an_editions_closure_creates_under_run_ids_and_releases_for_the_reason_and_replacement_its_candidates_give(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], second))
        validate_state(s, ROOT, True)
        old, kept = claim(s, RUN, 'c2'), claim(s, RUN, 'c1')
        new = old['replaced_by']

        def relabelled(t):
            t[CLOSURE] = copy.deepcopy(t[CLOSURE])
            t[edition_path('edition_closure', t[CLOSURE]['id'], 2)] = t[CLOSURE]
            return t[CLOSURE]

        def other_id(t):
            next(d for d in relabelled(t)['claim_dispositions'] if d['disposition'] == 'created')['claim_id'] = kept['id']

        def other_reason(t):
            next(r for r in relabelled(t)['releases'] if r['claim_id'] == old['id'])['reason'] = 'class_changed'

        def other_replacement(t):
            next(r for r in relabelled(t)['releases'] if r['claim_id'] == old['id'])['replaced_by'] = kept['id']
            t[f"claims/{old['id']}.yaml"]['replaced_by'] = kept['id']
            t[f"claims/{kept['id']}.yaml"]['replaces'] = [old['id']]
            t[f'claims/{new}.yaml'].pop('replaces')

        def other_stamp(t):
            t[f'claims/{new}.yaml']['edition']['number'] = 1

        for change, message in ((other_id, "creates .* for candidate c2, which is not the run's ID for it"),
                                (other_reason, 'releases C-[0-9a-f]{32} as class changed; candidate c2 gives statement changed'),
                                (other_replacement, 'naming C-[0-9a-f]{32} as its replacement'),
                                (other_stamp, 'names edition 1 of RUN-[0-9a-f]{32}, whose closure neither admits nor releases it')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed)
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(changed, ROOT, True)

    def test_a_correction_to_an_earlier_edition_survives_later_editions(self):
        s = admit({}, first())
        parent = s[f'input-artefacts/{RUN}.json']
        correction = contribution('source_material', '3' * 32)
        correction.update(schema_version='1.3', parent_run_id=RUN, sources=[], evidence=[], claims=[],
                          report_passage_target={'submission_sha256': digest(parent), 'report_id': 'report',
                                                 'passage_id': 'limitation-0'})
        correction['handoff']['no_claims_reason'] = 'The correction supplies no replacement claim.'
        admit(s, correction)
        validate_state(s, ROOT, True)
        sent(s, following(parent, second))
        validate_state(s, ROOT)
        admit(s, s[f'input-artefacts/{RUN}.json'])
        validate_state(s, ROOT, True)
        stray = copy.deepcopy(correction)
        stray['id'] = 'RUN-' + '4' * 32
        stray['report_passage_target']['submission_sha256'] = '0' * 64
        with self.assertRaisesRegex(Invalid, 'differs from every admitted edition of the parent'):
            validate_state(sent(copy.deepcopy(s), stray), ROOT)

    def test_a_study_record_holds_one_record_of_each_run(self):
        p = enveloped()
        s = admit({}, p)
        admit(s, following(p, lambda q: None))
        validate_state(s, ROOT, True)
        [record] = records(s, 'studies')
        self.assertEqual([(r['submission_id'], r['edition']) for r in record['records']], [(p['id'], 2)])
        for extra in ({}, {'withdrawn_in': 2}):
            with self.subTest(extra=extra):
                changed = copy.deepcopy(s)
                [found] = records(changed, 'studies')
                found['records'].insert(0, {**copy.deepcopy(found['records'][0]), 'edition': 1, **extra})
                with self.assertRaisesRegex(Invalid, r'\.records'):
                    validate_state(changed, ROOT, True)

    def test_a_study_a_later_edition_stops_sending_no_longer_counts(self):
        p = enveloped()
        s = admit({}, p)
        [record] = records(s, 'studies')

        def dropped(q):
            del q['studies']
            del q['claims'][0]['envelope']
        admit(s, following(p, dropped))
        validate_state(s, ROOT, True)
        [kept] = records(s, 'studies')
        self.assertEqual([r.get('withdrawn_in') for r in kept['records']], [2])
        named = {'envelope': {'design': {'study_ids': [record['id']]}}}
        self.assertEqual(canonical_worth(named, {record['id']: kept}).studies, 0)

    def test_a_run_holds_its_latest_record_of_a_study_or_one_withdrawn_by_the_next_edition(self):
        p = enveloped()
        dropped = admit({}, p)

        def without(q):
            del q['studies']
            del q['claims'][0]['envelope']
        admit(dropped, following(p, without))
        resent = admit(admit({}, p), following(p, lambda q: None))
        for state, change, message in (
                (dropped, lambda r: r.pop('withdrawn_in'), 'holds edition 1 of RUN-[0-9a-f]{32}, whose latest admitted edition is 2'),
                (resent, lambda r: r.update(edition=1, withdrawn_in=2), 'withdrawn in edition 2 of RUN-[0-9a-f]{32}, but edition 2 sends it')):
            with self.subTest(message):
                changed = copy.deepcopy(state)
                [record] = records(changed, 'studies')
                change(record['records'][0])
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(changed, ROOT, True)

    def test_a_dropped_study_no_longer_decides_whether_another_runs_claim_can_be_low(self):
        x = two_studies(50, token='5' * 32)
        x['claims'][0]['uncertainty'] = 'medium'
        x['edition'] = {'number': 1, 'replaces_sha256': None}
        s = admit({}, x)

        def drop_a(q):
            del q['studies'][0]
            q['claims'][0]['envelope']['design']['study_ids'] = ['nct:NCT07654321']
            q['claims'][0]['envelope']['assessments'] = []
        admit(s, following(x, drop_a))
        admit(s, two_studies(10, token='6' * 32))
        validate_state(s, ROOT, True)
        self.assertEqual(claim(s, 'RUN-' + '6' * 32, 'c1')['uncertainty'], 'low')

    def test_a_recheck_clears_only_for_a_pass_created_after_the_edition_as_an_instant(self):
        s = admit({}, first())
        other = contribution(token='3' * 32)
        other['claims'][0].update(statement='The synthetic value is 7.', **{'class': 'hypothesis'})
        admit(s, other)
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].pop(0)))
        kept = claim(s, RUN, 'c1')['id']
        self.assertIn(kept, awaiting_recheck(s))
        closed = datetime.fromisoformat(s[CLOSURE]['completed_at'])
        earlier = (closed - timedelta(hours=1)).astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat()
        later = (closed + timedelta(seconds=1)).astimezone(timezone(timedelta(hours=-5))).isoformat()
        self.assertGreater(earlier, s[CLOSURE]['completed_at'])
        self.assertLess(later, s[CLOSURE]['completed_at'])
        naive = (closed + timedelta(seconds=1)).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
        for created, cleared in ((earlier, False), (later, True), (naive, True), ('not a time', False)):
            with self.subTest(created=created):
                state = dict(s)
                state['maintenance/M-' + 'a' * 32 + '.yaml'] = {'id': 'M-' + 'a' * 32, 'status': 'completed',
                                                               'created_at': created, 'claim_ids': [kept],
                                                               'reviewed_claim_ids': [kept]}
                self.assertEqual(kept not in awaiting_recheck(state), cleared)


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

    def test_replacements_name_each_other_and_only_withdrawn_claims_are_replaced(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], second))
        validate_state(s, ROOT, True)
        old = claim(s, RUN, 'c2')
        new_path = f"claims/{old['replaced_by']}.yaml"
        for change, message in (
                (lambda t: t[new_path].pop('replaces'), 'does not name it in replaces'),
                (lambda t: t[f"claims/{old['id']}.yaml"].update(state='active'), 'only a withdrawn claim is replaced'),
                (lambda t: t[f"claims/{claim(t, RUN, 'c1')['id']}.yaml"].update(replaces=[old['replaced_by']]),
                 'which is not a withdrawn claim'),
                (lambda t: t[new_path].update(replaces=[old['id'], claim(t, RUN, 'c3')['id']]),
                 'which names another replacement')):
            with self.subTest(message=message):
                broken = copy.deepcopy(s)
                change(broken)
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(broken, ROOT, True)

    def test_a_closure_releases_a_claim_once_and_a_study_record_is_withdrawn_only_later(self):
        s = admit({}, first())
        admit(s, following(s[f'input-artefacts/{RUN}.json'], second))
        repeated = copy.deepcopy(s)
        closure = repeated[CLOSURE]
        closure['releases'].append(copy.deepcopy(closure['releases'][0]))
        closure['counts']['withdrawn_claims'] += 1
        with self.assertRaisesRegex(Invalid, r'Duplicate entries in RUN-[0-9a-f]{32}\.releases'):
            validate_state(repeated, ROOT)
        missing = copy.deepcopy(s)
        release = next(r for r in missing[CLOSURE]['releases'] if r['replaced_by'])
        release['reason'] = 'missing'
        missing[edition_path('edition_closure', missing[CLOSURE]['id'], 2)] = missing[CLOSURE]
        with self.assertRaisesRegex(Invalid, 'a claim released as missing has no replacement'):
            validate_state(missing, ROOT)
        for field, value, message in (('replaced_by', 'C-' + '0' * 32, 'names a replacement its claim does not'),
                                      ('dependents', ['C-' + '0' * 32], 'names an unknown dependent claim')):
            changed = copy.deepcopy(s)
            changed[CLOSURE]['releases'][0][field] = value
            changed[edition_path('edition_closure', changed[CLOSURE]['id'], 2)] = changed[CLOSURE]
            with self.subTest(field), self.assertRaisesRegex(Invalid, message):
                validate_state(changed, ROOT)
        p = enveloped()
        t = admit({}, p)
        path = next(k for k in t if k.startswith('studies/'))
        t[path]['records'][0].update(edition=3, withdrawn_in=3)
        with self.assertRaisesRegex(Invalid, 'a record of edition 3 is withdrawn in edition 3'):
            validate_state(t, ROOT)

    def test_a_closure_newer_than_its_contribution_is_refused_by_name(self):
        s = admit({}, first())
        s[CLOSURE] = {**s[CLOSURE], 'edition': 2}
        with self.assertRaisesRegex(Invalid, 'newer than the contribution'):
            validate_state(s, ROOT, True)


def delta(old, new):
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        write_state(Path(a), old)
        write_state(Path(b), new)
        validate_delta(Path(b), Path(a), new, ROOT)

class EditionDeltaTests(unittest.TestCase):
    def setUp(self):
        self.base = admit({}, first())
        self.ed2 = following(self.base[f'input-artefacts/{RUN}.json'], second)

    def test_a_later_edition_is_sent_then_admitted_or_both_at_once(self):
        sent_only = sent(copy.deepcopy(self.base), self.ed2)
        delta(self.base, sent_only)
        admitted = admit(copy.deepcopy(sent_only), self.ed2)
        delta(sent_only, admitted)
        delta(self.base, admitted)

    def test_a_new_release_names_its_dependents_and_leaves_the_run_none_of_its_evidence(self):
        s = admit({}, first())
        other = contribution(token='3' * 32)
        other['claims'][0].update(statement='The synthetic value is 7.', **{'class': 'hypothesis'})
        admit(s, other)
        admit(s, leaning_on(s, 'c3'))
        base = copy.deepcopy(s)
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].pop(0) and q['claims'].pop(1)))
        delta(base, s)
        kept, gone = claim(s, RUN, 'c1')['id'], claim(s, RUN, 'c3')['id']
        own = canonical_id(RUN, 'evidence', 'e1')

        def released(t, target, change):
            change(next(r for r in t[CLOSURE]['releases'] if r['claim_id'] == target))
            t[edition_path('edition_closure', t[CLOSURE]['id'], 2)] = t[CLOSURE]

        for change, message in (
                (lambda t: released(t, gone, lambda r: r.update(dependents=[])), 'BC-[0-9a-f]{32}.yaml differs at /releases/[0-9]+/dependents'),
                (lambda t: t[f'claims/{kept}.yaml']['evidence_ids'].append(own), 'C-[0-9a-f]{32}.yaml differs at /evidence_ids')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed)
                with self.assertRaisesRegex(Invalid, message):
                    delta(base, changed)

    def test_an_admission_keeps_history_withdrawals_and_envelopes_as_derived(self):
        base = copy.deepcopy(self.base)
        s = admit(copy.deepcopy(base), self.ed2)
        delta(base, s)
        updated, gone = claim(s, RUN, 'c1')['id'], claim(s, RUN, 'c3')['id']
        other = claim(s, RUN, 'c2')['id']

        def closure(t):
            t[CLOSURE] = copy.deepcopy(t[CLOSURE])
            t[edition_path('edition_closure', t[CLOSURE]['id'], 2)] = t[CLOSURE]
            return t[CLOSURE]

        def active(t):
            c = closure(t)
            next(r for r in c['releases'] if r['claim_id'] == gone)['withdrawn'] = False
            c['counts']['withdrawn_claims'] -= 1
            c['counts']['released_claims'] += 1
            t[f'claims/{gone}.yaml']['state'] = 'active'

        for change, message in (
                (lambda t: t[f'claims/{updated}.yaml']['history'][-1].update(evidence_ids=[canonical_id(RUN, 'evidence', 'e4')]),
                 'C-[0-9a-f]{32}.yaml differs at /history/0/evidence_ids'),
                (lambda t: t[f'claims/{updated}.yaml'].update(history=t[f'claims/{updated}.yaml']['history'] * 2),
                 'C-[0-9a-f]{32}.yaml differs at /history'),
                (active, 'BC-[0-9a-f]{32}.yaml differs at /counts/released_claims'),
                (lambda t: t[f'claims/{gone}.yaml'].update(evidence_ids=list(t[f'claims/{other}.yaml']['evidence_ids'])),
                 'C-[0-9a-f]{32}.yaml differs at /evidence_ids')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed)
                with self.assertRaisesRegex(Invalid, message):
                    delta(base, changed)

    def test_an_admitted_or_released_claim_holds_the_envelope_and_valid_time_admission_derives(self):
        message = 'C-[0-9a-f]{{32}}.yaml differs at /{}'
        p = enveloped()
        base = admit({}, p)
        [held] = records(base, 'claims')
        resent = admit(copy.deepcopy(base), following(p, lambda q: None))
        bare = admit(copy.deepcopy(base), following(p, lambda q: q.pop('studies') and q['claims'][0].pop('envelope')))
        timed = first()
        timed['claims'][0]['valid_time'] = valid()
        timed_base = admit({}, copy.deepcopy(timed))
        untimed = admit(copy.deepcopy(timed_base), following(timed, lambda q: q['claims'][0].pop('valid_time')))
        dropped = admit(copy.deepcopy(timed_base), following(timed, lambda q: q['claims'].pop(2)))
        c1 = claim(timed_base, RUN, 'c1')['id']
        c3 = claim(dropped, RUN, 'c3')['id']
        shared = admit({}, first())
        other = contribution(token='3' * 32)
        other['claims'][0].update(statement='The synthetic value is 7.', **{'class': 'hypothesis'})
        admit(shared, other)
        released = admit(copy.deepcopy(shared), following(shared[f'input-artefacts/{RUN}.json'], lambda q: q['claims'].pop(0)))
        kept = claim(shared, RUN, 'c1')['id']
        for name, before, after, change, what in (
                ('a sent envelope changed', base, resent,
                 lambda t: t[f"claims/{held['id']}.yaml"]['envelope']['outcome'].update(metric='mean change'), 'envelope'),
                ('an owned envelope kept though not sent', base, bare,
                 lambda t: t[f"claims/{held['id']}.yaml"].update(envelope=copy.deepcopy(held['envelope'])), 'envelope'),
                ('an owned valid time kept though not sent', timed_base, untimed,
                 lambda t: t[f'claims/{c1}.yaml'].update(valid_time=copy.deepcopy(timed_base[f'claims/{c1}.yaml']['valid_time'])),
                 'valid_time'),
                ('a created valid time changed', {}, timed_base,
                 lambda t: t[f'claims/{c1}.yaml']['valid_time'].update(notes=['Another window.']), 'valid_time'),
                ('a released claim given an envelope', shared, released,
                 lambda t: t[f'claims/{kept}.yaml'].update(envelope=copy.deepcopy(held['envelope'])), 'envelope'),
                ('a withdrawn claim given a valid time', timed_base, dropped,
                 lambda t: t[f'claims/{c3}.yaml'].update(valid_time=valid()), 'valid_time')):
            with self.subTest(name):
                delta(before, after)
                changed = copy.deepcopy(after)
                change(changed)
                with self.assertRaisesRegex(Invalid, message.format(what)):
                    delta(before, changed)

    def test_earlier_editions_and_their_closures_never_change(self):
        admitted = admit(sent(copy.deepcopy(self.base), self.ed2), self.ed2)
        for path in (edition_path('edition', RUN, 1), edition_path('edition_closure', 'BC-' + '1' * 32, 1)):
            with self.subTest(path=path):
                changed = copy.deepcopy(admitted)
                changed[path] = {**changed[path], 'completed_at' if 'closed' in path else 'title': '2027-01-01T00:00:00Z'}
                with self.assertRaisesRegex(Invalid, 'immutable'):
                    delta(admitted, changed)

    def test_a_contribution_changes_only_by_its_next_edition(self):
        changed = copy.deepcopy(self.base)
        changed[f'input-artefacts/{RUN}.json'] = {**changed[f'input-artefacts/{RUN}.json'], 'title': 'Rewritten'}
        changed[edition_path('edition', RUN, 1)] = changed[f'input-artefacts/{RUN}.json']
        with self.assertRaisesRegex(Invalid, 'immutable'):
            delta(self.base, changed)

    def test_a_closure_moves_only_to_close_its_runs_next_edition(self):
        p = contribution('conversation', token='4' * 32)
        base = admit({}, p)
        path = 'briefs/closed/BC-' + '4' * 32 + '.yaml'
        changed = copy.deepcopy(base)
        closure = changed[path]
        cid = closure['claim_dispositions'][0]['claim_id']
        closure.update(schema_version='1.3', edition=2, releases=[
            {'claim_id': cid, 'reason': 'missing', 'withdrawn': True, 'replaced_by': None, 'dependents': []}])
        closure['counts'].update(updated_claims=0, withdrawn_claims=1, released_claims=0)
        changed[f'claims/{cid}.yaml'] = {**changed[f'claims/{cid}.yaml'], 'state': 'withdrawn'}
        with self.assertRaisesRegex(Invalid, 'immutable'):
            delta(base, changed)

    def test_a_claim_is_withdrawn_only_by_a_later_editions_closure_and_then_never_changes(self):
        path = f"claims/{canonical_id(RUN, 'claims', 'c1')}.yaml"
        changed = copy.deepcopy(self.base)
        changed[path] = {**changed[path], 'state': 'withdrawn'}
        with self.assertRaisesRegex(Invalid, 'only a later edition'):
            delta(self.base, changed)
        admitted = admit(sent(copy.deepcopy(self.base), self.ed2), self.ed2)
        gone = f"claims/{canonical_id(RUN, 'claims', 'c3')}.yaml"
        again = copy.deepcopy(admitted)
        again[gone] = {**again[gone], 'uncertainty': 'medium'}
        with self.assertRaisesRegex(Invalid, 'withdrawn claim does not change'):
            delta(admitted, again)


if __name__ == '__main__':
    unittest.main()


def run14(token, **fields):
    p = submission(**fields)
    p['id'] = 'RUN-' + token * 32
    p['edition'] = {'number': 1, 'replaces_sha256': None}
    return p


def enveloped14(token):
    p = enveloped(token * 32)
    p['edition'] = {'number': 1, 'replaces_sha256': None}
    return p


def with_study(p, key, registrations):
    p['studies'] = [{'id': key, 'identifiers': {'registrations': registrations, 'reports': []}}]
    p['claims'][0]['envelope']['design'] = {'study_ids': [key]}
    p['claims'][0]['envelope'].pop('assessments', None)
    return p


class SharedClaimTests(unittest.TestCase):
    def test_a_later_edition_releases_or_updates_a_claim_another_run_shares_with_a_valid_time(self):
        a, b = run14('1', valid_time=valid()), run14('2', valid_time=valid())
        s = admit(admit({}, a), b)
        shared = claim(s, a['id'], 'c1')['id']
        theirs = canonical_id(b['id'], 'evidence', 'e1')

        def second_evidence(q):
            q['evidence'].append({**q['evidence'][0], 'id': 'e2', 'summary': 'Synthetic statement read again.'})
            q['claims'][0]['evidence_ids'] = ['e2']
            q['claims'][0]['valid_time']['intervals'][0]['evidence_ids'] = ['e2']
        for name, run, edition, choose, held in (
                ('rejected', a, following(a, lambda q: None), 'reject', [theirs]),
                ('restated', a, following(a, lambda q: q['claims'][0].update(statement='The synthetic value is 9.')),
                 'accept', [theirs]),
                ('read again', b, following(b, second_evidence), 'accept',
                 sorted([canonical_id(a['id'], 'evidence', 'e1'), canonical_id(b['id'], 'evidence', 'e2')]))):
            with self.subTest(name):
                before = copy.deepcopy(s)
                after = sent(copy.deepcopy(s), edition)
                after.update(plan_admission(after, edition['id'], decisions(edition, choose), ROOT))
                validate_state(after, ROOT, True)
                delta(before, after)
                kept = after[f'claims/{shared}.yaml']
                self.assertEqual((kept['state'], kept['evidence_ids']), ('active', held))
                self.assertEqual(kept['valid_time']['intervals'][0]['evidence_ids'], held)

    def test_a_run_changes_a_claims_envelope_only_while_it_alone_supports_it(self):
        changed = lambda q: q['claims'][0]['envelope']['outcome'].update(metric='mean change')
        a = enveloped14('1')
        alone = admit({}, a)
        held = claim(alone, a['id'], 'c1')
        admit(alone, following(a, changed))
        updated = alone[f"claims/{held['id']}.yaml"]
        self.assertEqual([d['disposition'] for d in alone[CLOSURE]['claim_dispositions']], ['updated'])
        self.assertEqual(updated['envelope']['outcome']['metric'], 'mean change')
        self.assertEqual(updated['history'][0]['envelope'], held['envelope'])

        s = admit(admit({}, enveloped14('1')), enveloped14('2'))
        shared = claim(s, a['id'], 'c1')
        self.assertEqual(len(shared['evidence_ids']), 2)
        before = copy.deepcopy(s)
        admit(s, following(a, changed))
        validate_state(s, ROOT, True)
        delta(before, s)
        kept = s[f"claims/{shared['id']}.yaml"]
        theirs = canonical_id('RUN-' + '2' * 32, 'evidence', 'e1')
        self.assertEqual((kept['state'], kept['evidence_ids'], kept['envelope']['provenance']['evidence_ids']),
                         ('active', [theirs], [theirs]))
        self.assertEqual({k: v for k, v in kept['envelope'].items() if k != 'provenance'},
                         {k: v for k, v in shared['envelope'].items() if k != 'provenance'})
        [disposition] = s[CLOSURE]['claim_dispositions']
        own = s[f"claims/{disposition['claim_id']}.yaml"]
        self.assertEqual((disposition['disposition'], own['envelope']['outcome']['metric']), ('created', 'mean change'))
        [release] = s[CLOSURE]['releases']
        self.assertEqual((release['claim_id'], release['reason'], release['withdrawn'], release['replaced_by']),
                         (shared['id'], 'envelope_differs', False, None))
        self.assertTrue(any(gap.startswith(f"{shared['id']}: ") and 'maintenance reassesses its grade' in gap
                            for gap in s[CLOSURE]['follow_up_gaps']))
        moved = kept['history'][-1]
        self.assertEqual((moved['submission_id'], moved['edition'], moved['moved_to'], moved['statement_changed']),
                         (a['id'], 2, own['id'], False))
        self.assertEqual((moved['evidence_ids'], moved['envelope']), (shared['evidence_ids'], shared['envelope']))
        self.assertEqual(own['history'], [{'submission_id': a['id'], 'edition': 2, 'moved_from': shared['id']}])
        self.assertNotIn('replaced_by', kept)

    def test_support_that_moves_into_an_existing_claim_is_recorded_on_both_claims(self):
        changed = lambda q: q['claims'][0]['envelope']['outcome'].update(metric='mean change')
        a, b, c = enveloped14('1'), enveloped14('2'), enveloped14('3')
        changed(c)
        s = admit(admit(admit({}, a), b), c)
        shared, target = claim(s, a['id'], 'c1'), claim(s, c['id'], 'c1')
        self.assertNotEqual(shared['id'], target['id'])
        a2 = following(a, changed)
        sent(s, a2)
        d = decisions(a2)
        d['claims']['c1'] = {'action': 'merge', 'target': target['id'], 'reason': 'Synthetic merge.'}
        s.update(plan_admission(s, a2['id'], d, ROOT))
        validate_state(s, ROOT, True)
        joined = s[f"claims/{target['id']}.yaml"]
        self.assertEqual(joined['history'][-1], {'submission_id': a['id'], 'edition': 2, 'moved_from': shared['id'],
                                                 **{k: target[k] for k in ('evidence_ids', 'envelope') if k in target}})
        self.assertEqual(s[f"claims/{shared['id']}.yaml"]['history'][-1]['moved_to'], target['id'])
        for name, change in (
                ('no matching entry', lambda t: t[f"claims/{target['id']}.yaml"]['history'][-1].update(moved_from=target['id'])),
                ('another claim', lambda t: t[f"claims/{shared['id']}.yaml"]['history'][-1].update(moved_to=c['id'].replace('RUN-', 'C-')))):
            with self.subTest(name):
                broken = copy.deepcopy(s)
                change(broken)
                with self.assertRaisesRegex(Invalid, 'whose history does not record it'):
                    validate_state(broken, ROOT, True)

    def test_a_new_study_record_never_takes_an_existing_records_id(self):
        x, y = 'nct:NCT01234567', 'nct:NCT00000002'
        a, b = with_study(enveloped14('1'), x, [x, y]), with_study(enveloped14('2'), y, [y])
        s = admit(admit({}, a), b)
        first_record = canonical_id(a['id'], 'studies', x)
        a2 = following(a, lambda q: with_study(q, y, [y]))
        admit(admit(s, a2), following(a2, lambda q: with_study(q, x, [x])))
        validate_state(s, ROOT, True)
        kept = s[f'studies/{first_record}.yaml']
        self.assertEqual([(r['submission_id'], r['edition'], r.get('withdrawn_in')) for r in kept['records']],
                         [(b['id'], 1, None), (a['id'], 2, 3)])
        [held] = [d['claim_id'] for d in s[f"briefs/closed/BC-{'2' * 32}.yaml"]['claim_dispositions']]
        self.assertEqual(s[f'claims/{held}.yaml']['envelope']['design']['study_ids'], [first_record])
        [new] = [r for path, r in s.items() if path.startswith('studies/') and r['id'] != first_record]
        self.assertEqual((new['id'], new['key']), (canonical_id(a['id'], 'studies', f'{x}@3'), x))

    def test_a_study_that_drops_the_identifier_another_run_matched_on_stays_in_its_record(self):
        x, y = 'nct:NCT01234567', 'nct:NCT00000002'
        a, b = with_study(enveloped14('1'), x, [x, y]), with_study(enveloped14('2'), y, [y])
        s = admit(admit({}, a), b)
        before = copy.deepcopy(s)
        admit(s, following(a, lambda q: with_study(q, x, [x])))
        validate_state(s, ROOT, True)
        delta(before, s)
        record = s[f"studies/{canonical_id(a['id'], 'studies', x)}.yaml"]
        self.assertEqual([(r['submission_id'], r['edition']) for r in record['records']], [(b['id'], 1), (a['id'], 2)])
        self.assertEqual(record['matches'][-1]['basis'], [x])

    def test_every_study_a_runs_latest_edition_sent_is_held_by_a_record(self):
        x, y = 'nct:NCT01234567', 'nct:NCT00000002'
        a, b = with_study(enveloped14('1'), x, [x, y]), with_study(enveloped14('2'), y, [y])
        s = admit(admit({}, a), b)
        path = f"studies/{canonical_id(a['id'], 'studies', x)}.yaml"
        s[path] = {**s[path], 'records': [r for r in s[path]['records'] if r['submission_id'] != b['id']]}
        with self.assertRaisesRegex(Invalid, f"{b['id']}: edition 1 sends study {y}, which no study record holds"):
            validate_state(s, ROOT, True)


class AdmissionRerunTests(unittest.TestCase):
    def admitted_pair(self):
        a, b = with_study(enveloped14('1'), 'nct:NCT01234567', ['nct:NCT01234567']), enveloped14('2')
        s = admit({}, a)
        before = copy.deepcopy(s)
        return before, admit(s, b), b

    def test_an_admission_is_what_its_closures_recorded_decisions_make_of_the_base(self):
        before, after, b = self.admitted_pair()
        delta(before, after)
        closure = f"briefs/closed/BC-{'2' * 32}.yaml"
        evidence = f"evidence/{canonical_id(b['id'], 'evidence', 'e1')}.yaml"
        source = f"sources/{canonical_id(b['id'], 'sources', 's1')}.yaml"
        [cid] = [d['claim_id'] for d in after[closure]['claim_dispositions']]
        for name, change, where in (
                ('statement', lambda t: t[f'claims/{cid}.yaml'].update(statement='The synthetic value is 70.'), '/statement'),
                ('evidence summary', lambda t: t[evidence].update(summary='Another summary.'), '/summary'),
                ('source title', lambda t: t[source].update(title='Another title'), '/title'),
                ('provenance', lambda t: t[f'claims/{cid}.yaml']['envelope'].pop('provenance'), '/envelope/provenance'),
                ('disposition', lambda t: t[closure]['claim_dispositions'][0].update(disposition='merged'),
                 '/claim_dispositions/0/disposition|do not admit it')):
            with self.subTest(name):
                changed = copy.deepcopy(after)
                change(changed)
                with self.assertRaisesRegex(Invalid, f'differs at ({where})|{where}'):
                    delta(before, changed)

    def test_admissions_that_change_the_same_records_pass_in_one_delta(self):
        a = run14('1')
        shared = admit({}, a)
        later = admit(copy.deepcopy(shared), following(a, lambda q: q['claims'][0].update(uncertainty='high')))
        for name, base, after in (
                ('two runs merging from an empty base', {}, admit(admit({}, run14('1')), run14('2'))),
                ('two old-schema runs merging', {}, admit(admit({}, contribution(token='1' * 32)),
                                                          contribution(token='2' * 32))),
                ('an edition and a run merging into its claim', shared, admit(later, contribution(token='3' * 32)))):
            with self.subTest(name):
                validate_state(after, ROOT, True)
                delta(base, after)
                broken = copy.deepcopy(after)
                [cid] = {d['claim_id'] for path, r in after.items() if path.startswith('briefs/closed/BC-')
                         for d in r['claim_dispositions']}
                broken[f'claims/{cid}.yaml']['evidence_ids'] = broken[f'claims/{cid}.yaml']['evidence_ids'][:1]
                with self.assertRaisesRegex(Invalid, 'differs at /evidence_ids|evidence'):
                    delta(base, broken)

    def test_only_a_closures_own_text_is_free(self):
        before, after, b = self.admitted_pair()
        closure = f"briefs/closed/BC-{'2' * 32}.yaml"
        free = {('completed_at',), ('claim_dispositions', 0, 'reason'), ('connection_review', 0, 'reason')}
        found = set()

        def leaves(value, path=()):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield from leaves(item, (*path, key))
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    yield from leaves(item, (*path, i))
            else:
                yield path, value
        for path, value in leaves(after[closure]):
            if not path or path[0] in ('touched_files', 'created', 'updated'):
                continue
            changed = copy.deepcopy(after)
            target = changed[closure]
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = (not value if isinstance(value, bool) else value + 1 if isinstance(value, int)
                                else f'{value}x' if isinstance(value, str) else 'x')
            try:
                validate_state(changed, ROOT, True)
                delta(before, changed)
                found.add(path)
            except Invalid:
                pass
        self.assertEqual(found, free)


class EditionReceiptReaderTests(unittest.TestCase):
    def test_readers_find_a_run_through_every_edition_closure(self):
        from unittest import mock
        from scripts import build_knowledge, query_knowledge
        from test_model_operations import QueryFixture
        for module in (build_knowledge, query_knowledge):
            patcher = mock.patch.object(module, 'ROOT', ROOT)
            patcher.start()
            self.addCleanup(patcher.stop)
        p = run14('1')
        p['questions'] = [{'id': 'q1', 'question': 'Which synthetic condition would reverse the choice?', 'claim_ids': []}]
        s = admit({}, p)
        [question] = [path for path in s if path.startswith('questions/')]
        p2 = following(p, lambda q: q['claims'][0].update(uncertainty='high'))
        admit(s, p2)
        self.assertNotIn(question, s[CLOSURE]['touched_files'])
        fixture = QueryFixture(s)
        self.addCleanup(fixture.temp.cleanup)
        exported = fixture.query.research_state(Path(question).stem, repository='example/world', complete=True)
        self.assertEqual([r['id'] for r in exported['provenance']['submissions']], [p['id']])
        self.assertIn(f"briefs/closed/editions/BC-{'1' * 32}/1.yaml",
                      [r['path'] for r in exported['provenance']['receipts']])

    def test_supplied_grades_and_reviews_are_read_from_the_edition_a_closure_admitted(self):
        from scripts.model import CANONICAL_ROOTS, family, indexes
        from scripts.uncertainty_review import reviewed_claims, supplied_assessments
        a = run14('1')
        a['method_metadata']['claim_metadata'] = {'c1': {'uncertainty_review': {'note': 'Synthetic review.'}}}
        s = admit({}, a)

        def renamed(q):
            q['claims'][0]['id'] = 'c9'
            q['method_metadata']['claim_metadata'] = {}
        sent(s, following(a, renamed))
        [cid] = [r['id'] for path, r in s.items() if family(path) == 'claims']
        provenance = {path: r for path, r in s.items() if family(path) not in CANONICAL_ROOTS}
        [supplied] = supplied_assessments(provenance, {cid: s[f'claims/{cid}.yaml']})[cid]
        self.assertEqual(supplied['id'], f"{a['id']}#c1")
        self.assertEqual(reviewed_claims(indexes(s)), {cid: {a['id']}})
