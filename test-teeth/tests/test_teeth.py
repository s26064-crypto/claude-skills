"""Tests for teeth.py. Run: python -m pytest test-teeth/tests"""
import _thread
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import teeth  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "teeth.py"
PY = f'"{sys.executable}"'


def kinds(line, ext):
    return {k: new for k, new in teeth.mutants_for_line(line, ext)}


# ---------------------------------------------------------------- mutators

def test_python_condition_gets_negated_and_boundary_moved():
    found = kinds("    if total > 100:", ".py")
    assert found["negate condition"] == "    if not (total > 100):"
    assert found["boundary >"] == "    if total >= 100:"
    assert found["100 -> 101"] == "    if total > 101:"


def test_operators_inside_strings_and_comments_are_left_alone():
    assert "boundary >" not in kinds('    msg = "a > b"', ".py")
    found = kinds("    x = y  # x > y here", ".py")
    assert "boundary >" not in found
    assert "boundary >" not in kinds("    let s = `a > ${b}`;  // a > b", ".js")


def test_js_condition_equality_and_return():
    found = kinds("  if (a === b) {", ".js")
    assert found["negate condition"] == "  if (!(a === b)) {"
    assert found["flip ==="] == "  if (a !== b) {"
    found = kinds("  return total * 2;", ".ts")
    assert found["* -> /"] == "  return total / 2;"
    assert found["return null"] == "  return null;"


def test_python_logic_and_return():
    found = kinds("    return a and not b", ".py")
    assert found["and->or"] == "    return a or not b"
    assert found["drop not"] == "    return a and b"
    assert found["return None"] == "    return None"


def test_escaped_quotes_keep_the_string_masked():
    assert "boundary >" not in kinds(r'    msg = "say \"a > b\" now"', ".py")
    assert "boundary >" in kinds(r'    ok = "\\" if a > b else ""', ".py")


def test_js_and_or_are_swapped_but_not_in_python():
    found = kinds("  if (ready && count > 0) {", ".js")
    assert found["&&->||"] == "  if (ready || count > 0) {"
    assert "&&->||" not in kinds("    x = a and b", ".py")
    assert "or->and" in kinds("    x = a or b", ".py")


def test_condition_split_over_lines_is_not_negated_and_does_not_crash():
    found = kinds("  if (total > limit &&", ".js")
    assert "negate condition" not in found
    assert found["boundary >"] == "  if (total >= limit &&"


def test_keyword_argument_switches_are_not_flipped():
    # flush=True, check=False ... change logging or error modes, not results;
    # flipping them floods the report with bugs nobody would write a test for
    assert kinds("    print(x, flush=True)", ".py") == {}
    found = kinds("    run(cmd, check=False, text=True)", ".py")
    assert not {"True->False", "False->True"} & set(found), found
    assert kinds("    return True", ".py")["True->False"] == "    return False"
    assert kinds("    done = False", ".py")["False->True"] == "    done = True"
    assert kinds("    if x == True:", ".py")["True->False"] == "    if x == False:"


def test_generics_arrows_and_imports_are_not_mutated():
    assert kinds("List<String> items = new ArrayList<>();", ".java") == {}
    assert "boundary >" not in kinds("const f = (x) => x;", ".js")
    assert kinds("import os", ".py") == {}
    assert kinds("from a import b", ".py") == {}
    assert kinds("  }", ".go") == {}


def test_docstrings_and_block_comments_are_skipped():
    py = 'def f(x):\n    """Return x > 1.\n    more\n    """\n    return x > 1\n'
    assert teeth.code_lines(py, ".py") == [1, 5]
    js = "/*\n a > b\n*/\nreturn a > b;\n"
    assert teeth.code_lines(js, ".js") == [4]


def test_raw_docstrings_are_skipped_too():
    py = 'def f(x):\n    r"""Match a > b.\n    """\n    return x > 1\n'
    assert teeth.code_lines(py, ".py") == [1, 4]


def test_a_run_plants_at_most_40_bugs_by_default(tmp_path):
    lines = "".join(f"x{i} = a > {i}\n" for i in range(60))
    (tmp_path / "many.py").write_text(lines)
    code, out = teeth_run(tmp_path, "list", "--files", "many.py")
    assert code == 0 and out.strip().splitlines()[-1] == "40 mutants", out


def test_apply_keeps_crlf_line_endings():
    text = "a = 1\r\nif x > 2:\r\n    pass\r\n"
    m = teeth.Mutant("f.py", 2, "boundary >", "if x > 2:", "if x >= 2:")
    assert teeth.apply(text, m) == "a = 1\r\nif x >= 2:\r\n    pass\r\n"


@pytest.mark.parametrize("path, is_test", [
    ("src/cart.py", False), ("tests/test_cart.py", True), ("cart_test.go", True),
    ("web/cart.test.ts", True), ("src/CartTest.java", True), ("conftest.py", True),
    ("README.md", None), ("src/contest.py", False),
])
def test_test_files_and_non_code_are_not_mutated(path, is_test):
    assert teeth.is_source(path, include_tests=False) is (is_test is False)
    if is_test:
        assert teeth.is_source(path, include_tests=True)


# ---------------------------------------------------------------- real runs

def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "t")
    (tmp_path / "calc.py").write_bytes(
        b"def is_adult(age):\r\n    return age >= 18\r\n\r\n\r\ndef double(x):\r\n    return x * 2\r\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "init")
    return tmp_path


def teeth_run(cwd, *args):
    r = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, capture_output=True,
                       text=True, encoding="utf-8")
    return r.returncode, r.stdout + r.stderr


def write_test(repo, body):
    (repo / "test_calc.py").write_text("from calc import is_adult, double\n\n" + body)


def test_weak_tests_let_bugs_survive_and_files_come_back(repo):
    original = (repo / "calc.py").read_bytes()
    write_test(repo, "def test_adult():\n    assert is_adult(30)\n\n"
                     "def test_double():\n    assert double(2) == 4\n")
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} -m pytest -q", "--files", "calc.py",
                          "--json", "r.json")
    assert code == 1, out
    assert "SURVIVED" in out and "calc.py:2" in out and "[boundary >=]" in out
    assert (repo / "calc.py").read_bytes() == original
    report = json.loads((repo / "r.json").read_text(encoding="utf-8"))
    assert {m["status"] for m in report["mutants"]} <= {"caught", "survived", "timeout"}
    assert not (repo / ".test-teeth").exists(), "the state folder must not be left behind"
    assert "stopped early" not in out


def test_strong_tests_catch_every_bug(repo):
    write_test(repo, "def test_adult():\n    assert is_adult(18) is True\n    assert is_adult(17) is False\n\n"
                     "def test_double():\n    assert double(3) == 6\n")
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} -m pytest -q", "--files", "calc.py")
    assert code == 0, out
    assert "survived 0" in out and "score 100%" in out


def test_only_changed_lines_are_mutated_by_default(repo):
    text = (repo / "calc.py").read_bytes().replace(b"x * 2", b"x * 3")
    (repo / "calc.py").write_bytes(text)
    (repo / "new_mod.py").write_text("def f(a):\n    return a > 1\n")
    (repo / "test_new.py").write_text("def test_x():\n    assert 1 == 1\n")
    code, out = teeth_run(repo, "list")
    assert code == 0
    lines = [l for l in out.splitlines() if ".py:" in l]
    assert any(l.startswith("calc.py:6 ") for l in lines), out
    assert any(l.startswith("new_mod.py:2 ") for l in lines), out
    assert all(l.startswith(("calc.py:6 ", "new_mod.py:")) for l in lines), out


def test_repo_without_commits_mutates_every_file(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "calc.py").write_text("def f(a):\n    return a > 1\n")
    (tmp_path / "test_calc.py").write_text("def test_x():\n    assert 1 == 1\n")
    code, out = teeth_run(tmp_path, "list")
    assert code == 0, out
    assert "calc.py:2 " in out and "test_calc.py" not in out


def test_unknown_base_is_a_clear_error(repo):
    code, out = teeth_run(repo, "list", "--base", "no-such-branch")
    assert code != 0 and "no-such-branch" in out and "Traceback" not in out


def test_failing_tests_stop_before_any_change(repo):
    write_test(repo, "def test_adult():\n    assert is_adult(1)\n")
    before = (repo / "calc.py").read_bytes()
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} -m pytest -q", "--files", "calc.py")
    assert code == 2 and "must pass" in out
    assert (repo / "calc.py").read_bytes() == before


def process_alive(pid):
    if sys.platform == "win32":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_hanging_mutant_counts_as_caught_and_is_killed(repo):
    # hangs only on the boundary mutant of line 2 (age >= 18 -> age > 18);
    # the test process runs under a shell, so the whole process tree must die
    original = (repo / "calc.py").read_bytes()
    hang = (f'{PY} -c "import os,time,pathlib;'
            f"t=pathlib.Path('calc.py').read_text();"
            f"h='age > 18' in t;"
            f"h and pathlib.Path('hung.pid').write_text(str(os.getpid()));"
            f"time.sleep(60) if h else None\"")
    start = time.perf_counter()
    code, out = teeth_run(repo, "run", "--cmd", hang, "--files", "calc.py", "--timeout", "3")
    assert "boundary >=" in out and "caught (timeout)" in out, out
    assert time.perf_counter() - start < 40, "the hanging test process was not killed"
    assert (repo / "calc.py").read_bytes() == original
    pid = int((repo / "hung.pid").read_text())
    deadline = time.time() + 10
    while process_alive(pid) and time.time() < deadline:
        time.sleep(0.5)
    assert not process_alive(pid), "the hung test process is still running"


def test_run_needs_a_test_command(repo):
    code, out = teeth_run(repo, "run", "--files", "calc.py")
    assert code == 2 and "--cmd" in out


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_javascript_project_with_node_test_runner(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "price.js").write_text(
        "function ticketPrice(age) {\n  if (age <= 6) {\n    return 0;\n  }\n  return 12;\n}\n"
        "module.exports = { ticketPrice };\n")
    (tmp_path / "price.test.js").write_text(
        'const test = require("node:test");\nconst assert = require("node:assert");\n'
        'const { ticketPrice } = require("./price");\n'
        'test("kid", () => assert.strictEqual(ticketPrice(3), 0));\n'
        'test("adult", () => assert.ok(ticketPrice(30) > 0));\n')
    code, out = teeth_run(tmp_path, "run", "--cmd", "node --test", "--files", "price.js")
    assert code == 1, out
    assert "price.js:2  [boundary <=]" in out and "price.js:5  [12 -> 13]" in out
    assert "return null" not in out.split("SURVIVED -")[1], "return null on line 2/5 must be caught"


def test_restore_undoes_a_killed_run(repo):
    original = (repo / "calc.py").read_bytes()
    teeth.Journal(repo).save("calc.py", original, b"broken")
    (repo / "calc.py").write_bytes(b"broken")
    code, out = teeth_run(repo, "restore")
    assert code == 0 and "restored calc.py" in out
    assert (repo / "calc.py").read_bytes() == original
    assert not (repo / ".test-teeth").exists()


def test_restore_never_overwrites_a_file_edited_after_the_kill(repo):
    original = (repo / "calc.py").read_bytes()
    teeth.Journal(repo).save("calc.py", original, b"broken")
    (repo / "calc.py").write_bytes(b"the user's own fix")
    code, out = teeth_run(repo, "restore")
    assert (repo / "calc.py").read_bytes() == b"the user's own fix"
    assert "changed since" in out
    backups = list((repo / ".test-teeth").glob("*.orig"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    # a later run must not touch it either, and must keep the backup
    write_test(repo, "def test_x():\n    assert True\n")
    teeth_run(repo, "run", "--cmd", f"{PY} -m pytest -q", "--files", "test_calc.py")
    assert (repo / "calc.py").read_bytes() == b"the user's own fix"
    assert backups[0].exists()


# ---------------------------------------------------------------- review fixes

def test_no_stale_bytecode_is_left_when_the_tests_ignore_the_environment(repo):
    # `python -E` ignores PYTHONDONTWRITEBYTECODE and PYTHONPYCACHEPREFIX, so the
    # tests write __pycache__/calc.*.pyc next to the source. A same-size mutant
    # restored within the same second leaves a .pyc of the bug that Python keeps
    # loading after the run, so every write must drop the module's .pyc files.
    cache = repo / "__pycache__"
    cache.mkdir()
    (cache / "calc_extra.cpython-99.pyc").write_bytes(b"not ours")
    check = "import calc; assert calc.is_adult(18) and not calc.is_adult(17) and calc.double(3) == 6"
    code, out = teeth_run(repo, "run", "--cmd", f'{PY} -E -c "{check}"', "--files", "calc.py")
    assert code == 0, out
    assert not list(cache.glob("calc.*.pyc")), "a .pyc written while a bug was planted is still there"
    assert (cache / "calc_extra.cpython-99.pyc").exists(), "only calc's own .pyc files may go"
    after = subprocess.run([sys.executable, "-E", "-c", check], cwd=repo, capture_output=True, text=True)
    assert after.returncode == 0, after.stderr


def editing_repo(tmp_path, sim):
    """Two files and a 'test command' that stands in for the user (or an editor)
    saving a file while teeth is busy. It edits when a.py holds `a >= 1`."""
    git(tmp_path, "init", "-q")
    (tmp_path / "a.py").write_text("def f(a):\n    return a > 1\n")
    (tmp_path / "b.py").write_text("def g(a):\n    return a < 9\n")
    (tmp_path / "sim.py").write_text("import pathlib\na = pathlib.Path('a.py').read_text()\n"
                                     "if 'a >= 1' in a:\n" + sim)
    return tmp_path


def test_a_file_edited_during_the_run_is_left_alone_and_not_mutated_again(tmp_path):
    repo = editing_repo(tmp_path, "    pathlib.Path('b.py').write_text('def g(a):\\n    return a < 9\\n# mine\\n')\n")
    original_a = (repo / "a.py").read_bytes()
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} sim.py", "--files", "a.py", "b.py", "--json", "r.json")
    assert (repo / "b.py").read_text() == "def g(a):\n    return a < 9\n# mine\n", out
    assert (repo / "a.py").read_bytes() == original_a
    report = json.loads((repo / "r.json").read_text(encoding="utf-8"))
    b_status = {m["status"] for m in report["mutants"] if m["path"] == "b.py"}
    assert b_status == {"skipped"}, out
    assert "skipped" in out and code == 1, out


def test_a_file_saved_while_its_bug_is_planted_keeps_the_saved_version(tmp_path):
    repo = editing_repo(tmp_path, "    pathlib.Path('a.py').write_text(a + '# mine\\n')\n")
    original_a = (repo / "a.py").read_bytes()
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} sim.py", "--files", "a.py", "--json", "r.json")
    assert (repo / "a.py").read_text() == "def f(a):\n    return a >= 1\n# mine\n", out
    backups = list((repo / ".test-teeth").glob("*.orig"))
    assert len(backups) == 1 and backups[0].read_bytes() == original_a, out
    assert ".test-teeth/" + backups[0].name in out, out
    report = json.loads((repo / "r.json").read_text(encoding="utf-8"))
    assert {m["status"] for m in report["mutants"]} == {"skipped"}, out
    assert code == 3 and "Every planted bug was caught" not in out, "no bug was tested, so nothing is proven"


def test_apply_skips_a_line_that_no_longer_matches():
    m = teeth.Mutant("f.py", 2, "boundary >", "if x > 2:", "if x >= 2:")
    assert teeth.apply("a = 1\nif x > 3:\n", m) is None
    assert teeth.apply("a = 1\n", m) is None
    assert teeth.apply("a = 1\nif x > 2:", m) == "a = 1\nif x >= 2:"


def test_restore_finishes_a_write_that_was_killed_half_way(repo):
    original = (repo / "calc.py").read_bytes()
    teeth.Journal(repo).save("calc.py", original, b"broken")
    (repo / "calc.py").write_bytes(b"")
    code, out = teeth_run(repo, "restore")
    assert code == 0 and "restored calc.py" in out, out
    assert (repo / "calc.py").read_bytes() == original
    assert not (repo / ".test-teeth").exists()


def new_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "t")
    return path


def listed(out):
    return sorted({l.split()[0] for l in out.splitlines() if ".py:" in l})


def test_non_ascii_paths_are_found(tmp_path):
    # git quotes such names ("\352\263\204...") unless core.quotePath is off
    repo = new_repo(tmp_path / "저장소")
    (repo / "계산.py").write_text("def f(a):\n    return a > 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    (repo / "계산.py").write_text("def f(a):\n    return a >= 1\n", encoding="utf-8")
    (repo / "새파일.py").write_text("def h(a):\n    return a > 2\n", encoding="utf-8")
    code, out = teeth_run(repo, "list")
    assert code == 0 and listed(out) == ["계산.py:2", "새파일.py:2"], out


def test_diff_prefix_settings_do_not_change_which_file_is_mutated(tmp_path):
    repo = new_repo(tmp_path / "r")
    (repo / "b").mkdir()
    (repo / "b" / "x.py").write_text("def f(a):\n    return a > 1\n")
    (repo / "x.py").write_text("def other(a):\n    return a < 9\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    (repo / "b" / "x.py").write_text("def f(a):\n    return a >= 1\n")
    for key in ("diff.mnemonicPrefix", "diff.noprefix"):
        git(repo, "config", key, "true")
        code, out = teeth_run(repo, "list")
        assert code == 0 and listed(out) == ["b/x.py:2"], (key, out)


def test_base_means_what_this_branch_changed(tmp_path):
    # `--base trunk` must not count trunk's own later commits as this branch's changes
    repo = new_repo(tmp_path / "r")
    (repo / "mine.py").write_text("def f(a):\n    return a > 1\n")
    (repo / "theirs.py").write_text("def g(a):\n    return a < 9\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    git(repo, "branch", "trunk")
    (repo / "mine.py").write_text("def f(a):\n    return a >= 1\n")
    git(repo, "commit", "-qam", "my change")
    git(repo, "checkout", "-q", "trunk")
    (repo / "theirs.py").write_text("def g(a):\n    return a <= 9\n")
    git(repo, "commit", "-qam", "their change")
    git(repo, "checkout", "-q", "-")
    code, out = teeth_run(repo, "list", "--base", "trunk")
    assert code == 0 and listed(out) == ["mine.py:2"], out


def test_diff_headers_are_read_as_git_writes_them():
    diff = "\n".join([
        'diff --git "a/we\\"ird\\\\name.py" "b/we\\"ird\\\\name.py"',
        '--- "a/we\\"ird\\\\name.py"',
        '+++ "b/we\\"ird\\\\name.py"',
        "@@ -2 +2,2 @@ def f(a):",
        "-    return a > 1",
        "+++ looks like a header but is an added line",
        "+    return a >= 1",
        'diff --git "a/\\352\\263\\204\\354\\202\\260.py" "b/\\352\\263\\204\\354\\202\\260.py"',
        '+++ "b/\\352\\263\\204\\354\\202\\260.py"',
        "@@ -5,0 +6,3 @@",
        "diff --git a/my calc.py b/my calc.py",
        "--- a/my calc.py\t",
        "+++ b/my calc.py\t",
        "@@ -1 +1 @@",
        "diff --git a/gone.py b/gone.py",
        "--- a/gone.py",
        "+++ /dev/null",
        "@@ -1,2 +0,0 @@",
        "diff --git a/README.md b/README.md",
        "+++ b/README.md",
        "@@ -1 +1 @@",
        "@@ -9,0 +10 @@",
    ])
    assert teeth.parse_diff(diff, include_tests=False) == {
        'we"ird\\name.py': {2, 3}, "계산.py": {6, 7, 8}, "my calc.py": {1}}


def test_lines_are_numbered_the_way_git_numbers_them(tmp_path):
    # only \n ends a line for git. str.splitlines() also splits on \f, \v,
    # \x1c-\x1e, \x85, U+2028/2029 and a lone \r, which moved every later line
    src = "a = 1\r\n\x0c\r\nb = 'x\u2028y'\nc = d > 2\re = 3\nf = g > 4\n"
    (tmp_path / "m.js").write_bytes(src.encode("utf-8"))
    ms = teeth.collect(tmp_path, {"m.js": None}, per_line=1, limit=0)
    assert [(m.line, m.before) for m in ms] == [(1, "a = 1"), (4, "c = d > 2\re = 3"), (5, "f = g > 4")]
    for m in ms:
        old, new = src.split("\n"), teeth.apply(src, m).split("\n")
        assert len(new) == len(old)
        assert [i + 1 for i in range(len(old)) if old[i] != new[i]] == [m.line]
        assert new[m.line - 1] == m.after + ("\r" if old[m.line - 1].endswith("\r") else "")


def test_python_strings_that_span_lines_are_found_by_the_tokenizer():
    # a """ that is not a docstring used to look like one, and everything up to
    # the next """ was skipped as text
    py = ('import textwrap\nHELP = textwrap.dedent("""\n    use when a > b\n""")\n'
          'def f(a, b):\n    if a > b:\n        return a - b\n    return 0\n')
    assert teeth.code_lines(py, ".py") == [1, 2, 5, 6, 7, 8]
    py = 'x = f"""\n{a > b}\n"""\nif a > b:\n    pass\n'
    assert teeth.code_lines(py, ".py") == [1, 4, 5]
    py = 'x = f"{d[\'k\']}" if a else f"""{\n  b}"""\nif a > b:\n    pass\n'
    assert teeth.code_lines(py, ".py") == [1, 3, 4]
    py = 'def f(a):\n    x = 1\n    """note\n    a > b\n    """\n    return a > 1\n'
    assert teeth.code_lines(py, ".py") == [1, 2, 6]


def test_python_that_does_not_tokenize_falls_back_to_the_old_rule():
    py = 'def f(x):\n    """Doc\n    """\n  return x > 1\n'  # bad indent
    assert teeth.code_lines(py, ".py") == [1, 4]


def test_nothing_to_mutate_is_not_reported_as_all_caught(repo):
    code, out = teeth_run(repo, "run", "--cmd", f'{PY} -c "pass"')
    assert code == 3 and "nothing to mutate" in out, out


def fake_tests(monkeypatch, *results):
    """Stand in for run_cmd: one result per call (baseline first); a callable
    result is called instead, e.g. to raise KeyboardInterrupt."""
    calls = iter(results)

    def run(cmd, cwd, timeout, **_):
        r = next(calls)
        return r() if callable(r) else (r, 0.1)
    monkeypatch.setattr(teeth, "run_cmd", run)


def ctrl_c():
    raise KeyboardInterrupt


def run_in_process(repo, monkeypatch, *argv):
    monkeypatch.chdir(repo)
    try:
        return teeth.main(["run", "--cmd", "tests", "--files", "calc.py", *argv])
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C escaped from teeth as a traceback")


def test_ctrl_c_reports_what_ran_and_exits_130(repo, monkeypatch, capsys):
    original = (repo / "calc.py").read_bytes()
    fake_tests(monkeypatch, "survived", "caught", ctrl_c)
    code = run_in_process(repo, monkeypatch)
    out = capsys.readouterr().out
    assert code == 130, out
    assert "stopped early" in out and "caught 1 · survived 0" in out, out
    assert "Every planted bug was caught" not in out, out
    assert (repo / "calc.py").read_bytes() == original
    assert not (repo / ".test-teeth").exists()


def test_ctrl_c_during_the_baseline_exits_130(repo, monkeypatch, capsys):
    fake_tests(monkeypatch, ctrl_c)
    code = run_in_process(repo, monkeypatch)
    out = capsys.readouterr().out
    assert code == 130 and "Every planted bug was caught" not in out, out


def test_json_report_works_for_a_file_that_is_not_utf8(repo):
    src = "def f(a):\n    return a > 1  # \ud55c\n".encode("cp949")
    (repo / "calc.py").write_bytes(src)
    code, out = teeth_run(repo, "run", "--cmd", f'{PY} -c "pass"', "--files", "calc.py", "--json", "r.json")
    assert code == 1 and "Traceback" not in out, out
    assert json.loads((repo / "r.json").read_text(encoding="utf-8"))["mutants"]
    assert (repo / "calc.py").read_bytes() == src


def test_mutants_that_cannot_compile_or_run_other_code_are_not_made():
    # Rust macro: `assert!(x)` would become `assert(x)`
    assert "drop !" not in kinds("    assert!(total > 0);", ".rs")
    assert "drop !" not in kinds("    let n = items[0]!.len() + f(x)!;", ".ts")
    assert kinds("  if (!ready) {", ".js")["drop !"] == "  if (ready) {"
    # C++ rvalue reference, Rust closure
    assert "&&->||" not in kinds("void push(T&& value) {", ".cpp")
    assert "||->&&" not in kinds("    let v = opt.unwrap_or_else(|| compute(x));", ".rs")
    assert kinds("  ok = a || b;", ".js")["||->&&"] == "  ok = a && b;"
    # `return None` on the first line of a value that goes on
    assert "return None" not in kinds("    return dict(", ".py")
    assert "return None" not in kinds("    return [x for x in (", ".py")
    assert "return null" not in kinds("  return {", ".js")
    assert kinds("    return dict(a=1)", ".py")["return None"] == "    return None"
    # the entry-point guard runs a different program when flipped
    assert kinds('if __name__ == "__main__":', ".py") == {}
    assert kinds("if __name__ != '__main__':", ".py") == {}


def test_ctrl_c_while_the_tests_run_kills_them(tmp_path):
    # on Linux and macOS the tests run in their own session, so Ctrl+C reaches
    # only teeth: it must kill the tests before it lets the interrupt through
    pid_file = tmp_path / "child.pid"
    cmd = (f'{PY} -c "import os,time,pathlib;'
           f"pathlib.Path('child.pid').write_text(str(os.getpid()));time.sleep(60)\"")

    def press_ctrl_c_once_running():
        deadline = time.time() + 20
        while not pid_file.exists() and time.time() < deadline:
            time.sleep(0.05)
        if pid_file.exists():
            time.sleep(0.3)
            _thread.interrupt_main()
    threading.Thread(target=press_ctrl_c_once_running, daemon=True).start()
    start = time.perf_counter()
    with pytest.raises(KeyboardInterrupt):
        teeth.run_cmd(cmd, tmp_path, timeout=25)
    waited = time.perf_counter() - start
    pid = int(pid_file.read_text())
    deadline = time.time() + 10
    while process_alive(pid) and time.time() < deadline:
        time.sleep(0.2)
    alive = process_alive(pid)
    if alive:  # do not leave it running after a failed test
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        else:
            os.kill(pid, signal.SIGKILL)
    assert not alive, "the test process outlived Ctrl+C"
    assert waited < 15, f"Ctrl+C was noticed only after {waited:.0f}s"


@pytest.mark.parametrize("name", [n for n in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)])
def test_stop_signals_act_like_ctrl_c(name, repo, monkeypatch, capsys):
    # `kill`, a closed terminal or Ctrl+Break must not leave a planted bug behind
    sig = getattr(signal, name)
    outer = signal.signal(sig, signal.SIG_DFL)  # whatever pytest was started with
    original = (repo / "calc.py").read_bytes()

    def stop_signal_arrives():
        assert (repo / "calc.py").read_bytes() != original, "a bug should be planted now"
        handler = signal.getsignal(sig)
        assert callable(handler), f"teeth does not handle {name}"
        handler(sig, None)
        return "caught", 0.1
    fake_tests(monkeypatch, "survived", stop_signal_arrives)
    try:
        code = run_in_process(repo, monkeypatch)
        assert signal.getsignal(sig) == signal.SIG_DFL, "the old handler must come back"
    finally:
        signal.signal(sig, outer)
    out = capsys.readouterr().out
    assert code == 130 and "stopped early" in out, out
    assert (repo / "calc.py").read_bytes() == original


def test_an_ignored_stop_signal_stays_ignored():
    # `nohup teeth.py run ...` asks to keep going when the terminal closes
    outer = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        old = teeth.stop_on_signals()
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
        teeth.restore_signals(old)
    finally:
        signal.signal(signal.SIGTERM, outer)


# ------------------------------------------- bugs that don't compile, calls nobody checks

def test_string_concatenation_is_not_turned_into_subtraction():
    # `"Fee: " - x` does not compile in Java, C#, Kotlin, Go, Rust or TypeScript,
    # and in Python or JavaScript any test that merely runs the line fails on
    # it, so the result says nothing about the tests
    assert "+ -> -" not in kinds('        return "Fee: " + fee + " won";', ".java")
    assert "+ -> -" not in kinds("    label = f'{n} items' + suffix", ".py")
    assert "+ -> -" not in kinds("  const s = name + `!`;", ".ts")
    assert "+= -> -=" not in kinds('        label += " won";', ".java")
    assert kinds("    return price + tax", ".py")["+ -> -"] == "    return price - tax"
    assert kinds("        total += price;", ".java")["+= -> -="] == "        total -= price;"


def test_a_call_on_its_own_line_is_removed():
    # the side effect nobody checks: the item is never added, the order never saved
    assert kinds("        cart.add(price);", ".java")["remove call"] == "        "
    assert kinds("        self.items.append(item)", ".py")["remove call"] == "        pass"
    assert kinds("  await repo.save(user);", ".ts")["remove call"] == "  "
    assert kinds("    std::sort(v.begin(), v.end());", ".cpp")["remove call"] == "    "
    assert kinds("    $this->notify($order);", ".php")["remove call"] == "    "
    assert kinds("\twg.Wait()", ".go")["remove call"] == "\t"
    assert kinds("    items.sort(key=len)", ".py")["remove call"] == "    pass"


@pytest.mark.parametrize("line, ext", [
    ("    total = add(a, b)", ".py"),            # the value is used: other mutants cover it
    ("    return add(a, b)", ".py"),
    ("    x := f(y)", ".go"),
    ("    print(total)", ".py"),                 # output and logging change no result
    ("    logger.info('saved %s', x)", ".py"),
    ("  console.log(x);", ".js"),
    ('        System.out.println("x");', ".java"),
    ("\tfmt.Println(x)", ".go"),
    ('    println!("{}", x);', ".rs"),            # a macro, not a call
    ("        super().__init__(name)", ".py"),   # the object would not be set up at all
    ("    super(name);", ".java"),
    ("  if (ready(x)) {", ".js"),
    ("    items.add(price,", ".java"),            # the call goes on to the next line
    ("    List<String> names(int n);", ".java"),  # a declaration, not a call
    ("        cart.add(price)", ".java"),         # no `;`: part of a longer expression
    ("    defer f.Close()", ".go"),
])
def test_calls_whose_removal_says_nothing_are_kept(line, ext):
    assert "remove call" not in kinds(line, ext)


def test_a_call_inside_a_longer_expression_is_kept():
    def removed(prev):
        return "remove call" in dict(teeth.mutants_for_line("        price(x)", ".py", prev=prev))
    assert not removed("    total = max(")
    assert not removed("    return a +")
    assert removed("    if ok:")
    assert removed("        log.append(1)")


def test_python_membership_and_identity_are_flipped():
    assert kinds("    if item in seen:", ".py")["in -> not in"] == "    if item not in seen:"
    assert kinds("    return value is None", ".py")["is -> is not"] == "    return value is not None"
    assert "in -> not in" not in kinds("    for item in items:", ".py")
    assert "in -> not in" not in kinds("    return [a for a in b if a in c]", ".py")
    assert "is -> is not" not in kinds("    if a is not b:", ".py")
    assert kinds("    if a not in b:", ".py")["drop not"] == "    if a in b:"


def test_an_untested_side_effect_shows_up_as_a_removed_call(repo):
    (repo / "calc.py").write_text("def remember(seen, x):\n    seen.append(x)\n")
    (repo / "test_calc.py").write_text("from calc import remember\n\n\ndef test_remember():\n    remember([], 1)\n")
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} -m pytest -q", "--files", "calc.py")
    assert code == 1, out
    assert "calc.py:2  [remove call]" in out and "+ (removed)" in out, out


FAKE_JAVAC = (  # fails the build the way javac does when the String + becomes -
    "import pathlib, sys\n"
    "if 'first - last' in pathlib.Path('Greeter.java').read_text():\n"
    "    print(\"Greeter.java:3: error: bad operand types for binary operator '-'\")\n"
    "    print('1 error')\n"
    "    sys.exit(1)\n"
)


def greeter_repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "Greeter.java").write_text(
        "class Greeter {\n    static String full(String first, String last) {\n"
        "        return first + last;\n    }\n    static boolean polite = true;\n}\n")
    (tmp_path / "build.py").write_text(FAKE_JAVAC)
    return tmp_path


def test_a_bug_that_does_not_compile_is_not_counted_as_caught(tmp_path):
    repo = greeter_repo(tmp_path)
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} build.py", "--files", "Greeter.java", "--json", "r.json")
    assert code == 1, out
    assert "did not compile" in out and "didn't compile 1, not counted" in out, out
    assert "caught 0 · survived 1 · score 0%" in out, out
    survivors = out.split("SURVIVED -")[1]
    assert "true->false" in survivors and "+ -> -" not in survivors
    statuses = {m["kind"]: m["status"] for m in json.loads((repo / "r.json").read_text(encoding="utf-8"))["mutants"]}
    assert statuses == {"+ -> -": "invalid", "true->false": "survived"}


def test_when_no_bug_compiles_the_run_has_no_score(tmp_path):
    repo = greeter_repo(tmp_path)
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} build.py", "--files", "Greeter.java", "--per-line", "1",
                          "--max", "1")
    assert code == 3, out
    assert "no score" in out and "Every planted bug was caught" not in out, out


def test_a_python_mutant_that_does_not_parse_is_never_run(repo, monkeypatch, capsys):
    def broken(line, ext, prev="", nxt=""):
        return [("broken", "    return age >= )")] if "age >=" in line else []
    monkeypatch.setattr(teeth, "mutants_for_line", broken)
    fake_tests(monkeypatch, "survived")  # baseline only: running the mutant would end the iterator
    code = run_in_process(repo, monkeypatch)
    out = capsys.readouterr().out
    assert code == 3, out
    assert "didn't compile 1, not counted" in out, out


def test_python_that_this_python_cannot_parse_is_still_run(repo):
    # code written for a newer Python than the one running teeth: the original
    # does not parse here either, so a mutant failing to parse proves nothing
    (repo / "calc.py").write_text("def f(a):\n    return a > 1\n\nnot python at all\n")
    code, out = teeth_run(repo, "run", "--cmd", f'{PY} -c "pass"', "--files", "calc.py")
    assert code == 1 and "didn't compile" not in out, out


@pytest.mark.skipif(shutil.which("javac") is None, reason="javac is not installed")
def test_real_javac_errors_are_recognised(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "Greeter.java").write_text(
        "class Greeter {\n    static String full(String first, String last) {\n"
        "        return first + last;\n    }\n}\n")
    (tmp_path / "Main.java").write_text(
        "class Main {\n    public static void main(String[] a) {\n"
        "        if (!Greeter.full(\"a\", \"b\").equals(\"ab\")) System.exit(1);\n    }\n}\n")
    code, out = teeth_run(tmp_path, "run", "--cmd", "javac -d out Greeter.java Main.java && java -cp out Main",
                          "--files", "Greeter.java")
    assert code == 3 and "didn't compile 1, not counted" in out, out


@pytest.mark.skipif(shutil.which("go") is None, reason="go is not installed")
def test_real_go_build_errors_are_recognised(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "go.mod").write_text("module demo\n\ngo 1.20\n")
    (tmp_path / "calc.go").write_text(
        "package demo\n\nvar used []int\n\nfunc record(n int) {\n\tused = append(used, n)\n}\n\n"
        "func Run(n int) {\n\tx := n\n\trecord(x)\n}\n")
    (tmp_path / "calc_test.go").write_text(
        'package demo\n\nimport "testing"\n\nfunc TestRun(t *testing.T) { Run(1) }\n')
    code, out = teeth_run(tmp_path, "run", "--cmd", "go test ./...", "--files", "calc.go")
    # removing `record(x)` leaves x unused, which Go refuses to build
    assert "calc.go:11  remove call" not in out.split("SURVIVED -")[-1], out
    assert "didn't compile 1, not counted" in out, out


# ------------------------------------------------------------- after review

def removal(line, ext, prev="", nxt=""):
    return "remove call" in dict(teeth.mutants_for_line(line, ext, prev, nxt))


def test_a_call_that_is_the_whole_body_of_a_braceless_if_is_kept():
    # with the line gone, the NEXT statement would become the body
    for header in ("  if (coupon)", "  } else", "  else", "  for (const x of xs)", "  while (i < n)", "  do"):
        assert not removal("    cart.discount(coupon);", ".js", prev=header), header
    assert removal("    cart.discount(coupon);", ".js", prev="  if (coupon) {")
    assert removal("    cart.discount(coupon);", ".java", prev="    case 1:")


def test_a_call_that_the_next_line_continues_is_kept():
    assert not removal("  record(out)", ".js", prev="  let out = xs.slice()", nxt="    .push('x')")
    assert not removal("  record(out)", ".ts", nxt="    ?.push('x')")
    assert not removal("  record(out)", ".kt", nxt="    + 1")
    assert removal("  record(out)", ".js", nxt="  next(out)")


def test_a_call_after_an_open_ternary_or_object_key_is_kept():
    assert not removal("    second(b);", ".js", prev="  const v = cond ? first(a) :")
    assert not removal("    compute()", ".js", prev="    a:")


def test_calls_on_this_and_self_are_removed_but_output_is_not():
    assert kinds("        this.items.add(x);", ".java")["remove call"] == "        "
    assert kinds("    super.onCreate(state);", ".java")["remove call"] == "    "
    assert kinds("        self.out.append(x)", ".py")["remove call"] == "        pass"
    assert "remove call" not in kinds("    sys.stdout.write(x)", ".py")
    assert "remove call" not in kinds("        self.logger.info('x')", ".py")


def test_two_statements_on_one_line_are_not_removed_together():
    assert "remove call" not in kinds("    foo(); bar();", ".js")


def test_no_plus_on_a_line_that_joins_text_is_flipped():
    assert "+ -> -" not in kinds('    label = "Total: " + name + suffix', ".py")


def test_build_errors_need_the_mutated_file_in_the_output():
    assert teeth.build_failed("Greeter.java:3: error: bad operand types", "src/Greeter.java")
    assert teeth.build_failed("Greeter.java:3: エラー: 不適合な型", "Greeter.java")
    assert teeth.build_failed("Greeter.java:3: Fehler: inkompatible Typen", "Greeter.java")
    assert teeth.build_failed("SyntaxError: /app/src/price.js: Unexpected token (3:9)", "src/price.js")
    assert not teeth.build_failed("Other.java:3: error: bad operand types", "Greeter.java")
    assert not teeth.build_failed("AssertionError in Greeter.java line 3", "Greeter.java")


def test_build_error_text_in_every_run_does_not_hide_catches(tmp_path):
    repo = greeter_repo(tmp_path)
    (repo / "build.py").write_text(
        "import pathlib, sys\n"
        "print('Greeter.java:1: error: (just a warning the build prints every time)')\n"
        "sys.exit(1 if 'polite = false' in pathlib.Path('Greeter.java').read_text() else 0)\n")
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} build.py", "--files", "Greeter.java")
    assert "true->false      caught" in out and "didn't compile" not in out, out


def test_a_python_catch_is_never_called_a_build_error(repo):
    # pytest prints the failing test's source, which may hold such text
    cmd = (f'{PY} -c "import pathlib,sys;print(\'Greeter.java:3: error: bad operand types, see calc.py\');'
           f"sys.exit('age > 18' in pathlib.Path('calc.py').read_text())\"")
    code, out = teeth_run(repo, "run", "--cmd", cmd, "--files", "calc.py")
    assert "boundary >=      caught" in out and "didn't compile" not in out, out


def test_the_parse_check_is_quiet_and_reads_a_bom():
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert teeth.parses('x = "\\d"\n', "a.py")
    assert teeth.parses("\ufeffx = 1\n", "a.py")


def test_a_chained_call_is_removed_but_an_assignment_after_a_call_is_not():
    # found by running test-teeth on itself
    assert kinds("        builder.add(x).add(y);", ".java")["remove call"] == "        "
    assert "remove call" not in kinds("        f(x).y = 1;", ".java")


def collected(tmp_path, name, text):
    (tmp_path / name).write_text(text)
    return {(m.line, m.kind) for m in teeth.collect(tmp_path, {name: None}, per_line=9, limit=0)}


def test_the_lines_around_a_call_are_read_from_the_file(tmp_path):
    # a block comment is skipped when looking back; a braceless header right before is seen
    found = collected(tmp_path, "A.java", "class A {\n    void f() {\n        /* save it */\n"
                                          "        repo.save(x);\n        if (ok)\n            repo.flush(x);\n"
                                          "        done();\n    }\n}\n")
    assert (4, "remove call") in found
    assert (6, "remove call") not in found
    assert (7, "remove call") in found


def test_a_plain_test_failure_in_a_compiled_language_counts_as_caught(tmp_path):
    repo = greeter_repo(tmp_path)
    (repo / "build.py").write_text(
        "import pathlib, sys\n"
        "if 'polite = false' in pathlib.Path('Greeter.java').read_text():\n"
        "    print('FAIL GreeterTest.polite: expected true (Greeter.java:5)')\n"
        "    sys.exit(1)\n")
    code, out = teeth_run(repo, "run", "--cmd", f"{PY} build.py", "--files", "Greeter.java", "--json", "r.json")
    assert "true->false      caught" in out and "didn't compile" not in out, out
    mutants = json.loads((repo / "r.json").read_text(encoding="utf-8"))["mutants"]
    assert all(0 <= m["seconds"] < 60 for m in mutants), mutants


def test_a_very_long_output_is_read_at_both_ends_and_no_more():
    import tempfile as tf
    with tf.TemporaryFile() as log:
        log.write(b"build start\n" + b"x" * (3 * teeth.OUTPUT_LIMIT) + b"\nGreeter.java:3: error: at the end\n")
        out = teeth.read_output(log)
    assert out.startswith("build start") and "error: at the end" in out
    assert len(out) <= teeth.OUTPUT_LIMIT + 1
