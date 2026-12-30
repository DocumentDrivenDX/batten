# Failure modes from a recorded build session

Source: an evaluation of a recorded build session (three workspaces, one coordinator chat, summarised in the pull request that added this skill). Each item says what happened and what to do instead.

| Seen | Do instead |
|---|---|
| The brief said "build a small app". The worker added a CLI `digest` command to the approval desk. The user then asked for a web UI. | Ask at the start whether the app is new or an extension, and CLI, web or both. Decision 1. |
| The user asked for a "bab" and the coordinator guessed "database", then searched the repository to find that a `.bab` is a bundle. | A `.bab` is the ZIP in CONTRACT-015. Build it with `prepare_databricks_app.py`; the quickstart does not make one. |
| Two workers started the same job in parallel, one on a local model that failed twice on a memory guard and left no change. | Start one worker per app. Give a bounded task and name the files to read. |
| A category field was added by editing `approval.umf.json` with a script, then a re-seed with `init`. | Decide the model first. Re-admission allows only nullable or literal-default fields (hosting-local). |
| `scripts/check.py` stopped at `ty check` with 89 diagnostics and was reported as "not clean" without a comparison to `main`. | Run it on a clean checkout of `main` first, then report the difference. |
| A GraphQL test failed with a JSON decode error. The worker stashed work to test `main`, using a bare `git stash push`. | Compare against `main` in a second worktree. Do not stash in a shared repository. |
| Shell loops failed under zsh word splitting, and `submit` returned `invalid` until a `--key` UUID was added. | Every changing operation needs a replay key (hosting-databricks, "Your own routes"). Use a script file. |
| Workflows were offered as a feature of the platform. | ADR-020 is Proposed and unbuilt. Offer operations with roles. |
| The user was offered six directions for "much more complex". | Offer the decisions in the table, each with a default, then build one slice. |
