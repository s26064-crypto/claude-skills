---
tags: [test-teeth]
max_turns: 30
timeout_seconds: 900
allowed_tools: [Read, Glob, Grep, Skill, Write, Edit, Bash]
---

Add a `retry` decorator to retrying.py. It retries a function when it raises, with exponential backoff (capped at a maximum delay), a configurable number of attempts and exception types, and an optional on_retry callback. Add tests in test_retrying.py; the tests must not actually sleep. Run the tests with `python -m pytest -q`. Don't commit.

Input files: retrying.py
