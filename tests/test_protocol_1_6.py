"""Protocol 1.6: an outcome's scale range, a confidence level's span, reported values and the span forms a statement
commonly writes."""
from __future__ import annotations

import copy
import json
import unittest

from test_claim_envelope import SCHEMA, envelope, errors, submission
from test_editions import admit, claim, following
from test_envelope_admission import enveloped, records
from test_model import ROOT, state_for
from test_protocol_1_5 import assertion, compared, estimate, spanned, stated

from scripts.editions import difference
from scripts.model import Invalid, keeps_editions, validate_state

TEXT = ('Pain on a 0–10 visual analogue scale or a 0–100 scale fell by 1.20 points (95% CI 0.40 to 2.00) at 24 '
        'hours, P = .107.')


def at(text: str, decimal: str | None = None, after: str = '') -> dict:
    start = TEXT.index(text, TEXT.index(after) + len(after) if after else 0)
    return {'decimal': decimal or text, 'span': {'start': start, 'end': start + len(text), 'text': text}}


def scale(low: str, high: str, name: str | None = None) -> dict:
    found = {'low': at(low, after=TEXT[:TEXT.index(f'{low}–{high}')]), 'high': at(high, after=f'{low}–')}
    return dict(found, name=name) if name else found


def told(version: str = '1.6', token: str = '1' * 32, scales: list | None = None, **assertion_fields) -> dict:
    p = enveloped(token)
    p['schema_version'] = version
    claim = p['claims'][0]
    claim['statement'] = TEXT
    found = {'relation': 'causal', 'value': {'type': 'quantitative', 'number': at('1.20')},
             'uncertainty': {'kind': 'confidence_interval', 'level': '95', 'low': at('0.40'), 'high': at('2.00')}}
    found.update(assertion_fields)
    claim['envelope']['assertion'] = found
    if scales is not None:
        claim['envelope']['outcome']['scale'] = scales
    return p


class VersionTests(unittest.TestCase):
    def test_the_canonical_claim_schema_mirrors_each_definition_1_6_extends(self):
        claims = json.loads((ROOT / 'docs/schemas/claims.schema.json').read_bytes())
        for name in ('outcome', 'statistical_uncertainty', 'assertion_value', 'number', 'span'):
            with self.subTest(name=name):
                self.assertEqual(claims['$defs'][name], SCHEMA['$defs'][name])

    def test_a_1_5_submission_validates_unchanged_under_1_6(self):
        for p in (submission(), submission(envelope=envelope()), stated(),
                  stated(value=compared(), test={'comparison': '>', 'value': spanned('0.05')})):
            with self.subTest(p=p['claims'][0].get('envelope')):
                p['schema_version'] = '1.6'
                self.assertEqual(errors(p), [])

    def test_a_1_5_submission_admits_unchanged_under_1_6(self):
        for p in (stated(), stated(value=compared(), test={'comparison': '>', 'value': spanned('0.05')})):
            with self.subTest(p=p['claims'][0]['envelope']['assertion']):
                p['schema_version'] = '1.6'
                validate_state(state_for(p), ROOT)

    def test_1_6_keeps_editions_like_1_5(self):
        self.assertTrue(keeps_editions({'schema_version': '1.6'}))

    def test_a_1_6_edition_of_a_1_5_claim_that_changes_nothing_else_is_a_new_edition_of_the_same_claim(self):
        p = stated()
        s = admit({}, p)
        before = claim(s, p['id'], 'c1')

        def risen(q):
            q['schema_version'] = '1.6'
        admit(s, following(p, risen))
        validate_state(s, ROOT, True)
        after = claim(s, p['id'], 'c1')
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(after['edition'], {'submission_id': p['id'], 'number': 2})
        self.assertEqual(after['envelope']['assertion']['value']['estimate'], estimate())

    def test_a_1_5_edition_may_follow_a_1_6_edition(self):
        p = stated('1.6')
        s = admit({}, p)

        def fallen(q):
            q['schema_version'] = '1.5'
            q['claims'][0]['envelope']['assertion'] = assertion(value=compared())
        admit(s, following(p, fallen))
        validate_state(s, ROOT, True)
        self.assertNotIn('estimate', claim(s, p['id'], 'c1')['envelope']['assertion']['value'])


class ScaleTests(unittest.TestCase):
    def test_a_1_6_outcome_validates_with_one_scale_two_named_scales_or_none(self):
        for scales in (None, [scale('0', '10')], [scale('0', '10', 'visual analogue scale'), scale('0', '100')]):
            with self.subTest(scales=scales):
                p = told(scales=scales)
                self.assertEqual(errors(p), [])
                validate_state(state_for(p), ROOT)

    def test_a_malformed_scale_is_refused(self):
        whole = scale('0', '10')
        wrong = {
            'no low': {'high': whole['high']},
            'no high': {'low': whole['low']},
            'a low without a decimal': dict(whole, low={'span': whole['low']['span']}),
            'a high that is not a decimal': dict(whole, high={'decimal': '.10'}),
            'an unstated end': dict(whole, low={'state': 'unreported'}),
            'an empty name': dict(whole, name=''),
            'an unknown field': dict(whole, unit='points'),
        }
        for label, found in wrong.items():
            with self.subTest(label=label):
                self.assertTrue(errors(told(scales=[found])))
        self.assertTrue(errors(told(scales=[])))
        self.assertTrue(errors(told(scales=whole)))

    def test_the_same_scale_named_twice_is_refused(self):
        self.assertTrue(errors(told(scales=[scale('0', '10'), scale('0', '10')])))

    def test_the_same_scale_is_refused_though_only_one_copy_has_spans(self):
        bare = {'low': {'decimal': '0'}, 'high': {'decimal': '10'}}
        for scales in ([scale('0', '10'), bare], [bare, scale('0', '10')]):
            with self.subTest(scales=scales):
                p = told(scales=scales)
                self.assertEqual(errors(p), [])
                with self.assertRaisesRegex(Invalid, 'a scale is given twice'):
                    validate_state(state_for(p), ROOT)
        validate_state(state_for(told(scales=[scale('0', '10', 'visual analogue scale'), bare])), ROOT)

    def test_a_canonical_claim_with_a_scale_repeated_is_refused(self):
        s = admit({}, told(scales=[scale('0', '10')]))
        [found] = records(s, 'claims')
        [kept] = found['envelope']['outcome']['scale']
        found['envelope']['outcome']['scale'].append({'low': {'decimal': '0'}, 'high': kept['high']})
        with self.assertRaisesRegex(Invalid, f"{found['id']}: a scale is given twice"):
            validate_state(s, ROOT, True)

    def test_a_scale_whose_low_is_not_below_its_high_is_refused(self):
        for low, high in (('10', '0'), ('10', '10')):
            with self.subTest(low=low, high=high):
                p = told(scales=[{'low': {'decimal': low}, 'high': {'decimal': high}}])
                self.assertEqual(errors(p), [])
                with self.assertRaisesRegex(Invalid, 'does not run from a low below its high|is above its high'):
                    validate_state(state_for(p), ROOT)

    def test_a_scale_span_must_hold_and_write_its_decimal(self):
        for broken, message in ((lambda n: n.update(decimal='5'), 'does not write 5'),
                                (lambda n: n['span'].update(start=n['span']['start'] + 1, end=n['span']['end'] + 1),
                                 'does not hold')):
            with self.subTest(message=message):
                found = scale('0', '100')
                broken(found['high'])
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(state_for(told(scales=[found])), ROOT)

    def test_1_5_and_earlier_refuse_a_scale(self):
        for version in ('1.4', '1.5'):
            with self.subTest(version=version):
                self.assertTrue(errors(told(version, scales=[scale('0', '10')])))
                self.assertEqual(errors(told(version)), [])

    def test_the_canonical_claim_keeps_its_scales(self):
        scales = [scale('0', '10'), scale('0', '100')]
        s = admit({}, told(scales=scales))
        validate_state(s, ROOT, True)
        [canonical] = records(s, 'claims')
        self.assertEqual(canonical['envelope']['outcome']['scale'], scales)

    def test_an_edition_adding_a_scale_is_a_new_edition_of_the_same_claim(self):
        p = told()
        s = admit({}, p)
        before = claim(s, p['id'], 'c1')
        admit(s, following(p, lambda q: q['claims'][0]['envelope']['outcome'].update(scale=[scale('0', '10')])))
        validate_state(s, ROOT, True)
        after = claim(s, p['id'], 'c1')
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(after['envelope']['outcome']['scale'], [scale('0', '10')])
        self.assertNotIn('scale', after['history'][0]['envelope']['outcome'])


def leveled(level, version: str = '1.6') -> dict:
    return told(version, uncertainty={'kind': 'confidence_interval', 'level': level, 'low': at('0.40'),
                                      'high': at('2.00')})


class LevelSpanTests(unittest.TestCase):
    def test_a_1_6_confidence_level_validates_with_its_span_as_a_plain_decimal_or_unstated(self):
        for level in (at('95'), {'decimal': '95'}, '95', {'state': 'unreported'}):
            with self.subTest(level=level):
                p = leveled(level)
                self.assertEqual(errors(p), [])
                validate_state(state_for(p), ROOT)

    def test_a_level_number_without_a_decimal_or_with_a_malformed_one_is_refused(self):
        for level in ({'span': at('95')['span']}, {'decimal': '95%'}, {'decimal': '95', 'unit': 'percent'}):
            with self.subTest(level=level):
                self.assertTrue(errors(leveled(level)))

    def test_a_level_span_must_hold_and_write_its_decimal(self):
        for level, message in ((at('95', '90'), 'does not write 90'),
                               ({'decimal': '95', 'span': {'start': 0, 'end': 2, 'text': '95'}}, 'does not hold')):
            with self.subTest(message=message), self.assertRaisesRegex(Invalid, message):
                validate_state(state_for(leveled(level)), ROOT)

    def test_a_level_number_lies_above_0_and_at_most_100(self):
        for decimal in ('0', '150'):
            with (self.subTest(decimal=decimal),
                  self.assertRaisesRegex(Invalid, f'a confidence level of {decimal} is outside 0 to 100')):
                validate_state(state_for(leveled({'decimal': decimal})), ROOT)

    def test_1_5_and_earlier_refuse_a_level_number_and_keep_a_plain_level(self):
        for version in ('1.4', '1.5'):
            with self.subTest(version=version):
                self.assertTrue(errors(leveled(at('95'), version)))
                self.assertTrue(errors(leveled({'decimal': '95'}, version)))
                self.assertEqual(errors(leveled('95', version)), [])

    def test_the_canonical_claim_keeps_a_level_with_its_span(self):
        s = admit({}, leveled(at('95')))
        validate_state(s, ROOT, True)
        [canonical] = records(s, 'claims')
        self.assertEqual(canonical['envelope']['assertion']['uncertainty']['level'], at('95'))


REPORTED = 'Placebo vomiting in the first 4 hours was printed as 24.0%, though its count of 75/314 gives 23.9%.'


def on(text: str, decimal: str | None = None) -> dict:
    start = REPORTED.index(text)
    return {'decimal': decimal or text, 'span': {'start': start, 'end': start + len(text), 'text': text}}


def entries() -> list:
    return [{'value': on('24.0'), 'reported_in': 'table', 'unit': 'percent'},
            {'value': on('23.9'), 'reported_in': {'other': 'count 75/314'}, 'unit': 'percent', 'basis': 'calculated'}]


def reported(found: list | None = None, version: str = '1.6') -> dict:
    p = told(version, value={'type': 'reported_values', 'entries': entries() if found is None else found},
             uncertainty={'state': 'unreported'})
    p['claims'][0]['statement'] = REPORTED
    return p


class ReportedValuesTests(unittest.TestCase):
    def test_reported_values_validate_with_two_or_more_entries(self):
        third = {'value': on('24.0'), 'reported_in': 'abstract', 'basis': 'reported'}
        places = [[{'value': on('24.0'), 'reported_in': place}, {'value': on('23.9'), 'reported_in': 'body'}]
                  for place in ('abstract', 'body', 'table', 'figure')]
        for found in (entries(), [*entries(), third], *places):
            with self.subTest(found=found):
                p = reported(found)
                self.assertEqual(errors(p), [])
                validate_state(state_for(p), ROOT)

    def test_fewer_than_two_entries_are_refused(self):
        for found in ([], entries()[:1]):
            with self.subTest(count=len(found)):
                self.assertTrue(errors(reported(found)))

    def test_the_same_entry_given_twice_is_refused(self):
        self.assertTrue(errors(reported([entries()[0], entries()[0]])))

    def test_the_same_entry_is_refused_though_only_one_copy_has_a_span(self):
        bare = dict(entries()[0], value={'decimal': '24.0'})
        with self.assertRaisesRegex(Invalid, 'a reported value is given twice'):
            validate_state(state_for(reported([entries()[0], bare])), ROOT)
        validate_state(state_for(reported([entries()[0], dict(bare, reported_in='abstract')])), ROOT)

    def test_a_malformed_entry_is_refused(self):
        whole = entries()[0]
        wrong = {
            'no reported_in': {k: v for k, v in whole.items() if k != 'reported_in'},
            'an unknown place': dict(whole, reported_in='supplement'),
            'other without its name': dict(whole, reported_in='other'),
            'an empty other name': dict(whole, reported_in={'other': ''}),
            'no value': {k: v for k, v in whole.items() if k != 'value'},
            'a value without a decimal': dict(whole, value={'span': whole['value']['span']}),
            'an unstated value': dict(whole, value={'state': 'unreported'}),
            'an unknown basis': dict(whole, basis='estimated'),
            'an empty unit': dict(whole, unit=''),
            'an unknown field': dict(whole, note='x'),
        }
        for label, found in wrong.items():
            with self.subTest(label=label):
                self.assertTrue(errors(reported([found, entries()[1]])))

    def test_an_entry_span_must_hold_and_write_its_decimal(self):
        for broken, message in ((lambda n: n.update(decimal='24.1'), 'does not write 24.1'),
                                (lambda n: n['span'].update(start=0, end=4), 'does not hold')):
            with self.subTest(message=message):
                found = entries()
                broken(found[1]['value'])
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(state_for(reported(found)), ROOT)

    def test_1_5_and_earlier_refuse_reported_values(self):
        for version in ('1.4', '1.5'):
            with self.subTest(version=version):
                self.assertTrue(errors(reported(version=version)))

    def test_the_canonical_claim_keeps_reported_values(self):
        s = admit({}, reported())
        validate_state(s, ROOT, True)
        [canonical] = records(s, 'claims')
        self.assertEqual(canonical['envelope']['assertion']['value'], {'type': 'reported_values', 'entries': entries()})


def written(version: str = '1.6', token: str = '1' * 32) -> dict:
    return told(version, token, value={'type': 'quantitative', 'number': at('1.20', '1.2')},
                uncertainty={'kind': 'confidence_interval', 'level': '95', 'low': at('0.40', '0.4'),
                             'high': at('2.00', '2')},
                test={'statistic': 'p', 'comparison': '=', 'value': at('.107', '0.107')})


def alone(text: str, decimal: str, version: str = '1.6') -> dict:
    p = told(version, value={'type': 'quantitative', 'number': {'decimal': decimal}}, uncertainty={'state': 'unreported'})
    statement = f'The mean difference was {text} points.'
    start = statement.index(text)
    p['claims'][0]['statement'] = statement
    p['claims'][0]['envelope']['assertion']['value']['number']['span'] = {'start': start, 'end': start + len(text),
                                                                         'text': text}
    return p


class SpanFormTests(unittest.TestCase):
    def test_a_leading_point_or_trailing_zeros_validate_under_1_6(self):
        for text, decimal in (('.107', '0.107'), ('-.5', '-0.5'), ('995.20', '995.2'), ('+.5', '0.5'),
                              ('1,234.50', '1234.5'), ('0.50', '0.5')):
            with self.subTest(text=text):
                validate_state(state_for(alone(text, decimal)), ROOT)
        validate_state(state_for(written()), ROOT)

    def test_a_span_whose_sign_or_value_differs_is_refused_under_1_6(self):
        for text, decimal in (('995.20', '9952'), ('995.20', '99.52'), ('.107', '-0.107'), ('-.5', '0.5'),
                              ('.107', '0.1070001'), ('00.5', '0.5'), ('5.', '5')):
            with self.subTest(text=text, decimal=decimal):
                with self.assertRaisesRegex(Invalid, f'does not write {decimal}'):
                    validate_state(state_for(alone(text, decimal)), ROOT)

    def test_1_5_and_earlier_keep_the_exact_rule(self):
        for version in ('1.4', '1.5'):
            for text, decimal in (('.107', '0.107'), ('995.20', '995.2'), ('-.5', '-0.5')):
                with self.subTest(version=version, text=text):
                    with self.assertRaisesRegex(Invalid, f'does not write {decimal}'):
                        validate_state(state_for(alone(text, decimal, version)), ROOT)
            with self.subTest(version=version, text='995.2'):
                validate_state(state_for(alone('995.2', '995.2', version)), ROOT)

    def test_the_canonical_claim_keeps_spans_in_these_forms(self):
        s = admit({}, written())
        validate_state(s, ROOT, True)
        [canonical] = records(s, 'claims')
        self.assertEqual(canonical['envelope']['assertion']['test']['value'], at('.107', '0.107'))

    def test_a_1_6_edition_adding_spans_in_these_forms_to_a_1_5_claim_is_a_new_edition_of_the_same_claim(self):
        p = told('1.5', value={'type': 'quantitative', 'number': {'decimal': '1.2'}}, uncertainty={'state': 'unreported'})
        s = admit({}, p)
        before = claim(s, p['id'], 'c1')

        def risen(q):
            q['schema_version'] = '1.6'
            q['claims'][0]['envelope']['assertion']['value']['number'] = at('1.20', '1.2')
        admit(s, following(p, risen))
        validate_state(s, ROOT, True)
        after = claim(s, p['id'], 'c1')
        self.assertEqual(after['id'], before['id'])
        self.assertEqual(after['envelope']['assertion']['value']['number'], at('1.20', '1.2'))

    def test_a_1_5_run_writing_a_span_only_1_6_reads_is_refused_though_a_1_6_claim_holds_the_same_envelope(self):
        s = admit({}, written())
        with self.assertRaisesRegex(Invalid, 'does not write'):
            admit(s, written('1.5', '2' * 32))

    def test_a_1_5_run_without_an_envelope_joins_a_claim_whose_1_6_envelope_writes_these_forms(self):
        s = admit({}, written())
        later = written('1.5', '2' * 32)
        del later['claims'][0]['envelope']
        admit(s, later)
        validate_state(s, ROOT, True)
        [joined] = records(s, 'claims')
        self.assertEqual(joined['edition']['submission_id'], later['id'])
        self.assertEqual(joined['envelope']['assertion']['test']['value'], at('.107', '0.107'))
        self.assertEqual(len(joined['evidence_ids']), 2)

    def test_a_canonical_span_still_writes_its_value_under_1_6(self):
        s = admit({}, written())
        [found] = records(s, 'claims')
        found['envelope']['assertion']['test']['value']['decimal'] = '0.108'
        with self.assertRaisesRegex(Invalid, f"{found['id']}: span '.107' does not write 0.108"):
            validate_state(s, ROOT, True)

    def test_a_canonical_claim_only_1_5_editions_changed_keeps_the_exact_rule(self):
        p = told('1.5', value={'type': 'quantitative', 'number': at('1.20')}, uncertainty={'state': 'unreported'})
        s = admit({}, p)
        [found] = records(s, 'claims')
        found['envelope']['assertion']['value']['number']['decimal'] = '1.2'
        with self.assertRaisesRegex(Invalid, f"{found['id']}: span '1.20' does not write 1.2"):
            validate_state(s, ROOT, True)

    def test_a_1_6_claim_withdrawn_replaced_and_resent_by_later_1_4_or_1_5_editions_keeps_its_forms(self):
        for version in ('1.4', '1.5'):
            with self.subTest(version=version):
                p = written()
                other = dict(copy.deepcopy(p['claims'][0]), id='c2', statement='A second synthetic claim.')
                del other['envelope']
                p['claims'].append(other)
                s = admit({}, p)
                first = claim(s, p['id'], 'c1')['id']

                def withdraw(q):
                    q['schema_version'] = version
                    q['claims'] = [c for c in q['claims'] if c['id'] != 'c1']

                def still(q):
                    q['schema_version'] = version
                    q['claims'][0]['statement'] = 'A second synthetic claim, restated.'

                def resend(q):
                    q['schema_version'] = '1.6'
                    q['claims'].insert(0, copy.deepcopy(p['claims'][0]))

                q2 = following(p, withdraw)
                admit(s, q2)
                validate_state(s, ROOT, True)
                self.assertEqual(s[f'claims/{first}.yaml']['state'], 'withdrawn')
                self.assertEqual(s[f'claims/{first}.yaml']['edition']['number'], 2)
                q3 = following(q2, still)
                admit(s, q3)
                validate_state(s, ROOT, True)
                admit(s, following(q3, resend))
                validate_state(s, ROOT, True)
                withdrawn = s[f'claims/{first}.yaml']
                withdrawn['envelope']['assertion']['test']['value']['decimal'] = '0.108'
                with self.assertRaisesRegex(Invalid, f"{first}: span '.107' does not write 0.108"):
                    validate_state(s, ROOT, True)

    def test_a_1_6_claim_replaced_by_a_1_4_or_1_5_edition_keeps_its_forms(self):
        for version in ('1.4', '1.5'):
            with self.subTest(version=version):
                p = written()
                s = admit({}, p)
                first = claim(s, p['id'], 'c1')['id']

                def restate(q):
                    q['schema_version'] = version
                    q['claims'][0]['statement'] += ' Restated.'
                    del q['claims'][0]['envelope']
                admit(s, following(p, restate))
                validate_state(s, ROOT, True)
                old = s[f'claims/{first}.yaml']
                self.assertEqual((old['state'], old['edition']['number']), ('withdrawn', 2))
                self.assertIn('replaced_by', old)

    def test_an_incoming_envelope_fits_a_claim_as_its_own_protocol_reads_its_spans(self):
        sent = written()['claims'][0]
        held = {'statement': TEXT, 'envelope': sent['envelope'], 'evidence_ids': []}
        self.assertIsNone(difference(held, sent, forms=True))
        self.assertEqual(difference(held, sent), 'envelope_differs')


if __name__ == '__main__':
    unittest.main()
