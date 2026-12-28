Rules for every step:
- Your shell commands run in a sandbox where the only place you can write is your folder for this review, `{folder}`. `TMPDIR` points to it. The repo is read-only.
- Make temporary folders inside your folder by path, such as `mktemp -d "{folder}/tmp.XXXXXX"`. A plain `mktemp -d` is refused.
- Run tests, and any wrong version of the code, in a copy made there: `copy=$(mktemp -d "{folder}/copy.XXXXXX") && git archive HEAD | tar -x -C "$copy"`, then work in `$copy`.
- In the copy, run tests with the repo's existing environment and install nothing, such as running the repo's `.venv/bin/python` with `-m pytest` from `$copy`. First check that the code under test loads from `$copy`, not from the repo: an editable install can load the repo's code instead.
