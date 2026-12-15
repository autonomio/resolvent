"""Protocol 1.5: a group comparison's stated effect estimate and the wider comparisons of a stated test."""
from __future__ import annotations

import importlib.util
import sys
import unittest
from unittest import mock

from test_claim_envelope import SCHEMA, envelope, errors, submission
from test_envelope_admission import enveloped
from test_model import ROOT, state_for

from scripts import envelopes
from scripts.model import EDITION_PROTOCOLS, Invalid, keeps_editions, validate_state

STATEMENT = 'Infections fell in 20/119 versus 49/118 children, risk ratio 0.41 (98.6% CI 0.23–0.71), P>0.05.'
COMPARISONS = ('=', '<', '>', '≤', '≥')
MEASURES = ('risk_ratio', 'odds_ratio', 'hazard_ratio', 'risk_difference', 'mean_difference',
            'standardized_mean_difference', 'ratio_of_means')


def spanned(text: str, decimal: str | None = None) -> dict:
    start = STATEMENT.index(text)
    return {'decimal': decimal or text, 'span': {'start': start, 'end': start + len(text), 'text': text}}


def estimate(interval: bool = True) -> dict:
    found = {'measure': 'risk_ratio', 'value': spanned('0.41')}
    if interval:
        found['interval'] = {'level': spanned('98.6'), 'low': spanned('0.23'), 'high': spanned('0.71')}
    return found


def compared(**extra) -> dict:
    return {'type': 'group_comparison', 'outcome_kind': 'binary',
            'groups': [{'role': 'intervention', 'events': spanned('20'), 'total': spanned('119')},
                       {'role': 'comparator', 'events': spanned('49'), 'total': spanned('118')}], **extra}


def assertion(value=None, test=None) -> dict:
    found = {'relation': 'comparative', 'value': value or compared(estimate=estimate())}
    if test is not None:
        found['test'] = test
    return found


def stated(version: str = '1.5', token: str = '1' * 32, **assertion_fields) -> dict:
    p = enveloped(token, assertion=assertion(**assertion_fields))
    p['schema_version'] = version
    p['claims'][0]['statement'] = STATEMENT
    return p


class EstimateSchemaTests(unittest.TestCase):
    def test_a_1_5_group_comparison_takes_an_estimate_with_or_without_its_interval_or_none(self):
        for value in (compared(), compared(estimate=estimate(False)), compared(estimate=estimate())):
            with self.subTest(value=value):
                self.assertEqual(errors(stated(value=value)), [])

    def test_each_named_measure_and_a_named_other_measure_is_valid(self):
        for measure in (*MEASURES, {'other': 'number needed to treat'}):
            with self.subTest(measure=measure):
                self.assertEqual(errors(stated(value=compared(estimate=dict(estimate(), measure=measure)))), [])

    def test_a_malformed_estimate_is_refused(self):
        bare = estimate()
        wrong = {
            'an unknown measure': dict(bare, measure='relative_risk'),
            'other without its name': dict(bare, measure='other'),
            'an empty other name': dict(bare, measure={'other': ''}),
            'other with another field': dict(bare, measure={'other': 'NNT', 'note': 'x'}),
            'no measure': {k: v for k, v in bare.items() if k != 'measure'},
            'no value': {k: v for k, v in bare.items() if k != 'value'},
            'a value without a decimal': dict(bare, value={'span': bare['value']['span']}),
            'a value as a bare string': dict(bare, value='0.41'),
            'a value that is not a decimal': dict(bare, value={'decimal': '.41'}),
            'an unstated value': dict(bare, value={'state': 'unreported'}),
            'an unknown field': dict(bare, direction='decrease'),
            'an unstated estimate': {'state': 'unreported'},
        }
        for bound in ('level', 'low', 'high'):
            wrong[f'an interval without {bound}'] = dict(bare, interval={k: v for k, v in bare['interval'].items()
                                                                       if k != bound})
            wrong[f'an interval {bound} without a decimal'] = dict(bare, interval=dict(bare['interval'], **{bound: {}}))
            if bound != 'level':
                wrong[f'an unstated interval {bound}'] = dict(bare, interval=dict(bare['interval'],
                                                                                  **{bound: {'state': 'unknown'}}))
        wrong['an interval with another field'] = dict(bare, interval=dict(bare['interval'], kind='confidence_interval'))
        for name, found in wrong.items():
            with self.subTest(name):
                self.assertTrue(errors(stated(value=compared(estimate=found))))

    def test_an_interval_may_leave_its_level_unstated(self):
        bare = estimate()
        for state in ('unknown', 'unreported'):
            with self.subTest(state):
                found = dict(bare, interval=dict(bare['interval'], level={'state': state, 'note': 'Not stated.'}))
                self.assertFalse(errors(stated(value=compared(estimate=found))))

    def test_an_interval_level_lies_above_0_and_at_most_100(self):
        for level, admitted in (('98.6', True), ('100', True), ('0', False), ('150', False), ('-95', False), ('100.5', False)):
            with self.subTest(level):
                found = dict(estimate(), interval=dict(estimate()['interval'], level={'decimal': level}))
                envelope = stated(value=compared(estimate=found))['claims'][0]
                if admitted:
                    envelopes.check_numbers(envelope)
                else:
                    with self.assertRaisesRegex(Invalid, f'confidence level of {level} is outside 0 to 100'):
                        envelopes.check_numbers(envelope)

    def test_a_ratio_estimate_and_its_bounds_lie_above_0(self):
        bare = estimate()
        for measure in ('risk_ratio', 'odds_ratio', 'hazard_ratio', 'ratio_of_means'):
            for field, found in (('value', dict(bare, value={'decimal': '0'})),
                                 ('value', dict(bare, value={'decimal': '-0.41'})),
                                 ('interval low', dict(bare, interval=dict(bare['interval'], low={'decimal': '-1'}))),
                                 ('interval low', dict(bare, interval=dict(bare['interval'], low={'decimal': '-0.9'},
                                                                           high={'decimal': '0'})))):
                with self.subTest(measure=measure, field=field, found=found):
                    claim = stated(value=compared(estimate=dict(found, measure=measure)))['claims'][0]
                    with self.assertRaisesRegex(Invalid, rf"{claim['id']}: its {measure.replace('_', ' ')} "
                                                         rf"estimate's {field} -?[0-9.]+ is not above 0"):
                        envelopes.check_numbers(claim)
            envelopes.check_numbers(stated(value=compared(estimate=dict(bare, measure=measure)))['claims'][0])

    def test_a_difference_estimate_may_be_0_or_below(self):
        for measure in ('risk_difference', 'mean_difference', 'standardized_mean_difference', {'other': 'NNT'}):
            with self.subTest(measure=measure):
                found = dict(estimate(), measure=measure, value={'decimal': '-0.41'},
                             interval={'level': {'decimal': '95'}, 'low': {'decimal': '-0.9'}, 'high': {'decimal': '0'}})
                envelopes.check_numbers(stated(value=compared(estimate=found))['claims'][0])

    def test_only_a_group_comparison_carries_an_estimate(self):
        value = {'type': 'quantitative', 'number': spanned('0.41'), 'estimate': estimate()}
        self.assertTrue(errors(stated(value=value)))


class ComparisonSchemaTests(unittest.TestCase):
    def test_each_of_the_five_comparisons_is_valid_under_1_5(self):
        for comparison in COMPARISONS:
            with self.subTest(comparison=comparison):
                test = {'statistic': 'p', 'comparison': comparison, 'value': spanned('0.05')}
                self.assertEqual(errors(stated(test=test)), [])

    def test_any_other_comparison_is_refused(self):
        for comparison in ('<=', '>=', '≠', '!=', '~', '', '==', '<<'):
            with self.subTest(comparison=comparison):
                self.assertTrue(errors(stated(test={'comparison': comparison, 'value': spanned('0.05')})))


class VersionTests(unittest.TestCase):
    def test_a_1_4_submission_validates_unchanged(self):
        for p in (submission(), submission(envelope=envelope()),
                  stated('1.4', value=compared(), test={'comparison': '<', 'value': spanned('0.05')})):
            with self.subTest(p=p['claims'][0].get('envelope')):
                self.assertEqual(p['schema_version'], '1.4')
                self.assertEqual(errors(p), [])

    def test_1_4_and_earlier_refuse_an_estimate(self):
        for version in ('1.0', '1.1', '1.2', '1.3', '1.4'):
            with self.subTest(version=version):
                self.assertTrue(errors(stated(version, value=compared(estimate=estimate()))))
                self.assertTrue(errors(stated(version, value=compared(estimate=estimate(False)))))

    def test_1_4_refuses_the_new_comparisons_and_keeps_its_own(self):
        for comparison in COMPARISONS:
            with self.subTest(comparison=comparison):
                p = stated('1.4', value=compared(), test={'comparison': comparison, 'value': spanned('0.05')})
                self.assertEqual(errors(p) == [], comparison in ('=', '<'))

    def test_1_4_refusal_reaches_admission(self):
        p = stated('1.4')
        with self.assertRaisesRegex(Invalid, 'estimate'):
            validate_state(state_for(p), ROOT)
        p = stated('1.4', value=compared(), test={'comparison': '>', 'value': spanned('0.05')})
        with self.assertRaises(Invalid):
            validate_state(state_for(p), ROOT)

    def test_1_5_keeps_editions_like_1_4(self):
        accepted = SCHEMA['properties']['schema_version']['enum']
        self.assertEqual(EDITION_PROTOCOLS, tuple(v for v in accepted if tuple(map(int, v.split('.'))) >= (1, 4)))
        self.assertTrue(keeps_editions({'schema_version': '1.5'}))
        self.assertFalse(keeps_editions({'schema_version': '1.3'}))
        self.assertFalse(keeps_editions({}))

    def test_the_github_controller_names_the_same_protocols(self):
        path = ROOT / 'skills/resolvent/integrations/github/overlay/.github/resolvent/controller.py'
        spec = importlib.util.spec_from_file_location('controller_protocols', path)
        controller = importlib.util.module_from_spec(spec)
        with mock.patch('sys.path', [str(path.parent), *sys.path]):
            spec.loader.exec_module(controller)
        self.assertEqual(controller.EDITION_PROTOCOLS, EDITION_PROTOCOLS)


class SpanTests(unittest.TestCase):
    def test_estimate_spans_that_write_their_decimals_admit(self):
        validate_state(state_for(stated()), ROOT)

    def test_a_span_that_does_not_write_its_decimal_is_refused_for_the_estimate_and_each_bound(self):
        paths = (('value',), ('interval', 'level'), ('interval', 'low'), ('interval', 'high'))
        for path in paths:
            for broken, message in ((lambda n: n.update(decimal='9.99'), 'does not write 9.99'),
                                    (lambda n: n['span'].update(start=n['span']['start'] + 1,
                                                                end=n['span']['end'] + 1), 'does not hold')):
                with self.subTest(path=path, message=message):
                    p = stated()
                    node = p['claims'][0]['envelope']['assertion']['value']['estimate']
                    for key in path:
                        node = node[key]
                    broken(node)
                    with self.assertRaisesRegex(Invalid, message):
                        validate_state(state_for(p), ROOT)

    def test_an_estimate_interval_keeps_its_low_at_most_its_high(self):
        p = stated()
        interval = p['claims'][0]['envelope']['assertion']['value']['estimate']['interval']
        interval['low'], interval['high'] = {'decimal': '0.71'}, {'decimal': '0.23'}
        with self.assertRaisesRegex(Invalid, 'its low 0.71 is above its high 0.23'):
            validate_state(state_for(p), ROOT)


if __name__ == '__main__':
    unittest.main()
