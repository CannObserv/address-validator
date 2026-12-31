# Tailnet

How this host reaches the sibling [notifier](https://github.com/CannObserv/notifier)
service (#232), [co-status](https://github.com/CannObserv/status) (#255) and the
cohort's inventory service (#495), and how the cohort's patch operator reaches
this host (#495). exe.dev VMs share no private network, and
`https://notifier.exe.xyz` stops at the exe.dev login gate. The
`cannobserv.org.github` tailnet is the only route. Notifier's own view of the
tailnet is in its `docs/reference/tailscale.md`.

## This node

| | |
|---|---|
| Node | `address-validator`, `100.75.8.39`, MagicDNS `address-validator.taild0fb76.ts.net` |
| Tag | `tag:address-validator`: tagged, **non-ephemeral**, key expiry disabled |
| ACL | `tag:address-validator → tag:notifier:9000` (unit-failure dispatch, #232), `→ tag:status:9000` (co-status check-ins: liveness, backup, drift, #255) and `→ tag:provisioner:9000` (daily patching report, #495). SSH in: `tag:co-fleet-operator` only, as `exedev`, plus its `tcp:22` ([below](#tailscale-ssh)). `:9001` (notifier and co-status dev) is dropped |
| Joined | 2026-09-29, Tailscale 1.102.4 from the official apt repo. Upgrades arrive with OS patching (`unattended-upgrade`), so read the live version with `tailscale version`: 1.104.7 since 2026-11-13 (1.104.2 on 2026-10-23 was TS-2026-013, #345) |
| DNS | MagicDNS owns `/etc/resolv.conf` (operator decision): every outbound name, USPS and Google included, resolves through `tailscaled`. The `systemd-resolved` `resolvconf` shim is diverted so a restart can't leave it with no upstream (#450, [DNS triage](#dns-triage)) |

`tailscaled` is roughly 51 MB RSS, and on this swapless host it is a
page-allocation-failure casualty. See [HOST-MEMORY.md](HOST-MEMORY.md).

## Check

```bash
tailscale status                        # notifier listed
curl -s http://notifier:9000/health     # "environment": "production"
curl -s http://status:9000/health       # "environment": "production"
curl -s http://provisioner:9000/health  # "status":"ok"
```

A missing ACL rule looks like DNS failure (`Could not resolve host: notifier`),
not like a refused connection: without the rule, that host is absent from this
node's netmap.

## Tailscale SSH

On for one user (#495): the cohort's patch operator, a VM that exists only while
a cycle runs, tagged `tag:co-fleet-operator`. It joins after the owner approves
the day's plan, runs each step as `exedev` with `sudo -n`, and is deleted after.
It takes only port 22 on the tailnet address: exe.dev's own SSH is separate, and
is how everyone else gets in.

```bash
tailscale debug prefs | grep RunSSH         # true
sudo tailscale debug netmap | jq .SSHPolicy # the rule, only while an operator VM is joined
sudo tailscale set --ssh                    # on
sudo tailscale set --ssh=false              # off: operator cycles stop here, nothing else does
```

- **Between cycles the policy is empty,** and `tailscale status` may warn that
  nobody can get in. That's expected: a rule reaches this node only while a node
  with its source tag is joined. So only a cycle proves the grant.
- **Commands are logged here,** arguments included, in tailscaled's journal. Never
  put a secret in one: send it on stdin.

## DNS triage

`tailscaled` can lose every **public** name while tailnet names keep
resolving: USPS, Google and GCS calls fail on name resolution, `notifier` and
`status` still answer. It picks its DNS manager once, at start. If it finds
its own `/etc/resolv.conf` (header `…/s/resolvconf-overwrite`) and any
`resolvconf` on PATH, it takes that binary for openresolv, fails to read the
OS config and keeps no upstream. The `systemd-resolved` package ships one,
`/usr/sbin/resolvconf -> resolvectl`, even with the service masked, as here.

**What arms it is an unclean stop.** A clean stop's `ExecStopPost=tailscaled
--cleanup` restores the original file; a crash, a kill (an allocation
failure, [HOST-MEMORY.md](HOST-MEMORY.md)) or a hard reset leaves tailscaled's
file in place for the next start.

Since 2026-12-03 the shim is diverted aside (#450):

```bash
journalctl -u tailscaled -b | grep 'dns: \['   # healthy: rc=unknown ret=direct, or rc=resolvconf resolvconf=no ret=direct
journalctl -u tailscaled -b | grep dns-read-os-config-failed   # any line: failing now
dpkg-divert --list | grep resolvconf           # …/usr/sbin/resolvconf to /usr/sbin/resolvconf.disabled-by-cannobserv
```

Failing reads `dns: [rc=resolvconf resolvconf=openresolv ret=openresolv]`,
then `health(warnable=dns-read-os-config-failed): … exit status 1` and
`forward: no upstream resolvers set, returning SERVFAIL`. Grep the journal:
`tailscale status --json` `.Health` carries the message, never the code.

```bash
# Missing diversion (fix; DNS drops ~2 s)
sudo dpkg-divert --local --rename --divert /usr/sbin/resolvconf.disabled-by-cannobserv --add /usr/sbin/resolvconf
sudo systemctl restart tailscaled
# Undo: re-arms the trap
sudo dpkg-divert --local --rename --remove /usr/sbin/resolvconf && sudo systemctl restart tailscaled
```

A patch run's health checks resolve both providers' names (`getent ahostsv4`,
#482): a lost upstream is a probe finding and fails `--post-boot`.

The cohort standard (base-image bake, a sensor) is
CannObserv/provisioner#250; #450 tracks adopting it here.

## Join or rejoin

The operator generates a **single-tag, pre-approved, non-ephemeral** auth key
for `tag:address-validator` in the admin console. A key scoped to several tags
applies all of them.

```bash
# Tailscale apt repo (Ubuntu noble), then the package
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.noarmor.gpg \
  | sudo tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null
curl -fsSL https://pkgs.tailscale.com/stable/ubuntu/noble.tailscale-keyring.list \
  | sudo tee /etc/apt/sources.list.d/tailscale.list >/dev/null
sudo apt-get update && sudo apt-get install -y tailscale

# Stage the key in a 0600 file: never in argv, which PAM audits into journald.
sudo install -m 600 /dev/null /run/ts.key
sudo tee /run/ts.key >/dev/null            # paste the key, then Ctrl-D
sudo systemctl enable --now tailscaled
sudo tailscale up --auth-key=file:/run/ts.key --hostname=address-validator
sudo shred -u /run/ts.key
```

**Tags bind at first registration.** Re-authenticating with a differently
tagged key does not retag the node. Changing tags takes `tailscale logout` and
a fresh `tailscale up`, and while that happens the notifier hop is down. Get
the tag right before the first join.

If the node's address changes on a rejoin, update the row above and notifier's
`docs/reference/tailscale.md`. The ACL matches the tag, not the address.
