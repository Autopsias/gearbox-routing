"""Tests for check_doc_v2.py rules, v2 check_doc hooks, and run_guided.sh v2 flags."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_doc  # noqa: E402

SKILL = HERE.parent
BRIEF_TPL = (SKILL / "templates" / "brief.md").read_text()
SECTIONS = ["Problem", "Who has it", "Today", "Success", "Out of scope", "Risks"]
LOG = (
    "# Log — test\n\n"
    "## L1 · 2026-12-03 · brief · problem · answer\nQ: q\nA: \"north region\"\n\n"
    "## L2 · 2026-12-03 · brief · today · answer\nQ: q\nA: \"manual spreadsheet\"\n"
)
SOURCES = "| Id | Source | Location | Date |\n|---|---|---|---|\n| S1 | input | notes | 2026-12-03 |\n"
TICK = "\x60"
FENCE = TICK * 3


def make_doc(tmp: Path, line: str = "North region. [L1]", path: str = "freeform",
             status: str = "draft", extra: str = "", log: str | None = LOG,
             tpl_name: str = "brief", tpl_ver: str = "1.0") -> Path:
    d = tmp / "docs" / "spec"
    d.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"\n## {s}\n{line if s == 'Problem' else 'Settled. [L1]'}\n" for s in SECTIONS
    )
    text = (
        f"---\ntemplate: {tpl_name}\ntemplate_version: \"{tpl_ver}\"\ntitle: T\n"
        f"status: {status}\npath: {path}\ncreated: 2026-12-03\nupdated: 2026-12-03\n"
        f"log: docs/spec/log.md\n---\n# T\n{body}{extra}\n## Sources\n{SOURCES}"
    )
    p = d / f"{tpl_name}.md"
    p.write_text(text)
    if log is not None:
        (d / "log.md").write_text(log)
    return p


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HERE / "check_doc.py"), *args],
        capture_output=True, text=True,
    )


# ---------------------------------------------------------------- freeform & missing marker

def test_freeform_frontmatter_and_planted_missing_marker(tmp_path):
    base = tmp_path / "base.md"
    base.write_text("")
    good = make_doc(tmp_path / "good", line="North region. [L1]", path="freeform")
    r = run_cli(str(good), "--log-base", str(base))
    assert r.returncode == 0, r.stdout

    bad = make_doc(tmp_path / "bad", line="Uncited freeform claim.", path="freeform")
    r2 = run_cli(str(bad), "--log-base", str(base))
    assert r2.returncode == 1 and "I1/I2" in r2.stdout, r2.stdout


# ---------------------------------------------------------------- v2 IDs, I3, and inline code

@pytest.mark.parametrize("line", [
    "Tracks OKR-1, INV-2, UJ-3, and ASK-4. [ASSUMPTION]",
    "Maps E01, E01-FR-1, E01-OQ-2, FR-3, NFR-4, and NFR5. [ASSUMPTION]",
])
def test_v2_id_allowlist_passes_i3(tmp_path, line):
    base = tmp_path / "base.md"
    base.write_text("")
    doc = make_doc(tmp_path, line=line)
    r = run_cli(str(doc), "--log-base", str(base))
    assert r.returncode == 0, r.stdout


@pytest.mark.parametrize("line", [
    "Retry within `45` seconds. [ASSUMPTION]",
    "Fits MP3 files. [ASSUMPTION]",
], ids=["planted_inline_digit_i3", "planted_mp3_not_allowlisted_i3"])
def test_planted_i3_digits_and_inline_code_fail(tmp_path, line):
    base = tmp_path / "base.md"
    base.write_text("")
    doc = make_doc(tmp_path, line=line)
    r = run_cli(str(doc), "--log-base", str(base))
    assert r.returncode == 1 and "I3:" in r.stdout, r.stdout


# ---------------------------------------------------------------- OQ-specific regexes

def test_epic_oq_passes_and_planted_epic_fr_requires_provenance(tmp_path):
    base = tmp_path / "base.md"
    base.write_text("")
    good = make_doc(
        tmp_path / "good",
        line="- E01-OQ-1: Who approves?",
        extra="\n## Open questions\n- E01-OQ-2: closed by L1\n",
    )
    r = run_cli(str(good), "--log-base", str(base))
    assert r.returncode == 0, r.stdout

    blocking_final = make_doc(
        tmp_path / "blocking",
        status="final",
        extra="\n## Open questions\n- E01-OQ-1: Who approves? — blocking\n",
    )
    r_blk = run_cli(str(blocking_final), "--log-base", str(base))
    assert r_blk.returncode == 1 and "I11:" in r_blk.stdout, r_blk.stdout

    planted_fr = make_doc(tmp_path / "fr_no_marker", line="- E01-FR-1: Who approves?")
    r_fr = run_cli(str(planted_fr), "--log-base", str(base))
    assert r_fr.returncode == 1 and "I1/I2" in r_fr.stdout, r_fr.stdout


# ---------------------------------------------------------------- forbid_id_prefixes

def _forbid_tpl(tmp: Path) -> Path:
    p = tmp / "brief.md"
    p.write_text(BRIEF_TPL.replace('version: "1.0"', 'version: "1.0"\nforbid_id_prefixes: [FR-]'))
    return p


@pytest.mark.parametrize("line,want_code", [
    ("References E01-FR-1 and NFR-2 safely. [L1]", 0),
    (f"Example only. [L1]\n{FENCE}\nFR-1 inside fence is ignored\n{FENCE}", 0),
    ("Defines FR-1 directly. [L1]", 1),
    ("Mentions `FR-1` inline. [L1]", 1),
], ids=["allow_epic_and_nfr", "fenced_fr_ignored", "planted_bare_fr_forbidden", "planted_inline_fr_forbidden"])
def test_forbid_id_prefixes(tmp_path, line, want_code):
    tpl = _forbid_tpl(tmp_path)
    base = tmp_path / "base.md"
    base.write_text("")
    doc = make_doc(tmp_path, line=line)
    r = run_cli(str(doc), "--template", str(tpl), "--log-base", str(base))
    assert r.returncode == want_code, r.stdout
    if want_code == 1:
        assert "V2-forbid-id" in r.stdout


# ---------------------------------------------------------------- Mermaid visual content

@pytest.mark.parametrize("line,want_code", [
    (f"{FENCE}mermaid\ngraph TD\n  A --> B\n{FENCE}", 0),
    (f"{FENCE}mermaid\n\n{FENCE}", 1),
    (f"{FENCE}python\nx = 1\n{FENCE}", 1),
], ids=["mermaid_nonempty_fills", "planted_empty_mermaid_fails", "planted_non_mermaid_fence_fails"])
def test_mermaid_filled(tmp_path, line, want_code):
    base = tmp_path / "base.md"
    base.write_text("")
    doc = make_doc(tmp_path, line=line)
    r = run_cli(str(doc), "--log-base", str(base))
    assert r.returncode == want_code, r.stdout
    if want_code == 1:
        assert "is empty" in r.stdout


# ---------------------------------------------------------------- --trace multi-hyphen IDs

def test_trace_multi_hyphen_epic_ids(tmp_path):
    spec = (
        "---\nendeavour: T\n---\n# T\n\n## Requirements\n"
        "- E01-FR-1: Sync records — shown by: test [L1]\n"
        "- E02-FR-04: Export CSV — shown by: test [L2]\n"
    )
    (tmp_path / "SPEC.md").write_text(spec)
    (tmp_path / "log.md").write_text(LOG)
    r = run_cli("--trace", str(tmp_path / "SPEC.md"), str(tmp_path / "log.md"))
    assert r.returncode == 0 and "E01-FR-1 <- L1" in r.stdout and "E02-FR-04 <- L2" in r.stdout, r.stdout

    # SPEC.md has no template: the plain call runs the same trace, and says what is missing when it cannot
    r_plain = run_cli(str(tmp_path / "SPEC.md"), "--log", str(tmp_path / "log.md"))
    assert (r_plain.returncode, r_plain.stdout) == (0, r.stdout), r_plain.stdout
    (tmp_path / "SPEC.md").write_text(spec.replace("endeavour: T", "endeavour: T\nlog: log.md"))
    assert run_cli(str(tmp_path / "SPEC.md")).stdout == r.stdout
    (tmp_path / "SPEC.md").write_text(spec)
    r_no_log = run_cli(str(tmp_path / "SPEC.md"))
    assert r_no_log.returncode == 1 and "SPEC.md has no template: give its log with --log" in r_no_log.stdout, r_no_log.stdout

    # Planted malformed multi-hyphen ID starting a segment with a digit is rejected
    (tmp_path / "SPEC_BAD.md").write_text(
        "---\nendeavour: T\n---\n# T\n\n## Requirements\n- E01-7-FR-1: Bad id [L1]\n"
    )
    r_bad = run_cli("--trace", str(tmp_path / "SPEC_BAD.md"), str(tmp_path / "log.md"))
    assert r_bad.returncode == 1 and "TR-none" in r_bad.stdout, r_bad.stdout


# ---------------------------------------------------------------- version-aware archive lookup & lint

def test_archive_template_lookup_and_lint(tmp_path):
    root = tmp_path / "skill"
    (root / "templates" / "archive").mkdir(parents=True)
    # Active template bumped to 2.0; archived v1.0 keeps original sections
    (root / "templates" / "brief.md").write_text(BRIEF_TPL.replace('version: "1.0"', 'version: "2.0"'))
    arch_good = root / "templates" / "archive" / "brief-v1.0.md"
    arch_good.write_text(BRIEF_TPL)
    arch_bad = root / "templates" / "archive" / "brief.md"
    arch_bad.write_text(BRIEF_TPL)

    # Active template still passes lint
    assert check_doc.lint_template(root / "templates" / "brief.md") == []
    # Archived template with <template>-v<version> passes lint
    assert check_doc.lint_template(arch_good) == []
    # Planted wrong archive filename fails lint
    bad_errs = check_doc.lint_template(arch_bad)
    assert any("brief-v1.0" in e for e in bad_errs), bad_errs

    # v1.0 document resolves archived template automatically
    base = tmp_path / "base.md"
    base.write_text("")
    doc = make_doc(tmp_path / "endeavour", tpl_ver="1.0")
    r = run_cli(str(doc), "--root", str(root), "--log-base", str(base))
    assert r.returncode == 0, r.stdout


# ---------------------------------------------------------------- --all compiler mode sentinel

@pytest.mark.parametrize("notes,files,want_err", [
    (f"Compiles via {TICK}scripts/render_tech_blueprint.py{TICK}",
     ["references/views-compiler.md", "scripts/render_tech_blueprint.py"], None),
    (f"Compiles via {TICK}scripts/render_tech_blueprint.py{TICK}",
     ["scripts/render_tech_blueprint.py"], "references/views-compiler.md is missing"),
    (f"Compiles via {TICK}scripts/render_tech_blueprint.py{TICK}",
     ["references/views-compiler.md"], "scripts/render_tech_blueprint.py is missing"),
    ("Compiles views with no script listed",
     ["references/views-compiler.md"], "names no scripts/<name>.py"),
], ids=["compiler_ok", "planted_missing_compiler_ref", "planted_missing_script", "planted_no_script_in_notes"])
def test_all_modes_compiler_sentinel(tmp_path, notes, files, want_err):
    root = tmp_path / "skill"
    for sub in ("references", "templates", "fixtures", "scripts"):
        (root / sub).mkdir(parents=True)
    contract = (
        "## 1. The mode table\n\n"
        "| Mode | Template(s) | Reads | Writes | Notes |\n"
        "|---|---|---|---|---|\n"
        f"| {TICK}views{TICK} | none (compiler) | SPEC.md | views/ | {notes} |\n"
    )
    (root / "references" / "contract.md").write_text(contract)
    for rel in files:
        (root / rel).write_text("x")
    errs = check_doc.all_modes(root)
    if want_err is None:
        assert errs == [], errs
    else:
        assert any(want_err in e for e in errs), errs


# ---------------------------------------------------------------- freeform transcripts & mid-run switching

def _write_transcript(tmp: Path, path_head: str, turns: list[tuple[str, str]],
                      switches: dict[int, str] | None = None) -> tuple[Path, Path]:
    tmp.mkdir(parents=True, exist_ok=True)
    switches = switches or {}
    lines = [f"<!-- transcript · mode: brief · path: {path_head} · owner: x · 2026-12-03 -->"]
    for i, (owner, skill) in enumerate(turns, 1):
        if i in switches:
            lines.append(f"<!-- path: {switches[i]} -->")
        lines.append(f"### T{i} · owner\n{owner}")
        lines.append(f"### T{i} · skill\n{skill}")
    t = tmp / "transcript.md"
    t.write_text("\n".join(lines) + "\n")
    doc = make_doc(tmp, path=path_head if path_head != "fsat" else "freeform")
    return doc, t


def test_freeform_transcript_ok_and_closing_zero_asks(tmp_path):
    turns = [
        ("north region", "Progress: Brief · 0 of 6 settled · next: Problem\n**Question:** Q1?\n**Question:** Q2?\n**Question:** Q3?"),
        ("manual spreadsheet", "Progress: Brief · close\nAll sections settled. Next recommended: architecture."),
    ]
    doc, t = _write_transcript(tmp_path, "freeform", turns)
    r = run_cli(str(doc), "--transcript", str(t))
    assert r.returncode == 0, r.stdout


def test_planted_freeform_four_asks_fails(tmp_path):
    turns = [
        ("north region", "Progress: Brief · 0 of 6 settled · next: Problem\n" + "\n".join(f"**Question:** Q{i}?" for i in range(1, 5))),
        ("manual spreadsheet", "Progress: Brief · close\nDone."),
    ]
    doc, t = _write_transcript(tmp_path, "freeform", turns)
    r = run_cli(str(doc), "--transcript", str(t))
    assert r.returncode == 1 and "at most 3 on freeform" in r.stdout, r.stdout


def test_planted_freeform_closing_without_progress_fails(tmp_path):
    turns = [
        ("north region", "Progress: Brief · 0 of 6 settled · next: Problem\n**Question:** Q1?"),
        ("manual spreadsheet", "All done without a progress line."),
    ]
    doc, t = _write_transcript(tmp_path, "freeform", turns)
    r = run_cli(str(doc), "--transcript", str(t))
    assert r.returncode == 1 and "T4-turns" in r.stdout, r.stdout


def test_mid_run_mode_switching_valid_and_planted_faults(tmp_path):
    # Valid: freeform (2 asks) -> coaching (1 ask) -> fast (batch of 2)
    turns = [
        ("north region", "Progress: Brief · 0 of 6 settled · next: Problem\n**Question:** Q1?\n**Question:** Q2?"),
        ("manual spreadsheet", "Progress: Brief · 2 of 6 settled · next: Today\n**Question:** Q3?"),
        ("more details", "Progress: Brief · 3 of 6 settled · next: Success\n**Question 1 of 2:** A?\n**Question 2 of 2:** B?"),
    ]
    doc, t = _write_transcript(tmp_path / "ok", "freeform", turns, switches={2: "coaching", 3: "fast"})
    r = run_cli(str(doc), "--transcript", str(t))
    assert r.returncode == 0, r.stdout

    # Planted: after switching to coaching on T2, asking 2 questions fails T1-asks
    bad_turns = [
        ("north region", "Progress: Brief · 0 of 6 settled · next: Problem\n**Question:** Q1?\n**Question:** Q2?"),
        ("manual spreadsheet", "Progress: Brief · 2 of 6 settled · next: Today\n**Question:** Q3?\n**Question:** Q4?"),
    ]
    doc2, t2 = _write_transcript(tmp_path / "bad_coach", "freeform", bad_turns, switches={2: "coaching"})
    r2 = run_cli(str(doc2), "--transcript", str(t2))
    assert r2.returncode == 1 and "at most 1" in r2.stdout, r2.stdout

    # Planted: switching into headless mid-run is disallowed
    doc3, t3 = _write_transcript(tmp_path / "bad_hl", "freeform", turns[:2], switches={2: "headless"})
    r3 = run_cli(str(doc3), "--transcript", str(t3))
    assert r3.returncode == 1 and "switching into 'headless' mid-run is disallowed" in r3.stdout, r3.stdout


# ---------------------------------------------------------------- run_guided.sh --path & --seed-dir

GUIDED_STUB = """#!/bin/bash
echo "$*" | tr '\\n' ' ' >> "$CALLS"; echo >> "$CALLS"
case "$PWD" in *.owner-cwd) echo '{"result": "owner words"}';; *)
  echo '{"result": "Progress: Brief · close\\nAll settled."}';; esac
"""


def _run_guided(tmp: Path, out: Path, *args: str) -> subprocess.CompletedProcess:
    stub = tmp / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "claude").write_text(GUIDED_STUB)
    (stub / "claude").chmod(0o755)
    env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", CALLS=str(tmp / "calls.txt"))
    return subprocess.run(
        ["bash", str(HERE / "run_guided.sh"), *args, str(out)],
        capture_output=True, text=True, env=env,
    )


def test_run_guided_default_freeform_and_explicit_path(tmp_path):
    out1 = tmp_path / "out1"
    r1 = _run_guided(tmp_path, out1, "brief")
    assert r1.returncode == 0, r1.stderr
    assert "path: freeform" in (out1 / "transcript.md").read_text()
    assert "Path: freeform." in (tmp_path / "calls.txt").read_text()

    out2 = tmp_path / "out2"
    r2 = _run_guided(tmp_path, out2, "--path", "coaching", "brief")
    assert r2.returncode == 0, r2.stderr
    assert "path: coaching" in (out2 / "transcript.md").read_text()


def test_run_guided_seed_dir_copies_without_mutating_seed(tmp_path):
    seed = tmp_path / "seed"
    (seed / "docs" / "spec").mkdir(parents=True)
    (seed / "SPEC.md").write_text("# Seed SPEC\n")
    (seed / "docs" / "spec" / "prd.md").write_text("# Seed PRD\n")
    (seed / "docs" / "spec" / "log.md").write_text(LOG)

    out = tmp_path / "out_epic"
    r = _run_guided(tmp_path, out, "--path", "freeform", "--seed-dir", str(seed), "brief")
    assert r.returncode == 0, r.stderr
    assert (out / "SPEC.md").read_text() == "# Seed SPEC\n"
    assert (out / "docs" / "spec" / "prd.md").read_text() == "# Seed PRD\n"
    assert (out / "docs" / "spec" / "log.md").read_text() == LOG
    # Seed directory stays untouched (no transcript or guided-state written there)
    assert not (seed / "transcript.md").exists()
    assert not (seed / "guided-state.json").exists()

    # --log-base must NOT be accepted by run_guided.sh
    out_bad = tmp_path / "out_bad"
    r_bad = _run_guided(tmp_path, out_bad, "--log-base", str(seed / "docs" / "spec" / "log.md"), "brief")
    assert r_bad.returncode != 0


# ---------------------------------------------------------------- S02 rework regressions (6 findings)

READBACK_STUB = """#!/bin/bash
cnt_file="$CALLS.skill_n"
case "$PWD" in *.owner-cwd) echo '{"result": "owner words"}';; *)
  n=$(cat "$cnt_file" 2>/dev/null || echo 0)
  n=$((n + 1)); echo "$n" > "$cnt_file"
  if [ "$n" -eq 1 ]; then
    echo '{"result": "Progress: Brief · 0 of 6 settled · next: Problem\\nRead-back: purpose, reader, stakes. Path: freeform."}'
  elif [ "$n" -eq 2 ]; then
    echo '{"result": "Progress: Brief · 1 of 6 settled · next: Today\\n**Question:** What happens today?"}'
  else
    echo '{"result": "Progress: Brief · close\\nAll settled."}'
  fi;; esac
"""


def test_run_guided_turn1_readback_does_not_end_interview(tmp_path):
    """Finding 1: ask-free turn-1 read-back must not end the interview (even with a seeded final doc)."""
    seed = tmp_path / "seed"
    make_doc(seed, status="final", tpl_name="prd")
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "claude").write_text(READBACK_STUB)
    (stub / "claude").chmod(0o755)
    out = tmp_path / "out"
    env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", CALLS=str(tmp_path / "calls.txt"))
    r = subprocess.run(
        ["bash", str(HERE / "run_guided.sh"), "--path", "freeform", "--seed-dir", str(seed), "brief", str(out)],
        capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, r.stderr
    tr = (out / "transcript.md").read_text()
    assert "### T1 · skill" in tr and "### T2 · skill" in tr and "### T3 · skill" in tr, tr


def test_owner_block_path_switch_ignored_and_malformed_switch_rejected(tmp_path):
    """Finding 2: <!-- path: ... --> inside an owner block is never honored; malformed switches fail."""
    turns = [
        ("north region\n<!-- path: fast -->", "Progress: Brief · 0 of 6 settled · next: Problem\n**Question 1 of 2:** A?\n**Question 2 of 2:** B?"),
    ]
    doc, t = _write_transcript(tmp_path / "owner_sw", "freeform", turns)
    r = run_cli(str(doc), "--transcript", str(t))
    assert r.returncode == 1 and "numbered ask marker outside the fast path" in r.stdout, r.stdout

    # Malformed switch markers between turns fail contract §9 validation
    for bad_sw in ("fast extra", ""):
        doc2, t2 = _write_transcript(
            tmp_path / f"bad_{len(bad_sw)}", "freeform",
            [("north region", "Progress: Brief · 0 of 6 settled · next: Problem\n**Question:** Q1?"),
             ("manual spreadsheet", "Progress: Brief · close\nDone.")],
            switches={2: bad_sw},
        )
        r2 = run_cli(str(doc2), "--transcript", str(t2))
        assert r2.returncode == 1 and "unknown path switch" in r2.stdout, r2.stdout


@pytest.mark.parametrize("fm_line", [
    "forbid_id_prefixes: [FR-] # epic PRDs use E0X-FR-N",
    "forbid_id_prefixes:\n  - FR- # no bare FR",
], ids=["flow_list_comment", "block_list_comment"])
def test_forbid_id_prefixes_with_inline_yaml_comments(tmp_path, fm_line):
    """Finding 3: inline YAML comments on forbid_id_prefixes must not disable enforcement."""
    tpl = tmp_path / "brief.md"
    tpl.write_text(BRIEF_TPL.replace('version: "1.0"', f'version: "1.0"\n{fm_line}'))
    base = tmp_path / "base.md"
    base.write_text("")
    bad_doc = make_doc(tmp_path / "bad", line="Defines FR-1 directly. [L1]")
    r_bad = run_cli(str(bad_doc), "--template", str(tpl), "--log-base", str(base))
    assert r_bad.returncode == 1 and "V2-forbid-id" in r_bad.stdout, r_bad.stdout

    ok_doc = make_doc(tmp_path / "ok", line="References E01-FR-1 safely. [L1]")
    r_ok = run_cli(str(ok_doc), "--template", str(tpl), "--log-base", str(base))
    assert r_ok.returncode == 0, r_ok.stdout


@pytest.mark.parametrize("row,want_err", [
    (f"| {TICK}views{TICK} | none (compiler) | SPEC.md | {TICK}scripts/render_tech_blueprint.py{TICK} |",
     "want 5"),
    (f"| {TICK}views{TICK} | none (compiler) | SPEC.md | {TICK}scripts/render_tech_blueprint.py{TICK} |  |",
     "names no scripts/<name>.py"),
], ids=["missing_notes_col_4_cells", "script_in_writes_empty_notes"])
def test_compiler_mode_rejects_script_outside_notes_cell(tmp_path, row, want_err):
    """Finding 4: compiler check must read scripts/<name>.py strictly from the 5th (Notes) cell."""
    root = tmp_path / "skill"
    for sub in ("references", "templates", "fixtures", "scripts"):
        (root / sub).mkdir(parents=True)
    (root / "references" / "views-compiler.md").write_text("x")
    (root / "scripts" / "render_tech_blueprint.py").write_text("x")
    contract = (
        "## 1. The mode table\n\n"
        "| Mode | Template(s) | Reads | Writes | Notes |\n"
        "|---|---|---|---|---|\n"
        f"{row}\n"
    )
    (root / "references" / "contract.md").write_text(contract)
    errs = check_doc.all_modes(root)
    assert any(want_err in e for e in errs), errs


def test_run_guided_seeded_prd_epic_and_owner_sheet_flag(tmp_path):
    """Finding 5: seeded prd-epic copies seed cleanly, validates log-base append/corruption, and --owner-sheet works."""
    seed = tmp_path / "seed"
    (seed / "docs" / "spec").mkdir(parents=True)
    (seed / "SPEC.md").write_text("# Seed SPEC\n")
    (seed / "docs" / "spec" / "log.md").write_text(LOG)

    out = tmp_path / "out_epic"
    r = _run_guided(tmp_path, out, "--path", "freeform", "--seed-dir", str(seed), "prd-epic")
    assert r.returncode == 0, r.stderr
    assert (out / "SPEC.md").read_text() == "# Seed SPEC\n"
    assert not (seed / "transcript.md").exists()

    out_log = out / "docs" / "spec" / "log.md"
    seed_log = seed / "docs" / "spec" / "log.md"
    out_log.write_text(LOG + "\n## L3 · 2026-12-03 · prd-epic · problem · answer\nQ: q\nA: \"owner words\"\n")
    r_ok = run_cli("--transcript", str(out / "transcript.md"), "--log", str(out_log), "--log-base", str(seed_log))
    assert r_ok.returncode == 0, r_ok.stdout

    # Corrupted/truncated output log must fail check_doc.py against --log-base
    out_log.write_text("# Log — test\n\n## L1 · 2026-12-03 · brief · problem · answer\nQ: q\nA: \"altered\"\n")
    r_bad = run_cli("--transcript", str(out / "transcript.md"), "--log", str(out_log), "--log-base", str(seed_log))
    assert r_bad.returncode == 1, r_bad.stdout

    custom = tmp_path / "custom-owner.md"
    custom.write_text("# Owner\nFact 1: north\nFact 2: south\n")
    out2 = tmp_path / "out_custom"
    r2 = _run_guided(tmp_path, out2, "--owner-sheet", str(custom), "prd-epic")
    assert r2.returncode == 0, r2.stderr

    out3 = tmp_path / "out_missing"
    r3 = _run_guided(tmp_path, out3, "nonexistent-mode")
    assert r3.returncode != 0 and "no owner sheet" in r3.stderr


def test_run_guided_rejects_nested_seed_and_out_dirs(tmp_path):
    """Finding 6: out-dir equal to or nested inside seed-dir (or vice versa) fails closed without mutating seed."""
    seed = tmp_path / "review-seed"
    seed.mkdir()
    (seed / "SPEC.md").write_text("# Read-only seed\n")

    nested_out = seed / "output"
    r1 = _run_guided(tmp_path, nested_out, "--path", "freeform", "--seed-dir", str(seed), "brief")
    assert r1.returncode != 0 and "nested" in r1.stderr
    assert not nested_out.exists()

    r2 = _run_guided(tmp_path, tmp_path, "--path", "freeform", "--seed-dir", str(seed), "brief")
    assert r2.returncode != 0 and "nested" in r2.stderr

    r3 = _run_guided(tmp_path, seed, "--path", "freeform", "--seed-dir", str(seed), "brief")
    assert r3.returncode != 0 and "nested" in r3.stderr


# ---------------------------------------------------------------- S02 rework attempt 2 (6 edge cases + 1 advisory)

def test_forbid_id_prefixes_multiline_yaml_flow_list(tmp_path):
    """Edge case 1: multiline YAML flow list for forbid_id_prefixes rejects inline FR-1."""
    tpl = tmp_path / "brief.md"
    fm_block = 'version: "1.0"\nforbid_id_prefixes: [ # multiline\n  FR-, # no bare FR\n  "NFR-"\n]'
    tpl.write_text(BRIEF_TPL.replace('version: "1.0"', fm_block))
    base = tmp_path / "base.md"
    base.write_text("")

    bad = make_doc(tmp_path / "bad", line="Mentions `FR-1` inline. [L1]")
    r_bad = run_cli(str(bad), "--template", str(tpl), "--log-base", str(base))
    assert r_bad.returncode == 1 and "V2-forbid-id" in r_bad.stdout, r_bad.stdout

    ok = make_doc(tmp_path / "ok", line="References E01-FR-1 safely. [L1]")
    r_ok = run_cli(str(ok), "--template", str(tpl), "--log-base", str(base))
    assert r_ok.returncode == 0, r_ok.stdout


def test_run_guided_seed_dir_rejects_non_create_or_nonempty_out(tmp_path):
    """Edge case 2: --seed-dir fails closed for --intent validate/update or non-empty out-dir without overwriting."""
    seed = tmp_path / "seed"
    (seed / "docs" / "spec").mkdir(parents=True)
    (seed / "docs" / "spec" / "prd.md").write_text("# Seed PRD\n")

    out = tmp_path / "existing_out"
    (out / "docs" / "spec").mkdir(parents=True)
    existing = out / "docs" / "spec" / "prd.md"
    existing.write_text("# Original PRD\n")

    for extra_args in (["--intent", "validate"], ["--intent", "update"], []):
        r = _run_guided(tmp_path, out, "--path", "freeform", "--seed-dir", str(seed), *extra_args, "brief")
        assert r.returncode == 1, (extra_args, r.stderr)
        assert existing.read_text() == "# Original PRD\n"


def test_run_guided_readonly_0555_seed_produces_writable_out(tmp_path):
    """Edge case 3: copying a read-only 0555 seed directory produces writable out-dir files and dirs."""
    seed = tmp_path / "ro_seed"
    (seed / "docs" / "spec").mkdir(parents=True)
    (seed / "SPEC.md").write_text("# RO Seed\n")
    (seed / "docs" / "spec" / "log.md").write_text(LOG)
    try:
        (seed / "SPEC.md").chmod(0o444)
        (seed / "docs" / "spec" / "log.md").chmod(0o444)
        (seed / "docs" / "spec").chmod(0o555)
        (seed / "docs").chmod(0o555)
        seed.chmod(0o555)

        out = tmp_path / "out_rw"
        r = _run_guided(tmp_path, out, "--path", "freeform", "--seed-dir", str(seed), "brief")
        assert r.returncode == 0, r.stderr
        assert os.access(out, os.W_OK) and os.access(out / "docs" / "spec", os.W_OK)
        assert os.access(out / "SPEC.md", os.W_OK) and os.access(out / "docs" / "spec" / "log.md", os.W_OK)
        (out / "SPEC.md").write_text("# Modified\n")
        (out / "docs" / "spec" / "new.md").write_text("# New\n")
    finally:
        seed.chmod(0o755)
        (seed / "docs").chmod(0o755)
        (seed / "docs" / "spec").chmod(0o755)
        (seed / "SPEC.md").chmod(0o644)
        (seed / "docs" / "spec" / "log.md").chmod(0o644)


@pytest.mark.parametrize("example", [
    "    <!-- path: fast -->",
    "<!-- example:\n<!-- path: fast -->\n-->",
], ids=["indented_path_switch", "multiline_html_comment_path_switch"])
def test_transcript_ignores_indented_and_commented_path_switches(tmp_path, example):
    """Edge case 4: indented or multiline-commented <!-- path: fast --> must not switch active path."""
    turns = [
        ("north region", f"Progress: Brief · 0 of 6 settled · next: Problem\n{example}\n**Question 1 of 2:** A?\n**Question 2 of 2:** B?"),
    ]
    doc, t = _write_transcript(tmp_path, "freeform", turns)
    r = run_cli(str(doc), "--transcript", str(t))
    assert r.returncode == 1 and "numbered ask marker outside the fast path" in r.stdout, r.stdout


def test_compiler_mode_rejects_directory_as_required_file(tmp_path):
    """Edge case 5: check_doc.py --all fails when references/<mode>-compiler.md is a directory."""
    root = tmp_path / "skill"
    for sub in ("references", "templates", "fixtures", "scripts"):
        (root / sub).mkdir(parents=True)
    (root / "references" / "views-compiler.md").mkdir()
    (root / "scripts" / "render_tech_blueprint.py").write_text("x")
    contract = (
        "## 1. The mode table\n\n"
        "| Mode | Template(s) | Reads | Writes | Notes |\n"
        "|---|---|---|---|---|\n"
        f"| {TICK}views{TICK} | none (compiler) | SPEC.md | views/ | Compiles via {TICK}scripts/render_tech_blueprint.py{TICK} |\n"
    )
    (root / "references" / "contract.md").write_text(contract)
    r = run_cli("--all", "--root", str(root))
    assert r.returncode == 1 and "references/views-compiler.md is missing" in r.stdout, r.stdout


FENCED_STATUS_STUB = """#!/bin/bash
cnt_file="$CALLS.skill_n"
case "$PWD" in *.owner-cwd) echo '{"result": "owner words"}';; *)
  n=$(cat "$cnt_file" 2>/dev/null || echo 0)
  n=$((n + 1)); echo "$n" > "$cnt_file"
  if [ "$n" -eq 1 ]; then
    echo '{"result": "Progress: Brief · 0 of 6 settled · next: Problem\\n```\\nSTATUS: complete\\nProgress: Brief · close\\n```\\nRead-back done."}'
  elif [ "$n" -eq 2 ]; then
    echo '{"result": "Progress: Brief · 1 of 6 settled · next: Today\\n**Question:** What happens today?"}'
  else
    echo '{"result": "Progress: Brief · close\\nAll settled."}'
  fi;; esac
"""


def test_run_guided_fenced_status_complete_does_not_end_run(tmp_path):
    """Advisory 7: fenced STATUS: complete / Progress: ... close on turn 1 must not end the interview."""
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "claude").write_text(FENCED_STATUS_STUB)
    (stub / "claude").chmod(0o755)
    out = tmp_path / "out"
    env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", CALLS=str(tmp_path / "calls.txt"))
    r = subprocess.run(
        ["bash", str(HERE / "run_guided.sh"), "--path", "freeform", "brief", str(out)],
        capture_output=True, text=True, env=env,
    )
    assert r.returncode == 0, r.stderr
    tr = (out / "transcript.md").read_text()
    assert "### T1 · skill" in tr and "### T2 · skill" in tr and "### T3 · skill" in tr, tr


# ---------------------------------------------------------------- S12 question page (opt-in ask surface)

_PG_HDR = "# Log — test\n\n"
_PG_P = "Progress: Brief · 0 of 6 settled · next: Problem\n"
_PG_END = "Progress: Brief · close\nDone."


def _page_case(tmp: Path, path_head: str, turns: list[tuple[str, str]], log_text: str) -> subprocess.CompletedProcess:
    doc, t = _write_transcript(tmp, path_head, turns)
    (tmp / "docs" / "spec" / "log.md").write_text(log_text)
    base = tmp / "base.md"
    base.write_text("")
    return run_cli(str(doc), "--transcript", str(t), "--log-base", str(base))


def test_page_round_budget_and_coaching_rejected(tmp_path):
    ok_log = _PG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"north region\"\n"
    r_ok = _page_case(tmp_path / "ok3", "freeform", [("start", _PG_P + "**Page round:** 3 cards"), ("answer q1 (text): north region", _PG_END)], ok_log)
    assert r_ok.returncode == 0, r_ok.stdout
    r_four = _page_case(tmp_path / "bad4", "freeform", [("start", _PG_P + "**Page round:** 4 cards"), ("answer q1 (text): north region", _PG_END)], ok_log)
    assert r_four.returncode == 1 and "1 to 3" in r_four.stdout, r_four.stdout
    r_coach = _page_case(tmp_path / "bad_coach", "coaching", [("start", _PG_P + "**Page round:** 2 cards"), ("answer q1 (text): north region", _PG_END)], ok_log)
    assert r_coach.returncode == 1 and "freeform only" in r_coach.stdout, r_coach.stdout


def test_page_quote_missing_in_send(tmp_path):
    log = _PG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"south region\"\n"
    r = _page_case(tmp_path, "freeform", [("start", _PG_P + "**Page round:** 1 card"), ("answer q1 (text): north region", _PG_END)], log)
    assert r.returncode == 1 and "T2-log-quotes" in r.stdout, r.stdout


def test_page_quote_rejects_card_id(tmp_path):
    log = _PG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"q1\"\n"
    r = _page_case(tmp_path, "freeform", [("start", _PG_P + "**Page round:** 1 card"), ("answer q1 (text): north region", _PG_END)], log)
    assert r.returncode == 1 and "T2-log-quotes" in r.stdout, r.stdout


def test_page_accept_needs_its_card(tmp_path):
    log = _PG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: North.\nClick: answer q2 accept #1: Who?\nA: \"[click]\"\n"
    r = _page_case(tmp_path, "freeform", [("start", _PG_P + "**Page round:** 2 cards"), ("answer q1 (accept): accept q1", _PG_END)], log)
    assert r.returncode == 1 and "Click: answer q2 accept #1" in r.stdout, r.stdout


def test_page_typed_accept_is_not_a_click(tmp_path):
    log = _PG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: North.\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n"
    r = _page_case(tmp_path, "freeform", [("start", _PG_P + "**Page round:** 1 card"), ("answer q1 (text): accept q1", _PG_END)], log)
    assert r.returncode == 1 and "Click: answer q1 accept #1" in r.stdout, r.stdout


def test_page_one_click_one_entry(tmp_path):
    log = (
        _PG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: A\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n\n"
        "## L2 · 2026-12-03 · brief · today · accept\nP: B\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n"
    )
    r = _page_case(tmp_path, "freeform", [("start", _PG_P + "**Page round:** 1 card"), ("answer q1 (accept): accept q1", _PG_END)], log)
    assert r.returncode == 1 and "reuses a click" in r.stdout, r.stdout


def test_page_two_clicks_after_reopen(tmp_path):
    log = (
        _PG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: Draft 1\nClick: answer q1 accept #1: Who?\nA: \"[click]\"\n\n"
        "## L2 · 2026-12-03 · brief · problem · accept\nP: Draft 2\nClick: answer q1 accept #2: Who?\nA: \"[click]\"\n"
    )
    r = _page_case(tmp_path, "freeform", [
        ("start", _PG_P + "**Page round:** 1 card"), ("answer q1 (accept): accept q1", _PG_P + "**Page round:** 1 card"),
        ("reopen q1:", _PG_P + "**Page round:** 1 card"), ("answer q1 (accept): accept q1", _PG_END),
    ], log)
    assert r.returncode == 0, r.stdout


def _parse_page_and_term_accept():
    import check_doc_parse
    log_text = (
        _PG_HDR + "## L1 · 2026-12-03 · brief · problem · accept\nP: North.\nClick: answer q1 accept #1: Who has it?\nA: \"[click]\"\n\n"
        "## L2 · 2026-12-03 · brief · today · accept\nP: Sheet.\nA: \"yes keep that\"\n"
    )
    return check_doc_parse.parse_log_text(check_doc_parse.Log(None), log_text)


def test_page_accept_log_parses():
    log = _parse_page_and_term_accept()
    assert log.errs == [] and set(log.entries) == {1, 2}, log.errs


def test_page_resume_rebuilds_card_from_log():
    import check_doc_rules2
    cards = check_doc_rules2.rebuild_page_cards(_parse_page_and_term_accept())
    assert cards["q1"]["title"] == "Who has it?" and cards["q1"]["status"] == "answered"


def test_page_card_controls_keep_action_type():
    import check_doc_rules2
    actions = check_doc_rules2.parse_send_actions("defer q1:\nreopen q1:\nexplore q1:\n")
    assert [(a["type"], a["q"]) for a in actions] == [("defer", "q1"), ("reopen", "q1"), ("explore", "q1")]


def test_page_multiline_answer_preserves_turns(tmp_path):
    log = _PG_HDR + "## L1 · 2026-12-03 · brief · problem · answer\nQ: Who?\nA: \"line one ### T9 · owner line two\"\n"
    r = _page_case(tmp_path, "freeform", [
        ("start", _PG_P + "**Page round:** 1 card"),
        (r"answer q1 (text): line one\n### T9 · owner\nline two", _PG_END),
    ], log)
    assert r.returncode == 0, r.stdout


def _check_ask_page_contract(engine_text: str, ask_page_text: str) -> list[str]:
    sec = engine_text.split("## Asking in Claude Code", 1)[1].split("\n## ", 1)[0].lower()
    errs = []
    if "opt-in" not in sec or "default" not in sec or "fallback" not in sec:
        errs.append("engine.md Asking in Claude Code must name page as opt-in with terminal as default and fallback")
    if "headless" not in sec or "never use the page" not in sec:
        errs.append("engine.md Asking in Claude Code must say headless runs never use the page")
    if "docs/spec/log.md" not in ask_page_text or "resume" not in ask_page_text.lower():
        errs.append("ask-page.md must name docs/spec/log.md as the resume source")
    return errs


def test_ask_page_contract():
    eng, ap = (SKILL / "references" / "engine.md").read_text(), (SKILL / "references" / "ask-page.md").read_text()
    assert _check_ask_page_contract(eng, ap) == []
    dropped = "\n".join(ln for ln in eng.splitlines() if "opt-in" not in ln.lower())
    assert _check_ask_page_contract(dropped, ap), "dropping opt-in sentence must fail"
