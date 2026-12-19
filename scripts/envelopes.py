"""Check claim values and references before and after local IDs become canonical IDs."""
from __future__ import annotations

from collections.abc import Set
import copy
import re
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from scripts import model
from scripts.worth import field_key


def numbers(node: Any) -> list[dict]:
    """Every number object (one with a `decimal`) inside an envelope."""
    if isinstance(node, dict):
        found = [node] if 'decimal' in node else []
        return found + [n for value in node.values() for n in numbers(value)]
    if isinstance(node, list):
        return [n for value in node for n in numbers(value)]
    return []


SUPERSCRIPT = str.maketrans('\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079\u207a\u207b', '0123456789+-')
POWER = re.compile('([+\\-\u2212]?[0-9]+(?:\\.[0-9]+)?)(?:\\s*[x\u00d7\u00b7]\\s*10\\s*(?:\\^\\s*([+\\-\u2212]?[0-9]+)'
                   '|([\u207a\u207b]?[\u2070\u00b9\u00b2\u00b3\u2074-\u2079]+))|[eE]([+\\-\u2212]?[0-9]+))')


GROUPED = re.compile(r'[+-]?[0-9]{1,3}(?P<sep>[,\u2009\u202f\u00a0])[0-9]{3}(?:(?P=sep)[0-9]{3})*(?:\.[0-9]+)?')
FORM = re.compile(r'[+-]?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\.[0-9]+)')
FORM_PROTOCOLS = ('1.6',)


def writes_forms(record: dict) -> bool:
    """Whether a contribution's protocol lets a span write its decimal with a leading point or trailing zeros: 1.6 and
    every later version."""
    return record.get('schema_version') in FORM_PROTOCOLS


def states(text: str, decimal: str, *, forms: bool = False) -> bool:
    """Whether a span's text writes the decimal: the same sign, digits and point, allowing thousands separators, a
    minus sign written as U+2212 and a leading plus, or a power of ten exactly equal to it. With `forms`, the text may
    also write the same value with the same sign but a leading point or trailing zeros, as ".107" for 0.107 or
    "995.20" for 995.2."""
    found = POWER.fullmatch(text)
    if found:
        power = found.group(2) or (found.group(3) or '').translate(SUPERSCRIPT) or found.group(4)
        try:
            return Decimal(f'{found.group(1)}e{power}'.replace('−', '-')) == Decimal(decimal)
        except InvalidOperation:
            return False
    written = text.replace('−', '-')
    grouped = GROUPED.fullmatch(written)
    if grouped:
        written = written.replace(grouped['sep'], '')
    if written == decimal or (not decimal.startswith('-') and written == '+' + decimal):
        return True
    if not forms or not FORM.fullmatch(written) or written.startswith('-') != decimal.startswith('-'):
        return False
    return Decimal(written) == Decimal(decimal)


def spans_fit(envelope: dict, statement: str, *, forms: bool = False) -> bool:
    """Whether every span of the envelope holds its text in the statement and writes its decimal, as `states` decides
    with `forms`."""
    try:
        check_spans({'id': '', 'statement': statement, 'envelope': envelope}, forms=forms)
    except model.Invalid:
        return False
    return True


def check_spans(claim: dict, *, forms: bool = False) -> None:
    """A span's text is in the statement at its position, counted in code points, and writes the decimal, as `states`
    decides with `forms`."""
    statement = claim['statement']
    for number in numbers(claim['envelope']):
        span = number.get('span')
        if span is None:
            continue
        model.fail(span['end'] <= len(statement) and statement[int(span['start']):int(span['end'])] == span['text'],
             f"{claim['id']}: span {span['start']}–{span['end']} does not hold {span['text']!r} in the statement")
        model.fail(states(span['text'], number['decimal'], forms=forms),
             f"{claim['id']}: span {span['text']!r} does not write {number['decimal']}")


NON_NEGATIVE = ('events', 'total', 'sd', 'size')
SCALE = {'fraction': Fraction(1), 'percent': Fraction(100)}
RATIOS = ('risk_ratio', 'odds_ratio', 'hazard_ratio', 'ratio_of_means')


def _value(node: Any) -> Fraction | None:
    return Fraction(node['decimal']) if isinstance(node, dict) and 'decimal' in node else None


def _level(node: dict, kind: Any) -> str | None:
    """The decimal of a stated confidence level: a confidence interval writes it as a string or, from 1.6, as a
    number, and a 1.5 estimate's interval as a number; None when unstated or absent."""
    level = node.get('level')
    if kind == 'confidence_interval' and isinstance(level, str):
        return level
    return level['decimal'] if isinstance(level, dict) and 'decimal' in level else None


def _ordered(node: Any, claim_id: str) -> None:
    if isinstance(node, list):
        for value in node:
            _ordered(value, claim_id)
        return
    if not isinstance(node, dict):
        return
    for low, high in (('low', 'high'), ('minimum', 'maximum')):
        a, b = _value(node.get(low)), _value(node.get(high))
        if a is not None and b is not None:
            model.fail(a <= b, f"{claim_id}: its {low} {node[low]['decimal']} is above its {high} {node[high]['decimal']}")
    kind = node.get('kind')
    if kind in ('standard_deviation', 'standard_error'):
        number = _value(node.get('number'))
        model.fail(number is None or number >= 0, f"{claim_id}: a {kind.replace('_', ' ')} is negative")
    level = _level(node, kind)
    if level is not None:
        model.fail(0 < Fraction(level) <= 100, f"{claim_id}: a confidence level of {level} is outside 0 to 100")
    if kind in ('dose', 'duration', 'age', 'sample_size'):
        for name in ('value', 'low', 'high'):
            found = _value(node.get(name))
            model.fail(found is None or found >= 0, f"{claim_id}: a {kind.replace('_', ' ')} is negative")
    for value in node.values():
        _ordered(value, claim_id)


def _check_sample_sizes(claim: dict) -> None:
    for scope, fields in claim['envelope'].get('scope', {}).items():
        quantities = fields.get('quantities')
        if not isinstance(quantities, list):
            continue
        seen = set()
        for item in quantities:
            if item['kind'] == 'sample_size':
                key = (item.get('subject'), field_key(item['unit']), field_key(item.get('analysis_population')))
                model.fail(key not in seen, f"{claim['id']}: duplicate sample size in {scope} scope")
                seen.add(key)


def _spanless(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _spanless(value) for key, value in node.items() if key != 'span'}
    if isinstance(node, list):
        return [_spanless(value) for value in node]
    return node


def _distinct(items: list, claim_id: str, what: str) -> None:
    seen = []
    for item in items:
        bare = _spanless(item)
        model.fail(bare not in seen, f"{claim_id}: {what} is given twice")
        seen.append(bare)


def _check_scales(claim: dict) -> None:
    outcome = claim['envelope'].get('outcome')
    scales = outcome.get('scale', []) if isinstance(outcome, dict) else []
    for scale in scales:
        low, high = _value(scale.get('low')), _value(scale.get('high'))
        if low is not None and high is not None:
            model.fail(low < high, f"{claim['id']}: a scale from {scale['low']['decimal']} to "
                                   f"{scale['high']['decimal']} does not run from a low below its high")
    _distinct(scales, claim['id'], 'a scale')


def check_numbers(claim: dict) -> None:
    """Every low is at most its high and every minimum at most its maximum; a confidence level lies above 0 and at
    most 100; a standard deviation or error, a dose, duration, age or sample size, and a group's events, total, SD and
    size are never negative; a binary group's proportion lies within its scale; groups have distinct names; a ratio estimate's value
    and interval low, and so its high, are above 0; each scale an outcome is measured on runs from a low below its
    high; and no scale or reported value is given twice, whatever its spans."""
    _ordered(claim['envelope'], claim['id'])
    _check_scales(claim)
    value = (claim['envelope'].get('assertion') or {}).get('value')
    if isinstance(value, dict) and value.get('type') == 'reported_values':
        _distinct(value.get('entries', []), claim['id'], 'a reported value')
    if not isinstance(value, dict) or value.get('type') != 'group_comparison':
        return
    names = [group['name'] for group in value['groups'] if 'name' in group]
    model.no_duplicates(names, f"{claim['id']}: group comparison names")
    estimate = value.get('estimate', {})
    if estimate.get('measure') in RATIOS:
        interval = estimate.get('interval', {})
        for field, number in (('value', estimate.get('value')), ('interval low', interval.get('low'))):
            found = number['decimal'] if _value(number) is not None else None
            model.fail(found is None or Fraction(found) > 0,
                       f"{claim['id']}: its {estimate['measure'].replace('_', ' ')} estimate's {field} {found} is not above 0")
    for index, group in enumerate(value['groups'], 1):
        for name in NON_NEGATIVE:
            found = _value(group.get(name))
            model.fail(found is None or found >= 0, f"{claim['id']}: group {index} has a negative {name}")
        proportion = _value(group.get('proportion'))
        if proportion is not None and value.get('proportion_scale') in SCALE:
            model.fail(0 <= proportion <= SCALE[value['proportion_scale']],
                       f"{claim['id']}: group {index} has a proportion outside its {value['proportion_scale']} scale")
        events, total = group.get('events', {}).get('decimal'), group.get('total', {}).get('decimal')
        if events is not None and total is not None:
            model.fail(Fraction(events) <= Fraction(total),
                       f"{claim['id']}: group {index} has {events} events of {total}")


def check(claim: dict, studies: Set[str], sources: Set[str], *, canonical: bool = False, forms: bool = False) -> None:
    """Check the claim’s number spans, read as `states` reads them with `forms`, its study links and provenance."""
    if 'envelope' not in claim:
        return
    check_spans(claim, forms=forms)
    check_numbers(claim)
    _check_sample_sizes(claim)
    label, envelope = claim['id'], claim['envelope']
    named = set(envelope.get('design', {}).get('study_ids', []))
    missing = 'an unknown study record' if canonical else 'a study without a study record'
    model.fail(named <= studies, f"{label}: its envelope names {missing}")
    provenance = envelope.get('provenance', {})
    model.fail(set(provenance.get('evidence_ids', [])) <= set(claim['evidence_ids']),
               f"{label}: envelope provenance names evidence the claim does not use")
    model.fail(set(provenance.get('source_ids', [])) <= sources, f"{label}: envelope provenance names an unknown source")
    for assessment in envelope.get('assessments', []):
        if 'study_id' in assessment:
            model.fail(assessment['study_id'] in named, f"{label}: an assessment names a study outside design")


def comparable(envelope: dict | None) -> dict | None:
    """The envelope without the evidence and sources its provenance lists, which differ between runs that say the
    same thing."""
    if envelope is None:
        return None
    result = copy.deepcopy(envelope)
    for name in ('evidence_ids', 'source_ids'):
        result.get('provenance', {}).pop(name, None)
    if result.get('provenance') == {}:
        del result['provenance']
    return result


def joined_envelope(envelope: dict, other: dict) -> dict:
    """An envelope joined by an identical one: its provenance lists the evidence and sources of both."""
    result = copy.deepcopy(envelope)
    for name in ('evidence_ids', 'source_ids'):
        listed = [*envelope.get('provenance', {}).get(name, []), *other.get('provenance', {}).get(name, [])]
        if listed:
            result.setdefault('provenance', {})[name] = sorted(set(listed))
    return result


def canonical_envelope(envelope: dict, studies: dict[str, str], evidence: dict[str, str],
                       sources: dict[str, str], claim_id: str) -> dict:
    """The envelope with the contribution's study keys, evidence and source IDs replaced by canonical IDs."""
    result = copy.deepcopy(envelope)

    def mapped(mapping: dict[str, str], value: Any, what: str) -> str:
        model.fail(value in mapping, f'{claim_id}: envelope names an unknown {what} {value}')
        return mapping[value]

    design = result.get('design')
    if isinstance(design, dict) and 'study_ids' in design:
        design['study_ids'] = [mapped(studies, key, 'study') for key in design['study_ids']]
    provenance = result.get('provenance') or {}
    if 'evidence_ids' in provenance:
        provenance['evidence_ids'] = [mapped(evidence, value, 'evidence record') for value in provenance['evidence_ids']]
    if 'source_ids' in provenance:
        provenance['source_ids'] = [mapped(sources, value, 'source') for value in provenance['source_ids']]
    for assessment in result.get('assessments') or []:
        if 'study_id' in assessment:
            assessment['study_id'] = mapped(studies, assessment['study_id'], 'study')
    return result
