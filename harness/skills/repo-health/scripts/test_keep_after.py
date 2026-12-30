"""keep_after.py: every merge gets one result, a cut run is settled by the next one, and a revert is the exact inverse.

The real merge script and the real follow-up list run here; GitHub is the Hub of test_keep_judge.py."""
import json

import pytest

import keep
import keep_after
import keep_helper
import keep_log
import keep_merge
import keep_proof
import keep_record
import keep_repos
import keep_revert
from test_keep_judge import AUDIT, CI, NEVER, OK, SEC, STOPPED, TEST_A, Hub, stamp
from test_keep_proof import git

BAD = {"double.py": "def double(x):\n    return x\n\n\ndef half(x):\n    return x / 2\n", "new.py": "x = 1\n"}


class World(Hub):
    def __init__(self, folder, monkeypatch):
        super().__init__(folder, monkeypatch)
        self.ledger, self.helper_log = folder / "ledger.json", folder / "helper.jsonl"
        monkeypatch.setenv("FOLLOWUP_LEDGER", str(self.ledger))
        monkeypatch.setenv("MERGE_WHEN_GREEN_LOG", str(self.helper_log))
        self.token = keep_log.start()["token"]
        for path in (CI, SEC):
            self.start(path, self.first, [OK], after=-3600)

    def job_merge(self, on_main=None, files=None, result=True):
        """A merge of the job, with the rows that keep_merge.py writes."""
        number = self.open(f"keep/fix-{len(self.pulls)}", files or BAD)
        if on_main is not None:
            self.on_main[number] = on_main
        head, base = self.pulls[number]["head"]["sha"], self.tip()
        keep_log.append("merge_intent", repo="thing", pr=number, head=head, base=base, failed={})
        made = self.merge(number)
        if result:
            keep_log.append("merge_result", repo="thing", pr=number, head=head, result="merged", merge=made)
        return number

    def settle(self):
        return keep_after.settle(self.token)

    def rows(self, *kinds):
        return [r for r in keep_log.read() if r["kind"] in kinds]

    def said(self, number=1):
        return [r["result"] for r in self.rows("main_result") if r["pr"] == number]

    def text(self, name="double.py"):
        return git(self.bare, "show", f"main:{name}")

    def booked(self):
        return json.loads(self.ledger.read_text()) if self.ledger.exists() else []


@pytest.fixture(autouse=True)
def record(tmp_path, monkeypatch):
    monkeypatch.setattr(keep_log, "DIR", tmp_path / "keep")


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


OURS = {CI: [TEST_A], SEC: [OK]}


# --- settle: each result, and what it blocks ---

@pytest.mark.parametrize("on_main,result,blocks", [
    ({CI: [OK], SEC: [OK]}, "green", False), ({CI: [STOPPED, STOPPED], SEC: [OK]}, "unknown", True),
    ({SEC: [OK]}, "unknown", True), ({CI: [NEVER], SEC: [OK]}, "unknown", True)])
def test_a_merge_gets_one_result(world, on_main, result, blocks):
    world.job_merge(on_main)
    assert world.settle() == blocks and world.said() == [result]
    assert bool(keep_helper.stops(("thing", 9))) is blocks and not keep_helper.stops(("other", 9))
    assert [i["key"] for i in world.booked()] == ["keep-settle"] * blocks
    before = len(keep_log.read())
    assert world.settle() == blocks and len(keep_log.read()) == before, "a second settle must write nothing"
    assert len(world.booked()) == blocks


def test_a_red_main_from_outside_takes_nothing_back(world):
    world.runs[0]["ends"] = [OK, TEST_A]
    world.job_merge(OURS)
    assert world.settle() == 0 and world.said() == ["red_other"]
    assert not world.rows("stop", "revert") and "return x\n" in world.text()


def test_notes_alone_need_no_run(world):
    world.job_merge({}, {"notes/a.md": "b\n"})
    assert world.settle() == 0 and world.said() == ["no_run_expected"]


def test_a_merge_that_broke_main_is_taken_back(world):
    before = git(world.bare, "rev-parse", "main^{tree}")
    world.job_merge(OURS)
    assert world.settle() == 0
    assert world.said() == ["red_ours"] and world.said(2) == ["green"]
    assert git(world.bare, "rev-parse", "main^{tree}") == before and len(world.pulls) == 2
    assert [r["kind"] for r in keep_log.read() if r["kind"] not in ("opened", "run_start")] == [
        "merge_intent", "merge_result", "main_result", "stop", "revert", "revert", "merge_intent", "merge_result", "revert",
        "main_result", "stop_end"]
    assert world.rows("stop")[0]["workflows"] == [CI] and world.rows("stop_end")[0]["commit"] == world.tip()
    assert not keep_helper.stops(("thing", 9)) and not world.booked()


def test_the_stop_holds_every_repo_until_the_revert_is_green(world, monkeypatch):
    world.job_merge(OURS)
    monkeypatch.setattr(keep_merge, "merge", lambda *a, **k: "refused")
    assert world.settle() == 1
    assert keep_helper.stops(("other", 9)) and not keep_helper.stops(("thing", 2), revert_of=("thing", 1))
    asked, item = world.booked()
    assert item["who"] == "agent" and "thing 1" in item["check"] and "stop-end" in item["check"]
    assert asked["status"] == "needs-you" and "3 tries failed" in asked["needs_you"] and "'refused'" in asked["needs_you"]


def test_a_revert_that_is_red_is_never_taken_back(world):
    world.job_merge(OURS)
    world.on_main[2] = OURS
    assert world.settle() == 1 and world.settle() == 1
    assert len(world.pulls) == 2 and world.said(2) == ["red_other"] and not world.rows("stop_end")
    assert keep_helper.stops(("other", 9))
    question = [i for i in world.booked() if i["status"] == "needs-you"]
    assert len(question) == 1 and "still red after 2" in question[0]["needs_you"]


def test_a_revert_with_a_failure_of_its_own_is_never_taken_back(world):
    world.job_merge(OURS)
    world.on_main[2] = {CI: [OK], SEC: [AUDIT]}
    assert world.settle() == 1 and world.said(2) == ["red_ours"]
    assert len(world.pulls) == 2 and [r["pr"] for r in world.rows("stop")] == [1]


# --- a cut after each row, and before each write to GitHub ---

def cut_points(world, monkeypatch, at, before_row):
    count, real = [0], keep_log._write

    def write(kind, fields):
        count[0] += 1
        if before_row and count[0] == at:
            raise KeyboardInterrupt
        real(kind, fields)
        if count[0] == at:
            raise KeyboardInterrupt

    monkeypatch.setattr(keep_log, "_write", write)


@pytest.mark.parametrize("before_row", [False, True], ids=["after", "before"])
@pytest.mark.parametrize("at", range(1, 12))
def test_the_next_run_settles_a_run_that_was_cut(world, monkeypatch, at, before_row):
    tree = git(world.bare, "rev-parse", "main^{tree}")
    world.job_merge(OURS, result=False)
    with monkeypatch.context() as cut:
        cut_points(world, cut, at, before_row)
        with pytest.raises(KeyboardInterrupt):
            world.settle()
    assert world.settle() == 0
    assert git(world.bare, "rev-parse", "main^{tree}") == tree and len(world.pulls) == 2
    assert world.said() == ["red_ours"] and world.said(2) == ["green"]
    assert len(world.rows("stop")) == len(world.rows("stop_end")) == 1
    assert world.posts == ["actions/runs/4/rerun-failed-jobs", "actions/runs/1/rerun"]


@pytest.mark.parametrize("before_row", [False, True], ids=["after", "before"])
@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.parametrize("on_main,files,result", [
    ({CI: [OK], SEC: [OK]}, None, "green"), ({CI: [OK], SEC: [AUDIT]}, None, "red_other"),
    ({CI: [STOPPED], SEC: [OK]}, None, "unknown"), ({}, {"notes/a.md": "b\n"}, "no_run_expected")],
    ids=["green", "red_other", "unknown", "no_run_expected"])
def test_a_cut_changes_no_other_result(world, monkeypatch, on_main, files, result, at, before_row):
    world.runs[1]["ends"] = [AUDIT]
    world.job_merge(on_main, files, result=False)
    with monkeypatch.context() as cut:
        cut_points(world, cut, at, before_row)
        with pytest.raises(KeyboardInterrupt):
            world.settle()
    assert world.settle() == (result == "unknown") and world.said() == [result]
    assert [r["result"] for r in world.rows("merge_result")] == ["merged"] and not world.rows("stop", "revert")


@pytest.mark.parametrize("change,result", [({}, "not merged"), ({"state": "closed"}, "not merged"),
                                           ({"merged": None}, None)])
def test_only_github_says_what_became_of_an_open_merge(world, change, result):
    number = world.open("keep/fix", BAD)
    head = world.pulls[number]["head"]["sha"]
    keep_log.append("merge_intent", repo="thing", pr=number, head=head, base=world.first, failed={})
    world.pulls[number].update(change)
    assert world.settle() == (result is None)
    assert [r["result"] for r in world.rows("merge_result")] == ([result] if result else [])
    assert (world.later >= keep_after.LATE) is (change == {})


@pytest.mark.parametrize("later,judged", [({"other.md": "b\n"}, True), ({"notes/b.md": "b\n"}, False)])
def test_an_unknown_that_gets_its_answer_later_ends(world, later, judged):
    """The tip has no run: one that must come is waited for, one that no push of notes starts is not."""
    world.job_merge({CI: [NEVER], SEC: [OK]})
    assert world.settle() == 1
    world.runs[-2]["ends"] = [OK]
    world.on_main[2] = {}
    world.merge(world.open("later", later))
    assert world.settle() == 0 and world.said() == ["unknown", "green"][:1 + judged]
    assert [r["runs"] for r in world.rows("stop_end")] == [{CI: world.pulls[1]["merge_commit_sha"]}] * (not judged)


@pytest.mark.parametrize("ends,settled", [({CI: [OK]}, True), ({CI: [AUDIT]}, False), ({SEC: [OK]}, False)])
def test_a_stop_ends_when_someone_else_repairs_main(world, monkeypatch, ends, settled):
    world.job_merge(OURS)
    monkeypatch.setattr(keep_merge, "merge", lambda *a, **k: "refused")
    world.settle()
    world.on_main[9] = ends
    fixed = world.merge(world.open("fix-by-hand", {"other.py": "x = 2\n"}, number=9))
    world.sleep(3600)
    assert world.settle() == (not settled)
    assert [r["commit"] for r in world.rows("stop_end")] == [fixed] * settled


def test_the_stop_file_holds_a_revert_but_not_the_rest(world):
    world.job_merge(OURS)
    (keep_log.DIR / "STOP").touch()
    assert world.settle() == 1 and world.said() == ["red_ours"]
    assert len(world.pulls) == 1 and (keep_log.DIR / "STOP").exists()
    (keep_log.DIR / "STOP").unlink()
    assert world.settle() == 0 and world.pulls[2]["merged"] and len(world.pulls) == 2


@pytest.mark.parametrize("args,ends", [(["--reason", "I repaired it"], True), (["thing", "1", "--reason", "ok"], True),
                                       (["thing", "7", "--reason", "ok"], False), (["--reason", " "], False)])
def test_the_owner_ends_a_stop_with_a_reason(world, args, ends):
    keep_log.append("stop", repo="thing", pr=1, workflows=[], why="x")
    assert keep.main(["stop-end", *args]) == (not ends)
    assert [r["commit"] for r in world.rows("stop_end")] == [None] * ends
    assert bool(keep_helper.stops(("other", 1))) is not ends


# --- a merge that went around the script ---

def around(world, branch="keep/fix", **pull):
    number = world.open(branch, BAD)
    world.pulls[number].update(pull)
    world.merge(number)
    return number


BOT = {"user": {"login": "dependabot[bot]", "type": "Bot"}}
ROW = '{"repo": "' + keep_repos.account() + '/THING", "pr": %d, "decision": "%s"}\n'


@pytest.mark.parametrize("branch,pull,log,stops", [
    ("keep/fix", {}, "", True), ("my-own", {}, "", False),
    ("dependabot/x", BOT, None, False), ("dependabot/x", BOT, ROW % (1, "MERGE"), True),
    ("dependabot/x", BOT, ROW % (1, "NO MERGE") + ROW % (11, "MERGE"), False), ("dependabot/x", BOT, "not json\n", True)])
def test_a_merge_around_the_script_stops_the_job(world, capsys, branch, pull, log, stops):
    if log is not None:
        world.helper_log.write_text(log)
    around(world, branch, **pull)
    assert world.settle() == stops and world.settle() == stops
    assert [(r["pr"], r["workflows"]) for r in world.rows("stop")] == [(1, [])] * stops
    assert ("by hand, for the report: thing 1" in capsys.readouterr().out) is (bool(pull) and not stops)
    if stops:
        assert "thing 1 was merged around the script" in world.rows("stop")[0]["why"]
        keep_after.stop_end("the owner looked", "thing", 1)
        assert world.settle() == 0 and len(world.rows("stop")) == 1


def test_a_merge_outside_a_run_or_with_an_intent_is_no_way_around(world):
    number = around(world)
    world.pulls[number]["merged_at"] = stamp(world.now() - 3600)
    world.job_merge(files={"other.py": "y = 1\n"})
    assert world.settle() == 0 and world.said(2) == ["green"] and not world.rows("stop")


def test_another_head_than_the_intent_is_a_way_around(world):
    number = world.job_merge()
    world.pulls[number]["head"]["sha"] = "e" * 40
    assert world.settle() == 1 and "around the script" in world.rows("stop")[0]["why"]


def test_a_list_that_cannot_be_read_stops_until_it_can(world):
    for times in (1, 2):                    # an ended stop does not hide the next fault
        world.broken = lambda path: "/pulls?state=closed" in path
        assert world.settle() == 1 and world.settle() == 1
        assert keep_helper.stops(("other", 1)) and len(world.rows("stop")) == times
        world.broken = lambda path: False
        assert world.settle() == 0 and not keep_helper.stops(("other", 1))
        assert world.settle() == 0 and len(world.rows("stop_end")) == times


# --- revert, on git repos on disk ---

def broken(world, files=None):
    """A merge that broke main, as the record knows it."""
    number = world.job_merge(files=files)
    made = world.pulls[number]["merge_commit_sha"]
    keep_log.append("main_result", repo="thing", pr=number, result="red_ours", commit=made, workflows={CI: "red_ours"})
    keep_log.append("stop", repo="thing", pr=number, workflows=[CI], why="x")
    world.runs = [r for r in world.runs if r["head_sha"] != made]
    return number, made


@pytest.mark.parametrize("files", [BAD, {"double.py": None}, {"image.bin": b"\0\1\2"}, {"double.py": "x = 1\n"}])
def test_a_revert_is_the_inverse_and_leaves_later_work(world, files):
    number, made = broken(world, files)
    world.merge(world.open("later", {"other.py": "y = 1\n"}))
    assert keep.main(["revert", "thing", str(number), "--token", world.token]) == 0
    assert git(world.bare, "diff", "--binary", f"{made}^1", "main", "--", ".", ":!other.py") == ""
    assert world.text("other.py") == "y = 1"
    assert keep_revert.patch(world.bare, "main^1", "main") == keep_revert.patch(world.bare, made, f"{made}^1")
    assert [r["result"] for r in world.rows("revert")] == ["try", "opened", "merged"]


def test_a_conflict_makes_no_commit_and_is_a_question_at_once(world):
    number, _ = broken(world)
    world.merge(world.open("later", {"double.py": "def double(x):\n    return x + x + 0\n"}))
    tip, refs = world.tip(), git(world.bare, "for-each-ref")
    assert keep_revert.revert(world.token, "thing", number) == "question"
    assert keep_revert.revert(world.token, "thing", number) == "question"
    assert world.tip() == tip and git(world.bare, "for-each-ref") == refs and len(world.pulls) == 2
    (item,) = world.booked()
    assert item["status"] == "needs-you" and "conflicts" in item["needs_you"]


@pytest.mark.parametrize("more", [{"new.py": "x = 3\n"}, {"extra.py": "x = 1\n"}])
def test_a_branch_that_is_not_the_exact_inverse_is_not_merged(world, more):
    number, made = broken(world)
    world.open(f"keep/revert-{number}", {"double.py": git(world.bare, "show", f"{made}^1:double.py") + "\n",
                                         "new.py": None, **more})
    assert keep_revert.revert(world.token, "thing", number) == "question" and not world.pulls[2]["merged"]


def test_an_open_revert_is_used_again_after_main_moved(world, monkeypatch):
    number, _ = broken(world)
    with monkeypatch.context() as no:
        no.setattr(keep_merge, "merge", lambda *a, **k: (keep_log.DIR / "STOP").touch() or "refused")
        assert keep_revert.revert(world.token, "thing", number) == "wait"
    (keep_log.DIR / "STOP").unlink()
    world.merge(world.open("later", {"other.py": "y = 1\n"}))
    real = keep_proof._run

    def run(argv, timeout=600):     # GitHub starts new checks and shows the new head after a push
        said = real([str(world.bare) if "push" in argv and a.startswith("git@") else a for a in argv], timeout)
        if "push" in argv and "keep/revert-1" in argv[-1]:
            world.pulls[2]["head"]["sha"] = head = argv[-1].split(":")[0]
            world.start(CI, head, [OK], "pull_request", "keep/revert-1")["minutes"] = 0
        return said

    monkeypatch.setattr(keep_proof, "_run", run)
    assert keep_revert.revert(world.token, "thing", number) == "merged"
    assert len(world.pulls) == 3 and world.pulls[2]["merged"] and world.text("other.py") == "y = 1"


def test_only_a_recorded_merge_with_an_active_stop_is_taken_back(world):
    number = world.job_merge()
    assert keep.main(["revert", "thing", str(number), "--token", world.token]) == 1
    keep_log.append("main_result", repo="thing", pr=number, result="red_ours", commit="a", workflows={CI: "red_ours"})
    assert keep.main(["revert", "thing", str(number), "--token", world.token]) == 1
    assert len(world.pulls) == 1 and world.text("new.py") == "x = 1"


def test_a_head_that_moved_after_its_proof_is_not_merged(world):
    number, _ = broken(world)
    other = world.open("keep/x", {"a.py": "x = 1\n"})
    with pytest.raises(keep_proof.Refused, match="after its proof"):
        keep_merge.merge(world.token, f"https://github.com/{keep_repos.account()}/thing/pull/{other}",
                         conditions=keep_merge.REVERT, revert_of=("thing", number), head="a" * 40)
    assert not world.pulls[other]["merged"]


def test_a_stop_that_the_owner_ends_during_the_checks_ends_the_revert(world, monkeypatch):
    number, _ = broken(world)
    real = keep_merge.wait_for_checks
    monkeypatch.setattr(keep_merge, "wait_for_checks",
                        lambda *a: (real(*a), keep_after.stop_end("I repair it", "thing", number)))
    assert keep_revert.revert(world.token, "thing", number) == "ended" and not world.pulls[2]["merged"]


def test_an_unknown_that_the_owner_ends_during_the_reading_stays_ended(world, monkeypatch):
    world.job_merge({CI: [NEVER], SEC: [OK]})
    assert world.settle() == 1
    world.on_main[2] = {}
    world.merge(world.open("later", {"notes/b.md": "b\n"}))
    real = keep_after.keep_judge.judge
    monkeypatch.setattr(keep_after.keep_judge, "judge",
                        lambda *a: (real(*a), keep_after.stop_end("it is fine", "thing", 1))[0])
    assert world.settle() == 0
    assert world.said() == ["unknown"] and not keep_helper.stops(("thing", 9))


def test_a_revert_may_use_the_reserve_of_the_run(world, monkeypatch):
    number, _ = broken(world)
    seen, real = [], keep_merge.wait_for_checks
    monkeypatch.setattr(keep_merge, "wait_for_checks", lambda case, end: seen.append(end) or real(case, end))
    monkeypatch.setattr(keep_merge, "WAIT_CHECKS", 10**6)
    assert keep_revert.revert(world.token, "thing", number) == "merged"
    assert seen == [keep_after.datetime.fromisoformat(keep_log.check(world.token)["end"]).timestamp()]


# --- each way back ends, and each end but "merged", "ended" and "wait" is a question ---

def asked(world):
    return [i["needs_you"] for i in world.booked() if i["status"] == "needs-you"]


@pytest.mark.parametrize("fault", ["refused", "not merged", "wait", keep_proof.Refused("HTTP 502"), "git"])
def test_a_revert_that_does_not_come_through_ends_as_one_question(world, monkeypatch, fault):
    number, _ = broken(world)
    tried = []

    def merge(token, url, **kw):
        tried.append(url)
        if isinstance(fault, Exception):
            raise fault
        return fault

    monkeypatch.setattr(keep_merge, "merge", merge)
    if fault == "git":
        monkeypatch.setattr(keep_proof, "fetch", lambda *a: tried.append(a) or keep_proof._run(["git", "no-such"]))
    assert world.settle() == 1 and world.settle() == 1
    assert len(tried) == keep_revert.TRIES and len(asked(world)) == 1 and "3 tries failed" in asked(world)[0]
    assert f"stop-end thing {number} --reason" in asked(world)[0] and keep_helper.stops(("other", 1))


def test_a_merge_that_the_helper_calls_open_and_github_not_merged_has_an_end(world, monkeypatch):
    broken(world)

    def merge(token, url, **kw):        # the rows of keep_merge.py when nobody saw the merge
        for kind, result in (("merge_intent", None), ("merge_result", "open")):
            keep_log.append(kind, repo="thing", pr=2, head="a", base="b", result=result)
        return "open"

    monkeypatch.setattr(keep_merge, "merge", merge)
    assert world.settle() == 1
    assert len([r for r in world.rows("merge_result") if r["result"] == "not merged"]) == keep_revert.TRIES
    assert len(asked(world)) == 1 and world.rows("revert")[-1]["result"] == "question"


@pytest.mark.parametrize("change,result", [({"state": "closed"}, "question"),
                                           ({"state": "closed", "merged_at": stamp(0)}, "merged")])
def test_github_says_what_became_of_the_revert_that_is_there(world, change, result):
    number, _ = broken(world)
    world.pulls[world.open(f"keep/revert-{number}", {"a.py": "x = 1\n"})].update(change)
    assert keep_revert.revert(world.token, "thing", number) == result and len(world.pulls) == 2
    assert [("was closed" in text) for text in asked(world)] == [True] * (result == "question")


# --- one place says what blocks and how it ends ---

def test_the_stop_of_all_repos_holds_until_the_revert_is_green(world):
    """The revert repairs ci.yml, whose red run wrote the stop, but breaks security.yml."""
    world.job_merge(OURS)
    world.on_main[2] = {CI: [OK], SEC: [AUDIT]}
    assert world.settle() == 1 and world.settle() == 1
    assert keep_helper.stops(("other", 9)) and not world.rows("stop_end")
    assert keep_record.blocks(keep_record.latest(keep_log.read()))["thing", 1].causes == [CI, SEC]
    assert len(asked(world)) == 1 and "still red after 2" in asked(world)[0]
    world.on_main[3] = {CI: [OK], SEC: [OK]}
    world.merge(world.open("by-hand", {"b.py": "b = 1\n"}))
    world.sleep(3600)
    assert world.settle() == 0 and not keep_helper.stops(("other", 9)) and not keep_helper.stops(("thing", 9))


def test_the_stop_holds_while_the_revert_has_no_result(world):
    number, _ = broken(world)
    keep_log.append("revert", repo="thing", pr=number, by=2, result="opened")
    keep_log.append("merge_intent", repo="thing", pr=2, head="a", base="b", failed={})
    assert keep_record.blocks(keep_record.latest(keep_log.read()))["thing", number].causes is None
    world.merge(world.open("by-hand", {"b.py": "b = 1\n"}))
    world.sleep(3600)
    assert not keep_revert.end_when_green(("thing", number)) and keep_helper.stops(("other", 9))


@pytest.mark.parametrize("known", ["opened", "tried", ""], ids=["its row is there", "tried before", "cut before its row"])
def test_a_revert_that_someone_merged_between_two_runs_gets_its_own_result(world, known):
    """It repairs ci.yml, whose red run wrote the stop, but breaks security.yml."""
    number, made = broken(world)
    for path, end in ((CI, TEST_A), (SEC, OK)):
        world.start(path, made, [end])
    back = world.open(f"keep/revert-{number}", {"a.py": "x = 1\n"})
    if known:
        keep_log.append("revert", repo="thing", pr=number, by=back, result="opened")
    if known == "tried":
        keep_log.append("merge_intent", repo="thing", pr=back, head="a", base="b", failed={})
        keep_log.append("merge_result", repo="thing", pr=back, head="a", result="not merged", merge=None)
    world.on_main[back] = {CI: [OK], SEC: [AUDIT]}
    world.merge(back)
    world.pulls[back]["merged_at"] = stamp(world.now() - 60)        # before this run began
    world.sleep(3600)
    assert world.settle() == 1 and world.said(back) == ["red_ours"] and not world.rows("stop_end")
    assert keep_helper.stops(("other", 9)) and "still red after" in asked(world)[0]


def test_a_stop_that_the_owner_ends_is_never_written_again(world, monkeypatch):
    """stop-end comes between the moment when settle reads the record and the moment when it writes the stop."""
    number, _ = broken(world)
    file = keep_log.DIR / "log.ndjson"
    file.write_text("".join(line + "\n" for line in file.read_text().split("\n") if line and '"stop"' not in line))
    real = keep_after.tell

    def tell(kind, *args, **fields):
        if kind == "stop":
            monkeypatch.setattr(keep_after, "tell", real)
            keep_after.stop_end("I repair it", "thing", number)
        return real(kind, *args, **fields)

    monkeypatch.setattr(keep_after, "tell", tell)
    assert world.settle() == 0 and not world.rows("stop", "revert") and len(world.rows("stop_end")) == 1


def test_a_merge_without_its_commit_is_still_open(world):
    number = world.job_merge({CI: [OK], SEC: [OK]}, result=False)
    keep_log.append("merge_result", repo="thing", pr=number, head="a", result="merged", merge=None)
    made, polls = world.pulls[number]["merge_commit_sha"], []
    world.pulls[number]["merge_commit_sha"] = None
    real = world.answer
    world.answer = lambda path, *a: (path == f"pulls/{number}" and (polls.append(path) or len(polls) == 3)
                                     and world.pulls[number].update(merge_commit_sha=made)) or real(path, *a)
    assert world.settle() == 0 and world.said() == ["green"]
    assert [r["merge"] for r in world.rows("merge_result")] == [None, made]


@pytest.mark.parametrize("fault", ["commit", "clone", "list"])
def test_a_merge_that_cannot_be_judged_is_unknown_and_the_owner_can_end_it(world, monkeypatch, fault):
    number = world.job_merge()
    if fault == "commit":
        world.pulls[number]["merge_commit_sha"] = "e" * 40
    elif fault == "clone":
        world.entry["path"] = "/no/such/folder"
        monkeypatch.setattr(keep_after, "look_around", lambda: None)
    else:
        def gone(repo):
            raise keep_proof.Refused("not in the list")
        monkeypatch.setattr(keep_proof, "find_entry", gone)
    assert world.settle() == 1 and world.settle() == 1 and world.said() == ["unknown"]
    assert keep_helper.stops(("thing", 9)) and not keep_helper.stops(("other", 9))
    assert keep.main(["stop-end", "thing", str(number), "--reason", "I looked"]) == 0
    assert not keep_helper.stops(("thing", 9)) and world.settle() == 0


@pytest.mark.parametrize("listed", [True, False])
def test_an_open_merge_ends_by_hand_only_when_its_repo_left_the_list(world, listed):
    keep_log.append("merge_intent", repo="thing" if listed else "gone", pr=7, head="a", base="b", failed={})
    name = "thing" if listed else "gone"
    assert keep.main(["stop-end", name, "7", "--reason", "I looked"]) == listed
    assert bool(keep_helper.stops((name, 9))) is listed


def test_a_merge_around_the_script_asks_the_owner_at_once_with_the_command(world):
    around(world)
    assert world.settle() == 1 and world.settle() == 1
    assert len(asked(world)) == 1 and "keep.py stop-end thing 1 --reason" in asked(world)[0]


def test_a_question_that_was_cut_is_asked_by_the_next_run(world, monkeypatch):
    around(world)
    real = keep_after.keep_owner.followup

    def followup(*args):
        if args[0] == "close":
            raise KeyboardInterrupt
        return real(*args)

    with monkeypatch.context() as cut:
        cut.setattr(keep_after.keep_owner, "followup", followup)
        with pytest.raises(KeyboardInterrupt):
            world.settle()
    assert world.settle() == 1 and len(asked(world)) == 1
    assert len([i for i in world.booked() if i["key"].startswith("keep-question")]) == 1


def test_the_stop_file_alone_blocks_and_books_nothing(world, capsys):
    (keep_log.DIR / "STOP").touch()
    assert world.settle() == 1 and not world.booked()
    said = capsys.readouterr().out
    assert "STOP file blocks every merge" in said and "nothing blocks" not in said


def test_one_bad_read_of_the_closed_pull_requests_stops_nothing(world):
    seen = []
    world.broken = lambda path: "/pulls?state=closed" in path and (seen.append(path) or len(seen) < 3)
    assert world.settle() == 0 and len(seen) == 3 and not world.rows("stop")


def test_only_repos_where_the_job_may_merge_are_looked_at(world):
    world.entry["mode"] = "pr-only"
    world.broken = lambda path: "/pulls?state=closed" in path
    assert world.settle() == 0 and not world.rows("stop")


def test_the_booked_check_gets_the_words_of_today(world):
    world.job_merge({CI: [NEVER], SEC: [OK]})
    assert world.settle() == 1
    world.merge(world.open("keep/other", {"other.py": "y = 1\n"}))
    assert world.settle() == 1
    (item,) = [i for i in world.booked() if i["key"] == "keep-settle"]
    assert "main is unknown" in item["check"] and "around the script" in item["check"]
