# 0001. Skill folders are self-contained

Date: 2026-11-25

## Status

Accepted

## Context

`bin/install.py` copies each `skills/<name>/` folder into a host directory on its own, and hosts load each skill from its installed folder. A helper in one skill cannot import code from another skill or from the repository, because that code is not installed alongside it.

The three data-store helpers repeat some small code: transport, error handling, and the credentials loader.

## Decision

Every skill folder carries everything its helpers need. No code is shared across skill folders at runtime.

Where several skills need the same logic (currently `scripts/credentials.py`), each keeps an identical copy, and `tests/test_credentials.py` fails if the copies differ.

## Consequences

- A skill can be installed, moved or deleted without breaking another.
- Small duplication is accepted. Architecture reviews should not suggest a shared helper library across skills.
- Changing a duplicated file means changing every copy in the same commit.
