# Dependency Version Pinning Policy

## Python (uv + pyproject.toml)

Pin every dependency within a major version boundary: `>=X.Y,<X+1`. No unbounded upper pins.

After each intentional upgrade cycle, update the lower bound to the newly installed version.

Example: after upgrading FastAPI to 0.130.x, update `pyproject.toml` to `fastapi>=0.130,<1`.

Always commit `uv.lock` alongside `pyproject.toml` after any dep change.

**Git-sourced deps** (`notifier-client`, #232) are pinned by tag in `[tool.uv.sources]`, per the source repo's release doc. uv does not enforce the `>=` floor against a git source: the floor records intent, and the tag is the pin. To upgrade, change the tag, run `uv sync`, and raise the floor to match.

Upgrade cadence: Dependabot proposes bumps weekly ([below](#dependabot-361)). By hand: `uv lock --upgrade-package <pkg> && uv sync`, then update lower bounds.

### Auditing (#317)

Audit, lock and sync with **the host's uv**, and never let a different uv (`uvx uv@latest …`) rewrite `uv.lock`. Lock with the uv that the deploy's `uv sync` runs, so the resolution and the `revision` stamp are the ones it would write itself, and a lock diff carries no churn from a version mismatch. The concern isn't readability: the image's uv 0.10.4 reads uv 0.13.1's `revision = 5` (`uv lock --check` exits 0, measured for #318).

- **Where the host's uv lives (#318).** The standalone install is in `~/.local/bin`, and `/usr/local/bin/{uv,uvx}` symlink to it, so root and the units run the same binary.
- **Image-refresh caveat.** The image owns `/usr/local/bin`. If a refresh restores its own uv there, root and the units fall behind while `exedev` keeps the new one, so check `/usr/local/bin/uv --version` after any upgrade.

```bash
uv audit --frozen                       # all groups; add --no-dev for runtime only
uv lock --upgrade-package <pkg> …       # a full --upgrade can cross unrelated majors
uv self update                          # upgrade the host's uv; then `uv --version` via /usr/local/bin too
```

An advisory whose only fix is past a major bound is a decision, not an upgrade. Record it here with its reason:

| Advisory | Package | Fixed in | Held because |
|---|---|---|---|
| _none held_ | | | |

## JavaScript (npm + package.json)

`package.json` holds two kinds of dependency:

- **`devDependencies`**: the admin dashboard's JS toolchain (ESLint, Prettier, Vitest, jsdom). None of it reaches production, so the rules are looser than the Python ones: caret ranges (`^X.Y.Z`) are acceptable risk here, where they would not be in `pyproject.toml`.
- **`dependencies`**: what the admin pages load, which is [htmx](#htmx-530) alone. It is pinned to an exact version.

The Node runtime itself is enforced (via `engine-strict=true`) and pinned to an exact patch across `.nvmrc` / `.node-version` — see below.

### Node runtime floor

Three files, three distinct roles:

- **Enforcement** — `package.json` declares the floor as a bounded major range (`>=X.Y.Z <X+1.0.0`); `.npmrc` flips `engines` from advisory to enforced via `engine-strict=true` (without it, `npm install` ignores the floor). The range mirrors the Python `>=major.minor,<major+1` rule, but one decimal tighter: Node is shared VM-wide infra, so contributor-side patch determinism matters more than for per-venv Python deps — this asymmetry is intentional.
- **Convergence** — `.nvmrc` and `.node-version` both hold the **exact** patch (`X.Y.Z`, not just `X`) so contributor / CI version managers (nvm, fnm, asdf) all install the same runtime.
- **Bumping** — only move the floor to a current LTS line. Install the new Node on the VM **before** raising `engines.node`, otherwise `engine-strict=true` blocks every subsequent `npm install`. Move all three files (`engines.node`, `.nvmrc`, `.node-version`) in the same commit — drift between them defeats the convergence guarantee.

### htmx (#530)

`package.json` pins the version, which is what Dependabot, security alerts and `npm audit` read. The browser gets a copy in `static/admin/vendor/`, which `npm run vendor:htmx` makes: it copies npm's file, puts the version in its name, updates `base.html` and removes the old file. `tests/js/vendor.test.js` fails unless the copy is npm's file at the pinned version. So a bump stays red until someone runs the command.

How fast an update lands (operator, 2026-12-28):

| Update | Lands |
|---|---|
| Security fix | Within 2 working days, outside a patch window |
| Minor or patch | With that week's Dependabot PRs |
| Major | Its own issue, after a trial with the announcement guard |

**To land an htmx PR**, get its branch ready first, then use the [merge path](#merge-path):

1. **Read the release notes** for every version between, for changes to history, events and swaps.
2. **Rebase before anything else**, if `main` has moved: comment `@dependabot rebase` and wait for the new head. Dependabot won't rebase once someone else has pushed to its branch.
3. **Run the vendor command** in a worktree on the PR's branch, set up with `uv sync` and `bash .skills/doctor.sh`: `npm ci && npm run vendor:htmx`. Commit the result and push it to that branch.
4. **Look at Back** on that worktree's [dev server](DEPLOYMENT.md#server-lifecycle), on the four pages with filters (Audit Log, Candidates, an endpoint, a provider): filter twice, go Back twice, then Forward. The URL, the filter fields and the table must agree each time. The announcement guard doesn't cover this. CI runs that guard on the PR.
5. **Destroy that worktree** (`--descoped "gated by the merge path next"`), because the merge path makes its own. If `main` has moved since step 2, first merge `origin/main` into the branch and push: the merge path would ask Dependabot for a rebase it now refuses, and wait 20 minutes for it. Then run the merge path.

It is live as soon as the main checkout pulls, with no restart. Run `npm ci` there after the pull, or `npm run test:js` fails in that checkout.

**When 4.x arrives**, probably early in 2027 when npm's `latest` moves to it, do all three:

- Close the PR and open an issue for the upgrade. 4.0.2 failed the guard, and `status.js` would need rework.
- Add a row to the [held table](#auditing).
- In the same week, tell Dependabot to skip htmx majors, in the `npm` block of `.github/dependabot.yml`. Otherwise 2.x fixes stop arriving: Dependabot proposes only the newest version it isn't ignoring, and closing the PR ignores just that one 4.x version. An `update-types` ignore doesn't affect security updates.

```yaml
    ignore:
      - dependency-name: "htmx.org"
        update-types: ["version-update:semver-major"]
```

### devDeps

- Always commit `package-lock.json` alongside `package.json` (mirrors the `uv.lock` rule)
- Use `npm install --save-dev <pkg>` to add; `npm update` to refresh within ranges; `npm outdated` to spot majors needing manual bumps

### Upgrade cadence

Periodically refresh deps within current semver ranges, then sweep majors separately:

```bash
npm update && npm audit fix             # minors + patches within existing ^X.Y.Z ranges
npx npm-check-updates -u --dep dev && npm install # bumps majors by rewriting package.json; not htmx
```

`npm update` alone cannot bump majors — it only refreshes within the caret range already in `package.json`. Use `npm-check-updates` (or a manual edit) for major bumps.

If `npm audit` still reports vulnerabilities after `audit fix`, regenerate the lockfile from scratch — transitive vulns often clear on a fresh resolution:

```bash
rm -rf node_modules package-lock.json && npm install && npm audit
```

This is the recipe that cleared the postcss / vite / ws findings during the Node 24 floor bump (#119).

### Auditing

The npm twin of the [Python table](#auditing-317). A dismissed Dependabot alert never reopens, so its row is the only reminder:

| Advisory | Package | Fixed in | Held because |
|---|---|---|---|
| _none held_ | | | |

## Dependabot (#361)

`.github/dependabot.yml` proposes version updates weekly for `uv`, `npm`, `pre-commit` and `github-actions`. Security updates arrive on an advisory, whatever the schedule. Design and rationale: `docs/plans/2026-10-27-dependabot-adoption-design.md`. Guarded by `tests/ci/test_dependabot.py` (the `adopting-dependabot` skill's asset: edit only its ADAPT block) and `tests/ci/test_dependabot_repo.py`.

| Ecosystem | PRs | Lands as |
|---|---|---|
| uv | `dev-tools` group; `runtime` group (minor + patch); one PR per runtime **major** | runtime → deploy; dev → no restart |
| npm | `js-tooling` group (dev, minor + patch); one PR per dev **major**; one PR per htmx bump | dev → no restart; htmx → [its own steps](#htmx-530), then live on pull |
| pre-commit | one per hook repo (shellcheck only: ruff runs from `uv.lock`) | no restart |
| github-actions | one per action | no restart; dispatch the workflow once |

**Not moved by the bot:** `notifier-client` (a git tag, ignored; bump by hand, per the git-sourced rule above). `context-cadence.yml` is generated: after any `install-cadence.sh` re-render, check `git diff` for `uses:` pins that went backwards and restore them (gregoryfoster/skills#373).

**The PR limits are derived, not guessed.** Past `open-pull-requests-limit` Dependabot opens no more version updates and says so nowhere. The guard tests fail when a new dependency, hook repo or action pushes a batch past a limit: raise it then.

### Merge path

CI runs on every PR (#470) and never skips `test` for a bot's PR, so `gh pr checks <n>` must be green; **pre-ship on the PR's current head is still the local gate**. Land one PR at a time, because each merge puts the others behind `main`.

Run the block from the main checkout as **one script** (one Bash call), not line by line: `set -e` is what turns each check into a gate, so a red one stops the run before `gh pr merge`. In a login shell it would close the shell instead.

```bash
set -euo pipefail   # every command below is a gate; no `a && b`: set -e ignores a failing `a`
GH_TOKEN=$(grep '^GH_TOKEN=' .env | cut -d= -f2); export GH_TOKEN   # split: export hides a failed grep
MAIN=$PWD
N=<pr>
test "$(gh pr view $N --json state -q .state)" = OPEN   # closed: see "Replaced PRs" below
# 1. Read the release notes for every version between, not just the diff.
# 2. If main moved past the PR's base, rebase, and wait for a NEW head. Reading
#    the old head right after the comment tests a commit that won't land.
OLD=$(gh pr view $N --json headRefOid -q .headRefOid)
SHA=$OLD
git fetch origin
if ! git merge-base --is-ancestor origin/main "$OLD"; then
  gh pr comment $N --body "@dependabot rebase"
  # Bounded: Dependabot won't rebase a PR someone else pushed to; it comments instead.
  for _ in $(seq 40); do
    sleep 30
    P=$(gh pr view $N --json state,headRefOid -q '.state + " " + .headRefOid')
    [ "${P%% *}" = OPEN ] || { echo "#$N closed by Dependabot: find its replacement" >&2; exit 1; }
    SHA=${P#* }
    [ "$SHA" = "$OLD" ] || break
  done
  [ "$SHA" != "$OLD" ] || { echo "#$N: no new head in 20 min; read its comments" >&2; exit 1; }
fi
BR=$(gh pr view $N --json headRefName -q .headRefName)
# 3. Gate that head in its own worktree.
git fetch origin "+$BR:$BR"                  # + : Dependabot force-pushes on rebase
WT=$(bash .claude/skills/using-git-worktrees/scripts/worktree-create.sh "$BR")   # stdout: the path
cd "$WT"
uv sync --locked                            # --locked: never re-lock the PR's uv.lock
bash .skills/doctor.sh
npm ci                                      # npm PRs: else npm run finds the MAIN checkout's node_modules
test "$(git rev-parse HEAD)" = "$SHA"
uv run pre-commit clean
uv run pre-commit run --all-files
bash scripts/pre-ship.sh                     # wraps the vendored gate: PYTHONPATH=src
uv audit --frozen                            # each advisory held in the Auditing table: --ignore <ID>
uv lock --check
test "$(gh pr view $N --json headRefOid -q .headRefOid)" = "$SHA"
gh pr checks $N --watch --fail-fast         # CI (#470): a bot's PR always runs `test`
# 4. Merge exactly the head that was gated, with nothing rewritten under it.
test -z "$(git status --porcelain)"
gh pr merge $N --merge --match-head-commit "$SHA"
# 5. Destroy refuses the worktree it runs from.
cd "$MAIN"
git fetch origin   # destroy checks $BR against origin/main, which doesn't hold the merge yet
bash .claude/skills/using-git-worktrees/scripts/worktree-destroy.sh "$BR"
```

**A red gate leaves its worktree**, with `$BR` checked out, and a re-run then dies at `git fetch origin "+$BR:$BR"` ("refusing to fetch into branch … checked out"). Read the failure there first, then, from the main checkout: `bash .claude/skills/using-git-worktrees/scripts/worktree-destroy.sh "$BR" --descoped "red gate at <sha>"`. If it refuses (exit 2), read the files it lists: pre-commit hooks fix files in place, so a red gate can leave edits. Add `--force`, which discards them, only when they are just hook fixes.

Three cases the first batch hit (#384):

- **A PR from before the config can't be rebased.** Dependabot answers a security PR opened before `.github/dependabot.yml` existed with "the dependabot.yml entry that created this PR has been deleted", and asks for it to be closed. **Don't close it.** Closing records an ignore for that version, deletes the branch, and no replacement comes (#357). Land such PRs before pushing a config, or make the same bump by hand on its own branch, through this gate (#375). The recorded ignore stops mattering once `main` is on that version (gregoryfoster/skills#512).
- **Replaced PRs.** When `main` moves some of a group's packages, Dependabot closes the group PR ("updatable in another way") and opens a smaller one (#371 → #379). The wait above stops on a closed PR. Run `gh pr list --author app/dependabot` and gate the replacement.
- **A major bump's floor.** `increase-if-necessary` widens a major to `>=old,<new+1` (#373: `python-json-logger>=3.3,<5`). Before merging, set the floor to the new major (`>=4.2,<5`) in a commit on the PR, relock with the host uv, and re-gate the new head. `test_upper_bound_is_the_floors_next_major` fails the gate until you do.

Then, by what the PR touched:

- **Runtime** (`runtime` group, a runtime major, or a security update to a runtime package): live only after the deploy, which is its own approval. Pull the main checkout, `uv sync`, then `sudo systemctl restart address-validator`, outside the `quiet` ranges in `.skills/patching-hosts` (re-read `date -u` first).
- **htmx**: live once the main checkout pulls, with no restart. Then run `npm ci` there.
- **Dev, npm dev tools, pre-commit**: no restart. On any `eslint` PR, check the [npm held rows](#auditing).
- **`.github/workflows/`**: no PR runs a scheduled-only workflow, so dispatch it once (`gh workflow run context-cadence.yml`, or **Run workflow** in the Actions tab; the PAT can't, so the operator does) and read the run. Never **Re-run** an old run: it replays that run's commit, workflow included (#426: a re-run of a pre-`pr` run pushed straight to `main`).

A bump whose hooks or tests go red isn't landed by pinning it back: report it, and fix forward on a branch of its own. A major is checked against the `>=X.Y,<X+1` form above before merging.

**The trade-off:** every PR costs a pre-ship session, though CI has gated each bump since #470. The local gate still adds `uv audit` and the host-only tests, which skip on the runner. Dropping the local gate would cut a landing to a review: weigh that before the bot's volume grows.
