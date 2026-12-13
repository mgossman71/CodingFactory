"""D-048 build bundle: the approved handoff split into small files. Nothing may
be lost in the split, and each task must point at what it needs."""

import io
import json
import re
import zipfile

import pytest

from app.db import Base, make_engine, make_session_factory
from app.models import Approval, ApprovalDecision, Project, ProjectState, Task
from app.services.bundle import (
    INDEX_FILE,
    MAX_FILE_BYTES,
    PROGRESS_FILE,
    START_FILE,
    VERIFY_FILE,
    build_bundle,
    build_steps,
    render_criteria,
    split_markdown,
)
from app.services.discovery import save_artifact
from app.services.handoff import spec_snapshot

from conftest import create_project, queue_artifact_replies, queue_discovery_replies, queue_plan, wait_for_state


@pytest.fixture
def session(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/b.db")
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as s:
        yield s


def _project(session, specs: dict[str, str], tasks: list[dict], **fields) -> Project:
    project = Project(**{"name": "Widget", "idea": "a widget app", "state": ProjectState.COMPLETED, **fields})
    session.add(project)
    session.flush()
    for slug, content in specs.items():
        save_artifact(session, project.id, slug, slug, content, "architect")
    for t in tasks:
        session.add(Task(**{"project_id": project.id, "description": "", "acceptance_criteria": "", "dependencies": [], **t}))
    session.commit()
    return project


def _criteria(*ids: str, story: str | None = None) -> list[dict]:
    return [{"id": i, "story_id": story or i.rsplit("-", 1)[0], "criterion": f"criterion {i} holds"} for i in ids]


def _task(files: dict[str, str], prefix: str) -> str:
    return next(text for path, text in files.items() if path.startswith(f"handoff/tasks/{prefix}"))


def _read_first(text: str) -> list[str]:
    return re.findall(r"(?m)^- `(handoff/spec/[^`]+)`$", text)


# ---------- splitting ----------


def test_split_loses_nothing_and_fits_the_limit():
    doc = "# Title\n\nintro\n\n" + "".join(
        f"## Section {i}\n\n" + "".join(f"### Part {i}.{j}\n\n{'é word ' * 60}\n\n" for j in range(6)) for i in range(5)
    )
    pieces = split_markdown(doc, limit=1500)
    assert "".join(pieces) == doc
    assert len(pieces) > 5
    assert all(len(p.encode()) <= 1500 for p in pieces)


def test_split_ignores_headings_inside_code_fences():
    block = "````sh\n```\n" + "## a shell comment, not a heading\n" * 20 + "````\n"
    doc = f"## One\n\n{block}\n## Two\n\ntext\n"
    pieces = split_markdown(doc, limit=200)
    assert "".join(pieces) == doc
    assert [p.splitlines()[0] for p in pieces] == ["## One", "## Two"]


def test_text_with_no_headings_stays_whole_and_is_marked_large(session):
    content = "word " * 5000
    files = build_bundle(session, _project(session, {"architecture.md": content}, []))
    assert files["handoff/spec/architecture.md"] == content
    assert "LARGE" in files[INDEX_FILE]


# ---------- content ----------


def test_every_spec_survives_the_split(session):
    brand = "# Brand\n\n" + "".join(f"## Section {i}\n\nstring-{i} {'copy ' * 600}\n\n" for i in range(8))
    criteria = _criteria("AC-AUTH-01", "AC-AUTH-02", "AC-SEND-01")
    criteria[0]["note"] = "an extra field"
    stories = [{"id": "US-1", "title": "Log in", "as_a": "owner", "i_want": "a login", "so_that": "it is private",
                "acceptance_criteria": ["story check"], "mvp": True}]
    files = build_bundle(session, _project(session, {
        "brand-and-copy.md": brand,
        "acceptance-criteria.json": json.dumps(criteria),
        "user-stories.json": json.dumps(stories),
        "extra.md": "OPERATOR ADDED",
    }, []))
    spec = "\n".join(text for path, text in files.items() if path.startswith("handoff/spec/"))
    parts = [files[p] for p in sorted(files) if p.startswith("handoff/spec/brand-and-copy/")]
    assert len(parts) > 1
    assert "".join(p.split("-->\n\n", 1)[1] for p in parts) == brand
    for needle in ("criterion AC-AUTH-02 holds", "criterion AC-SEND-01 holds", "an extra field", "a widget app",
                   "As a owner, I want a login, so that it is private.", "story check", "mvp: true", "OPERATOR ADDED"):
        assert needle in spec
    for path in files:
        if path.startswith("handoff/spec/") and path != INDEX_FILE:
            assert f"`{path}`" in files[INDEX_FILE]
    assert all(len(t.encode()) <= MAX_FILE_BYTES + 500 for t in files.values())


@pytest.mark.parametrize("content", ["{not json", '{"a": 1}', '[{"id": 3}]', "[]"])
def test_unknown_json_is_kept_verbatim(session, content):
    files = build_bundle(session, _project(session, {"acceptance-criteria.json": content}, []))
    assert files["handoff/spec/acceptance-criteria.json"] == content
    assert "`handoff/spec/acceptance-criteria.json`" in files[PROGRESS_FILE]
    assert render_criteria(content) == content


def test_approved_versions_are_used_not_later_edits(session):
    project = _project(session, {"architecture.md": "APPROVED TEXT"}, [])
    session.add(Approval(project_id=project.id, iteration=0, decision=ApprovalDecision.APPROVED,
                         artifact_versions=spec_snapshot(project)))
    save_artifact(session, project.id, "architecture.md", "a", "LATER EDIT", "user")
    session.commit()
    files = build_bundle(session, project)
    assert files["handoff/spec/architecture.md"] == "APPROVED TEXT"


# ---------- tasks ----------


@pytest.mark.parametrize("citation, expected", [
    ("per AC-AUTH-01", {"auth"}),
    ("per AC-AUTH-01…09", {"auth"}),
    ("all AC-SEND criteria", {"send"}),
    ("covers S02-send", {"send"}),
    ("AC-AUTH-02 and AC-SEND-01", {"auth", "send"}),
    ("AC-AUTHOR-01, AC-AUTH-011, see AC docs", set()),
])
def test_task_lists_the_criteria_groups_it_cites(session, citation, expected):
    criteria = _criteria("AC-AUTH-01", "AC-AUTH-02", story="S01-auth") + _criteria("AC-SEND-01", story="S02-send")
    files = build_bundle(session, _project(
        session, {"acceptance-criteria.json": json.dumps(criteria)},
        [{"number": 1, "title": "Work", "description": citation, "category": "infra"}],
    ))
    names = {"auth": "s01-auth", "send": "s02-send"}
    paths = {k: f"handoff/spec/acceptance-criteria/{v}.md" for k, v in names.items()}
    assert set(_read_first(_task(files, "01"))) == {paths[k] for k in expected}
    # A group no task cites is flagged for verification, never silently lost.
    for key, path in paths.items():
        line = next(ln for ln in files[PROGRESS_FILE].splitlines() if path in ln)
        assert ("no task cites this" in line) == (key not in expected)


def test_numeric_range_covers_ids_without_a_family(session):
    criteria = [c for n in range(1, 7) for c in _criteria(f"AC-{n}", story=f"story {(n + 1) // 2}")]
    files = build_bundle(session, _project(
        session, {"acceptance-criteria.json": json.dumps(criteria)},
        [{"number": 1, "title": "Work", "description": "AC-2 to AC-4", "category": "infra"}],
    ))
    assert _read_first(_task(files, "01")) == [
        "handoff/spec/acceptance-criteria/story-1.md", "handoff/spec/acceptance-criteria/story-2.md"]


def test_design_documents_are_listed_by_category(session):
    specs = {s: s for s in ("architecture.md", "design-spec.md", "brand-and-copy.md", "quality-rubric.md")}
    files = build_bundle(session, _project(session, specs, [
        {"number": n, "title": c, "category": c} for n, c in enumerate(("infra", "feature", "polish", "content"), 1)
    ]))
    listed = {c: [p.split("/")[-1] for p in _read_first(_task(files, f"0{n}"))]
              for n, c in enumerate(("infra", "feature", "polish", "content"), 1)}
    assert listed == {
        "infra": ["architecture.md"],
        "feature": ["architecture.md", "design-spec.md"],
        "polish": ["architecture.md", "design-spec.md", "quality-rubric.md"],
        "content": ["architecture.md", "brand-and-copy.md", "design-spec.md"],
    }


def test_steps_follow_dependency_order(session):
    files = build_bundle(session, _project(session, {}, [
        {"number": 1, "title": "Dependent", "dependencies": [2]},
        {"number": 2, "title": "Foundation"},
    ]))
    assert "# Task 2: Foundation" in files["handoff/tasks/01-foundation.md"]
    assert "**Depends on:** #2 (`handoff/tasks/01-foundation.md`)" in files["handoff/tasks/02-dependent.md"]
    progress = files[PROGRESS_FILE]
    assert progress.index("01-foundation") < progress.index("02-dependent") < progress.index(VERIFY_FILE)


def test_change_request_opens_only_new_tasks(session):
    files = build_bundle(session, _project(session, {}, [
        {"number": 1, "title": "Kept"},
        {"number": 2, "title": "Old list"},
        {"number": 3, "title": "New list", "iteration": 1, "supersedes": [2]},
    ], iteration=1))
    open_steps = [ln for ln in files[PROGRESS_FILE].splitlines() if ln.startswith("- [ ] Task")]
    assert len(open_steps) == 1 and "Task 3" in open_steps[0]
    assert "SUPERSEDED by task 3" in files[PROGRESS_FILE]
    assert "**Replaces:** #2 (`handoff/tasks/02-old-list.md`)" in _task(files, "03")
    assert "EXISTING" in files[START_FILE]


def test_starter_prompt_stays_small(session):
    files = build_bundle(session, _project(
        session, {"architecture.md": "x " * 20000},
        [{"number": n, "title": "t" * 300, "description": "d" * 5000} for n in range(1, 41)],
        idea="long idea " * 2000,
    ))
    assert len(files[START_FILE].encode()) < 8000
    assert files["handoff/spec/original-idea.md"].count("long idea") == 2000


# ---------- self-contained steps ----------


def test_steps_carry_their_specs_and_name_no_bundle_files(session):
    criteria = _criteria("AC-AUTH-01") + _criteria("AC-SEND-01")
    project = _project(session, {
        "architecture.md": "ARCH TEXT", "quality-rubric.md": "RUBRIC TEXT",
        "acceptance-criteria.json": json.dumps(criteria),
    }, [
        {"number": 1, "title": "Login", "description": "do AC-AUTH-01", "category": "infra", "dependencies": [2]},
        {"number": 2, "title": "Base", "category": "infra"},
    ])
    steps = build_steps(session, project)
    assert [(s.kind, s.title) for s in steps] == [
        ("build", "Task 2: Base"),
        ("build", "Task 1: Login"),
        ("verify", "Check acceptance criteria"),
        ("verify", "Check quality rubric, then the full test suite and README"),
    ]
    login = steps[1].prompt
    assert "step 2 of 4" in login and "ARCH TEXT" in login and "criterion AC-AUTH-01 holds" in login
    assert "AC-SEND-01" not in login and "RUBRIC TEXT" not in login
    assert steps[2].note and "look for gaps there first: AC-SEND (1 criteria)." in steps[2].prompt
    assert "criterion AC-AUTH-01 holds" in steps[2].prompt and "criterion AC-SEND-01 holds" in steps[2].prompt
    assert "RUBRIC TEXT" in steps[3].prompt and "README run steps" in steps[3].prompt
    assert all("handoff/" not in s.prompt for s in steps)


def test_verification_is_a_few_steps_not_one_per_group(session):
    criteria = [c for g in range(20) for c in _criteria(*(f"AC-G{g}-{n}" for n in range(6)))]
    for c in criteria:
        c["criterion"] += " x" * 100
    steps = build_steps(session, _project(session, {"acceptance-criteria.json": json.dumps(criteria)}, []))
    assert 2 <= len(steps) <= 3
    assert all(any(c["criterion"] in s.prompt for s in steps) for c in criteria)


def test_verification_keys_change_with_the_iteration(session):
    """A change request reopens the checks; a task number is never reused."""
    project = _project(session, {"acceptance-criteria.json": json.dumps(_criteria("AC-A-1"))}, [{"number": 1, "title": "T"}])
    first = [s.key for s in build_steps(session, project)]
    assert first == [s.key for s in build_steps(session, project)]
    project.iteration = 1
    assert build_steps(session, project)[-1].key not in first


def test_change_request_steps_skip_delivered_tasks(session):
    steps = build_steps(session, _project(session, {}, [
        {"number": 1, "title": "Old"},
        {"number": 2, "title": "New", "iteration": 1, "supersedes": [1]},
    ], iteration=1))
    assert [s.title for s in steps if s.kind == "build"] == ["Task 2: New"]
    assert "EXISTING" in steps[0].prompt and "**Replaces:** #1 — remove what it built" in steps[0].prompt


# ---------- API ----------


def test_bundle_endpoints(env):
    for name in ("bundle", "start", "steps", "steps/1"):
        assert env.client.get(f"/api/projects/nope/handoff/{name}").status_code == 404
    queue_discovery_replies(env, with_questions=False)
    queue_artifact_replies(env)
    pid = create_project(env)
    wait_for_state(env, pid, {ProjectState.AWAITING_APPROVAL})
    for name in ("bundle", "start", "steps", "steps/1"):
        assert env.client.get(f"/api/projects/{pid}/handoff/{name}").status_code == 409

    with env.sessions() as s:
        versions = spec_snapshot(s.get(Project, pid))
    queue_plan(env)
    resp = env.client.post(f"/api/projects/{pid}/approval", json={"decision": "APPROVED", "artifact_versions": versions})
    assert resp.status_code == 200, resp.text
    wait_for_state(env, pid, {ProjectState.COMPLETED})

    resp = env.client.get(f"/api/projects/{pid}/handoff/bundle")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(resp.content))
    assert archive.testzip() is None
    names = archive.namelist()
    assert len(set(names)) == len(names)
    assert all(re.fullmatch(r"[A-Za-z0-9-]+(/[A-Za-z0-9-]+)*\.(md|json)", n) for n in names)
    start = env.client.get(f"/api/projects/{pid}/handoff/start").text
    assert archive.read(START_FILE).decode() == start

    steps = env.client.get(f"/api/projects/{pid}/handoff/steps").json()
    assert [s["number"] for s in steps] == list(range(1, len(steps) + 1))
    for s in steps:
        text = env.client.get(f"/api/projects/{pid}/handoff/steps/{s['number']}").text
        assert len(text.encode()) == s["size"]
    for bad in (0, len(steps) + 1):
        assert env.client.get(f"/api/projects/{pid}/handoff/steps/{bad}").status_code == 404

    # ---- ticking steps off ----
    def done() -> list[str]:
        return [s["key"] for s in env.client.get(f"/api/projects/{pid}/handoff/steps").json() if s["done"]]

    base = f"/api/projects/{pid}/handoff/steps"
    assert done() == []
    for _ in range(2):  # repeating it is harmless
        assert env.client.put(f"{base}/task-1/done", json={"done": True}).status_code == 204
    assert env.client.put(f"{base}/{steps[-1]['key']}/done", json={"done": True}).status_code == 204
    assert done() == ["task-1", steps[-1]["key"]]
    assert env.client.put(f"{base}/task-1/done", json={"done": False}).status_code == 204
    assert done() == [steps[-1]["key"]]
    assert env.client.put(f"{base}/task-99/done", json={"done": True}).status_code == 404

    # Starting over reuses task numbers, so it must drop the ticks.
    assert env.client.post(f"/api/projects/{pid}/restart").status_code == 200
    with env.sessions() as s:
        assert s.get(Project, pid).completed_steps == []
    assert env.client.delete(f"/api/projects/{pid}").status_code == 204
