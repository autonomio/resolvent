"""Schema 1.4 definitions of claim envelopes."""
from __future__ import annotations

import copy
import importlib.util
import json
import unittest

from jsonschema import Draft202012Validator

from test_model import ROOT, contribution, state_for
from scripts.model import Invalid, digest, validate_state, validate_submission

SCHEMA = json.loads((ROOT / 'docs/schemas/submission.schema.json').read_bytes())


def schema_validator():
    return Draft202012Validator(SCHEMA)


def submission(**claim_fields):
    p = contribution()
    p['schema_version'] = '1.4'
    p['claims'][0].update(claim_fields)
    return p


def number(decimal):
    return {'decimal': decimal}


def envelope():
    return {
        'scope': {
            'observed': {'population': 'adults aged 18 to 65 in three trials', 'interventions': ['drug A'],
                         'comparators': ['placebo'], 'setting': {'state': 'unreported'},
                         'conditions': ['type 2 diabetes'], 'time': '12 weeks'},
            'asserted': {'population': 'adults with type 2 diabetes', 'interventions': ['drug A'],
                         'comparators': ['placebo']},
        },
        'outcome': {'name': 'HbA1c', 'measurement': 'laboratory assay', 'metric': 'mean difference',
                    'unit': 'percentage points', 'time_point': '12 weeks', 'comparison': 'placebo'},
        'assertion': {
            'relation': 'causal',
            'value': {'type': 'quantitative', 'number': {'decimal': '-0.50', 'span': {'start': 10, 'end': 15, 'text': '-0.50'}}},
            'uncertainty': {'kind': 'confidence_interval', 'level': '95',
                            'low': {'decimal': '-0.72'}, 'high': {'decimal': '-0.28'}},
        },
        'design': {'study_ids': ['nct:NCT01234567', 'doi:10.1000/example.2']},
        'provenance': {'evidence_ids': ['e1'], 'source_ids': ['s1'],
                       'derivation': {'kind': 'calculated', 'method': 'inverse-variance fixed effect',
                                      'inputs': ['group means and standard deviations']}},
        'assessments': [
            {'kind': 'study_bias', 'method': 'RoB 2', 'judgement': 'some concerns',
             'decided_by': 'A. Reviewer', 'study_id': 'nct:NCT01234567'},
            {'kind': 'certainty', 'method': 'GRADE', 'judgement': 'moderate', 'decided_by': 'A. Reviewer'},
        ],
    }


def errors(record):
    return list(schema_validator().iter_errors(record))


class EnvelopeVersionTests(unittest.TestCase):

    def test_earlier_versions_reject_an_envelope(self):
        for version in ('1.0', '1.1', '1.2', '1.3'):
            p = submission(envelope=envelope())
            p['schema_version'] = version
            with self.subTest(version=version), self.assertRaises(Invalid):
                validate_state(state_for(p), ROOT)
            self.assertTrue(errors(p))
            p['claims'][0].pop('envelope')
            self.assertEqual(errors(p), [])

    def test_a_1_4_claim_without_an_envelope_is_valid(self):
        self.assertEqual(errors(submission()), [])

    def test_later_versions_keep_report_passage_targets(self):
        p = submission(envelope=envelope())
        p['parent_run_id'] = 'RUN-' + '2' * 32
        p['report_passage_target'] = {'submission_sha256': '0' * 64, 'report_id': 'report', 'passage_id': 'p-1'}
        self.assertEqual(errors(p), [])
        p['claims'] = []
        for version, valid in (('1.2', False), ('1.3', True), ('1.4', True)):
            p['schema_version'] = version
            with self.subTest(version=version):
                self.assertEqual(errors(p) == [], valid)
        p['parent_run_id'] = None
        self.assertTrue(errors(p))


class WriterRuleTests(unittest.TestCase):
    """Writers are told to give every claim a complete envelope; admission still takes a claim without one."""

    def example(self):
        return json.loads((ROOT / 'skills/resolvent/assets/envelope-example.json').read_bytes())

    def test_every_claim_of_the_bundled_example_has_a_complete_envelope(self):
        p = self.example()
        self.assertEqual(errors(p), [])
        validate_submission(p, {})
        for claim in p['claims']:
            self.assertEqual(set(claim['envelope']), {'scope', 'outcome', 'assertion', 'provenance'})

    def test_a_missing_or_partial_envelope_is_still_accepted(self):
        for kept in (None, (), ('assertion', 'provenance'), ('scope', 'assertion', 'provenance')):
            p = self.example()
            claim = p['claims'][0]
            full = claim.pop('envelope')
            if kept is not None:
                claim['envelope'] = {part: full[part] for part in kept}
            with self.subTest(kept=kept):
                self.assertEqual(errors(p), [])
                validate_submission(p, {})


class EnvelopeShapeTests(unittest.TestCase):
    def test_a_full_envelope_is_valid(self):
        self.assertEqual(errors(submission(envelope=envelope())), [])

    def test_partial_envelopes_are_valid(self):
        for part in ('scope', 'outcome', 'assertion', 'design', 'provenance', 'assessments'):
            with self.subTest(part=part):
                self.assertEqual(errors(submission(envelope={part: envelope()[part]})), [])
        self.assertEqual(errors(submission(envelope={})), [])

    def test_unknown_unreported_and_not_applicable_are_distinct_states(self):
        for state in ('unknown', 'unreported', 'not_applicable'):
            with self.subTest(state=state):
                record = {'outcome': {'unit': {'state': state}}, 'design': {'state': state, 'note': 'Why.'},
                          'assertion': {'relation': {'state': state}, 'uncertainty': {'state': state}}}
                self.assertEqual(errors(submission(envelope=record)), [])
        self.assertTrue(errors(submission(envelope={'outcome': {'unit': {'state': 'absent'}}})))

    def test_each_value_type_has_its_own_shape(self):
        number = {'decimal': '23'}
        values = [
            {'type': 'quantitative', 'number': number},
            {'type': 'interval', 'low': {'decimal': '15'}, 'high': {'decimal': '31'}},
            {'type': 'distributional', 'statistic': 'mean', 'centre': number},
            {'type': 'directional', 'direction': 'increase'},
            {'type': 'boolean', 'present': False},
            {'type': 'qualitative', 'text': 'altered morphology'},
        ]
        for value in values:
            with self.subTest(type=value['type']):
                self.assertEqual(errors(submission(envelope={'assertion': {'value': value}})), [])
        wrong = [
            {'type': 'quantitative', 'low': number, 'high': number},
            {'type': 'interval', 'number': number},
            {'type': 'directional', 'direction': 'up'},
            {'type': 'boolean', 'present': 'absent'},
            {'type': 'qualitative'},
            {'type': 'ordinal', 'text': 'high'},
        ]
        for value in wrong:
            with self.subTest(wrong=value):
                self.assertTrue(errors(submission(envelope={'assertion': {'value': value}})))

    def test_relations_are_a_closed_list(self):
        for relation in ('causal', 'associative', 'descriptive', 'comparative', 'predictive', 'existential'):
            self.assertEqual(errors(submission(envelope={'assertion': {'relation': relation}})), [])
        self.assertTrue(errors(submission(envelope={'assertion': {'relation': 'correlational'}})))

    def test_statistical_uncertainty_is_typed_as_reported(self):
        cases = [
            {'kind': 'confidence_interval', 'level': '95', 'low': {'decimal': '1'}, 'high': {'decimal': '2'}},
            {'kind': 'standard_deviation', 'number': {'decimal': '4'}},
            {'kind': 'standard_error', 'number': {'decimal': '0.4'}},
            {'kind': 'interquartile_range', 'low': {'decimal': '1'}, 'high': {'decimal': '3'}},
            {'kind': 'range', 'minimum': {'decimal': '2'}, 'maximum': {'decimal': '19'}},
            {'kind': 'range', 'minimum': {'decimal': '2'}, 'maximum': {'state': 'unreported'}},
            {'kind': 'other', 'text': 'coefficient of variation 12%'},
            {'kind': {'state': 'unreported'}, 'number': {'decimal': '2.1'}},
        ]
        for case in cases:
            with self.subTest(kind=case['kind']):
                self.assertEqual(errors(submission(envelope={'assertion': {'uncertainty': case}})), [])
        wrong = [
            {'kind': 'confidence_interval', 'low': {'decimal': '1'}, 'high': {'decimal': '2'}},
            {'kind': 'standard_deviation', 'low': {'decimal': '1'}, 'high': {'decimal': '2'}},
            {'kind': 'variance', 'number': {'decimal': '16'}},
            '95% CI 1 to 2',
            {'kind': 'range', 'low': {'decimal': '2'}, 'high': {'decimal': '19'}},
            {'kind': 'other'},
            {'kind': 'other', 'text': 'CV 12%', 'number': {'decimal': '12'}},
            {'kind': {'state': 'unreported'}},
        ]
        for case in wrong:
            with self.subTest(wrong=case):
                self.assertTrue(errors(submission(envelope={'assertion': {'uncertainty': case}})))

    def test_a_field_can_be_unstated_while_the_known_fields_are_kept(self):
        unreported = {'state': 'unreported'}
        known = {'decimal': '1'}
        uncertainties = [
            {'kind': 'confidence_interval', 'level': unreported, 'low': known, 'high': {'decimal': '2'}},
            {'kind': 'confidence_interval', 'level': '95', 'low': known, 'high': {'state': 'not_applicable'}},
            {'kind': 'standard_deviation', 'number': unreported},
            {'kind': 'standard_error', 'number': {'state': 'unknown'}},
            {'kind': 'interquartile_range', 'low': unreported, 'high': known},
        ]
        for case in uncertainties:
            with self.subTest(uncertainty=case):
                self.assertEqual(errors(submission(envelope={'assertion': {'uncertainty': case}})), [])
        values = [
            {'type': 'quantitative', 'number': {'state': 'unknown'}},
            {'type': 'interval', 'low': known, 'high': {'state': 'not_applicable'}},
            {'type': 'distributional', 'statistic': unreported, 'centre': known},
            {'type': 'distributional', 'statistic': 'median', 'centre': unreported},
            {'type': 'directional', 'direction': unreported},
            {'type': 'boolean', 'present': {'state': 'unknown'}},
            {'type': 'qualitative', 'text': unreported},
        ]
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(errors(submission(envelope={'assertion': {'value': value}})), [])
        assessment = {'kind': 'certainty', 'method': unreported, 'judgement': 'low', 'decided_by': {'state': 'unknown'}}
        self.assertEqual(errors(submission(envelope={'assessments': [assessment]})), [])
        assessment = dict(assessment, method='GRADE', judgement=unreported)
        self.assertEqual(errors(submission(envelope={'assessments': [assessment]})), [])
        derivations = [{'kind': 'calculated', 'method': unreported, 'inputs': ['E1']},
                       {'kind': 'calculated', 'method': 'inverse-variance fixed effect', 'inputs': {'state': 'unreported'}}]
        for derivation in derivations:
            with self.subTest(derivation=derivation):
                self.assertEqual(errors(submission(envelope={'provenance': {'derivation': derivation}})), [])
        self.assertTrue(errors(submission(envelope={'provenance': {'derivation': {'kind': unreported}}})))
        self.assertTrue(errors(submission(envelope={'assertion': {'value': {'type': unreported}}})))
        for missing in ('level', 'low', 'high'):
            case = dict(uncertainties[0])
            case.pop(missing)
            with self.subTest(missing=missing):
                self.assertTrue(errors(submission(envelope={'assertion': {'uncertainty': case}})))
        self.assertTrue(errors(submission(envelope={'assertion': {'uncertainty': dict(uncertainties[0], level={'state': 'absent'})}})))

    def test_numbers_are_exact_decimal_text(self):
        for decimal in ('0.10', '-0.50', '1973', '0'):
            value = {'type': 'quantitative', 'number': {'decimal': decimal}}
            self.assertEqual(errors(submission(envelope={'assertion': {'value': value}})), [])
        for decimal in (0.1, '1e3', '.5', '01', '1,973', '+2', 'NaN', '0.10\n'):
            with self.subTest(decimal=decimal):
                value = {'type': 'quantitative', 'number': {'decimal': decimal}}
                self.assertTrue(errors(submission(envelope={'assertion': {'value': value}})))

    def test_assessments_name_their_method_and_who_decided(self):
        for kind in ('missing_results_bias', 'certainty'):
            record = {'kind': kind, 'method': 'm', 'judgement': 'j', 'decided_by': 'A. Reviewer'}
            self.assertEqual(errors(submission(envelope={'assessments': [record]})), [])
        bias = {'kind': 'study_bias', 'method': 'RoB 2', 'judgement': 'low', 'decided_by': 'A. Reviewer'}
        self.assertTrue(errors(submission(envelope={'assessments': [bias]})))
        bias['study_id'] = 'pmid:31043290'
        self.assertEqual(errors(submission(envelope={'assessments': [bias]})), [])
        missing = {'kind': 'certainty', 'method': 'GRADE', 'judgement': 'low'}
        self.assertTrue(errors(submission(envelope={'assessments': [missing]})))
        self.assertTrue(errors(submission(envelope={'assessments': [dict(missing, decided_by='x', kind='overall')]})))

    def test_design_references_studies_by_prefixed_identifier(self):
        for key in ('nct:NCT01234567', 'isrctn:ISRCTN12345678', 'doi:10.1056/NEJMoa2034577',
                    'openalex:W2741809807', 'pmid:31043290'):
            with self.subTest(key=key):
                self.assertEqual(errors(submission(envelope={'design': {'study_ids': [key]}})), [])
        for key in ('NCT01234567', 'doi:NEJMoa2034577', 'pmid:0123', 'openalex:A123', 'nct:', 'S-1'):
            with self.subTest(wrong=key):
                self.assertTrue(errors(submission(envelope={'design': {'study_ids': [key]}})))

    def test_study_keys_end_at_the_end_of_the_string(self):
        for key in ('nct:NCT01234567\n', 'doi:10.1000/example\n', 'openalex:W123\n', 'pmid:123\n'):
            with self.subTest(key=key):
                self.assertTrue(errors(submission(envelope={'design': {'study_ids': [key]}})))

    def test_doi_suffixes_exclude_whitespace_and_control_characters(self):
        for character in ('\t', '\n', ' ', '\x1c', '\x7f', '\x85', '\xa0', '\u2003', '\u2028', '\u3000', '\ufeff'):
            with self.subTest(character=repr(character)):
                key = 'doi:10.1000/ab' + character + 'c'
                self.assertTrue(errors(submission(envelope={'design': {'study_ids': [key]}})))
        self.assertEqual(errors(submission(envelope={'design': {'study_ids': ['doi:10.1000/(SICI)1097-é;2-#<x>']}})), [])

    def test_a_group_comparison_sets_each_groups_result_side_by_side(self):
        binary = {'type': 'group_comparison', 'outcome_kind': 'binary', 'proportion_scale': 'percent',
                  'groups': [{'role': 'intervention', 'name': 'synbiotic', 'events': number('18'), 'total': number('20'),
                              'proportion': number('90')},
                             {'role': 'comparator', 'events': {'state': 'unreported'}, 'total': number('38'),
                              'proportion': number('63.15')}]}
        continuous = {'type': 'group_comparison', 'outcome_kind': 'continuous',
                      'groups': [{'role': 'intervention', 'mean': number('7.1'), 'sd': number('1.2'), 'size': number('40')},
                                 {'role': 'comparator', 'mean': number('7.6'), 'sd': {'state': 'unreported'}, 'size': number('41')}]}
        unknown = dict(binary, groups=[dict(g, role={'state': 'unknown', 'note': 'No exact match.'}) for g in binary['groups']])
        for value in (binary, continuous, unknown):
            self.assertEqual(errors(submission(envelope={'assertion': {'value': value}})), [], value)
        wrong = {
            'one group': dict(binary, groups=binary['groups'][:1]),
            'a mean in a binary group': dict(binary, groups=[dict(binary['groups'][0], mean=number('1')), binary['groups'][1]]),
            'events in a continuous group': dict(continuous, groups=[dict(continuous['groups'][0], events=number('1')),
                                                                     continuous['groups'][1]]),
            'a proportion without its scale': {k: v for k, v in binary.items() if k != 'proportion_scale'},
            'a scale for a continuous outcome': dict(continuous, proportion_scale='percent'),
            'an unknown role': dict(binary, groups=[dict(binary['groups'][0], role='control'), binary['groups'][1]]),
        }
        for name, value in wrong.items():
            with self.subTest(name):
                self.assertTrue(errors(submission(envelope={'assertion': {'value': value}})))

    def test_a_test_names_its_statistic_comparison_and_value(self):
        for test in ({'comparison': '=', 'value': {'decimal': '0.16'}},
                     {'statistic': 'p', 'comparison': '<', 'value': {'decimal': '0.05'}, 'test': 'chi-squared'},
                     {'state': 'unreported'}):
            self.assertEqual(errors(submission(envelope={'assertion': {'test': test}})), [], test)
        for test in ({'comparison': '<=', 'value': {'decimal': '0.05'}}, {'comparison': '='},
                     {'comparison': '=', 'value': {'decimal': '0.05'}, 'note': 'two-sided'}):
            with self.subTest(test):
                self.assertTrue(errors(submission(envelope={'assertion': {'test': test}})))

    def test_scope_quantities_type_each_dose_duration_and_age(self):
        quantities = [{'kind': 'age', 'low': number('6'), 'high': number('16'), 'unit': 'years'},
                      {'kind': 'age', 'statistic': 'mean', 'value': number('43.5'), 'unit': 'years'},
                      {'kind': 'dose', 'subject': 'inulin', 'value': number('900'), 'unit': 'mg'},
                      {'kind': 'duration', 'subject': 'synbiotic', 'value': number('14'), 'unit': 'days'},
                      {'kind': 'duration', 'low': number('4'), 'high': {'state': 'unreported'}, 'unit': 'weeks'}]
        scope = {'observed': {'quantities': quantities}, 'asserted': {'quantities': quantities[:1]}}
        self.assertEqual(errors(submission(envelope={'scope': scope})), [])
        wrong = {'no unit': {'kind': 'age', 'value': number('6')},
                 'a value and a range': {'kind': 'age', 'value': number('6'), 'low': number('6'), 'high': number('16'), 'unit': 'years'},
                 'half a range': {'kind': 'age', 'low': number('6'), 'unit': 'years'},
                 'another kind': {'kind': 'weight', 'value': number('70'), 'unit': 'kg'},
                 'a number as text': {'kind': 'dose', 'value': '900', 'unit': 'mg'}}
        for name, quantity in wrong.items():
            with self.subTest(name):
                self.assertTrue(errors(submission(envelope={'scope': {'observed': {'quantities': [quantity]}}})))
        self.assertTrue(errors(submission(envelope={'scope': {'observed': {'quantities': []}}})))

    def test_a_sample_size_is_a_whole_count_in_total_or_per_analysis_population(self):
        quantities = [{'kind': 'sample_size', 'value': number('76'), 'unit': 'patients'},
                      {'kind': 'sample_size', 'value': number('38'), 'unit': 'patients', 'analysis_population': 'intention_to_treat'},
                      {'kind': 'sample_size', 'value': number('24'), 'unit': 'patients', 'analysis_population': 'per_protocol'},
                      {'kind': 'sample_size', 'value': number('20'), 'unit': 'patients', 'analysis_population': {'other': 'safety set'}},
                      {'kind': 'sample_size', 'value': {'state': 'unreported'}, 'unit': 'children'}]
        self.assertEqual(errors(submission(envelope={'scope': {'asserted': {'quantities': quantities}}})), [])
        wrong = {'a fraction of a person': {'kind': 'sample_size', 'value': number('76.5'), 'unit': 'patients'},
                 'a range': {'kind': 'sample_size', 'low': number('70'), 'high': number('80'), 'unit': 'patients'},
                 'a population on a dose': {'kind': 'dose', 'value': number('900'), 'unit': 'mg',
                                            'analysis_population': 'per_protocol'},
                 'an unnamed population': {'kind': 'sample_size', 'value': number('24'), 'unit': 'patients',
                                           'analysis_population': 'completers'}}
        for name, quantity in wrong.items():
            with self.subTest(name):
                self.assertTrue(errors(submission(envelope={'scope': {'asserted': {'quantities': [quantity]}}})))

    def test_an_outcome_time_point_is_typed_text_or_unstated(self):
        typed = {'value': {'decimal': '6'}, 'unit': 'week', 'from': 'start_of_treatment'}
        for time_point in (typed, '12 weeks', {'state': 'unreported'},
                           {**typed, 'from': {'other': 'first dose of the synbiotic'}},
                           {'value': {'state': 'unknown'}, 'unit': 'month', 'from': {'state': 'unreported'}}):
            with self.subTest(time_point=time_point):
                self.assertEqual(errors(submission(envelope={'outcome': {'name': 'eradication', 'time_point': time_point}})), [])
        wrong = {'a unit outside the list': {**typed, 'unit': 'fortnight'},
                 'a start outside the list': {**typed, 'from': 'baseline visit'},
                 'a value as a number': {**typed, 'value': 6},
                 'a missing start': {'value': {'decimal': '6'}, 'unit': 'week'},
                 'an unknown part': {**typed, 'label': 'week 6'}}
        for name, time_point in wrong.items():
            with self.subTest(name):
                self.assertTrue(errors(submission(envelope={'outcome': {'name': 'eradication', 'time_point': time_point}})))

    def test_unknown_envelope_fields_are_rejected(self):
        self.assertTrue(errors(submission(envelope={'confidence': 'high'})))
        self.assertTrue(errors(submission(envelope={'outcome': {'units': 'mg'}})))


def study():
    return {
        'id': 'nct:NCT01234567',
        'identifiers': {
            'registrations': ['nct:NCT01234567', 'euctr:2015-001234-56'],
            'reports': [
                {'main': True, 'doi': 'doi:10.1000/example.1', 'openalex': 'openalex:W2741809807',
                 'pmid': 'pmid:31043290', 'source_ids': ['s1']},
                {'main': False, 'pmid': 'pmid:32000001'},
            ],
        },
        'design': {'type': 'randomised controlled trial', 'population': 'adults with type 2 diabetes',
                   'sample_size': 412, 'groups': [{'name': 'drug A', 'size': 206}, {'name': 'placebo', 'size': {'state': 'unreported'}}],
                   'controls': 'placebo', 'procedures': {'state': 'unreported'}, 'analysis': 'ANCOVA',
                   'funding': {'state': 'unknown'}},
        'sharing': [{'study_id': 'doi:10.1000/example.2', 'shares': 'participants',
                     'outcomes': [{'outcome': {'name': 'HbA1c', 'time_point': '12 weeks'},
                                   'shared': 40, 'size': 400, 'other_size': 100,
                                   'analysis_population': 'intention_to_treat'},
                                  {'outcome': {'name': 'HbA1c', 'time_point': '24 weeks', 'measurement': 'laboratory assay'},
                                   'shared': {'state': 'unknown'},
                                   'size': 380, 'other_size': 95,
                                   'analysis_population': 'per_protocol'}]}],
    }


class StudyRecordTests(unittest.TestCase):
    def test_earlier_versions_reject_study_records(self):
        for version in ('1.0', '1.1', '1.2', '1.3'):
            p = contribution()
            p['schema_version'] = version
            p['studies'] = [study()]
            with self.subTest(version=version), self.assertRaises(Invalid):
                validate_state(state_for(p), ROOT)
            p.pop('studies')
            self.assertEqual(errors(p), [])

    def test_a_study_record_is_valid(self):
        p = submission(envelope={'design': {'study_ids': ['nct:NCT01234567']}})
        p['studies'] = [study()]
        self.assertEqual(errors(p), [])

    def test_a_minimal_study_record_lists_its_identifiers(self):
        p = submission()
        p['studies'] = [{'id': 'doi:10.1000/example.1',
                         'identifiers': {'registrations': [], 'reports': [{'main': True, 'doi': 'doi:10.1000/example.1'}]}}]
        self.assertEqual(errors(p), [])
        p['studies'][0].pop('identifiers')
        self.assertTrue(errors(p))

    def test_a_study_record_has_at_least_one_identifier(self):
        p = submission()
        p['studies'] = [{'id': 'doi:10.1000/example.1', 'identifiers': {'registrations': [], 'reports': []}}]
        self.assertTrue(errors(p))
        p['studies'] = [{'id': 'nct:NCT01234567', 'identifiers': {'registrations': ['nct:NCT01234567'], 'reports': []}}]
        self.assertEqual(errors(p), [])

    def test_keys_are_prefixed_identifiers_used_as_given(self):
        for key in ('NCT01234567', 'S-1', 'Nct:NCT01234567', 'doi:10.1000/x y', 'pmid:abc'):
            p = submission()
            p['studies'] = [dict(study(), id=key)]
            with self.subTest(key=key):
                self.assertTrue(errors(p))

    def test_each_report_carries_a_published_identifier(self):
        p = submission()
        record = study()
        record['identifiers']['reports'].append({'main': False, 'source_ids': ['s1']})
        p['studies'] = [record]
        self.assertTrue(errors(p))
        record['identifiers']['reports'][-1]['doi'] = 'nct:NCT01234567'
        self.assertTrue(errors(p))

    def test_a_study_and_its_groups_and_shared_outcomes_are_listed_once(self):
        p = submission()
        p['studies'] = [study(), study()]
        self.assertTrue(errors(p))
        for duplicate in ('groups', 'outcomes'):
            record = study()
            listed = record['design']['groups'] if duplicate == 'groups' else record['sharing'][0]['outcomes']
            listed.append(dict(listed[0]))
            p['studies'] = [record]
            with self.subTest(duplicate=duplicate):
                self.assertTrue(errors(p))

    def test_a_study_with_reports_names_a_main_report(self):
        p = submission()
        record = study()
        for report in record['identifiers']['reports']:
            report['main'] = False
        p['studies'] = [record]
        self.assertTrue(errors(p))
        record = study()
        record['identifiers']['reports'] = []
        p['studies'] = [record]
        self.assertEqual(errors(p), [])

    def test_sharing_records_counts_and_both_sizes_for_each_outcome(self):
        p = submission()
        record = study()
        p['studies'] = [record]
        record['sharing'][0]['outcomes'][0].pop('other_size')
        self.assertTrue(errors(p))
        record = study()
        record['sharing'][0]['outcomes'][0]['shared'] = -1
        p['studies'] = [record]
        self.assertTrue(errors(p))
        record = study()
        record['sharing'][0]['shares'] = 'authors'
        p['studies'] = [record]
        self.assertTrue(errors(p))
        record['sharing'][0]['shares'] = {'state': 'unknown'}
        self.assertEqual(errors(p), [])

    def test_each_shared_count_names_its_analysis_population(self):
        record = study()
        del record['sharing'][0]['outcomes'][0]['analysis_population']
        self.assertTrue(errors(dict(submission(), studies=[record])))
        for population in ('per_protocol', {'other': 'safety set'}, {'state': 'unreported'}):
            with self.subTest(population=population):
                record['sharing'][0]['outcomes'][0]['analysis_population'] = population
                self.assertEqual(errors(dict(submission(), studies=[record])), [])

    def test_sharing_names_each_outcome_with_its_time_point(self):
        p = submission()
        record = study()
        p['studies'] = [record]
        record['sharing'][0]['outcomes'][0]['outcome'] = {'name': 'HbA1c', 'time_point': {'state': 'not_applicable'}}
        self.assertEqual(errors(p), [])
        record['sharing'][0]['outcomes'][0]['outcome'] = {
            'name': 'HbA1c', 'time_point': {'value': {'decimal': '12'}, 'unit': 'week', 'from': 'randomization'}}
        self.assertEqual(errors(p), [])
        for outcome in ('HbA1c at 12 weeks', {'name': 'HbA1c'}, {'time_point': '12 weeks'},
                        {'name': 'HbA1c', 'time_point': '12 weeks', 'unit': '%'}):
            record['sharing'][0]['outcomes'][0]['outcome'] = outcome
            with self.subTest(outcome=outcome):
                self.assertTrue(errors(p))
        record = study()
        record['sharing'][0]['outcomes'][0]['size'] = '400'
        p['studies'] = [record]
        self.assertTrue(errors(p))


class EditionTests(unittest.TestCase):
    def test_earlier_versions_reject_editions(self):
        for version in ('1.0', '1.1', '1.2', '1.3'):
            p = contribution()
            p['schema_version'] = version
            p['edition'] = {'number': 1, 'replaces_sha256': None}
            with self.subTest(version=version), self.assertRaises(Invalid):
                validate_state(state_for(p), ROOT)
            p.pop('edition')
            self.assertEqual(errors(p), [])

    def test_the_first_edition_replaces_nothing(self):
        p = submission()
        p['edition'] = {'number': 1, 'replaces_sha256': None}
        self.assertEqual(errors(p), [])
        p['edition']['replaces_sha256'] = digest(contribution())
        self.assertTrue(errors(p))

    def test_a_later_edition_names_the_digest_of_the_one_it_replaces(self):
        first = submission()
        first['edition'] = {'number': 1, 'replaces_sha256': None}
        second = copy.deepcopy(first)
        second['edition'] = {'number': 2, 'replaces_sha256': digest(first)}
        self.assertEqual(errors(second), [])
        for wrong in (None, digest(first).upper(), digest(first)[:63], digest(first) + '\n'):
            with self.subTest(wrong=wrong):
                second['edition']['replaces_sha256'] = wrong
                self.assertTrue(errors(second))

    def test_edition_numbers_are_positive_integers_and_nothing_else(self):
        for edition in ({'number': 0, 'replaces_sha256': None}, {'number': '2', 'replaces_sha256': '0' * 64},
                        {'number': 2}, {'number': 2, 'replaces_sha256': '0' * 64, 'run': 'RUN-x'}):
            p = submission()
            p['edition'] = edition
            with self.subTest(edition=edition):
                self.assertTrue(errors(p))


if __name__ == '__main__':
    unittest.main()


class IntegrationReaderTests(unittest.TestCase):
    def test_the_github_integration_reads_every_submission_schema(self):
        reader = ROOT / 'skills/resolvent/integrations/github/overlay/.github/resolvent/schema_subset.py'
        spec = importlib.util.spec_from_file_location('schema_subset', reader)
        subset = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(subset)
        for path in ('docs/schemas/submission.schema.json', 'skills/resolvent/references/submission.schema.json'):
            with self.subTest(path=path):
                subset.inspect_schema(json.loads((ROOT / path).read_text()))
