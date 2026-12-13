# Decisions

## D-001 — Lite scope over goal-full.md
The full platform spec (multi-worker leases, execution service, Redis, Postgres,
metrics, Kanban) is overkill for a single supervised user. Keep the strong parts
(approval gate, bounded rounds, persistence, one LLM gateway) and drop the rest.
Original spec preserved in `goal-full.md`.

## D-002 — SQLite instead of PostgreSQL
Single operator, single host. SQLite in WAL mode gives durable persistence with
zero ops. SQLAlchemy keeps the door open to Postgres later.

## D-003 — No Redis; in-process orchestration
Pipeline runs as asyncio tasks inside the backend process. Durable state lives in
SQLite; resume-on-startup replays from persisted state. WS fan-out is in-process.

## D-004 — OpenCode executes inside the backend container *(superseded by D-018)*
Docker Compose is the deployment target, so generated code runs in the backend
container with cwd scoped to `/workspaces/<project>`. Accepted limitation:
isolation is per-container, not per-build. Verified OpenCode v2.3.2 CLI:
`opencode run --format json --model <provider/model> --auto [--session <id>]`
with cwd scoping via the subprocess working directory.

## D-005 — Agents are single-shot structured calls
Each agent turn = one LLM request with role system prompt + assembled context +
JSON output schema, validated by Pydantic, one repair retry on invalid output.
Multi-step agent loops add risk (unreliable tool-calling) for little gain here.

## D-006 — Mock LLM everywhere in tests
`lxc-strata2` is LAN-only. All automated tests use a scripted MockLLM keyed by
role/step. Live endpoint is exercised only via the manual smoke checklist.

## D-007 — Sequential scheduler, resume by replay *(superseded by D-018)*
Tasks run one at a time. On startup, projects in PLANNING/BUILDING resume:
tasks stuck in `running` with no live executor are requeued (idempotent: an
OpenCode run's effect is scoped to the workspace and re-runnable).

## D-008 — Single-container deployment (changed from two services)
FastAPI serves the built React bundle; one container runs backend + UI +
OpenCode CLI (node:22 base, python3, git). Simpler ops than nginx + backend
for a single-user tool. Volumes: ./data, ./workspaces.

## D-009 — Prompts v2 after live smoke: stack constraints + question dedup
The live Strata2 smoke showed the Architect proposing Tauri/Rust (unbuildable
headless in our executor) and duplicating the PM's questions. Prompts now
constrain stacks to Python/Node web apps and forbid re-asking questions.
Question messages carry `answered`; the answers endpoint links answers to
questions via `question_id`, and open-questions.md excludes resolved ones.

## D-011 — Structured-output hardening after first live build failure
The live pipeline failed once mid-artifact-generation: the model replied in
prose (no JSON at all). Response: (1) the JSON-only rule is repeated in the
system message by chat_json, (2) repair attempts default raised 1→2,
(3) artifact prompts cap length (~900 words), (4) gateway detects
finish_reason=length as a retryable `truncated` error and can send
`max_tokens` (LLM_MAX_TOKENS, default 0 = server default).

## D-012 — OpenCode v2 in Docker: host-fetched release binary, COPYed in *(superseded by D-018)*
`opencode.ai/install` and the `opencode-ai` npm package only ship the v1
line; v2.3.2 exists only as release binaries (anomalyco/opencode). GitHub
release downloads also 404 from inside Docker Desktop's build network, so
`scripts/fetch_opencode.sh` downloads the arch-correct tarball on the host
and the Dockerfile COPYs it (chown'd to the non-root user). Verified:
`opencode v2.3.2` runs inside the container.

## D-017 — Iteration: change requests & mid-execution user input
A COMPLETED project had no path back in. Now: `POST /projects/{id}/feedback`
accepts user input at any point after the approval gate.
- **COMPLETED** → the feedback is a change request: `iteration += 1`, the
  text is stored as a `change_request` message, and the project re-enters
  DISCOVERY. Discovery idempotency (PM/Architect turns, Q&A gate) is scoped
  per iteration so a delta cycle runs a fresh PM/Architect pass while keeping
  the whole prior discussion + current specs as context. Approval gate again,
  then the Dev Manager plans *delta* tasks (numbered from max+1; may depend
  on prior task numbers; re-planning an existing number is a plan error).
  The same workspace and git history carry the new commits; the delivery
  report is a versioned artifact and re-saves (v2, v3, …).
- **BUILDING/PLANNING** → stored in `user_feedback`: a NOTE is injected into
  the next task's developer instructions at attempt start; a REPLAN pauses
  the build at the next attempt boundary (current attempt always finishes)
  and enters the same change-request cycle. Consumption is persisted
  (consumed_at), so crash/restart can't double-apply feedback.
- Schema changes ride an additive SQLite migration (`ensure_columns`):
  `projects.iteration`, `agent_messages.iteration`, new `user_feedback` table.

## D-016 — Pipeline provisions the generated project's test environment *(superseded by D-018)*
Live gaming-pc build: OpenCode wrote a FastAPI+Jinja2 app, but the pipeline's
test phase ran `python -m pytest` in the backend's venv → `ModuleNotFoundError:
jinja2` (and OpenCode itself couldn't pip install into the read-only system
Python). Now before every test run the pipeline provisions the workspace:
`python3 -m venv .venv` if missing, `pip install -r requirements.txt`,
`pip install pytest` only if absent, `npm ci/install` for Node projects;
tests then run with `.venv/bin/python`. Dev-task prompt v3 tells the agent
the same rules. Resume semantics: explicit /resume marks old FAILED attempts
SUPERSEDED (retry budget resets; attempt numbers stay cumulative to respect
the UNIQUE constraint).

## D-015 — Interruptions never consume the retry budget *(superseded by D-018)*
A container restart SIGTERM'd an in-flight OpenCode run; the attempt was
recorded FAILED and burned the task's last retry, failing the whole project
even though the build was mid-success. Now: attempts ending in 143/137
(SIGTERM/SIGKILL) or left RUNNING across a restart are marked INTERRUPTED;
the retry cap counts only consumed attempts (PASSED/FAILED), with a separate
bound (3 consecutive interruptions) so a genuinely fatal loop can't spin
forever. `task.attempts` remains the total try count for display.

## D-014 — SQLite on a named volume in Docker, never a bind mount
The container run failed task attempts with exit 143 (SIGTERM): SQLite WAL
mode threw `disk I/O error` on the `./data` bind mount — virtiofs (Docker
Desktop macOS) lacks the mmap/flock semantics WAL's -shm file needs. The I/O
errors raised inside the scheduler, whose cleanup then terminated the running
OpenCode child. Fix: `cf-data` named volume for `/app/data` (ext4 in the VM).
`./workspaces` stays bind-mounted (plain file I/O is fine there). Host dev
mode keeps using the local `./data` file.

## D-013 — `STRATA2_IP` for compose extra_hosts
On the Mac dev host, `lxc-strata2` resolves via local DNS (`.gossman.cloud`
search domain) to a LAN address; `host-gateway` alone sends the container to
Docker's VM gateway instead, so connections failed. `.env` now sets
`STRATA2_IP=<LAN IP>` and compose interpolates it into `extra_hosts`.
Verified: `llm:200` from inside the container.

## D-010 — OpenCode shares the single LLM *(superseded by D-018)*
The docker entrypoint writes an OpenCode provider config generated from
LLM_BASE_URL/LLM_API_KEY/LLM_MODEL, so the coding agent uses the same model
as the planning agents (principle #1 extended to the executor).

## D-018 — Drop autonomous build; deliver a build handoff prompt
The autonomous build phase (OpenCode executor, sequential scheduler, per-task
test runs, Reviewer verdicts, fix loops, workspaces/git) was far too slow to be
useful and its output quality did not justify the runtime. The tool now **stops
at planning** and emits a single, self-contained **build handoff prompt**
(`handoff-prompt.md`): the approved specs + the Dev Manager's ordered task plan +
a build/test brief, assembled **deterministically** (no LLM call) so it can't
hallucinate. The operator copies/downloads it and hands it to a more efficient
coding agent to run the build + test phases.

Removed with it: `services/build.py`, `services/opencode.py`, `services/workspace.py`;
the `TaskAttempt`, `ExecutionLog`, `UserFeedback` models and the `BUILDING`
project state / `TaskStatus` enum; the Reviewer role (`REVIEWER_SYSTEM`,
`ReviewVerdict`) and `DEV_TASK_PREAMBLE`; the OpenCode config in the entrypoint,
the `live_e2e*` scripts, the fetched OpenCode binary, and the opencode/git
packages + `workspaces` mount in Docker. This supersedes D-004, D-007, D-010,
D-012, D-015, D-016 and the mid-build NOTE/REPLAN half of D-017 (kept: the
change-request loop, which now regenerates a new prompt version). A guarded
`ensure_columns` migration drops the now-unused tables/columns on existing dev
DBs; fresh installs never touch it. (D-018 also reverts the earlier "Reviewer
sees the diff" change — it was build-phase.)

## D-019 — Migrate pre-pivot rows, don't just drop schema
D-018's migration only dropped tables/columns, so build-era rows survived with
`state='BUILDING'` — a value the trimmed `ProjectState` enum no longer defines.
SQLAlchemy raised LookupError while loading them, which surfaced as `500` on
`GET /api/projects`. `ensure_columns` now also rewrites those values
(`BUILDING` -> `COMPLETED`, since such a project already had approved specs plus
a task plan), deletes the build-era `delivery-report.md` artifact, and drops
`ix_tasks_project_status` first (SQLite refuses DROP COLUMN on an indexed
column). Because a remapped project has tasks but no prompt artifact,
`Runner.resume()` backfills `handoff-prompt.md` at startup — deterministic, no
LLM call. Never delete-and-recreate the DB: existing projects are the user's
work product.

## D-020 — Prompts v5: spec what the product must *feel like*, not just what it must do
The first live package (gaming-PC-builder site) built correct plumbing and a
bland, improvised UI. Root cause: every quality gate in the pipeline was a
boolean/string check, and agents spend exactly the energy the artifacts demand.
25 ACs (7 of them absence checks), no design/brand/copy artifact anywhere, a
`testable: true` flag that literally discarded design criteria, and rationale
prose that read as "don't spend craft here."

Response (prompts v5):
- **Designer voice + three new artifacts** for user-facing products
  (`DESIGNER_SYSTEM`; `design-spec.md`, `brand-and-copy.md`, `quality-rubric.md`):
  palette/type/mood/imagery policy/reference sites; a verbatim copy deck; and a
  checklist of explicitly non-automatable feel criteria. The rubric is judged
  by self-review, never converted into string-checked ACs.
- **Genre reconciliation**: the PM infers genre and typical expectations; any
  exclusion of a genre-typical feature must be tagged
  "(intentionally excluded — confirm at approval)" so scope control is visible,
  not silent. Terse/ambiguous user answers are echoed as explicit
  interpretations into `open-questions.md` (system-assembled from the
  requirements call's `answer_interpretations`, keeping that doc's
  no-hallucinated-closure property).
- **Binding constraints vs rationale** in PM/Architect docs; Architect
  `recommended_stack` is schema-validated to one concrete choice per component
  (no "X or Y" menus — the implementing agent picks the laziest option).
- **Task categories** (`feature|infra|design|content|polish|test`): a
  user-facing project's first plan is hard-rejected (`PlanCoverageError`) if it
  lacks a design/polish and a content task, and the Dev Manager is re-asked
  once with the rejection as feedback. Delta (iteration > 0) plans are exempt.
- **Deferred assets get a placeholder strategy** in spec and handoff: empty
  visual fields are a quality failure, never a compliant state.
- **NFR bar** owned by the Architect doc: WCAG AA, fluid 320/768/1280,
  image-richness, no unstyled native elements above the fold.
- Handoff states the frame directly: **"PASSING TESTS IS THE FLOOR, NOT THE
  DEFINITION OF DONE"** and "scope limits features, never visual quality";
  the builder must self-review against the rubric and report per-item.

`user_facing` (bool on Project, from the PM analysis) gates the design
artifacts and plan coverage: CLIs/APIs/data tools don't get a design spec.
Additive migration: `projects.user_facing`, `tasks.category`.
Prompt version bumped 4 -> 5; `HANDOFF_BRIEF` changes are attributed by it.

## D-021 — Start-over restart and permanent delete
Two missing lifecycle controls:
- **`POST /projects/{id}/restart`** reprocesses from scratch: cancels any live
  discovery/plan task (`Runner.abort`, so a running LLM turn can't race the
  wipe), deletes all derived rows (messages, artifacts+versions incl. the
  handoff, tasks, approvals, and event history), resets the derived columns
  (`iteration`, `discovery_round`, `user_facing`, `error`), records
  `project_restarted` as the *first* event of the new run, and re-enters
  discovery. Allowed from any state. Kept: `id`, `name`, `idea`, `created_at`.
  Because `iteration` resets to 0, D-020's plan-coverage rule re-applies.
  Deliberate choices: the idea is not editable at restart (a new project is
  the vehicle for a different idea), and events are wiped too — restart is a
  genuinely blank slate, not an audit trail.
- **`DELETE /projects/{id}`** (204): `Runner.abort` then ORM cascade delete of
  the project and everything under it. No soft-delete/trash: single-user tool,
  the confirm dialog in the UI is the guard.
No schema changes. Restarting mid-workflow leaves the project in exactly the
fresh-creation shape, so crash-resume composes with it unchanged.

## D-022 — Resume routes by approval, planning is idempotent per iteration
Code review of the D-018..D-021 pivot found resume/plan bugs:
- **Resume** used "has any tasks" to pick PLANNING, so a change request that
  failed in discovery (or was rejected) at iteration > 0 skipped its own
  discovery + approval gate and planned deltas against the old spec. Resume now
  re-plans only if the latest approval *for the current iteration* is
  APPROVED; otherwise it re-runs discovery.
- **Plan idempotency**: tasks now carry `iteration`. If the current iteration
  already has tasks (failure after the plan was committed), `plan_project`
  returns them instead of asking for a duplicate "delta" set.
- **One spec view**: `handoff.approved_specs` is shared by the planner and the
  handoff — it excludes `handoff-prompt.md` (the planner used to read the old
  prompt as spec) and design docs when the product is no longer user-facing.
- Runner done-callbacks only evict their own task (abort + re-ensure race);
  the restart marker event is pinned past the old max id so event ids stay
  monotonic; the architect stack hedge check ignores parenthetical rationale.
Additive migration: `tasks.iteration`, `approvals.iteration` (existing rows
default to 0). Dropped the redundant `ix_tasks_project_number` index.

## D-023 — Approval freezes the artifact versions it approved
Code review (P1): approval recorded only decision + iteration; the planner and
the handoff generator each read artifact *heads* independently. Repro: approve
a spec, edit it while the planner was running, download the handoff — the
prompt contained the unapproved edit next to a plan built from the earlier
version.
- `approvals.artifact_versions` (JSON, slug → version) captures the exact
  versions at approval (`handoff.spec_snapshot`); the handoff itself and empty
  artifacts are never captured.
- `approved_specs` now pins to that snapshot: the pinned version of every
  captured artifact, artifacts missing from the snapshot are excluded (they
  did not exist at approval). Planning, handoff generation, backfill, and
  every Resume retry read the same snapshot.
- No snapshot (legacy rows, service-level callers before the gate) → current
  versions, i.e. exactly the previous behavior. Additive migration:
  `approvals.artifact_versions` (NULL default).

## D-024 — Change-request handoffs: existing-repo brief + NEW/delivered/SUPERSEDED
Code review (P1): every handoff began "implement in a fresh working directory"
and re-listed every prior task, so a change replacing email delivery with
in-app notifications still told the builder to implement the obsolete email
task.
- Prompts v6: delta iterations get `ITERATION_BRIEF` (existing codebase:
  implement only NEW tasks; verify delivered ones; retire SUPERSEDED ones)
  sharing one `HANDOFF_RULES` block with the fresh-build brief.
- Delta plans carry `supersedes` (new field on `PlannedTask`, stored on
  `Task.supersedes`): a new task names the earlier task numbers whose
  functionality it replaces — "changed" work is expressed as a new task
  superseding the old one. `validate_plan` allows superseding only
  pre-existing numbers (a same-plan/unknown number is a re-plan in disguise).
- The handoff labels every task **NEW in this change request**, *delivered
  earlier*, or **SUPERSEDED by task N**; the planner's delta prompt shows
  which earlier tasks were already superseded so new work doesn't build on
  them. TasksTab shows the same labels.
Additive migration: `tasks.supersedes` (default `[]`).

## D-025 — Handoff exports tasks in topological order
Code review (P2): plan validation forbids cycles, but the export sorted by
task number — a valid plan where task 1 depends on task 2 exported "start
with task 1". `handoff.topological_order` runs Kahn over the plan (deps
outside the plan count as satisfied); task number only breaks ties, and if a
cycle somehow survived validation the stragglers are appended rather than
dropped.

## D-026 — Cancel kills the live task; discovery re-checks state before writing
Code review (P2): the Cancel endpoint updated the DB but left the background
task running; a pending model call returning later flipped CANCELLED back to
AWAITING_INPUT.
- Cancel now calls `Runner.abort` (as restart/delete already did) and is async
  so the cancellation lands on the event-loop thread.
- Defense in depth: `_still_running` re-reads the live project state after
  every model call in `advance_discovery`/`_run_pm`/`_run_architect`, before
  the artifact batch commits, and before `plan_project` persists tasks — a
  project that is no longer IDEA/DISCOVERY/PLANNING respectively receives no
  writes. `MockLLM` accepts coroutine callables so tests can hold a call
  "in flight" while the test cancels.

## D-027 — Spec editor never wipes unsaved typing on refresh
Code review (P1): project polling refetches artifacts every 5s and the
response replaced the textarea with stored content while the user was typing.
`frontend/src/specDraft.ts` defines the draft policy as pure functions
(baseVersion / dirty / serverNewer): a refetch never overwrites a dirty
draft — it flags a newer server version instead, and the UI offers an
explicit "discard my edits, load vN". A clean draft still auto-adopts server
updates. Saving re-bases the draft on the returned version.

## D-028 — The Architect owns one ranked question batch; the PM only proposes candidates
Feature: operators were asked too much (PM + Architect both firing questions,
duplicates, questions the idea already answered) and answers were bare
sentences with no way to see why a choice mattered.
- The PM's `open_questions` are recorded as `kind="question_candidate"` with
  the PM turn and are never operator-facing; only the Architect's
  consolidated batch is `kind="question"`. The Architect's prompt receives
  the current iteration's candidates (with options/recommendation) and the
  confirmed decisions, and must return at most three, ranked most
  consequential first — code keeps `open_questions[:3]` as a hard cap.
- Questions carry structured detail (`why_it_matters`, 2-3 `options`,
  `recommended_option`) persisted in a new additive `agent_messages.meta`
  JSON column; `meta` NULL = legacy plain-text question (renders and answers
  unchanged). Every question also accepts a free-text answer; options start
  unselected.
- Gate fixes found on the way: `if questions and answered == 0` let partial
  answers fall through to artifact generation, and the resume branch never
  re-ran the Architect after a crash between the two turns. The gate is now
  `if questions:` scoped to the CURRENT iteration (partial submissions
  re-arm it), and resume uses `elif has_pm and not has_arch:` — the PM is
  never re-called and no batch is duplicated.
- `/answers` validates every `question_id` (exists, this project, this
  iteration, kind=question, unanswered) → HTTP 422 for the whole request
  otherwise, and records the PERSISTED question text next to the answer —
  client-supplied question text is never trusted for linked answers.
- Decisions carry through: every artifact-generation prompt (and the change
  request's Architect call) receives an `OPERATOR DECISIONS` block built
  from all recorded answers, outside the 30-message discussion window.
- Prompts v7.

## D-029 — Compact approval review + reviewed-version-map handshake
Feature: approval showed five raw editable documents; the operator could
approve unseen edits (the UI never said which versions it displayed).
- `GET /projects/{id}/review` (`services/review.py`, pure parsing) slices
  the CURRENT artifact versions — exactly what approval will freeze — into
  in scope / out of scope / assumptions (stable H2 headings required by the
  requirements prompt), decisions & interpreted answers (open-questions.md,
  one decision per bullet), unresolved questions, and acceptance criteria
  (verbatim JSON). Documents without standard headings yield empty slices;
  the full sources (slug + version) are always listed.
- `ApprovalIn.artifact_versions` (optional, old callers unaffected): when
  sent with APPROVED, compared against `spec_snapshot` in the same
  transaction that records the approval — mismatch = 409 with per-slug
  diffs and NO Approval row; the UI reloads the review and requires a fresh
  click. The frozen snapshot stays server-computed (D-023 is unchanged: the
  map gates WHO may approve, the snapshot decides WHAT is frozen).
- UI: Specs tab lands on the review at the approval gate; Approve is
  disabled while a draft is dirty, a save is in flight, or a server conflict
  is unresolved (`specDraft.approvalBlocked`). Revision requests keep the
  same question + review flow and need no map.

## D-030 — Review reads one row set; paragraphs count; missing ≠ empty
Code review (P1 + P2) of the approval review (D-029):
- Contents and versions were read in separate queries; an edit landing
  between them produced a review showing v1 text whose own source map said
  v2 — an approval carrying that map would freeze text never reviewed.
  `review.current_rows` selects (slug, title, version, content) for the
  current versions in ONE query (same eligibility as `spec_snapshot`: never
  the handoff, never v0); the slices AND the source map are built from those
  rows. Regression test counts the review's artifact queries: exactly one.
- The parser only captured bullets; a paragraph under `## Out of scope`
  silently vanished ("none recorded"). Bullets AND paragraphs under a
  heading are items now (wrapped lines fold; blank lines separate).
- A section with no matching heading is `None` (the UI says "not stated as a
  section — check the sources") versus `[]` (explicitly nothing) — the two
  used to look identical.

## D-031 — A change request supersedes the answers it can reverse
Code review (P1): the decisions block presented every recorded answer as
"binding, never contradict" — after a change request flipped an earlier
answer (in-app → email), artifact generation got contradictory binding
instructions and the review still listed the obsolete answer as a current
decision.
- Answers recorded BEFORE the latest change-request iteration are demoted to
  HISTORY in the decisions block ("the CURRENT INTENT above wins on
  conflict"); change requests and `REVISION REQUEST:` messages are rendered
  as MOST RECENT INTENT, above the binding answers.
- open-questions.md splits accordingly: `## Asked and answered` (binding)
  vs `## Prior decisions (history — a later change request may have revised
  these)`; the review slices the latter into `decision_history`, and the UI
  renders it struck through under a "may have been revised" header.

## D-032 — Drafts are tracked per artifact; a save only clears what it saved
Code review (P2): one shared draft meant selecting another artifact replaced
the textarea and cleared the dirty flag — unsaved typing silently lost and
Approve silently re-enabled. SpecsTab now keeps `Record<slug, DraftPolicy>`
(openDraft/editDraft/refetchDrafts), a dirty draft on ANY artifact blocks
approval, the sidebar marks unsaved artifacts, and `saved(p, version,
savedContent)` only clears dirty when the draft still equals the exact
content the server accepted — typing that landed mid-save stays dirty and
blocked.

## D-033 — One /answers submission cannot contradict itself
Code review (P2): every entry was validated before any was marked answered,
so the same question_id twice passed and BOTH answers were stored. The whole
request is now rejected (422, nothing written) for a duplicate question_id
or a blank answer.

## D-034 — Approval binds to immutable artifact-version IDs
Code review (P1): "Start over" deletes and recreates artifacts, so the
regenerated spec reuses the same slugs at the same version numbers — a review
map captured before a restart approved the NEW spec (200) because slug+number
comparison cannot see the swap. `review.current_rows` now also selects each
version row's immutable UUID (`version_id`, in the same single query); the
review exposes it and the UI sends it with Approve
(`ApprovalIn.artifact_version_ids`). A mismatch — including a pre-restart map
whose numbers collide — is a 409 with nothing recorded. Slug+version
comparison (D-029) stays for older callers; the D-023 freeze snapshot is
unchanged.

## D-035 — One message-order precedence rule for change requests AND revisions
Code review (P2): D-031 demoted answers when a change request (new
iteration) followed them, but a REVISION REQUEST at the approval gate lives
in the SAME iteration, so nothing was demoted — artifact generation received
"email instead" next to "binding, never contradict: in-app only". The
boundary is now the `seq` of the LATEST operator intent (change request or
revision comment, merged and ordered by seq): answers recorded before it are
HISTORY, after it are binding. Iteration numbers decide nothing. The review's
decisions/decision_history split follows automatically.

## D-036 — Spec drafts are owned by ProjectPage
Code review (P2): per-artifact drafts (D-032) still died when the operator
clicked Discussion/Tasks/Activity — unmounting SpecsTab destroyed its state,
and returning silently re-enabled approval over lost edits. The
`Record<slug, DraftPolicy>` moved up to ProjectPage (props into SpecsTab);
tab switches no longer touch it. Drafts reset on project change and on
"Start over".

## D-037 — Pending saves are counted, and the approval flow got component tests
Code review (P2): a shared `saving` boolean meant whichever save responded
first cleared the flag while another was still in flight, re-enabling
Approve mid-save. SpecsTab now tracks a pending-save COUNT
(`beginSave`/`endSave` in specDraft, functional updates in try/finally) and
disables Save while saving, so requests serialize. The review asked for
delayed-response component coverage — vitest gained jsdom +
Testing Library, and `SpecsTab.test.tsx` covers: deferred saves keep Approve
blocked until the delayed response lands; mid-save typing stays dirty/blocked;
drafts survive an unmount/remount tab switch.

## D-038 — Approval validates and freezes from ONE row read
Code review (P1) of D-034: the approval endpoint read the numeric snapshot
(relationship, used for BOTH the D-029 check and the stored freeze) and the
immutable version ids (fresh `current_rows` query) separately, and accepted
either field independently — an edit between the reads let an ids-only
request naming v2 return 200 while the approval froze v1. The APPROVED
branch now calls `current_rows` ONCE and derives the freeze map, the numeric
validation map, and the id validation map from those same rows. Regression:
a recording wrapper proves the stored `Approval.artifact_versions` equals
exactly the rows validation read (one read); an ids-only approval freezes
the versions its ids name.

## D-039 — Pending-save accounting lives with the drafts (ProjectPage)
Code review (P2) of D-037: the pending-save counter stayed in SpecsTab, so
leaving the Specs tab mid-save reset it to zero — back on Specs, Save was
immediately clickable and a late first response could clear a dirty draft
while a second save was pending. The count moved to ProjectPage next to the
drafts (reset with them per project; `endSave` clamps at 0). Regression:
component test switches tabs during a delayed save — on remount Save is
still "Saving…"/disabled, Approve still blocked "a save is still in
flight", and only the delayed response releases both.

## D-040 — Drafts initialize from the artifact that matches the slug
Code review (P2): "Start over" cleared the draft map but kept the selection;
the refetch then seeded the SELECTED slug with the FIRST artifact's server
copy (`openDraft(d, selected || first.slug, first)`) — with acceptance
criteria first in the response, the requirements editor displayed criteria
text and Save wrote it into the requirements document. The refresh now
resolves the target slug first (`resolveSelectedSlug`: keep the selection
only if a returned artifact still matches it, else reset to the first non-
handoff artifact) and always opens a draft from ITS OWN artifact. A
selection whose slug vanished resets instead of leaving a ghost draft that
would block approval forever.

## D-041 — Save responses are scoped to the generation that initiated them
Code review (P2): a save whose response arrived after "Start over" cleared
the drafts still updated the old slug — throwing on the missing draft or
stamping a freshly regenerated draft with the pre-restart version number.
ProjectPage now bumps a `draftsEpoch` whenever it clears drafts (project
switch, Start over); SpecsTab stamps each save with `{projectId, epoch}` at
click time and discards responses (success AND error) from a dead
generation. Belt-and-braces: `applySaved` only ever updates an EXISTING
draft — a cleared map is never resurrected. Pending-save accounting still
decrements (the request genuinely finished).

## D-042 — The generation check lives where the drafts live
Code review (P2) of D-041: the save-response generation check ran inside
SpecsTab — but after a tab switch mid-save, that component's view of the
generation had FROZEN at unmount, so a pre-restart response compared equal
against the dead component's value and restamped the new drafts through the
shared setter. ProjectPage now owns `captureGeneration()` /
`isCurrentGeneration()` over its own live ref; SpecsTab stamps requests and
asks the page. An unmounted child can never pass a check whose truth the
child holds.

## D-043 — Artifact/review/history responses are generation-scoped too
Code review (P2): only saves were scoped. A fetch issued before "Start over"
could still land after the drafts were cleared and re-seed them with
pre-restart text — and because the regenerated spec reuses the same slugs
at the same version numbers, `refetched` sees "no newer version" and keeps
the stale draft forever, so the operator would save old text into the new
spec. Every async response in SpecsTab (artifact fetch, review, version
history) is now stamped at issue time and discarded unless the page reports
its generation still current.

## D-044 — One shared generation hook; Start over remounts the editor by key
Code review of D-042/D-043 (9 findings): the hand-stamped epoch had four
leaks — (1) the project-switch epoch bump ran in the PARENT's [id] effect,
after the remounted CHILD's effect had already captured it, so the new
project's responses were all dropped; (2) the [selected] effect could refill
drafts from stale `artifacts` state; (3) generationRef synced only during
render, leaving a same-tick window after a reset; (4) save()'s finally ran
endSave for dead generations, letting a late save lower the LIVE
generation's pending count and re-enable Save/Approve mid-save; plus (5) the
real restart never triggered a refetch (harness-only version bumps hid it),
and (6/7) stale decide() errors, review, and history survived restart.
- `useDraftGeneration` (new shared hook): projectId is PART of the
  generation (project switch needs no bump; the ref syncs during render,
  before any child effect runs); `resetGeneration()` bumps the ref
  SYNCHRONOUSLY with state, closing the same-tick window.
- SpecsTab is keyed `{projectId}:{draftsEpoch}` — a restart or project
  switch remounts it: selection/review/history/error state cannot survive,
  the fresh mount refetches (no version bump needed), and stale callbacks
  target an unmounted component.
- save()'s finally decrements pendingSaves only for a LIVE generation; the
  reset zeroes the count, and endSave's clamp is the backstop.
- Tests now use the real hook (no duplicated logic) and drive the REAL
  restart mechanics; new tests pin findings 1, 4, and the hook semantics.

## D-047 — A conditional follow-up Q&A round; assumptions ranked by blast radius
Design review: the v7 question cap (D-028) overcorrected. One batch of at most
three questions per iteration, no follow-ups — and every unasked unknown became
an "assumption (unconfirmed)" bullet the approval review was trusted to catch.
That net is weak: operators answer concrete questions with options well; they
do not spot wrong items while skimming a list. A second-order unknown opened BY
an answer ("many devices" → sync?) could never be asked at all.
- Round machine: `advance_discovery` now scopes PM/Architect turn detection to
  `(iteration, discovery_round)`; the round budget is `settings.max_discovery_rounds`
  (already in config, previously dead — now wired, default 2). PM turns already
  recorded in the iteration == rounds run; derived from the persisted message
  record, so crash-resume stays idempotent and no column was added. `/answers`
  already bumps `discovery_round`, so answering re-enters DISCOVERY and the
  follow-up pass runs; `max_discovery_rounds=1` reproduces pre-D-047 behavior
  exactly (what every existing test script assumes). `/answers` bumps the
  round on PARTIAL submissions too, so a follow-up pass additionally requires
  ZERO unanswered questions of the iteration — a half-answered batch re-arms
  the gate instead of spending the budget or stacking a second batch.
- Narrow mandate: a FOLLOW-UP ROUND briefing tells PM+Architect to surface ONLY
  what the operator's answers themselves opened — never re-ask or recap — and
  that an EMPTY batch is the expected answer and falls through to artifacts.
  The follow-up batch is code-capped at 2 (`_MAX_FOLLOWUP_QUESTIONS`) vs the
  first round's 3. The follow-up Architect sees only ITS round's candidates
  (round-scoped candidates block), so dropped/answered round-1 candidates
  cannot resurface.
- Blast radius in prompts (v8): "if getting the answer wrong changes what gets
  built, it is a question — never an assumption"; a short idea must get the
  full candidate batch. `PMAnalysis.material_assumptions` carries the
  high-impact unknowns; the requirements doc splits them into
  `## Flagged assumptions (confirm these)` (absent when none).
- Approval review: `review.py` slices `flagged_assumptions` as its own block
  (`_gather` gains `exclude` so the flagged heading's "assumption" substring
  doesn't double-count); SpecsTab renders it ABOVE In scope in an amber
  confirm block. Null/absent → no block.
- Tests: `test_discovery_rounds.py` pins follow-up-asks-only-what-answers-
  opened, empty-batch fast path, cap-of-2 trim, no third pass, and rounds=1
  legacy behavior; conftest's `settings` fixture is indirect-parameterizable
  (default 1 keeps every pre-D-047 reply script valid — watch the race:
  round-2 replies must be queued BEFORE the answer POST).

## D-048 — Build bundle: the handoff as small files, one step per session
One project's build prompt reached 192 KB (the others: 52-79 KB) and the local
LLM engine crashed while a coding agent was building from it. The server
advertises a 262k-token context, so the prompt alone should have fitted; the
likely cause (not confirmed from its logs) is memory, with a session growing on
top of a prompt carried through all twelve tasks.
- `bundle.py` splits the same approved content (D-023 snapshot, D-025 order,
  D-024 labels) into a starter prompt, `handoff/PROGRESS.md`, one file per task,
  and specs cut at headings to ~12 KB with an index. Deterministic, built on
  request, so already-completed projects have one. Nothing is summarized or
  dropped; text with no heading to cut at stays whole and is marked LARGE.
- The starter prompt is pasted every session: do the first unticked step, read
  only what it lists, record progress, stop. Operator notes in PROGRESS.md
  override every file.
- Tasks list architecture, design documents by category, and the criteria groups
  they cite (by ID, ID family, range, or story). Final verification is one step
  per criteria file; groups no task cites are flagged there.
- COMPLETED only (409 otherwise): mid-change there is no approved spec + plan.
- The single document stays, with its size shown and a warning above 80 KB.
- **The planner read only the first 8,000 characters of each spec**, so that
  project's plan cited 3 of 19 criteria groups. Criteria now reach it in full;
  other documents keep the cap, but the cut is logged and stated in the prompt.
- **Design documents were written blind to each other** and disagreed on the
  accent colour. Each now sees the earlier ones as binding, and brand/rubric
  have length targets. Prompt version 8 -> 9.
- **Steps are readable in the app** (`/handoff/steps`, `/handoff/steps/{n}`):
  downloading is an option, not a requirement. Each step there is a
  self-contained prompt with its spec sections inlined and no references to
  bundle files. Bundle and steps come from one assembly, so they cannot differ
  in order or content.
- **Verification is packed, not one step per criteria group.** The first version
  made 23 checking steps for 12 build tasks, most with a handful of criteria.
  Criteria now share steps up to 18 KB and the rubric up to 30 KB, and the full
  test suite + README check joins the last one.
- **Steps can be ticked off** (`completed_steps`, saved on the server). Steps are
  derived, so a tick refers to a key: the task number, or iteration + a hash of
  the checked text. A change request therefore reopens the checks while finished
  tasks stay finished; starting over clears everything.
