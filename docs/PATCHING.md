# OS Patching

Split out of [DEPLOYMENT.md](DEPLOYMENT.md), which keeps the install commands for
the needrestart drop-in and the other apt pins.

## The weekly run

The image masks the apt timers. Patching is a weekly run, Tuesdays 15:15–23:30
UTC, under the vendored `patching-hosts` skill (GH #311); its knob
`.skills/patching-hosts` holds the window, datastore, callers, exceptions and the
recovery check (`infra/patching_recovery_check.py`, run from the live release),
pinned by `tests/unit/test_patching_knob.py`. A patch run reads the knob from the
main checkout; the hourly patch-due check and the daily report read the release's
([TIMERS.md](TIMERS.md)), so a knob change reaches those two at the next deploy.

apt's needrestart hook runs `needrestart -m u`, which Ubuntu turns into *automatic*
restarts unless `$nrconf{restart}` is set. `deploy/needrestart.conf.d/address-validator.conf`
sets `'l'`, so an apply only lists what needs restarting and the restarts happen
in a window, under the owner's approval.

- Prove it loads: `sudo needrestart -m u -b -r l` prints `Disabling Ubuntu mode,
  explicit restart mode configured`. That line tests the file's key, not `-r`,
  and `-r l` keeps the proof itself from restarting anything.
- Belt and braces on every apply: `sudo NEEDRESTART_MODE=l choom -n 0 -- unattended-upgrade -v`.
- Maintainer scripts are out of its reach: `postgresql-16` restarts the cluster,
  and `containerd` may restart itself. Hold them as separate steps.
- `tests/unit/test_needrestart_config.py` evaluates the file as Perl, and on the
  host pins the installed copy and the live `conf.d` chain.

## GitHub CLI

`gh` comes from GitHub's apt repo (#489). Ubuntu's 2.45.0 is below v2.78.0, the
floor in the vendored `using-github-cli` skill: `pr-merge.sh` exits 2 on it, so
merge on green can't run. Only agent sessions and the skills' scripts use `gh`,
so an upgrade restarts nothing.

```bash
sudo install -m 644 deploy/apt-keyrings/githubcli-archive-keyring.asc /etc/apt/keyrings/
sudo install -m 644 deploy/apt-preferences.d/github-cli /etc/apt/preferences.d/
sudo install -m 644 deploy/apt-sources.d/github-cli.sources /etc/apt/sources.list.d/
sudo apt-get update
apt-cache policy gh       # candidate from cli.github.com, at 600
apt-get install -s gh     # 1 upgraded, 0 removed
sudo NEEDRESTART_MODE=l apt-get install gh
```

- Install only once the knob's `origin cli.github.com` line is in this checkout,
  and outside a patching run. The weekly run takes the updates after that.
- **Proof:** `skills/shipping-work/scripts/pr-merge.sh check-pr <n>` exits 0.
- **The key file holds two keys,** as published. `7F38…3325` signs the repo;
  `2C61…6059` expired 2026-09-05. Don't strip it: the test pins the checksum.
- **Rollback:** delete the three installed files, `sudo apt-get update`, then
  `sudo apt-get install --allow-downgrades gh=2.45.0-1ubuntu0.3`.
