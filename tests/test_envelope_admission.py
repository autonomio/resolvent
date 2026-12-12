from __future__ import annotations

import copy
import unittest

from test_claim_envelope import envelope, study, submission
from test_model import PROTOCOL_1_4 as ROOT, admitted, contribution, decisions, state_for

from scripts.model import Invalid, validate_state
from scripts.studies import identifier_keys, registry_order
from scripts.world_control import plan_admission

STATEMENT = 'HbA1c fell by -0.50 percentage points against placebo.'


def enveloped(token='1' * 32, **changes):
    found = envelope()
    found['design'] = {'study_ids': ['nct:NCT01234567']}
    found['assertion']['value']['number']['span'] = {'start': STATEMENT.index('-0.50'), 'end': STATEMENT.index('-0.50') + 5,
                                                     'text': '-0.50'}
    found.update(changes)
    p = submission(statement=STATEMENT, envelope=found)
    p['id'] = 'RUN-' + token
    p['studies'] = [study()]
    return p


def records(state, family):
    return [v for k, v in state.items() if k.startswith(family + '/')]


def admit(state, p, decided=None):
    state.update(state_for(p))
    state.update(plan_admission(state, p['id'], decided or decisions(p), ROOT))
    return state


class EnvelopeAdmissionTests(unittest.TestCase):
    def test_an_envelope_and_its_study_record_reach_the_canonical_model(self):
        s = admitted(enveloped())
        counts = validate_state(s, ROOT, True)
        self.assertEqual((counts['claims'], counts['studies']), (1, 1))
        [claim], [record], [evidence], [source] = (records(s, f) for f in ('claims', 'studies', 'evidence', 'sources'))
        self.assertEqual(claim['envelope']['design']['study_ids'], [record['id']])
        self.assertTrue(record['id'].startswith('T-'))
        self.assertEqual(claim['envelope']['provenance']['evidence_ids'], [evidence['id']])
        self.assertEqual(claim['envelope']['provenance']['source_ids'], [source['id']])
        self.assertEqual(claim['envelope']['assessments'][0]['study_id'], record['id'])
        self.assertEqual(claim['envelope']['outcome'], envelope()['outcome'])
        self.assertEqual(record['key'], 'euctr:2015-001234-56')
        self.assertEqual(record['aliases'], ['nct:NCT01234567', 'doi:10.1000/example.1', 'openalex:W2741809807',
                                             'pmid:31043290', 'pmid:32000001'])
        self.assertEqual(record['records'], [{'submission_id': 'RUN-' + '1' * 32, 'edition': 1, 'study': study()}])
        self.assertEqual(s['input-artefacts/RUN-' + '1' * 32 + '.json']['claims'][0]['envelope']['design']['study_ids'],
                         ['nct:NCT01234567'])

    def test_canonical_envelopes_and_study_records_are_checked(self):
        def dangling(s, claim, record):
            claim['envelope']['design']['study_ids'] = ['T-' + '0' * 32]

        def foreign_evidence(s, claim, record):
            claim['envelope']['provenance']['evidence_ids'] = ['E-' + '0' * 32]

        def reordered_key(s, claim, record):
            record['key'], record['aliases'] = 'pmid:12345678', [record['key'], *record['aliases']]

        def shared_alias(s, claim, record):
            twin = dict(copy.deepcopy(record), id='T-' + '0' * 32)
            s[f"studies/{twin['id']}.yaml"] = twin

        for message, change in (('unknown study record', dangling), ('does not use', foreign_evidence),
                                ('also resolves', shared_alias),
                                ('not its records\' identifiers in registry order', reordered_key)):
            s = admitted(enveloped())
            [claim], [record] = records(s, 'claims'), records(s, 'studies')
            change(s, claim, record)
            with self.subTest(message), self.assertRaisesRegex(Invalid, message):
                validate_state(s, ROOT, True)

    def test_a_claim_without_an_envelope_still_admits_under_1_4(self):
        p = submission()
        self.assertEqual(validate_state(admitted(p), ROOT, True)['claims'], 1)
        self.assertNotIn('envelope', records(admitted(p), 'claims')[0])

    def test_a_span_must_hold_its_text_and_the_decimals_digits(self):
        for span, decimal in (({'start': 0, 'end': 5, 'text': '-0.50'}, '-0.50'),
                              ({'start': STATEMENT.index('-0.50'), 'end': STATEMENT.index('-0.50') + 5, 'text': '-0.50'}, '-0.05'),
                              ({'start': STATEMENT.index('-0.50'), 'end': len(STATEMENT) + 3, 'text': '-0.50'}, '-0.50')):
            p = enveloped()
            p['claims'][0]['envelope']['assertion']['value']['number'] = {'decimal': decimal, 'span': span}
            with self.subTest(span=span, decimal=decimal), self.assertRaisesRegex(Invalid, 'span'):
                validate_state(state_for(p), ROOT)

    def test_sample_sizes_are_unique_within_each_scope_subject_unit_and_population(self):
        total = {'kind': 'sample_size', 'unit': 'patients', 'value': {'decimal': '10'}}
        per_protocol = dict(total, analysis_population='per_protocol')
        sizes = [total, per_protocol, dict(total, unit='children'), dict(total, subject='Control'),
                 dict(total, analysis_population='intention_to_treat'),
                 dict(total, analysis_population={'other': 'safety'}),
                 dict(total, analysis_population={'state': 'unknown', 'note': 'Not specified.'})]
        scope = {part: {'quantities': copy.deepcopy(sizes)} for part in ('observed', 'asserted')}
        admit({}, enveloped(scope=scope))
        for part in scope:
            for sample in sizes:
                with self.subTest(part=part, sample=sample):
                    duplicate = copy.deepcopy(scope)
                    extra = dict(sample, value={'decimal': '20'})
                    population = extra.get('analysis_population')
                    if isinstance(population, dict) and 'state' in population:
                        extra['analysis_population'] = {'state': 'unknown', 'note': 'Unclear.'}
                    duplicate[part]['quantities'].append(extra)
                    with self.assertRaisesRegex(Invalid, 'duplicate sample size'):
                        admit({}, enveloped(scope=duplicate))

    def test_a_binary_group_has_no_more_events_than_its_total(self):
        def compared(events):
            p = enveloped()
            p['claims'][0]['envelope']['assertion']['value'] = {
                'type': 'group_comparison', 'outcome_kind': 'binary',
                'groups': [{'role': {'state': 'unknown'}, 'events': {'decimal': events}, 'total': {'decimal': '20'}},
                           {'role': 'comparator', 'events': {'decimal': '19'}, 'total': {'state': 'unreported'}}]}
            return p
        validate_state(state_for(compared('20')), ROOT)
        with self.assertRaisesRegex(Invalid, 'group 1 has 21 events of 20'):
            validate_state(state_for(compared('21')), ROOT)

    def test_an_envelopes_numbers_keep_their_order_bounds_and_signs(self):
        def number(value):
            return {'decimal': value}

        def uncertainty(found):
            return lambda e: e['assertion'].update(uncertainty=found)

        def value(found):
            return lambda e: e['assertion'].update(value=found)

        def quantity(found):
            return lambda e: e['scope']['asserted'].update(quantities=[{'kind': 'dose', 'unit': 'mg', **found}])

        def groups(scale, first, second=None):
            return value({'type': 'group_comparison', 'outcome_kind': 'binary', 'proportion_scale': scale,
                          'groups': [{'role': 'intervention', 'name': 'drug A', **first},
                                     {'role': 'comparator', 'name': 'placebo', **(second or {})}]})

        cases = (
            ('its low -0.28 is above its high -0.72',
             uncertainty({'kind': 'confidence_interval', 'level': '95', 'low': number('-0.28'), 'high': number('-0.72')})),
            ('its low 3 is above its high 1',
             uncertainty({'kind': 'interquartile_range', 'low': number('3'), 'high': number('1')})),
            ('its minimum 9 is above its maximum 2',
             uncertainty({'kind': 'range', 'minimum': number('9'), 'maximum': number('2')})),
            ('a confidence level of 0 is outside 0 to 100',
             uncertainty({'kind': 'confidence_interval', 'level': '0', 'low': number('-1'), 'high': number('1')})),
            ('a confidence level of 101 is outside 0 to 100',
             uncertainty({'kind': 'confidence_interval', 'level': '101', 'low': number('-1'), 'high': number('1')})),
            ('a standard deviation is negative', uncertainty({'kind': 'standard_deviation', 'number': number('-1')})),
            ('its low 2 is above its high 1', value({'type': 'interval', 'low': number('2'), 'high': number('1')})),
            ('a dose is negative', quantity({'value': number('-5')})),
            ('its low 10 is above its high 5', quantity({'low': number('10'), 'high': number('5')})),
            ('group 1 has a negative total', groups('fraction', {'total': number('-4')})),
            ('group 1 has a proportion outside its fraction scale', groups('fraction', {'proportion': number('1.2')})),
            ('group 2 has a proportion outside its percent scale', groups('percent', {}, {'proportion': number('120')})),
            ('Duplicate entries in .*group comparison names',
             value({'type': 'group_comparison', 'outcome_kind': 'continuous',
                    'groups': [{'role': 'intervention', 'name': 'arm'}, {'role': 'comparator', 'name': 'arm'}]})),
        )
        for message, change in cases:
            with self.subTest(message):
                p = enveloped()
                change(p['claims'][0]['envelope'])
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(state_for(p), ROOT)
        p = enveloped()
        groups('percent', {'proportion': number('100'), 'total': number('0')})(p['claims'][0]['envelope'])
        quantity({'low': number('0'), 'high': number('0')})(p['claims'][0]['envelope'])
        validate_state(state_for(p), ROOT)
        s = admitted(enveloped())
        [claim] = records(s, 'claims')
        claim['envelope']['assertion']['uncertainty']['low'] = number('1')
        with self.assertRaisesRegex(Invalid, 'its low 1 is above its high -0.28'):
            validate_state(s, ROOT, True)

    def test_a_studys_design_groups_have_distinct_names(self):
        p = enveloped()
        p['studies'][0]['design']['groups'][1]['name'] = 'drug A'
        with self.assertRaisesRegex(Invalid, 'design group names'):
            validate_state(state_for(p), ROOT)

    def test_a_study_record_holds_each_runs_study_to_the_rules_of_a_sent_study(self):
        s = admitted(enveloped())
        [record] = records(s, 'studies')
        record['records'][0]['study']['design']['groups'][1]['name'] = 'drug A'
        with self.assertRaisesRegex(Invalid, 'design group names'):
            validate_state(s, ROOT, True)

    def test_a_study_records_runs_and_matches_are_studies_those_editions_sent(self):
        s = admitted(enveloped())
        s.update(state_for(enveloped(token='2' * 32)))
        other = s['input-artefacts/RUN-' + '2' * 32 + '.json']
        s.update(plan_admission(s, other['id'], decisions(other), ROOT))
        validate_state(s, ROOT, True)
        [record] = records(s, 'studies')
        self.assertEqual(len(record['matches']), 1)
        for change in (lambda r: r['matches'][0].update(basis=['pmid:99999999']),
                       lambda r: r['matches'][0].update(study_key='pmid:99999999'),
                       lambda r: r['records'][0]['study']['design'].update(analysis='per protocol')):
            changed = copy.deepcopy(s)
            [found] = records(changed, 'studies')
            change(found)
            with self.subTest(), self.assertRaisesRegex(Invalid, 'did not send'):
                validate_state(changed, ROOT, True)

    def test_a_study_record_names_runs_at_editions_they_reached(self):
        for field in ('records', 'matches'):
            with self.subTest(field):
                s = admitted(enveloped())
                [record] = records(s, 'studies')
                entry = {'submission_id': record['records'][0]['submission_id'], 'edition': 2}
                if field == 'records':
                    record['records'][0]['edition'] = 2
                else:
                    record['matches'].append({**entry, 'study_key': record['key'], 'basis': [record['key']]})
                with self.assertRaisesRegex(Invalid, 'names edition 2 of RUN-[0-9a-f]{32}, which it has not reached'):
                    validate_state(s, ROOT, True)

    def test_a_span_writes_the_decimals_sign_and_point(self):
        for written, decimal, valid in (('-0.50', '-0.50', True), ('\u22120.50', '-0.50', True), ('1,000', '1000', True),
                                        ('1,200,300.50', '1200300.50', True), ('12,3456', '123456', False),
                                        ('4 120', '4120', False), ('1234,567', '1234567', False),
                                        ('1.2,345', '1.2345', False), ('1,234\u2009567', '1234567', False),
                                        ('−4\u202f120', '-4120', True), ('4\u00a0120', '4120', True),
                                        ('4\u2009120', '4120', True), ('+3', '3', True), ('-0.50', '0.50', False), ('0.50', '-0.50', False),
                                        ('+-0.50', '-0.50', False), ('+−0.50', '-0.50', False),
                                        ('++3', '3', False), ('+-1,000', '-1000', False), ('+1,000', '1000', True),
                                        ('+-5e2', '-500', False), ('15', '1.5', False), ('0.5', '0.50', False)):
            with self.subTest(written=written, decimal=decimal):
                p = enveloped()
                statement = f'The change was {written} units.'
                p['claims'][0]['statement'] = statement
                p['claims'][0]['envelope']['assertion']['value']['number'] = {
                    'decimal': decimal, 'span': {'start': 15, 'end': 15 + len(written), 'text': written}}
                if valid:
                    validate_state(state_for(p), ROOT)
                else:
                    with self.assertRaisesRegex(Invalid, 'does not write'):
                        validate_state(state_for(p), ROOT)

    def test_a_span_counts_code_points(self):
        p = enveloped()
        statement = 'Δ HbA1c 😀 fell by 0.5.'
        p['claims'][0]['statement'] = statement
        p['claims'][0]['envelope']['assertion']['value']['number'] = {
            'decimal': '0.5', 'span': {'start': 18, 'end': 21, 'text': '0.5'}}
        self.assertEqual(statement[18:21], '0.5')
        validate_state(state_for(p), ROOT)

    def test_a_span_ties_a_typed_time_point_to_the_statement(self):
        p = enveloped()
        statement = 'HbA1c fell by -0.50 percentage points against placebo at week 6.'
        p['claims'][0]['statement'] = statement
        p['claims'][0]['envelope']['outcome']['time_point'] = {
            'value': {'decimal': '6', 'span': {'start': statement.index('6.'), 'end': statement.index('6.') + 1, 'text': '6'}},
            'unit': 'week', 'from': 'randomization'}
        validate_state(state_for(p), ROOT)
        p['claims'][0]['envelope']['outcome']['time_point']['value']['decimal'] = '8'
        with self.assertRaisesRegex(Invalid, 'does not write'):
            validate_state(state_for(p), ROOT)

    def test_a_span_may_write_its_number_with_a_power_of_ten(self):
        for written, decimal in (('5 × 10^9', '5000000000'), ('5×10⁹', '5000000000'), ('2.5e3', '2500'),
                                 ('1.5 × 10^-3', '0.0015'), ('\u22125 × 10^9', '-5000000000'), ('+2e2', '200')):
            with self.subTest(written=written):
                p = enveloped()
                statement = f'The dose was {written} CFU.'
                p['claims'][0]['statement'] = statement
                p['claims'][0]['envelope']['assertion']['value']['number'] = {
                    'decimal': decimal, 'span': {'start': 13, 'end': 13 + len(written), 'text': written}}
                validate_state(state_for(p), ROOT)
        for written, decimal in (('5 × 10^9', '500000000'), ('5 × 10^9', '59'), ('5 * 10^9', '5000000000')):
            with self.subTest(written=written, decimal=decimal), self.assertRaisesRegex(Invalid, 'does not write'):
                p = enveloped()
                p['claims'][0]['statement'] = f'The dose was {written} CFU.'
                p['claims'][0]['envelope']['assertion']['value']['number'] = {
                    'decimal': decimal, 'span': {'start': 13, 'end': 13 + len(written), 'text': written}}
                validate_state(state_for(p), ROOT)

    def test_references_must_resolve_within_the_contribution(self):
        cases = {
            'study without a study record': lambda e: e['design']['study_ids'].append('doi:10.1000/example.2'),
            'evidence the claim does not use': lambda e: e['provenance']['evidence_ids'].append('e9'),
            'unknown source': lambda e: e['provenance']['source_ids'].append('s9'),
            'outside design': lambda e: e['assessments'][0].update(study_id='pmid:31043290'),
        }
        for message, change in cases.items():
            p = enveloped()
            change(p['claims'][0]['envelope'])
            with self.subTest(message), self.assertRaisesRegex(Invalid, message):
                validate_state(state_for(p), ROOT)

    def test_every_assessment_uses_the_study_id_in_the_design(self):
        for kind in ('certainty', 'missing_results_bias'):
            p = enveloped()
            assessment = p['claims'][0]['envelope']['assessments'][1]
            for key in ('nct:NCT09999999', 'pmid:31043290'):
                assessment.update(kind=kind, study_id=key)
                with self.subTest(kind=kind, key=key), self.assertRaisesRegex(Invalid, 'outside design'):
                    validate_state(state_for(p), ROOT)
            assessment['study_id'] = p['studies'][0]['id']
            state = admitted(p)
            claim, = records(state, 'claims')
            self.assertEqual(claim['envelope']['assessments'][1]['study_id'], records(state, 'studies')[0]['id'])

    def test_a_study_cannot_share_with_its_own_key_or_alias(self):
        for key in identifier_keys(study()):
            p = enveloped()
            p['studies'][0]['sharing'][0]['study_id'] = key
            with self.subTest(key=key), self.assertRaisesRegex(Invalid, 'share with itself'):
                validate_state(state_for(p), ROOT)

    def test_an_outcome_can_repeat_for_another_population_but_not_another_count(self):
        p = enveloped()
        outcomes = p['studies'][0]['sharing'][0]['outcomes']
        outcomes.append({**outcomes[0], 'shared': 41})
        with self.assertRaisesRegex(Invalid, 'duplicate shared outcome'):
            validate_state(state_for(p), ROOT)
        outcomes[-1]['analysis_population'] = 'per_protocol'
        validate_state(state_for(p), ROOT)

    def test_a_shared_count_cannot_exceed_even_one_known_size(self):
        for unknown in ('size', 'other_size'):
            p = enveloped()
            entry = p['studies'][0]['sharing'][0]['outcomes'][0]
            entry.update(shared=11, size=10, other_size=10)
            entry[unknown] = {'state': 'unknown'}
            with self.subTest(unknown), self.assertRaisesRegex(Invalid, 'exceeds'):
                validate_state(state_for(p), ROOT)

    def test_study_records_are_checked_beyond_their_shape(self):
        def second_main(r):
            r['identifiers']['reports'][1]['main'] = True

        def shared_identifier(p):
            p['studies'].append({'id': 'pmid:32000001', 'identifiers': {'registrations': [], 'reports': [
                {'main': True, 'pmid': 'pmid:32000001'}]}})

        def oversized(r):
            r['sharing'][0]['outcomes'][0]['shared'] = 101

        cases = {
            'one of its identifiers': lambda p: p['studies'][0].update(id='nct:NCT09999999'),
            'one main report': lambda p: second_main(p['studies'][0]),
            'unknown source': lambda p: p['studies'][0]['identifiers']['reports'][0].update(source_ids=['s9']),
            'shares identifier': shared_identifier,
            'exceeds': lambda p: oversized(p['studies'][0]),
        }
        for message, change in cases.items():
            p = enveloped()
            change(p)
            with self.subTest(message), self.assertRaisesRegex(Invalid, message):
                validate_state(state_for(p), ROOT)
        p = enveloped()
        p['studies'][0]['sharing'][0]['outcomes'][0]['shared'] = 100
        validate_state(state_for(p), ROOT)

    def test_a_merge_gives_an_envelope_only_to_a_claim_without_one(self):
        first = contribution()
        first['schema_version'] = '1.4'
        first['claims'][0]['statement'] = STATEMENT
        s = admitted(first)
        [target] = records(s, 'claims')
        admit(s, enveloped('2' * 32))
        self.assertEqual(validate_state(s, ROOT, True)['claims'], 1)
        [merged] = records(s, 'claims')
        self.assertEqual(merged['id'], target['id'])
        self.assertEqual(merged['envelope']['design']['study_ids'], [records(s, 'studies')[0]['id']])

    def test_a_different_envelope_never_joins_an_existing_one(self):
        s = admitted(enveloped())
        [target] = records(s, 'claims')
        other = enveloped('2' * 32)
        other['claims'][0]['envelope']['outcome']['time_point'] = '24 weeks'
        other['studies'] = [{'id': 'nct:NCT07654321', 'identifiers': {'registrations': ['nct:NCT07654321'], 'reports': []}}]
        other['claims'][0]['envelope']['design']['study_ids'] = ['nct:NCT07654321']
        other['claims'][0]['envelope']['assessments'][0]['study_id'] = 'nct:NCT07654321'
        admit(s, other)
        self.assertEqual(validate_state(s, ROOT, True)['claims'], 2)
        decided = decisions(other)
        decided['claims']['c1'] = {'action': 'merge', 'target': target['id'], 'reason': 'Synthetic merge.'}
        third = copy.deepcopy(other)
        third['id'] = 'RUN-' + '3' * 32
        with self.assertRaisesRegex(Invalid, 'envelope differs'):
            admit(s, third, decided)


def keyed_by_doi(token, registrations=()):
    p = enveloped(token)
    p['studies'] = [{'id': 'doi:10.1000/example.1', 'identifiers': {'registrations': list(registrations), 'reports': [
        {'main': True, 'doi': 'doi:10.1000/example.1', 'source_ids': ['s1']}]}}]
    p['claims'][0]['envelope']['design']['study_ids'] = ['doi:10.1000/example.1']
    p['claims'][0]['envelope']['assessments'][0]['study_id'] = 'doi:10.1000/example.1'
    return p


class StudyMatchingTests(unittest.TestCase):
    def test_registry_order_is_registrations_then_each_report_main_first(self):
        first = {'id': 'pmid:3', 'identifiers': {'registrations': ['nct:NCT2', 'isrctn:ISRCTN1'], 'reports': [
            {'main': False, 'doi': 'doi:10.1000/other', 'pmid': 'pmid:4'},
            {'main': True, 'openalex': 'openalex:W1', 'pmid': 'pmid:3'}]}}
        self.assertEqual(identifier_keys(first), ['isrctn:ISRCTN1', 'nct:NCT2', 'openalex:W1', 'pmid:3',
                                                  'doi:10.1000/other', 'pmid:4'])
        second = {'id': 'doi:10.1000/main', 'identifiers': {'registrations': [], 'reports': [
            {'main': True, 'doi': 'doi:10.1000/main', 'pmid': 'pmid:5'},
            {'main': False, 'openalex': 'openalex:W9'}]}}
        self.assertEqual(registry_order([first, second]), [
            'isrctn:ISRCTN1', 'nct:NCT2', 'openalex:W1', 'pmid:3', 'doi:10.1000/main', 'pmid:5',
            'doi:10.1000/other', 'pmid:4', 'openalex:W9'])

    def test_the_same_study_from_two_runs_is_one_record_with_a_match_log(self):
        s = admitted(enveloped())
        [first] = records(s, 'studies')
        later = enveloped('2' * 32)
        later['studies'][0]['identifiers']['reports'][1]['main'] = False
        later['studies'][0]['id'] = 'pmid:31043290'
        later['claims'][0]['envelope']['design']['study_ids'] = ['pmid:31043290']
        later['claims'][0]['envelope']['assessments'][0]['study_id'] = 'pmid:31043290'
        admit(s, later)
        self.assertEqual(validate_state(s, ROOT, True)['studies'], 1)
        [record] = records(s, 'studies')
        self.assertEqual(record['id'], first['id'])
        self.assertEqual([r['submission_id'] for r in record['records']], ['RUN-' + '1' * 32, 'RUN-' + '2' * 32])
        self.assertEqual(record['matches'], [{'submission_id': 'RUN-' + '2' * 32, 'edition': 1, 'study_key': 'pmid:31043290',
                                              'basis': [first['key'], *first['aliases']]}])
        self.assertEqual(s['input-artefacts/RUN-' + '2' * 32 + '.json']['studies'][0]['id'], 'pmid:31043290')

    def test_identical_envelopes_from_two_runs_join_one_claim(self):
        s = admit(admitted(enveloped()), enveloped('2' * 32))
        self.assertEqual(validate_state(s, ROOT, True)['claims'], 1)
        [claim] = records(s, 'claims')
        self.assertEqual(len(claim['evidence_ids']), 2)
        self.assertEqual(sorted(claim['envelope']['provenance']['evidence_ids']), claim['evidence_ids'])
        self.assertEqual(len(claim['envelope']['provenance']['source_ids']), 2)
        self.assertEqual(claim['envelope']['design']['study_ids'], [records(s, 'studies')[0]['id']])

    def test_provenance_lists_alone_do_not_split_a_claim(self):
        for first, second in ((0, 1), (1, 0)):
            runs = [enveloped(), enveloped('2' * 32)]
            runs[0]['claims'][0]['envelope']['provenance'] = {'evidence_ids': ['e1'], 'source_ids': ['s1']}
            del runs[1]['claims'][0]['envelope']['provenance']
            state = admit(admitted(runs[first]), runs[second])
            claim, = records(state, 'claims')
            self.assertEqual(len(claim['evidence_ids']), 2)
            self.assertEqual(len(claim['envelope']['provenance']['source_ids']), 1)

    def test_envelopes_differing_in_anything_but_provenance_lists_never_join(self):
        def other_study(e, p):
            p['studies'] = [{'id': 'nct:NCT07654321', 'identifiers': {'registrations': ['nct:NCT07654321'], 'reports': []}}]
            e['design']['study_ids'] = ['nct:NCT07654321']
            e['assessments'][0]['study_id'] = 'nct:NCT07654321'

        changes = {
            'study_ids': other_study,
            'unit': lambda e, p: e['outcome'].update(unit='mmol/mol'),
            'scope': lambda e, p: e['scope']['asserted'].update(population='adults'),
            'uncertainty': lambda e, p: e['assertion']['uncertainty'].update(level='90'),
            'derivation': lambda e, p: e['provenance']['derivation'].update(method='random effects'),
            'assessment': lambda e, p: e['assessments'][1].update(judgement='low'),
        }
        for part, change in changes.items():
            later = enveloped('2' * 32)
            change(later['claims'][0]['envelope'], later)
            s = admit(admitted(enveloped()), later)
            with self.subTest(part):
                self.assertEqual(validate_state(s, ROOT, True)['claims'], 2)

    def test_a_candidate_joins_a_claim_only_when_its_spans_fit_the_claims_statement(self):
        plain = enveloped()
        del plain['claims'][0]['envelope'], plain['studies']
        reworded = enveloped('2' * 32)
        statement = STATEMENT.replace('HbA1c ', 'HbA1c  ')
        reworded['claims'][0]['statement'] = statement
        reworded['claims'][0]['envelope']['assertion']['value']['number']['span'].update(
            start=statement.index('-0.50'), end=statement.index('-0.50') + 5)
        s = admit(admitted(plain), reworded)
        self.assertEqual(validate_state(s, ROOT, True)['claims'], 2)
        fitting = enveloped('3' * 32)
        s = admit(admitted(plain), fitting)
        self.assertEqual(validate_state(s, ROOT, True)['claims'], 1)
        [joined] = records(s, 'claims')
        self.assertEqual(joined['envelope']['assertion']['value']['number']['span']['text'], '-0.50')

    def test_a_canonical_envelopes_spans_hold_in_the_claims_statement(self):
        s = admitted(enveloped())
        [found] = records(s, 'claims')
        span = found['envelope']['assertion']['value']['number']['span']
        for change, message in ((lambda: span.update(start=span['start'] + 1, end=span['end'] + 1), 'does not hold'),
                                (lambda: found['envelope']['assertion']['value']['number'].update(decimal='-0.5'),
                                 'does not write')):
            changed_state = copy.deepcopy(s)
            [found] = records(changed_state, 'claims')
            span = found['envelope']['assertion']['value']['number']['span']
            change()
            with self.subTest(message), self.assertRaisesRegex(Invalid, f"{found['id']}: span .*{message}"):
                validate_state(changed_state, ROOT, True)

    def test_a_later_registration_changes_the_key_without_rewriting_a_claim(self):
        s = admitted(keyed_by_doi('1' * 32))
        [record] = records(s, 'studies')
        self.assertEqual((record['key'], record['aliases']), ('doi:10.1000/example.1', []))
        [claim] = records(s, 'claims')
        other = keyed_by_doi('2' * 32, ['nct:NCT01234567'])
        other['claims'][0]['envelope']['outcome']['time_point'] = '24 weeks'
        admit(s, other)
        self.assertEqual(validate_state(s, ROOT, True)['studies'], 1)
        [record] = records(s, 'studies')
        self.assertEqual((record['key'], record['aliases']), ('nct:NCT01234567', ['doi:10.1000/example.1']))
        self.assertEqual(s[f"claims/{claim['id']}.yaml"], claim)
        self.assertEqual({c['envelope']['design']['study_ids'][0] for c in records(s, 'claims')}, {record['id']})

    def test_a_record_bridging_two_studies_goes_to_a_person(self):
        s = admitted(keyed_by_doi('1' * 32))
        second = keyed_by_doi('2' * 32)
        second['studies'][0] = {'id': 'nct:NCT07654321', 'identifiers': {'registrations': ['nct:NCT07654321'], 'reports': []}}
        second['claims'][0]['envelope']['design']['study_ids'] = ['nct:NCT07654321']
        second['claims'][0]['envelope']['assessments'][0]['study_id'] = 'nct:NCT07654321'
        admit(s, second)
        bridge = keyed_by_doi('3' * 32, ['nct:NCT07654321'])
        with self.assertRaisesRegex(Invalid, 'a person decides'):
            admit(s, bridge)


if __name__ == '__main__':
    unittest.main()
