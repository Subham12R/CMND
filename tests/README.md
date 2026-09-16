# Test layout

## `unit/`

Fast, deterministic behavior tests. They use fakes for external runtimes and
must not require Docker, PostgreSQL, a network connection, Firecracker assets,
or a provider account.

## `integration/`

Tests that can prove a real environment-owned runtime. They are opt-in and must
skip with a named explanation when prerequisites are unavailable. They must
never fake an isolation result.

## `fixtures/`

Harmless repositories, task JSON, and test data shared by unit and integration
tests. Fixtures are input data, not executable production code.

## Commands

```bash
uv run --with pytest python -m pytest tests/unit -q
uv run --with pytest python -m pytest tests -q
```

The full suite includes environment-gated integration tests. New tests belong
in `unit/` unless they require a real runtime to prove a documented isolation
or lifecycle claim.
