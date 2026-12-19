"""Protocol 1.6: an outcome's scale range, a confidence level's span, reported values and the span forms a statement
commonly writes."""
from __future__ import annotations

import unittest

from test_claim_envelope import envelope, errors, submission
from test_editions import admit, claim, following
from test_envelope_admission import enveloped, records
from test_model import ROOT, state_for
from test_protocol_1_5 import assertion, compared, estimate, spanned, stated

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
            with self.subTest(message=message):
                with self.assertRaisesRegex(Invalid, message):
                    validate_state(state_for(leveled(level)), ROOT)

    def test_a_level_number_lies_above_0_and_at_most_100(self):
        for decimal in ('0', '150'):
            with self.subTest(decimal=decimal):
                with self.assertRaisesRegex(Invalid, f'a confidence level of {decimal} is outside 0 to 100'):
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


if __name__ == '__main__':
    unittest.main()
