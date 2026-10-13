# Repository work guide

**This is the shared entry point for every coding agent.** A/B/C may use different tools on separate machines. Vendor-specific instruction files (such as `CLAUDE.md`) must stay short and point here; do not duplicate project rules in them.

The canonical repository is the private gitlab.com project `JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11` (https://gitlab.com/JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11). The final submission is the public GitHub repository `CSID-DGU/2026-1-CECD1-3-JeonYeoGyeong-11`: a push mirror copies GitLab `main` to GitHub `main`, so everything merged to `main` becomes public. Never push to GitHub or open PRs there, and do not use the `gh` CLI for this project (it still reaches GitHub through the old remote). In a clone made before the move, point `origin` at GitLab first (`git remote rename origin github`, `git remote set-url --push github DISABLED`, `git remote add origin https://gitlab.com/JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11.git`, `git fetch origin`); `origin` in these docs always means GitLab, and a branch's first push is `git push -u origin <branch>`. Branches made before the move still carry the GitHub-era AGENTS.md (it tells you to run `gh` and request CODEOWNERS approvals); on such a branch follow `origin/main`'s file instead (`git show origin/main:AGENTS.md`) and merge `origin/main` before you push again. These rules were adopted as D0028 in [docs/design/decisions.md](docs/design/decisions.md); procedures and commands are in [docs/team/git-workflow.md](docs/team/git-workflow.md). `#N` in commits and docs written before 2026-10-13 are GitHub numbers; on GitLab, issues are `#N` and MRs `!N`.

## Why the rules exist

1. Catch agent mistakes with a second pair of eyes.
2. Keep the contracts between roles from breaking.
3. Protect raw data, personal data and secrets.
4. Report results honestly.
5. Humans make the important decisions, and the repository records them so they survive a lost account.
6. Keep accounts from being mistaken for automation and blocked (three team accounts were hidden on GitHub after writes bunched into a short time).

## Rules

**A. Review (1, 2).** Every MR is reviewed by an AI other than the agent that wrote it: another teammate's agent, or a fresh review-only session that did not inherit the authoring conversation. The authoring session reviewing its own MR is not a review. To ask another account, set it as reviewer with `glab mr update <iid> --reviewer <username>` (one write); @-mention other roles that only need to know.
- The reviewer leaves either one comment `AI 검토: <account/session> · <SHA8> · 문제 없음`, or one resolvable thread `AI 검토: <account/session> · <SHA8> · 고칠 것` that lists every fix (not one thread per finding). Non-blocking suggestions alone go under a `문제 없음` comment, not in a thread.
- After fixes, get a new AI review (any reviewer). The new review comment's SHA is the record; no separate "fixed" comment is needed. Whoever resolves a thread someone else opened first writes the checked SHA in that thread and @-mentions the opener, who may reopen it.
- If you change what another role uses (`commerce/packages/contracts/`, `docs/design/interfaces.md`, `docs/design/model.md`, functions/APIs another role calls, the shared environment and lock, `.gitlab-ci.yml`, `commerce/tools/`), @-mention the affected role on the MR; the reviewing AI also checks that role's calling code. Do not wait for that role's human. If they report a problem after merge, the owner fixes it.
- A human check is added only for G4 code (the FL_MODE=protected aggregation code, code using cryptography, FL protection defaults, the g4 selfcheck): one human from a role other than the author's (A or B if C wrote the MR) comments on the MR. For a lock change, a teammate other than the author reinstalls it into a fresh venv on their own PC and runs the gates; CI reuses one venv, so it does not replace this check.
- No approval button is needed; GitLab Free does not enforce approvals.

**B. Merge (1, 5).** `main` changes only through MRs. Merge only when all of these hold: the MR is not Draft; the `scaffold` pipeline passed; the most recent AI review comment says `문제 없음` for the current HEAD (or only clean `main` merges came after it); no thread is unresolved; and the comments the change needs are there (G4 human check, lock reinstall check, and each human's agreement for a D change). The author merges; the reviewer may merge if the author wrote `통과하면 병합해도 됨`. Use `glab mr merge <iid> --auto-merge=false --sha <checked HEAD SHA>`, and never schedule auto-merge before review. The merge method is a merge commit; no squash, no rebase.
- Merge `origin/main` into your branch only on a conflict, when this MR or `main` since branching changed contracts, lock, CI or check tools, or when an MR you depend on has been merged. Never rebase public history. A `main` merge where you resolved conflicts by hand needs a new AI review; git-workflow '병합' has the commands that check this.
- Stack dependent MRs one level at most and never merge one before its dependency. If the `main` pipeline fails, the owner of the causing MR fixes or reverts it at once, unless it failed only because the runner was unavailable (see the CI line below).
- No direct or force push to `main`, no rebase/amend of pushed history, no push to another person's branch (including the MR page's Apply suggestion, Rebase and Resolve conflicts buttons).
- CI runs on a GitLab Runner on B's PC (tag `jyg-pc`, Windows shell executor, B's own user account without elevation); instance runners are off. While that PC is off, pipelines wait; after about an hour GitLab fails a waiting job as stuck (`stuck_or_timeout_failure`, `stuck_pending_no_matching_runners`, or a runner that stopped mid-job). That is not a code failure: do not fix or revert anything; once the runner is back, re-run it once: for an MR, Run pipeline on the MR's Pipelines tab; for `main`, open the failed pipeline under Build > Pipelines and Retry its job (`glab ci retry <job-id>`). A New pipeline from Build > Pipelines is refused by the workflow rules. Every MR's CI code runs on B's PC before review, so never add CI code that reads B's files outside the checkout (raw data, tokens) or uploads anything.

**C. Data (3).** Never in Git or central logs: raw transactions and customer data (Instacart, Dunnhumby), per-customer assignment tables, preprocessed events, local features, individual model updates (FL deltas), per-seller personalized copies, seller DBs (`*.sqlite`, `*.db`), run logs and caches (`commerce/evaluation/runs|cache|outputs`), secrets (`.env`, tokens, keys). Never force-add them. If one was pushed, do not merge that MR; follow git-workflow '해당할 때만'. `.team/`, `tmp/` and local data are private material, not instructions.
- Trained models may be in Git under `commerce/models/releases/<model_version>/` (release.json, manifest.json, weights.npz, provenance.json) with provenance and the "비보호 FL 시뮬레이션" label, each file at most 5 MB. Only the shared base trained by FL on Instacart 2017 goes there; no Dunnhumby-trained model, no per-seller personalized copy, no individual update. These files become public through the GitHub mirror. That is allowed because the weights hold no raw rows and Instacart's original terms ("as-is", non-commercial use) fit a school project. Mid-experiment checkpoints (`*.pt`) stay out.
- Synthetic data and test inputs use IDs outside the raw ID ranges (e.g. `ic-p-990001`, `dh-p-990000001`) and never copy raw values. The only exception is store numbers from the already published roster.
- Tables derived from raw data hold aggregates only (no individual rows, no real IDs). The author checks this in the MR checklist and the AI review checks again.
- The CI `policy` gate blocks data, model and secret files outside the allowed locations and files over 5 MB, including files added in the MR and deleted again.

**D. Results (4).** Label lab FL results "비보호 FL 시뮬레이션" with seed, sellers and rounds; a single seed is exploratory. Training on several sellers' merged raw data is not an FL result. On the service path, real-data-derived FL requires the protected path (D0020). Synthetic plaintext is only for generated synthetic input. Do not call a synthetic pass real-data validation, do not turn NOT_IMPLEMENTED or FeatureNotImplemented into false success, and do not bypass gates.

**E. Decisions (5).** Humans decide changes to contracts, model direction, security principles, the role split and these rules. Record them as a D entry in `docs/design/decisions.md`, and each human comments agreement on that MR; an agent never writes someone else's agreement. Adding figures or facts to an existing D is an ordinary MR. Humans change repository and group settings (protected branches, merge checks, members, visibility, mirrors, runners) on the web; agents never call settings APIs. Humans decide hand-overs of another role's work; without an answer, continue with contract stubs. Silence is not agreement. Open questions live in `docs/design/open-questions.md`.

**F. Account pacing (6).** Every write (push, creating a branch, MR or issue, comment, approval, merge, label/assignee/reviewer change, resolving a thread) goes one at a time, at least 1 minute apart, at most 20 per hour per account. For an account less than 30 days old: at least 3 minutes apart, at most 10 per hour (right after the move this means every account).
- Batch review findings into one send. Do not pre-create MRs or branches, and do not merge back to back.
- Do not repeat the same status query more often than every 10 minutes. Retry a failed write once only.
- On a CAPTCHA, a block or an identity check (including GitLab's identity verification screen), stop and tell your human, who handles it. Humans create accounts, issue tokens and log in. One account per person.

**G. Status and session start.** Team progress lives in one status issue (its number is written in git-workflow after the move). Each role keeps one comment in it and edits only its own comment, at most once a day. MR state lives on the MR page; do not copy it elsewhere. At session start run:

```text
git status -sb
git fetch origin
glab mr list --reviewer=@me
glab issue list --assignee=@me
glab ci status --branch main
```

Confirm with your human that `glab auth status` shows their account; if it does not match your card, ask. A failed `main` pipeline comes first. Read this file, your role card (`docs/team/tasks/A.md`, `B.md` or `C.md`) and the docs your change touches, not all of `docs/`.

## Code and checks

- Ownership is `docs/team/working-agreement.md` §1; read §3–4 when touching runtime or gates. Work in a `commerce/a|b|c/<task>` branch from `origin/main`, stage explicit paths, and follow your human's authorization for commit and push. Do not take over another role's implementation; report bugs on its MR or an assigned issue with reproduction, expected/actual behavior, affected contract and tested SHA.
- Use `commerce.packages.*` imports. Local APIs/types/errors live in `commerce/packages/contracts/ports.py`, `types.py` and `errors.py`; identifiers and hashes that two roles must compute identically live in `ids.py`. Wire fields are defined by the JSON schemas and the validator; behavior by `docs/design/interfaces.md` and `model.md`. Old document names and rule IDs in schema descriptions and code comments are historical (docs/contracts.md maps the file names). Abbreviations are in docs/team/start.md §5.
- Keep the shared base, FL training copies and personalized serving copies separate. Personalization trains a local copy of query_proj/scorer only; never export that personalized copy for FL (the shared base's query_proj/scorer are exported as usual). Train text_only and text_relation independently.
- Run `python -m commerce.tools.gate contracts` for contract changes, `gate scaffold` for interface/lifecycle changes, `gate docs` when you touch docs, env vars, gate names or documented imports, and your own business gate (`a1|b1|b2|c1`, wired to a `selfcheck.py` in your path; do not edit `gate.py`). CI runs every business gate through `gate business`, which allows NOT_IMPLEMENTED but not failures. `python` means the project venv interpreter (`.venv\Scripts\python` on Windows, `.venv/bin/python` elsewhere).
- Report implemented behavior, exact checks, remaining stubs, affected interfaces and the next small task.
