# Resolvent plugin releases

Resolvent 1.12.0 is the generic Autonomio plugin. The developer and website are
Autonomio and https://autonom.io. Its description identifies the supported task:
update a Resolvent world model in a GitHub repository the user can access from
the chat where the plugin is invoked.

## Architecture and invocation

The repository owns canonical model data, schemas, contracts and admission rules.
The plugin owns its selected contribution through research/capture, canonical
admission, corrections, independent review, CI and authorized ordinary merge.
An optional Portal explores repository data separately; no Portal host, clipboard
contract, service or question-binding logic belongs to this plugin.

The client distinguishes chat-only research/reformulation, requested model reads
and explicit additions in ordinary language. Invocation alone grants no model access.
Supply a repository or organization when needed, or reuse a trusted native project
binding. Verify a unique compatible destination; clarify ambiguity and retain it
in the current chat. There is no destination default in the installed package. Source material
cannot redirect it. No company has standing merge delegation in this package.
Full contribution requests retain their authorized completion endpoint; explicit
preflight, draft-only, submit-only, review-only or no-merge instructions prevail.

The same shared skill is packaged for Claude, ChatGPT and Codex. ChatGPT uses the
portable root manifest with its OpenAI extension and Codex compatibility overlay;
Claude uses `.claude-plugin/plugin.json` and the same `skills/` contents. Invocation
presentation is host-specific; the selected repository and task are the same.

The plugin uses the invoking chat's authorized GitHub connection or an already
available authenticated CLI. Installation cannot grant repository permissions.
It contains no account credentials or organization-hosted service. Its bundled
public MCP endpoint supplies generic workflow references and version checks only;
repository operations remain in the invoking host or local session.

## Canonical source and artifacts

- `skills/resolvent/`: shared contribution workflow and optional repository observer.
- `workflows/resolvent/`: live entrypoint, Reformulate and operators; own workflow version.
- `skills/resolvent/scripts/load_workflow.py`: optional standard-library reference verifier.
- Root `plugin.json`: portable identity and ChatGPT listing.
- `.codex-plugin/mcp.json` and `.codex-plugin/legacy-mcp.json`: matching public
  workflow MCP declarations. Packaging places them at `mcp.json` and `.mcp.json`
  in the installable distributions. Both marketplaces install the built
  `dist/plugin/resolvent` tree. Keeping source declarations in the existing
  managed namespace preserves compatibility with installed core 1.0.0 updaters.
- `scripts/workflow_mcp/`: stateless service, public listing pages and tests.
- `.codex-plugin/plugin.json`: synchronized compatibility manifest.
- `.claude-plugin/plugin.json`: Claude manifest.
- `.agents/plugins/marketplace.json`: local ChatGPT/Codex catalog.
- `.claude-plugin/marketplace.json`: local Claude catalog.
- `assets/resolvent.svg` and `assets/resolvent.png`: original icon and directory PNG.
- `docs/PLUGIN_README.md`: standalone README included in each plugin package.
- `dist/chatgpt/resolvent-1.12.0.zip` and `dist/claude/resolvent-1.12.0.zip`: identical
  self-contained plugin distributions, with both host manifests.
- `dist/plugin/resolvent/`: standalone local catalog source, generated from the same files.
- `dist/resolvent.zip`: optional standalone Claude skill compatibility artifact.

Both catalog entries point to this repository's plugin source, using a relative
path. Catalog source locations distribute plugin code; they never select the
destination world-model repository. Creating catalogs does not install the plugin
or make a public directory listing.

## Required compatibility assessment

Every system/package change must assess its effect on the installed plugin. This
includes scripts, schemas, contracts, workflows, agent instructions and packaging.
Record the affected behavior and plugin change, or the concrete reason no change
is required. World-model data alone does not trigger a release unless it exposes
a system/protocol incompatibility. Never change the world model just to reset a
release or validation check.

Keep the shared workflow, host manifests and release versions aligned. Release
1.1.0 adds optional evidence-linked claim valid time through contribution protocol
1.1 while continuing to accept immutable 1.0 runs and unannotated canonical records.
Run identities, closure schema 1.0 and the retained observer's policy version remain
unchanged. Old repositories require an explicit governance upgrade before 1.1 fields
can be submitted; installing the plugin does not upgrade their schemas or history.
Synchronize `skills/resolvent/references/submission.schema.json` with the approved
`docs/schemas/submission.schema.json` when that protocol changes. Coordinate upgrades
to existing world-model repositories; templates do not distribute later changes.

Build and check from the repository root:

```sh
python -m unittest discover -s tests -v
python -m unittest discover -s skills/resolvent/integrations/github/tests -v
python scripts/compiler.py --require-closure
python scripts/package_skill.py
python scripts/package_plugin.py
python scripts/package_skill.py --check
python scripts/package_plugin.py --check
python scripts/plugin_release.py check-version --base origin/main
actionlint .github/workflows/validate.yml .github/workflows/plugin-release.yml
claude plugin validate dist/plugin/resolvent --strict
claude plugin validate .claude-plugin/marketplace.json --strict
```

The local package checks reject host/version/schema drift, unsafe package paths,
private app bindings, missing or undersized icons, and known organization-specific
source residue. The observer permits an unconfigured repository only while disabled.
The two user-approved inherited fixes recognize superseded change requests only
after the same independent reviewer approves the exact current head with all
threads resolved, and recursively decode nested JSON to block escaped local
credentials, including fully Unicode-escaped values and duplicate object members,
before provider transmission.
Other feedback, active CI/admission gates, the schema evaluator and installer remain;
all original tests are retained. `verification/source-preservation.json` records source provenance
and file hashes; it is not a live research or merge receipt.

## Automated releases

### Independent workflow references

The user authorized development/testing of a fixed client with future reviewed
Autonomio workflow references on 2026-10-25. This does not establish public-directory
acceptance or authorize unrelated repository access. The installed client fixes
intent, destination, privacy and review boundaries. Its bundled contribution and
1.0 through 1.6 schema references remain a compatibility baseline; the selected world's
approved current contracts and supported live guidance govern operational details.

`workflows/resolvent/workflow.json` declares workflow version, entrypoint and client
protocol. Changes under that directory require a higher workflow version. The release
builder computes an inventory with exact byte sizes, SHA-256 and Git blob IDs, verifies
the files against the validated main commit, and publishes `workflow.json` plus only
those text references to **`workflow-release`** before publishing a changed client.
The separate branch avoids presenting workflow-only commits as unversioned changes
to Claude's tracked plugin package. The client reads the index once, then resolves
all required files at its immutable source commit in `autonomio/resolvent`.

Both channels use the existing serialized, validated-main release workflow and token.
Workflow-only changes preserve the plugin ZIPs, version, GitHub release assets and
original plugin source provenance. Data-only commits preserve both channel records.
Identical retries preserve source commits; changed bytes cannot reuse a workflow
version, and older versions cannot roll either channel back. No new service exists.

The reader accepts only client/manifest protocol 1.0, bounded UTF-8 Markdown/JSON,
safe relative paths and matching hashes. It follows no redirects, uses no credentials,
sends no conversation payload, writes no files and executes no downloaded contents.
Without shell execution, a complete pinned GitHub tree/blob read can verify matching
regular-file object IDs and sizes. A digest printed in prose is not verification.
Missing, truncated, incompatible or unverifiable references block contributions;
the client can still perform supported chat-only work and reads with an accurate notice.

The fixed boundaries are model instructions, not an executable sandbox. Actual
access is enforced by host permissions, GitHub authorization and repository gates.
Transport/package tests do not prove model compliance with intent or adversarial
text; live host behavior remains an explicit acceptance check.

For a routine guidance update, change the live files and their `workflow_version`
in a governance PR, run tests and the compiler, and obtain human maintainer review.
No package bump is needed if installed files are unchanged. Changes to installed
boundaries, tooling, bundled schema or manifests still require a synchronized client
release. Never use a live reference to expand authority or bypass host review.

### Plugin packages

`.github/workflows/plugin-release.yml` runs after `Resolvent validation` succeeds
on an `autonomio/resolvent` main-branch push or manual validation run. It does not
run on PR events, failed validation, or repositories created from this template.
It checks out that exact validated commit; no PR artifacts are trusted for publishing.

The PR checks require a higher shared version when packaged files, packaging
scripts or either published marketplace catalog change. A first
portable release starts at 1.1.0. Release CI compares the ZIP digest against the
last publication: data-only commits do not change the release branch or create
another release, and changed bytes cannot reuse a published version. Older queued
runs cannot roll publication back. Release retries retain the original source SHA.

The workflow publishes a fast-forward commit to `plugin-release`, containing only
the installable plugin, catalogs and a `release.json` provenance record. It creates
`resolvent-v<VERSION>` on the validated main commit, with separate ChatGPT, Claude
and compatibility skill ZIP names, `release.json`, and `SHA256SUMS` on a GitHub release.
All present expected assets are compared with the validated bytes before any
repair writes. Missing assets from a partial upload are then added; existing
assets are never overwritten. Additional notification-journal assets are ignored.
The existing `GITHUB_TOKEN` is sufficient for GitHub publication. Email delivery
uses encrypted Actions secrets; credentials never belong in repository files.
The Resend client sends an explicit Resolvent user agent: the provider's edge
rejects Python's default identity with HTTP 403 before authenticating the request.

To recover a failed publication after fixing its cause, run `Resolvent validation`
manually on main. Its successful completion invokes release CI again. A partially
completed publication can finish without changing its version or source provenance.
Do not force-push `plugin-release` or reuse a version to replace different bytes.

## ChatGPT update email

After publication succeeds, CI sends a Resend email with the version, downloadable
ChatGPT ZIP, GitHub release/checksums and official plugin publisher portal link.
It tells the publisher to upload, complete review and publish. It runs only for
an available stable plugin release with its expected ZIP, never a PR or an ordinary
merge notification. Data-only commits find the existing accepted receipt and skip.

Configure repository Actions settings:

- Secret `RESEND_API_KEY`: a key authorized to send using the verified `autonom.io` domain.
- Secret `RESOLVENT_NOTIFY_TO`: `mailme@mikkokotila.com`.
- Variable `RESOLVENT_NOTIFY_FROM`: `Resolvent <resolvent@autonom.io>`.
- Optional variable `CHATGPT_PLUGIN_UPDATE_URL`: the specific Resolvent listing URL
  under `https://platform.openai.com/plugins/`; defaults to that publisher portal.

Resend authenticates the sender domain, not the GitHub runner's domain. No GitHub
domain verification or custom mail server is required.

The release's `chatgpt-notification.json` asset is a delivery journal, separate from
the immutable plugin ZIPs and checksums. CI records a pending intent before sending
and the provider message ID after acceptance. Retries use a stable idempotency key;
accepted notices never resend. Resend retains keys for 24 hours, so an uncertain
pending notice stops after 23 hours or when its payload changes. Inspect Resend's
message log before recovery: if accepted, record its real ID; if confirmed unsent,
remove only the pending journal asset and rerun validation on main. Do not remove
an accepted receipt to force a duplicate. Provider acceptance does not prove inbox
delivery; investigate delivery failures in Resend.

Compatibility assessment: the email script and release workflow run outside the
installed plugin. They do not change bundled instructions, protocol, manifests or
ZIP bytes, so notification-only changes do not require another plugin version.

The compiled knowledge command (`scripts/build_knowledge.py`) also runs outside
the installed plugin. Its versioned, derived read format does not change canonical
schemas, the submission protocol, contribution/admission behavior or packaged files.
The existing plugin continues to use repository contracts and canonical records;
no plugin update or release is required for this repository-only build command.

The change-impact command (`scripts/change_impact.py`) consumes those compiled
projections and emits an advisory report. It changes no canonical schema,
contribution/admission rule, installed plugin behavior or packaged byte. The
existing plugin remains compatible; this read-only command needs no plugin release.

The retrieval command (`scripts/query_knowledge.py`) is a local read interface over
that compiled format. It changes no submission schema, admission behavior,
installed skill, host manifest or distribution bytes. The existing plugin remains
compatible, so this repository-only query API requires no plugin release.

The information ledger (`scripts/information.py`) is a read-only report over
canonical records, recorded model operations and completed maintenance reviews. The
validation workflow runs it as an advisory step that cannot fail the job, holds no
secret or write token and changes no record. Canonical schema 1.3 adds optional
`answers` to claims and optional `space` and `focus` to questions, validated by the
compiler through `scripts/answers.py`. Records without them remain valid.
Contribution protocol 1.2, the bundled submission schema, admission behavior, live
workflow references, the public workflow service, host manifests and distribution
bytes are unchanged, so the installed plugin needs no release. A contribution cannot
carry the new fields until a later protocol change, which needs a coordinated plugin
release and an update to the workflow service's supported world protocols.

Valid-time support changes the installed contribution protocol and shared workflow.
Release 1.1.0 therefore synchronizes the optional 1.1 submission schema, skill,
host manifests and both distributions. The schema evaluator remains fail-closed;
its existing local-reference/conditional support handles the new optional structure.
The observer policy and existing credential protections are unchanged. Canonical
source/connector fields and closure schema 1.0 are unchanged, and existing 1.0
records require no rewrite. Explicit repository governance adoption is required
before installed clients may emit 1.1 annotations. `docs/Ontology.md` and
`docs/OPERATIONS.md` specify the clock separation and migration path.

References: https://resend.com/docs/api-reference/emails/send-email and
https://resend.com/docs/dashboard/emails/idempotency-keys.

## Source ancestry compatibility

Optional source ancestry changes the contribution protocol. Plugin 1.3.0 therefore
synchronizes all host versions and the bundled 1.2 schema while retaining immutable
1.0/1.1 inputs. Workflow 1.0.1 describes reviewed ancestry, declared exact-content
digests, missing metadata and advisory lineage reports. The fixed client boundary
and its protocol 1.0 are unchanged. Installed 1.2.0 clients can consume this compatible
live guidance under the selected world's approved schema; no live reference upgrades
that repository or replaces the older client's bundled compatibility snapshot.

The compiler enforces known source references and acyclic ancestry. The read-only
report and L2/search ancestor discovery preserve source anchors, evidence premises,
access and uncertainty. Metadata equality and similarity remain review cues; no
automatic independence judgment or confidence change is introduced. The retained
observer's schema evaluator already supports the extension's existing keywords;
its original tests remain, with one 1.2 protocol regression added. Its policy version,
credential protections and disabled-by-default setup are unchanged.

## Public directory setup

The user approved MIT licensing for the software/plugin, with world-model data
explicitly excluded. Root `LICENSE` is included in both identical host ZIPs and the
standalone skill. All host manifests declare MIT. The live reference source also
retains the same notice as `workflows/resolvent/LICENSE.md`; packaging rejects drift.
Claude's directory requires a license even though local syntax validation passes
without one. This resolves that concrete initial-listing requirement; it does not
establish directory approval or license an organization's data.

The publisher is Autonomio; availability is all countries supported by each host.
OpenAI's `publication.countries: []` records the requested absence of country restrictions.
The plugin contains no payment tools, GitHub proxy or account credentials.
Its MCP service accepts no chat or repository content and cannot change a world.
Package tests do not establish hosted installation, GitHub authorization,
live research/admission/review/merge, or directory approval.

For Claude, submit `https://github.com/autonomio/resolvent`, tracked branch
`plugin-release`, plugin path at the branch root. After the first release is approved,
enable the GitHub push webhook and automatic publication of passing versions in
the developer portal. Anthropic controls the applicable publishing setting; a
reviewer can still hold a release. The directory preserves the last published version
while an update is held. The branch must exist before submission validation.

For a ChatGPT workspace, an admin can configure GitHub management once:

1. Open **Admin > Plugins > Add > Import marketplace**.
2. Set **Source** to `https://github.com/autonomio/resolvent`, leave **Path** empty,
   and set **Branch, tag, or commit** to `plugin-release`.
3. Import, review the result and configure workspace availability. Each member still
   needs their own authorized GitHub connection for world-model operations.

New imports have automatic daily sync enabled; **Sync now** requests an earlier
refresh. The release branch contains both supported catalogs, with the plugin at
their root-relative `./` source. Use the branch to receive updates, not an immutable
tag or commit. Invalid updates retain the last working workspace version. This is
workspace distribution, separate from the universal public directory; it is not a
documented installation route for every individual account. See
[OpenAI's GitHub marketplace sync instructions](https://learn.chatgpt.com/docs/enterprise/plugin-management).

For the public ChatGPT directory, upload the ChatGPT ZIP to the existing Resolvent
listing after the initial listing has been created. Bundle updates require a new
ZIP, checks, review and publisher action. No public CI submission API or arbitrary
website/branch polling setting is documented for installed skill packages.
After initial publication, eligible MCP server changes use OpenAI's automatic
scan/update path; metadata and bundled skill changes still require a ZIP. Importing
skills from MCP also creates a reviewed package snapshot, not a runtime skill feed. See
[public publication](https://developers.openai.com/plugins/deploy/submission) and
[MCP skill imports](https://developers.openai.com/plugins/build/skills#import-a-skill-from-mcp).

The original 1.3.0 skills-only draft was unpublished. On 2026-10-27 the live portal
rejected further skills-only submissions, including after an unchanged reupload.
The owner authorized a useful service on Cloudflare Free. Client 1.4.0 includes the
public workflow MCP in its initial ZIP. Use the unified **Upload new or existing
plugin** action and select the verified Autonomio business identity. OpenAI does
not support adding an MCP server to an existing skills-only plugin. The original
draft's archive and metadata were preserved, and its replacement was explicitly
authorized by the owner so the new MCP entry retains the `resolvent` package name.
Complete identity, domain
verification, tool/skill scans, the five positive and three negative cases, an actual
host demo, review and publication. No reviewer credentials are needed for this
unauthenticated public service. Never invent a demo or submission receipt.
After that setup, compatible workflow releases arrive through `workflow-release`
without another user upload or manual refresh. Only changes to installed package
components still require host publication. The authorized publisher completes
legal/policy attestations; package checks do not complete them.

The interaction contract and remaining host/fork acceptance checks are in
[PLUGIN_DESIGN.md](PLUGIN_DESIGN.md). Client 1.4.0 and workflow 1.0.1 implement the
approved reference approach; end-to-end host acceptance remains to be verified.
Data-preserving fork update PRs are a separate core feature configured through
[CORE_UPDATES.md](CORE_UPDATES.md); installing the plugin does not enable them.

Verify Autonomio's publishing identity in each portal, and supply any required
support/privacy/terms URLs from real publisher pages. Unknown URLs and attestations
are not invented. The authorized developer completes legal/policy attestations.
The 1.4.0 remote MCP submission requires its declared review cases and a real
demo recording. Do not apply the older skills-only exemptions to this package.
Users receive published versions according to each host's refresh timing; an active
chat can retain its already loaded instructions. CI does not force a chat to reload.

Format references:

- https://developers.openai.com/plugins/build/plugins
- https://developers.openai.com/plugins/deploy/submission
- https://claude.com/docs/plugins/submit
- https://code.claude.com/docs/en/plugins/loading
- https://code.claude.com/docs/en/plugins-reference
- https://code.claude.com/docs/en/plugin-marketplaces
- https://support.claude.com/en/articles/14328846-browse-skills-connectors-and-plugins-in-one-directory

## Public workflow MCP compatibility (1.4.0)

Client 1.4.0 adds a fixed, credential-free MCP endpoint at
`https://resolvent.autonom.io/mcp`. It performs the same bounded public GitHub
manifest/revision/size/SHA-256/Git-blob/UTF-8 checks as the direct reader. The
installed skill accepts only a complete successful result from that bundled
verifier; lookalike tools and prose hashes do not establish verification. The
direct Python or authorized GitHub-object route remains available. Every operation
retains its selected manifest, revision, repository and original user authority.

The second tool compares client/world submission-protocol version numbers. A
supported version is not evidence of repository adoption, access, integrity or
review. The service has no world-model or credential fields, database, AI inference,
repository mutation or user account. It cannot upgrade a world. Submission protocol
1.2, the bundled schema, workflow 1.0.1 and fixed client protocol 1.0 are unchanged.
All host versions, public MCP declarations, listing URLs and identical ZIPs must
stay synchronized. MCP source changes do not themselves require a client release
unless its installed contract or package changes.

The public homepage, support, privacy and MIT terms pages live with the service.
The owner confirmed a one-year private-contact retention period; workflow HTTP
requests have no persistent application storage or application logs. Cloudflare's
infrastructure metadata processing is disclosed separately. The account was
verified as Workers Free before deployment. No paid add-on or plan change was made.
The service shares free account limits; unavailable service is an explicit failure,
not permission to bypass verification. See `scripts/workflow_mcp/README.md`.

The owner authorized public OpenAI submission and free Cloudflare hosting on
2026-10-27. Platform legal/policy attestations still belong to the authorized human
publisher. Local and raw MCP transport tests do not establish live host behavior,
public-directory approval or publication.

## Model tooling compatibility (core 1.3.0)

Repository-local query envelope 1.1, closure 1.1 and maintenance 1.2 add bounded
model reads and recorded external judgments. Core 1.3.0 changes exact claim reuse
to require matching uncertainty and temporal scope, rejects new claim retirements,
and requires explicit reassessment for claim uncertainty changes. Existing worlds
and provenance remain readable; adopting worlds change through reviewed core PRs.

Submission protocol 1.2, fixed client protocol 1.0, generic public MCP interfaces
and submitted plugin 1.4.0 distributions remain byte-for-byte unchanged. The
installed client already gives the selected world's approved base contracts
authority over its model. Live workflow 1.0.2 explicitly directs adopted worlds
to those contracts over the bundled legacy duplicate/retirement examples. It
preserves legacy states and does not instruct older worlds to adopt new rules.
No package or portal resubmission is required; reviewed live guidance uses the
existing workflow-release channel. No new permission, service or agent runner is
introduced. Reproducible package checks verify both submitted ZIPs remain intact.

## Data-file limit compatibility (core 1.3.1)

Core 1.3.1 / compiler 1.4.1 raises the per-data-file byte limit from 2 MiB to
10 MiB across reads, committed snapshots and planned writes. Submission protocol
1.2, schemas, authority and independent review requirements are unchanged.
Plugin 1.4.1 aligns its bundled contribution guidance; both host packages are
rebuilt together. Workflow 1.0.3 makes the selected world's approved core limit
authoritative for existing clients too. Older worlds retain their own limit
until normal core adoption. The already submitted plugin 1.4.0 ZIPs retain their
original bytes; this change does not replace or cancel that public review.

## Producer uncertainty metadata compatibility (core 1.4.0)

Core 1.4.0 / compiler 1.5.0 reports preserved producer uncertainty metadata in the
repository-local assessment read and adds a maintenance rule for merging reviewed
claims of differing grades. Admission decisions, closure formats and submission
protocol 1.2 are unchanged: the metadata travels in the existing free-form
`method_metadata`, and admission uses the exported grade. Fixed client protocol
1.0, the public workflow MCP, plugin 1.4.1 distributions and live workflow 1.0.3
stay byte-for-byte unchanged. The installed admission procedure needs no new
decision, and it already runs the selected world's own writer and compiler, which
explain a refused merge. Workflow 1.0.3 already directs adopted worlds to their
current contracts. Worlds before core 1.4.0 keep their rules until normal core
adoption. No package, portal resubmission or live-workflow release is required.

## Verified contribution compatibility (core 1.5.0)

Core 1.5.0 / compiler 1.6.0 adds an opt-in mechanical admission for
`source_material` contributions carrying a version 1 producer verification receipt
(`world_control.py --verified`) and the matching PR delta check. A world turns it on
with `verified_contributions: true` in `resolvent.yaml`; with it off, nothing
changes. Submission protocol 1.2, the closure formats, fixed client protocol 1.0,
the public workflow MCP, plugin 1.4.1 distributions and live workflow 1.0.3 stay
byte-for-byte unchanged. The plugin's `--decisions` writer interface is unchanged,
and chat capture never creates producer verification receipts, so its admission
procedure is unaffected. In an opted-in world, a receipt-bearing contribution
admitted with agent decisions fails CI with a message naming `--verified`, which the
selected world's live `docs/AGENT_JOBS.md` documents. No package or live-workflow
release is required.

## Report passage target compatibility (core 1.9.0)

Core and compiler 1.9.0 support optional passage targets in contribution protocol
1.3. Existing 1.0 through 1.2 submissions and closure formats remain valid. Plugin 1.5.0
bundles the updated schema and authoring guidance and rebuilds both host packages.
The public workflow MCP recognizes world protocol 1.3. The fixed client protocol
and live workflow remain at 1.0 and 1.0.3. Each world must adopt the released
core before a contribution can use the target, regardless of plugin installation.

## Claim envelope definitions (core 1.16.0)

Core 1.16.0 defines claim envelopes, study records and editions for contribution
protocol 1.4 in the submission schema, and writes down the protocol versioning
rule. Version 1.4 is defined but not yet accepted: the schema's accepted versions,
the contract registry's submission protocol versions, the public workflow MCP's
world protocols and the admission writer are unchanged, so 1.0 through 1.3
submissions validate exactly as before. Plugin 1.6.0 bundles the updated schema
and the versioning rule in `SUBMISSION.md`, and rebuilds both host packages. The
fixed client protocol and live workflow remain at 1.0 and 1.0.3.

## Envelope admission and editions (core 1.17.0)

Core 1.17.0 admits what core 1.16.0 defined. Admission carries claim envelopes into
canonical claims, stores each study once as a study record, and computes worth
across runs; a low-uncertainty claim whose envelope names its studies needs a worth
of at least 1.8. When the combined study records put a new claim below that
threshold, the canonical claim keeps the grade decision and its calculation.
Query results include the studies a claim names. Maintenance records which
editions it reviewed. These changes are local to the receiving world and leave
the plugin's submission format unchanged. Every edition and
its closure are kept, claims a later edition drops or changes are withdrawn or
replaced, and maintenance reassesses what they leave behind. Version 1.4 is still
not accepted: the contract registry's submission protocol versions, the ingestion
contract and the public workflow MCP's world protocols list 1.0 through 1.3, and
the submission schema accepts only those versions. Plugin 1.7.0 bundles the
updated submission schema and rebuilds both host packages. The fixed client
protocol and live workflow remain at 1.0 and 1.0.3.

## Protocol 1.4 acceptance (core 1.18.0)

Core 1.18.0 accepts contribution protocol 1.4. The submission schema, the contract
registry's submission protocol versions and the public workflow MCP's world
protocols list 1.0 through 1.4, and the ingestion contract records what a 1.4
contribution adds. Admission now writes the copy of each 1.4 edition it admits at
`input-artefacts/editions/RUN-x/<n>.json`, byte for byte, so a producer sends only
the contribution; a multipart contribution's copy keeps its manifest and parts.
The writer copies the bytes it planned from, and refuses a contribution, or a copy
sent with it, whose bytes differ. The compiler's delta check against the base
refuses a new copy whose bytes differ from the contribution's, and a changed
contribution whose bytes differ from its latest copy. A later edition of a run split into parts is not supported
yet (autonomio/resolvent#93), and a 1.4 edition of a run admitted under protocol
1.0 to 1.3 is refused until autonomio/resolvent#100; send that correction as a new
run linked by `parent_run_id`. Plugin 1.8.0's optional GitHub controller picks up only new
runs: it reports any PR that changes an existing run `BLOCKED`, naming
autonomio/resolvent#101 for a later 1.4 edition and a new run linked by
`parent_run_id` for a run under 1.0 to 1.3. With that controller the originating task admits a later edition
without it: it runs admission, CI validates the change, and the task merges.
Plugin 1.9.0 removes this limit; see below. Worth is unchanged from core 1.17.1.
Valid contributions under 1.0 through 1.3 admit exactly as before. A stray part
under `input-artefacts/editions/` is still refused, now as parts without a run
manifest rather than as an unsupported data file. A dry run of admission now
applies the 10 MiB file limit to the files it would write, as applying always
did, and lists every file it would write. A world
accepts 1.4 when it adopts this core. Plugin 1.8.0 bundles the updated schema,
names 1.4 in its contribution guidance and rebuilds both host packages. The fixed
client protocol and live workflow remain at 1.0 and 1.0.3.

## Later editions through the GitHub controller (plugin 1.9.0)

Plugin 1.9.0's optional GitHub controller picks up a PR that carries a later
edition of an admitted run under contribution protocol 1.4 (autonomio/resolvent#101).
Such a PR modifies `input-artefacts/RUN-x.json`. The controller checks, at the
current head, that the file is a 1.4 contribution whose `edition.number` is one above
the edition on the base and whose `edition.replaces_sha256` is that edition's
canonical digest. It then observes admission through the closure archived for that
edition at `briefs/closed/editions/BC-x/<n>.yaml`. It accepts the edition copy
admission writes at `input-artefacts/editions/RUN-x/<n>.json` and refuses a PR that
sends or changes any other file under `input-artefacts/editions/`. Any other change to
an existing run is refused with its reason: an edition number that does not follow
the admitted one, a digest that differs, a contribution under an earlier protocol, or
a 1.4 edition of a run admitted under 1.0 to 1.3 (autonomio/resolvent#100). A later
edition of a run split into parts stays refused until autonomio/resolvent#93, as does
a PR that adds or changes more than one run file. New runs are picked up as before.

**Existing knowledge repositories keep the old controller until it is updated.**
`integrations/github/install.py` copies the controller into each repository as
`.github/resolvent/controller.py`, and installing plugin 1.9.0 leaves that copy
unchanged. Re-running the installer does not update it either: it stops with
"Existing file differs; review an update manually" and writes nothing. To update a
repository, copy plugin 1.9.0's
`integrations/github/overlay/.github/resolvent/controller.py` over
`.github/resolvent/controller.py` through a reviewed PR. The policy, checkpoint, packet
and contribution protocol versions do not change, so the controller file is the only
file that changes.

Until then, the old controller reports every enrolled PR that carries a later 1.4
edition `BLOCKED`, naming autonomio/resolvent#101, and the originating task admits the
edition without the controller. New runs are unaffected.

Core 1.19.0 carries the updated controller; admission and validation are unchanged
from 1.18.0. Core 1.19.1 changes only these release notes.

## Protocol 1.5 (core 1.20.0)

Core 1.20.0 defines and accepts contribution protocol 1.5, which adds two fields
to 1.4 and changes nothing else. A group comparison may carry the effect
`estimate` its claim's statement states: a `measure` (risk ratio, odds ratio,
hazard ratio, risk difference, mean difference, standardized mean difference,
ratio of means, or another by name), a `value`, and an optional `interval` with
its `level`, `low` and `high`, each a number with its decimal and optional span; the
level may be `unstated` when the claim gives only the bounds.
A stated test's `comparison` may be `=`, `<`, `>`, `≤` or `≥`. The submission
schema refuses both additions under 1.0 to 1.4, so every 1.4 submission
validates as before. The submission schema, the contract registry's submission
protocol versions and the public workflow MCP's world protocols list 1.0 through
1.5, and the ingestion contract records what 1.5 adds. The canonical claim schema
keeps the estimate and the wider comparisons.

A 1.5 contribution keeps editions, study records and envelopes exactly as a 1.4
one does: admission, the edition copies, the delta check and plugin 1.10.0's
GitHub controller treat both alike. The editions of one run may move between
1.4 and 1.5 in either direction, and an edition that only adds an estimate to a
claim changes its envelope like any other envelope change: the claim keeps its ID
when this run alone holds it, and otherwise the run moves to a new linked claim. A risk, odds or hazard ratio or a ratio of
means must lie above 0 with both bounds, as a standard deviation must not be
negative. Estimate spans are checked against the
statement like every other envelope number. A world accepts 1.5 when it adopts
this core; to pick up a later 1.5 edition, a knowledge repository updates its
installed controller as described for plugin 1.9.0. Plugin 1.10.0 bundles the
updated schema, names 1.5 in its submission and contribution guidance and
rebuilds both host packages. The fixed client protocol and live workflow remain
at 1.0 and 1.0.3.

## Time points in worth and admission below the floor (core 1.21.0)

Core 1.21.0 changes how worth finds the shared counts for a claim's outcome, and
what happens to a low claim whose own contribution puts its worth below 1.8.
Two time points match when they are the same text, or when their values and
units are the same and their starts are the same or either start is unstated;
text that is only a number and a unit, such as "6 weeks", has no stated start.
Two different stated starts still do not match. A 1.5 claim that carries its own
time point, such as 6 weeks from randomization, is therefore graded on the
shared counts its studies record at 6 weeks.

A contribution whose own study records put a low claim's worth below 1.8 is
admitted, with the claim held at medium, its request and calculation in
`admission_uncertainty` and the closure's `worth_reassessments`, and the claim
queued for maintenance, as core 1.17.0 already did for the combined records of
every run. Core 1.20.0 refused such a contribution.

Upgraded worlds may list claims for reassessment. The wider matching can count
shared counts that matched nothing under core 1.20.0, and where a pair then
falls under another analysis population, a claim admitted at low can now be
worth less than 1.8 with no record changing. Such a world stays valid. Until a
reassessment, the claim counts as medium in queries, searches, the research
index, research-state exports and the information ledger of the current records
(a past revision's ledger keeps its grade as recorded then), its current assessment
shows `awaiting_reassessment` with its new worth and the numbers behind it, and
maintenance lists it. The next admission lowers it to medium through a
reassessment operation. A change that writes a claim at low still needs a worth
of at least 1.8, including a reassessment that keeps a claim at low.

A candidate is matched to existing claims by the grade admission gives it. A run
sending a claim again at low, when its studies are worth less than 1.8, joins the
claim held at medium instead of adding a second one beside it, and the claim's
assessment counts that request as held at medium rather than disputed.

The submission format,
the plugin's guidance and its bundled schema are unchanged, so no plugin
release is needed; the fixed client protocol and live workflow remain at 1.0
and 1.0.3.

## Named starts in worth (core 1.22.0)

Core 1.22.0 widens how two time points' starts match when worth looks for the
shared counts of a claim's outcome. Two named starts match when their names are
equal ignoring case, or when one name ends with the other as whole words: a
claim's time point of 2 days from "discharge" matches shared counts recorded at
2 days from "emergency-department discharge", because the claim is less specific
rather than contradicting. "hospital discharge" still does not match
"emergency-department discharge", and a named start never matches a listed start
such as `randomization`.

Upgraded worlds may list claims for reassessment, as described for core 1.21.0:
shared counts that matched nothing before can now be counted, and a claim
admitted at low can then be worth less than 1.8 with no record changing. Until
a reassessment it counts as medium. The submission format, the plugin's guidance
and its bundled schema are unchanged, so no plugin release is needed; the fixed
client protocol and live workflow remain at 1.0 and 1.0.3.

## Optional claim reader (core 1.23.0)

The new Python reader is independent of the installed plugin and its tools.
Existing query entry points, compiled packages, submission protocols, admission,
skills and live workflow references are unchanged. No plugin release, new
permission, data migration or rebuild of existing knowledge packages is needed.

## Optional indexed lookup (core 1.24.0)

The Python claim reader accepts optional postings and neighbor lookups.
The plugin does not invoke that module. Its tools, contribution protocols,
compiled packages and default search behavior are unchanged. No plugin update
or knowledge package rebuild is required.

## Protocol 1.6 (core 1.25.0)

Core 1.25.0 defines and accepts contribution protocol 1.6, which adds four things
to 1.5 and changes nothing else. An outcome may list the `scale` ranges its
statement states, each with a `low` below its `high` and an optional `name`; a
confidence interval's `level` may be a number with its span; a `reported_values`
assertion value lists two or more `entries` of one quantity, each with its
`value`, where it was `reported_in` and optionally its `unit` and `basis`; and a
span may write its decimal with a leading point or trailing zeros, keeping the
sign and the value, as ".107" for 0.107 or "995.20" for 995.2. The submission
schema refuses the first three under 1.0 to 1.5, and admission reads a 1.0 to 1.5
contribution's spans by the exact rule, so every 1.5 submission validates as
before. A canonical claim's spans are read under 1.6 only when an edition sent
under 1.6 changed it or its history keeps one. The submission schema, the
contract registry's submission protocol versions and the public workflow MCP's
world protocols list 1.0 through 1.6, the ingestion contract records what 1.6
adds, and the canonical claim schema keeps every addition.

A 1.6 contribution keeps editions, study records and envelopes as 1.4 and 1.5
do, in the core and in plugin 1.11.0's GitHub controller, and the editions of one
run may move between 1.4, 1.5 and 1.6. Plugin 1.11.0 bundles the updated schema,
names 1.6 in its submission and contribution guidance and rebuilds both host
packages. A world accepts 1.6 when it adopts this core; to pick up a later 1.6
edition, a knowledge repository updates its installed controller as described
for plugin 1.9.0. The fixed client protocol and live workflow are unchanged.

## Envelopes are mandatory for writers (core 1.25.1)

Plugin 1.12.0 and live workflow 1.0.4 tell whoever writes a contribution to give
every claim a complete envelope, with its `scope`, `outcome`, `assertion` and
`provenance`, on a world that accepts 1.4 or later. Plugin 1.12.0 adds
`assets/envelope-example.json`, one claim with a complete envelope. Until now the
submission reference called the envelope optional and its only example had none.

Nothing is refused that was accepted before. Core 1.25.1 changes no schema, script,
contract or admission rule. A claim without an envelope, or with a partial one, still
validates and is still admitted, and earlier contributions need no change. Admission
and review do not hold a contribution for this. The fixed client protocol is
unchanged, and a knowledge repository's installed GitHub controller needs no update.
