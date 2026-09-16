# Odessus TUI Home — Mockup-Conforming Spec

**Date:** 2026-09-02 (rev 2 — pi picker integrated)
**Status:** Proposed
**Parent:** `2026-08-27-trusted-host-control-plane-mvp.md`
**Source mockups:**
`/Users/subham/Downloads/MacBook Pro 14_ - 5.png` (home layout);
`/Users/subham/Downloads/Screenshot 2026-09-02 at 10.24.48 AM.png` (pi
command picker — palette, context row, status rows).

## References

| Region (mockup) | Extracted text | Disposition in this spec |
| --- | --- | --- |
| Title bar | `- Odessus` (left), `Session`, `Overview` | Adopted: brand + tab strip |
| Right sidebar | `Agents` / `Breeze` | Adopted: connected-profile list |
| Bottom prompt | `Describe What you wnna build!` | Adopted: launch prompt (typo fixed) |
| Bottom status | `4 Active Agents` · `Out: 164K In: 32K` | Adopted: capacity + token counters |
| Top status row | `MCP: 3 servers enabled` · `ponytail: 4` · `$30/mo` | Mapped: `Extensions: N` · `Approvals: M pending`; plan/ponytail dropped (no Odessus equivalent) |
| Stats row | `165k 130k R2.8M CH99.7% $0.054 …` | Skipped: provider telemetry, not collected in Phase 1 |
| Context line | `/Dev/Odessus (feat/local-only-sandbox-backends)` | Adopted: repository + branch row |
| Picker | `/ml` filter, `(1/53)`, `[v]`/`[u]`/`[l]` rows, subtitles | Adopted: command palette (§5) |
| Status line | `stall 1x` · `TPS 72.8 tok/s` · `TTFT 2.1s` · `524k (U+R)` · `$3.2k` | Skipped: perf/cost telemetry (see §8) |

## Goal

Conform the existing OpenTUI React TUI (`tui/src/app.tsx`, OpenTUI 0.5.9) to
the two reference screens: title bar with brand + tabs, a context row, top
status row, right Agents sidebar, main task area with bottom prompt input, a
command palette, and a status line. All data comes from the existing
`ControlPlane` calls (`discover_profiles`, `launch_session`,
`list_sessions`, `list_pending_approvals`); the TUI renders, it never decides
policy.

## Layout contract

```text
┌───────────────────────────────────────────────┬──────────────┐
│ - Odessus        Session  Overview  Approvals │  Agents      │
│ /Dev/Odessus (feat/local-only-sandbox-backends)│  ● Breeze    │
│ Extensions: 2 · Approvals: 1 pending          │  ○ pi        │
│                                                │  ○ claude    │
│  [session output / task view, or empty state]  │  ○ codex     │
│                                                │              │
│  Describe what you wanna build! ______________ │              │
├───────────────────────────────────────────────┴──────────────┤
│ 4 Active Agents                        Out: 164K In: 32K      │
└───────────────────────────────────────────────────────────────┘
```

1. **Title bar** (1 row): `- Odessus` brand left; right-of-center tab strip via
   OpenTUI `tab_select`: **Session · Overview · Approvals · Extensions**.
   `Profiles` is removed from the nav — the sidebar replaces it (decision 1).
   Current F1–F5 keys remap: F1 Session, F2 Overview, F3 Approvals,
   F4 Extensions; keep existing view components and `ControlPlaneState`.
2. **Context row** (1 row, under title bar): `repository` from the existing
   `AppProps.repository`, rendered as provided — no git probing in the TUI.
   Git branch appears when the control plane exposes it (later milestone, §8).
3. **Top status row** (1 row): `Extensions: N` (enabled extension count) ·
   `Approvals: M pending` (`pendingApprovals` from `ControlPlaneState`).
   Rendered even when zero; hidden only while `status: "connecting"`.
4. **Agents sidebar** (right, fixed ~24 cols): header `Agents`, then one row
   per discovered/connected profile from `discover_profiles()`/profiles state —
   readiness dot (`●` ready / `○` not), profile name, active-session count.
   `Breeze` is an example entry; any discovered CLI renders here. Selected
   profile is the launch target for the prompt bar.
5. **Main area**: `Scrollbox` rendering the active session's output (existing
   `read_session_output` paging) or an empty-state hint for first launch.
6. **Prompt bar** (bottom of main area): OpenTUI `textarea` (multi-line; `input`
   is the one-line fallback per OpenTUI docs), placeholder
   `Describe what you wanna build!`. Enter submits `launch_session` with the
   selected profile (existing trusted-host acknowledgement flow unchanged),
   Esc clears. Busy/connecting states reuse the existing `ControlPlaneState`
   rendering.
7. **Status line** (1 row): left `N Active Agents` = `activeSessions`
   (capacity limit stays 4 — matches the first mockup); right
   `Out: — In: —` token counters (§9).

## Command palette

`/` opens a fuzzy-filtered picker overlay (pi pattern): filter text narrows a
flat list, `(N/M)` counter shows match position, Enter runs, Esc closes.

Palette entries (initial set; each row: name, one-line subtitle, glyph
column):

- `session-launch` — launch session with selected profile (subtitle: profile
  + repository)
- `approvals` — open the pending-approval queue
- `extensions` — open the extension registry
- `overview` / `session` — switch primary views
- `profile-select` — change the launch target in the Agents sidebar
- `quit` — exit

Row glyphs follow the reference's `[v]`/`[u]`/`[l]` pattern mapped to Odessus
semantics: `[v]` available, `[u]` unavailable with named reason, `[l]`
last-used. The reference's package-source column is replaced by glyph +
subtitle; no npm/adapter sourcing exists in Odessus.

## Palette (colors)

Mockup colors unverifiable (near-pure black images). Keep the Phase 1 palette
(canvas `#1c1c1c`, border/active `#00c8e8`/`#00d9ff`, text `#e5e7eb`); treat
the mockup black as equivalent to the existing near-black canvas.

## Decisions

1. Sidebar replaces the Profiles nav item; all other views/components and the
   control-plane seam stay untouched.
2. `Breeze` is not a hardcoded agent — sidebar renders whatever
   `discover_profiles()` returns.
3. Mockup typo `wnna` is corrected to `wanna` in the shipped placeholder.
4. Token counters default to `—` until telemetry exists; the layout ships now.
5. Perf/cost telemetry (TPS, TTFT, stall, `$`, plan) is out of scope — it
   requires provider data Phase 1 does not collect. Revisit when
   `session_telemetry()` exists.
6. Context row renders `repository` as provided; no git commands from the TUI.

## Acceptance checklist

- [ ] Title bar shows brand + tab strip; F-keys map to expected views.
- [ ] Context row renders the `repository` prop; top status row shows
      `Extensions: N · Approvals: M pending`.
- [ ] Agents sidebar lists discovered profiles with readiness + session count;
      selection sets the launch target.
- [ ] Prompt bar submits `launch_session` for the selected profile; empty
      selection is refused with a named reason.
- [ ] Status line shows `N Active Agents` from control-plane state and
      `Out: — In: —` until telemetry lands.
- [ ] Existing view components (Approvals queue, Extensions, Sessions) render
      unchanged from their tabs.
- [ ] `/` opens the palette; filter matches case-insensitively; `(N/M)`
      counter, Enter run, Esc close.
- [ ] Palette rows carry `[v]`/`[u]`/`[l]` availability glyphs with truthful
      reasons from control-plane state.
- [ ] Palette actions route to existing control-plane calls only; no new
      policy logic in the TUI.
- [ ] `bun test` + `bun run typecheck` pass in `tui/`.

## Unverified / assumed

- Layout geometry (exact column widths, sidebar position) is inferred from OCR
  positions, not pixels — final widths are implementation freedom.
- `- Odessus` assumed plain title-bar text; no window-chrome work.
- The pi stats rows (`165k 130k …`, `stall`, `TPS`, `TTFT`, `$3.2k`) and the
  `$30/mo` plan indicator are not reproduced — provider telemetry. Branch name
  in the context row is deferred until the control plane exposes it.