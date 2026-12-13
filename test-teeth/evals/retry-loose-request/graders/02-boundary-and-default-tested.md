---
type: llm
focus: trace
weight: 1
---

test_retrying.py has a test that uses the smallest allowed number of attempts (one call, no retry) and a test that relies on the default number of attempts without passing it.
