# Odessus Codebase Index (Cursor-style) and Plan-Scoped Workflow

**Date:** 2026-10-19
**Status:** Draft for operator review — no code yet
**Parent:** `2026-10-19-native-macos-control-plane-plan.md`

## 1. Why not the current graph

`graphify-out/` is a *knowledge graph*: 1,476 nodes, 4,745 edges, 67
communities, and 29% of edges are LLM-inferred with average confidence 0.51.
It works for a human browsing the architecture. It is the wrong base for agent
retrieval:

- inferred edges can be wrong, and nothing checks them against the code;
- a rebuild covers the whole corpus, not one changed file;
- it has a single global view, while every thread/worktree has a different
  code state;
- it can't answer "show me the code that does X" with exact line ranges.

Cursor's index is a different kind of graph: a **Merkle tree** (content-hash
tree) used for change detection and identity, plus a **content-addressed
chunk/embedding store** used for retrieval. We adopt that model, adapted to run
entirely locally, and add one thing Cursor doesn't need: one index serving many
worktrees at different states at the same time.

## 2. What Cursor does (primary source: cursor.com/blog/secure-codebase-indexing)

1. Every file is hashed; every folder's hash comes from its children's hashes,
   up to a root. An edit changes only that file's hash and its ancestors'.
2. Client and server compare trees, walk only the branches that differ, and
   sync just those files. The tree for 50k files is about 3.2 MB.
3. Changed files are split into syntactic (AST) chunks and embedded
   asynchronously. Embeddings are cached by chunk content, so unchanged chunks
   are never re-embedded.
4. A new clone sends a simhash of its tree. The server seeds the new index from
   a similar existing one (clones within a team average 92% similarity) and
   drops any search hit whose content the client can't prove it has (Merkle
   hashes act as content proofs). Time-to-first-query went from 7.87 s → 525 ms
   at the median and from 4.03 h → 21 s at p99.
5. The server returns paths and line ranges; the client reads the code from
   local disk.
6. Their agent uses **semantic search and grep together**, and Cursor reports
   the combination gives the best results (+12.5% QA accuracy on average from
   adding semantic search; cursor.com/blog/semsearch).

## 3. Odessus Index design

Everything runs locally: no upload, no server, embeddings from the same LM
Studio instance the planner already uses.

```text
                     ┌──────────────────────────────────────────────┐
 worktree A ─root Ra─┤  Merkle views  (one root per worktree state,  │
 worktree B ─root Rb─┤                 one root per checkpoint)      │
 checkpoint ─root Rc─┤        leaf = (path, blob_hash)               │
                     └───────────────────┬──────────────────────────┘
                                         │ blob_hash (shared by every view)
                     ┌───────────────────▼──────────────────────────┐
                     │ blob → chunks    tree-sitter AST chunks       │
                     │                  {chunk_id, lines, symbol}    │
                     ├──────────────────────────────────────────────┤
                     │ chunk store      chunk_id = H(text, lang,     │
                     │                  chunker_version)             │
                     ├──────────────┬───────────────┬───────────────┤
                     │ vectors      │ FTS5 trigram  │ symbols        │
                     │ (sqlite-vec, │ (lexical/     │ (defs/refs,    │
                     │ per model id)│  substring)   │  deterministic)│
                     └──────────────┴───────────────┴───────────────┘
```

### 3.1 Merkle views, built from git

- Leaves are `(path, blob_hash)`. For tracked, clean files the hash is **git's
  own blob id** (`git ls-tree -r <commit>`), so building a view for a fresh
  worktree or a checkpoint costs nothing to hash. Only dirty and untracked files
  get `git hash-object`.
- Directory hash = H(sorted `name ‖ child_hash`). Root = the view id.
- Respect `.gitignore` plus an `.odessusignore`; skip binaries, generated
  files, and anything over a size cap. Ignore rules are part of the view
  identity, so changing them invalidates cleanly.
- Every checkpoint ref (`refs/odessus/cp/<thread>/<run>`) records its view
  root, which gives "search the code as of run N" at no extra cost.

### 3.2 Content-addressed chunks and embeddings

- Chunking: tree-sitter, depth-first, so a function/method/class is never split
  in the middle. Oversized nodes split at child boundaries; languages without a
  grammar fall back to line windows with overlap. Each chunk keeps symbol name,
  kind, and a line range *relative to its blob*.
- `blob_hash → [chunk_id…]` is computed once per blob, for every worktree and
  every checkpoint.
- Embeddings are keyed by `(chunk_id, embedding_model_id)`. Switching models
  leaves the old vectors in place, so you can roll back, and a background job
  fills in the new ones.
- **Cursor's index-reuse problem disappears locally.** Cursor needs simhash
  and content proofs because separate clients don't share storage. All our
  worktrees come from one repo on one disk, so a new worktree's view shares
  roughly 100% of its blobs with its base. It is searchable immediately, and
  only files the agent changes enter the embed queue.

### 3.3 Incremental sync

- An FSEvents watcher per *active* worktree, debounced. Changed paths are
  re-hashed, ancestors recomputed, the new root diffed against the previous
  one, and changed blobs queued for chunking and embedding.
- The queue runs on the daemon's effect worker at low priority, ordered so the
  files most recently touched by the running agent go first.
- Readiness is reported per view (`lexical_ready`, `semantic 0–100%`).
  Below the semantic threshold, search runs lexical-only and the result is
  labeled that way, never presented as full semantic search.

### 3.4 Query path

```text
query ─► embed (LM Studio) ─► kNN over vectors ─┐
      ─► FTS5 trigram / ripgrep on the worktree ─┼─► merge + rerank ─► filter: chunk's blob ∈ view(root)
      ─► symbol lookup (exact names)            ─┘                    ─► read lines from disk ─► results
```

- **The view filter is our version of Cursor's content proof.** A hit counts
  only if its blob is in the caller's Merkle view. A thread never sees another
  thread's unlanded changes, even though they share one chunk store.
- Results are `(path, line range, symbol, score, source: semantic|lexical|symbol)`,
  and the code is always read from the worktree on disk, not from the index.
- Exact-symbol queries skip embeddings entirely, like Cursor's "symbol → grep"
  routing.

### 3.5 Consumers

| Consumer | Use |
| --- | --- |
| Planner | Retrieve top-k chunks for the goal, so a small local model plans from real code under a bounded token budget instead of from the README alone. |
| Agents | Odessus MCP tools `odessus.search_code(query, k)` and `odessus.find_symbol(name)`, scoped automatically to the caller's thread view through its session token. |
| Parallel-step safety | Each plan step's `files_hint` is resolved through the index into a concrete file set. Overlapping sets mean the steps can't run in parallel (see §5). |
| UI | ⌘K "search code" in the app, scoped to the selected thread/checkpoint. |

The index never authorizes anything. Retrieval results don't feed
`policy.decide`. This keeps the existing rule that pgvector-style similarity
never affects authorization.

### 3.6 Optional later layer: a precise symbol graph

If we want a graph later, it should be **deterministic**: def/ref edges from
tree-sitter queries (or SCIP indexers where available), keyed by the same blob
hashes, so it stays incremental and per-view. No LLM-inferred edges. Keep
graphify as a developer tool and stop tracking `graphify-out/`.

### 3.7 Storage

These are tables in the daemon's SQLite database (D2 in the parent plan):
`views`, `view_entries`, `blob_chunks`, `chunks`, `chunk_fts` (FTS5,
trigram), `chunk_vec_<model>` (sqlite-vec), `symbols`. Old views are
garbage-collected when their worktree and checkpoints are gone. Chunks are
reference-counted by blob and collected after a grace period.

## 4. How agentic tools handle branches and worktrees today

| Model | Used by | How it works | Where it breaks |
| --- | --- | --- | --- |
| **In place** | Claude Code / Codex CLI default, Aider | Agent edits your current checkout and branch. | One agent at a time; its edits mix with yours; no isolation; review means reading `git diff` yourself. |
| **Branch per task, same checkout** | Manual practice | `git switch -c task` before each run. | Still serial; switching branches under a running agent is unsafe. |
| **Worktree + branch per agent/task** | Claude Code `--worktree` (`.claude/worktrees/<name>`, branch `worktree-<name>`), Cursor `/worktree` + `/best-of-n` + `/apply-worktree` with `.cursor/worktrees.json` setup, Conductor, T3 Code | Each agent gets its own checkout and branch from shared git history; results are applied/merged back. | Branch sprawl; every worktree needs deps/env setup (hence setup files, `.worktreeinclude`); dev-server port collisions; **conflicts surface only at merge time**; disk usage; per-worktree indexes (Cursor had to build index reuse for this); cleanup heuristics (Claude Code sweeps only clean auto-created worktrees). |
| **Cloud sandbox + PR** | Codex cloud, Cursor background agents, Devin | Clone into a remote VM, push a branch, open a PR. | Remote credentials, latency, cost, environment drift; not local-first. |
| **Odessus today** | — | Full file copy, run, then `rmtree`. | Produces no reviewable output (L1). |

The common pattern is that the **unit of isolation is the agent or task**. You
get one branch per attempt, parallelism is ad hoc, and integration is a manual
merge at the end.

## 5. Proposed Odessus workflow: plan-scoped, checkpoint-based

### 5.1 One lifecycle, three user verbs

```text
Goal ─► PLAN ─► steps ─► RUN (each run = checkpoint) ─► review ─► LAND ─► settle
         │                  │                                       │
   draft→approved     running→review→accepted|rejected     apply | PR | discard
```

The user only does three things: **Plan**, **Run** (or approve a step), and
**Land**. Everything else is system state.

### 5.2 Rules

1. **The plan is the unit of isolation.** Approving a plan creates **one**
   worktree on **one** branch `odessus/<plan-slug>` from a recorded base commit.
   There is no branch per step and no branch per attempt.
2. **Runs are checkpoints, not commits.** After every run the daemon stores a
   hidden ref `refs/odessus/cp/<thread>/<run>` pointing at a snapshot commit
   that is *not* on any branch (the T3 model). The branch only advances when you
   accept a step. Revert, compare, and retry work per run without leaving junk
   commits behind.
3. **Steps run in sequence by default.** Each step starts from the previous
   accepted checkpoint, so later steps see earlier work. This is the clean,
   predictable path.
4. **Parallelism is planned, not ad hoc.** Two steps run at the same time only if
   (a) the plan says they don't depend on each other, **and** (b) their
   index-resolved file sets don't overlap. Each parallel step gets a sibling
   worktree from the same base checkpoint. Its accepted result is replayed onto
   the plan worktree in plan order. A conflict there is a real failure that
   goes back to the planner, but rule (b) makes it rare. *Conflicts are caught
   before the run, not at merge.*
5. **Best-of-N is one step with N attempts.** Each attempt runs in a sibling
   worktree and becomes a checkpoint. You pick one (or the planner summarizes
   the differences), the winner is accepted, and the losers are discarded. No
   branches are created.
6. **Landing is explicit and recorded.** *Apply* squashes accepted checkpoints
   into commits on `odessus/<plan-slug>` and optionally fast-forwards or merges
   into your branch. *PR* pushes the branch. *Discard* drops the worktree. Each
   is an effect with evidence.
7. **Cleanup uses leases.** A worktree holds a lease while any run, unlanded
   accepted checkpoint, or open PR depends on it. Settle removes worktrees with
   no leases. Unlanded work is never deleted silently.

### 5.3 Making worktrees cheap on macOS

- **Setup as declared hooks:** `.odessus/worktree.toml` lists setup commands and
  an env-file allowlist (values come from the secrets store, never copied
  blindly). Setup runs as a recorded effect with its own evidence.
- **APFS copy-on-write:** heavy ignored directories (`node_modules`, `.venv`,
  build caches) are cloned with `clonefile` (`cp -c`), not reinstalled. That
  takes near-zero time and disk until something diverges.
- **Ports derived from the worktree path** (T3's approach), so parallel dev
  servers don't collide.
- **The index is instant** (§3.2): a new worktree shares the base's blobs.
- **The execution target is independent of the git model.** Policy can still
  run a step's agent on the trusted host, in Docker with the worktree mounted,
  or in the Apple VM over virtio-fs. The worktree and checkpoints stay the same.

### 5.4 Side by side

| | Worktree-per-agent tools | Odessus plan-scoped |
| --- | --- | --- |
| Branches created | one per agent/attempt | one per plan |
| History of attempts | commits or nothing | hidden checkpoint refs per run |
| Revert one run | manual `git reset` | built-in, gated on provider rollback |
| Parallel conflicts found | at merge | before running (file-set check) |
| New worktree searchable | after re-index (or vendor reuse) | immediately (shared blobs) |
| Deps/env setup | per tool setup file | declared hooks + APFS clones + secrets allowlist |
| Cleanup | heuristics | leases |
| Who decides what runs | user per agent | approved plan + deterministic policy |

## 6. Changes to the parent phase plan

- **Phase 2 (Worktrees + checkpoints)** adopts §5: a plan-scoped worktree,
  checkpoint refs, leases, the land verbs, `worktree.toml`, and APFS clones.
- **New Phase 2b (Index):** Merkle views from git, tree-sitter chunks, FTS5 +
  ripgrep lexical search, LM Studio embeddings in sqlite-vec, view-filtered
  hybrid query, FSEvents sync, readiness reporting.
  *Acceptance:* a fresh worktree is lexically searchable in under 1 s on this
  repo; after the agent edits a file, only that file's chunks are re-embedded; a
  query from thread A never returns thread B's unlanded code; with no embedding
  model loaded, search runs lexical-only and says so.
- **Phase 5 (Planner + MCP)** consumes the index: retrieval-grounded planning,
  the `search_code` / `find_symbol` MCP tools, and the file-set check for
  parallel steps.

## 7. Open questions

1. Which local embedding model will you run in LM Studio? It sets vector size
   and indexing throughput.
2. Should landing default to *squash per step* or *one squash per plan*?
3. Should parallel steps be enabled in v1, or should v1 ship sequential-only
   with parallel added once the file-set check is proven?

## Sources

- Cursor, "Securely indexing large codebases": https://cursor.com/blog/secure-codebase-indexing
- Cursor, "Improving agent with semantic search": https://cursor.com/blog/semsearch
- turbopuffer × Cursor: https://turbopuffer.com/customers/cursor
- Cursor forum, "Cursor 3: Worktrees & Best-of-N": https://forum.cursor.com/t/cursor-3-worktrees-best-of-n/156507
- Conductor, Git worktrees: https://www.conductor.build/docs/concepts/git-worktrees
- Claude Code worktree guide (secondary): https://www.verdent.ai/guides/claude-code-worktree-setup-guide
- T3 Code `docs/internals/overview.md` (checkpoints as hidden git refs)
