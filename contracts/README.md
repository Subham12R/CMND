# Odessus contracts

The single source of truth for everything that crosses the boundary between
`odessusd` and its clients (the SwiftUI app, the TUI, the `odessus` CLI). See
`docs/superpowers/specs/2026-10-19-odessus-unified-plan.md` §4.7.

Status: **Phase 0 skeleton.** The shapes below are the agreed starting point;
the daemon and clients don't consume them yet. Phase 1 generates Python and
Swift `Codable` types from these files.

## Layout

| Path | Contents |
| --- | --- |
| `rpc/envelope.schema.json` | JSON-RPC 2.0 request, response, and notification frames |
| `rpc/methods.json` | Method registry: name, `kind`, params/result schema references |
| `events/event-envelope.schema.json` | Stored event envelope with the monotonic `sequence` cursor |
| `domain/*.schema.json` | Plan, Step, Thread, Run, Checkpoint, Land decision, shared definitions |
| `fixtures/<schema>.<case>.json` | Examples that must validate against `<schema>.schema.json` |

## Rules

1. **Contracts first.** A field crosses the wire only if it's defined here.
2. **Method kinds are security boundaries.** `read` and `command` methods are
   available to any authenticated client. `operator` methods also require the
   operator-key proof held by the signed app (plan §4.3). Agents can never call
   them.
3. **Stored events must stay decodable.** Event payloads only change
   additively within a protocol version; removing or retyping a field needs a
   new protocol version and a migration.
4. **App ids are primary.** Provider ids appear only inside `provider_ref`.
5. **Schemas use JSON Schema draft 2020-12**, with `$id` under
   `https://odessus.invalid/contracts/` (a reserved, non-resolving domain) and
   relative `$ref`s.

## Checking

```bash
uv run --with pytest --with jsonschema python -m pytest tests/unit/test_contracts.py -q
```

Without `jsonschema` installed, only the structural checks run; fixture
validation is skipped and reported as skipped.
