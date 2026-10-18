# Research: How Cursor indexes codebases and runs fast regex search, and a local recipe for Odessus

**Date:** 2026-10-19
**Question:** From public sources only, what algorithms does Cursor use for (A) codebase indexing (Merkle sync, chunking, embedding cache, simhash index reuse, content proofs) and (B) fast regex search (Instant Grep)? How can Odessus build equivalents locally in Python + SQLite on macOS?
**Method:** Read Cursor's published blog posts, docs, and staff forum replies, the turbopuffer docs, and the papers and tools the regex post cites. No Cursor app or binary was downloaded, decompiled, or inspected. Two claims were checked by reproducing them in a scratch script (§B4).
**Feeds:** `docs/superpowers/specs/2026-10-19-odessus-unified-plan.md` §7 (Codebase index), Phase 5, and open decision D10 (embedding model).

### Label key

- **CONFIRMED**: stated in a primary source (a Cursor blog post or docs page, a Cursor staff forum reply, turbopuffer docs, or the cited paper or tool). Quoted text is kept to short phrases.
- **CONFIRMED (staff forum)**: stated by a Cursor team member on forum.cursor.com. It is primary, but informal.
- **HISTORICAL**: stated on an earlier version of a Cursor page that has since been removed. The source is quoted through a third party.
- **REPRODUCED**: a number in a source that I recomputed independently and that matched.
- **INFERRED**: my own reasoning, or a third-party claim (the third party is named).

---

## Answer in brief

1. **Cursor retired server-side semantic indexing in July 2026.** CONFIRMED (staff forum). Staff said semantic/embeddings indexing is "being turned down in favor of grep-based retrieval" and that Cursor is "no longer computing embeddings of your code." The current Search docs say Cursor "does not store embeddings of your codebase for search." The Merkle/simhash/content-proof design (Jan 2026) is therefore documented history. It is still a good design to copy, but the shipped product today is the **local regex index (Instant Grep)**. This affects Odessus D10: build the lexical index first, and add embeddings only if an Odessus eval shows they help.
2. **(A) Indexing, in Jan 2026:** The client builds a Merkle tree (SHA-256 file hashes; folder hash computed from its children) over encrypted paths. The client and server walk only the branches whose hashes differ. Changed files are split into "syntactic chunks," and embeddings are cached by chunk content. When a codebase is new to the server, the client uploads a **simhash** of its file-content hashes. The server looks up the nearest simhash from the same team or user in a vector DB, and if the match clears a threshold it copies that index in the background (turbopuffer `copy_from_namespace`, per turbopuffer). While the copy runs, queries go to the original index, and results are filtered against **content proofs**: the client's full Merkle tree, uploaded to the server. A result is returned only if the client can prove it has the file. The proofs are deleted once the two roots match. Time to first query dropped from 7.87 s to 525 ms (p50), 2.82 min to 1.87 s (p90), and 4.03 h to 21 s (p99).
3. **(B) Regex search:** The index is an inverted index of **sparse n-grams** built locally. Each adjacent byte pair gets a weight from a pair-frequency table, so rare pairs weigh more. A sparse n-gram is any substring whose two edge pair-weights are strictly greater than every pair-weight inside it. At index time `build_all` emits all of them, which is O(n) per file. At query time `build_covering` emits only the few edge-maximal grams of each required literal. The postings are verified with a real regex engine. Storage is two files: postings written sequentially, plus a sorted, `mmap`ed table of n-gram hashes with offsets that is binary-searched. Hash collisions only make results broader, never wrong. The index is anchored to a git commit, user and agent edits are layered on top, and it lives in `.git/cursor/` at about half the source size (staff forum).
4. **Two checks reproduced:** zlib CRC32 over each byte pair gives `"MA"` = `0x5D552B1` and 17 sparse grams for `MAX_FILE_SIZE`, both matching the regex post's widget. The same function reproduces ClickHouse's documented `sparseGrams('alice')` output. A monotonic-stack `build_all` matches a brute-force oracle. A "maximal grams" covering of any query substring is always a subset of the document's `build_all` output (3,000 random trials). The recipe in §R7–R8 uses these algorithms.

---

## Part A: Codebase indexing

Primary source: *Securely indexing large codebases*, Jeremy Stribling, 27 Jan 2026, https://cursor.com/blog/secure-codebase-indexing.

### A0. Status: retired in favor of grep (July 2026)

| Claim | Label | Source |
|---|---|---|
| The Codebase Indexing settings section, including Delete Index, was removed "on purpose" as part of phasing out semantic indexing in favor of Instant Grep (28 Jul 2026, Dean Rie) | CONFIRMED (staff forum) | forum thread 166835 |
| Semantic search was "no longer helping in a meaningful way". Cursor no longer computes or stores code embeddings for search (21 Jul 2026, Maxime) | CONFIRMED (staff forum) | forum thread 165899 |
| The 250,000-file limit applied to the semantic index, not to grep. Grep has no file-count ceiling (22 Jul 2026, Colin) | CONFIRMED (staff forum) | thread 165899 |
| Docs Search page: Instant Grep "builds and queries its index on your machine", uploads no paths or code to build it, and stores no embeddings | CONFIRMED | https://cursor.com/docs/agent/tools/search |
| "Semantic search" was removed from the Agent capability list in the docs changelog of 8 Jul 2026. Embedding-retention wording was dropped from Data Use / Security pages around 29 Aug 2026 | INFERRED (third-party trackers techdevnotes.com, conductatlas.com) | see Sources |
| The `cursor.com/security` page no longer has a codebase-indexing section (checked 2026-10-19) | CONFIRMED (fetched) | https://cursor.com/security |

The rest of Part A describes the design as it was published in Jan 2026 and earlier.

### A1. Merkle tree construction

| Claim | Label | Notes / source |
|---|---|---|
| The client computes a Merkle tree: a cryptographic hash per file, and each folder's hash is based on its children's hashes | CONFIRMED | secure-codebase-indexing, "Building the first index" |
| Hash function is SHA-256 | CONFIRMED, but only implicitly | The post names SHA-256 only when sizing the tree ("filenames and SHA-256 hashes") |
| What exactly goes into a file leaf (raw bytes only? path? mode?) | Unknown | Not stated. INFERRED: the leaf is the hash of the file content, because the simhash is a "summary of the file content hashes" and proofs work by having the file |
| What goes into a folder hash (child names? ordering?) | Unknown | Not stated. INFERRED: children's (encrypted name, hash) pairs in sorted order, as in git trees |
| The tree associates a hash with "each encrypted path" | CONFIRMED | "Proving access" section |
| Path obfuscation scheme: split the path on `/` and `.`, then encrypt each segment with a client-held secret key and a deterministic short nonce (6 bytes in some write-ups) | HISTORICAL / INFERRED | The old cursor.com/security page, as reported by Engineer's Codex (May 2025) and Towards Data Science (search snippet). This section is no longer online, and the nonce size is not confirmed. Per-segment deterministic encryption keeps directory structure and equality, which is what lets the server walk the tree and filter by path prefix |
| Size: about 3.2 MB for filenames plus SHA-256 hashes at 50,000 files | CONFIRMED | That is about 64 B per file, which is a 32-byte hash plus a roughly 30-byte encrypted path (INFERRED arithmetic) |

### A2. Client↔server sync and the divergence walk

| Claim | Label |
|---|---|
| The client and server compare trees and descend only into branches whose hashes differ. Matching entries are skipped. Entries missing on the client are deleted from the server, and entries missing on the server are added | CONFIRMED |
| Sync never modifies files on the client | CONFIRMED |
| Cadence: the post does not state one. The old security page said the client checks for hash mismatches every 10 minutes | Not stated in the 2026 post. "Every 10 minutes" is HISTORICAL (Engineer's Codex, citing the security page). Another third party says about 5 minutes and is unverified |
| At startup the client sends its Merkle root to the server as a handshake | INFERRED (Engineer's Codex, from app logs in GitHub issues #2209 and #981) |
| For a codebase new to Cursor, the client "uploads every file" | CONFIRMED (in the context of the first index) |

### A3. Chunking and the embedding cache

| Claim | Label |
|---|---|
| Changed files are split into "syntactic chunks" and embedded | CONFIRMED |
| The chunker is AST-based (tree-sitter) | INFERRED. "Syntactic" suggests it, and third parties (manthanguptaa.in) say so, but Cursor never names a parser |
| Embeddings are cached "by chunk content", so unchanged chunks are not re-embedded | CONFIRMED |
| The cache lives in AWS, "indexed by the hash of the chunk" | HISTORICAL. The old security page, quoted by Simon Willison on 11 May 2025 |
| Chunking happens server-side ("our servers... chunks"), with plaintext dropped after the request | HISTORICAL. Willison quote, and an Engineer's Codex founder-forum quote, "gone after the life of the request". Note that Engineer's Codex says chunking is local. The sources conflict |
| The embedding model is Cursor's own, trained on agent traces. An LLM ranks the most helpful content at each step, and embedding similarity is trained to match those rankings | CONFIRMED. https://cursor.com/blog/semsearch (Heule, Jia, Jain, 6 Nov 2025) |

### A4. What the server stores, and the query path

| Claim | Label |
|---|---|
| Vectors are stored in turbopuffer with an "obfuscated relative file path" and the chunk's line range | HISTORICAL (Willison quote of the security page) |
| Query: a nearest-neighbor search returns obfuscated paths and line ranges. The client reads those chunks from local disk and sends them up for the model to use | HISTORICAL (Willison quote) |
| Git-history indexing (commit SHAs, parents, obfuscated filenames), with a key derived from recent commit hashes | HISTORICAL / INFERRED (Engineer's Codex. Not seen in any primary text I could reach) |
| Each codebase instance is its own turbopuffer namespace. turbopuffer reports 20x lower cost after the migration and over 1T vectors | INFERRED. This was turbopuffer's Cursor customer page, which now redirects (HTTP 307) to /customers. The text survives only in search-engine snippets and in manthanguptaa.in, which says 1T+ vectors across 80M namespaces |
| The 2026 post describes the query path only as "results must reflect the user's local codebase" | CONFIRMED |

### A5. Reusing a teammate's index: simhash and copy

| Claim | Label |
|---|---|
| Clones of one codebase within an org average **92%** similarity | CONFIRMED. The similarity metric is not defined |
| The client computes a simhash from its Merkle tree, "a summary of the file content hashes", and uploads it | CONFIRMED |
| The server searches "a vector database" of all current simhashes from the same team or user | CONFIRMED |
| Matches "above a threshold value" become the starting index. The threshold is not given | CONFIRMED (that a threshold exists) |
| The copy "happens in the background", and a background sync reconciles the remaining differences | CONFIRMED |
| Cursor uses turbopuffer `copy_from_namespace` to recycle embedding vectors between namespaces | INFERRED (turbopuffer's case-study text via search snippet; the page has been removed) |
| Exact simhash construction (feature set, bit width, weights) | Unknown. INFERRED standard Charikar simhash: features are the leaf content hashes, with ±1 votes per bit. Distance is Hamming, or cosine if stored as a ±1 vector in a vector DB |

**turbopuffer `copy_from_namespace` semantics** (CONFIRMED, https://turbopuffer.com/docs/write):
- The destination must be empty. The first request cannot include documents or schema changes.
- The source can be in another org (`source_api_key`) or another region. Encryption and sharding are inherited unless overridden.
- Copies get up to a 75% write discount. Large copies can run asynchronously. `branch_from_namespace` is an instant copy-on-write alternative within the same region.
- This is why the reuse step is cheap. The server copies vectors and never re-embeds them.

### A6. Content proofs (preventing cross-user leaks)

| Claim | Label |
|---|---|
| The client uploads its full Merkle tree, and the server stores it as content proofs. Computing a hash requires having the file, so a hash proves possession | CONFIRMED |
| The server filters results "by checking those hashes against the client's tree". If the client can't prove it has the file, the result is dropped | CONFIRMED |
| Filtering applies while the client queries the original, copied-from index, before sync completes | CONFIRMED |
| Once the client and server roots match, the server deletes the proofs, and queries run against the fully synced index unfiltered | CONFIRMED |
| Filtering granularity is per (encrypted path, file hash) | INFERRED. The tree maps each encrypted path to a hash, and each vector carries an obfuscated path, so the filter is probably: keep a result only if `client_tree[path] == hash_of_file_the_chunk_came_from` |

### A7. Numbers

| Number | Meaning | Label |
|---|---|---|
| 80% | Semantic search was unavailable until at least 80% of indexing had finished | CONFIRMED |
| 92% | Average similarity between clones within one org | CONFIRMED |
| 3.2 MB | Merkle tree (filenames plus SHA-256 hashes) for 50k files | CONFIRMED |
| 7.87 s → 525 ms | Time to first query, p50 | CONFIRMED |
| 2.82 min → 1.87 s | p90 | CONFIRMED |
| 4.03 h → 21 s | p99 | CONFIRMED |
| +12.5% (6.5–23.5%) | Answer accuracy with semantic search, across models, offline (Cursor Context Bench) | CONFIRMED (semsearch) |
| +0.3% / +2.6% | Online A/B code retention, overall and on repos with ≥1,000 files | CONFIRMED (semsearch) |
| +2.2% | Dissatisfied follow-up requests when semantic search was removed | CONFIRMED (semsearch) |
| 250,000 files | Former semantic-index file limit | CONFIRMED (staff forum) |

### A8. Open questions (Part A)

- The exact leaf and folder hash preimages, and the canonical ordering.
- The path encryption algorithm, how the key is derived, whether the key is shared across a team (it would have to be shared for paths to line up across clones), and the nonce size.
- The simhash feature set, bit width, threshold, and the "similarity" metric behind 92%.
- The chunker (parser, size limits, overlap) and the embedding cache key (raw-content hash, or content plus model).
- Sync cadence in 2026, and whether FS events trigger a sync.
- Whether the client verifies that a returned line range still matches its current file before reading it.
- Why semantic search stopped helping. Staff gave only "models got good at grep."

---

## Part B: Fast regex search (Instant Grep)

Primary source: *Fast regex search: indexing text for agent tools*, Vicent Marti, 23 Mar 2026, https://cursor.com/blog/fast-regex-search. It shipped as "Instant Grep (Beta)" in Cursor 2.1 (changelog dated 21 Nov 2025), and the changelog says all agent grep commands are "now instant."

### B1. Motivation and integration

| Claim | Label |
|---|---|
| Agent harnesses, Cursor's included, default to ripgrep, which must scan every file. Some `rg` calls in enterprise monorepos take over 15 s | CONFIRMED |
| The index narrows the set of candidate files, but each candidate still has to be scanned | CONFIRMED |
| The index is built and queried locally, because the model calls search constantly and often in parallel, so network round trips would hurt. Keeping it local also helps privacy | CONFIRMED |
| Regex needs freshness: a stale miss sends the agent on a "wild goose chase". Semantic indexes tolerate staleness | CONFIRMED |
| Agents use grep automatically for symbols, error strings, and regexes. Manual sidebar search uses the same engine. An Explore subagent runs many searches in parallel in its own context | CONFIRMED (docs Search page; 2.1 changelog) |
| Non-git projects fall back to plain ripgrep | CONFIRMED (staff forum, Colin, 28 Jul 2026) |

### B2. Background: the trigram method the post builds on

CONFIRMED from the cited sources (Zobel, Moffat & Sacks-Davis 1993; Russ Cox 2012):

- An inverted index maps each trigram to a posting list of file IDs.
- A regex becomes a boolean AND/OR query over trigrams. Candidates are the files that satisfy the query, and each candidate is then run through a real regex engine.
- Bigrams give posting lists that are too long. Quadgrams give too many keys ("billions," per the post). Trigrams are the usual compromise.
- Russ Cox's per-node analysis computes `emptyable`, `exact`, `prefix`, `suffix`, and `match` for each node:
  - Single char c: exact = prefix = suffix = {c}, match = ANY.
  - `e?`: exact gains "", prefix = suffix = {""}.
  - `e*`: exact unknown, prefix = suffix = {""}, match = ANY.
  - `e+`: copy prefix, suffix, and match from e, exact unknown.
  - Alternation: union the sets, OR the matches.
  - Concatenation: cross the exact sets when both are known. prefix = exact(e1)×prefix(e2) if exact(e1) is known, otherwise prefix(e1), with prefix(e2) unioned in if e1 is emptyable. Suffix mirrors this. match = match(e1) AND match(e2), optionally AND trigrams(suffix(e1)×prefix(e2)).
  - Before discarding information, AND trigrams(prefix / suffix / exact) into match. Then trim sets that have grown too large (shorten the longest strings, or mark exact unknown).
  - Simplify the boolean result, for example `abc OR (abc AND def)` → `abc`.
- Cox's numbers: a 77 MB index for 420 MB of Linux source (about 20%). `hello world` went from 1.96 s to 0.01 s.
- Weakness: common trigrams produce large candidate sets, and complex queries load many posting lists. CONFIRMED (fast-regex-search, and GitHub's code-search post).
- Zoekt stores **positional** trigrams and checks two trigrams (typically the first and last, or the rarest pair) at the right distance. The index is about 3x the corpus, and it is case-insensitive by looking up all case variants. CONFIRMED (zoekt `doc/design.md`).

### B3. Designs the post considered and rejected

- **Suffix arrays (livegrep):** compact, with binary-search lookup, but built from one concatenated string, so dynamic updates are expensive. CONFIRMED.
- **GitHub Project Blackbird trigram masks:** each posting carries an 8-bit `locMask` (bit `pos mod 8`) and an 8-bit `nextMask` (a Bloom filter of the following character). For adjacency, rotate trigram 1's locMask left by one and AND it with trigram 2's. This gives roughly "3.5-gram" selectivity. The masks are probabilistic and saturate as files grow or get edited, at which point they match everything, so in-place updates are hard. CONFIRMED. GitHub separately says follow masks "saturate too quickly to be useful."

### B4. What Cursor uses: sparse n-grams

**Definition.** CONFIRMED (fast-regex-search, and ClickHouse docs):
- Assign a deterministic weight to every adjacent character pair. Position k covers bytes `s[k], s[k+1]`, with weight `w[k]`.
- Substring `s[j .. k+1]` (pair positions j < k) is a sparse n-gram if `w[j]` and `w[k]` are both **strictly greater** than every `w[m]` with `j < m < k`.
- Adjacent pairs (k = j+1) have no interior, so **every trigram is a sparse gram**. Longer grams appear where the edges are "peaks."
- ClickHouse's `sparseGrams` uses CRC32 and a minimum length of 3. Its `max_ngram_length` defaults to 100.
- Cursor replaces CRC32 with a frequency table of character pairs built from "a couple terabytes" of open-source code. Rare pairs get high weight, so grams end on rare pairs and stay selective.

**REPRODUCED.** Weight = zlib CRC32 (IEEE) of the two bytes:
- `crc32(b"MA") = 0x5D552B1`, which matches the post's widget, and `MAX_FILE_SIZE` yields **17** sparse grams, which matches the widget's "Sparse 17." The widget's other counts (12 bigrams, 11 trigrams, 10 quadgrams) are just n−k+1.
- The same function reproduces ClickHouse's documented `sparseGrams('alice', 3)` = `ali, lic, ice, lice`. CRC32C does not.
- So the widget, and probably ClickHouse, use plain CRC32 over the pair's bytes. Cursor's production index uses frequency weights instead (CONFIRMED). The widget is illustrative only.

**`build_all` (index time).** The post names it but gives no pseudocode. A monotonic stack enumerates all sparse grams in O(n). INFERRED as the standard technique; validated against a brute-force oracle over 3,000 random cases, including ties and max-length caps. In those tests, the number of grams per position stayed below 2 (max 1.9). That bounds the postings per file to under 2× its byte length before de-duplication.

**`build_covering` (query time).** CONFIRMED: it emits "the minimal amount of n-grams" and needs only "the sparse n-grams at the edges." The algorithm is not given.

The correctness argument is INFERRED and verified by my tests. Whether a substring is a sparse gram depends only on the weights inside that substring. So any sparse gram of a query literal Q is also a sparse gram of every document that contains Q, as long as its length is within the index's `max_len`. That makes **any subset** of Q's sparse grams a sound AND-filter. Covering just picks a small, selective subset.

Taking the **maximal** grams (those not contained in any other sparse gram of Q) always covers every byte of Q, and in testing it was always a subset of the document's `build_all`. Example with CRC32 weights: `MAX_FILE_SIZE` → `MAX, AX_F, _FI, FILE_SIZ, IZE`, which is 5 lookups instead of 11 trigrams. GitHub's own example, with its weights: `arguments?` → `arg, rgu, gum` AND (`ume, ment`) OR `uments`.

**Regex to n-gram query.** CONFIRMED for the trigram version (AND within literals, OR across alternation branches, small classes expanded, large classes break the literal). The post does not say how sparse grams plug into the regex decomposition. INFERRED: run Cox's analysis with `trigrams(s)` replaced by `AND(build_covering(s))`. GitHub CONFIRMS that it runs "the same algorithm" at query time but keeps only covering grams, then combines AND/OR iterators.

### B5. Cursor's storage, freshness, and footprint

| Claim | Label |
|---|---|
| Two files. (1) A postings file holding every posting list back to back, flushed to disk during construction. (2) A lookup table: a sorted array of n-gram hashes, each with an offset into the postings file | CONFIRMED |
| Only the lookup table is `mmap`ed. A query binary-searches it, then reads postings at the offset. The design keeps editor memory "minimal" and is "very fast to load" | CONFIRMED |
| Keys are hashes. A collision makes a posting list broader but cannot produce wrong results, because verification follows | CONFIRMED. The hash width is not stated |
| Postings appear to be file IDs, with no positions | INFERRED. The post's figure shows file lists, and no positional data is described |
| The index is anchored to a git commit. User and agent edits are stored as a layer on top | CONFIRMED (blog and staff forum) |
| Files live in `.git/cursor/` as "binary files (not SQLite!)". The index is built from git-tracked content and updated incrementally with no periodic rescan. It is about half the size of the source | CONFIRMED (staff forum, Colin, 28 Jul 2026) |
| `.gitignore` is respected by construction. `.cursorignore` is enforced on the access path (results are filtered) | CONFIRMED (staff forum) |
| Speed: the docs say it "outperforms `ripgrep` on large codebases". The post gives no numeric speedup, index size, or build time | CONFIRMED (absence) |

### B6. Open questions (Part B)

- How the edit layer is indexed: are dirty files always scanned, or kept in a small in-memory index?
- The hash width, posting encoding (delta/varint), max gram length, case-folding strategy, and Unicode handling.
- Whether the frequency table is byte-based or char-based, and how ties in weights are broken.
- How very common literals, `-i`, and `.*`-heavy patterns are planned, and whether there is a cost-based fallback to a full scan.
- Build time and memory on large repos, and how the base commit moves forward (rebuild or merge).

---

## Local implementation recipe for Odessus

Design stance (INFERRED, applied to Odessus):
- Everything runs locally on one Mac, so Cursor's server-trust machinery collapses into simpler pieces. Content proofs become a SQL join against the caller's **view**. Simhash reuse becomes **content addressing by git blob id**: any blob already indexed for any worktree is reused for free.
- Given A0, build the **regex index first**. Make embeddings an optional Phase-5b feature, enabled only if an Odessus retrieval eval shows a win (D10).

### R0. Units and identities

- `blob_oid`: the git blob SHA-1 (or SHA-256 for sha256 repos) of the file bytes, `sha1(b"blob %d\0" % len(data) + data)`. Clean files get it free from `git ls-tree`, and dirty files from `git hash-object --stdin-paths`, which does not write without `-w`.
- `view`: an immutable mapping `path → (mode, blob_oid)` for one worktree state or checkpoint. Its identity is its Merkle root (`view_root`).
- Every search answer is a list of `(path, line range)` pairs whose `blob_oid` is in the caller's view. Nothing outside the view is ever returned. This is the local equivalent of a content proof.

### R1. SQLite schema (`index.sqlite`, WAL mode, `PRAGMA mmap_size=1<<30`)

```sql
CREATE TABLE blob (
  blob_no   INTEGER PRIMARY KEY,           -- dense ordinal used in postings
  oid       BLOB NOT NULL UNIQUE,          -- 20/32-byte git oid
  size      INTEGER NOT NULL,
  kind      INTEGER NOT NULL,              -- 0 text, 1 binary, 2 too-large, 3 excluded
  gram_ver  INTEGER,                       -- sparse-gram params version indexed (NULL = not yet)
  chunk_ver INTEGER                        -- chunker version chunked (NULL = not yet)
);

-- Shared, deduplicated tree storage: one row per (tree, entry). Trees are content-addressed,
-- so all views/worktrees share unchanged subtrees.
CREATE TABLE tree_entry (
  tree_oid BLOB NOT NULL, name BLOB NOT NULL, mode INTEGER NOT NULL,
  child_oid BLOB NOT NULL,                 -- blob oid or subtree oid
  PRIMARY KEY (tree_oid, name)
) WITHOUT ROWID;

CREATE TABLE view (
  view_id INTEGER PRIMARY KEY, worktree TEXT, label TEXT,     -- e.g. 'wt:plan-17', 'ckpt:abc'
  root_oid BLOB NOT NULL, base_commit BLOB, created_at INTEGER,
  simhash INTEGER                          -- optional, R4
);
-- Flattened membership for fast joins (materialized per view; rebuilt by diff, R3).
CREATE TABLE view_file (
  view_id INTEGER NOT NULL, path BLOB NOT NULL, blob_no INTEGER NOT NULL,
  PRIMARY KEY (view_id, path)
) WITHOUT ROWID;
CREATE INDEX view_file_blob ON view_file(view_id, blob_no);

-- Regex index: postings stored per immutable segment (R7).
CREATE TABLE gram_segment (seg_id INTEGER PRIMARY KEY, gram_ver INTEGER, n_blobs INTEGER,
                           state TEXT CHECK (state IN ('live','merging','dead')));
CREATE TABLE gram_posting (
  gram INTEGER NOT NULL,                   -- signed 64-bit hash of the gram bytes
  seg_id INTEGER NOT NULL,
  blobs BLOB NOT NULL,                     -- delta+varint sorted blob_no list
  n INTEGER NOT NULL,
  PRIMARY KEY (gram, seg_id)
) WITHOUT ROWID;

-- Semantic (optional): content-addressed chunks and embeddings.
CREATE TABLE chunk (chunk_id BLOB PRIMARY KEY, lang TEXT, n_bytes INTEGER) WITHOUT ROWID;
CREATE TABLE blob_chunk (
  blob_no INTEGER NOT NULL, ord INTEGER NOT NULL, chunk_id BLOB NOT NULL,
  start_line INTEGER, end_line INTEGER, start_byte INTEGER, end_byte INTEGER,
  PRIMARY KEY (blob_no, ord)
) WITHOUT ROWID;
CREATE INDEX blob_chunk_by_chunk ON blob_chunk(chunk_id);
CREATE TABLE embedding_key (vec_rowid INTEGER PRIMARY KEY, chunk_id BLOB NOT NULL,
                            model_id TEXT NOT NULL, UNIQUE (chunk_id, model_id));
-- sqlite-vec: CREATE VIRTUAL TABLE vec_chunk USING vec0(embedding float[D]);  rowid = vec_rowid
```

Sizing note (INFERRED): `view_file` at 50k files is about 50k rows per view. Materialize it only for **active** views (live worktrees and the latest checkpoint). Older checkpoints keep only `root_oid` and can be re-materialized from `tree_entry`.

### R2. Building a Merkle view from git

1. List clean entries at HEAD: `git ls-tree -r -t -z --full-tree HEAD`. This returns every blob and subtree with its oid, so the clean tree's Merkle structure is free. Insert it into `tree_entry` (skip trees already present; trees are immutable).
2. Find changed paths: `git status --porcelain=v2 -z --untracked-files=all` (respects `.gitignore`), plus exclusions (secret patterns, `.odessusignore`, binaries, size > N MB). The exclusions are applied **here**, at the view, so excluded files never exist for search. That is stricter than Cursor's access-path filter.
3. Hash the dirty and untracked files: `git hash-object --stdin-paths` (read-only), or hash in Python with the blob header. Mode comes from `os.lstat`. Symlinks are mode `120000`, and their blob is the link target.
4. Rebuild only the trees on the paths of changed entries, bottom-up. Use git's tree encoding (`b"%o %s\0" % (mode, name) + raw_oid`, entries sorted with directories compared as `name + "/"`), and `oid = sha1(b"tree %d\0" % len(body) + body)`. Unchanged sibling subtrees keep their HEAD oids, so the cost is O(changed paths × depth).
5. `root_oid` is the new root tree oid. It is byte-identical to what `git add -A && git write-tree` would produce on a temp index, and this approach writes nothing to the user's object DB.
6. If `root_oid` equals an existing view's root, reuse that view and stop.

Freshness: FSEvents on each active worktree, debounced at about 200 ms, marks paths dirty. Steps 3–5 run on just those paths. A "dirty-since-last-view" set is kept in memory and is used at query time (R9).

### R3. Tree diff walk (the divergence walk)

```python
def diff_trees(a_oid, b_oid, prefix=b""):
    """Yield (path, old_blob|None, new_blob|None). Descend only where oids differ."""
    if a_oid == b_oid:
        return
    a = entries(a_oid)   # {name: (mode, oid)} from tree_entry; {} if a_oid is None
    b = entries(b_oid)
    for name in sorted(a.keys() | b.keys()):
        ea, eb = a.get(name), b.get(name)
        p = prefix + name
        if ea and eb and ea[1] == eb[1] and ea[0] == eb[0]:
            continue                                   # identical subtree/blob: skip
        a_is_tree = ea and ea[0] == 0o40000
        b_is_tree = eb and eb[0] == 0o40000
        if a_is_tree or b_is_tree:
            yield from diff_trees(ea[1] if a_is_tree else None,
                                  eb[1] if b_is_tree else None, p + b"/")
        if ea and not a_is_tree or eb and not b_is_tree:
            yield (p, ea[1] if ea and not a_is_tree else None,
                      eb[1] if eb and not b_is_tree else None)
```

Uses:
- **Materialize view B from view A:** copy A's `view_file` rows and apply the diff (`INSERT`/`DELETE`/`UPDATE` of changed paths only).
- **Plan the indexing work:** every `new_blob` whose `gram_ver` or `chunk_ver` is NULL or stale goes onto the low-priority scheduler queue.
- When both trees exist in the git object DB (commits and checkpoints), `git diff-tree -r -z --no-renames A B` is an equivalent, faster walk.

### R4. Simhash over file hashes (optional; for cross-clone seeding)

Inside one repo, content addressing makes reuse automatic. A new worktree's view is about 100% indexed blobs. Simhash only matters when Odessus meets an **unrelated clone or import** of a codebase it already indexed (for example, the same project cloned at another path with different history), and you want to pick which existing view to diff against for progress reporting.

```python
def simhash64(blob_oids) -> int:
    v = [0] * 64
    for oid in blob_oids:                      # features = file-content hashes (as Cursor states)
        h = int.from_bytes(hashlib.blake2b(oid, digest_size=8).digest(), "little")
        for i in range(64):
            v[i] += 1 if (h >> i) & 1 else -1
    return sum(1 << i for i in range(64) if v[i] > 0)

def similarity(a: int, b: int) -> float:       # ≈ 1 - θ/π between the two set-indicator vectors
    return 1 - bin(a ^ b).count("1") / 64
```

- **Lookup:** a linear scan with popcount over `view.simhash` (thousands of views at most). Then confirm with an exact overlap from SQL: `SELECT count(*) FROM view_file a JOIN view_file b USING(blob_no) WHERE a.view_id=? AND b.view_id=?`.
- **Threshold:** start at about 0.9, near Cursor's 92% average, and calibrate.
- Seeding needs no copy step, because blobs and chunks are shared rows. The "copy" is just materializing `view_file`.

### R5. Content-addressed chunk store (semantic, optional)

1. For each new text blob (from R3), parse it with tree-sitter by language. Emit top-level syntactic units (functions, classes, methods), split anything over a token budget at child boundaries, and merge tiny siblings. The constants are INFERRED: about 64–512 tokens per chunk and no overlap.
2. `chunk_id = sha256(b"odx-chunk\0" + CHUNKER_VER + b"\0" + lang + b"\0" + chunk_bytes)`. Line and byte ranges go in `blob_chunk`, not in the id, so the same function body at a different offset shares one embedding.
3. Embed only `(chunk_id, model_id)` pairs missing from `embedding_key`. This is Cursor's "cache by chunk content." A model change keys new rows and leaves the old ones for GC.
4. GC: delete a chunk once no live blob references it, and delete a blob once no materialized view or checkpoint root reaches it (mark-and-sweep from `view.root_oid`).

### R6. View-filtered search (semantic and lexical)

```python
def semantic_search(view_id, query, k=20, overfetch=8):
    qv = embed(query)
    want = k
    while True:
        rows = vec_knn(qv, k=want * overfetch)                 # [(vec_rowid, dist)]
        hits = sql("""
          SELECT vf.path, bc.start_line, bc.end_line, vf.blob_no, d.dist
          FROM knn d JOIN embedding_key ek ON ek.vec_rowid = d.rowid AND ek.model_id = :m
          JOIN blob_chunk bc ON bc.chunk_id = ek.chunk_id
          JOIN view_file vf ON vf.view_id = :v AND vf.blob_no = bc.blob_no   -- the 'content proof'
          ORDER BY d.dist""")
        hits = dedupe_by(hits, key=lambda h: (h.path, h.start_line))
        if len(hits) >= k or want * overfetch >= MAX_K:
            break
        want *= 4                                               # filter dropped too much; widen
    return [read_lines_checked(h) for h in hits[:k]]

def read_lines_checked(h):
    data = read_file(h.path)
    if git_blob_oid(data) != oid_of(h.blob_no):                 # file changed after the view was built
        return h.with_flag("stale")                             # or re-chunk the file on the fly
    return h.with_text(lines(data, h.start_line, h.end_line))
```

- Lexical and regex hits (R9) pass through the same `view_file` join.
- Hybrid ranking: run regex/FTS hits, exact symbols, and k-NN, then fuse with reciprocal rank (`score = Σ 1/(60 + rank_i)`), then optionally rerank.
- Readiness: report `lexical-only` until `chunk_ver`/embedding coverage of the view's blobs reaches the threshold. Cursor's threshold was 80%.

### R7. Regex index: n-gram selection and storage

**Normalization.** Index the **ASCII-case-folded bytes** of each text blob. Fold only bytes `A–Z`, so UTF-8 is untouched. Case-sensitive queries fold their grams too. The index is then a superset, and verification restores exactness. This costs one index instead of zoekt-style variant expansion (INFERRED choice).

**Weights.**
- Build a `uint32[65536]` table indexed by `(b0 << 8) | b1`.
- `freq_rank` comes from pair counts over a large neutral code corpus (shipped as a versioned data file, like Cursor's "couple terabytes" table) or, as a fallback, over the user's repos at first build.
- `weight[p] = (rarity_rank(p) << 16) | (crc32(p) & 0xFFFF)`. Rarer pairs score higher, and the CRC part breaks ties between *different* pairs deterministically.
- Repeated identical pairs still tie. The strict-inequality rule handles that (see the stack's tie-pop).
- Freeze the table per `GRAM_VER`. Changing it means a full rebuild.

**`build_all`.** Verified against brute force in a scratch test:

```python
MAX_LEN = 32                                   # cap; grams longer than this are not indexed

def sparse_gram_spans(b: bytes, W, max_len=MAX_LEN):
    """Yield (start, end) byte spans of all sparse n-grams (len >= 3, <= max_len)."""
    n = len(b)
    if n < 3:
        return
    p = [W[(b[k] << 8) | b[k + 1]] for k in range(n - 1)]   # pair weights
    st = []                                                   # strictly decreasing weights
    for k in range(n - 1):
        while st and p[st[-1]] < p[k]:
            j = st.pop()
            if k - j + 2 <= max_len:
                yield (j, k + 2)
        if st:
            j = st[-1]
            if k - j + 2 <= max_len:
                yield (j, k + 2)
            if p[j] == p[k]:
                st.pop()                       # equal edge can't bound any longer gram
        st.append(k)

def gram_hash(g: bytes) -> int:                # 64-bit signed for SQLite INTEGER
    return int.from_bytes(hashlib.blake2b(g, digest_size=8).digest(), "little", signed=True)

def index_blob(data: bytes) -> set[int]:
    f = data.translate(ASCII_FOLD)
    return {gram_hash(f[a:b]) for a, b in sparse_gram_spans(f, W)}
```

- Each file emits fewer than 2n spans (measured max 1.9n). Per-file de-duplication shrinks that further.
- Pure Python handles about 1–3 MB/s per core (INFERRED estimate), so build in parallel with `ProcessPoolExecutor` on the low-priority scheduler.
- If profiling demands it, move `sparse_gram_spans` plus hashing into a small native extension. The function interface stays the same.
- Skip binary files (NUL in the first 8 KB), files over 2 MB, and minified lines over 4 KB. Mark them `kind`, and **always** hand them straight to verification as candidates, so the index never hides a match.

**Segments (LSM-style, Cursor's "commit base plus edit layer").**
- **Base segment:** all blobs of the worktree base commit. Built once, then reused by every worktree on that base.
- **Delta segments:** small segments for new blobs that come from edits, agent writes, or new commits. Flush when about 256 pending blobs accumulate, or after 2 s idle.
- **Write path:** accumulate `gram → sorted list[blob_no]` in memory, then write one row per gram (`gram, seg_id, varint_delta(blobs), n`) in a single transaction.
- **Merge:** when there are more than about 8 live delta segments, k-way merge them, plus optionally the base, into a new segment, flip the states, and delete the old rows. Postings for blobs that no live view reaches are dropped during the merge.
- **Upgrade path:** move a segment to Cursor's exact layout (a sequential postings file plus an mmap'd sorted `(u64 hash, u64 offset, u32 n)` table, searched with `numpy.searchsorted` on `np.memmap`) without changing the query layer. Cursor chose binary files over SQLite for this reason. Start in SQLite for transactional simplicity, and switch if `gram_posting` lookups dominate the profile.

### R8. Query planning from the regex AST

Parse with the stdlib: `re._parser.parse(pattern, flags)`. This is private but has been stable since 3.11, and the repo requires ≥3.11. Any parse error or unsupported construct falls back to `ANY` (a full scan with rg), so correctness never depends on the planner. Note that ripgrep uses Rust regex syntax. Verification still runs **rg** (R9), so the planner only has to be *conservative*, never exact.

```python
from dataclasses import dataclass
ANY = ("any",)                                  # matches all blobs
def AND(*xs): xs=[x for x in xs if x != ANY]; return ANY if not xs else xs[0] if len(xs)==1 else ("and", tuple(xs))
def OR(*xs):  return ANY if ANY in xs else xs[0] if len(xs)==1 else ("or", tuple(xs))

MAX_SET, MAX_CLASS = 32, 8

@dataclass
class Info:
    emptyable: bool
    exact: set[bytes] | None      # None = unknown
    prefix: set[bytes]
    suffix: set[bytes]
    match: tuple

def grams_of(s: bytes):           # sparse-gram replacement for Cox's trigrams(s)
    if len(s) < 3:
        return ANY
    return AND(*(("gram", gram_hash(s[a:b])) for a, b in covering_spans(s)))

def covering_spans(s: bytes):
    spans = set(sparse_gram_spans(s, W))
    return sorted(sp for sp in spans
                  if not any(o != sp and o[0] <= sp[0] and sp[1] <= o[1] for o in spans))
    # optional: greedy interval cover on these to drop redundant overlaps

def set_grams(ss):                # OR over strings in a set
    return OR(*(grams_of(s) for s in ss)) if ss else ANY
```

Node rules (Cox §B2, with `grams_of` in place of trigrams). Fold every literal byte to lower case first:

| Node (`re._parser` op) | Info |
|---|---|
| `LITERAL c` | exact = prefix = suffix = {c}, match ANY |
| `IN [...]` with ≤ `MAX_CLASS` members (expand `RANGE`, fold case) | exact = set of members |
| `IN` (large or negated), `ANY`, `NOT_LITERAL`, `CATEGORY` | exact unknown, prefix = suffix = {""}, not emptyable, match ANY |
| `AT` (anchors, `\b`) | treat as the empty string |
| `SUBPATTERN`, `ATOMIC_GROUP` | recurse |
| `BRANCH` | union of exact/prefix/suffix, OR of the matches |
| `MAX_REPEAT`/`MIN_REPEAT`/`POSSESSIVE_REPEAT (lo, hi, e)` | lo = 0: as `e*`, or as `e?` when hi = 1. lo ≥ 1: as `e+`, keeping exact when lo = hi ≤ 3 (cross product, capped) |
| `GROUPREF`, `ASSERT`, `ASSERT_NOT` | ANY / empty (conservative) |
| Sequence | fold left with the concatenation rule |

- Before trimming any set, save its information: `match = AND(match, set_grams(prefix), set_grams(suffix))`, or `AND(match, set_grams(exact))` when exact is about to become unknown.
- Trim rules: exact over `MAX_SET` becomes unknown. A prefix/suffix set over `MAX_SET` keeps the longest common shortened forms (drop the last or first byte until the set is small enough), and longer strings that extend another member are dropped.
- **Final query:** `AND(info.match, set_grams(info.exact) if info.exact else AND(set_grams(info.prefix), set_grams(info.suffix)))`. Then simplify: flatten nested AND/OR, de-duplicate, and absorb (`a OR (a AND b)` → `a`).
- Flags: `-F` gives the literal directly (`grams_of`). `-i` needs nothing extra, because the index is folded. `-w` is ignored for grams. A multiline pattern is handled the same way.

**Plan evaluation (cost-based, always sound).**

```python
def evaluate(q, view_id) -> set[int] | None:     # None = ANY (all blobs)
    if q == ANY: return None
    kind = q[0]
    if kind == "gram":
        return postings_union_over_live_segments(q[1])          # set[blob_no]
    kids = q[1]
    if kind == "or":
        out = set()
        for k in kids:
            r = evaluate(k, view_id)
            if r is None: return None
            out |= r
        return out
    # AND: order by estimated size (sum of n across segments), skip terms that can't help
    est = sorted(kids, key=lambda k: estimate(k))
    acc = None
    for k in est:
        if acc is not None and estimate(k) > 0.5 * N_BLOBS_IN_VIEW:
            break                                 # dropping AND terms only widens: still sound
        r = evaluate(k, view_id)
        if r is None: continue
        acc = r if acc is None else acc & r
        if not acc: return set()
    return acc
```

### R9. Verification and the agent grep tool

1. `cands = evaluate(plan)`. If the result is None, or covers more than about 30% of the view's text blobs, skip the index and run `rg` over the worktree with the user's flags. That is cheaper than passing a huge argv.
2. Otherwise, take the paths: `SELECT path FROM view_file WHERE view_id=? AND blob_no IN cands`. Add (a) every path in the in-memory dirty-since-last-view set, which closes the FSEvents-to-index gap that Cursor covers with its "edits layered on top," and (b) every path whose blob `kind` is binary, too large, or unindexed.
3. Run `rg --json <flags> -e PATTERN -- <paths…>` in argv batches of about 200 KB, in parallel. Using rg itself as the verifier keeps regex semantics identical to the agents' own grep. Results are absolute paths in the caller's worktree, so the view boundary holds.
4. **Expose it** as an Odessus tool, `odessus grep` plus an MCP `grep` tool, and point supervised CLIs at it where their config allows. Cursor's win came from making the *agent's* grep use the index. Odessus does not own Claude Code's or Codex's built-in grep, so the gain only lands when the agent calls Odessus's tool. This is INFERRED and still needs a per-adapter check.

### R10. Acceptance tests

- **Oracle equivalence:** for random repos and a corpus of about 500 regexes (literals, classes, alternations, `-i`, `-w`, `-F`, anchors, repeats, and unparseable patterns), `odessus grep` must equal `rg` on the same worktree. The index may only ever produce false positives.
- **`build_all`:** the monotonic stack equals the O(n²) brute force on random weight arrays, including ties and `max_len`.
- **Covering soundness:** for random D and random substrings Q of D, `covering_spans(Q) ⊆ build_all(D)` and the spans cover Q.
- **Freshness:** edit a file, then grep immediately (before the delta flush). The new match must appear, and the deleted match must disappear.
- **View isolation:** a blob that exists only in plan A's worktree never appears in plan B's results, for regex or semantic search. This mirrors Cursor's content-proof guarantee.
- **Unit check:** the git-compatible tree oid from R2 equals `git write-tree` on a temp index for the same state.
- **Exclusions:** secret-pattern files never get a `blob` row with `kind=0`, and they never appear in any result.
- **Performance targets** (INFERRED, set them after the first profile): a new worktree on an indexed base is searchable in under 1 s, which is Phase 5's criterion. p50 `odessus grep` is 5× or more faster than `rg` on a repo of 50k+ files. Index size is no more than about 1× the source; Cursor reports about 0.5×.

---

## Sources

Primary (Cursor):
- Securely indexing large codebases, J. Stribling, 27 Jan 2026: https://cursor.com/blog/secure-codebase-indexing
- Fast regex search: indexing text for agent tools, V. Marti, 23 Mar 2026: https://cursor.com/blog/fast-regex-search
- Improving agent with semantic search, S. Heule, E. Jia, N. Jain, 6 Nov 2025: https://cursor.com/blog/semsearch
- Docs, Search (Instant Grep, local index, no embeddings): https://cursor.com/docs/agent/tools/search (the same content is served at https://cursor.com/docs/context/semantic-search)
- Changelog 2.1, Instant Grep (Beta), 21 Nov 2025: https://cursor.com/changelog/2-1
- Security page (no indexing section as of 2026-10-19): https://cursor.com/security
- Enterprise privacy and data governance: https://cursor.com/docs/enterprise/privacy-and-data-governance
- Data use: https://cursor.com/data-use
- Forum staff replies on retiring semantic indexing and on Instant Grep internals (Jul–Aug 2026):
  - https://forum.cursor.com/t/what-do-you-think-about-cursor-removing-the-codebase-indexing-settings/165899
  - https://forum.cursor.com/t/delete-index-button-disappeared/166835

Primary (vendors, papers, tools cited by the posts):
- turbopuffer write API (`copy_from_namespace`, `branch_from_namespace`): https://turbopuffer.com/docs/write
- turbopuffer architecture: https://turbopuffer.com/docs/architecture
- turbopuffer Cursor customer page (now redirects to /customers; content seen only via search snippets): https://turbopuffer.com/customers/cursor
- Zobel, Moffat, Sacks-Davis, *Searching Large Lexicons for Partially Specified Terms using Compressed Inverted Files*, VLDB 1993: https://www.vldb.org/conf/1993/P290.PDF
- Russ Cox, *Regular Expression Matching with a Trigram Index*, 2012: https://swtch.com/~rsc/regexp/regexp4.html
- google/codesearch: https://github.com/google/codesearch
- Zoekt design: https://github.com/sourcegraph/zoekt/blob/main/doc/design.md
- N. Elhage, *Regular expression search with suffix arrays*, 2015: https://blog.nelhage.com/2015/02/regular-expression-search-with-suffix-arrays/
- livegrep: https://livegrep.com/search/linux
- ClickHouse `sparseGrams` functions: https://clickhouse.com/docs/sql-reference/functions/string-functions#sparseGrams. Text indexes: https://clickhouse.com/docs/engines/table-engines/mergetree-family/textindexes
- T. Clem, *The technology behind GitHub's new code search*, 2023: https://github.blog/engineering/architecture-optimization/the-technology-behind-githubs-new-code-search/
- ripgrep: https://github.com/BurntSushi/ripgrep

Secondary (used only where marked HISTORICAL or INFERRED):
- Simon Willison, *Cursor: Security*, 11 May 2025 (quotes the old cursor.com/security indexing section): https://simonwillison.net/b/8682
- Engineer's Codex, *How Cursor Indexes Codebases Fast*, 10 May 2025: https://read.engineerscodex.com/p/how-cursor-indexes-codebases-fast
- Towards Data Science, *How Cursor actually indexes your codebase* (fetch blocked, HTTP 403; seen via search snippet): https://towardsdatascience.com/how-cursor-actually-indexes-your-codebase/
- M. Gupta, *How Does Cursor Index Your Codebase?*, 16 Jun 2026: https://manthanguptaa.in/posts/how_cursor_index_your_codebase/
- Docs and policy change trackers: https://techdevnotes.com/releases/cursor-docs/20260708-002019Z-1e3c41c105b9 and https://conductatlas.com/change/2026-08-29-cursor-cursor-security-practices-4722/

Reproduction: a scratch script (not committed) checked `zlib.crc32` pair weights against the fast-regex-search widget (`MA` = `0x5D552B1`, 17 grams for `MAX_FILE_SIZE`) and ClickHouse's `sparseGrams('alice', 3)`. It also checked the R7 stack against brute force and the R8 covering-subset property over 3,000 random trials.
