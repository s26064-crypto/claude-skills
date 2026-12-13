# Claude Skills

[한국어](README.md) | English

[![test](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml/badge.svg)](https://github.com/s26064-crypto/claude-skills/actions/workflows/test.yml)

A collection of skills for Claude Code.

| Skill | What it does |
|---|---|
| [test-teeth](test-teeth/) | Plants small bugs in the code you just changed and checks that your tests catch them, then fills the gaps |
| [video-watcher](video-watcher/) | Skims a video file and rewinds where needed, the way a person watches it, and lines up screen changes, speech and sounds on one timeline |

## test-teeth

**Your tests pass. Would they fail if the code were wrong?**

When Claude writes the code and its tests together, the tests tend to check the cases it was already thinking of. Boundaries (`>= 18` or `> 18`?), defaults, zero and the branch nobody called stay untested, and the suite keeps passing after those lines break.

test-teeth checks this the direct way. It plants one small bug at a time in the lines you just changed (`>=` becomes `>`, `&&` becomes `||`, `return x` becomes `return null`, `12` becomes `13`, a line like `cart.add(item);` disappears), runs your tests, and puts the line back. A bug the tests don't notice **survived**, and it points at the exact line your tests don't really check. Claude then writes the test that catches it, or explains in one line why that change can't matter, and runs it again.

```
$ python test-teeth/scripts/teeth.py run --cmd "node --test"
test-teeth: 15 mutants on 7 lines in 1 files · tests: node --test (baseline 0.1s)
caught 5 · survived 10 · score 33%

SURVIVED - the tests still pass with these bugs planted:
  price.js:6  [boundary <=]
      - if (age <= 6) {
      + if (age < 6) {
  price.js:10  [&&->||]
      - if (isStudent && age < 26) {
      + if (isStudent || age < 26) {
  price.js:11  [-= -> +=]
      - price -= 4;
      + price += 4;
  ...
```

- **Only what you changed:** it mutates the lines in your `git diff` (or `--base main`, or `--files`), so a run takes seconds to minutes, not hours.
- **Any language with a test command:** `pytest`, `npm test`, `vitest`, `go test ./...`, `cargo test`, `mvn test`, `dotnet test`, or a plain `javac && java`. The rules are plain text rules, so they cover Python, JavaScript/TypeScript, Java, Kotlin, Go, Rust, C#, C/C++, Ruby, PHP, Swift and Dart. Python, JavaScript and Java are tested here.
- **Nothing to install:** one Python file, standard library only.
- **Only bugs a test could catch count:** a bug that stops the build (in Java `"Fee: " + x` becoming `"Fee: " - x`) fails it whether or not any test looks at that line, so it is listed as `didn't compile` and left out of the score. Python bugs are checked before they run; for javac, Maven, Gradle, Kotlin, TypeScript, Go, Rust, C#, C/C++, Swift and Dart, teeth reads the build errors in the output.
- **Safe:** each file is restored right after each bug, even on Ctrl+C. If the process is killed, `teeth.py restore` puts the originals back, but never over a file someone has edited since. A test run that hangs on a bug counts as caught, and its whole process tree is stopped.

### Does it help?

Same loose request to Claude Sonnet, run twice without the skill and twice with it: *"add a `retry` decorator with exponential backoff (capped), configurable attempts and exception types, and an on_retry callback, with tests that don't sleep."* Every result was then scored with the same full run (all mutants, 3 per line).

| | Without the skill | With the skill |
|---|---|---|
| Bugs caught | 20/23 (87%), 18/20 (90%) | 18/18 (100%), 18/18 (100%) |
| Tests written | 12, 11 | 17, 19 |
| Missed | the default of 3 attempts; `attempts < 1` → `<= 1` (one attempt rejected); `base_delay < 0` → `<= 0` (zero delay rejected) | nothing |

With the skill, both runs picked it up on their own from its description, tested the boundaries and defaults, ran test-teeth, and reported the score.

It also works the other way round: test-teeth's own tests were written by Claude Opus, and its first run on itself found 13 of 40 bugs surviving. 8 of them were real holes. For example, no test checked that a hung test's child process is really stopped on Windows. Those tests are in the suite now. A second run caught 34 of 40. Of the 6 left, 4 can't change what the program does, and the other 2 were small holes that are tested now too. Trying it on a fresh Java project also turned up a real bug: in a repository with no commits yet, it stopped with a git error. That is fixed and tested too. The next version, which added removed calls and builds that fail, went through the same check: 32 of 40 caught. Of the 8 left, 3 can't change any result and 5 were small holes, which are tested now.

To be fair about it: when a task spells out every rule (a late-fee function with each threshold listed), Sonnet already wrote tests that caught every real bug without the skill. The skill matters most when the request is loose and the code makes its own choices.

### Install

Copy the `test-teeth` folder to one of these places:

- For all projects: `~/.claude/skills/test-teeth/`
- For one project: `<project>/.claude/skills/test-teeth/`

All you need is Python 3.10 or newer and git. Every push is tested on Windows, Mac and Linux with Python 3.10 and 3.14.

### Use

Claude runs it by itself after writing code and tests, before saying it's done. You can also ask:

```
Check that these tests would actually catch bugs
Run mutation testing on what I just changed
```

Or run it yourself:

```
python test-teeth/scripts/teeth.py run --cmd "pytest -q"             # uncommitted changes
python test-teeth/scripts/teeth.py run --cmd "npm test" --base main  # the whole branch
python test-teeth/scripts/teeth.py list --files src/cart.py          # show the bugs it would plant
```

Exit code `0` means every bug was caught, `1` means some survived, `2` means the tests failed before any bug was planted, `3` means no bug could be tested (nothing changed, or none of them compiled), and `130` means the run was stopped early (Ctrl+C).

### Compared with mutmut, Stryker and PIT

Those are full mutation-testing frameworks, one per language. They parse the code into syntax trees, run over the whole project, and need some setup, and they are more precise than this. test-teeth uses line-based text rules and only touches the lines you just changed, with no setup. It is meant to finish within a few minutes, inside Claude's normal work loop. If you already run one of those in CI, keep it.

### Tests

```
python -m pip install pytest
python -m pytest test-teeth/tests
```

`test-teeth/evals/` has the retry request above as an eval in skill-creator format, so the comparison can be run again.

## video-watcher

Claude can't play videos. It only sees pictures and text. If you pull one frame every 1–2 seconds, Claude misses text that shows for 0.3 seconds, fast movements and caption changes, and wastes pictures on screens that don't change. This skill watches a video the way a person does.

- **Skim:** compares every frame to find scene cuts, movement, small changes such as captions, and changes that flash up between pictures, then takes more pictures where things change.
- **Rewind:** looks again closely, only at the parts that are unclear.
- **Listen:** writes down the speech (faster-whisper), tells kinds of sound apart, such as sound effects and music (YAMNet), and puts them on the same timeline.

Answers describe only what happens in the video, in plain words, without the analysis steps. All analysis runs on your own PC. The video is only read and is never uploaded anywhere.

The skill's own files (its instructions and the tool's output) are written in Korean. Requests in English turn it on too, and the answer comes back in English.

### Install

Copy the `video-watcher` folder to one of these places:

- For all projects: `~/.claude/skills/video-watcher/`
- For one project: `<project>/.claude/skills/video-watcher/`

All you need is Python 3 (tested with 3.12 and 3.14). You don't need ffmpeg (it uses PyAV). Every push is tested automatically on Windows, Mac and Linux, from first-time setup to analyzing test videos.

On first use, Claude runs `scripts/setup_env.py` to create a dedicated venv in `%LOCALAPPDATA%\video-watcher` (`~/.cache/video-watcher` on Mac and Linux) and install the packages (`requirements.txt`). Models are downloaded the first time they are needed (YAMNet about 14 MB, whisper 75–460 MB).

### Use

In Claude Code, ask about a video file:

```
Analyze this video: C:\Videos\clip.mp4
Summarize this video
What's on screen around 3 seconds?
```

### Tests

```
<python in the venv> -m pytest video-watcher/tests
```

`video-watcher/evals/` has two evals in skill-creator format: catching text that shows for 0.3 seconds along with a beep, and telling which way a fast-moving box goes.

## License

[MIT License](LICENSE). Anyone may use, change and redistribute it, and put it in other skills, including for commercial use. Just keep the copyright notice and the license text in copies.

The packages and models video-watcher downloads on first use (PyAV, faster-whisper, YAMNet and others) are not part of this repository and follow their own licenses.
