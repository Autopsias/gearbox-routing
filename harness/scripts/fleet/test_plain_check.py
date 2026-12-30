"""plain_check.py: a planted word outside a fold fails, the same word inside a
fold passes, an empty file is an error, not a pass."""
import plain_check as pc


def test_planted_word_outside_a_fold_fails(tmp_path):
    f = tmp_path / "page.html"
    f.write_text("<body><p>status: BLOCKED</p></body>", encoding="utf-8")
    hits, error = pc.find_hits(str(f))
    assert error is None
    assert [h[0] for h in hits] == ["BLOCKED"]


def test_the_same_word_inside_a_fold_passes(tmp_path):
    f = tmp_path / "page.html"
    f.write_text(
        "<body><details><summary>more</summary><p>status: BLOCKED</p>"
        "</details></body>", encoding="utf-8")
    hits, error = pc.find_hits(str(f))
    assert error is None and hits == []


def test_the_summary_line_itself_is_also_hidden(tmp_path):
    """The <summary> is inside <details> too — closed on load like the rest."""
    f = tmp_path / "page.html"
    f.write_text("<details><summary>TODO later</summary>body</details>",
                 encoding="utf-8")
    hits, error = pc.find_hits(str(f))
    assert error is None and hits == []


def test_an_empty_file_is_an_error_not_a_pass(tmp_path):
    f = tmp_path / "page.html"
    f.write_text("", encoding="utf-8")
    hits, error = pc.find_hits(str(f))
    assert hits is None
    assert error


def test_every_banned_word_is_individually_caught(tmp_path):
    for word in pc.BANNED:
        f = tmp_path / "page.html"
        f.write_text("<p>%s</p>" % word, encoding="utf-8")
        hits, error = pc.find_hits(str(f))
        assert error is None, word
        assert [h[0] for h in hits] == [word], word


def test_script_and_style_content_is_stripped(tmp_path):
    f = tmp_path / "page.html"
    f.write_text(
        "<style>.x::before{content:'TODO'}</style>"
        "<script>var s = 'run.py';</script><p>clean</p>", encoding="utf-8")
    hits, error = pc.find_hits(str(f))
    assert error is None and hits == []


def test_a_fold_nested_inside_another_fold_stays_hidden(tmp_path):
    """A page can nest one <details> inside an outer
    'Details and evidence' fold — the inner closing tag must not reopen it."""
    f = tmp_path / "page.html"
    f.write_text(
        "<details><summary>outer</summary>"
        "<details><summary>inner</summary><p>run.py</p></details>"
        "<p>still inside outer: TODO</p>"
        "</details><p>outside: clean</p>", encoding="utf-8")
    hits, error = pc.find_hits(str(f))
    assert error is None and hits == []


def test_a_word_in_an_attribute_is_not_default_visible_text(tmp_path):
    """A copy-to-clipboard command legitimately carries `run.py land ...` in a
    data-copy attribute — that never renders as text a reader sees."""
    f = tmp_path / "page.html"
    f.write_text('<button data-copy="run.py status .">Copy</button>',
                 encoding="utf-8")
    hits, error = pc.find_hits(str(f))
    assert error is None and hits == []


def test_main_exits_1_on_a_hit_and_0_when_clean(tmp_path):
    bad = tmp_path / "bad.html"
    bad.write_text("<p>TODO</p>", encoding="utf-8")
    good = tmp_path / "good.html"
    good.write_text("<p>all clear</p>", encoding="utf-8")
    assert pc.main([str(bad)]) == 1
    assert pc.main([str(good)]) == 0


def test_main_reports_an_unreadable_file_as_a_failure(tmp_path):
    missing = tmp_path / "does-not-exist.html"
    assert pc.main([str(missing)]) == 1
