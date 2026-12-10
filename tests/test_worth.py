from __future__ import annotations

import copy
import unittest
from fractions import Fraction

from test_claim_envelope import study
from test_envelope_admission import admit, enveloped, records
from test_model import ROOT, admitted, state_for

from scripts.gap_finder import awaiting_reassessment
from scripts.model import Invalid, validate_state
from scripts.model_operations import current_assessments, operation_records
from scripts.studies import LOW_FLOOR, worth

OUTCOME = {'name': 'HbA1c', 'time_point': '12 weeks'}


def entry(shared, size, other_size, **outcome):
    return {'outcome': {**OUTCOME, **outcome}, 'shared': shared, 'size': size, 'other_size': other_size}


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

    def test_a_size_of_zero_shares_nothing(self):
        self.assertEqual(worth_of({'a': record('b', entry(0, 0, 100)), 'b': {}}).approximate(), 2)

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
         'shared': shared, 'size': 100, 'other_size': 100}]}]
    p['studies'] = [first, second]
    claim = p['claims'][0]
    claim['uncertainty'] = 'low'
    claim['envelope']['design']['study_ids'] = ['nct:NCT01234567', 'nct:NCT07654321']
    return p


class LowUncertaintyTests(unittest.TestCase):
    def test_two_studies_sharing_a_tenth_or_less_can_be_low_without_independent_evidence(self):
        p = two_studies(10)
        self.assertFalse(p['evidence'][0]['independent'])
        self.assertEqual(validate_state(admitted(p), ROOT, True)['claims'], 1)

    def test_studies_worth_less_than_1_8_cannot_be_low(self):
        with self.assertRaisesRegex(Invalid, 'worth of at least 1.8, and its studies are worth 1.79'):
            validate_state(state_for(two_studies(12)), ROOT)
        p = enveloped()
        p['claims'][0]['uncertainty'] = 'low'
        with self.assertRaisesRegex(Invalid, 'worth of at least 1.8'):
            validate_state(state_for(p), ROOT)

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
        self.assertEqual(closure['schema_version'], '1.2')
        [item] = closure['worth_reassessments']
        self.assertEqual((item['claim_id'], item['submission_id'], item['edition']), (claim['id'], later['id'], 1))
        self.assertEqual((item['worth']['decimal'], item['worth']['at_least_1_8']), ('1.5385', False))
        [pair] = item['worth']['pairs']
        self.assertEqual((pair['shared'], pair['size'], pair['other_size'], pair['flagged']), (30, 100, 100, True))
        self.assertEqual([e['entry']['shared'] for e in item['sharing']], [30])
        [operation] = closure['model_operations']
        self.assertEqual((operation['kind'], operation['previous_uncertainty'], operation['uncertainty']),
                         ('reassessment', {claim['id']: 'low'}, 'medium'))
        self.assertEqual(current_assessments(operation_records(s))[claim['id']], closure['id'] + '#' + operation['id'])
        self.assertEqual(list(awaiting_reassessment(s)), [claim['id']])
        self.assertIn(later['id'], awaiting_reassessment(s)[claim['id']])

    def test_a_run_that_leaves_worth_at_or_above_1_8_changes_no_grade(self):
        s = admitted(two_studies(10))
        later = two_studies(11, '2' * 32)
        later['claims'][0]['uncertainty'] = 'high'
        admit(s, later)
        self.assertEqual({c['uncertainty'] for c in records(s, 'claims')}, {'low', 'high'})
        self.assertNotIn('worth_reassessments', s['briefs/closed/BC-' + '2' * 32 + '.yaml'])
        self.assertEqual(awaiting_reassessment(s), {})

if __name__ == '__main__':
    unittest.main()
