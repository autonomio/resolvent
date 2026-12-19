# Resolvent ontology

## Claims

An assertion is the shortest **self-contained** statement preserving the proposition.
Keep material dates, populations, units, conditions, quantifiers and comparisons.

`claims/C-<uuid>.yaml` has `statement`, `uncertainty`, and `evidence_ids`. Its `id`,
`class`, and `state` are record metadata. No owner, review cadence, business-specific
schema payload, or fixed sub-world hierarchy is required for an assertion.

Classes retain the useful distinctions from Resolvent: `observed_fact`,
`derived_inference`, `assumption`, `hypothesis`, `forecast`, `scenario_variable`,
and `decision`. A class is not a certainty rating. Questions are separate records;
retirement is lifecycle, not a claim class. `observed_fact` means an observation is
recorded, not that a proposition is infallible or universal.

Uncertainty is ordinal: **low** = comparatively well-supported within stated scope;
**medium** = material limitations/indirectness remain; **high** = substantial doubt,
sparse evidence or an untested assumption. Low uncertainty requires a
[worth](#worth-schema-14) of at least 1.8 when the claim's envelope names its studies,
and independent inspected evidence when it has no envelope or no design; it never
means certainty. Do not translate these
labels into numerical probabilities without a separately reviewed calibration.

## Temporal semantics (schema/protocol 1.1)

Keep three clocks distinct:

- **Valid time:** when the proposition applies in the world, according to the
  cited evidence. It is optional, reviewed claim metadata, not a date inferred
  from the statement or the source's publication date.
- **Source/report time:** `sources.date` remains the date as reported for that
  source. It is not silently reinterpreted as an event's effective date. An
  observation's time, when material, belongs in its scoped assertion and evidence;
  timing of relationships can likewise be represented by an evidence-backed claim.
- **Knowledge/admission time:** the canonical state present in a selected admitted
  Git revision. Time selection uses recorded committer timestamps along that
  revision's first-parent history. Those timestamps are repository metadata, not
  independently verified wall-clock observations or source dates.

An optional claim `valid_time` has `status` (specified, unknown or disputed),
`intervals`, and limitation `notes`. Each interval requires `start`, `end`, explicit
inclusivity booleans, and nonempty `evidence_ids` drawn from the same claim's
evidence. Null bounds explicitly assert an open/unbounded side; absence of the
annotation means unknown, never unbounded validity. Unknown status has no intervals
and needs an explanation. Disputed status keeps at least two evidence-backed
alternatives and notes; the compiler does not pick the preferred account.

A bound is `{precision, value}`. Calendar precision is year (`YYYY`), month
(`YYYY-MM`) or day (`YYYY-MM-DD`). Partial precision is preserved as the range of
possible boundary days; it is not replaced by a guessed first or last effective
date. Instant precision uses a timestamp with an explicit numeric offset or `Z`,
up to microseconds. Calendar and instant bounds are separate domains: without an
explicit evidence-backed conversion, do not assume a timezone to combine them.
Invalid calendars, reversed/necessarily empty intervals and unsupported precision
are rejected. Preserve unsupported or ambiguous source dates as unknown/disputed
metadata with limitations, rather than truncating or inventing precision.

The query asks either for a full calendar day or a timezone-qualified instant.
An interval matches only when its boundary precision establishes inclusion.
Ambiguous partial boundaries or mixed query/interval domains are unresolved.
Overlapping specified intervals express a union; declared disputed alternatives
remain unresolved. Unknown/disputed claims appear in a separate unresolved group.
Temporal applicability does not establish truth or change class, uncertainty,
evidence access or lifecycle. Retired records remain inspectable at past world times.

Temporal scope is material to identity. Admission remaps its evidence IDs, merges
additional support only for the same supplied temporal scope, and cannot silently
overwrite an existing ID with another temporal proposition. A meaning-changing
replacement needs a new ID while preserving the original claim. Metadata-only
annotations preserving an already scoped statement may retain the ID through
reviewed maintenance. Dates still belong in the self-contained statement when
material; the annotation is not a substitute for that requirement.

Protocol 1.1 adds this optional claim field; old 1.0 submissions and canonical
records remain valid and immutable. Source and connector schemas are unchanged.
Upgrade repository governance before using the extension; installing a plugin does
not migrate existing repositories or reinterpret their dates. The compiled wrapper
format stays 1.0, preserving native fields, with compiler/policy fingerprints updated.

Timestamp reference: [RFC 3339](https://www.rfc-editor.org/rfc/rfc3339.html) and
its [RFC 9557 offset clarification](https://www.rfc-editor.org/rfc/rfc9557.html#section-2).
`-00:00` retains unknown local-zone context while specifying a known UTC instant;
the original offset spelling remains in the source annotation.

## Evidence and sources

Every claim has an evidence record, including assumptions. Evidence can explicitly
record an unsupported assumption and its origin; a required field is not permission
to fabricate external support. Source records preserve title, source type, URI where
available, date where known, a location anchor, the relevant excerpt and whether the
source was actually inspected. An inaccessible citation is `not_retrieved`.

Evidence records distinguish external observation, reported statement, simulation,
derivation and assumption. They preserve limitations, source IDs, independence,
claim backlinks and **joint premise sets**. A conversation can establish that a
person/agent stated something; it is not independent verification of its content.
A second paper copying the first is not independent replication.

Claims and evidence link both ways; the admission tool maintains those backlinks.
A source may be referenced by several evidence records. Never promote confidence by
counting repeated summaries of the same underlying observation.

## Source ancestry (schema/protocol 1.2)

A source may have optional reviewed `ancestry` metadata: `status` (`original`,
`derived` or `unknown`), `parent_source_ids`, and nonempty limitation `notes`.
Absence means unknown. A declared original has no reused parents; a derived source
requires at least one known parent. Unknown may preserve partially known parents
without inventing the missing lineage. All references resolve to source records;
self-links and cycles are invalid. Existing IDs, excerpts, locators and inspection
status remain unchanged. An unavailable upstream source may remain unknown or be
represented by an honestly anchored `not_retrieved` source; never invent its passage.

Optional `version` identifies the source version; `content_sha256` is a lowercase
SHA-256 digest of explicitly identified exact content bytes. Do not present a hash
of a title, normalized excerpt or guessed content as a whole-source fingerprint.
A publisher-declared digest can be retained without pretending that the source was
retrieved; preserve the limitation in notes and the actual access status.

Declared parent links and matching declared digests establish metadata relationships,
not truth or independent observation. Same-URI and repeated-excerpt cues remain
heuristics. Different URLs, missing flags or declared originals do not establish
independence either. Reviewers inspect supplied support and scope; reports never
automatically promote evidence, alter uncertainty or retire a record. Preserve joint
premise sets when tracing evidence through earlier claims.

Protocol 1.2 adds only this optional source field. Immutable 1.0/1.1 inputs and older
canonical records remain valid; old inputs cannot retroactively acquire new fields.
Adopt the extension through repository governance before submitting it.

## Connectors

Keep two canonical types initially:

- **dependency**: `from` is the dependent claim, `to` its premise; failure of the
  premise may invalidate the dependent. The active dependency graph is acyclic.
- **coupling**: contextual influence while both assertions can remain independently
  valid. Couplings may form cycles; no duplicate reverse record is required.

Retain `spec` as `nature:weight:direction`: structural/economic/regulatory/narrative/
temporal, strong/moderate/weak, inward/outward/balanced. Direction is interpreted
from `from`; dependency direction is always determined by its endpoints.

Each connector has `reason`, its own `uncertainty`, `evidence_ids`, and lifecycle.
A `reason` must explain the mechanism. A shared topic, word, or source is a discovery
hint, not proof of a substantive relationship. Do not force a support/challenge
relationship into these types when it does not fit; record an open question and a
proposed ontology change instead. The types can expand through governance review.

`graph/R-*.yaml` is the single canonical edge representation. No manually maintained
TTL copy or mandatory graph database is needed. Reverse traversal is derived.

## Questions and answers (schema 1.3)

A question may declare an optional `space`: the finite set of answers it
distinguishes. A `categorical` space lists at least two values. A `numeric` space
has `low`, `high` and `step`, and may name a `unit`; `step` is the precision that
matters for the question, and the range must span a whole number of steps. Numbers
are plain decimal text, never binary floats. Absence of a space means the question
is not measurable, never that every answer is admitted.

Optional `focus: true` marks a question the repository is currently trying to
resolve. It is a reviewed declaration of attention, not a statement about any claim.

A claim may declare optional `answers`. Each names a `question_id`, the part of that
question's space the claim's statement admits (`values` for a categorical space,
`ranges` of `{low, high}` for a numeric one) and nonempty `evidence_ids` drawn from
the same claim's evidence: the evidence that bounds the answer. A claim gives at
most one answer per question. A range admits every cell it touches, so precision
finer than the step adds nothing. Absence means the claim answers nothing declared.
A declaration stays small: at most 40 characters per number, 64 ranges per answer
and 1,024 values per space or answer.

An answer restates, in the question's terms, what the existing statement already
says. It must not be narrower than the statement and its evidence support. It does
not establish truth or change class, uncertainty, valid time, evidence access or
lifecycle. No field records whether one claim supports or opposes another:
repetition, narrowing and disagreement are derived from the admitted sets
(`docs/INFORMATION.md`). Claims that cannot all hold leave the question unresolved.
Nothing is voted on; only a reviewed change settles it. Claims judged equivalent
should give the same answers; the ledger reports any that do not.

The compiler checks structure and references: the question exists and declares a
space, the answer fits that space, and its evidence is the claim's own. It cannot
check that the declaration is right.

Adding or correcting an answer, adding a space to a question that had none, and
setting `focus` are metadata-only and keep the record's ID through reviewed
maintenance. Changing a declared space changes what every answer to it means, so it
needs a new question ID and reviewed retirement of the old question. Retired
questions keep their answers inspectable and are not measured.

Schema 1.3 changes canonical claim and question records only. Contribution protocol
1.2, the installed plugin and the compiled wrapper format are unchanged, so a
contribution cannot carry these fields yet: they enter through reviewed maintenance.
Letting contributions carry them is a separate protocol change and plugin release.

## Protocol versions

A protocol version describes the structure of a contribution; an edition
describes its content. A new version only adds fields. A field is deprecated
before it is removed, is removed only in 2.0, and is never renamed or reused for
another meaning. Earlier versions stay valid, and a world accepts a new version
through governance before any contribution uses it.

## Claim envelopes (schema 1.4)

A claim envelope is the claim's main structured record: the statement restated in
typed parts. It sits on the claim as the optional `envelope` field, beside the
statement, which stays the human-readable form. An envelope restates what the
statement and its evidence say; it never strengthens, generalises or adds to them.
Its parts are all optional:

- `scope`: where the claim holds, twice over. `observed` is where the evidence was
  gathered; `asserted` is where the claim says it applies. Each has `population`,
  `interventions`, `comparators`, `setting`, `conditions` and `time`, as written,
  and `quantities`: each dose, duration, age or sample size the scope states, typed.
- `outcome`: what the assertion is about: `name`, `measurement`, `metric`, `unit`,
  `time_point` and `comparison`, as written. Units are never converted. The
  `time_point` may be typed: a `value`, its `unit` (day, week, month or year) and
  the start it is counted `from` (randomization, start or end of treatment, or
  another the study names), as in week 6 from the start of treatment. Each part
  may be unknown, unreported or not applicable, and a span may tie the value to the
  statement. A time point the study gives in words only stays text. From schema
  1.6 an outcome may list the `scale` ranges its statement states, each with a
  `low` below its `high`, as numbers, and the scale's `name` when the statement
  gives one: "an objective pain scale (0–10) or visual analogue scale (0–100)" is
  two scales, 0 to 10 and 0 to 100. A scale is carried only when the statement
  states it; an outcome without one states none.
- `assertion`: the `relation` (causal, associative, descriptive, comparative,
  predictive or existential), the `value`, the statistical `uncertainty` and the
  statistical `test`.
- `design`: the `study_ids` of the study records the evidence comes from.
- `provenance`: the claim's own `evidence_ids` and `source_ids`, and a `derivation`
  saying whether the value was `reported` or `calculated`, with the method and its
  inputs.
- `assessments`: study bias, bias from missing results and certainty of the
  evidence. Each names its `method`, its `judgement` as decided and who decided it
  (`decided_by`). A study-bias assessment judges one study and always names it in
  `study_id`, one of the envelope's `design.study_ids`.

A value has a `type`, and each type has one shape:

| Type | Fields | Example |
| --- | --- | --- |
| `quantitative` | `number` | an increase of 23% |
| `interval` | `low`, `high` | an increase of between 15% and 31% |
| `distributional` | `statistic`, `centre` | a mean of 23% |
| `directional` | `direction`: increase, decrease or no_change | an increase |
| `boolean` | `present` | present |
| `qualitative` | `text` | altered morphology |
| `group_comparison` | `outcome_kind`, `groups`, `proportion_scale`, `estimate` | 27/35 versus 20/34, risk ratio 1.31 |
| `reported_values` | `entries` | 24.0% printed beside a count of 75/314 that gives 23.9% |

The assertion carries the numbers the statement states, and only those. A value
the producer calculated from the statement's numbers, such as a risk ratio from two
groups' counts, belongs in the assertion only when the statement states it, as a
group comparison's `estimate`; when it does not, the value stays with the producer's results and the assertion's
`value` is left out or `unstated`.

A group comparison sets each group's result side by side. Its `outcome_kind` is
`binary` or `continuous`, and each of its `groups` has a `role`, `intervention` or
`comparator`, or `unstated` when the producer cannot tell which, and an optional
`name`. A binary
group carries its `events`, its `total` and its `proportion`, and the comparison
then says whether proportions are a `percent` or a `fraction` in
`proportion_scale`. A continuous group carries its `mean`, its `sd` and its `size`.
Any of these may be `unstated` while the rest are kept: "18/20 (90%)" is a binary
group with events 18, total 20 and proportion 90, and "92.1% of 38" one with
proportion 92.1 and total 38.

From schema 1.5 a group comparison may carry the effect `estimate` its statement
states beside the groups. Its `measure` is `risk_ratio`, `odds_ratio`,
`hazard_ratio`, `risk_difference`, `mean_difference`,
`standardized_mean_difference`, `ratio_of_means`, or `{"other": "<name as the
study gives it>"}`. Its `value` is a number, and its optional `interval` has a
`level`, a `low` and a `high`, each a number; a level the claim does not state is
`unstated`, as in a 1.4 confidence interval. "20/119 versus 49/118, risk ratio
0.41 (98.6% CI 0.23–0.71)" is a binary comparison of two groups with a risk
ratio of 0.41 and an interval at level 98.6 from 0.23 to 0.71. The estimate is
carried only when the statement states it; a comparison without one states no
estimate, so it has no `unstated` form.

From schema 1.6 a `reported_values` value records one quantity its sources report
two or more ways, such as 40% in a trial's full results and 48% in its abstract.
Each of its two or more `entries` has a `value`, a number, and where it was
`reported_in`: the `abstract`, the `body`, a `table`, a `figure`, or `{"other":
"<place as the claim names it>"}`. An entry may give its `unit` and its `basis`,
`reported` when the source prints it or `calculated` when it is computed from the
source's numbers, as 23.9% is from 75/314. The entries describe one quantity, so
they are not groups set side by side.

A `test` records a statistical test the statement reports: the `statistic`, which
is `p` unless the statement names another, the `comparison`, the `value`, and the
`test` used when the statement names it. The comparison is `=`, `<`, `>`, `≤` or
`≥`; schema 1.4 and earlier allow only `=` and `<`. "p = 0.16" is
`{"comparison": "=", "value": {"decimal": "0.16"}}`, "p < 0.05" uses `<`, and
"P>0.05" uses `>`.

A scope quantity is a dose, duration or age the scope states, in `kind`. It has a
`unit` as written, a single `value` or a range from `low` to `high`, and may name
its `subject`, such as the intervention a dose or duration belongs to, and a
`statistic` when it summarises a group, such as a mean age. "aged 6–16 years" is
an age from 6 to 16 years, "inulin 900 mg daily" a dose of 900 mg of inulin, and
"mean age 43.5 years" an age whose value is 43.5 and statistic is mean. A
`sample_size` is a whole count of people with what it counts as its `unit`: "76
patients" is a sample size of 76 patients. It is a total, or one count per
`analysis_population` (`intention_to_treat`, `per_protocol`, `{"other": "<name as
the study gives it>"}`, or unstated), so "38 randomized per arm and 24 per-protocol
completers" is two sample sizes. For each subject and unit, a scope can give
one total and one count per analysis population. The observed and asserted
scopes each have their own counts. Only a sample size names an analysis population.
A number the statement writes with a power of ten, such as 5 × 10^9, is written
out in full, 5000000000, and its span is the words that write it.

Statistical uncertainty is typed as the source reports it: a `confidence_interval`
with its `level`, `low` and `high`, where from schema 1.6 the level may be a number
with its span, as an estimate's interval level is, and a plain decimal stays valid; a `standard_deviation` or `standard_error` with
one `number`; an `interquartile_range` with `low` and `high`; a `range` with the
`minimum` and `maximum` the study reports, often given beside a median in small
studies; or `other`, with one `text` holding the precision exactly as the study
names it, such as a coefficient of variation or a 10th–90th percentile interval.
Resolvent keeps an `other` as given and never calculates with it. `other` is only
for a form the study names: a value whose kind the study does not state, such as
"± 2.1" with no label, keeps its `number` with the `kind` unreported, and is never
treated as a standard deviation. A distribution's
spread, such as "mean 23%, SD 4%", is the mean as a distributional value and the SD
as its uncertainty. Statistical uncertainty is a property of a number. The claim's
ordinal `uncertainty` and the envelope's assessments are separate judgements, and
none of the three is derived from another.

Every number is exact decimal text in `decimal`, as answer ranges are, so `0.10`
stays `0.10`. A number may carry a `span`: its `start` and `end` in the statement,
counted in Unicode code points with the end excluded, and the `text` found there.
The span must quote the statement exactly at that position. The number must
match the decimal in sign, digits and decimal point. A leading plus and the
minus sign − are allowed. Thousands may be separated by a comma, thin space,
non-breaking space or narrow non-breaking space. The same separator must divide
the integer into groups of three digits after the first one to three digits.
An ordinary space can separate two different numbers, so it does not count as
a thousands separator.

From schema 1.6 a span may also write the same value with the same sign but a
leading point or trailing zeros: ".107" writes 0.107, "-.5" writes -0.5 and
"995.20" writes 995.2, while "995.20" never writes 9952 or 99.52 and ".107"
never writes -0.107. Contributions under 1.0 to 1.5 keep the exact rule. A
canonical claim's spans are read under 1.6 only when a run that changed the
claim, or whose support its `history` keeps, sent an edition under 1.6 up to the
one recorded. A claim a 1.6 edition wrote keeps that reading when a later 1.4 or
1.5 edition withdraws or replaces it.

A power of ten is valid when its value equals the decimal exactly. The mantissa
may carry a sign. It may be followed by ×, x or · and 10 with the exponent
after ^ or in superscript. The form 5e9 is also valid. Both 5e9 and 5 × 10^9
represent 5000000000.

An envelope's numbers hold together: each low is at most its high and each
minimum at most its maximum; a confidence level lies above 0 and at most 100; a
standard deviation or error, a dose, duration, age or sample size, and a group's
events, total, SD and size are never negative; a binary group's proportion lies
within its `proportion_scale`, 0 to 1 or 0 to 100; a risk, odds or hazard ratio
or a ratio of means, stated as an estimate, lies above 0 with its interval's
bounds; each scale an outcome is measured on runs from a low below its high; no
scale or reported value is given twice, whatever its spans; and the groups of
one comparison, like the groups of one study design, have distinct names.

Partial specification has four states. An absent part or field was not recorded.
A field set to `{"state": ...}` was checked. Its value may be `unknown`,
`unreported` by the source or `not_applicable` to the claim. A note may explain
why. Each state applies to one field. A confidence interval can keep its bounds
when the level is missing. A calculated value can keep its inputs when the
source omits the method.

A value must specify its `type`, and a derivation or assessment must specify
its `kind`. An uncertainty may keep its number when the source leaves its
`kind` unreported. A number must give its `decimal`. Spans, identifiers and
references must be complete when present. An empty envelope is valid.

Schema 1.4 defines the envelope in `docs/schemas/submission.schema.json`, and
earlier versions reject the field. Core 1.18.0 accepts version 1.4. Schema 1.5
adds a group comparison's `estimate` and the comparisons `>`, `≤` and `≥`, which
1.0 to 1.4 reject; core 1.20.0 accepts version 1.5, and a 1.5 contribution keeps
envelopes, study records and editions as a 1.4 one does. Schema 1.6 adds an
outcome's `scale`, a confidence level written as a number, the `reported_values`
value and the span forms above, which 1.0 to 1.5 reject; core 1.25.0 accepts
version 1.6, which keeps envelopes, study records and editions as 1.4 and 1.5
do. Admission checks what the schema cannot: each
span holds its text at its position in the statement and writes the decimal, a
binary group's events are no more than its total, a ratio estimate and its bounds
lie above 0, `design.study_ids` names study records in the same contribution, the
provenance names the claim's own evidence and the contribution's sources, and an
assessment that names a study uses its ID in `design`. The canonical claim keeps the
envelope with every reference replaced by a canonical ID, and its studies by
[study record](#study-records-schema-14) IDs, and its spans still hold in the
claim's statement. A candidate with an envelope joins an existing claim only when
that claim has no envelope or the same one, and its spans hold in that claim's
statement; otherwise it becomes a claim of its own. A candidate without an envelope, such as one from
a contribution before 1.4, joins a claim as before and leaves its envelope as it
is. The existing claim fields remain, and are deprecated only once readers
use the envelope.

## Study records (schema 1.4)

A study record describes one study once, for every claim that rests on it. A
contribution lists them in the optional top-level `studies`, and an envelope's
`design.study_ids` points to them.

A study's `id` is one of the identifiers it already has, used as given with a
lowercase prefix: a registration number prefixed with its registry, such as
`nct:NCT01234567` or `isrctn:ISRCTN12345678`, a report's DOI, such as
`doi:10.1056/…`, or a report's OpenAlex work ID or PubMed ID, such as
`openalex:W2741809807` or `pmid:31043290`. The contribution refers to the study by
it.

`identifiers` lists everything known: every `registrations` entry, and for each of
the study's `reports` its `doi`, `openalex` and `pmid` where known, whether it is
the `main` report, and the `source_ids` of the sources that hold it. A study with
reports names exactly one as `main`; the schema checks that one is, and admission
that no second one is. A producer sends every registration and report identifier
the study has, at least one, and the `id` is one of them, which admission checks.
Records that share any identifier are the same study. A contribution lists each
study, each of its groups and each shared outcome once.

The producer never chooses the study's key. Resolvent assigns it from the study's
identifiers in a fixed registry order, never hashed:

1. its registration numbers, sorted;
2. the main report's DOI, OpenAlex ID and PubMed ID, in that order;
3. each other report's DOI, OpenAlex ID and PubMed ID, in that order, report by
   report in the order listed.

When several runs' records describe one study, their main reports come first, in
the order the records arrived, and then their other reports. The first identifier
is the key; the others are aliases. When two records turn out to be the same study, the key that comes first
in that order wins, and the other stays an alias that still resolves. A study one
run sends that shares an identifier with one canonical study record joins it, and
the key is assigned again over every run's identifiers, so a later run that adds a
registration number re-keys a study first keyed by its DOI. A study that shares
identifiers with two or more records is refused, so a person decides which study it
is.

`design` holds the study's `type`, `population`, `sample_size`, `groups` with their
sizes, `controls`, `procedures`, `analysis` and `funding`, each as reported or in
one of the unstated states. Counts are integers.

`sharing` lists the other studies this one shares `participants` or `data` with.
A link cannot point back to the same study through any of its identifiers.
Each outcome appears once per analysis population on the link.
For each outcome they share, a link records the `shared` count, this study's
`size` and the other study's `other_size`, all counted for that outcome. The
`outcome` names it by `name` and `time_point`, and by `measurement` where two
measurements of the same outcome differ, because overlap can differ between
them: HbA1c at 12 weeks and HbA1c at 24 weeks are separate entries. An unknown
count is `{"state": "unknown"}`; it still names the outcome, so the link stays
visible. Each entry names its `analysis_population` (`intention_to_treat`,
`per_protocol`, `{"other": "<name as the study gives it>"}`, or unstated), because a
study can report one outcome for more than one population, such as 446 by
intention to treat and 416 per protocol. These counts are the inputs to worth.

Admission stores each study as a canonical study record, `studies/T-<id>.yaml`,
described by `docs/schemas/studies.schema.json`. It holds the assigned `key`, its
`aliases`, every run's record as that run sent it (`records`) and a log of every
match and the identifiers it rested on (`matches`). Canonical claims point to the
record's `T-` ID, never to its key, so a key that changes rewrites no claim. The
key a producer sent stays in its input artefact as sent.

## Editions (schema 1.4)

An edition is one complete version of a run's contribution. A version describes
the structure of a contribution; an edition describes its content. A correction to
an existing run arrives as its next edition: the whole contribution again, under
the same run `id`, never a patch.

The optional top-level `edition` has a `number` and `replaces_sha256`. Edition 1
replaces nothing, so its `replaces_sha256` is null; an absent `edition` is edition 1.
Edition *n* replaces edition *n* − 1 and carries that edition's digest: the
lowercase hexadecimal SHA-256 of its JSON object serialised with sorted keys, no
whitespace between tokens, and non-ASCII characters as UTF-8. This is the same
digest a closure records as `submission_sha256`.

An edition never changes once sent; a later one replaces it, and the earlier
edition stays byte-identical. `parent_run_id` keeps its meaning: continued research
is a new run linked to its parent. Until a world accepts 1.4, a correction is still
a new run linked through `parent_run_id`, and so is a correction of a run admitted
under 1.0 to 1.3, which keeps no edition copies, until autonomio/resolvent#100.

The latest edition is at `input-artefacts/RUN-x.json`. Every edition, the first
included, is kept at `input-artefacts/editions/RUN-x/<n>.json`. The producer sends
only the contribution: admission writes the copy of the edition it admits as the
exact bytes of the file it admitted. The contribution keeps the exact bytes of its
latest copy: CI refuses a change that makes them differ. The next edition's `replaces_sha256` is that copy's
digest, as defined above. A multipart
contribution's copy keeps its manifest and parts, as `<n>.json`, `<n>.part-01` and
so on. Each admitted edition has its own closure at
`briefs/closed/editions/BC-x/<n>.yaml`; the closure
of the latest admitted edition is also at `briefs/closed/BC-x.yaml`. A closure of
a 1.4 or later contribution is closure schema 1.3 and names its `edition`. The next edition
can be sent once the one before it is closed; until it is admitted, the run awaits
admission. Earlier editions and their closures never change. A query reads each
closure once, alongside the edition it admitted. If an author later changes a
rejected claim, the research record still shows the words the reviewer rejected.

A source or evidence record keeps its ID across editions while its contents and
the records it points to stay the same. Changing either gives it a new ID.
Earlier claims and history entries still cite the original records.

Each claim a 1.4 or later contribution creates or changes records that edition in
`edition`. When another run adds evidence, the claim’s `history` keeps the
support it had before that run joined. A run using an older protocol can add
evidence without changing the last 1.4 or later edition recorded on the claim.

The editions of one run may move between 1.4, 1.5 and 1.6 in either direction:
each edition is checked under its own version. An edition that only adds an
estimate, a wider comparison, a scale, a level's span, reported values or a span
in a 1.6 form changes the claim's envelope like any other envelope change:
a claim held by this run alone keeps its ID and its earlier envelope in `history`;
a claim other runs also support stays as they hold it, and this run moves to a new
claim linked to it.

A later edition treats each claim the run sent before as follows:

- **Sent again with the same statement, class and uncertainty**: the claim is
  updated in place if this run alone supports it. The new evidence, envelope
  and valid time replace the earlier ones. If another run also supports the
  claim, its envelope and time scope stand, whoever first made the claim.
  The new edition can replace its own evidence. The claim's `history` keeps
  the earlier record whenever its support changes.
- **Sent with a changed statement, class or uncertainty, or with an envelope or
  time scope that differs from a shared claim**: the earlier claim is
  released and the candidate is admitted as a new claim with a new ID, or joins
  an existing claim that already says the same, as any candidate does. When the
  earlier claim is withdrawn, its `replaced_by` names that claim, and that
  claim's `replaces` lists it; several withdrawn claims can name one
  replacement. An existing claim joined this way keeps its statement and grade,
  gains the run's evidence, and goes to maintenance to reassess its grade. No
  statement or grade changes in place.
- **Missing, rejected or deferred**: the claim is released.

Several candidates can support one claim. If any still supports it, the run
keeps the claim. Otherwise the first of those candidates admitted to a new
destination, in submission order, gives the reason for release and names the
replacement if the claim is withdrawn. A rejected or deferred candidate never
takes precedence over an admitted one.

When one run moves its support away from a shared claim, the other runs still
support it. The claim stays active. Its history keeps the previous evidence,
envelope and time scope, with `moved_to` naming the destination. The new claim's
first history entry records its opening evidence and names the shared claim in
`moved_from`. If the destination already exists, its history gains an entry
showing what it held before the transfer.

Both entries name the run and edition that moved the support in `moved_in`.
The snapshot retains its own submission ID and edition. If the destination
predates editions, the transfer dates the entry and the snapshot shows the
evidence the destination held before the transfer. The `statement_changed` flag records whether the run changed the wording, ignoring differences in
spacing. A change to the envelope alone leaves this flag false. Each destination
has its own link. The closure still records the release.

A released claim left with no other run's evidence is withdrawn: its state becomes
`withdrawn` and it never changes again. One that keeps other runs' evidence stays
active without this run's. The closure lists each in `releases`, with the claims
that use it as an evidence premise. A released claim that stays active has lost
evidence, and its worth may have changed, so maintenance reassesses its grade;
maintenance also rechecks each of those dependents. Both stay in the maintenance
workset until a completed maintenance pass created after the edition reviews them.
The pass records the claims it reviewed in `reviewed_claim_ids` and the editions
that prompted the work in `reviewed_editions` (for example, `BC-…/2`). Only
editions already admitted on the base qualify. This also applies to changes in
worth. An earlier review of the same claim cannot clear a later edition's work
by date alone.

An answer stays on an active claim only while the claim keeps all the evidence
that answer cites. If an edition removes or replaces any of it, the previous
answer stays in the claim’s history with its original citations. The closure
lists the claim in `answer_rechecks` so maintenance can review the answer.

A question ID keeps its wording across editions, even when an edition omits it.
Give a reworded question a new ID so earlier answers retain their meaning.
Resending the same question preserves its reviewed answer space, focus and
status. Omitting a question or relationship retires it. If the omission alone
caused its retirement, sending it again restores its previous state. A resolved
question stays resolved. A later review takes precedence, including an explicit
decision to retire the record.

The closure lists records retired solely by omission in `retired_by_omission`.
Each entry keeps the previous state and the number of completed reviews so
admission can tell whether anyone reviewed the record while it was absent.

Each edition's closure keeps the original decisions in `admission_decisions`.
Their digest covers the decisions as submitted, before admission resolves local
IDs, merges matching claims or adds follow-up work. The compiler checks the
digest and repeats admission on the accepted base, using the recorded completion
time. An input can cite an existing claim only if that claim already exists
when admission begins. When a PR admits several runs, the compiler checks
each resulting state before admitting the next run. A claim can be reassessed
while active and withdrawn later in the same PR. The withdrawal cannot excuse
an unsupported grade at the earlier step. A first reassessment needs
the claim's grade on the base branch. If one run creates a claim and another
would reassess it, merge the first run before submitting the second PR.

Maintenance can review a claim’s grade and answers. Only admission can change
its envelope, edition or history.
Every record the writer produces must match the proposed change, including
the sources, evidence, study records and closure. The edition named on a claim
or in its history must have admitted or released that claim.

A later edition's record of a study replaces the run's earlier record
in the canonical study record. When a later edition no longer sends a study, the
run's earlier record stays, marked with that edition in `withdrawn_in`, and no
longer counts toward worth. Its sharing links retain the identifiers of the
edition that supplied them. Only active records resolve sharing against current
aliases. A record stays withdrawn only while no later edition of the
run sends the study again. A study every run has withdrawn counts for nothing: it
adds no study to worth and is not listed in the worth report. A claim the run sends again after dropping or changing
it gets a new ID, so a withdrawn claim never comes back.

Candidates that join one claim in an admission, from the same edition or across
runs, must agree on its envelope and time scope; a candidate that differs from
what the others gave the claim becomes a claim of its own.

## Worth (schema 1.4)

Worth is the number of independent studies a claim's evidence amounts to. It is
computed from the study records in the envelope's `design.study_ids` and is never
supplied as a number. For each pair it uses the sharing entries for the envelope's
outcome: the entries whose `name` equals the envelope's `outcome.name`, whose
`time_point` names the same time as `outcome.time_point`, and whose `measurement`,
where they give one, equals `outcome.measurement`. Two time points name the same
time when they are the same text, or when their values are the same number and
their units are the same, whatever their spans, and their starts are the same or
either start is unstated. Two named starts are the same when their names are
equal ignoring case, or when one name ends with the other as whole words:
"discharge" and "emergency-department discharge" are the same start, "hospital
discharge" and "emergency-department discharge" are not. A named start is never
the same as a listed start such as `randomization`, and any other two stated
starts never match. The rule is not transitive: a claim's "discharge" matches
entries at both "hospital discharge" and "emergency-department discharge", and a
pair with counts from both is flagged and uses the larger overlap. Text that is
only a number and a unit, such as "6 weeks", has that value and unit and no
stated start; other text matches only the same text. A claim's own time point,
such as 6 weeks from randomization, therefore matches shared counts recorded at
6 weeks with no start. An outcome whose time point is unstated, or typed with its
value or unit unstated, matches no entry. A link may be on either study's record
or on both.

A pair judges its entries within one analysis population: intention to treat when
any entry gives it; otherwise the one population entries on both studies' records
give; otherwise the only population given. Entries for other populations are
neither duplicates nor disagreements. When none of these settles it, every entry
counts and the pair is flagged for review. The worth report names the population
each pair used, or null when none settled it.

For two studies, the correlation between their results is taken as its upper
bound: the shared count divided by the square root of the product of the two
sizes.

    correlation = shared ÷ √(size × other_size)

The pair is worth 2 ÷ (1 + correlation). Studies with no sharing link have a
correlation of 0, and two of them are worth 2. Entries for the same pair and
outcome that agree, with the same shared count and the same two sizes, count as
one. When they disagree, including entries from different runs, the pair takes the
highest correlation any of them gives and is flagged for review. A pair whose
shared count for the outcome is unknown has a correlation of 1 and is worth 1 until
the count is known. The count is treated as unknown when an entry marks it or
either size unknown, when the link has no entry for the outcome, and for every pair
when the envelope does not state its outcome's name and time point. A typed time
point with any part unstated, its start included, is not stated for this rule:
it matches entries with the same value and unit, but two of its studies with no
link between them count as unknown rather than independent. One exception
applies when a matching entry gives either size as zero. The groups then share
no participants, even if the other size or the shared count is unknown, and the
correlation is zero. A shared count larger than either size is invalid.

A set of *n* studies is worth

    n² ÷ (n + 2 × the sum of the correlations of each pair)

which is the same as dividing by the sum of the correlations over every ordered
pair with each study counted against itself as 1. For two studies it reduces to
the pair formula. One study is worth 1.

| Studies | Sharing | Worth |
| --- | --- | --- |
| 1 | none | 1 |
| 2, 100 and 100 participants | none | 2 |
| 2, 100 and 100 participants | 10 shared | 1.82 |
| 2, 100 and 100 participants | 12 shared | 1.79 |
| 2, 400 and 100 participants | 40 shared | 1.67 |
| 2 | count unknown | 1 |
| 3 | one pair shares a tenth | 2.81 |

Worth is compared exactly, never in binary floating point: two equal studies
sharing a ninth of their participants are worth exactly 1.8, which floating point
computes as 1.7999999999999998. Worth replaces evidence `independent` in the rule
for low uncertainty, with a floor of 1.8, so that one study never qualifies and two
studies of similar size qualify when they share at most about a tenth of their
participants. The rule applies to every claim whose envelope names its studies,
computed in the canonical model from every run's records of them. A claim whose `design` is unknown,
unreported or not applicable cannot be low until its studies are known,
whatever its evidence. A claim
with no envelope, or an envelope without `design`, keeps the rule of independent
inspected evidence. `independent` is deprecated for claims that name their
studies.

A run may propose low uncertainty for a new claim whose worth is below 1.8, on
its own study records or on the combined records of every run. The run is still
admitted: the claim starts at medium and enters the maintenance queue. The claim's
`admission_uncertainty` records the run and edition, the requested and assigned
grades, and the worth calculation with the studies, shared counts and sizes.
The closure keeps the same calculation in `worth_reassessments`. Its
`operation_id` is null because the claim had no previous grade.

Query results and research-state exports keep this original calculation on the
claim and show its current `worth` separately. The producer's request stays in
the assessment history. The current assessment uses the assigned grade until
a reassessment changes it. If later evidence brings worth to 1.8 or more,
maintenance can raise the claim to low uncertainty.

A later run can reveal sharing that lowers an existing low claim's worth below 1.8.
The run is still admitted. Its admission lowers each such claim to medium through a
reassessment operation in its closure, so the claim reads as medium everywhere from
that moment and the previous grade stays in the operation's history. The edition closure (schema 1.3)
lists each in `worth_reassessments` with the run and edition, the worth and the
numbers behind it, and the sharing entries the run sent between studies
counted in that calculation. A reassessment operation can cover up to 200 claims. Each claim keeps
its own calculation and grade history. Scheduled maintenance puts these claims
first until a later reassessment replaces the admission's or a completed
workset reviews them.

A claim recorded at low can also fall below 1.8 with no record changing, when a
later core changes the worth rules: core 1.21.0's time point matching can count
an entry for another analysis population that earlier matched nothing. The
world stays valid. Until a reassessment changes its grade, the claim counts as
medium: query views, searches, the research index, research-state exports and the
information ledger of the current records give it as medium, while the ledger of
a past revision measures it as recorded then, and its current assessment carries
`awaiting_reassessment` with the recorded grade, the grade it counts as, the
reason and its worth with the numbers behind it. The maintenance queue lists it.
The next admission lowers it to medium through a reassessment operation in its
closure, as for sharing a run reveals. A reassessment, an admission or any other
change that writes a claim at low, or gives a low claim a new envelope, still
needs its studies worth at least 1.8.

Query views and research-state exports show the worth of each claim whose envelope
names its studies: `exact` as a fraction where it is rational, `decimal` to four
places, `at_least_1_8`, the `studies` by `T-` ID and key, and for each pair whether
it is `linked`, the `shared` count, the first study's `size` and the second's
`other_size`, the `correlation` exact and to four places, and whether it is
`flagged` for disagreeing entries or `unknown`.

## Identity and history

UUID-based global IDs avoid collisions between concurrent researchers. Each
contribution is a `RUN-<32hex>` UUID, with local candidate IDs (`c1`, `e1`, `s1`).
Admission deterministically maps them into globally unique IDs. Retrying the same
run is idempotent. Continued or corrected research uses a new run and `parent_run_id`.

Merged contributions, closures, archived research phases and completed maintenance
records are immutable. Canonical assertions may gain evidence or be reassessed via
PR. Meaning-changing replacement gets a new ID; preserve the original. New claim
retirements are rejected; legacy retired claims remain readable. Neither a new ID
nor an equivalence decision redirects existing dependencies or moves evidence.
Different propositions coexist; explicit reassessment changes their credibility.
There is no new replacement-status field or automatic choice of a current proposition.

## Corrections to frozen report passages

A new contribution may identify a single passage using protocol 1.3's optional
`report_passage_target` and `parent_run_id`. The parent must already be closed
on the accepted base of the same world. The target's `submission_sha256` is the
closure's digest of the normalized submission of an admitted edition of the
parent, kept when later editions follow, distinct from any hash of
a downloaded file or report object. A producer-defined `report_id` identifies
one frozen report supplied by or deterministically reconstructed from that
immutable submission. `passage_id` identifies one passage in that report.
Both IDs are case-sensitive, with 1 to 128 ASCII characters. They start with a letter or digit and may
contain letters, digits, periods, underscores, colons or hyphens.

A passage correction follows ordinary admission and independent review, including
when it introduces zero claims or carries a producer receipt. The compiler checks
the parent and its digest. The reviewer verifies that the producer's IDs resolve
uniquely to the intended passage in the identified version. A report reconstructed
from the parent must use its frozen inputs to resolve these IDs.

Readers use a pinned accepted revision of the same world. Find correction
submissions and their matching closures in accepted provenance, then match the
parent run, parent closure digest, report ID and passage ID exactly. Link the
accepted correction by its own run ID beside the original wording. An unresolved
or ambiguous target leaves the report without a passage link. Multiple accepted
corrections to one passage remain individually linkable. Earlier corrections
without a target retain their existing lineage. Adding a target for an earlier
correction requires a new reviewed contribution.

## Research artifacts

During research the contribution contains a prospective brief, result and proposed
handoff. On admission, archive the brief to `briefs/open/done/BR-*.yaml`, the result
to `briefs/ready/BR-*.yaml`, and generate `briefs/closed/BC-*.yaml` from the actual
changes. These are different artifacts, not duplicate mutable model truth.

For retrospective chat capture, `brief` is null: never pretend criteria existed
before the work. All routes still receive a closure manifest after admission.

## Change signals

A change signal is observation metadata that can suggest reassessment, not an
assertion in the world model. Schema 1.0 records event type, origin, reference,
upstream revision, observed instant, content/event fingerprint, explicit affected
IDs, reason and limitations. The instant describes observation, not claim valid
time. A `model_changed` signal also identifies its prior full Git revision.

Signal identity hashes version/type/origin/reference/revision/fingerprint, sorted
affected IDs and optional prior revision. Observation time, reason and limitations
do not make the same upstream event new. The fingerprint is declared metadata; it
does not establish that content was fetched or independently confirmed.

Maintenance profile 1.1 adds required `trigger: {signal_id, signal}`. Legacy 1.0
records cannot gain a trigger. The compiler validates the payload and recomputes
its identity. New records remain pending until the usual agent processing and
independent review; the pending record cannot merge. Completed records retain the
existing immutability rule. Contribution protocol 1.2 and canonical record formats
are unchanged.

## Recent maintenance windows

Maintenance profile 1.3 adds a required `window` to a recent workset: its start
rule (`last_completed_recent_workset` or `hours`), the previous recent workset, the
start revision and its committer time (both null at the empty model), the base
revision's committer time, the hours used, and the sources and questions the
window added (`new_source_ids`, `question_ids`). Its claims, sources and questions
are those at `base_commit` absent from the start revision's tree. The window is preparation metadata taken from Git history, not
claim valid time, evidence or an independent clock. Profile 1.3 cannot carry a
change-signal trigger or `subject_ids` and remains 1.3 when completed. A completed
1.3 record has reviewed every claim in its workset. Its optional pending operations
record judgments blocked by a grouped graph dependency or evidence-premise cycle
and carry their original basis and raw cycle witnesses. Equivalence groups,
links and uncertainty change only when a reviewed maintenance record applies
those judgments. Earlier profiles remain readable.

## Nightly briefs

A completed recent pass has exactly one nightly brief, `nightly-briefs/YYYY-MM-DD.md`,
named by the UTC date of its workset's `created_at`. It is a Markdown report on how
the model moved in that window, kept beside the data roots and immutable once
merged. Its numbers and headings are generated from the completed record, and its
two written sections cite records by complete ID. A citation can name a specific
edition of a run or closure by appending its number, as in `BC-…/2`. The cited
edition must exist. A brief is not a claim, evidence,
provenance or canonical record: `load_state` and compiled packages leave it out, and
it holds nothing from outside the model.

## Recorded comparison and reassessment

Admission closure 1.1 and maintenance 1.2 may contain typed `model_operations`.
Their permanent address is the receipt ID plus `#` plus local operation ID. Results
name canonical subjects, supplied basis IDs, a reason and writer-captured read
digests. These are externally supplied judgments, not independent observations.

A comparison records `equivalent`, `overlap`, `distinct` or `unresolved` for two
claims, questions, sources or evidence records of the same kind. A correction names
the current comparison in `supersedes`; one current decision per pair and no
branching or circular history. Current equivalences form transitive read groups.
No current non-equivalence pair may occur within a group. Claims must share class
and recorded temporal scope. Source grouping preserves anchored passages, dates and
known versions; evidence grouping preserves origins, independence and joint
premises. Semantic identity remains the external agent's responsibility.

Every original ID is a stable address into its current group. The derived `id`
shown for a group is its smallest member, not a new persistent identity; it can
change as membership changes. Native records and raw relationship endpoints remain
intact. Grouping checks connector self-links and dependency/evidential cycles too.
Different legacy lifecycle states remain visible as group states; grouping never
reactivates a record or resolves a question.

Look up the supplied grade for edition N at `RUN-ID/N#candidate-id`.
Runs without editions use `RUN-ID#candidate-id`. Each reassessment
records its reason, basis, previous and new grades, and predecessor for each
claim. The first reassessment has no predecessor and starts with the grade on
the base branch. A PR can reassess a claim once. Its stored grade must match
the latest assessment. When a claim names its
studies, low uncertainty requires a worth of at least 1.8. The [worth rules](#worth-schema-14)
also cover claims that omit their design or mark it as unknown.
Relationship maintenance handles connector uncertainty separately.

Differing current member grades, or legacy merged supplied grades without a later
explicit reassessment, appear as disputed. Grouping never averages or changes
grades. Admission changes low uncertainty to medium when the combined
study records put worth below 1.8. Exact claim reuse requires the same grade,
statement, class and temporal scope. Otherwise preserve a separate claim; an
external comparison may group it. History remains retrievable after reassessment.
The grade compared is the one admission gives: a candidate sent at low whose
studies are worth less than 1.8 is matched as medium, and a claim recorded at low
that the current worth rules hold at medium answers to medium as well, so a run
sending a held claim again joins it. A request for low on a claim whose studies
are worth less than 1.8 is held at medium rather than disputed.

## Producer uncertainty metadata

A contribution's `method_metadata.claim_metadata[candidate]` may preserve the
writer's original `uncertainty`, an auditor's `uncertainty_review` and a
`freshness` review horizon. Admission uses the candidate's exported `uncertainty`
as the requested grade. The worth rules determine whether the claim can keep
a low grade. Admission records no decision about the producer's review. It stays in the immutable
contribution as separate model judgments, not independent observations. Labels are
ordinal, never probabilities; `moderate` means `medium`.

Grades can conflict only when claims merge. Admission merges still need equal
grades, and admission cannot group a reviewed claim with a claim of another grade,
so that merge moves to maintenance. There, an `equivalent` comparison joining
reviewed claims of differing grades needs a reassessment of every claim in the
merged group in the same record. The writer captures each old and incoming grade,
the basis cites the evidence and every run whose review covers a merged claim, and
each new grade is the outcome. No merged claim may end more confident than the most
confident merged grade, and lower uncertainty needs cited independent inspected
evidence of the merged claims, so repeated publications and model agreement never
promote confidence. This evidence requirement for a reviewed merge applies
in addition to each claim's own eligibility for low uncertainty. A member that
cannot hold the outcome keeps its own grade and the group reads disputed. Merges without producer reviews keep the behaviour above.

Assessment reads show each supplied grade beside the writer's label, the auditor's
recommendation and evidence, and the review horizon. A proposed prior is a
destination claim ID, never a mapped candidate ID. It is compared with the read
revision only when it is an active claim with the auditor's recorded grade, the same
class and temporal scope, and a match reason; sameness remains the auditor's
proposal. Missing, legacy or malformed reviews, missing or unavailable evidence,
duplicate raw audit rows (even with `audit_complete=true`), incomplete audits and
failed prior checks stay explicit limitations, never comparisons. A review horizon (`scheduled`,
`event_driven`, `historical` or `unknown`) prompts reassessment only. A passed date
is not falsification, uncertainty decay, retirement or valid time; automatic expiry
actions are outside this profile.
