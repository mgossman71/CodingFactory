"""Build bundle (D-048): the handoff as small files instead of one document.

The single prompt inlines every spec, and the builder carries all of it through
every task. The bundle splits the same approved content so that one session
reads a short starter prompt, one task, and the few spec files that task needs.

Deterministic (no LLM call), and nothing is summarized or dropped: whatever is
not listed in a task is reachable through the spec index.
"""

import hashlib
import io
import json
import re
import zipfile
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.prompts import (
    BUILD_RULES,
    BUNDLE_INTRO,
    BUNDLE_ITERATION_INTRO,
    BUNDLE_WORKFLOW,
    STEP_FRESH,
    STEP_INTRO,
    STEP_ITERATION,
    STEP_WORKFLOW,
)
from ..models import Project, Task
from .handoff import approved_specs, superseded_map, task_label, topological_order

START_FILE = "START-HERE.md"
PROGRESS_FILE = "handoff/PROGRESS.md"
INDEX_FILE = "handoff/spec/INDEX.md"
VERIFY_FILE = "handoff/tasks/final-verification.md"

MAX_FILE_BYTES = 12_000
_IDEA_EXCERPT = 600
# Spec text checked in one verification session. Each criterion means finding
# code and a test; rubric items are judged together from the running UI.
_CRITERIA_STEP_BYTES = 18_000
_RUBRIC_STEP_BYTES = 30_000

CRITERIA_SLUG = "acceptance-criteria.json"
STORIES_SLUG = "user-stories.json"
RUBRIC_SLUG = "quality-rubric.md"

# Spec documents a task must read, by category. Everything else is on demand.
_ALWAYS = ("architecture.md",)
_BY_CATEGORY = {
    "feature": ("design-spec.md",),
    "design": ("design-spec.md", "quality-rubric.md"),
    "polish": ("design-spec.md", "quality-rubric.md"),
    "content": ("design-spec.md", "brand-and-copy.md"),
}


@dataclass
class SpecFile:
    path: str
    source: str  # artifact slug
    about: str  # what is inside, for the index
    text: str


@dataclass
class CriteriaGroup:
    story_id: str
    items: list[dict]
    paths: list[str]


@dataclass
class Step:
    """One agent session, as a prompt that needs no other file."""

    key: str  # stable identity: the task, or the iteration + content checked
    kind: str  # build | verify
    title: str
    note: str
    prompt: str


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _kb(size: int) -> str:
    return f"{size / 1000:.1f} KB"


def _slug(text: str, used: set[str], fallback: str) -> str:
    """A filename-safe name, unique within `used`."""
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:50].strip("-") or fallback
    name, n = base, 2
    while name in used:
        name, n = f"{base}-{n}", n + 1
    used.add(name)
    return name


# ---------- splitting ----------


def _headings(text: str) -> list[tuple[int, int, str]]:
    """(offset, level, title) of every ATX heading outside fenced code."""
    out: list[tuple[int, int, str]] = []
    fence = ""
    offset = 0
    for line in text.splitlines(keepends=True):
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif marker:
            fence = marker[1]
        elif heading := re.match(r"(#{1,6})\s+(.*?)\s*#*\s*$", line):
            out.append((offset, len(heading[1]), heading[2]))
        offset += len(line)
    return out


def split_markdown(text: str, limit: int = MAX_FILE_BYTES) -> list[str]:
    """Cut at headings until each piece fits, coarsest level first, then rejoin
    small neighbours. The pieces concatenate back to exactly `text`. A piece
    with no heading to cut at stays whole, over the limit."""

    def cut(piece: str, level: int) -> list[str]:
        if _size(piece) <= limit or level > 6:
            return [piece]
        starts = [off for off, lvl, _ in _headings(piece) if lvl == level and off > 0]
        bounds = [0, *starts, len(piece)]
        return [p for a, b in zip(bounds, bounds[1:]) for p in cut(piece[a:b], level + 1)]

    merged: list[str] = []
    for piece in cut(text, 1):
        if merged and _size(merged[-1]) + _size(piece) <= limit:
            merged[-1] += piece
        else:
            merged.append(piece)
    return merged


def _pack(blocks: list[str], limit: int = MAX_FILE_BYTES) -> list[list[int]]:
    """Indexes of consecutive blocks grouped under the limit."""
    out: list[list[int]] = []
    total = 0
    for i, block in enumerate(blocks):
        if out and total + _size(block) <= limit:
            out[-1].append(i)
            total += _size(block)
        else:
            out.append([i])
            total = _size(block)
    return out


# ---------- JSON specs ----------


def _items(content: str, *required: str) -> list[dict] | None:
    """The JSON list, or None when it is not the shape we know how to render
    (artifacts are operator-editable) — callers then keep the text verbatim."""
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if not isinstance(data, list) or not data:
        return None
    if not all(isinstance(d, dict) and all(isinstance(d.get(k), str) for k in required) for d in data):
        return None
    return data


def _extras(item: dict, known: set[str]) -> list[str]:
    """Fields we have no phrasing for are still carried over."""
    return [f"  - {k}: {json.dumps(v, ensure_ascii=False)}" for k, v in item.items() if k not in known]


def _criterion(item: dict) -> str:
    lines = [f"- **{item['id']}**: {item['criterion']}"]
    return "\n".join(lines + _extras(item, {"id", "criterion", "story_id"})) + "\n"


def _by_story(items: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for item in items:
        groups.setdefault(str(item.get("story_id") or "general"), []).append(item)
    return groups


def render_criteria(content: str) -> str:
    """Every acceptance criterion as compact markdown; unknown shapes verbatim."""
    items = _items(content, "id", "criterion")
    if items is None:
        return content
    return "\n".join(
        f"### {story_id}\n\n" + "".join(map(_criterion, group)) for story_id, group in _by_story(items).items()
    )


def _story(item: dict) -> str:
    lines = [f"## {item['id']}: {item['title']}", ""]
    known = {"id", "title"}
    if all(isinstance(item.get(k), str) for k in ("as_a", "i_want", "so_that")):
        lines += [f"As a {item['as_a']}, I want {item['i_want']}, so that {item['so_that']}.", ""]
        known |= {"as_a", "i_want", "so_that"}
    if isinstance(item.get("acceptance_criteria"), list):
        lines += [f"- {c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)}" for c in item["acceptance_criteria"]]
        known.add("acceptance_criteria")
    return "\n".join(lines + _extras(item, known)) + "\n\n"


def _cites(text: str, group: CriteriaGroup) -> bool:
    """Whether a task's text refers to any criterion in the group: by ID, by
    story, by ID family ("AC-AUTH-01…09"), or inside a numeric range."""

    def mentions(token: str) -> bool:
        return re.search(rf"(?<![\w-]){re.escape(token)}(?!\w)", text) is not None

    if group.story_id != "general" and mentions(group.story_id):
        return True
    for item in group.items:
        if mentions(item["id"]):
            return True
        numbered = re.fullmatch(r"(.+?)([-_.]?)(\d+)", item["id"])
        if not numbered:
            continue
        family, sep, number = numbered.groups()
        # "AC" alone is every criterion's family, so it identifies nothing; and
        # "AC-AUTH-03" names one criterion, not the AC-AUTH family.
        if "-" in family and re.search(rf"(?<![\w-]){re.escape(family)}(?!\w|[-_.]\d)", text):
            return True
        stem = re.escape(family + sep)
        ranges = re.finditer(rf"(?<![\w-]){stem}(\d+)\s*(?:…|\.{{2,3}}|-|–|—|to|through)\s*(?:{stem})?(\d+)(?!\w)", text)
        if any(int(m[1]) <= int(number) <= int(m[2]) for m in ranges):
            return True
    return False


# ---------- spec files ----------


def _spec_files(specs: list[tuple[str, str]]) -> tuple[list[SpecFile], list[CriteriaGroup]]:
    files: list[SpecFile] = []
    groups: list[CriteriaGroup] = []
    used: set[str] = set()
    for slug, content in specs:
        stem = _slug(re.sub(r"\.(md|json)$", "", slug), used, "spec")

        if slug == CRITERIA_SLUG and (items := _items(content, "id", "criterion")) is not None:
            names: set[str] = set()
            for story_id, group_items in _by_story(items).items():
                group = CriteriaGroup(story_id, group_items, [])
                blocks = [_criterion(i) for i in group_items]
                for part in _pack(blocks):
                    path = f"handoff/spec/{stem}/{_slug(story_id, names, 'group')}.md"
                    text = f"# Acceptance criteria: {story_id}\n\n" + "".join(blocks[i] for i in part)
                    files.append(SpecFile(path, slug, f"{story_id} ({len(part)} criteria)", text))
                    group.paths.append(path)
                groups.append(group)
            continue

        if slug == STORIES_SLUG and (items := _items(content, "id", "title")) is not None:
            blocks = [_story(i) for i in items]
            for n, part in enumerate(_pack(blocks), start=1):
                about = "; ".join(f"{items[i]['id']} {items[i]['title']}" for i in part)
                text = "# User stories\n\n" + "".join(blocks[i] for i in part)
                files.append(SpecFile(f"handoff/spec/{stem}/{n:02d}.md", slug, about, text))
            continue

        pieces = split_markdown(content) if slug.endswith(".md") else [content]
        if len(pieces) == 1:
            ext = "json" if slug.endswith(".json") else "md"
            files.append(SpecFile(f"handoff/spec/{stem}.{ext}", slug, slug, content))
            continue
        names = set()
        for n, piece in enumerate(pieces, start=1):
            heads = _headings(piece)
            levels = sorted(lvl for _, lvl, _ in heads)
            # The second-highest heading: under a lone title or section, list
            # what it contains rather than just its name.
            depth = levels[min(1, len(levels) - 1)] if levels else 0
            titles = [t for _, lvl, t in heads if lvl <= depth]
            name = _slug(titles[0] if titles else "", names, "part")
            text = f"<!-- {slug}, part {n} of {len(pieces)} -->\n\n{piece}"
            files.append(SpecFile(f"handoff/spec/{stem}/{n:02d}-{name}.md", slug, "; ".join(titles) or slug, text))
    return files, groups


def _index(files: list[SpecFile]) -> str:
    lines = [
        "# Specification index",
        "",
        "Open only the files the current step needs. Do not load them all.",
    ]
    source = None
    for f in files:
        if f.source != source:
            source = f.source
            lines += ["", f"## {source}", ""]
        size = _size(f.text)
        large = " — LARGE, read it in parts" if size > MAX_FILE_BYTES + 500 else ""
        lines.append(f"- `{f.path}` ({_kb(size)}{large}): {f.about}")
    return "\n".join(lines) + "\n"


# ---------- tasks ----------


def _reading_list(task: Task, files: list[SpecFile], groups: list[CriteriaGroup]) -> list[SpecFile]:
    slugs = _ALWAYS + _BY_CATEGORY.get(task.category, ())
    text = f"{task.title}\n{task.description}\n{task.acceptance_criteria}"
    cited = {path for g in groups if _cites(text, g) for path in g.paths}
    return [f for f in files if f.source in slugs or f.path in cited]


def _task_file(
    task: Task, label: str, reading: list[SpecFile], paths: dict[int, str], *, inline: bool = False
) -> str:
    """The task as a bundle file, or `inline` without references to other files."""

    def ref(number: int) -> str:
        return f"#{number} (`{paths[number]}`)" if number in paths and not inline else f"#{number}"

    lines = [f"# Task {task.number}: {task.title}", "", f"**Category:** {task.category}"]
    if label:
        lines.append(f"**Status:** {label}")
    lines.append(f"**Depends on:** {', '.join(map(ref, task.dependencies or [])) or 'none'}")
    if task.supersedes:
        lines.append(f"**Replaces:** {', '.join(map(ref, task.supersedes))} — remove what it built")
    if reading and not inline:
        lines += ["", f"## Read first ({_kb(sum(_size(f.text) for f in reading))})", ""]
        lines += [f"- `{f.path}`" for f in reading]
    if not inline:
        lines += [
            "",
            f"If this task touches an area those files do not cover, find it in `{INDEX_FILE}` and open just that file.",
        ]
    if task.description.strip():
        lines += ["", "## What to do", "", task.description.strip()]
    if task.acceptance_criteria.strip():
        lines += ["", "## Done when", "", task.acceptance_criteria.strip()]
    return "\n".join(lines) + "\n"


_VERIFY = f"""# Final verification

Every task is built. These steps check the result against the whole approved
specification. Each step names the spec files to check.

For those files:
- **Acceptance criteria:** for each criterion, find the code and the automated
  test that satisfy it. Implement or test whatever is missing.
- **Quality rubric:** review the running UI against each item and fix what fails.

Then run the full test suite and make it pass. In `{PROGRESS_FILE}`, note the
file(s) and test(s) for each criterion, or how each rubric item is met. If
anything is unmet, say so plainly — never claim success you did not verify.
"""


_VERIFY_CRITERIA = """Every task is built. Check the result against the acceptance criteria below:
for each one, find the code and the automated test that satisfy it, and
implement or test whatever is missing. Make the full test suite pass. Report the
file(s) and test(s) for each criterion. If anything is unmet, say so plainly —
never claim success you did not verify.
"""

_VERIFY_RUBRIC = """Every task is built. Review the running UI against each item of the quality
rubric below and fix what fails. Make the full test suite pass. Report how each
item is met. If anything is unmet, say so plainly — never claim success you did
not verify.
"""

_VERIFY_SUITE = """Finally, run the full test suite from a clean checkout, follow the README run steps exactly as written, and fix whatever
fails. Report the results — never claim success you did not verify.
"""


def build_bundle(session: Session, project: Project) -> dict[str, str]:
    """Path -> text of every file in the bundle."""
    return _assemble(session, project)[0]


def build_steps(session: Session, project: Project) -> list[Step]:
    """The bundle's open steps, in order, each as a self-contained prompt."""
    return _assemble(session, project)[1]


def _step_prompt(project: Project, number: int, total: int, body: str, specs: list[SpecFile]) -> str:
    parts = [
        STEP_INTRO.format(number=number, total=total),
        STEP_ITERATION if project.iteration else STEP_FRESH,
        f"**Project:** {project.name}",
        STEP_WORKFLOW,
        "Rules:\n" + BUILD_RULES.rstrip(),
        "---",
        body.strip(),
    ]
    if specs:
        parts += ["---", "The parts of the approved specification this step needs:"]
        parts += [f'<spec source="{f.source}">\n{f.text.strip()}\n</spec>' for f in specs]
    return "\n\n".join(parts) + "\n"


def _assemble(session: Session, project: Project) -> tuple[dict[str, str], list[Step]]:
    tasks = list(session.execute(select(Task).where(Task.project_id == project.id)).scalars())
    ordered = topological_order(tasks)
    superseded = superseded_map(tasks)
    files, groups = _spec_files(approved_specs(session, project))
    idea_file = SpecFile("handoff/spec/original-idea.md", "original idea", "the operator's own words", project.idea.strip() + "\n")
    while any(f.path == idea_file.path for f in files):
        idea_file.path = idea_file.path.replace(".md", "-1.md")
    files = [idea_file, *files]

    names: set[str] = set()
    width = max(2, len(str(len(ordered))))
    paths = {
        t.number: f"handoff/tasks/{n:0{width}d}-{_slug(t.title, names, 'task')}.md" for n, t in enumerate(ordered, start=1)
    }
    is_delta = project.iteration > 0

    out: dict[str, str] = {}
    steps: list[str] = []
    earlier: list[str] = []
    cited: set[str] = set()
    sessions: list[tuple[str, str, str, str, str, list[SpecFile]]] = []  # key, kind, title, note, body, specs
    for t in ordered:
        reading = _reading_list(t, files, groups)
        if t.number not in superseded:
            cited |= {f.path for f in reading}
        label = task_label(t, project, superseded)
        out[paths[t.number]] = _task_file(t, label, reading, paths)
        entry = f"Task {t.number}: {t.title} — `{paths[t.number]}`"
        if is_delta and (t.iteration != project.iteration or t.number in superseded):
            earlier.append(f"- {entry} ({label})")
        else:
            steps.append(f"- [ ] {entry}")
            body = _task_file(t, label, reading, paths, inline=True)
            sessions.append((f"task-{t.number}", "build", f"Task {t.number}: {t.title}", "", body, reading))

    checks: list[tuple[str, str, list[SpecFile]]] = []  # title, instructions, specs
    for source, title, instructions, limit in (
        (CRITERIA_SLUG, "Check acceptance criteria", _VERIFY_CRITERIA, _CRITERIA_STEP_BYTES),
        (RUBRIC_SLUG, "Check quality rubric", _VERIFY_RUBRIC, _RUBRIC_STEP_BYTES),
    ):
        sources = [f for f in files if f.source == source]
        parts = _pack([f.text for f in sources], limit)
        for n, part in enumerate(parts, start=1):
            numbered = f"{title}, part {n} of {len(parts)}" if len(parts) > 1 else title
            checks.append((numbered, instructions, [sources[i] for i in part]))
    if checks:
        title, instructions, specs = checks[-1]
        checks[-1] = (f"{title}, then the full test suite and README", f"{instructions}\n{_VERIFY_SUITE}", specs)
    else:
        checks.append(("Run the full test suite and README steps", _VERIFY_SUITE, []))

    verify: list[str] = []
    for title, instructions, specs in checks:
        uncited = [f for f in specs if f.source == CRITERIA_SLUG and f.path not in cited]
        verify.append(f"- [ ] {title}")
        verify += [f"  - `{f.path}`{' — no task cites this, look for gaps' if f in uncited else ''}" for f in specs]
        note = ""
        if uncited:
            note = "Includes requirements no build task mentions, so expect gaps"
            listed = ", ".join(f.about for f in uncited)
            instructions = f"{instructions}\nNo build task cites these, so look for gaps there first: {listed}.\n"
        digest = hashlib.sha256("\0".join(f.text for f in specs).encode()).hexdigest()[:12]
        sessions.append((f"check-{project.iteration}-{digest}", "verify", title, note, instructions, specs))

    progress = [
        f"# Progress: {project.name}",
        "",
        "## Operator notes",
        "",
        "_(Operator: write corrections or decisions here. They override every other file.)_",
        "",
        "## Build steps — in order, one per session",
        "",
        *(steps or ["(no tasks)"]),
        "",
        f"## Verification steps — after the build steps, one per session, following `{VERIFY_FILE}`",
        "",
        *verify,
        "",
    ]
    if earlier:
        progress += ["## Earlier tasks — already in the codebase, not work to do", "", *earlier, ""]
    progress += ["## Session notes", ""]

    idea = " ".join(project.idea.split())
    if len(idea) > _IDEA_EXCERPT:
        idea = f"{idea[:_IDEA_EXCERPT].rstrip()}… (full text: `{idea_file.path}`)"
    start = [
        BUNDLE_ITERATION_INTRO if is_delta else BUNDLE_INTRO,
        "",
        f"**Project:** {project.name}",
        f"**Original idea:** {idea}",
        "",
        BUNDLE_WORKFLOW,
        "",
        "Rules for every step:",
        BUILD_RULES.rstrip(),
    ]
    bundle = {
        START_FILE: "\n".join(start) + "\n",
        PROGRESS_FILE: "\n".join(progress) + "\n",
        **out,
        VERIFY_FILE: _VERIFY,
        INDEX_FILE: _index(files),
        **{f.path: f.text for f in files},
    }
    prompts = [
        Step(key, kind, title, note, _step_prompt(project, n, len(sessions), body, specs))
        for n, (key, kind, title, note, body, specs) in enumerate(sessions, start=1)
    ]
    return bundle, prompts


def zip_bundle(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return buffer.getvalue()
