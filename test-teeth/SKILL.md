---
name: test-teeth
description: Use when you have written or changed code and its tests and the tests pass, before you report the work as done, even if the user did not ask about test quality. Also use when asked whether tests are good, strong or meaningful, whether they would catch a bug, or for mutation testing. Works for any language whose tests run from one shell command (pytest, npm test, vitest, jest, go test, cargo test, mvn test, gradle test, dotnet test).
---

# Test Teeth

A passing test proves nothing until you have seen it fail. Tests written in the same breath as the code tend to check the cases the author was already thinking of. Boundaries (`>= 18` against `> 18`), defaults, zero, and the branch nobody called stay untested, and the suite keeps passing after those lines break.

`scripts/teeth.py` (in this skill's folder) checks this directly. It plants one small bug at a time in the lines you changed (`>=` becomes `>`, `and` becomes `or`, `return x` becomes `return None`, `50` becomes `51`, a line like `cart.add(item)` disappears), runs the test command, and restores the file. A bug that leaves the tests passing **survived**, and each survivor points at a line your tests do not really check.

## When to run it

- You wrote or changed code and tests in this task, the tests pass, and you are about to say you are done. Run it then, unasked.
- The user asks whether the tests are good, or asks for mutation testing.

Skip it if there is no test command, the change has no logic (docs, config, renames), or the tests fail. Make them pass first.

## 1. Pick the test command

Use the narrowest command that runs the tests for the changed code, because it runs once per planted bug. Examples: `pytest tests/test_cart.py -q`, `npx vitest run src/cart.test.ts`, `go test ./cart`, `cargo test cart`, `mvn -q test -Dtest=CartTest`. Run it once yourself and confirm it passes.

## 2. Run

From the repository:

```bash
python "<this skill's folder>/scripts/teeth.py" run --cmd "<test command>"
```

It needs Python 3.10 or newer and nothing else. Use `python3` where `python` is missing.

- **What gets mutated:** by default, lines changed since `HEAD` (staged, unstaged and new files; test files are skipped). Use `--base main` for everything on the branch, or `--files src/a.py src/b.py` for whole files outside git or already committed.
- **How long it takes:** about (number of bugs) × (test time). It plants at most 40 per run, spread evenly. Give the command a long enough timeout, or narrow it with `--files`.
- **Exit codes:** `0` means every planted bug was caught, `1` means some survived, `2` means the tests failed before any bug was planted, `3` means no bug could be tested (no changed code lines, every bug was skipped because its file changed during the run, or none of them compiled), and `130` means the run was stopped early (Ctrl+C or a stop signal) and the report covers only the bugs that ran. With `3` or `130` there is no score to report.
- **`didn't compile N, not counted`:** a bug that stops the build fails it whether or not any test looks at that line, so it is left out of the score. Nothing to do about those.
- Every file is restored after each bug, even on Ctrl+C or a stop signal. If the process was killed, run `teeth.py restore`. A file is only put back while it still holds the planted bug. A file edited during the run, or since a killed run, is left alone: its remaining bugs are skipped, and teeth prints where the old copy is (under `.test-teeth/`). Still, do not edit files or start a second run in the same repository while a run is going.

## 3. Deal with every survivor

For each `SURVIVED` entry, decide which kind it is.

**A real gap.** Some input gives a different result with the bug. Write a test that passes on the original code and would fail with that bug:

- Pick the input that sits exactly where the bug changes behavior: the boundary value itself and its neighbor (for `age >= 18`, test 17 and 18), zero, the default (call it without the argument), or the other side of the condition.
- Assert the exact expected value or the exact exception. `> 0`, truthiness or "did not raise" usually still pass with the bug.
- For a `remove call` survivor, assert what the call does: the item is in the cart afterwards, the record was saved, the callback got the right arguments. A test that only checks the return value lets the call disappear.

**Equivalent.** No input can tell the two versions apart. For example, `n <= 0` against `n < 0` when both paths return 0 for `n = 0`, or `x * 1` against `x / 1`. Do not write a test for it. Name it in the report with a one-line reason. If you are unsure, try to write the distinguishing test. If no input works, it is equivalent.

Never change the code under test, and never loosen a test, to make a survivor go away. If a survivor reveals a real bug in the code, such as a boundary that rejects a valid value, tell the user instead of quietly picking a side.

## 4. Run again, then report

Rerun step 2 until every survivor is either caught or explained as equivalent. Then report in the user's language, like this:

```
Test teeth: 18/23 → 22/23 caught (no real gaps left)
- Added test_free_shipping_starts_at_50: catches cart.py:12 `total >= 50` → `> 50`
- Added test_page_size_defaults_to_20: catches search.py:4 `per_page=20` → `21`
- Added test_empty_query_raises: catches search.py:9 `if not query` → `if query`
- Added test_add_keeps_the_item: catches cart.py:20 `self.items.append(item)` removed
- Equivalent: units.py:30 `* 1` → `/ 1` gives the same number
```

## Common mistakes

| Mistake | Instead |
|---|---|
| Saying "all tests pass" as proof the tests are good | Run teeth and report caught / total |
| Testing the middle of a range (`ticket_price(30)`) | Test both sides of each boundary (`6` and `7`) |
| Passing the default explicitly in every test | One test calls without the argument |
| Calling a survivor "equivalent" without trying an input | Try the boundary input first |
| Editing the source by hand to check a test fails | Let teeth plant and restore the bug |
| Running the whole slow suite for every bug | Pass the one test file that covers the change |
