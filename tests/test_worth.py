from __future__ import annotations

import copy
import hashlib
import json
import unittest
from unittest import mock
from fractions import Fraction

import jsonschema
from test_claim_envelope import study
from test_envelope_admission import admit, enveloped, records
from test_model import ROOT, admitted, state_for
from test_model_operations import QueryFixture

from scripts import build_knowledge, query_knowledge
from scripts.gap_finder import awaiting_reassessment
from scripts.model import Invalid, digest, validate_state
from scripts.model_operations import current_assessments, operation_records
from scripts.studies import LOW_FLOOR, canonical_record, planned_studies, worth
from scripts.worth import worth_report

RESEARCH_STATE = json.loads((ROOT / 'docs/schemas/research-state.schema.json').read_text())
OUTCOME = {'name': 'HbA1c', 'time_point': '12 weeks'}


def entry(shared, size, other_size, population='intention_to_treat', **outcome):
    return {'outcome': {**OUTCOME, **outcome}, 'shared': shared, 'size': size, 'other_size': other_size,
            'analysis_population': population}


def record(other, *entries):
    return {'sharing': [{'study_id': other, 'shares': 'participants', 'outcomes': list(entries)}]} if entries else {}


def worth_of(records, outcome=OUTCOME):
    return worth(list(records), outcome, {k: [v] for k, v in records.items()}, {k: k for k in records})


def rounded(found):
    return round(float(found.approximate()), 2)


class WorthTests(unittest.TestCase):
    def test_the_ontology_table(self):
        cases = [
            ({'a': {}}, 1),
            ({'a': {}, 'b': {}}, 2),
            ({'a': record('b', entry(10, 100, 100)), 'b': {}}, 1.82),
            ({'a': record('b', entry(12, 100, 100)), 'b': {}}, 1.79),
            ({'a': record('b', entry(40, 400, 100)), 'b': {}}, 1.67),
            ({'a': record('b', entry({'state': 'unknown'}, 100, 100)), 'b': {}}, 1),
            ({'a': record('b', entry(10, 100, 100)), 'b': {}, 'c': {}}, 2.81),
        ]
        for given, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(rounded(worth_of(given)), expected)

    def test_a_ninth_shared_is_worth_exactly_1_8(self):
        found = worth_of({'a': record('b', entry(1, 9, 9)), 'b': {}})
        self.assertEqual(found.approximate(), Fraction(9, 5))
        self.assertTrue(found.at_least(LOW_FLOOR))
        self.assertFalse(worth_of({'a': record('b', entry(101, 900, 900)), 'b': {}}).at_least(LOW_FLOOR))

    def test_irrational_correlations_are_decided_exactly(self):
        self.assertTrue(worth_of({'a': record('b', entry(15, 200, 100)), 'b': {}}).at_least(LOW_FLOOR))
        sixteen = worth_of({'a': record('b', entry(16, 200, 100)), 'b': {}})
        self.assertFalse(sixteen.at_least(LOW_FLOOR))
        self.assertTrue(sixteen.at_least(Fraction(179672, 100000)))
        self.assertFalse(sixteen.at_least(Fraction(179673, 100000)))

    def test_counts_unknown_by_size_missing_entry_or_unstated_outcome_count_as_one(self):
        for given, outcome in (
            ({'a': record('b', entry(10, {'state': 'unreported'}, 100)), 'b': {}}, OUTCOME),
            ({'a': record('b', entry(10, 100, 100, time_point='24 weeks')), 'b': {}}, OUTCOME),
            ({'a': record('b', entry(10, 100, 100)), 'b': {}}, {'name': 'HbA1c', 'time_point': {'state': 'unknown'}}),
            ({'a': record('b', entry(10, 100, 100)), 'b': {}}, None),
        ):
            with self.subTest(outcome=outcome, given=given):
                self.assertEqual(worth_of(given, outcome).approximate(), 1)

    def test_a_typed_time_point_matches_by_value_unit_and_start(self):
        def week(decimal, unit='week', start='randomization'):
            return {'value': {'decimal': decimal}, 'unit': unit, 'from': start}

        spanned = {'value': {'decimal': '6.0', 'span': {'start': 0, 'end': 3, 'text': '6.0'}}, 'unit': 'week', 'from': 'randomization'}
        given = {'a': record('b', entry(10, 100, 100, time_point=week('6'))), 'b': {}}
        self.assertEqual(rounded(worth_of(given, {'name': 'HbA1c', 'time_point': spanned})), 1.82)
        for same in ('6 weeks', week('6', start={'state': 'unreported'})):
            with self.subTest(same=same):
                self.assertEqual(rounded(worth_of(given, {'name': 'HbA1c', 'time_point': same})), 1.82)
        for other in (week('8'), week('6', 'month'), week('6', start='end_of_treatment'), '12 weeks', 'week 6',
                      {'value': {'state': 'unknown'}, 'unit': 'week', 'from': 'randomization'}):
            with self.subTest(other=other):
                self.assertEqual(worth_of(given, {'name': 'HbA1c', 'time_point': other}).approximate(), 1)
        unknown = {'value': {'decimal': '6'}, 'unit': 'week', 'from': {'state': 'unreported'}}
        partly = {'a': record('b', entry(10, 100, 100, time_point=unknown)), 'b': {}}
        self.assertEqual(rounded(worth_of(partly, {'name': 'HbA1c', 'time_point': unknown})), 1.82)

    def test_a_pair_judges_its_shared_counts_within_one_analysis_population(self):
        both = worth_of({'a': record('b', entry(40, 446, 446), entry(30, 416, 416, 'per_protocol')), 'b': {}})
        [pair] = both.pairs
        self.assertEqual((pair['shared'], pair['analysis_population'], pair['flagged']), (40, 'intention_to_treat', False))
        protocol = worth_of({'a': record('b', entry(30, 416, 416, 'per_protocol')),
                             'b': record('a', entry(30, 416, 416, 'per_protocol'), entry(5, 20, 20, {'other': 'safety set'}))})
        [pair] = protocol.pairs
        self.assertEqual((pair['shared'], pair['analysis_population'], pair['flagged']), (30, 'per_protocol', False))
        unsettled = worth_of({'a': record('b', entry(30, 416, 416, 'per_protocol')),
                              'b': record('a', entry(5, 20, 20, {'other': 'safety set'}))})
        [pair] = unsettled.pairs
        self.assertEqual((pair['shared'], pair['analysis_population'], pair['flagged']), (5, None, True))
        disagreeing = worth_of({'a': record('b', entry(40, 446, 446)), 'b': record('a', entry(50, 446, 446))})
        [pair] = disagreeing.pairs
        self.assertEqual((pair['shared'], pair['flagged']), (50, True))

    def test_zero_overlap_has_exact_worth_even_when_the_sizes_have_an_irrational_geometric_mean(self):
        found = worth_of({'a': record('b', entry(0, 100, 200)), 'b': {}})
        report = worth_report(found, {})
        self.assertEqual(report['exact'], '2')
        self.assertEqual(report['pairs'][0]['correlation']['exact'], '0')

    def test_a_size_of_zero_shares_nothing(self):
        unknown = {'state': 'unknown'}
        for shared in (0, unknown):
            for size, other in ((0, 100), (0, unknown), (100, 0), (unknown, 0)):
                with self.subTest(shared=shared, size=size, other=other):
                    found = worth_of({'a': record('b', entry(shared, size, other)), 'b': {}})
                    self.assertTrue(found.at_least(LOW_FLOOR))
                    report = worth_report(found, {})
                    self.assertEqual(report['exact'], '2')
                    self.assertFalse(report['pairs'][0]['unknown'])
        self.assertEqual(worth_of({'a': record('b', entry(0, 100, unknown)), 'b': {}}).approximate(), 1)

    def test_measurement_is_matched_where_an_entry_gives_one(self):
        given = {'a': record('b', entry(10, 100, 100, measurement='laboratory assay')), 'b': {}}
        self.assertEqual(rounded(worth_of(given, {**OUTCOME, 'measurement': 'laboratory assay'})), 1.82)
        self.assertEqual(worth_of(given, {**OUTCOME, 'measurement': 'home meter'}).approximate(), 1)

    def test_links_on_either_record_agree_or_take_the_highest_and_are_flagged(self):
        agreeing = worth_of({'a': record('b', entry(10, 400, 100)), 'b': record('a', entry(10, 100, 400))})
        self.assertEqual((rounded(agreeing), agreeing.flagged), (1.9, ()))
        disagreeing = worth_of({'a': record('b', entry(10, 100, 100)), 'b': record('a', entry(30, 100, 100))})
        self.assertEqual((rounded(disagreeing), disagreeing.flagged), (1.54, (('a', 'b'),)))

    def test_every_run_s_record_of_a_study_is_read(self):
        found = worth(['a', 'b'], OUTCOME, {'a': [{}, record('b-alias', entry(40, 100, 100))], 'b': [{}]},
                      {'a': 'a', 'b': 'b', 'b-alias': 'b'})
        self.assertEqual(rounded(found), 1.43)


def two_studies(shared, token='1' * 32):
    p = enveloped(token)
    second = {'id': 'nct:NCT07654321', 'identifiers': {'registrations': ['nct:NCT07654321'], 'reports': []}}
    first = copy.deepcopy(study())
    first['sharing'] = [{'study_id': 'nct:NCT07654321', 'shares': 'participants', 'outcomes': [
        {'outcome': {'name': 'HbA1c', 'time_point': '12 weeks', 'measurement': 'laboratory assay'},
         'shared': shared, 'size': 100, 'other_size': 100,
         'analysis_population': 'intention_to_treat'}]}]
    p['studies'] = [first, second]
    claim = p['claims'][0]
    claim['uncertainty'] = 'low'
    claim['envelope']['design']['study_ids'] = ['nct:NCT01234567', 'nct:NCT07654321']
    return p


def typed_time_point(start):
    return {'value': {'decimal': '12'}, 'unit': 'week', 'from': start}


def held(p):
    state = admitted(p)
    [claim] = records(state, 'claims')
    closure = state['briefs/closed/' + p['id'].replace('RUN-', 'BC-') + '.yaml']
    [item] = closure.get('worth_reassessments', [None])
    return state, claim, item


def fixture_records(state):
    groups = ('claims', 'evidence', 'sources', 'graph', 'questions', 'studies')
    return {group: {r['id']: r for k, r in state.items() if k.startswith(group + '/')} for group in groups}


def combined_records():
    first = two_studies(30)
    first['claims'][0]['uncertainty'] = 'high'
    base = admitted(first)
    later = two_studies(10, '2' * 32)
    later['claims'][0]['statement'] += ' Synthetic variant.'
    later['questions'] = [{'id': 'q1', 'question': 'Synthetic question?', 'claim_ids': ['c1']}]
    return first, later, base, admit(copy.deepcopy(base), later)


class WithdrawnStudyTests(unittest.TestCase):
    def test_a_study_with_no_counted_record_counts_for_nothing(self):
        from scripts.studies import worth_report
        a, b = 'T-' + 'a' * 32, 'T-' + 'b' * 32
        record = {'id': a, 'sharing': []}
        found = worth([a, b], {}, {a: [record], b: []}, {a: a, b: b})
        self.assertEqual((found.studies, found.study_ids), (1, (a,)))
        self.assertEqual([s['id'] for s in worth_report(found, {a: 'nct:1', b: 'nct:2'})['studies']], [a])
        none = worth([a, b], {}, {a: [], b: []}, {a: a, b: b})
        self.assertEqual((none.studies, none.at_least(LOW_FLOOR), none.approximate()), (0, False, Fraction(0)))
        self.assertEqual(worth_report(none, {})['exact'], '0')

    def test_a_low_claim_whose_studies_its_run_withdraws_is_held_at_medium(self):
        from test_editions import delta, following
        from test_model import contribution
        x = two_studies(10, token='5' * 32)
        x['edition'] = {'number': 1, 'replaces_sha256': None}
        s = admit({}, x)
        y = contribution(token='6' * 32)
        y['claims'][0].update(statement=x['claims'][0]['statement'], uncertainty='low', **{'class': x['claims'][0]['class']})
        y['evidence'][0].update(kind='external', independent=True)
        y['sources'][0].update(kind='publication', access='inspected', uri='https://example.org/a')
        admit(s, y)
        [shared] = [c for path, c in s.items() if path.startswith('claims/')]
        self.assertEqual(shared['uncertainty'], 'low')

        def dropped(q):
            q['studies'].pop()
            if not remaining:
                del q['studies']
            other = {k: v for k, v in q['claims'][0].items() if k != 'envelope'}
            q['claims'] = [{**other, 'id': 'c2', 'statement': 'A different synthetic statement.', 'uncertainty': 'high'}]

        for remaining in (0, 1):
            with self.subTest(remaining=remaining):
                next_input = following(x, dropped)
                after = admit(copy.deepcopy(s), next_input)
                delta(s, after)
                held = after[f"claims/{shared['id']}.yaml"]
                self.assertEqual((held['state'], held['uncertainty']), ('active', 'medium'))
                receipt = 'briefs/closed/BC-' + '5' * 32 + '.yaml'
                [item] = after[receipt]['worth_reassessments']
                self.assertEqual(item['claim_id'], shared['id'])
                self.assertFalse(item['worth']['at_least_1_8'])
                self.assertEqual(len(item['worth']['studies']), remaining)
                self.assertEqual(item['sharing'], [])
                restored = following(next_input, lambda p: p.update(studies=x['studies']))
                delta(after, admit(copy.deepcopy(after), restored))


class UnstatedOutcomeTests(unittest.TestCase):
    def test_an_unstated_time_point_never_matches_a_text_label(self):
        for label in ('unknown', 'unreported', 'not_applicable'):
            state = {'state': label}
            for given, requested in ((state, label), (label, state)):
                with self.subTest(given=given, requested=requested):
                    p = two_studies(10)
                    p['studies'][0]['sharing'][0]['outcomes'][0]['outcome']['time_point'] = given
                    p['claims'][0]['envelope']['outcome']['time_point'] = requested
                    _, claim, item = held(p)
                    self.assertEqual((claim['uncertainty'], item['worth']['decimal']), ('medium', '1.0000'))

    def test_notes_do_not_distinguish_shared_counts(self):
        for field in ('measurement', 'time_point', 'unit', 'from', 'value', 'shares', 'analysis_population'):
            with self.subTest(field=field):
                p = two_studies(10)
                links = p['studies'][0]['sharing']
                links.append(copy.deepcopy(links[0]))
                for i, link in enumerate(links):
                    item = link['outcomes'][0]
                    item['shared'] += 20 * i
                    state = {'state': 'unknown', 'note': f'Note {i}'}
                    if field == 'shares':
                        link[field] = state
                    elif field == 'analysis_population':
                        item[field] = state
                    elif field in ('measurement', 'time_point'):
                        item['outcome'][field] = state
                    else:
                        item['outcome']['time_point'] = {
                            'value': {'decimal': '1'}, 'unit': 'week', 'from': 'randomization', field: state}
                with self.assertRaisesRegex(Invalid, 'duplicate shared outcome'):
                    validate_state(state_for(p), ROOT)

    def test_unlinked_studies_count_as_overlapping_when_the_outcome_is_unstated(self):
        a, b = 'nct:NCT01234567', 'nct:NCT07654321'
        records = {a: [{'id': a, 'sharing': []}], b: [{'id': b, 'sharing': []}]}
        resolve = {a: a, b: b}
        for outcome in ({}, {'name': 'HbA1c'}, {'name': 'HbA1c', 'time_point': {'state': 'unreported'}}):
            with self.subTest(outcome=outcome):
                found = worth([a, b], outcome, records, resolve)
                self.assertEqual(found.approximate(), 1)
                self.assertTrue(found.pairs[0]['unknown'])
        stated = {'name': 'HbA1c', 'time_point': '12 weeks', 'measurement': 'laboratory assay'}
        self.assertEqual(worth([a, b], stated, records, resolve).approximate(), 2)


class LowUncertaintyTests(unittest.TestCase):
    def test_whole_numbers_with_a_decimal_point_keep_their_counts_and_positions(self):
        p = two_studies(10.0)
        p['edition'] = {'number': 1.0, 'replaces_sha256': None}
        span = p['claims'][0]['envelope']['assertion']['value']['number']['span']
        span.update(start=float(span['start']), end=float(span['end']))
        state = admit({}, p)
        validate_state(state, ROOT, True)
        [claim] = records(state, 'claims')
        self.assertEqual(claim['uncertainty'], 'low')
        study = next(s for s in records(state, 'studies') if 'sharing' in s['records'][0]['study'])
        study['records'][0]['study']['sharing'][0]['outcomes'][0]['shared'] = 10
        with self.assertRaisesRegex(Invalid, 'did not send'):
            validate_state(state, ROOT, True)
        p = two_studies(101.0)
        with self.assertRaisesRegex(Invalid, 'exceeds'):
            admit({}, p)

    def test_two_studies_sharing_a_tenth_or_less_can_be_low_without_independent_evidence(self):
        p = two_studies(10)
        self.assertFalse(p['evidence'][0]['independent'])
        self.assertEqual(validate_state(admitted(p), ROOT, True)['claims'], 1)

    def test_the_claims_own_time_point_matches_shared_counts_at_the_same_value_and_unit(self):
        for start in (None, 'randomization', {'state': 'unreported', 'note': 'Not stated.'}):
            p = two_studies(10)
            p['schema_version'] = '1.5'
            if start is not None:
                p['claims'][0]['envelope']['outcome']['time_point'] = typed_time_point(start)
            with self.subTest(start=start):
                state = admitted(p)
                validate_state(state, ROOT, True)
                [claim] = records(state, 'claims')
                self.assertEqual(claim['uncertainty'], 'low')
                self.assertNotIn('admission_uncertainty', claim)
                self.assertEqual(awaiting_reassessment(state), {})

    def test_the_claims_less_specific_named_start_matches_shared_counts_at_a_named_start_ending_with_it(self):
        for start, grade in (('discharge', 'low'), ('hospital discharge', 'medium')):
            p = two_studies(10)
            p['schema_version'] = '1.5'
            entry = p['studies'][0]['sharing'][0]['outcomes'][0]
            entry['outcome']['time_point'] = typed_time_point({'other': 'emergency-department discharge'})
            p['claims'][0]['envelope']['outcome']['time_point'] = typed_time_point({'other': start})
            with self.subTest(start=start):
                state = admitted(p)
                validate_state(state, ROOT, True)
                [claim] = records(state, 'claims')
                self.assertEqual(claim['uncertainty'], grade)

    def test_a_less_specific_named_start_matching_two_entries_flags_the_pair_and_uses_the_larger_overlap(self):
        from scripts.worth import worth

        def entry(start, shared):
            return {'outcome': {'name': 'HbA1c', 'time_point': typed_time_point({'other': start})},
                    'shared': shared, 'size': 100, 'other_size': 100, 'analysis_population': 'intention_to_treat'}
        a = {'id': 'a', 'sharing': [{'study_id': 'b', 'shares': 'participants', 'outcomes': [
            entry('hospital discharge', 10), entry('emergency-department discharge', 30)]}]}
        outcome = {'name': 'HbA1c', 'time_point': typed_time_point({'other': 'discharge'})}
        found = worth(['a', 'b'], outcome, {'a': [a], 'b': [{'id': 'b'}]}, {'a': 'a', 'b': 'b'})
        self.assertEqual(found.pairs[0]['shared'], 30)
        self.assertTrue(found.pairs[0]['flagged'])
        only = {'name': 'HbA1c', 'time_point': typed_time_point({'other': 'hospital discharge'})}
        found = worth(['a', 'b'], only, {'a': [a], 'b': [{'id': 'b'}]}, {'a': 'a', 'b': 'b'})
        self.assertEqual((found.pairs[0]['shared'], found.pairs[0]['flagged']), (10, False))

    def test_time_points_with_different_values_units_or_stated_starts_do_not_match(self):
        from scripts.worth import same_time_point

        def typed(value, unit, start):
            return {'value': {'decimal': value}, 'unit': unit, 'from': start}
        unstated = {'state': 'unreported', 'note': 'x'}
        self.assertTrue(same_time_point(typed('6', 'week', 'randomization'), typed('6.0', 'week', unstated)))
        self.assertTrue(same_time_point('6 weeks', typed('6', 'week', 'end_of_treatment')))
        self.assertTrue(same_time_point('4–6 weeks after treatment', '4–6 weeks after treatment'))
        self.assertFalse(same_time_point(typed('6', 'week', 'randomization'), typed('6', 'week', 'end_of_treatment')))
        self.assertFalse(same_time_point(typed('6', 'week', 'randomization'), typed('12', 'week', 'randomization')))
        self.assertFalse(same_time_point(typed('6', 'week', unstated), typed('6', 'month', unstated)))
        self.assertFalse(same_time_point('4–6 weeks after treatment', typed('6', 'week', unstated)))
        self.assertFalse(same_time_point(typed('6', 'week', 'randomization'), unstated))

    def test_a_named_start_matches_the_same_name_or_one_ending_with_it_as_whole_words(self):
        from scripts.worth import same_time_point

        def at(start):
            return {'value': {'decimal': '2'}, 'unit': 'day', 'from': start}
        self.assertTrue(same_time_point(at({'other': 'discharge'}), at({'other': 'emergency-department discharge'})))
        self.assertTrue(same_time_point(at({'other': 'Emergency-department discharge'}), at({'other': ' discharge'})))
        self.assertTrue(same_time_point(at({'other': 'Discharge'}), at({'other': 'discharge'})))
        self.assertFalse(same_time_point(at({'other': 'hospital discharge'}),
                                         at({'other': 'emergency-department discharge'})))
        self.assertFalse(same_time_point(at({'other': 'charge'}), at({'other': 'discharge'})))
        self.assertFalse(same_time_point(at({'other': 'discharge'}), at({'other': 'discharge planning'})))
        self.assertFalse(same_time_point(at({'other': 'randomization'}), at('randomization')))
        self.assertFalse(same_time_point(at({'other': ''}), at({'other': 'discharge'})))

    def test_a_contribution_whose_own_records_put_worth_below_1_8_is_admitted_at_medium(self):
        p = enveloped()
        p['claims'][0]['uncertainty'] = 'low'
        for sent, decimal in ((two_studies(12), '1.7857'), (p, '1.0000')):
            with self.subTest(decimal=decimal):
                state, claim, item = held(sent)
                self.assertEqual(validate_state(state, ROOT, True)['claims'], 1)
                self.assertEqual(claim['uncertainty'], 'medium')
                self.assertEqual(claim['admission_uncertainty'], {
                    'submission_id': sent['id'], 'edition': 1, 'requested': 'low', 'assigned': 'medium',
                    'reason': 'worth_below_1_8', 'worth': item['worth']})
                self.assertEqual((item['worth']['decimal'], item['worth']['at_least_1_8']), (decimal, False))
                self.assertIsNone(item['operation_id'])
                self.assertIn(claim['id'], awaiting_reassessment(state))

    def test_a_reassessment_to_low_below_the_floor_is_refused_without_rounding_worth_up(self):
        from test_model_operations import maintain, reassessment

        for shared, sizes, shown in ((12, (100, 100), '1.7857'), (16, (200, 100), '1.7967'),
                                     (11112, (100000, 100000), 'just under 1.8')):
            p = two_studies(shared)
            p['studies'][0]['sharing'][0]['outcomes'][0].update(size=sizes[0], other_size=sizes[1])
            state, claim, _ = held(p)
            with self.subTest(shared=shared), self.assertRaises(Invalid) as error:
                maintain(state, [reassessment(state, [claim['id']], 'low')], seeds=[claim['id']])
            self.assertTrue(str(error.exception).endswith(f'worth of at least 1.8, and its studies are worth {shown}'),
                            str(error.exception))

    def test_unstated_studies_cannot_be_low_even_with_independent_evidence(self):
        p = two_studies(10)
        p['claims'][0]['envelope']['design'] = {'state': 'unreported'}
        p['claims'][0]['envelope']['assessments'] = []
        p['evidence'][0].update(kind='external', independent=True)
        p['sources'][0].update(kind='publication', access='inspected', uri='https://example.org/a')
        with self.assertRaisesRegex(Invalid, 'studies known, and design is unreported'):
            validate_state(state_for(p), ROOT)
        p['claims'][0]['envelope'].pop('design')
        validate_state(state_for(p), ROOT)

    def test_an_admitted_worth_reassessment_holds_the_worth_its_study_records_give(self):
        from test_editions import delta
        base = admitted(two_studies(10))
        s = copy.deepcopy(base)
        later = two_studies(30, '2' * 32)
        later['claims'][0]['uncertainty'] = 'high'
        admit(s, later)
        delta(base, s)
        path = 'briefs/closed/BC-' + '2' * 32 + '.yaml'
        s[path]['worth_reassessments'][0]['worth']['decimal'] = '1.7'
        with self.assertRaisesRegex(Invalid, 'differs from admission at /worth_reassessments/0/worth/decimal'):
            delta(base, s)

    def test_a_closure_reassesses_a_claim_once(self):
        s = admitted(two_studies(10))
        later = two_studies(30, '2' * 32)
        later['claims'][0]['uncertainty'] = 'high'
        admit(s, later)
        path = 'briefs/closed/BC-' + '2' * 32 + '.yaml'
        closure = s[path]
        for change, message in (
                (lambda item: item.update(edition=2), 'names another run or edition than its closure'),
                (lambda item: item.update(submission_id='RUN-' + '9' * 32), 'names another run or edition than its closure'),
                (lambda item: item['worth'].update(at_least_1_8=True), 'is not below 1.8'),
                (lambda item: item['worth']['studies'].pop(), 'pairs studies it does not list')):
            with self.subTest(message):
                changed = copy.deepcopy(s)
                change(changed[path]['worth_reassessments'][0])
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(changed, ROOT, True)
        unnamed = copy.deepcopy(s)
        unnamed[path]['worth_reassessments'][0]['operation_id'] = 'worth-elsewhere'
        with self.assertRaisesRegex(Invalid, 'names no reassessment of it in the closure'):
            validate_state(unnamed, ROOT, True)
        closure['worth_reassessments'].append(copy.deepcopy(closure['worth_reassessments'][0]))
        with self.assertRaisesRegex(Invalid, r'Duplicate entries in RUN-[0-9a-f]{32}\.worth_reassessments'):
            validate_state(s, ROOT, True)

    def test_a_study_record_holds_one_record_per_run_edition(self):
        s = admitted(two_studies(10))
        path = next(k for k in s if k.startswith('studies/'))
        s[path]['records'].append(copy.deepcopy(s[path]['records'][0]))
        with self.assertRaisesRegex(Invalid, r'Duplicate entries in T-[0-9a-f]{32}\.records'):
            validate_state(s, ROOT, True)

    def test_a_low_claim_an_upgrade_puts_below_the_floor_counts_as_medium_until_the_next_admission_lowers_it(self):
        from scripts import information
        from test_editions import delta
        from test_model_operations import maintain, reassessment

        def earlier_rule(entry, outcome):
            identity = entry['outcome']
            return (identity['name'] == outcome.get('name') and isinstance(identity['time_point'], str)
                    and identity['time_point'] == outcome.get('time_point')
                    and identity.get('measurement') in (None, outcome.get('measurement')))

        p = two_studies(10)
        p['questions'] = [{'id': 'q1', 'question': 'Synthetic question?', 'claim_ids': ['c1']}]
        entries = p['studies'][0]['sharing'][0]['outcomes']
        entries[0]['analysis_population'] = 'per_protocol'
        entries.append(dict(copy.deepcopy(entries[0]), analysis_population='intention_to_treat', shared=30))
        entries[1]['outcome'] = dict(entries[1]['outcome'], time_point='12 Weeks')
        with mock.patch('scripts.studies.matches_outcome', earlier_rule), mock.patch('scripts.worth.matches_outcome', earlier_rule):
            state = admitted(p)
        [claim] = records(state, 'claims')
        cid = claim['id']
        self.assertEqual(claim['uncertainty'], 'low')
        validate_state(state, ROOT, True)
        self.assertIn('current worth rules', awaiting_reassessment(state)[cid])

        fixture = QueryFixture(state)
        self.addCleanup(fixture.temp.cleanup)
        query = fixture.query
        view = query.lookup(cid)
        held = view['current_assessment']['awaiting_reassessment']
        self.assertEqual((view['record']['uncertainty'], view['current_assessment']['uncertainty']), ('medium', 'medium'))
        self.assertEqual((held['recorded_uncertainty'], held['counts_as']), ('low', 'medium'))
        self.assertEqual((held['worth']['decimal'], held['worth']['pairs'][0]['shared']), ('1.5385', 30))
        self.assertEqual(query.search(uncertainty='low')['total'], 0)
        self.assertEqual(query.search(uncertainty='medium')['total'], 1)
        qid, = query.records['questions']
        exported = query.research_state(qid, repository='example/world', complete=True)
        jsonschema.validate(exported, RESEARCH_STATE)
        self.assertEqual(exported['claims'][0]['uncertainty'], 'medium')
        self.assertEqual(exported['assessments'][cid]['awaiting_reassessment'], held)
        from scripts.research_index import HEADER, ScopedResearch
        from test_pinned_package import Packages

        packages = Packages(state, scoped=True)
        self.addCleanup(packages.temp.cleanup)
        index_pin = hashlib.sha256((packages.pinned_dir / HEADER).read_bytes()).hexdigest()
        scoped = ScopedResearch(packages.pinned_dir, packages.pin, index_pin)
        scoped.source_repo = packages.repo
        for reader in (packages.pinned, scoped):
            with self.subTest(reader=type(reader).__name__):
                pinned = reader.research_state(qid, repository='example/world', complete=True)
                self.assertEqual(pinned['claims'][0]['uncertainty'], 'medium')
                self.assertEqual(pinned['assessments'][cid]['awaiting_reassessment'], held)
        current = fixture_records(state)
        self.assertEqual(list(information.ledger(information.counted(current))['by_uncertainty']), ['medium'])
        self.assertEqual(list(information.ledger(current)['by_uncertainty']), ['low'])
        missing = dict(current, studies={})
        self.assertEqual(list(information.ledger(information.counted(missing))['by_uncertainty']), ['medium'])
        with self.assertRaisesRegex(Invalid, 'worth of at least 1.8, and its studies are worth 1.5385'):
            maintain(state, [reassessment(state, [cid], 'low')], seeds=[cid])
        with mock.patch('scripts.studies.matches_outcome', earlier_rule), mock.patch('scripts.worth.matches_outcome', earlier_rule):
            prepared, _, _ = maintain(state, [reassessment(state, [cid], 'low')], seeds=[cid])
        self.assertEqual(prepared[f'claims/{cid}.yaml']['uncertainty'], 'low')
        with self.assertRaisesRegex(Invalid, 'worth of at least 1.8, and its studies are worth 1.5385'):
            delta(state, prepared)

        resent = copy.deepcopy(p)
        resent['id'] = 'RUN-' + '4' * 32
        resent['claims'][0]['uncertainty'] = 'medium'
        joined = admit(copy.deepcopy(state), resent)
        validate_state(joined, ROOT, True)
        delta(state, joined)
        self.assertEqual([c['id'] for c in records(joined, 'claims')], [cid])
        self.assertEqual(joined[f'claims/{cid}.yaml']['uncertainty'], 'medium')

        later = enveloped('3' * 32)
        later['claims'][0].update(statement=later['claims'][0]['statement'] + ' Unrelated.', uncertainty='high')
        lowered = admit(copy.deepcopy(state), later)
        validate_state(lowered, ROOT, True)
        delta(state, lowered)
        self.assertEqual(lowered[f'claims/{cid}.yaml']['uncertainty'], 'medium')
        closure = lowered['briefs/closed/BC-' + '3' * 32 + '.yaml']
        item, = closure['worth_reassessments']
        self.assertEqual((item['claim_id'], item['worth']['decimal']), (cid, '1.5385'))
        self.assertIn('current worth rules', closure['model_operations'][0]['reason'])

    def test_a_new_claim_below_the_floor_on_combined_records_starts_at_medium(self):
        from test_editions import delta
        _, later, base, state = combined_records()
        validate_state(state, ROOT, True)
        delta(base, state)
        closure = state['briefs/closed/BC-' + '2' * 32 + '.yaml']
        item, = closure['worth_reassessments']
        cid = item['claim_id']
        self.assertIsNone(item['operation_id'])
        self.assertEqual(closure['model_operations'], [])
        self.assertEqual(item['worth']['decimal'], '1.5385')
        self.assertEqual(later['claims'][0]['uncertainty'], 'low')
        self.assertEqual(state[f'claims/{cid}.yaml']['uncertainty'], 'medium')
        self.assertIn(cid, awaiting_reassessment(state))
        claim = state[f'claims/{cid}.yaml']
        self.assertEqual(claim['admission_uncertainty'], {
            'submission_id': later['id'], 'edition': 1, 'requested': 'low', 'assigned': 'medium',
            'reason': 'worth_below_1_8', 'worth': item['worth']})
        claim['admission_uncertainty']['worth']['pairs'][0]['shared'] = 10
        with self.assertRaisesRegex(Invalid, 'initial uncertainty differs'):
            validate_state(state, ROOT, True)

    def test_a_review_must_cover_the_edition_that_lowered_worth(self):
        from scripts.gap_finder import reviewed_editions
        from scripts.model import indexes

        _, later, _, state = combined_records()
        cid, = awaiting_reassessment(state)
        review = dict(id='M-' + '3' * 32, status='completed', created_at='2999-01-01T00:00:00Z',
                      reviewed_claim_ids=[cid])
        state[f"maintenance/{review['id']}.yaml"] = review
        self.assertIn(cid, awaiting_reassessment(state))
        review['reviewed_editions'] = reviewed_editions(indexes(state), review)
        self.assertEqual(review['reviewed_editions'], [later['id'].replace('RUN-', 'BC-') + '/1'])
        self.assertNotIn(cid, awaiting_reassessment(state))

    def test_an_alias_and_a_different_note_do_not_create_a_second_population(self):
        p = two_studies(10)
        a, b = p['studies']
        b['identifiers']['reports'] = [{'main': True, 'doi': 'doi:10.1000/alias'}]
        link = a['sharing'][0]
        link['outcomes'][0]['analysis_population'] = {'state': 'unreported'}
        other = copy.deepcopy(link)
        other['study_id'] = 'doi:10.1000/alias'
        other['outcomes'][0]['analysis_population']['note'] = 'Population not given.'
        a['sharing'].append(other)
        with self.assertRaisesRegex(Invalid, 'duplicate shared outcome'):
            validate_state(state_for(p), ROOT)

    def test_new_aliases_do_not_reinterpret_a_withdrawal(self):
        from test_editions import delta, first, following

        def reports(*names):
            keys = ['doi:10.1000/' + name for name in names]
            identifiers = [{'main': i == 0, 'doi': key} for i, key in enumerate(keys)]
            return {'id': keys[0], 'identifiers': {'registrations': [], 'reports': identifiers}}

        p = first()
        p['studies'] = [reports('a')]
        base = admit({}, p)
        for keys in [('b', 'c'), ('c',)]:
            p = following(p, lambda q: q.update(studies=[reports(*keys)]))
            base = admit(base, p)
        later = first()
        later.update(id='RUN-' + '2' * 32, studies=[reports('a', 'b')])
        after = admit(copy.deepcopy(base), later)
        delta(base, after)
        records_by_key = {r['key']: r for r in records(after, 'studies')}
        a = records_by_key['doi:10.1000/a']
        self.assertEqual(a['records'][0]['withdrawn_in'], 2)
        self.assertEqual(a['aliases'], ['doi:10.1000/b'])
        self.assertIn('doi:10.1000/c', records_by_key)

    def test_a_typed_sharing_time_point_keeps_its_span(self):
        p = two_studies(10)
        p['claims'][0]['uncertainty'] = 'medium'
        time = {'value': {'decimal': '12', 'span': {'start': 0, 'end': 2, 'text': '12'}},
                'unit': 'week', 'from': 'randomization'}
        p['studies'][0]['sharing'][0]['outcomes'][0]['outcome']['time_point'] = time
        stored = records(admitted(p), 'studies')
        study, = [s['records'][0]['study'] for s in stored if s['records'][0]['study'].get('sharing')]
        self.assertEqual(study['sharing'][0]['outcomes'][0]['outcome']['time_point'], time)

    def test_an_admission_reads_the_state_left_by_the_previous_admission(self):
        from test_editions import delta, following
        p, q = two_studies(0), two_studies(0, '2' * 32)
        q['claims'][0]['uncertainty'] = 'high'
        base = admit(admitted(p), q)
        first = following(p, lambda r: r['evidence'][0].update(summary='Updated summary.'))
        second = following(q, lambda r: r['studies'][0]['sharing'][0]['outcomes'][0].update(shared=50))
        step = admit(copy.deepcopy(base), first)
        after = admit(copy.deepcopy(step), second)
        delta(base, step)
        delta(step, after)
        delta(base, after)
        cid, = awaiting_reassessment(after)
        self.assertEqual(after[f'claims/{cid}.yaml']['uncertainty'], 'medium')
        receipt = after['briefs/closed/BC-' + '2' * 32 + '.yaml']
        receipt['model_operations'][0]['read_sha256'][cid] = digest(base[f'claims/{cid}.yaml'])
        with self.assertRaisesRegex(Invalid, 'differs from admission'):
            delta(base, after)

    def test_a_later_edition_reassesses_against_its_own_study_counts(self):
        from test_editions import delta, following
        other = two_studies(10, '2' * 32)
        other['claims'][0]['uncertainty'] = 'high'
        base = admit(admitted(two_studies(10)), other)
        changed = following(other, lambda p: p['studies'][0]['sharing'][0]['outcomes'][0].update(shared=30))
        after = admit(copy.deepcopy(base), changed)
        delta(base, after)
        cid, = awaiting_reassessment(after)
        self.assertEqual(after[f'claims/{cid}.yaml']['uncertainty'], 'medium')

    def test_one_study_update_can_lower_more_than_two_hundred_claims(self):
        p = two_studies(10)
        original, = p['claims']
        p['claims'] = [{**original, 'id': f'c{i}', 'statement': f"{original['statement']} Cohort {i}."}
                       for i in range(201)]
        state = admitted(p)
        ids = {claim['id'] for claim in records(state, 'claims')}
        later = two_studies(30, '2' * 32)
        later['claims'][0]['uncertainty'] = 'high'
        admit(state, later)
        validate_state(state, ROOT, True)
        receipt = state['briefs/closed/BC-' + '2' * 32 + '.yaml']
        self.assertEqual([len(op['subject_ids']) for op in receipt['model_operations']], [200, 1])
        self.assertEqual(set(awaiting_reassessment(state)), ids)
        self.assertEqual({item['claim_id'] for item in receipt['worth_reassessments']}, ids)
        self.assertTrue(all(state[f'claims/{cid}.yaml']['uncertainty'] == 'medium' for cid in ids))

    def test_a_later_run_revealing_sharing_holds_the_claim_at_medium_for_maintenance(self):
        s = admitted(two_studies(10))
        [claim] = records(s, 'claims')
        later = two_studies(30, '2' * 32)
        later['claims'][0]['uncertainty'] = 'high'
        admit(s, later)
        self.assertEqual(validate_state(s, ROOT, True)['claims'], 2)
        held = s[f"claims/{claim['id']}.yaml"]
        self.assertEqual(held['uncertainty'], 'medium')
        closure = s['briefs/closed/BC-' + '2' * 32 + '.yaml']
        self.assertEqual(closure['schema_version'], '1.3')
        [item] = closure['worth_reassessments']
        self.assertEqual((item['claim_id'], item['submission_id'], item['edition']), (claim['id'], later['id'], 1))
        self.assertEqual((item['worth']['decimal'], item['worth']['at_least_1_8']), ('1.5385', False))
        [pair] = item['worth']['pairs']
        self.assertEqual((pair['shared'], pair['size'], pair['other_size'], pair['flagged']), (30, 100, 100, True))
        self.assertEqual([e['entry']['shared'] for e in item['sharing']], [30])
        [operation] = closure['model_operations']
        self.assertEqual((operation['kind'], operation['previous_uncertainty'], operation['uncertainty']),
                         ('reassessment', {claim['id']: 'low'}, 'medium'))
        self.assertEqual(current_assessments(operation_records(s))[claim['id']], closure['id'] + '/1#' + operation['id'])
        self.assertEqual(list(awaiting_reassessment(s)), [claim['id']])
        self.assertIn(later['id'], awaiting_reassessment(s)[claim['id']])

    def test_a_reassessment_from_an_earlier_edition_stays_in_the_history(self):
        s = admitted(two_studies(10))
        [claim] = records(s, 'claims')
        later = two_studies(30, '2' * 32)
        later['claims'][0]['uncertainty'] = 'high'
        admit(s, later)
        again = copy.deepcopy(later)
        again['edition'] = {'number': 2, 'replaces_sha256': digest(later)}
        admit(s, again)
        validate_state(s, ROOT, True)
        operations = operation_records(s)
        held = 'BC-' + '2' * 32 + '/1#worth-' + claim['id'].lower()
        self.assertIn(held, operations)
        self.assertEqual(current_assessments(operations)[claim['id']], held)
        self.assertEqual(s[f"claims/{claim['id']}.yaml"]['uncertainty'], 'medium')
        self.assertEqual(list(awaiting_reassessment(s)), [claim['id']])

    def test_a_run_that_leaves_worth_at_or_above_1_8_changes_no_grade(self):
        s = admitted(two_studies(10))
        later = two_studies(11, '2' * 32)
        later['claims'][0]['uncertainty'] = 'high'
        admit(s, later)
        self.assertEqual({c['uncertainty'] for c in records(s, 'claims')}, {'low', 'high'})
        self.assertNotIn('worth_reassessments', s['briefs/closed/BC-' + '2' * 32 + '.yaml'])
        self.assertEqual(awaiting_reassessment(s), {})

class WorthOutputTests(unittest.TestCase):
    def setUp(self):
        for module in (build_knowledge, query_knowledge):
            patcher = mock.patch.object(module, 'ROOT', ROOT)
            patcher.start()
            self.addCleanup(patcher.stop)

    @mock.patch('test_model_operations.ROOT', ROOT)
    def test_maintenance_can_restore_low_without_losing_the_admission_calculation(self):
        from test_editions import delta, following
        from test_model_operations import maintain, reassessment

        def query_for(state):
            fixture = QueryFixture(state)
            self.addCleanup(fixture.temp.cleanup)
            return fixture.query

        first, _, _, state = combined_records()
        cid, = awaiting_reassessment(state)
        query = query_for(state)
        view = query.lookup(cid)
        initial = view['record']['admission_uncertainty']
        supplied, = query.assessments(cid)['items']
        self.assertEqual(supplied['uncertainty'], 'low')
        self.assertEqual(view['current_assessment']['uncertainty'], 'medium')
        self.assertEqual(initial['worth'], view['worth'])
        pair, = initial['worth']['pairs']
        self.assertEqual(set(pair['study_ids']), set(query.records['studies']))
        self.assertEqual((pair['shared'], pair['size'], pair['other_size']), (30, 100, 100))
        qid, = query.records['questions']
        exported = query.research_state(qid, repository='example/world', complete=True)
        self.assertEqual(exported['claims'][0]['admission_uncertainty'], initial)
        self.assertEqual(exported['assessments'][cid]['uncertainty'], 'medium')
        jsonschema.validate(exported, RESEARCH_STATE)
        with self.assertRaisesRegex(Invalid, 'at least 1.8'):
            maintain(state, [reassessment(state, [cid], 'low')], seeds=[cid])

        def correct(p):
            p['studies'][0]['sharing'][0]['outcomes'][0].update(shared=10, size=90, other_size=90)

        corrected = admit(copy.deepcopy(state), following(first, correct))
        delta(state, corrected)
        self.assertIn(cid, awaiting_reassessment(corrected))
        self.assertEqual(corrected[f'claims/{cid}.yaml']['uncertainty'], 'medium')
        raised, _, _ = maintain(corrected, [reassessment(corrected, [cid], 'low')], seeds=[cid])
        validate_state(raised, ROOT, True)
        delta(corrected, raised)
        self.assertNotIn(cid, awaiting_reassessment(raised))
        view = query_for(raised).lookup(cid)
        self.assertEqual(view['worth']['exact'], '9/5')
        self.assertEqual(view['current_assessment']['uncertainty'], 'low')
        self.assertEqual(view['record']['admission_uncertainty'], initial)

    def test_research_state_reads_a_claim_whose_design_is_unstated(self):
        p = two_studies(10)
        p['claims'][0]['uncertainty'] = 'medium'
        p['claims'][0]['envelope']['design'] = {'state': 'unreported'}
        p['claims'][0]['envelope']['assessments'] = []
        p['questions'] = [{'id': 'q1', 'question': 'Synthetic question?', 'claim_ids': ['c1']}]
        fixture = QueryFixture(admitted(p))
        self.addCleanup(fixture.temp.cleanup)
        [qid] = fixture.query.records['questions']
        [cid] = fixture.query.records['claims']
        state = fixture.query.research_state(qid, repository='example/world', complete=True)
        self.assertIn(cid, json.dumps(state))
        self.assertEqual(fixture.query.lookup(cid, level=1)['related']['studies']['total'], 0)

    def test_two_sent_studies_resolving_to_one_record_are_refused(self):
        a = {'id': 'nct:NCT00000001', 'identifiers': {'registrations': ['nct:NCT00000001'], 'reports': []}}
        b = {'id': 'doi:10.1/x', 'identifiers': {'registrations': [], 'reports': [{'main': True, 'doi': 'doi:10.1/x'}]}}
        both = {'id': 'nct:NCT00000001', 'identifiers': {'registrations': ['nct:NCT00000001'],
                                                         'reports': [{'main': True, 'doi': 'doi:10.1/x'}]}}
        existing = {'T-1': canonical_record('T-1', both, 'RUN-' + '9' * 32, 1)}
        with self.assertRaisesRegex(Invalid, 'a person decides whether they are one study'):
            planned_studies(existing, [a, b], lambda key: 'T-new', 'RUN-' + '8' * 32, 1)

    def test_study_search_uses_keys_and_aliases_and_previews_the_key(self):
        fixture = QueryFixture(admitted(enveloped()))
        self.addCleanup(fixture.temp.cleanup)
        query = fixture.query
        [study] = query.records['studies'].values()
        for text in ('', study['id'], study['key'], *study['aliases']):
            with self.subTest(text=text):
                [hit] = query.search(text, kind='studies')['items']
                self.assertEqual((hit['id'], hit['preview']), (study['id'], study['key']))

    def test_query_and_research_state_show_worth_and_the_numbers_behind_it(self):
        p = two_studies(1)
        p['studies'][0]['sharing'][0]['outcomes'][0].update(size=9, other_size=9)
        p['questions'] = [{'id': 'q1', 'question': 'Synthetic question?', 'claim_ids': ['c1']}]
        fixture = QueryFixture(admitted(p))
        self.addCleanup(fixture.temp.cleanup)
        query = fixture.query
        [claim_id] = query.records['claims']
        [question_id] = query.records['questions']
        studies = query.records['studies']
        for level in (1, 2):
            related = query.lookup(claim_id, level=level)['related']['studies']
            self.assertEqual(related['total'], 2)
            self.assertEqual({item['id'] for item in related['items']}, set(studies))
        report = query.view(claim_id, 0, 100, 0)['worth']
        self.assertEqual((report['exact'], report['decimal'], report['at_least_1_8']), ('9/5', '1.8000', True))
        self.assertEqual([s['key'] for s in report['studies']], ['euctr:2015-001234-56', 'nct:NCT07654321'])
        self.assertEqual({s['id'] for s in report['studies']}, set(studies))
        [pair] = report['pairs']
        self.assertEqual({k: pair[k] for k in ('linked', 'shared', 'flagged', 'unknown')},
                         {'linked': True, 'shared': 1, 'flagged': False, 'unknown': False})
        self.assertEqual(pair['correlation'], {'exact': '1/9', 'decimal': '0.1111'})
        exported = query.research_state(question_id, repository='example/world', complete=True)
        self.assertEqual(exported['worth'], {claim_id: report})
        self.assertEqual({s['id'] for s in exported['studies']}, set(studies))
        jsonschema.validate(exported, RESEARCH_STATE)
        closure = json.loads((ROOT / 'docs/schemas/closure.schema.json').read_text())
        self.assertEqual(RESEARCH_STATE['$defs']['worth'], closure['$defs']['worth'])
        validator = jsonschema.Draft202012Validator(RESEARCH_STATE)
        for field in ('studies', 'pairs', 'study_ids'):
            with self.subTest(field=field):
                altered = copy.deepcopy(exported)
                worth = altered['worth'][claim_id]
                if field == 'study_ids':
                    ids = worth['pairs'][0]['study_ids']
                    ids[1] = ids[0]
                else:
                    worth[field].append(worth[field][0])
                self.assertFalse(validator.is_valid(altered))

    def test_claims_without_named_studies_show_no_worth(self):
        p = enveloped()
        p['claims'][0]['envelope'].pop('design')
        p['claims'][0]['envelope']['assessments'] = []
        fixture = QueryFixture(admitted(p))
        self.addCleanup(fixture.temp.cleanup)
        [claim_id] = fixture.query.records['claims']
        self.assertNotIn('worth', fixture.query.view(claim_id, 0, 100, 0))


if __name__ == '__main__':
    unittest.main()
