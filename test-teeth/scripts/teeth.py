#!/usr/bin/env python3
"""test-teeth: prove your tests catch bugs by planting bugs on purpose.

Breaks the code you changed in small ways (a mutant: `>` becomes `>=`,
`and` becomes `or`, `return x` becomes `return None` ...), runs your test
command once per mutant and reports every mutant the tests did NOT catch.
A survivor is a bug your tests would let through.

Works for any language whose tests run from one shell command. Standard
library only. Every file is restored after each run; if the process is
killed, `teeth.py restore` puts the originals back.

    python teeth.py run --cmd "pytest -q"            # lines changed since HEAD
    python teeth.py run --cmd "npm test" --base main # lines this branch changed
    python teeth.py run --cmd "go test ./..." --files calc.go
    python teeth.py list --files src/cart.py         # show mutants, run nothing
    python teeth.py restore                          # undo a killed run
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tokenize
import warnings
from dataclasses import asdict, dataclass, field
from pathlib import Path

STATE_DIR = ".test-teeth"
SOURCE_EXT = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".java", ".kt", ".kts",
    ".go", ".rs", ".rb", ".php", ".cs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp",
    ".swift", ".scala", ".dart",
}
HASH_COMMENT = {".py", ".rb"}
TEST_PATH = re.compile(
    r"(^|/)(tests?|specs?|__tests__|testing)/"
    r"|(^|/)test_[^/]*$|_test\.[^/]+$|_spec\.[^/]+$|\.(test|spec)\.[^/]+$"
    r"|(^|/)[^/]*Tests?\.(java|kt|cs|scala|swift)$|(^|/)conftest\.py$",
    re.IGNORECASE,
)
SKIP_LINE = re.compile(
    r"^\s*(#|//|/\*|\*|@|import\b|from\s+\S+\s+import\b|package\b|using\b|"
    r"#include\b|require\(|use\s|module\b|export\s+\*|\}?\s*$|[\]\)\};,]+\s*$)"
)


@dataclass
class Mutant:
    path: str
    line: int          # 1-based
    kind: str
    before: str        # the whole original line (stripped of its newline)
    after: str         # the whole mutated line
    status: str = ""   # caught | survived | timeout | skipped | invalid (did not compile)
    seconds: float = 0.0
    reason: str = ""   # why it was skipped

    def short(self) -> str:
        return f"{self.path}:{self.line}"


# --------------------------------------------------------------------------
# Masking: hide string contents and trailing comments so operators inside
# them are never mutated. Positions stay the same (same length).

def mask_line(line: str, ext: str) -> str:
    out = []
    quote = ""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote:
            if ch == "\\" and i + 1 < n:
                out.append("__")
                i += 2
                continue
            if ch == quote:
                quote = ""
                out.append(ch)
            else:
                out.append("_")
            i += 1
            continue
        if ch in "\"'`":
            quote = ch
            out.append(ch)
            i += 1
            continue
        if (ext in HASH_COMMENT and ch == "#") or (ext not in HASH_COMMENT and line.startswith("//", i)):
            out.append(" " * (n - i))
            break
        out.append(ch)
        i += 1
    return "".join(out)


# --------------------------------------------------------------------------
# Mutation operators. Each returns (kind, new_line) candidates for one line.

def _sub_at(line: str, start: int, end: int, new: str) -> str:
    return line[:start] + new + line[end:]


REPLACEMENTS = [
    # (kind, regex on the masked line, replacement, extensions or None=all)
    ("flip ===", r"(?<![=!<>])===(?!=)", "!==", None),
    ("flip !==", r"!==", "===", None),
    ("flip ==", r"(?<![=!<>])==(?!=)", "!=", None),
    ("flip !=", r"(?<![=!])!=(?!=)", "==", None),
    ("boundary <=", r"(?<=\s)<=(?=\s)", "<", None),
    ("boundary >=", r"(?<=\s)>=(?=\s)", ">", None),
    ("boundary <", r"(?<=\s)<(?=\s)", "<=", None),
    ("boundary >", r"(?<=\s)>(?=\s)", ">=", None),
    ("and->or", r"(?<=\s)and(?=\s)", "or", {".py"}),
    ("or->and", r"(?<=\s)or(?=\s)", "and", {".py"}),
    # with space on both sides only: not C++ `T&& v` or a Rust closure `|| f(x)`
    ("&&->||", r"(?<=\s)&&(?=\s)", "||", None),
    ("||->&&", r"(?<=\s)\|\|(?=\s)", "&&", None),
    ("True->False", r"\bTrue\b", "False", {".py"}),
    ("False->True", r"\bFalse\b", "True", {".py"}),
    ("true->false", r"\btrue\b", "false", None),
    ("false->true", r"\bfalse\b", "true", None),
    ("+ -> -", r"(?<=\s)\+(?=\s)", "-", None),
    ("- -> +", r"(?<=\s)-(?=\s)", "+", None),
    ("* -> /", r"(?<=\s)\*(?=\s)", "/", None),
    ("/ -> *", r"(?<=\s)/(?=\s)", "*", None),
    ("+= -> -=", r"\+=", "-=", None),
    ("-= -> +=", r"-=", "+=", None),
    ("drop not", r"\bnot\s+", "", {".py"}),
    ("is -> is not", r"(?<=\s)is(?=\s+(?!not\b))", "is not", {".py"}),
    ("in -> not in", r"(?<=\s)(?<!not\s)in(?=\s)", "not in", {".py"}),
    # not right after a name or bracket: a Rust macro `assert!(x)`, TypeScript `x!`
    ("drop !", r"(?<![\w)\]])!(?=[A-Za-z_(])", "", None),
]
NUMBER = re.compile(r"(?<![\w.])(\d+)(?![\w.])")
PY_COND = re.compile(r"^(\s*(?:el)?if|\s*while)\s+(.+?):\s*$")
PY_RETURN = re.compile(r"^(\s*return\s+)(\S.*?)\s*$")
JS_RETURN = re.compile(r"^(\s*return\s+)([^;]+?)(;?)\s*$")


BOOL_KINDS = {"True->False", "False->True", "true->false", "false->true"}
# What compilers and build tools print when the code does not build. A planted
# bug that stops the build is no test result: the build fails whether or not
# any test looks at that line, so it is reported apart and not counted.
COMPILE_ERROR = re.compile(
    r"\.java:\d+: (?:error|エラー|Fehler|错误|錯誤|erreur|errore|erro|오류|ошибка):"  # javac, any language
    r"|COMPILATION ERROR|[Cc]ompilation failed"                  # maven, gradle, sbt
    r"|Execution failed for task '[^']*:compile"               # gradle
    r"|^e: \S.*\.kts?\b"                                        # kotlinc
    r"|error TS\d{3,5}:"                                        # TypeScript
    r"|\[build failed\]|\[setup failed\]"                       # go test
    r"|could not compile `|error\[E\d{4}\]"                     # cargo
    r"|error CS\d{4}:|: error C\d{4}:"                          # C#, MSVC
    r"|\.(?:c|cc|cpp|cxx|h|hpp|m|mm|swift):\d+:\d+: (?:fatal )?error:"  # gcc, clang, swiftc
    r"|\.dart:\d+:\d+: Error:"                                  # dart
    r"|PHP Parse error:|Parse error: syntax error"               # php
    r"|\.rb:\d+: syntax error"                                  # ruby
    r"|SyntaxError: \S*\.[cm]?[jt]sx?: |Transform failed with \d+ error",  # babel, esbuild, vite
    re.MULTILINE,
)
OUTPUT_LIMIT = 8 << 20  # bytes of test output read back to look for a compile error
PLUS_KINDS = {"+ -> -", "+= -> -="}
TEXT_OPERAND = re.compile(r"\s*[A-Za-z]{0,2}[\"'`]")  # "x", f"x", rb'x', `x`

# A line that is one call and nothing else: `cart.add(item);`, `await save(x)`.
# Removing it shows whether any test checks that the call happened.
CALLEE = re.compile(r"(?:await\s+)?([A-Za-z_$][\w$]*(?:\s*(?:\.|->|::|\?\.)\s*[A-Za-z_$][\w$]*)*)\s*")
NOT_A_CALL = {  # statements and declarations that look like `word(...)`
    "if", "elif", "while", "for", "foreach", "switch", "catch", "except", "with", "match", "when",
    "return", "throw", "raise", "assert", "yield", "del", "delete", "typeof", "sizeof", "not",
    "def", "fn", "fun", "func", "function", "class", "new", "super", "this", "lambda", "defer",
    "go", "using", "lock", "synchronized", "unless", "until", "elsif", "puts", "print",
}
# output and logging change no result: `print(x)`, `logger.info(x)`, `sys.stdout.write(x)`
NOISE_LAST = {"print", "println", "printf", "fprintf", "eprintln", "puts", "log", "debug", "info",
              "warn", "warning", "trace", "verbose"}
NOISE_ANY = {"console", "logger", "logging", "stdout", "stderr"}
# the line before is a control header with no brace: this call is its whole body
BRACELESS = re.compile(r"^\s*(?:\}\s*)?(?:(?:else\s+)?if\b.*\)|else|for\b.*\)|foreach\b.*\)|while\b.*\)|do)\s*$")
CASE_LABEL = re.compile(r"^\s*(?:case\b.*|default\s*):$")
# the next line goes on with this one: `.push(x)`, `?.save()`, `+ 1`
CONTINUED = re.compile(r"^\s*(?:\?\.|&\.|\.(?!\.)|[+\-*/%&|^?:=<>]|and\b|or\b)")
SEMICOLON_LANGS = {".java", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".cs", ".rs", ".php", ".dart"}
# a line after one of these endings continues an expression, it is no statement of its own
CONTINUES = re.compile(r"(?:[(\[,=+\-*/%&|^<>?.\\]|\b(?:and|or|not|in|is))\s*$")
TESTED = {"caught", "survived", "timeout"}
MARK = {"survived": "SURVIVED", "caught": "caught", "timeout": "caught (timeout)",
        "invalid": "did not compile"}

# exit codes of `run`
EXIT_ALL_CAUGHT = 0   # every planted bug was caught
EXIT_SURVIVED = 1     # some bugs survived
EXIT_TESTS_FAIL = 2   # the tests failed before any bug was planted
EXIT_NOTHING = 3      # nothing was mutated (no changed code, or every mutant was skipped)
EXIT_STOPPED = 130    # stopped early (Ctrl+C or a stop signal)


def _is_keyword_arg(masked: str, pos: int) -> bool:
    """True for the value of `name=True` inside a call: a switch such as
    flush=True or check=False. Flipping it changes logging or error modes,
    almost never a result, so it only adds noise to the report."""
    before = masked[:pos].rstrip()
    if not before.endswith("=") or before.endswith(("==", "!=", "<=", ">=")):
        return False
    return before.count("(") > before.count(")")


def _match_paren(masked: str, open_idx: int) -> int:
    depth = 0
    for j in range(open_idx, len(masked)):
        if masked[j] == "(":
            depth += 1
        elif masked[j] == ")":
            depth -= 1
            if depth == 0:
                return j
    return -1


def _plus_on_string(masked: str, start: int, end: int, kind: str) -> bool:
    """True when the `+` or `+=` at masked[start:end] joins text: `"Fee: " + x`.
    In a typed language that bug does not compile; in Python or JavaScript any
    test that merely runs the line fails on it. Either way it tests nothing."""
    if TEXT_OPERAND.match(masked, end):
        return True
    return kind == "+ -> -" and masked[:start].rstrip().endswith(('"', "'", "`"))


def _starts_statement(prev: str, ext: str) -> bool:
    """False when the line before leaves an expression open (`total = max(`,
    `a +`, a trailing comma or backslash), so this line is only part of it."""
    prev = mask_line(prev, ext).rstrip()
    if not prev:
        return True
    if prev.endswith(":"):  # a Python block or a `case x:` label, not a ternary or object key
        return ext == ".py" or bool(CASE_LABEL.match(prev))
    return not CONTINUES.search(prev) and not BRACELESS.match(prev)


def _remove_call(line: str, masked: str, ext: str, prev: str, nxt: str) -> str | None:
    """The line with its single call statement taken out, or None when the line
    is not one call, uses the value, only logs, or continues an expression."""
    body = masked.strip()
    if ext in SEMICOLON_LANGS:
        if not body.endswith(");"):
            return None
        body = body[:-1]
    else:
        body = body[:-1] if body.endswith(";") else body
        if not body.endswith(")"):
            return None
    m = CALLEE.match(body)
    if not m or m.end() >= len(body) or body[m.end()] != "(":
        return None
    names = [n.strip() for n in re.split(r"\.|->|::|\?\.", m.group(1))]
    if len(names) == 1 and names[0] in NOT_A_CALL:
        return None
    if names[-1].lower() in NOISE_LAST or any(n.lower() in NOISE_ANY for n in names):
        return None
    depth = 0
    for ch in body[m.end():]:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth < 0:
                return None
        elif ch in "=;" and depth == 0:
            return None  # an assignment after a call `f(x).y = 1`, or a second statement
    if depth != 0 or not _starts_statement(prev, ext) or CONTINUED.match(mask_line(nxt, ext)):
        return None
    indent = line[:len(line) - len(line.lstrip())]
    return indent + "pass" if ext == ".py" else indent


def mutants_for_line(line: str, ext: str, prev: str = "", nxt: str = "") -> list[tuple[str, str]]:
    """All single mutations of one source line, strongest first. `prev` and `nxt`
    are the code lines around it, to tell a statement from part of an expression."""
    if not line.strip() or SKIP_LINE.match(line):
        return []
    if "__name__" in line and "__main__" in line:
        return []  # flipping the entry-point guard runs a different program, not a bug
    masked = mask_line(line, ext)
    found: list[tuple[str, str]] = []

    # 1. negate the whole condition (strongest signal)
    if ext == ".py":
        m = PY_COND.match(masked)
        if m:
            head, cond = m.group(1), line[m.start(2):m.end(2)]
            found.append(("negate condition", f"{line[:m.start(2)]}not ({cond}):{line[m.end(0):]}"))
    else:
        m = re.search(r"\b(if|while)\s*\(", masked)
        if m:
            o = masked.index("(", m.start())
            c = _match_paren(masked, o)
            if c > o:
                found.append(("negate condition", line[:o + 1] + "!(" + line[o + 1:c] + ")" + line[c:]))

    # 2. operator swaps
    for kind, pattern, new, exts in REPLACEMENTS:
        if exts is not None and ext not in exts:
            continue
        if ext == ".py" and kind in {"&&->||", "||->&&", "true->false", "false->true", "drop !"}:
            continue
        if kind == "in -> not in" and re.search(r"\bfor\b", masked):
            continue  # `for x not in xs` is no Python
        for m in re.finditer(pattern, masked):
            if kind in BOOL_KINDS and _is_keyword_arg(masked, m.start()):
                continue
            if kind in PLUS_KINDS and any(_plus_on_string(masked, p.start(), p.end(), kind)
                                          for p in re.finditer(pattern, masked)):
                break
            found.append((kind, _sub_at(line, m.start(), m.end(), new)))
            break  # one per operator kind per line

    # 3. return value, unless the value goes on to the next lines (`return dict(`)
    whole = all(masked.count(o) == masked.count(c) for o, c in ("()", "[]", "{}"))
    if whole and ext == ".py":
        m = PY_RETURN.match(masked)
        if m and line[m.start(2):m.end(2)].strip() not in {"None", "True", "False"}:
            found.append(("return None", line[:m.start(2)] + "None" + line[m.end(2):]))
    elif whole and ext in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
        m = JS_RETURN.match(masked)
        if m and line[m.start(2):m.end(2)].strip() not in {"null", "undefined", "true", "false"}:
            found.append(("return null", line[:m.start(2)] + "null" + line[m.end(2):]))

    # 4. a call on its own line, taken out
    removed = _remove_call(line, masked, ext, prev, nxt)
    if removed is not None:
        found.append(("remove call", removed))

    # 5. numbers: n -> n + 1 (0 -> 1, 1 -> 0)
    for m in NUMBER.finditer(masked):
        value = int(line[m.start():m.end()])
        new = "0" if value == 1 else str(value + 1)
        found.append((f"{value} -> {new}", _sub_at(line, m.start(), m.end(), new)))
        break

    # drop duplicates and no-ops, keep order
    seen, unique = {line}, []
    for kind, new_line in found:
        if new_line not in seen:
            seen.add(new_line)
            unique.append((kind, new_line))
    return unique


def split_lines(text: str) -> list[str]:
    """The lines of `text` as git numbers them: only \\n ends a line (a trailing
    \\r is dropped). str.splitlines() would also split on \\f, \\v, \\x1c-\\x1e,
    \\x85, U+2028/2029 and a lone \\r, and every later line number would drift."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()  # the text ends with \n (or is empty)
    return [line[:-1] if line.endswith("\r") else line for line in lines]


# Before Python 3.12 every string literal is one STRING token. From 3.12 an
# f-string (3.14: also a t-string) is a run of tokens from *_START to *_END,
# with the code of its {fields} in between.
STRING_START = {getattr(tokenize, n) for n in ("FSTRING_START", "TSTRING_START") if hasattr(tokenize, n)}
STRING_END = {getattr(tokenize, n) for n in ("FSTRING_END", "TSTRING_END") if hasattr(tokenize, n)}
STATEMENT_EDGE = {tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}


def python_text_lines(text: str) -> set[int] | None:
    """Lines inside Python string literals that are text, not code: every line
    of a string that is a statement by itself (a docstring or a bare string),
    and the lines after the first of any other string that spans lines.
    None when the file does not tokenize (a syntax error, a bad indent)."""
    try:
        tokens = [t for t in tokenize.generate_tokens(io.StringIO(text).readline)
                  if t.type not in (tokenize.COMMENT, tokenize.NL)]
    except Exception:  # TokenError, SyntaxError, a surrogate the 3.12+ tokenizer cannot encode ...
        return None
    # one item per string literal: range(first row, last row + 1); other tokens stay as they are
    items: list = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t.type == tokenize.STRING:
            items.append(range(t.start[0], t.end[0] + 1))
        elif t.type in STRING_START:  # f-string: find its matching end
            depth, j = 0, i
            while j < len(tokens):
                depth += (tokens[j].type in STRING_START) - (tokens[j].type in STRING_END)
                if depth == 0:
                    break
                j += 1
            items.append(range(t.start[0], tokens[min(j, len(tokens) - 1)].end[0] + 1))
            i = j
        else:
            items.append(t)
        i += 1
    text_lines: set[int] = set()
    i = 0
    while i < len(items):
        if not isinstance(items[i], range):
            i += 1
            continue
        j = i
        while j < len(items) and isinstance(items[j], range):
            j += 1  # "a" "b" next to each other are one string
        before = items[i - 1] if i else None
        after = items[j] if j < len(items) else None
        alone = ((before is None or before.type in STATEMENT_EDGE)
                 and (after is None or after.type in STATEMENT_EDGE or after.string == ";"))
        for rows in items[i:j]:
            text_lines.update(rows if alone else rows[1:])
        i = j
    return text_lines


def code_lines(text: str, ext: str) -> list[int]:
    """1-based numbers of lines that hold code (not docstrings or text)."""
    lines = split_lines(text)
    if ext == ".py":
        text_lines = python_text_lines(text)
        if text_lines is not None:
            return [no for no in range(1, len(lines) + 1) if no not in text_lines]
    # no tokenizer (other languages, or Python that does not tokenize):
    # skip lines that look like docstrings or block comments
    result = []
    in_doc = ""
    for no, line in enumerate(lines, 1):
        s = line.strip()
        if ext == ".py":
            if in_doc:
                if in_doc in s:
                    in_doc = ""
                continue
            for q in ('"""', "'''"):
                if s.startswith(q) or re.match(r"^[rbuRBU]{0,2}" + q, s):
                    if s.count(q) == 1:
                        in_doc = q
                    break
            else:
                result.append(no)
            continue
        if in_doc:
            if "*/" in s:
                in_doc = ""
            continue
        if s.startswith("/*") and "*/" not in s:
            in_doc = "*/"
            continue
        result.append(no)
    return result


# --------------------------------------------------------------------------
# Which lines to mutate

def run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    # paths come out unquoted and as UTF-8 (git's own encoding for them);
    # surrogateescape keeps names that are not valid UTF-8 usable as paths
    return subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", errors="surrogateescape")


def git(args: list[str], cwd: Path) -> str:
    r = run_git(args, cwd)
    if r.returncode != 0:
        raise SystemExit(f"test-teeth: git {' '.join(args)} failed:\n{r.stderr.strip()}")
    return r.stdout


def git_names(args: list[str], cwd: Path) -> list[str]:
    """Run a git command that takes -z and return the NUL-separated names."""
    return [n for n in git(args, cwd).split("\0") if n]


def is_source(path: str, include_tests: bool) -> bool:
    p = path.replace("\\", "/")
    if Path(p).suffix.lower() not in SOURCE_EXT:
        return False
    if STATE_DIR in p.split("/"):
        return False
    return include_tests or not TEST_PATH.search(p)


def whole_files(root: Path, names: list[str], include_tests: bool) -> dict[str, set[int]]:
    targets: dict[str, set[int]] = {}
    for name in names:
        if is_source(name, include_tests) and (root / name).is_file():
            text = read_text(root / name)
            targets[name] = set(range(1, text.count("\n") + 2))
    return targets


def changed_lines(root: Path, base: str, include_tests: bool) -> dict[str, set[int]]:
    untracked = git_names(["ls-files", "-z", "--others", "--exclude-standard"], root)
    has_base = run_git(["rev-parse", "--verify", "--quiet", base + "^{commit}"], root).returncode == 0
    if not has_base:
        if base != "HEAD":
            raise SystemExit(f"test-teeth: git does not know '{base}' (from --base)")
        # a repository without commits yet: every file is new
        tracked = git_names(["ls-files", "-z"], root)
        return whole_files(root, tracked + untracked, include_tests)
    since = base
    if base != "HEAD":
        # `--base main` means what this branch changed, not what main did since
        fork = run_git(["merge-base", base, "HEAD"], root)
        if fork.returncode == 0 and fork.stdout.strip():
            since = fork.stdout.strip()
    # fixed prefixes and no textconv/external diff/inter-hunk context, whatever
    # the user's git config says, so the output below always parses the same way
    diff = git(["diff", "-U0", "--inter-hunk-context=0", "--no-color", "--no-ext-diff", "--no-textconv",
                "--src-prefix=a/", "--dst-prefix=b/", since, "--"], root)
    targets = parse_diff(diff, include_tests)
    targets.update(whole_files(root, untracked, include_tests))
    return targets


HUNK = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
C_ESCAPES = {ord("a"): 7, ord("b"): 8, ord("t"): 9, ord("n"): 10, ord("v"): 11, ord("f"): 12,
             ord("r"): 13, ord('"'): 34, ord("\\"): 92}


def c_unquote(text: str) -> str:
    """Undo git's C-style quoting of a path (the part between the quotes).
    Octal escapes are raw bytes of the UTF-8 name."""
    raw = text.encode("utf-8", "surrogateescape")
    out = bytearray()
    i = 0
    while i < len(raw):
        if raw[i] == 92 and i + 1 < len(raw):  # backslash
            j = i + 1
            while j < len(raw) and j < i + 4 and 48 <= raw[j] <= 55:  # up to 3 octal digits
                j += 1
            if j > i + 1:
                out.append(int(raw[i + 1:j], 8) & 0xFF)
                i = j
                continue
            if raw[i + 1] in C_ESCAPES:
                out.append(C_ESCAPES[raw[i + 1]])
                i += 2
                continue
        out.append(raw[i])
        i += 1
    return out.decode("utf-8", "surrogateescape")


def diff_path(header: str) -> str | None:
    """The file name from the text after `+++ `, or None for /dev/null."""
    if header.endswith("\t"):  # git adds a tab after a name that holds a space
        header = header[:-1]
    if len(header) >= 2 and header[0] == header[-1] == '"':
        header = c_unquote(header[1:-1])  # names with ", \\ or control characters
    if header == "/dev/null":
        return None
    return header[2:] if header.startswith("b/") else header


def parse_diff(diff: str, include_tests: bool) -> dict[str, set[int]]:
    """Changed line numbers per source file from `git diff -U0` output."""
    targets: dict[str, set[int]] = {}
    current, in_header = None, False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            current, in_header = None, True
        elif in_header and line.startswith("+++ "):
            name = diff_path(line[4:])
            current = name if name and is_source(name, include_tests) else None
        elif line.startswith("@@"):
            in_header = False
            m = HUNK.match(line)
            if m and current:
                start, count = int(m.group(1)), int(m.group(2) or 1)
                targets.setdefault(current, set()).update(range(start, start + count))
    return targets


def read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="surrogateescape")


def collect(root: Path, targets: dict[str, set[int] | None], per_line: int, limit: int) -> list[Mutant]:
    out: list[Mutant] = []
    for rel in sorted(targets):
        path = root / rel
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        text = read_text(path)
        lines = split_lines(text)
        wanted = targets[rel]
        for no in code_lines(text, ext):
            if wanted is not None and no not in wanted:
                continue
            def code(i: int) -> bool:
                return bool(mask_line(lines[i], ext).strip()) and not lines[i].lstrip().startswith(("/*", "*"))
            prev = next((lines[i] for i in range(no - 2, -1, -1) if code(i)), "")
            nxt = next((lines[i] for i in range(no, len(lines)) if code(i)), "")
            for kind, new_line in mutants_for_line(lines[no - 1], ext, prev, nxt)[:per_line]:
                out.append(Mutant(rel.replace("\\", "/"), no, kind, lines[no - 1], new_line))
    if limit and len(out) > limit:
        step = len(out) / limit
        out = [out[int(i * step)] for i in range(limit)]
    return out


def apply(text: str, mutant: Mutant) -> str | None:
    """`text` with the mutant's line replaced, or None when that line no longer
    holds exactly the code the mutant was made from (the file changed)."""
    parts = text.split("\n")  # lines as split_lines() numbers them; endings kept below
    if not 1 <= mutant.line <= len(parts):
        return None
    old = parts[mutant.line - 1]
    content = old[:-1] if old.endswith("\r") else old
    if content != mutant.before:
        return None
    parts[mutant.line - 1] = mutant.after + old[len(content):]
    return "\n".join(parts)


# --------------------------------------------------------------------------
# Running

def kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        proc.kill()


def wait(proc: subprocess.Popen, timeout: float) -> int | None:
    """The exit code, or None after `timeout` seconds. Polls in short sleeps
    instead of calling proc.wait(timeout): on Windows one long wait cannot be
    interrupted, and before Python 3.12 a Ctrl+C that lands inside
    Popen.wait(timeout) can turn into a wait with no end (a negative timeout
    reaches WaitForSingleObject as INFINITE), so Ctrl+C would only be seen
    once the tests end by themselves."""
    deadline = time.perf_counter() + timeout
    while True:
        code = proc.poll()
        if code is not None:
            return code
        left = deadline - time.perf_counter()
        if left <= 0:
            return None
        time.sleep(min(left, 0.05))


def run_cmd(cmd: str, cwd: Path, timeout: float, source: str | None = None,
            probe: dict | None = None) -> tuple[str, float]:
    """Run the tests once: survived (passed), caught (failed), timeout, or invalid
    when they failed because the build broke and `source` is named in the errors.
    `probe` gets "build_error": whether the output shows build errors at all."""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPYCACHEPREFIX"] = tempfile.mkdtemp(prefix="teeth-pyc-")
    kw = {"start_new_session": True} if os.name != "nt" else {}
    start = time.perf_counter()
    log = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, shell=True, env=env, stdout=log,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
        try:
            code = wait(proc, timeout)
        except BaseException:
            # Ctrl+C or a stop signal: in its own session the test process does
            # not get it, and it must not keep running on code that is put back
            kill_tree(proc)
            proc.wait()
            raise
        if code is None:
            kill_tree(proc)
            proc.wait()
        seconds = time.perf_counter() - start
        status = "timeout" if code is None else "survived" if code == 0 else "caught"
        if probe is not None or (status == "caught" and source):
            output = read_output(log)
            if probe is not None:
                probe["build_error"] = bool(COMPILE_ERROR.search(output))
            if status == "caught" and source and build_failed(output, source):
                status = "invalid"
    finally:
        log.close()
        shutil.rmtree(env["PYTHONPYCACHEPREFIX"], ignore_errors=True)
    return status, seconds


def build_failed(output: str, source: str) -> bool:
    """True when the output shows a compiler or build error and names the file."""
    return bool(COMPILE_ERROR.search(output)) and Path(source).name in output


def read_output(log) -> str:
    size = log.seek(0, os.SEEK_END)
    log.seek(0)
    data = log.read(OUTPUT_LIMIT)
    if size > OUTPUT_LIMIT:  # a build error is near the start, a summary near the end
        log.seek(size - OUTPUT_LIMIT // 2)
        data = data[:OUTPUT_LIMIT // 2] + b"\n" + log.read()
    return data.decode("utf-8", errors="replace")


def parses(text: str, name: str) -> bool:
    try:
        with warnings.catch_warnings():  # 3.12+ warns about every "\d" on each compile
            warnings.simplefilter("ignore")
            compile(text.removeprefix("\ufeff"), name, "exec", dont_inherit=True)
    except (SyntaxError, ValueError, UnicodeError, RecursionError, MemoryError):
        return False
    return True


def stop_on_signals() -> dict:
    """Make SIGTERM, SIGHUP and (Windows) SIGBREAK stop a run the way Ctrl+C
    does, so the planted bug is taken out before teeth exits. A signal that is
    ignored (nohup) stays ignored. Returns the old handlers to put back."""
    def stop(signum, frame):
        raise KeyboardInterrupt
    old = {}
    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            if signal.getsignal(sig) != signal.SIG_IGN:
                old[sig] = signal.signal(sig, stop)
        except (ValueError, OSError):  # not the main thread
            pass
    return old


def restore_signals(old: dict) -> None:
    for sig, handler in old.items():
        try:
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
        except (ValueError, OSError, TypeError):
            pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_source(path: Path, data: bytes) -> None:
    """Write a source file. For Python, also drop its __pycache__/<stem>.*.pyc:
    a test command run with `python -E` or `-I` ignores PYTHONPYCACHEPREFIX and
    writes them there, and a same-size version written in the same second
    would otherwise keep loading the old (possibly mutated) bytecode."""
    path.write_bytes(data)
    if path.suffix.lower() != ".py":
        return
    cache = path.parent / "__pycache__"
    prefix = path.stem + "."
    try:
        names = os.listdir(cache)
    except OSError:
        return
    for name in names:
        if name.startswith(prefix) and name.endswith(".pyc"):
            try:
                (cache / name).unlink()
            except OSError:
                pass


class Journal:
    """Remembers the original of the file being mutated, so a killed run can
    be undone. Undo only happens while the file still holds the planted bug:
    a file someone edited since then is never overwritten."""

    def __init__(self, root: Path):
        self.root = root
        self.dir = root / STATE_DIR
        self.file = self.dir / "journal.json"

    def save(self, rel: str, original: bytes, mutated: bytes) -> None:
        self.dir.mkdir(exist_ok=True)
        (self.dir / ".gitignore").write_text("*\n")
        backup = self.dir / (hashlib.sha1(rel.encode("utf-8", "surrogateescape")).hexdigest() + ".orig")
        backup.write_bytes(original)
        self.file.write_text(json.dumps({"path": rel, "backup": backup.name,
                                         "original": sha256(original), "mutated": sha256(mutated)}))

    def clear(self) -> None:
        if self.file.exists():
            entry = json.loads(self.file.read_text())
            (self.dir / entry["backup"]).unlink(missing_ok=True)
            self.file.unlink()

    def tidy(self) -> None:
        """Remove the state folder unless it still holds a kept backup."""
        if self.dir.exists() and not self.file.exists() and not any(self.dir.glob("*.orig")):
            shutil.rmtree(self.dir, ignore_errors=True)

    def put_back(self) -> tuple[str, str, str]:
        """Take the planted bug out of the file named in the journal. This is
        the one place that decides whether a file may be written: after every
        mutant, after Ctrl+C, and in `restore` after a killed run.

        The original goes back only while the file holds exactly the bytes
        teeth wrote (or is empty, from a write killed half way). A file that
        already holds its original is left as it is. Any other content is
        someone's edit: it is left alone and the original is kept as
        .test-teeth/<hash>-<time>.orig.

        Returns (outcome, file, kept backup): outcome is "restored", "clean",
        "kept", or "" when nothing was planted."""
        if not self.file.exists():
            return "", "", ""
        entry = json.loads(self.file.read_text())
        rel = entry["path"]
        path, backup = self.root / rel, self.dir / entry["backup"]
        current = path.read_bytes() if path.is_file() else None
        if current is not None and (current == b"" or sha256(current) == entry["mutated"]):
            write_source(path, backup.read_bytes())
            self.clear()
            return "restored", rel, ""
        if current is not None and sha256(current) == entry["original"]:
            self.clear()
            return "clean", rel, ""
        stamp, n = int(time.time()), 0
        kept = backup.with_name(f"{backup.stem}-{stamp}.orig")
        while kept.exists():
            n += 1
            kept = backup.with_name(f"{backup.stem}-{stamp}-{n}.orig")
        backup.rename(kept)
        self.file.unlink()
        return "kept", rel, kept.relative_to(self.root).as_posix()

    def restore(self) -> str | None:
        """Undo a killed run. Returns a message, or None if there was nothing to undo."""
        outcome, rel, kept = self.put_back()
        self.tidy()
        if outcome == "restored":
            return f"restored {rel} from an earlier run that was killed"
        if outcome == "kept":
            return (f"{rel} changed since the run that was killed, so it was left alone. "
                    f"Its content from before that run is in {kept}")
        return None


def find_root(start: Path) -> Path:
    try:
        r = run_git(["rev-parse", "--show-toplevel"], start)
    except OSError:  # git is not installed
        return start
    top = r.stdout.rstrip("\r\n")
    return Path(top) if r.returncode == 0 and top else start


def build_targets(args, root: Path, cwd: Path) -> dict[str, set[int] | None]:
    if args.files:
        targets: dict[str, set[int] | None] = {}
        for f in args.files:
            p = (cwd / f).resolve()
            if not p.is_file():
                raise SystemExit(f"test-teeth: no such file: {f}")
            targets[str(p.relative_to(root)).replace("\\", "/")] = None
        return targets
    if not (root / ".git").exists():
        raise SystemExit("test-teeth: not a git repository - pass --files to choose what to mutate")
    return changed_lines(root, args.base, args.include_tests)


def report(mutants: list[Mutant], cmd: str, baseline: float, as_json: Path | None,
           stopped: bool = False) -> int:
    """Print the summary and return the exit code (see EXIT_*)."""
    tested = [m for m in mutants if m.status in TESTED]
    caught = [m for m in tested if m.status in {"caught", "timeout"}]
    survived = [m for m in tested if m.status == "survived"]
    skipped = [m for m in mutants if m.status == "skipped"]
    invalid = [m for m in mutants if m.status == "invalid"]
    files = len({m.path for m in tested})
    lines = len({(m.path, m.line) for m in tested})
    score = round(100 * len(caught) / len(tested)) if tested else None
    print(f"\ntest-teeth: {len(tested)} mutants on {lines} lines in {files} files · "
          f"tests: {cmd} (baseline {baseline:.1f}s)")
    timeouts = sum(m.status == "timeout" for m in tested)
    extra = f" ({timeouts} by timeout)" if timeouts else ""
    print(f"caught {len(caught)}{extra} · survived {len(survived)} · "
          + (f"score {score}%" if tested else "no score"))
    if skipped:
        why = dict.fromkeys(f"{m.path}: {m.reason}" for m in skipped)
        print(f"skipped {len(skipped)}, not counted ({'; '.join(why)})")
    if invalid:
        print(f"didn't compile {len(invalid)}, not counted")
    if survived:
        print("\nSURVIVED - the tests still pass with these bugs planted:")
        for m in survived:
            print(f"  {m.short()}  [{m.kind}]")
            print(f"      - {m.before.strip()}")
            print(f"      + {shown_after(m)}")
    elif not tested and not stopped:
        print("No planted bug could be tested, so this run says nothing about the tests.")
    elif not stopped:
        print("Every planted bug was caught. These tests have teeth.")
    if as_json:
        # ensure_ascii: a source that is not UTF-8 leaves surrogates in the lines
        as_json.write_text(json.dumps({"command": cmd, "score": score, "mutants": [asdict(m) for m in mutants]},
                                      indent=2), encoding="utf-8")
    if stopped:
        return EXIT_STOPPED
    if not tested:
        return EXIT_NOTHING
    return EXIT_SURVIVED if survived else EXIT_ALL_CAUGHT


def shown_after(m: Mutant) -> str:
    return "(removed)" if m.kind == "remove call" else m.after.strip()


def put_back(journal: Journal, m: Mutant | None) -> str:
    """Take the planted bug out again (see Journal.put_back). When the file was
    edited meanwhile and had to be left as it is, say so and return its name."""
    outcome, rel, kept = journal.put_back()
    if outcome != "kept":
        return ""
    print(f"test-teeth: {rel} changed while a bug was planted in it, so it was left as it is.")
    if m is not None:
        if m.status in TESTED:  # the tests may have seen the edit instead of the bug
            m.status = "skipped"
        m.reason = f"the file changed while its tests ran; the original is in {kept}"
        print(f"  It may still hold the planted bug on line {m.line}:  {m.after.strip()}")
    print(f"  Its content from before the run is in {kept}", flush=True)
    return rel


def cmd_run(args) -> int:
    cwd = Path.cwd()
    root = find_root(cwd)
    journal = Journal(root)
    note = journal.restore()
    if note:
        print(f"test-teeth: {note}")
    targets = build_targets(args, root, cwd)
    mutants = collect(root, targets, args.per_line, args.max)
    if not mutants:
        print("test-teeth: nothing to mutate (no changed source lines). "
              "Use --base <branch> or --files <file> to choose code.")
        return EXIT_NOTHING
    # what each file held when the run started: a file that differs from this
    # later was edited by someone else, and teeth stops touching it
    snapshot = {m.path: (root / m.path).read_bytes() for m in mutants}
    old_handlers = stop_on_signals()
    try:
        return run_mutants(args, root, cwd, journal, mutants, snapshot)
    finally:
        restore_signals(old_handlers)


def run_mutants(args, root: Path, cwd: Path, journal: Journal, mutants: list[Mutant],
                snapshot: dict[str, bytes]) -> int:
    print(f"test-teeth: baseline run of `{args.cmd}` ...", flush=True)
    try:
        probe: dict = {}
        status, baseline = run_cmd(args.cmd, cwd, timeout=args.baseline_timeout, probe=probe)
    except KeyboardInterrupt:
        print("\ntest-teeth: stopped during the baseline run, before any bug was planted.")
        return EXIT_STOPPED
    if status != "survived":
        print(f"test-teeth: the test command must pass before planting bugs "
              f"({ {'timeout': 'timed out', 'invalid': 'it did not compile'}.get(status, 'it failed') }). "
              f"Fix the tests first.")
        return EXIT_TESTS_FAIL
    timeout = args.timeout or max(10.0, baseline * 3 + 5)
    print(f"test-teeth: {len(mutants)} mutants, ~{len(mutants) * baseline:.0f}s "
          f"(timeout {timeout:.0f}s each)", flush=True)

    interrupted = False
    planted: Mutant | None = None
    left_alone: list[str] = []
    # output that shows build errors when nothing is broken can't tell a broken build
    read_builds = not probe.get("build_error")
    try:
        # a Python file this Python cannot parse (newer syntax) says nothing about its mutants
        judge_syntax = {rel: rel.endswith(".py") and parses(data.decode("utf-8", errors="surrogateescape"), rel)
                        for rel, data in snapshot.items()}
        for i, m in enumerate(mutants, 1):
            path = root / m.path
            original = snapshot[m.path]
            text = None
            if (path.read_bytes() if path.is_file() else None) != original:
                m.reason = "the file changed during the run"
            else:
                text = apply(original.decode("utf-8", errors="surrogateescape"), m)
                if text is None:
                    m.reason = f"line {m.line} changed before the run"
            if text is None:
                m.status = "skipped"
            elif judge_syntax[m.path] and not parses(text, m.path):
                m.status = "invalid"
            else:
                mutated = text.encode("utf-8", errors="surrogateescape")
                journal.save(m.path, original, mutated)
                planted = m
                try:
                    write_source(path, mutated)
                    source = m.path if read_builds and not judge_syntax[m.path] else None
                    m.status, m.seconds = run_cmd(args.cmd, cwd, timeout, source=source)
                finally:
                    left_alone.append(put_back(journal, planted))
                    planted = None
            mark = f"skipped: {m.reason}" if m.status == "skipped" else MARK[m.status]
            print(f"  [{i}/{len(mutants)}] {m.short():<28} {m.kind:<16} {mark}", flush=True)
    except KeyboardInterrupt:
        interrupted = True
    finally:
        left_alone.append(put_back(journal, planted))  # Ctrl+C landed while a bug was in or going out
        journal.tidy()
    done = [m for m in mutants if m.status]
    if interrupted:
        left = sorted({rel for rel in left_alone if rel})
        print(f"\ntest-teeth: stopped early ({len(done)} of {len(mutants)} mutants done); every file is restored"
              + (f" except {', '.join(left)}, which changed during the run (see above)." if left else "."))
    return report(done, args.cmd, baseline, Path(args.json) if args.json else None, stopped=interrupted)


def cmd_list(args) -> int:
    cwd = Path.cwd()
    root = find_root(cwd)
    mutants = collect(root, build_targets(args, root, cwd), args.per_line, args.max)
    for m in mutants:
        print(f"{m.short():<28} {m.kind:<16} {m.before.strip()}  ->  {shown_after(m)}")
    print(f"{len(mutants)} mutants")
    return 0


def cmd_restore(_args) -> int:
    note = Journal(find_root(Path.cwd())).restore()
    print(f"test-teeth: {note}" if note else "test-teeth: nothing to restore")
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="teeth.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)

    def targets(sp):
        sp.add_argument("--base", default="HEAD", help="mutate lines changed since this git ref; for a branch, "
                        "since this branch left it (default HEAD: uncommitted changes)")
        sp.add_argument("--files", nargs="+", help="mutate every code line of these files instead")
        sp.add_argument("--include-tests", action="store_true", help="also mutate test files")
        sp.add_argument("--per-line", type=int, default=3, help="mutants per line (default 3)")
        sp.add_argument("--max", type=int, default=40, help="most mutants per run (default 40, 0 = all)")

    run = sub.add_parser("run", help="plant bugs and run the tests")
    run.add_argument("--cmd", required=True, help='test command, e.g. "pytest -q" or "npm test"')
    targets(run)
    run.add_argument("--timeout", type=float, default=0, help="seconds per mutant (default 3x baseline + 5)")
    run.add_argument("--baseline-timeout", type=float, default=600)
    run.add_argument("--json", help="also write a JSON report here")
    run.set_defaults(func=cmd_run)

    lst = sub.add_parser("list", help="show the mutants without running anything")
    targets(lst)
    lst.set_defaults(func=cmd_list)

    sub.add_parser("restore", help="put back files left mutated by a killed run").set_defaults(func=cmd_restore)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
