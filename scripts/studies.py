"""Study records and claim envelopes (schema 1.4 and later) on their way into the canonical model.

A contribution names a study by a key it already has; the canonical model names it by a study record ID
(`T-…`). Claims point to that ID, so a study's assigned key can change later without rewriting any claim.
"""
from __future__ import annotations

import copy
from collections.abc import Callable

from scripts import envelopes, model
from scripts.worth import (LOW_FLOOR, Worth, field_key, matches_outcome, population_key, sharing_counts,
                           time_point, worth, worth_report)

REPORT_KEYS = ('doi', 'openalex', 'pmid')


def registry_order(studies: list[dict]) -> list[str]:
    """Every identifier of one study's records as keys, in the fixed registry order: registration numbers sorted; then
    the main report's DOI, OpenAlex ID and PubMed ID, in that order; then each other report's in the same order, in the
    order listed. With several records, their main reports come first, in record order."""
    reports = [r for study in studies for r in study['identifiers']['reports']]
    ordered = sorted({k for study in studies for k in study['identifiers']['registrations']})
    for report in [r for r in reports if r['main']] + [r for r in reports if not r['main']]:
        ordered.extend(report[name] for name in REPORT_KEYS if name in report)
    return list(dict.fromkeys(ordered))


def identifier_keys(study: dict) -> list[str]:
    """Every identifier of a study as a key, in the fixed registry order."""
    return registry_order([study])


def check_study(study: dict, owners: dict[str, str]) -> None:
    """A study is named by one of its own identifiers, has at most one main report, gives its design groups distinct
    names, and shares no more of an outcome than either size."""
    groups = study.get('design', {}).get('groups')
    if isinstance(groups, list):
        model.no_duplicates([group['name'] for group in groups], f"{study['id']}: design group names")
    keys = set(identifier_keys(study))
    model.fail(study['id'] in keys, f"{study['id']}: a study's id must be one of its identifiers")
    reports = study['identifiers']['reports']
    model.fail(sum(1 for r in reports if r['main']) <= 1, f"{study['id']}: a study names one main report")
    identity = owners[study['id']]
    seen = set()
    for link in study.get('sharing', []):
        target = owners.get(link['study_id'], link['study_id'])
        model.fail(target != identity, f"{study['id']}: a study cannot share with itself")
        for entry in link['outcomes']:
            outcome = entry['outcome']
            key = (target, field_key(link['shares']), outcome['name'], time_point(outcome['time_point']),
                   field_key(outcome.get('measurement')), population_key(entry))
            model.fail(key not in seen, f"{study['id']}: duplicate shared outcome for this population")
            seen.add(key)
            shared, *sizes = sharing_counts(entry)
            for size in sizes:
                if shared is not None and size is not None:
                    model.fail(shared <= size, f"{study['id']}: shared count {shared} with {link['study_id']} exceeds a study's size")


def check_studies(p: dict) -> None:
    """Each study is listed once, holds to `check_study`, and names sources that resolve."""
    sources = {s['id'] for s in p['sources']}
    owner: dict[str, str] = {}
    for study in p.get('studies', []):
        for report in study['identifiers']['reports']:
            model.fail(set(report.get('source_ids', [])) <= sources, f"{study['id']}: a report names an unknown source")
        for key in identifier_keys(study):
            model.fail(key not in owner, f"{study['id']}: shares identifier {key} with {owner.get(key)}; list a study once")
            owner[key] = study['id']
    for study in p.get('studies', []):
        check_study(study, owner)


def check_canonical(claims: dict[str, dict], studies: dict[str, dict], sources: dict[str, dict],
                    admitted: dict[str, int], sent: Callable[[str, int], dict | None]) -> None:
    """Every identifier resolves to one study record; each record holds studies its runs' editions sent, each run's
    from its latest admitted edition or withdrawn by the next edition and not sent since; each match names a study
    that edition sent, matched on that study's identifiers; and every canonical envelope's references resolve and its
    numbers hold."""
    owner: dict[str, str] = {}
    resolved = owners(studies)
    held = set()
    for record in studies.values():
        model.no_duplicates([kept['submission_id'] for kept in record['records']], f"{record['id']}.records")
        model.fail([record['key'], *record['aliases']] == registry_order([kept['study'] for kept in record['records']]),
                   f"{record['id']}: its key and aliases are not its records' identifiers in registry order")
        for kept in record['records']:
            if 'withdrawn_in' not in kept:
                check_study(kept['study'], resolved)
            else:
                model.fail(kept['withdrawn_in'] > kept['edition'],
                           f"{record['id']}: a record of edition {kept['edition']} is withdrawn in edition {kept['withdrawn_in']}")
        for entry in [*record['records'], *record['matches']]:
            edition = sent(entry['submission_id'], entry['edition'])
            if edition is None:
                raise model.Invalid(f"{record['id']}: names edition {entry['edition']} of {entry['submission_id']}, "
                                    'which it has not reached')
            model.fail(sent(entry['submission_id'], entry.get('withdrawn_in', 1)) is not None,
                       f"{record['id']}: a record is withdrawn in an edition {entry['submission_id']} has not reached")
            by_key = {study['id']: study for study in edition.get('studies', [])}
            if 'study' in entry:
                model.fail(model.digest(by_key.get(entry['study']['id'])) == model.digest(entry['study']),
                           f"{record['id']}: holds a study edition {entry['edition']} of {entry['submission_id']} did not send")
            else:
                matched = by_key.get(entry['study_key'])
                model.fail(matched is not None and set(entry['basis']) <= set(identifier_keys(matched)),
                           f"{record['id']}: a match names a study or identifiers edition {entry['edition']} of "
                           f"{entry['submission_id']} did not send")
        for kept in record['records']:
            run, latest = kept['submission_id'], admitted.get(kept['submission_id'], 0)
            if 'withdrawn_in' not in kept:
                held.add((run, kept['study']['id']))
                model.fail(kept['edition'] == latest,
                           f"{record['id']}: holds edition {kept['edition']} of {run}, whose latest admitted edition is {latest}")
                continue
            model.fail(kept['withdrawn_in'] == kept['edition'] + 1 and kept['withdrawn_in'] <= latest,
                       f"{record['id']}: a record of edition {kept['edition']} is withdrawn in edition {kept['withdrawn_in']}")
            identifiers = set(identifier_keys(kept['study']))
            for number in range(kept['withdrawn_in'], latest + 1):
                resent = [study['id'] for study in (sent(run, number) or {}).get('studies', [])
                          if identifiers & set(identifier_keys(study))]
                model.fail(not resent, f"{record['id']}: withdrawn in edition {kept['withdrawn_in']} of {run}, "
                                       f"but edition {number} sends it as {', '.join(resent)}")
        for key in [record['key'], *record['aliases']]:
            model.fail(key not in owner, f"{record['id']}: identifier {key} also resolves to {owner.get(key)}")
            owner[key] = record['id']
    for run, number in admitted.items():
        for study in (sent(run, number) or {}).get('studies', []):
            model.fail((run, study['id']) in held, f"{run}: no record holds study {study['id']} from edition {number}")
    for claim in claims.values():
        forms = reads_forms(claim, sent)
        envelopes.check(claim, studies.keys(), sources.keys(), canonical=True, forms=forms)
        for entry in claim.get('history', []):
            label = f"{claim['id']} as of edition {entry['edition']} of {entry['submission_id']}"
            envelopes.check(dict(entry, id=label, statement=claim['statement']), studies.keys(), sources.keys(),
                            canonical=True, forms=forms)


def reads_forms(claim: dict, sent: Callable[[str, int], dict | None]) -> bool:
    """Whether a run that changed the claim, or whose support its history keeps, sent any edition up to the stamped
    one under a protocol whose spans may write their decimals with a leading point or trailing zeros; a withdrawal,
    replacement or reinstatement in a later edition keeps the protocol its envelope was written under."""
    stamps = [claim.get('edition'),
              *({'submission_id': entry['submission_id'], 'number': entry['edition']}
                for entry in claim.get('history', [])),
              *(entry['moved_in'] for entry in claim.get('history', []) if 'moved_in' in entry)]
    return any(envelopes.writes_forms(sent(stamp['submission_id'], number) or {})
               for stamp in stamps if stamp for number in range(1, stamp['number'] + 1))


def canonical_record(record_id: str, study: dict, submission_id: str, edition: int) -> dict:
    """A new canonical study record holding one run's record as sent, keyed by its first identifier."""
    keys = identifier_keys(study)
    return {'id': record_id, 'key': keys[0], 'aliases': keys[1:],
            'records': [{'submission_id': submission_id, 'edition': edition, 'study': copy.deepcopy(study)}],
            'matches': []}


def joined_record(record: dict, study: dict, submission_id: str, edition: int) -> dict:
    """Match against the identifiers held before the incoming edition replaces its earlier record."""
    result = copy.deepcopy(record)
    known = {record['key'], *record['aliases']}
    incoming = {'submission_id': submission_id, 'edition': edition, 'study': copy.deepcopy(study)}
    for i, entry in enumerate(result['records']):
        if entry['submission_id'] == submission_id:
            result['records'][i] = incoming
            break
    else:
        result['records'].append(incoming)
    ordered = registry_order([r['study'] for r in result['records']])
    result['key'], result['aliases'] = ordered[0], ordered[1:]
    if len(result['records']) > 1:
        result['matches'].append({'submission_id': submission_id, 'edition': edition, 'study_key': study['id'],
                                  'basis': [k for k in identifier_keys(study) if k in known]})
    return result


def counted(record: dict) -> list[dict]:
    """The studies of a canonical study record that count toward worth: every run's record but those a later edition
    of the run withdrew."""
    return [r['study'] for r in record['records'] if 'withdrawn_in' not in r]


def owners(records: dict[str, dict]) -> dict[str, str]:
    """Each identifier of the canonical study records, mapped to the record it resolves to."""
    return {key: record['id'] for record in records.values() for key in [record['key'], *record['aliases']]}


def planned_studies(existing: dict[str, dict], studies: list[dict], new_id: Callable[[str], str], submission_id: str,
                    edition: int) -> tuple[dict[str, str], dict[str, dict]]:
    """Where each sent study goes: the canonical record it shares identifiers with, or a new one. A study sharing
    identifiers with more than one record, or two sent studies resolving to one record, are never matched
    automatically. A record holding this run's study from an earlier edition that this edition no longer sends is
    marked withdrawn in this edition."""
    resolved = owners(existing)
    mapping: dict[str, str] = {}
    written: dict[str, dict] = {}
    for study in studies:
        found = sorted({resolved[k] for k in identifier_keys(study) if k in resolved})
        model.fail(len(found) <= 1, f"{study['id']}: shares identifiers with study records {', '.join(found)}; "
                                    'a person decides which study it is')
        rid = found[0] if found else new_id(study['id'])
        if not found and (rid in existing or rid in written):
            rid = new_id(f"{study['id']}@{edition}")
        model.fail(rid not in written, f"{study['id']}: resolves to study record {rid}, as another study this "
                                       'contribution sends does; a person decides whether they are one study')
        mapping[study['id']] = rid
        if found:
            written[rid] = joined_record(existing[rid], study, submission_id, edition)
        else:
            model.fail(rid not in existing, f"{study['id']}: a different study already uses record {rid}")
            written[rid] = canonical_record(rid, study, submission_id, edition)
    for record_id, record in existing.items():
        if record_id in written:
            continue
        dropped = [i for i, r in enumerate(record['records']) if r['submission_id'] == submission_id
                   and r['edition'] < edition and 'withdrawn_in' not in r]
        if dropped:
            written[record_id] = copy.deepcopy(record)
            for i in dropped:
                written[record_id]['records'][i]['withdrawn_in'] = edition
    return mapping, written


def named_studies(claim: dict) -> list[str] | None:
    """The study record IDs a canonical claim's envelope names, or None when it names none."""
    design = claim.get('envelope', {}).get('design')
    return design['study_ids'] if isinstance(design, dict) and 'study_ids' in design else None


def canonical_worth(claim: dict, studies: dict[str, dict]) -> Worth | None:
    """The worth of a canonical claim whose envelope names its studies, from every run's records of them."""
    ids = named_studies(claim)
    if ids is None:
        return None
    named = {i: studies[i] for i in ids if i in studies}
    records = {i: counted(record) for i, record in named.items()}
    return worth(ids, claim['envelope'].get('outcome'), records, owners(named))


def claim_worth_report(claim: dict, study: Callable[[str], dict]) -> dict | None:
    """The worth report of a canonical claim, reading each study record it names, or None when it names none."""
    ids = named_studies(claim)
    if ids is None:
        return None
    named = {i: study(i) for i in ids}
    found = canonical_worth(claim, named)
    return worth_report(found, {i: record['key'] for i, record in named.items()}) if found is not None else None


def admission_uncertainty(item: dict) -> dict:
    """The original grade decision and its calculation, even after the study records change."""
    return {'submission_id': item['submission_id'], 'edition': item['edition'],
            'requested': item['uncertainty_before'], 'assigned': item['uncertainty_after'],
            'reason': 'worth_below_1_8', 'worth': item['worth']}


def revealed_sharing(claim: dict, sent: list[dict], mapping: dict[str, str], studies: dict[str, dict]) -> list[dict]:
    """The sharing entries a run sent between studies counted in this claim's worth."""
    outcome = claim['envelope'].get('outcome') if isinstance(claim['envelope'].get('outcome'), dict) else {}
    resolve = owners(studies)
    found: list[dict] = []
    for study in sent:
        if mapping.get(study['id']) not in studies:
            continue
        for link in study.get('sharing', []):
            other = resolve.get(link['study_id'])
            if other in studies and other != mapping[study['id']]:
                found.extend({'study_id': mapping[study['id']], 'other_study_id': other, 'sent_study_key': study['id'],
                              'sent_other_study_key': link['study_id'], 'entry': copy.deepcopy(entry)}
                             for entry in link['outcomes'] if matches_outcome(entry, outcome))
    return found


def lowered_claims(claims: dict[str, dict], studies: dict[str, dict]) -> list[str]:
    """Active low-uncertainty claims whose envelope names studies now worth less than 1.8."""
    lowered = []
    for claim_id, claim in sorted(claims.items()):
        if claim.get('state') != 'active' or claim.get('uncertainty') != 'low':
            continue
        found = canonical_worth(claim, studies)
        if found is not None and not found.at_least(LOW_FLOOR):
            lowered.append(claim_id)
    return lowered


def check_low_basis(claim: dict, independent: bool, lacking: str) -> bool:
    """Whether a low-uncertainty claim is judged on its studies' worth: one whose envelope names its studies is; one
    whose studies are unstated cannot be low; any other keeps the rule of independent evidence. A contribution's own
    records are checked only this far, and admission holds a claim they put below a worth of 1.8 at medium."""
    if claim['uncertainty'] != 'low':
        return False
    design = claim.get('envelope', {}).get('design')
    if design is None:
        model.fail(independent, f"{claim['id']}: {lacking}")
        return False
    model.fail('state' not in design,
               f"{claim['id']}: low uncertainty needs its studies known, and design is {design.get('state')}")
    return True


def check_worth_floor(claim: dict, records: dict[str, list[dict]], resolve: dict[str, str]) -> None:
    """Refuse an active low-uncertainty claim whose envelope names studies worth less than 1.8."""
    ids = named_studies(claim)
    if claim['uncertainty'] != 'low' or claim.get('state', 'active') != 'active' or ids is None:
        return
    found = worth(ids, claim['envelope'].get('outcome'), records, resolve)
    if not found.at_least(LOW_FLOOR):
        shown = f"{float(found.approximate()):.4f}"
        if shown == '1.8000':
            shown = 'just under 1.8'
        raise model.Invalid(f"{claim['id']}: low uncertainty needs a worth of at least 1.8, and its studies are worth {shown}")


def answering_grades(claims: dict[str, dict], studies: dict[str, dict]) -> dict[str, set[str]]:
    """The grades each claim answers to when a candidate is matched against it: its recorded grade, and medium while
    the current worth rules put a claim recorded at low below 1.8."""
    held = set(lowered_claims(claims, studies))
    return {cid: {claim.get('uncertainty')} | ({'medium'} if cid in held else set()) for cid, claim in claims.items()}


def below_floor(claims: dict[str, dict], studies: dict[str, dict]) -> set[str]:
    """Active claims whose studies are worth less than 1.8: a run's request for low on one is held at medium."""
    found = set()
    for cid, claim in claims.items():
        if claim.get('state') == 'active':
            value = canonical_worth(claim, studies)
            if value is not None and not value.at_least(LOW_FLOOR):
                found.add(cid)
    return found


def admitted_grade(candidate: dict, studies: dict[str, dict]) -> str:
    """The grade admission gives a candidate: medium for one sent at low whose studies are worth less than 1.8."""
    if candidate.get('uncertainty') != 'low':
        return candidate.get('uncertainty')
    found = canonical_worth(candidate, studies)
    return 'medium' if found is not None and not found.at_least(LOW_FLOOR) else 'low'


def held_low(claims: dict[str, dict], studies: dict[str, dict]) -> dict[str, dict]:
    """Active claims recorded at low whose studies are worth less than 1.8 under the current rules, each with its
    worth report: a claim admitted under earlier rules can fall below the floor without any record changing. Each
    counts as medium until a reassessment changes its grade."""
    held = {}
    for cid in lowered_claims(claims, studies):
        found = canonical_worth(claims[cid], studies)
        keys = {i: studies[i]['key'] for i in named_studies(claims[cid]) or () if i in studies}
        held[cid] = {'recorded_uncertainty': 'low', 'counts_as': 'medium', 'reason': 'worth_below_1_8',
                     'worth': worth_report(found, keys)}
    return held


def counted_claims(claims: dict[str, dict], studies: dict[str, dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """The claims as they count, each held claim at medium, and the held claims with why."""
    held = held_low(claims, studies)
    return {cid: dict(claim, uncertainty='medium') if cid in held else claim for cid, claim in claims.items()}, held
