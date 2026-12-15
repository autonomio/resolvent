from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from pathlib import Path

from test_claim_envelope import submission
from test_envelope_admission import enveloped, records
from test_worth import two_studies
from test_model import ROOT, contribution, decisions, state_for, write_state
from test_temporal import valid

from scripts.editions import support_ids
from scripts.gap_finder import awaiting_recheck
from scripts.studies import canonical_worth
from scripts.model import Invalid, digest, edition_number, edition_path, validate_delta, validate_state
from scripts.model_operations import model_digest
from scripts.world_control import admission_changes, canonical_id, plan_admission, plan_maintenance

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
        self.assertEqual((updated['state'], updated['evidence_ids']), ('active', [support_ids(ed2, {})['evidence']['e4']]))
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
        dropped = s[f"evidence/{before['c1']['evidence_ids'][0]}.yaml"]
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

    def test_a_transfer_to_an_existing_claim_needs_review_even_when_neither_is_released(self):
        p = first()
        p['claims'][1]['statement'] = p['claims'][0]['statement']
        base = admit({}, p)
        next_run = following(p, lambda q: q['claims'][1].update(statement=p['claims'][2]['statement']))
        state = admit(base.copy(), next_run)
        delta(base, state)
        destination = claim(state, RUN, 'c3')['id']
        self.assertNotIn('releases', state[CLOSURE])
        self.assertIn(destination, awaiting_recheck(state))
        self.assertTrue(any(gap.startswith(destination) for gap in state[CLOSURE]['follow_up_gaps']))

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

    def test_changed_support_cannot_rewrite_a_withdrawn_claim_or_a_history_entry(self):
        p = first()
        base = admit({}, p)
        original = claim(base, RUN, 'c1')['evidence_ids'][0]

        def revise(q):
            q['claims'][0]['statement'] = 'The synthetic value is 47.'
            q['evidence'][0]['summary'] = 'Evidence for 47.'
            q['sources'][0]['title'] = 'Corrected source'

        revised = following(p, revise)
        after = admit(copy.deepcopy(base), revised)
        delta(base, after)
        old = claim(after, RUN, 'c1')
        self.assertEqual(old['state'], 'withdrawn')
        self.assertEqual(old['evidence_ids'], [original])
        evidence = after[f'evidence/{original}.yaml']
        self.assertEqual(evidence['summary'], p['evidence'][0]['summary'])
        source = evidence['source_ids'][0]
        self.assertEqual(after[f'sources/{source}.yaml'], base[f'sources/{source}.yaml'])
        new = after[f"claims/{old['replaced_by']}.yaml"]
        self.assertEqual(after[f"evidence/{new['evidence_ids'][0]}.yaml"]['summary'], 'Evidence for 47.')
        kept = claim(after, RUN, 'c2')
        self.assertEqual(kept['history'][0]['evidence_ids'], claim(base, RUN, 'c2')['evidence_ids'])
        self.assertNotEqual(kept['evidence_ids'], kept['history'][0]['evidence_ids'])
        third = admit(copy.deepcopy(after), following(revised, lambda q: None))
        delta(after, third)
        self.assertEqual(claim(third, RUN, 'c2')['history'], kept['history'])

    def test_history_keeps_the_support_before_another_run_joins_leaves_and_returns(self):
        p, q = first(), first()
        q['id'] = 'RUN-' + '2' * 32
        omitted = following(p, lambda r: r['claims'].pop(0))
        restored = following(omitted, lambda r: r.update(claims=p['claims']))
        state = admit({}, p)
        expected = []
        for run in (q, omitted, restored):
            prior = claim(state, RUN, 'c1')
            stamp = prior['edition']
            expected.append(dict(submission_id=stamp['submission_id'], edition=stamp['number'],
                                 evidence_ids=prior['evidence_ids']))
            after = admit(copy.deepcopy(state), run)
            delta(state, after)
            self.assertEqual(claim(after, RUN, 'c1')['history'], expected)
            state = after
        self.assertEqual(claim(state, RUN, 'c1')['evidence_ids'], expected[1]['evidence_ids'])
        unchanged = admit(copy.deepcopy(state), following(restored, lambda r: None))
        delta(state, unchanged)
        self.assertEqual(claim(unchanged, RUN, 'c1')['history'], expected)

    def test_an_older_run_adding_evidence_preserves_the_last_edition(self):
        p = first()
        base = admit({}, p)
        prior = claim(base, RUN, 'c1')
        for version in ('1.0', '1.1', '1.2', '1.3'):
            with self.subTest(version=version):
                other = contribution(token='2' * 32)
                other['schema_version'] = version
                other['claims'][0]['statement'] = prior['statement']
                joined = admit(copy.deepcopy(base), other)
                delta(base, joined)
                current = claim(joined, RUN, 'c1')
                self.assertEqual(current['edition'], prior['edition'])
                self.assertEqual(len(current['evidence_ids']), 2)
                snapshot, = current['history']
                self.assertEqual(snapshot, dict(submission_id=RUN, edition=1, evidence_ids=prior['evidence_ids']))

                legacy = admit(admit({}, dict(other, id=RUN)), other)
                merged = claim(legacy, RUN, 'c1')
                self.assertEqual(len(merged['evidence_ids']), 2)
                self.assertNotIn('edition', merged)
                self.assertNotIn('history', merged)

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
        with self.assertRaisesRegex(Invalid, 'as of edition 1 of RUN-[0-9a-f]{32}: span .* does not hold \'-0.51\''):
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
                                                   'reviewed_editions': [s[CLOSURE]['id'] + '/2'],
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
        self.assertNotIn(support_ids(other, {})['evidence']['e1'], joined['evidence_ids'])

    def test_a_replaced_premise_keeps_the_earlier_evidence_intact(self):
        p = first()
        p['evidence'][1]['premise_claim_ids'] = ['c1']
        before = admit({}, p)
        after = admit(before.copy(), following(p, lambda q: q['claims'][0].update(statement='The synthetic value is 11.')))
        delta(before, after)
        [old] = claim(before, RUN, 'c2')['evidence_ids']
        [new] = claim(after, RUN, 'c2')['evidence_ids']
        self.assertEqual(after[f'evidence/{old}.yaml']['premise_claim_ids'], [claim(before, RUN, 'c1')['id']])
        self.assertEqual(after[f'evidence/{new}.yaml']['premise_claim_ids'], [claim(after, RUN, 'c1')['replaced_by']])

    def test_a_resend_keeps_the_order_in_which_main_reports_arrived(self):
        a, b = 'doi:10.1000/a', 'doi:10.1000/b'
        p = first()
        p['studies'] = [{'id': a, 'identifiers': {'registrations': [], 'reports': [{'main': True, 'doi': a}]}}]
        q = copy.deepcopy(p)
        q['id'] = 'RUN-' + '2' * 32
        q['studies'][0]['identifiers']['reports'] = [{'main': True, 'doi': b}, {'main': False, 'doi': a}]
        state = admit(admit({}, p), q)
        after = admit(copy.deepcopy(state), following(p, lambda r: None))
        delta(state, after)
        record, = records(after, 'studies')
        self.assertEqual((record['key'], record['aliases']), (a, [b]))
        self.assertEqual([(r['submission_id'], r['edition']) for r in record['records']], [(RUN, 2), (q['id'], 1)])

    def test_reusing_an_old_study_key_preserves_both_study_records(self):
        first_run = enveloped()
        base = admit({}, first_run)
        [original] = records(base, 'studies')

        def change_key(sent):
            key = 'pmid:32000001'
            sent['studies'][0].update(id=key, identifiers={'registrations': [], 'reports': [{'main': True, 'pmid': key}]})
            envelope = sent['claims'][0]['envelope']
            envelope['design']['study_ids'] = [key]
            envelope['assessments'][0]['study_id'] = key

        second_run = following(first_run, change_key)
        admit(base, second_run)

        def reintroduce(sent):
            another = copy.deepcopy(first_run['studies'][0])
            another['identifiers']['reports'] = another['identifiers']['reports'][:1]
            sent['studies'].insert(0, another)

        after = admit(copy.deepcopy(base), following(second_run, reintroduce))
        delta(base, after)
        kept = after[f"studies/{original['id']}.yaml"]
        self.assertEqual(kept['key'], 'pmid:32000001')
        new_id = canonical_id(RUN, 'studies', first_run['studies'][0]['id'] + '@3')
        self.assertEqual(after[f'studies/{new_id}.yaml']['key'], original['key'])

    def test_a_study_can_still_match_through_an_identifier_only_the_prior_edition_reported(self):
        p, q = enveloped(), enveloped(token='2' * 32)
        q['studies'][0]['identifiers']['reports'] = [{'main': True, 'pmid': 'pmid:7777'}]
        base = admit(admit({}, p), q)

        def revise(sent):
            key = 'pmid:32000001'
            sent['studies'][0].update(id=key, identifiers={'registrations': [], 'reports': [{'main': True, 'pmid': key}]})
            envelope = sent['claims'][0]['envelope']
            envelope['design']['study_ids'] = [key]
            envelope['assessments'][0]['study_id'] = key

        after = admit(copy.deepcopy(base), following(p, revise))
        delta(base, after)
        [study] = records(after, 'studies')
        self.assertEqual(study['matches'][-1]['basis'], ['pmid:32000001'])
        [joined] = records(after, 'claims')
        self.assertEqual(joined['envelope']['design']['study_ids'], [study['id']])

    def test_either_run_can_leave_a_shared_envelope_without_changing_the_other_runs_claim(self):
        for creator_changes in (True, False):
            for remove in (True, False):
                with self.subTest(creator_changes=creator_changes, remove=remove):
                    p, q = enveloped(), enveloped(token='2' * 32)
                    state = admit(admit({}, p), q)
                    leaving, staying = (p, q) if creator_changes else (q, p)
                    old = claim(state, RUN, 'c1')['id']

                    def change(sent):
                        if remove:
                            del sent['claims'][0]['envelope']
                        else:
                            sent['claims'][0]['envelope']['outcome']['metric'] = 'mean change'

                    after = admit(copy.deepcopy(state), following(leaving, change))
                    delta(state, after)
                    kept = after[f'claims/{old}.yaml']
                    self.assertEqual(kept['envelope']['outcome']['metric'], 'mean difference')
                    self.assertEqual(kept['evidence_ids'], [support_ids(staying, {})['evidence']['e1']])
                    self.assertEqual(kept['envelope']['provenance']['evidence_ids'], kept['evidence_ids'])
                    self.assertIn(old, awaiting_recheck(after))
                    [new] = [c for c in records(after, 'claims') if c['id'] != old]
                    self.assertEqual('envelope' in new, not remove)
                    self.assertEqual(new['state'], 'active')
                    outgoing, incoming = kept['history'][-1], new['history'][0]
                    self.assertEqual(outgoing['moved_to'], new['id'])
                    self.assertEqual(incoming['moved_from'], old)
                    self.assertEqual(outgoing['evidence_ids'], state[f'claims/{old}.yaml']['evidence_ids'])
                    for link in (outgoing, incoming):
                        self.assertEqual(link['moved_in'], dict(submission_id=leaving['id'], number=2))
                        self.assertFalse(link['statement_changed'])
                    self.assertNotIn('replaced_by', kept)

                    def revise(sent):
                        sent['claims'][0]['statement'] += ' Revised.'

                    later = admit(copy.deepcopy(after), following(staying, revise))
                    validate_state(later, ROOT, True)
                    delta(after, later)
                    self.assertEqual(later[f'claims/{old}.yaml']['state'], 'withdrawn')

    def test_rewording_a_shared_claim_links_the_transfer_without_replacing_the_claim(self):
        p, q = first(), first()
        q['id'] = 'RUN-' + '2' * 32
        base = admit(admit({}, p), q)
        sent = following(p, lambda r: r['claims'][0].update(statement='The revised value is 10.'))
        state = admit(copy.deepcopy(base), sent)
        delta(base, state)
        old = claim(state, RUN, 'c1')
        new = claim(state, RUN, 'c1@2')
        self.assertEqual(old['state'], 'active')
        self.assertNotIn('replaced_by', old)
        self.assertNotIn('replaces', new)
        release, = state[CLOSURE]['releases']
        self.assertEqual(release['claim_id'], old['id'])
        self.assertFalse(release['withdrawn'])
        self.assertIsNone(release['replaced_by'])
        outgoing, incoming = old['history'][-1], new['history'][0]
        self.assertEqual(outgoing['submission_id'], q['id'])
        self.assertEqual(outgoing['moved_to'], new['id'])
        self.assertEqual(incoming['moved_from'], old['id'])
        for link in (outgoing, incoming):
            self.assertTrue(link['statement_changed'])
            self.assertEqual(link['moved_in'], {'submission_id': RUN, 'number': 2})
        for change in (lambda a, b: a.pop('history'), lambda a, b: b.pop('history'),
                       lambda a, b: a['history'][-1].update(statement_changed=False),
                       lambda a, b: b['history'][0].update(moved_from=b['id']),
                       lambda a, b: b['history'][0]['moved_in'].update(submission_id=q['id'])):
            with self.subTest(change=change):
                damaged = copy.deepcopy(state)
                change(claim(damaged, RUN, 'c1'), claim(damaged, RUN, 'c1@2'))
                with self.assertRaisesRegex(Invalid, 'transfer'):
                    validate_state(damaged, ROOT, True)

    def test_only_an_admitted_candidate_can_supply_a_replacement(self):
        from itertools import product

        p = first()
        p['claims'][1]['statement'] = p['claims'][0]['statement']
        for shared, merge, action, reverse in product((False, True), (False, True),
                                                       ('omit', 'reject', 'defer'), (False, True)):
            with self.subTest(shared=shared, merge=merge, action=action, reverse=reverse):
                base = admit({}, p)
                if shared:
                    admit(base, dict(first(), id='RUN-' + '2' * 32))
                q = following(p, lambda r: None)
                q['claims'][1]['statement'] = q['claims'][2]['statement'] if merge else 'A revised finding.'
                if action == 'omit':
                    del q['claims'][0]
                if reverse:
                    q['claims'].reverse()
                given = decisions(q)
                if action != 'omit':
                    given['claims']['c1']['action'] = action
                    del given['connection_review']['c1']
                after = sent(dict(base), q)
                after.update(plan_admission(after, RUN, given, ROOT))
                delta(base, after)
                old = claim(after, RUN, 'c1')
                destination = claim(after, RUN, 'c3' if merge else 'c2')
                release, = after[CLOSURE]['releases']
                self.assertEqual(release['reason'], 'statement_changed')
                self.assertEqual(release['withdrawn'], not shared)
                if shared:
                    self.assertIsNone(release['replaced_by'])
                    self.assertEqual(old['history'][-1]['moved_to'], destination['id'])
                    self.assertEqual(destination['history'][-1]['moved_from'], old['id'])
                else:
                    self.assertEqual(release['replaced_by'], destination['id'])
                    self.assertEqual(old['replaced_by'], destination['id'])
                    self.assertEqual(destination['replaces'], [old['id']])

    def test_a_withdrawn_claim_names_the_first_admitted_successor_even_if_the_closure_is_reordered(self):
        p = first()
        p['claims'][1]['statement'] = p['claims'][0]['statement']
        base = admit({}, p)
        q = following(p, lambda r: None)
        q['claims'][0]['statement'] = 'First revised statement.'
        q['claims'][1]['statement'] = 'Second revised statement.'
        state = admit(dict(base), q)
        old = claim(state, RUN, 'c1')
        receipt = state[CLOSURE]
        destinations = {d['candidate_id']: d['claim_id'] for d in receipt['claim_dispositions']}
        self.assertEqual(old['replaced_by'], destinations['c1'])
        receipt['claim_dispositions'].reverse()
        state[edition_path('edition_closure', receipt['id'], 2)] = receipt
        validate_state(state, ROOT, True)
        receipt['releases'][0]['replaced_by'] = old['replaced_by'] = destinations['c2']
        del state[f"claims/{destinations['c1']}.yaml"]['replaces']
        state[f"claims/{destinations['c2']}.yaml"]['replaces'] = [old['id']]
        with self.assertRaisesRegex(Invalid, 'candidate c1 became'):
            validate_state(state, ROOT, True)

    def test_each_destination_of_a_split_has_its_own_return_link(self):
        p, q = first(), first()
        q['id'] = 'RUN-' + '2' * 32
        p['claims'][1]['statement'] = p['claims'][0]['statement']
        base = admit(admit({}, p), q)
        def split(r):
            r['claims'][0]['statement'] = 'First revised statement.'
            r['claims'][1]['statement'] = 'Second revised statement.'
        state = admit(copy.deepcopy(base), following(p, split))
        delta(base, state)
        old = claim(state, RUN, 'c1')
        joined, *moves = old['history']
        self.assertNotIn('moved_to', joined)
        destinations = {entry['moved_to'] for entry in moves}
        self.assertEqual(len(destinations), 2)
        for cid in destinations:
            self.assertEqual(state[f'claims/{cid}.yaml']['history'][0]['moved_from'], old['id'])

    def test_a_changed_shared_claim_can_join_an_existing_match_and_both_need_review(self):
        p, q, r = enveloped(), enveloped(token='2' * 32), enveloped(token='3' * 32)
        def change(sent):
            sent['claims'][0]['envelope']['outcome']['metric'] = 'mean change'
        change(r)
        base = admit(admit(admit({}, p), q), r)
        after = admit(copy.deepcopy(base), following(p, change))
        delta(base, after)
        old, joined = claim(after, RUN, 'c1'), claim(after, r['id'], 'c1')
        self.assertEqual(len(records(after, 'claims')), 2)
        self.assertEqual(len(joined['evidence_ids']), 2)
        self.assertEqual(set(awaiting_recheck(after)), {old['id'], joined['id']})
        self.assertEqual(old['history'][-1]['moved_to'], joined['id'])
        self.assertEqual(joined['history'][-1]['moved_from'], old['id'])
        self.assertEqual(joined['history'][-1]['evidence_ids'], claim(base, r['id'], 'c1')['evidence_ids'])

    def test_rewording_can_join_a_legacy_claim_when_the_envelope_still_fits(self):
        p, legacy = enveloped(), contribution(token='2' * 32)
        statement = p['claims'][0]['statement'] + ' Revised.'
        legacy['claims'][0]['statement'] = statement
        base = admit(admit({}, legacy), p)
        target = claim(base, legacy['id'], 'c1')['id']
        q = following(p, lambda r: r['claims'][0].update(statement=statement))
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                plan = decisions(q)
                if explicit:
                    plan['claims']['c1'].update(action='merge', target=target)
                state = sent(copy.deepcopy(base), q)
                state.update(plan_admission(state, q['id'], plan, ROOT))
                delta(base, state)
                self.assertEqual(claim(state, RUN, 'c1')['replaced_by'], target)
                joined = state[f'claims/{target}.yaml']
                self.assertIn('envelope', joined)
                snapshot, = joined['history']
                self.assertEqual(snapshot['evidence_ids'], base[f'claims/{target}.yaml']['evidence_ids'])
                self.assertNotIn('envelope', snapshot)

    def test_a_transfer_into_a_legacy_claim_keeps_its_prior_evidence(self):
        legacy = contribution(token='4' * 32)
        legacy['claims'][0]['statement'] = 'An earlier finding.'
        p, q = first(), first()
        q['id'] = 'RUN-' + '2' * 32
        base = admit(admit(admit({}, legacy), p), q)
        original = claim(base, legacy['id'], 'c1')
        self.assertNotIn('edition', original)
        revision = following(p, lambda r: r['claims'][0].update(statement=original['statement']))
        state = admit(copy.deepcopy(base), revision)
        delta(base, state)
        updated = claim(state, legacy['id'], 'c1')
        entry, = updated['history']
        self.assertEqual(entry['moved_from'], claim(base, RUN, 'c1')['id'])
        self.assertEqual(entry['evidence_ids'], original['evidence_ids'])
        entry['evidence_ids'] = updated['evidence_ids']
        with self.assertRaisesRegex(Invalid, 'differs from admission at /history'):
            delta(base, state)

    def test_history_cannot_name_an_unrelated_closed_run(self):
        state = admit(admit({}, first()), following(first(), second))
        other = enveloped(token='2' * 32)
        admit(state, other)
        claim(state, RUN, 'c1')['history'][0]['submission_id'] = other['id']
        with self.assertRaisesRegex(Invalid, 'neither admits nor releases'):
            validate_state(state, ROOT, True)

    def test_history_cannot_name_an_edition_still_waiting_for_admission(self):
        p = enveloped()
        state = admit({}, p)
        q = following(p, lambda sent: sent['claims'][0]['envelope']['outcome'].update(metric='mean change'))
        admit(state, q)
        sent(state, following(q, lambda _: None))
        claim(state, RUN, 'c1')['history'][0]['edition'] = 3
        with self.assertRaisesRegex(Invalid, 'names edition 3'):
            validate_state(state, ROOT)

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

    def test_a_resend_matches_later_candidates_against_the_grade_admission_gives_them(self):
        from itertools import product
        from unittest.mock import patch
        from test_model_operations import maintain, reassessment
        from test_worth import combined_records

        p = first()
        base = admit({}, p)
        identifier = claim(base, RUN, 'c1')['id']
        with patch('test_model_operations.ROOT', ROOT):
            reviewed, _, _ = maintain(base, [reassessment(base, [identifier], 'medium')])
        _, low, _, lowered = combined_records()
        for sent_before, state in ((p, reviewed), (low, lowered)):
            rid = sent_before['id']
            destination = claim(state, rid, 'c1')
            self.assertEqual(destination['uncertainty'], 'medium')
            supplied = sent_before['claims'][0]['uncertainty']
            for grade, explicit, reverse in product(('medium', supplied), (False, True), (False, True)):
                joins = grade == 'medium' or state is lowered
                with self.subTest(supplied=supplied, grade=grade, explicit=explicit, reverse=reverse):
                    q = following(sent_before, lambda r: None)
                    extra = dict(q['claims'][0], id='c4', uncertainty=grade)
                    q['claims'].insert(0 if reverse else len(q['claims']), extra)
                    given = decisions(q)
                    if explicit:
                        given['claims']['c4'].update(action='merge', target=destination['id'])
                    pending = sent(dict(state), q)
                    if explicit and not joins:
                        with self.assertRaisesRegex(Invalid, 'uncertainty'):
                            plan_admission(pending, rid, given, ROOT)
                        continue
                    pending.update(plan_admission(pending, rid, given, ROOT))
                    delta(state, pending)
                    receipt = pending[f"briefs/closed/{rid.replace('RUN-', 'BC-')}.yaml"]
                    decision = next(d for d in receipt['claim_dispositions'] if d['candidate_id'] == 'c4')
                    self.assertEqual(decision['claim_id'] == destination['id'], joins)

    def test_a_later_edition_releases_a_claim_whose_grade_or_time_scope_it_changes(self):
        s = admit({}, first())
        before = claim(s, RUN, 'c1')['id']
        admit(s, following(s[f'input-artefacts/{RUN}.json'], lambda q: q['claims'][0].update(uncertainty='medium')))
        validate_state(s, ROOT, True)
        [release] = s[CLOSURE]['releases']
        self.assertEqual((release['claim_id'], release['reason'], release['withdrawn']), (before, 'uncertainty_changed', True))
        self.assertEqual(s[f"claims/{release['replaced_by']}.yaml"]['uncertainty'], 'medium')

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
            for field in ('admission_decisions', 'model_operations', 'model_decisions_sha256', 'model_base_sha256'):
                c.pop(field)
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

        for change, message in ((other_id, 'creates .* for candidate c2, which is not the run\'s ID for it'),
                                (other_reason, 'releases C-[0-9a-f]{32} as class changed; candidate c2 gives statement changed'),
                                (other_replacement, 'naming C-[0-9a-f]{32} as its replacement'),
                                (other_stamp, 'names edition 1 of RUN-[0-9a-f]{32}, whose closure neither admits nor releases it')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed)
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(changed, ROOT, True)

    def test_corrections_can_only_target_an_edition_already_admitted_on_the_base(self):
        p = first()
        parent = following(p, second)
        correction = contribution('source_material', '3' * 32)
        correction.update(schema_version='1.4', parent_run_id=RUN, sources=[], evidence=[], claims=[],
                          report_passage_target={'submission_sha256': digest(p), 'report_id': 'report',
                                                 'passage_id': 'limitation-0'})
        correction['handoff']['no_claims_reason'] = 'The correction supplies no replacement claim.'
        for advance in (False, True):
            with self.subTest(advance=advance):
                base = admit({}, p)
                if advance:
                    admit(base, correction)
                child = following(correction, lambda q: None) if advance else copy.deepcopy(correction)
                child['report_passage_target']['submission_sha256'] = digest(parent)
                updated = admit(base.copy(), parent)
                state = admit(updated.copy(), child)
                delta(updated, state)
                with self.assertRaisesRegex(Invalid, 'closed on the accepted base at the cited digest'):
                    delta(base, state)

    def test_a_past_editions_report_target_still_has_to_match_its_parent(self):
        parent = contribution(token='2' * 32)
        correction = first()
        correction.update(parent_run_id=parent['id'], report_passage_target={
            'submission_sha256': digest(parent), 'report_id': 'report', 'passage_id': 'limitation-0'})
        state = admit(admit({}, parent), correction)
        admit(state, following(correction, lambda q: q.pop('report_passage_target')))
        altered = rechained(state, lambda q: q['report_passage_target'].update(submission_sha256='0' * 64))
        with self.assertRaisesRegex(Invalid, 'differs from every admitted edition'):
            validate_state(altered, ROOT, True)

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

    def test_a_shared_study_keeps_the_latest_record_from_each_run(self):
        state = admit({}, enveloped())
        other = enveloped(token='2' * 32)
        admit(state, other)
        record, = records(state, 'studies')
        record['records'] = [r for r in record['records'] if r['submission_id'] != other['id']]
        with self.assertRaisesRegex(Invalid, 'no record holds study'):
            validate_state(state, ROOT, True)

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

    def test_maintenance_cannot_change_edition_records_or_invent_an_envelope(self):
        for field in ('envelope', 'edition', 'history', 'evidence', 'sources', 'legacy'):
            with self.subTest(field):
                base = admit({}, contribution() if field == 'legacy' else enveloped())
                state = copy.deepcopy(base)
                kind = field if field in ('sources', 'evidence') else 'claims'
                record, = records(state, kind)
                path = f"{kind}/{record['id']}.yaml"
                if field == 'legacy':
                    record['envelope'] = {'outcome': {'name': 'Invented.'}}
                elif field == 'history':
                    record['history'] = [dict(submission_id=RUN, edition=1, evidence_ids=record['evidence_ids'])]
                elif field in ('sources', 'evidence'):
                    record['title' if field == 'sources' else 'summary'] = 'A different record.'
                else:
                    del record[field]
                mid = 'M-' + 'a' * 32
                state[f'maintenance/{mid}.yaml'] = dict(id=mid, schema_version='1.0', status='completed',
                    created_at='2026-06-01T00:00:00Z', base_commit='a' * 40, claim_ids=[], reviewed_claim_ids=[],
                    touched_files=[path], findings=['Changed a record.'], deferred=[], no_change_reason=None)
                validate_state(state, ROOT, True)
                with self.assertRaisesRegex(Invalid, '[Oo]nly admission'):
                    delta(base, state)

    def test_replay_orders_closures_by_instant(self):
        for earlier in ('2026-06-01T00:00:00Z', '2026-06-01T02:00:00+02:00'):
            with self.subTest(earlier=earlier):
                state = {}
                for p, stamp in ((enveloped(), earlier), (enveloped('2' * 32), '2026-06-01T00:00:00.200000Z')):
                    sent(state, p)
                    state.update(admission_changes(state, p['id'], decisions(p), stamp))
                validate_state(state, ROOT, True)
                delta({}, state)

    def test_two_runs_may_each_update_a_shared_claim_in_one_delta(self):
        p, q = first(), first()
        q['id'] = 'RUN-' + '2' * 32
        base = admit(admit({}, p), q)
        state = copy.deepcopy(base)
        for run in (p, q):
            admit(state, following(run, lambda r: r['claims'][0].update(evidence_ids=['e4'])))
        validate_state(state, ROOT, True)
        delta(base, state)
        history = claim(state, RUN, 'c1')['history']
        self.assertEqual([len(h['evidence_ids']) for h in history], [1, 2, 2])
        self.assertEqual(history[1]['evidence_ids'], claim(base, RUN, 'c1')['evidence_ids'])
        history[2]['evidence_ids'] = history[1]['evidence_ids']
        with self.assertRaisesRegex(Invalid, 'differs from admission at /history'):
            delta(base, state)

    def test_maintenance_cannot_erase_a_study_match(self):
        base = admit(admit({}, enveloped()), enveloped('2' * 32))
        state = copy.deepcopy(base)
        study, = records(state, 'studies')
        self.assertTrue(study['matches'])
        study['matches'].clear()
        mid = 'M-' + 'a' * 32
        state[f'maintenance/{mid}.yaml'] = dict(id=mid, schema_version='1.0', status='completed',
            created_at='2026-06-01T00:00:00Z', base_commit='a' * 40, claim_ids=[], reviewed_claim_ids=[],
            touched_files=[f"studies/{study['id']}.yaml"], findings=['Removed a match.'], deferred=[], no_change_reason=None)
        with self.assertRaisesRegex(Invalid, 'only admission can write study records'):
            delta(base, state)

    def test_backdating_an_edition_cannot_turn_an_earlier_review_into_a_recheck(self):
        def review(base, token, created):
            mid = 'M-' + token * 32
            path = f'maintenance/{mid}.yaml'
            state = dict(base)
            state[path] = dict(id=mid, schema_version='1.2', status='pending', created_at=created,
                               base_commit='a' * 40, claim_ids=[cid], reviewed_claim_ids=[], touched_files=[],
                               findings=[], deferred=[], no_change_reason=None)
            decision = dict(expected_model_sha256=model_digest(state), model_operations=[],
                            reviewed_claim_ids=[cid], no_change_reason='No change to the grade.')
            state.update(plan_maintenance(state, mid, decision, ROOT))
            return state

        p = enveloped()
        base = admit(admit({}, p), enveloped('2' * 32))
        cid = claim(base, RUN, 'c1')['id']
        base = review(base, 'a', '2020-06-01T00:00:00Z')
        changed = following(p, lambda q: q['claims'][0]['envelope']['outcome'].update(metric='mean'))
        after = admit(copy.deepcopy(base), changed)
        self.assertIn(cid, awaiting_recheck(after))
        archive = edition_path('edition_closure', after[CLOSURE]['id'], 2)
        for path in (CLOSURE, archive):
            after[path]['completed_at'] = '2019-01-01T00:00:00Z'
        validate_state(after, ROOT, True)
        delta(base, after)
        self.assertIn(cid, awaiting_recheck(after))
        checked = review(after, 'b', '2021-06-01T00:00:00Z')
        record = checked['maintenance/M-' + 'b' * 32 + '.yaml']
        self.assertEqual(record['reviewed_editions'], [after[CLOSURE]['id'] + '/2'])
        delta(after, checked)
        self.assertNotIn(cid, awaiting_recheck(checked))
        with self.assertRaisesRegex(Invalid, 'before maintenance'):
            delta(base, checked)

    def test_maintenance_recognizes_every_admitted_timestamp(self):
        from scripts.gap_finder import awaiting_reassessment, reviewed_editions
        from scripts.model import indexes

        for kind in ('release', 'worth'):
            p = enveloped() if kind == 'release' else two_studies(0)
            base = admit({}, p)
            cid = claim(base, RUN, 'c1')['id']
            if kind == 'release':
                admit(base, enveloped('2' * 32))
                next_input = following(p, lambda r: r['claims'][0]['envelope']['outcome'].update(metric='mean'))
                waiting = awaiting_recheck
            else:
                next_input = two_studies(30, '2' * 32)
                next_input['claims'][0]['uncertainty'] = 'high'
                waiting = awaiting_reassessment
            state = admit(base.copy(), next_input)
            key = next_input['id'].replace('RUN-', 'BC-')
            ref = f'{key}/{edition_number(next_input)}'
            receipt = state[f'briefs/closed/{key}.yaml']
            for stamp in ('2026-06-01t00:00:00z', '2026-06-01T00:00:00Z', '2026-06-01T05:30:00+05:30'):
                with self.subTest(kind=kind, stamp=stamp):
                    receipt['completed_at'] = stamp
                    state[edition_path('edition_closure', key, edition_number(next_input))]['completed_at'] = stamp
                    validate_state(state, ROOT, True)
                    delta(base, state)
                    record = dict(status='completed', created_at='2026-06-01t00:00:01z', reviewed_claim_ids=[cid])
                    record['reviewed_editions'] = reviewed_editions(indexes(state), record)
                    self.assertEqual(record['reviewed_editions'], [ref])
                    self.assertIn(cid, waiting(state))
                    mid = 'M-' + 'b' * 32
                    self.assertNotIn(cid, waiting(state | {f'maintenance/{mid}.yaml': dict(record, id=mid)}))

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
                                                               'reviewed_editions': [s[CLOSURE]['id'] + '/2'],
                                                               'reviewed_claim_ids': [kept]}
                self.assertEqual(kept not in awaiting_recheck(state), cleared)


class EditionStateTests(unittest.TestCase):
    def test_every_edition_keeps_the_original_decisions_operations_and_digests(self):
        p = first()
        p['connectors'] = [{'id': 'r1', 'from': 'c1', 'to': 'c2', 'type': 'coupling', 'spec': 'structural:weak:balanced',
                            'uncertainty': 'high', 'reason': 'Supplied relation.', 'evidence_ids': ['e1']}]
        state = admit(admit({}, p), following(p, lambda r: r.update(connectors=[])))
        fields = ('admission_decisions', 'model_operations', 'model_base_sha256', 'model_decisions_sha256')
        for number in (1, 2):
            for missing in [(field,) for field in fields] + [fields]:
                with self.subTest(number=number, missing=missing):
                    changed = copy.deepcopy(state)
                    receipt = changed[edition_path('edition_closure', state[CLOSURE]['id'], number)]
                    for field in missing:
                        del receipt[field]
                    if number == 2:
                        changed[CLOSURE] = receipt
                    with self.assertRaisesRegex(Invalid, 'required property'):
                        validate_state(changed, ROOT, True)

    def test_a_sent_edition_awaits_admission_after_the_closure_of_the_one_before(self):
        s = admit({}, first())
        sent(s, following(s[f'input-artefacts/{RUN}.json'], second))
        validate_state(s, ROOT)
        with self.assertRaisesRegex(Invalid, 'Awaiting admission'):
            validate_state(s, ROOT, True)

    def test_a_new_run_cannot_submit_two_pending_editions_together(self):
        p = first()
        state = sent(sent({}, p), following(p, second))
        with self.assertRaisesRegex(Invalid, 'edition 1 must be admitted before edition 2'):
            validate_state(state, ROOT)
        with self.assertRaisesRegex(Invalid, 'edition 1 must be admitted before edition 2'):
            delta({}, state)

    def test_an_edition_cannot_supersede_one_still_awaiting_admission(self):
        p = first()
        for base in ({}, admit({}, p)):
            pending = p if not base else following(p, second)
            before = sent(base, pending)
            validate_state(before, ROOT)
            after = sent(copy.deepcopy(before), following(pending, lambda q: None))
            with self.assertRaisesRegex(Invalid, 'must be admitted before'):
                validate_state(after, ROOT)
            with self.assertRaisesRegex(Invalid, 'must be admitted before'):
                delta(before, after)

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
        with self.assertRaisesRegex(Invalid, 'only a contribution under protocol 1.4 or later keeps editions'):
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

    def test_an_input_cannot_read_a_claim_from_its_own_or_a_later_admission(self):
        for source in ('self', 'later', 'earlier'):
            with self.subTest(source=source):
                reader = contribution('intra_model')
                reader['claims'][0]['statement'] = 'A separate synthetic result.'
                other = contribution(token='2' * 32)
                origin = reader if source == 'self' else other
                reader['method_metadata'].update(source_claim_ids=[canonical_id(origin['id'], 'claims', 'c1')],
                                                 source_commit='a' * 40)
                runs = {'self': [reader], 'later': [reader, other], 'earlier': [other, reader]}
                state = {}
                for minute, run in enumerate(runs[source]):
                    sent(state, run)
                    state.update(admission_changes(state, run['id'], decisions(run), f'2026-01-01T00:0{minute}:00Z'))
                validate_state(state, ROOT, True)
                if source == 'earlier':
                    delta({}, state)
                else:
                    with self.assertRaisesRegex(Invalid, 'source claims must already exist'):
                        delta({}, state)

    def test_withdrawal_does_not_excuse_an_invalid_earlier_grade(self):
        from test_model_operations import reassessment

        cid = claim(self.base, RUN, 'c3')['id']
        run = first()
        run['id'] = 'RUN-' + '2' * 32
        run['claims'] = run['claims'][:1]
        for grade in ('low', 'medium'):
            with self.subTest(grade=grade):
                state = sent(copy.deepcopy(self.base), run)
                given = decisions(run)
                given['connection_review']['c1']['considered_claim_ids'] = [cid]
                given.update(expected_model_sha256=model_digest(state),
                             model_operations=[reassessment(state, [cid], grade)])
                state.update(admission_changes(state, run['id'], given, '2026-01-01T00:00:00Z'))
                sent(state, self.ed2)
                state.update(admission_changes(state, RUN, decisions(self.ed2), '2026-01-01T00:01:00Z'))
                validate_state(state, ROOT, True)
                if grade == 'medium':
                    delta(self.base, state)
                else:
                    with self.assertRaisesRegex(Invalid, 'low uncertainty lacks independent evidence'):
                        delta(self.base, state)

    def test_a_reassessment_precedes_a_withdrawal_in_the_same_pr(self):
        p = two_studies(0)
        base = admit({}, p)
        overlap = two_studies(50, '2' * 32)
        overlap['claims'][0]['uncertainty'] = 'high'
        lowered = admit(base.copy(), overlap)
        self.assertEqual(claim(lowered, RUN, 'c1')['uncertainty'], 'medium')
        delta(base, lowered)
        with self.assertRaisesRegex(Invalid, 'subsequent change'):
            delta({}, lowered)
        for local in ('c1', 'c2'):
            with self.subTest(local=local):
                statement = p['claims'][0]['statement'] + ' Variant.'
                revised = following(p, lambda r: r['claims'][0].update(id=local, statement=statement))
                final = admit(lowered.copy(), revised)
                held = claim(final, RUN, 'c1')
                self.assertEqual((held['state'], held['uncertainty']), ('withdrawn', 'medium'))
                delta(lowered, final)
                delta(base, final)

    def test_withdrawal_cannot_reassess_a_claim_in_the_same_admission(self):
        from test_model_operations import reassessment

        cid = claim(self.base, RUN, 'c3')['id']
        for action in ('omit', 'replace', 'reject', 'defer'):
            with self.subTest(action=action):
                proposal = copy.deepcopy(self.ed2)
                if action != 'omit':
                    prior = self.base[f'input-artefacts/{RUN}.json']['claims'][2]
                    proposal['claims'].append(dict(prior, statement='A different result.'))
                given = decisions(proposal)
                if action in ('reject', 'defer'):
                    given['claims']['c3']['action'] = action
                    del given['connection_review']['c3']
                pending = sent(dict(self.base), proposal)
                given['connection_review']['c1']['considered_claim_ids'] = [cid]
                given.update(expected_model_sha256=model_digest(pending),
                             model_operations=[reassessment(pending, [cid], 'low')])
                with self.assertRaisesRegex(Invalid, 'withdrawn claim'):
                    plan_admission(pending, RUN, given, ROOT)

    def test_withdrawal_keeps_earlier_assessments_but_allows_no_new_one(self):
        from unittest.mock import patch
        from test_model_operations import maintain, reassessment

        cid = claim(self.base, RUN, 'c3')['id']
        withdrawn = admit(dict(self.base), self.ed2)
        with patch('test_model_operations.ROOT', ROOT):
            reviewed, changes, _ = maintain(self.base, [reassessment(self.base, [cid])], seeds=[cid])
            delta(self.base, reviewed)
            delta(reviewed, admit(dict(reviewed), self.ed2))
            for grade in ('high', 'medium', 'low'):
                with self.subTest(grade=grade), self.assertRaisesRegex(Invalid, 'withdrawn claim'):
                    maintain(withdrawn, [reassessment(withdrawn, [cid], grade)], seeds=[cid])

        (path, receipt), = copy.deepcopy(changes).items()
        receipt['model_operations'][0]['read_sha256'][cid] = digest(claim(withdrawn, RUN, 'c3'))
        forged = withdrawn | {path: receipt}
        validate_state(forged, ROOT, True)
        with self.assertRaisesRegex(Invalid, 'withdrawn claim'):
            delta(withdrawn, forged)

    def test_replay_checks_the_original_decisions_including_an_automatic_merge(self):
        other = first()
        other['id'] = 'RUN-' + '2' * 32
        given = decisions(other)
        given['connection_review']['c2']['considered_claim_ids'] = ['c1']
        state = sent(copy.deepcopy(self.base), other)
        state.update(plan_admission(state, other['id'], given, ROOT))
        delta(self.base, state)
        path = CLOSURE.replace('1' * 32, '2' * 32)
        self.assertEqual(state[path]['claim_dispositions'][0]['disposition'], 'merged')
        self.assertEqual(state[path]['model_decisions_sha256'], digest(given))
        state[path]['model_decisions_sha256'] = '0' * 64
        with self.assertRaisesRegex(Invalid, 'do not match their digest'):
            delta(self.base, state)

    def test_edition_replay_requires_a_real_completion_time_and_the_base_digest(self):
        state = copy.deepcopy(self.base)
        state[CLOSURE]['completed_at'] += 'x'
        with self.assertRaisesRegex(Invalid, 'invalid completion time'):
            delta({}, state)
        p = first()
        choices = dict(decisions(p), expected_model_sha256='0' * 64)
        with self.assertRaisesRegex(Invalid, 'Stale model snapshot'):
            plan_admission(state_for(p), RUN, choices, ROOT)

    def test_replay_refuses_changes_to_sources_evidence_and_generated_follow_up(self):
        admitted = admit(copy.deepcopy(self.base), self.ed2)
        for group, field in (('sources', 'title'), ('evidence', 'summary')):
            changed = copy.deepcopy(self.base)
            changed[next(path for path in changed if path.startswith(group + '/'))][field] += ' altered'
            with self.subTest(group), self.assertRaisesRegex(Invalid, f'differs from admission at /{field}'):
                delta({}, changed)
        admitted[CLOSURE]['follow_up_gaps'].clear()
        with self.assertRaisesRegex(Invalid, 'differs from admission at /follow_up_gaps'):
            delta(self.base, admitted)

    def test_a_delta_cannot_discard_the_match_between_two_runs(self):
        base = admit({}, enveloped())
        joined = admit(copy.deepcopy(base), enveloped(token='2' * 32))
        delta(base, joined)
        [study] = records(joined, 'studies')
        study['matches'].clear()
        with self.assertRaisesRegex(Invalid, 'differs from admission at /matches'):
            delta(base, joined)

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
        own = support_ids(first(), {})['evidence']['e1']

        def released(t, target, change):
            change(next(r for r in t[CLOSURE]['releases'] if r['claim_id'] == target))
            t[edition_path('edition_closure', t[CLOSURE]['id'], 2)] = t[CLOSURE]

        for change, message in (
                (lambda t: released(t, gone, lambda r: r.update(dependents=[])), 'differs from admission at /releases/[0-9]+/dependents'),
                (lambda t: t[f'claims/{kept}.yaml']['evidence_ids'].append(own), 'differs from admission at /evidence_ids')):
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
                (lambda t: t[f'claims/{updated}.yaml']['history'][-1].update(evidence_ids=[support_ids(self.ed2, {})['evidence']['e4']]),
                 'differs from admission at /history'),
                (lambda t: t[f'claims/{updated}.yaml'].update(history=t[f'claims/{updated}.yaml']['history'] * 2),
                 'differs from admission at /history'),
                (active, 'differs from admission at /counts/released_claims'),
                (lambda t: t[f'claims/{gone}.yaml'].update(evidence_ids=list(t[f'claims/{other}.yaml']['evidence_ids'])),
                 'differs from admission at /evidence_ids')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed)
                with self.assertRaisesRegex(Invalid, message):
                    delta(base, changed)

    def test_an_admitted_or_released_claim_holds_the_envelope_and_valid_time_admission_derives(self):
        message = 'differs from admission at /{}'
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

    def test_only_answers_that_lost_cited_evidence_leave_the_active_claim(self):
        p = first()
        p['claims'][0]['evidence_ids'].append('e4')
        p['questions'] = [dict(id=f'q{i}', question=f'Was value {i} reported?', claim_ids=['c1']) for i in (1, 2)]
        base = admit({}, p)
        c = claim(base, RUN, 'c1')
        c['answers'] = []
        for q, evidence in zip(records(base, 'questions'), c['evidence_ids']):
            q['space'] = {'kind': 'categorical', 'values': ['yes', 'no']}
            c['answers'].append(dict(question_id=q['id'], evidence_ids=[evidence], values=['yes']))
        previous = copy.deepcopy(c['answers'])
        changed = support_ids(p, {})['evidence']['e1']
        kept = [a for a in previous if changed not in a['evidence_ids']]
        next_run = following(p, lambda r: r['evidence'][0].update(summary='Corrected summary.'))
        after = admit(base.copy(), next_run)
        delta(base, after)
        updated = claim(after, RUN, 'c1')
        self.assertEqual(updated['answers'], kept)
        self.assertEqual(updated['history'][-1]['answers'], previous)
        self.assertEqual(c['answers'], previous)
        self.assertEqual(after[CLOSURE]['answer_rechecks'], [c['id']])
        self.assertIn(c['id'], awaiting_recheck(after))
        third = admit(after.copy(), following(next_run, lambda r: None))
        delta(after, third)
        self.assertNotIn('answer_rechecks', third[CLOSURE])
        self.assertIn(c['id'], awaiting_recheck(third))
        forged = copy.deepcopy(after)
        forged[CLOSURE].pop('answer_rechecks')
        with self.assertRaisesRegex(Invalid, 'answer_rechecks'):
            delta(base, forged)

    def test_a_shared_claim_does_not_reassign_an_answer_to_the_other_runs_evidence(self):
        p = first()
        other = first()
        other['id'] = 'RUN-' + '2' * 32
        other['questions'] = [dict(id='q1', question='Was a value reported?', claim_ids=['c1'])]
        base = admit(admit({}, p), other)
        question, = records(base, 'questions')
        question['space'] = {'kind': 'categorical', 'values': ['yes', 'no']}
        c = claim(base, RUN, 'c1')
        c['answers'] = [dict(question_id=question['id'], evidence_ids=[support_ids(p, {})['evidence']['e1']],
                             values=['yes'])]
        after = admit(base.copy(), following(p, lambda r: r['claims'].pop(0)))
        delta(base, after)
        held = claim(after, RUN, 'c1')
        self.assertNotIn('answers', held)
        self.assertEqual(held['history'][-1]['answers'], c['answers'])
        self.assertEqual(after[CLOSURE]['answer_rechecks'], [c['id']])

    def test_resolved_claim_lists_keep_one_reference_per_destination(self):
        p = first()
        p['questions'] = [dict(id='q1', question='What happened?', claim_ids=['c1', 'c2'])]
        p['evidence'][2]['premise_claim_ids'] = ['c1', 'c2']
        base = admit({}, p)
        q = following(p, lambda r: r['claims'][1].update(statement=r['claims'][0]['statement']))
        chosen = decisions(q)
        chosen['connection_review']['c3']['considered_claim_ids'] = ['c1', 'c2']
        state = sent(base.copy(), q)
        state.update(plan_admission(state, RUN, chosen, ROOT))
        delta(base, state)
        cid = claim(base, RUN, 'c1')['id']
        self.assertEqual(records(state, 'questions')[0]['claim_ids'], [cid])
        evidence = claim(state, RUN, 'c3')['evidence_ids']
        self.assertEqual(state[f'evidence/{evidence[0]}.yaml']['premise_claim_ids'], [cid])
        closure = state[CLOSURE]
        self.assertEqual(closure['connection_review'][2]['considered_claim_ids'], [cid])
        self.assertEqual(closure['admission_decisions']['connection_review']['c3']['considered_claim_ids'], ['c1', 'c2'])
        restored = admit(state.copy(), following(q, lambda r: r.update(claims=p['claims'])))
        delta(state, restored)
        self.assertEqual(len(records(restored, 'questions')[0]['claim_ids']), 2)

    def test_maintenance_preserves_question_meaning_even_during_omission(self):
        p = first()
        p['questions'] = [dict(id='q1', question='Was X positive?', claim_ids=['c1'])]
        base = admit({}, p)
        question, = records(base, 'questions')
        question['space'] = dict(kind='categorical', values=['yes', 'no'])
        c = claim(base, RUN, 'c1')
        c['answers'] = [dict(question_id=question['id'], values=['yes'], evidence_ids=c['evidence_ids'])]
        path = f"questions/{question['id']}.yaml"
        omitted = admit(base.copy(), following(p, lambda r: r.update(questions=[])))
        for prior in (base, omitted):
            changed = self.maintenance_edit(prior, path, question='Was X negative?')
            with self.assertRaisesRegex(Invalid, 'wording'):
                validate_state(changed, ROOT, True)
            with self.assertRaisesRegex(Invalid, 'wording'):
                delta(prior, changed)
            changed = self.maintenance_edit(prior, path, space=dict(kind='categorical', values=['yes', 'maybe']))
            with self.assertRaisesRegex(Invalid, 'answer space'):
                delta(prior, changed)

    def maintenance_edit(self, base, path, token='a', **changes):
        state = copy.deepcopy(base)
        state[path].update(changes)
        cid = claim(state, RUN, 'c1')['id']
        mid = 'M-' + token * 32
        state[f'maintenance/{mid}.yaml'] = dict(id=mid, schema_version='1.0', status='completed',
            created_at='2026-06-01T00:00:00Z', base_commit='a' * 40, claim_ids=[cid], reviewed_claim_ids=[cid],
            touched_files=[path], findings=['Reviewed.'], deferred=[], no_change_reason=None)
        return state

    def test_resending_a_connector_keeps_a_direct_maintenance_edit(self):
        p = first()
        p['connectors'] = [{'id': 'r1', 'from': 'c1', 'to': 'c2', 'type': 'coupling', 'spec': 'structural:weak:balanced',
                            'uncertainty': 'high', 'reason': 'Supplied relation.', 'evidence_ids': ['e1']}]
        base = admit({}, p)
        path = 'graph/' + canonical_id(RUN, 'graph', 'r1') + '.yaml'
        state = self.maintenance_edit(base, path, reason='Reviewed relation.')
        validate_state(state, ROOT, True)
        delta(base, state)
        for connectors in (p['connectors'], [], p['connectors']):
            p = following(p, lambda r: r.update(connectors=connectors))
            after = admit(state.copy(), p)
            delta(state, after)
            self.assertEqual(after[path]['reason'], 'Reviewed relation.')
            self.assertEqual(after[path]['state'], 'active' if connectors else 'retired')
            state = after

    def test_only_an_unreviewed_omission_can_reopen_a_relationship(self):
        p = first()
        p['connectors'] = [{'id': 'r1', 'from': 'c1', 'to': 'c2', 'type': 'coupling', 'spec': 'structural:weak:balanced',
                            'uncertainty': 'high', 'reason': 'Supplied relation.', 'evidence_ids': ['e1']}]
        path = 'graph/' + canonical_id(RUN, 'graph', 'r1') + '.yaml'
        for action in ('omit', 'keep', 'retire', 'later', 'maintenance'):
            with self.subTest(action=action):
                last, prior = admit({}, p), p
                for number in (2, 3):
                    q = following(prior, lambda r: r.update(connectors=[]))
                    state = sent(last.copy(), q)
                    given = decisions(q)
                    if number == 2 and action in ('keep', 'retire') or number == 3 and action == 'later':
                        old = last[path]
                        record = old if action == 'keep' else dict(old, state='retired', reason='Reviewed retirement.')
                        op = dict(id='link1', kind='linkage', subject_ids=[old['from'], old['to']], basis_ids=[RUN],
                                  reason='Reviewed.', record=record, previous_sha256=digest(old))
                        given.update(model_operations=[op], expected_model_sha256=model_digest(state))
                    state.update(plan_admission(state, RUN, given, ROOT))
                    delta(last, state)
                    last, prior = state, q
                    if action == 'maintenance' and number == 2:
                        last = self.maintenance_edit(state, path, reason='Reviewed retirement.')
                        validate_state(last, ROOT, True)
                        delta(state, last)
                restored = admit(last.copy(), following(prior, lambda r: r.update(connectors=p['connectors'])))
                delta(last, restored)
                expected = 'active' if action in ('omit', 'keep') else 'retired'
                self.assertEqual(restored[path]['state'], expected)

    def test_resending_a_connector_cannot_reverse_a_reviewers_retirement(self):
        p = first()
        connector = {'id': 'r1', 'from': 'c1', 'to': 'c2', 'type': 'coupling', 'spec': 'structural:weak:balanced',
                     'uncertainty': 'high', 'reason': 'Supplied relation.', 'evidence_ids': ['e1']}
        p['connectors'] = [connector]
        base = state_for(p)
        ends = [canonical_id(RUN, 'claims', cid) for cid in ('c1', 'c2')]
        retired = {**connector, 'id': canonical_id(RUN, 'graph', 'r1'), 'from': ends[0], 'to': ends[1],
                   'evidence_ids': [support_ids(p, {})['evidence']['e1']], 'state': 'retired',
                   'reason': 'Review withdrew the relationship.'}
        op = dict(id='link1', kind='linkage', subject_ids=ends, basis_ids=[RUN], reason=retired['reason'],
                  record=retired, previous_sha256=None)
        choices = dict(decisions(p), expected_model_sha256=model_digest(base), model_operations=[op])
        base.update(plan_admission(base, RUN, choices, ROOT))
        delta({}, base)
        for connectors in ([connector], [], [connector]):
            p = following(p, lambda q: q.update(connectors=connectors))
            after = admit(base.copy(), p)
            delta(base, after)
            self.assertEqual(records(after, 'graph'), [retired])
            base = after

    def test_a_corrected_research_result_can_be_admitted_after_submission(self):
        p = dict(contribution(), schema_version='1.4', edition={'number': 1, 'replaces_sha256': None})
        base = admit({}, p)
        q = following(p, lambda r: r['result'].update(summary='Revised result.'))
        pending = sent(base.copy(), q)
        after = admit(pending.copy(), q)
        delta(base, pending)
        delta(pending, after)
        delta(base, after)
        self.assertEqual(records(after, 'briefs/ready')[0]['result'], q['result'])

    def test_a_question_id_keeps_its_meaning_across_editions(self):
        p = first()
        p['questions'] = [dict(id='q1', question='Was a value reported?', claim_ids=['c1'])]
        for status in ('open', 'resolved', 'retired'):
            for stage in ('unanswered', 'answered', 'archived', 'omitted'):
                with self.subTest(status=status, stage=stage):
                    state = admit({}, p)
                    question, = records(state, 'questions')
                    question.update(state=status, space=dict(kind='categorical', values=['yes', 'no']), focus=True)
                    c = claim(state, RUN, 'c1')
                    if stage != 'unanswered':
                        c['answers'] = [dict(question_id=question['id'], values=['yes'], evidence_ids=c['evidence_ids'])]
                    prior = p
                    if stage == 'archived':
                        prior = following(p, lambda r: r['evidence'][0].update(summary='Corrected evidence.'))
                    if stage == 'omitted':
                        prior = following(p, lambda r: r['questions'].clear())
                    if prior is not p:
                        admit(state, prior)
                    changed = dict(p['questions'][0], question='How was it measured?')
                    next_input = following(prior, lambda r: r.update(questions=[changed]))
                    with self.assertRaisesRegex(Invalid, 'new question ID'):
                        admit(state.copy(), next_input)
                    changed['id'] = 'q2'
                    result = admit(state.copy(), next_input)
                    delta(state, result)
                    old = result[f"questions/{question['id']}.yaml"]
                    self.assertEqual(old, dict(question, state='retired'))
                    self.assertEqual(result[f"questions/{canonical_id(RUN, 'questions', 'q2')}.yaml"]['state'], 'open')

    def test_withdrawn_sharing_is_checked_against_its_own_edition(self):
        def reports(*names):
            keys = ['doi:10.1000/' + name for name in names]
            return dict(id=keys[0], identifiers=dict(registrations=[], reports=[
                dict(main=i == 0, doi=key) for i, key in enumerate(keys)]))

        for aliases, message in [('ab', 'share with itself'), ('bc', 'duplicate shared outcome')]:
            with self.subTest(aliases=aliases):
                p = first()
                link = two_studies(10)['studies'][0]['sharing'][0]
                p['studies'] = [dict(reports('a'), sharing=[dict(link, study_id=reports(i)['id']) for i in 'bc'])]
                state = admit({}, p)
                other = dict(first(), id='RUN-' + '2' * 32, studies=[reports(*aliases)])
                with self.assertRaisesRegex(Invalid, message):
                    admit(state.copy(), other)
                omitted = following(p, lambda q: q.pop('studies'))
                admit(state, omitted)
                after = admit(state.copy(), other)
                delta(state, after)
                with self.assertRaisesRegex(Invalid, message):
                    admit(after.copy(), following(omitted, lambda q: q.update(studies=p['studies'])))

    def test_a_later_question_review_supersedes_the_omission(self):
        p = first()
        p['questions'] = [dict(id='q1', question='Was a value reported?', claim_ids=['c1'])]
        path = 'questions/' + canonical_id(RUN, 'questions', 'q1') + '.yaml'
        omitted = following(p, lambda r: r.update(questions=[]))
        absent = admit(admit({}, p), omitted)
        for status in ('open', 'resolved'):
            reviewed = self.maintenance_edit(absent, path, state=status)
            delta(absent, reviewed)
            retired = self.maintenance_edit(reviewed, path, token='b', state='retired')
            delta(reviewed, retired)
            for base in (reviewed, retired):
                with self.subTest(status=status, final=base[path]['state']):
                    returned = admit(base.copy(), following(omitted, lambda r: r.update(questions=p['questions'])))
                    delta(base, returned)
                    self.assertEqual(returned[path]['state'], base[path]['state'])

    def test_a_returning_question_recovers_its_state_before_omission(self):
        p = first()
        p['questions'] = [dict(id='q1', question='Was a value reported?', claim_ids=['c1'])]
        for status in ('open', 'resolved', 'retired'):
            with self.subTest(status=status):
                state = admit({}, p)
                question, = records(state, 'questions')
                question.update(state=status, space={'kind': 'categorical', 'values': ['yes', 'no']}, focus=True)
                omitted = following(p, lambda q: q['questions'].clear())
                admit(state, omitted)
                self.assertEqual(records(state, 'questions')[0]['state'], 'retired')
                absent = following(omitted, lambda q: None)
                admit(state, absent)
                restored = admit(state.copy(), following(absent, lambda q: q.update(questions=p['questions'])))
                delta(state, restored)
                self.assertEqual(records(restored, 'questions'), [question])

    def test_resending_a_question_keeps_its_reviewed_space_focus_resolution_and_answers(self):
        p = first()
        p['questions'] = [dict(id='q1', question='Was a value reported?', claim_ids=['c1'])]
        base = admit({}, p)
        state = copy.deepcopy(base)
        question, = records(state, 'questions')
        question.update(space={'kind': 'categorical', 'values': ['yes', 'no']}, focus=True, state='resolved')
        c = claim(state, RUN, 'c1')
        c['answers'] = [dict(question_id=question['id'], evidence_ids=c['evidence_ids'], values=['yes'])]
        mid = 'M-' + 'a' * 32
        state[f'maintenance/{mid}.yaml'] = dict(id=mid, schema_version='1.0', status='completed',
            created_at='2026-06-01T00:00:00Z', base_commit='a' * 40, claim_ids=[c['id']], reviewed_claim_ids=[c['id']],
            touched_files=[f"claims/{c['id']}.yaml", f"questions/{question['id']}.yaml"],
            findings=['Recorded the answer.'], deferred=[], no_change_reason=None)
        validate_state(state, ROOT, True)
        delta(base, state)
        after = admit(state.copy(), following(p, lambda q: None))
        delta(state, after)
        self.assertEqual(records(after, 'questions'), [question])
        self.assertEqual(claim(after, RUN, 'c1')['answers'], c['answers'])
        altered = copy.deepcopy(state)
        del claim(altered, RUN, 'c1')['edition']
        with self.assertRaisesRegex(Invalid, 'only admission'):
            delta(base, altered)

    def test_an_extra_closure_cannot_be_archived_under_another_runs_id(self):
        extra = {**self.base[CLOSURE], 'id': 'BC-' + 'a' * 32, 'follow_up_gaps': ['Spurious follow-up.']}
        state = {**self.base, edition_path('edition_closure', extra['id'], 1): extra}
        with self.assertRaisesRegex(Invalid, 'archived closure names another run or route'):
            validate_state(state, ROOT, True)
        with self.assertRaisesRegex(Invalid, 'only admission can archive a closure'):
            delta(self.base, state)

    def test_earlier_editions_and_their_closures_never_change(self):
        admitted = admit(sent(copy.deepcopy(self.base), self.ed2), self.ed2)
        for path in (edition_path('edition', RUN, 1), edition_path('edition_closure', 'BC-' + '1' * 32, 1)):
            with self.subTest(path=path):
                changed = copy.deepcopy(admitted)
                changed[path] = {**changed[path], 'completed_at' if 'closed' in path else 'title': '2027-01-01T00:00:00Z'}
                with self.assertRaisesRegex(Invalid, 'immutable'):
                    delta(admitted, changed)

    def test_an_archived_edition_and_closure_are_immutable_even_if_parsed_content_matches(self):
        for path in (edition_path('edition', RUN, 1), edition_path('edition_closure', self.base[CLOSURE]['id'], 1)):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
                write_state(Path(a), self.base)
                write_state(Path(b), self.base)
                with (Path(b) / path).open('ab') as stream:
                    stream.write(b'\n')
                with self.assertRaisesRegex(Invalid, 'immutable'):
                    validate_delta(Path(b), Path(a), self.base)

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
