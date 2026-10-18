# Decision-Model Router — Viability Review

**Date:** 2026-10-19
**Status:** Draft for operator review — no code, no model downloads yet
**Host:** Apple M5, 24 GB unified memory, macOS 27.0.1 (LM Studio not running at check time)
**Parent:** `2026-10-19-native-macos-control-plane-plan.md` §5

## 1. The idea

Replace the generative LM Studio call in `router.py` with a **decision model**
(TypeSafe calls these "System One" models). Instead of generating JSON text,
the model reads a `state` and a set of typed questions (`choice`, `score`,
`noul` yes/no) and returns calibrated probabilities in a single forward pass.
That fits routing much better:

- no schema-violating output, so no retry/validation loop for invented
  profile ids (an option outside the criteria can't be returned);
- a probability for each option, so "confidence below threshold → ask the
  operator" becomes a real gate instead of a self-reported number;
- tens to hundreds of milliseconds instead of seconds;
- it can be trained on our own evidence.

**What it does not replace:** writing the plan (step titles, instructions,
acceptance checks) is generative work. That stays with a generative model
(LM Studio, or a connected agent in plan mode). The decision model makes the
*typed decisions around* the plan.

## 2. What Odessus would ask it

For each plan step (state = goal + step text + bounded repo profile + candidate
profile descriptions, under 8k tokens):

| Question id | Type | Options |
| --- | --- | --- |
| `agent` | choice | connected profile ids (≤ ~8 options), each described by its strengths |
| `sensitivity` | choice | `low` / `medium` / `high` → fed to `policy.decide`, never bypassing it |
| `needs_network` | noul | — |
| `writes_code` | noul | — (read-only steps get a read-only mount and no network) |
| `difficulty` | score | trivial → hard (picks model tier/effort) |
| `parallel_safe` | noul | — (combined with the index file-set check, never on its own) |
| `step_passed` | choice | `pass` / `fail` / `unclear` — reviews a run's diff summary + test output against its acceptance check |

Deterministic policy still has the final say. A low-confidence answer means
"ask the operator", never "pick the top option anyway".

## 3. Candidates and published numbers

All figures are vendor- or author-reported unless noted. None were measured on
this Mac yet.

| Model | Weights / license | Size | Local on M5 24 GB? | Accuracy evidence | Latency evidence | Trainable by us |
| --- | --- | --- | --- | --- | --- | --- |
| **Jev** (TypeSafe) | closed, hosted API only | not stated | **No** | reference model; Kev's held-out index 54.0; CLINC150+OOS 89.27, When2Call 80.97 | 524 ms median (Cloudflare's measurement) | No |
| **Clef** (Cloudflare) | open weights, Apache-2.0 | 27B (Qwen base) | **No** (≈51 GB+) | BANKING77 94.2, CLINC150+OOS 97.43, BFCL 98.47, When2Call 72.37 | 209 ms on H200 | Not practical locally; training data not public |
| **Clef-flash** | open weights, Apache-2.0 | 9B | Marginal: bf16 ≈ 18 GB while agents also need memory; no MLX/GGUF path documented | BANKING77 90.93, BFCL 98.76, but CLINC150+OOS 66.77 (weak at out-of-scope) | 38.8 ms on H200 | Heavy; no published recipe |
| **Kev-4B** (Jared Palmer) | Apache-2.0, Qwen3.5-4B base | 4B | **Yes** (MLX, auto-used by `kev.serve`) | new-source accuracy 0.817 / 0.838 (dev/test), Brier 0.269/0.242; held-out index 38.0 | **Apple M5: 721 ms for 5 questions, 136 ms with cached text** | **Yes**: `kev.train --init_from jaredpalmer/kev-4b`, JSONL labels |
| **Kev-0.8B** | Apache-2.0, Qwen3.5-0.8B base | 0.8B | **Yes**, very light | new-source 0.648 / 0.697, trained-source 0.827 / 0.838; held-out index 23.3 | 22.7 ms on L4 (no Mac number) | **Yes**, same recipe; cheapest to train often |
| **Laya / laya-mlx** (Convai) | Apache-2.0 encoder (ModernBERT-large / mmBERT-base) | 0.42B / 0.32B | **Yes**, native MLX, ~0.9 GB peak | base checkpoints near chance zero-shot on typed decisions (0.362); fine-tuned 0.766; poor beyond ~20 options; `score` weakest | **13.4 ms on M3 Max** (English), 7.4 ms (multilingual) | Yes, but recipe targets GPUs (2×T4 notebook), not Mac |
| **Strands Decider 2B** (Amazon) | Apache-2.0, weights + data + scripts | 2B | Yes (~153 ms on M3 MacBook) | JevBench v1 0.723 (hard: 0.505) | 115–153 ms | Yes |

Hard limits that matter for us:

- **Laya English context is 512 tokens.** A routing state (step text + repo
  profile + profile descriptions) won't fit. The multilingual checkpoint (1,024
  tokens, extendable to 8,192) fits but is less tested.
- **Kev 0.8B/4B/9B are validated to 8,192 tokens**, which is enough if the
  state is built from the index's bounded context (see the index doc).
- **"Train Clef more" isn't viable on this machine.** Clef is 27B; Clef-flash
  (9B) doesn't fit comfortably beside running agents and has no published
  fine-tuning recipe or training data. The trainable open option in the same
  family of ideas is Kev.

## 4. Recommendation

1. **Router engine: Kev, served locally (`kev.serve`, binds 127.0.0.1,
   `POST /v1/systemone`).**
   - Start with **Kev-4B** for accuracy. On the M5 it costs about 136 ms per
     cached step and about 721 ms cold, which is fine for once-per-step routing.
   - Move to **Kev-0.8B fine-tuned on Odessus data** once we have labels. Its
     zero-shot accuracy on unseen tasks (0.65–0.70) is too low to trust
     untrained. On trained-like sources it reaches 0.83, and that is the
     situation we create by training on our own decisions.
2. **Fast pre-gate: laya-mlx (multilingual checkpoint)** for cheap yes/no
   checks on short text, e.g. "does this request ask for network?" or "is
   this read-only?", before Kev runs. This is optional and only worth adding if
   Kev's latency is a measured problem.
3. **Plan writing: unchanged.** A generative model (LM Studio, or a connected
   agent in plan mode) writes the steps. Kev routes and gates them.
4. **Cloud models (Jev, hosted Clef) are opt-in only**, never the default:
   they break local-first and send repo context off the machine.

## 5. Training flywheel (how it gets better at *our* routing)

Odessus already writes `decision.json` / `router.json` evidence per session.
In the new model every plan step produces natural labels:

| Signal | Label for |
| --- | --- |
| Operator overrides the recommended agent | `agent` = operator's choice |
| Step accepted on first run vs rejected/retried | `agent`, `difficulty` |
| Policy blocked or operator raised sensitivity | `sensitivity` |
| Run attempted network and was denied/approved | `needs_network` |
| Acceptance check result vs operator review | `step_passed` |

- Export these as Kev JSONL (`state`, `questions`, `label`), holding out 10–20%.
- Fine-tune with `--init_from` (the Kev docs warn that training from base
  without it does much worse), evaluate with `kev.benchmark` (accuracy, Brier,
  calibration), and **promote a new checkpoint only if it beats the current
  one on the held-out set**. Promotion is a recorded, reversible step.
- Training runs off-box (Kev documents roughly $1 per Kev-4B run on a Modal
  H100) or locally for 0.8B. Repo text never leaves the machine unless you
  explicitly allow off-box training.

## 6. Benchmark we should run before committing

Published numbers come from other tasks. Before choosing, run a local
bake-off on a routing eval set built from this repo's tasks (start with about
150 hand-labeled steps):

| Measure | Pass bar (proposal) |
| --- | --- |
| `agent` accuracy vs operator label | ≥ 0.80 (Kev-4B), ≥ current LM Studio router |
| Brier / calibration on `agent` | better than the generative router's self-reported confidence |
| p50 latency per step on the M5 | ≤ 300 ms warm |
| Peak memory while 2 agents run | ≤ 6 GB for the router |
| Out-of-scope behaviour | "none of these agents fits" gets low confidence, not a confident wrong pick |

Candidates in the bake-off: current LM Studio generative router (baseline),
Kev-0.8B, Kev-4B, laya-mlx multilingual (only on the yes/no questions).

This needs model downloads (Kev-4B is several GB, Kev-0.8B and Laya under
1 GB) and `uv` environments, so nothing is fetched until you approve it.

## 7. Integration points

- `router.py` keeps its interface (`route()` → `RouterDecision`) behind a
  `RouterBackend` protocol: `LmStudioGenerativeBackend` (current) and
  `SystemOneBackend` (Kev/Laya-compatible `POST /v1/systemone`).
- Kev's server binds to localhost with optional bearer auth. The daemon starts
  it as a supervised child with a recorded PID, and health checks never trigger
  a download (T3's "no setup as a health-check side effect" rule).
- Evidence records model id, checkpoint digest, full probabilities, and the
  threshold applied, so every routing decision can be audited and replayed.

## Sources

- Kev: https://github.com/jaredpalmer/kev
- Laya model card: https://huggingface.co/convaiinnovations/laya
- laya-mlx runtime write-up: https://pyshine.com/Laya-Mlx-Apple-Silicon-Typed-Decisions/
- Clef vs Jev vs Strands Decider benchmarks: https://www.beri.net/article/cloudflare-clef-amazon-strands-decider-open-weight-decision-models-vs-jev-benchmarks-pricing
- Clef overview: https://www.eesel.ai/blog/cloudflare-clef
- Jev launch: https://letsdatascience.com/news/typesafe-ai-launches-jev-decision-model-889a38c0
