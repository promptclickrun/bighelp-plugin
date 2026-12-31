# Upgrading existing Bighelp installations

**A single global release requiring a new SDK would strand existing hosts.**
Keep the current `loopdy` identity and the supported legacy `register(ctx)` entry point.
Do not raise the required host version, ship an SDK-only release, or add a second entry
point while the installer can replace working code with an incompatible revision.
These are upgrade checks for the legacy package. SDK qualification is still open.

## Where compatibility is decided

* The [native app](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/Bighelp/Hosts/PluginLatestRelease.swift)
  resolves the newest public release. [Its installation request](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/Bighelp/Hosts/HostNotificationSetup.swift#L321-L357)
  identifies the custom repository and a specific commit with no catalog entry. A fresh
  install requests enablement without force. A replacement requests enablement with force.
  [The workspace client](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/Bighelp/DirectHermes/DirectHermesWorkspaceStore.swift#L431-L437)
  sends the operation through the authenticated `plugins.manage` channel. Selecting an
  immutable revision for one operation does not constrain future updates.
* The [3.59.0 worker](https://github.com/promptclickrun/bighelp-plugin/blob/d6feff83969a669fd39f3bce7ec38fdc1163f828/loopdy_plugin/plugin_update_worker.py#L96-L213)
  verifies ownership, source and installed contents, and skips same-version and
  downgrade offers. It [refuses added privileges, requires unforced scanner
  acceptance and runs Doctor in CI mode](https://github.com/promptclickrun/bighelp-plugin/blob/d6feff83969a669fd39f3bce7ec38fdc1163f828/loopdy_plugin/plugin_update_worker.py#L408-L513)
  before backup and replacement via `plugins install --ref <revision> --force --no-enable`.
  An installed replacement still needs gateway activation.
* Loader refusal can come too late. On 0.21.1 and 0.21.2, Doctor rejected a synthetic
  plugin requiring Hermes 99.0.0. The stock installer still replaced a compatible
  installation of that plugin on disk and returned success. This was a CLI test with
  `--no-enable`. The separate [native installer checks](HERMES_SDK_MIGRATION.md#app-installer-and-rollback)
  also reproduced an unsafe replacement on both older hosts, including activation.
* An unknown running version can make the gate ineffective. A tagless checkout of
  1.1.0 and a shallow main checkout both accepted the same future minimum in Doctor.
  Fetching the actual release tags and enough history to reach them restored refusal.
  See [runtime version discovery](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/version_info.py)
  and [the manifest comparator](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/plugins_manifest.py#L530-L582).

## Reproduce in disposable checkouts

Use a clean Bighelp checkout, Git and disposable Linux Hermes source checkouts
with their own working `.venv`. Use `uv sync --python 3.12` on 0.21.x and
`uv sync --python 3.14` on the tested 1.1.x and main checkouts. The test interpreters
were 3.12.14 and 3.14.10 respectively. Use trusted source and a new temporary home.
Do not use a gateway's checkout or a real user's PM cache. Fetch
the existing release object without adding local release tags. Run from the plugin root.

```sh
git fetch --no-tags origin refs/tags/v3.59.0
base=d6feff83969a669fd39f3bce7ec38fdc1163f828
git rev-parse --verify 'FETCH_HEAD^{commit}' | grep -Fx "$base"
host=/absolute/path/to/disposable/hermes-agent
python="$host/.venv/bin/python"
git -C "$host" rev-parse HEAD
git -C "$host" describe --tags --always
candidate=9e8da31bd4425d1da38da3dfae0e3e232c0f61a2
```

For a shallow 1.1.x release checkout, fetch its upstream release tag. For main use
a checkout with release history. A self-reported unknown base version invalidates
the minimum-version test even when the SHA matches.

On PM hosts, the first normal install needs the host-managed Python, uv and package
cache. Use a disposable bootstrap home and allow those dependency downloads in the
preparation step only. Use a clean shell without credentials. An ordinary system uv
cache alone was insufficient. Prepare the isolated build dependencies too. The
setuptools and wheel versions below come from the tested hosts’ `pyproject.toml`.
Check that the plugin was enabled. A successful installation exit code alone does
not prove enablement.

```sh
seed=$(mktemp -d)
HOME="$seed" HERMES_HOME="$seed/.hermes" PYTHONPATH="$host" \
  HERMES_DISABLE_LAZY_INSTALLS=1 BIGHELP_TELEMETRY=0 DO_NOT_TRACK=1 \
  GIT_ALLOW_PROTOCOL=file LANG=C.UTF-8 "$python" -m hermes_cli.main \
  plugins install "file://$PWD" --ref "$base" --enable
cache="$seed/.hermes"
HOME="$seed" python3 -m pip download --isolated --dest "$cache/wheels" \
  --only-binary=:all: setuptools==84.2.1 wheel==0.48.0 packaging==26.4
```

Run each test separately. Omit the `"$cache"` argument on 0.21.x. To test a later
committed candidate, set `candidate` to its SHA. The second command runs a separate
benign fixture with two revisions. A nonzero exit on an incompatible replacement
means the host failed the safety test. Neither command creates or publishes tags.

```sh
"$python" scripts/check_upgrade.py "$host" "$cache" --source "$candidate"
"$python" scripts/check_upgrade.py "$host" "$cache" --probe-replacement
```

The harness uses a new home for each run and copies only `tools`, `cache/uv` and
`wheels`. It restricts Git transport to local files, sets `UV_OFFLINE=1` and blocks
Python CLI processes from opening network connections. [Hermes PM filters
`UV_OFFLINE`](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/pm/index_config.py#L23-L32).
On a prior run, the index cache expired and PM attempted to refresh setuptools.
That failed offline and the plugin remained disabled. The harness also sets
an empty local `UV_DEFAULT_INDEX` and `UV_FIND_LINKS` for the build wheels.
The GitHub release response and Git transport are simulated locally. The harness
reads the released updater from the actual installed Git revision, records a fixture
runtime and calls its operation directly.
Hermes still runs its installer, scanner and Doctor with their normal policy and
production timeouts. Run sequentially on a quiet machine. A timeout is a failed run.

## Measured results

The test starts at release 3.59.0, commit `d6feff83969a669fd39f3bce7ec38fdc1163f828`.
These results apply only to the listed export trees. Repeat the checks after
any subsequent production change.
The two candidates differ in the shipped Computer Screen bridge and the metadata
returned by its observe route. The second advertises a ticket header and rejects
ambiguous credentials. The installer harness does not open a screen socket.

| Candidate | Exported Git tree |
| --- | --- |
| `799cda7b9395a99bfcf166c26e62ff8c288a0bd1` | `e3554f1b5124c0ffa24131b53edfb1702f09723a` |
| `9e8da31bd4425d1da38da3dfae0e3e232c0f61a2` | `71edd1ed1ef26691781b6fc15fb61e2961340bed` |

The scanner sees each unaltered release export before installation. Both still
identify themselves as 3.59.0. To exercise a real replacement, only
the disposable copy changes the version in `plugin.yaml`, `dashboard/manifest.json`
and `loopdy_plugin/version.py` to 3.59.1. The released worker re-scans that fixture.

| Hermes source | Exact host commit | Upgrade to 799cda7 | Upgrade to 9e8da31 | Future minimum in Doctor | Incompatible CLI replacement |
| --- | --- | --- | --- | --- | --- |
| 0.21.1 | `8226c2f6a283c48fb97c1750a0ec2907739146d0` | Passed | Passed | Refused | Replaced, unsafe |
| 0.21.2 | `1c671beab29164d8931c5d01c5739502267089d8` | Passed | Unverified | Refused | Replaced, unsafe |
| 1.1.0 | `064c0c9df2d1df27a813b5978bcd11fd757dcb2d` | Passed | Passed | Refused | Refused, original retained |
| 1.1.2 | `d8778557d325ba4ad5c7da02ec9717c7e7b72e66` | Passed | Unverified | Refused | Refused, original retained |
| main | `2785c352a15684e0a0c4c16790c4dd5d2ce31bcf` | Passed | Passed | Refused | Refused, original retained |

Each passing run includes a safe verdict with no high or critical findings in the
unforced scan. Hermes 0.21.x reported 96 medium and 11 low findings. The newer
hosts reported 47 medium and 25 low findings. This verdict says nothing about SDK
eligibility. The main checkout reported `1.1.2+42704.g2785c35`.
The version floor probes are independent of Bighelp. They use a harmless synthetic
plugin and test the host’s built-in compatibility policy.

A passing upgrade checks all of the following.

* Hermes installs and discovers `loopdy` from the release. The updater rejects
  an unrecognized origin, a locally edited tree and an added capability. Offers of
  3.58.0 and 3.59.0 leave 3.59.0 installed.
* The upgrade backs up the original Git checkout and metadata. The replacement
  digest, Git revision and installation metadata agree. The operation reaches
  `installed_restart_required`. Fresh CLI processes can read `plugins show loopdy`,
  `bighelp update-status`, `bighelp status` and `loopdy status`. Both status aliases
  exclude the other profile and the synthetic endpoint identifier.
* Before and after snapshots from separate Python processes match for two profiles
  with reused device and session IDs. These include Feed, Ideas, Goals, activity,
  approval history, pending and answered requests, a pending form, card templates, device
  preferences, one managed notification grant per profile, private key permissions,
  distinct host identities, workspace grants, file contents, config and a synthetic
  environment value. The default profile also retains a workflow draft.
* Reusing either a pending or previously approved ID with a different request digest
  returns a denial before delivery. The saved records remain unchanged in each profile.

This does not test GitHub release discovery, a live gateway restart, recovery from an
interrupted swap, restoring the backup, a real notification service, an app-driven
replacement or activation on a phone. Notification enrollment uses a local response.
An example of each store is limited evidence for data preservation. It cannot establish
parity across all saved data formats or profiles. The [gateway activation and rollback
probe](HERMES_SDK_GATEWAY.md#service-activation-and-rollback) starts fresh disposable
services from clean packages. It does not restart a running gateway from this worker.

## Exercising the released command and its worker

Use the same prepared checkouts in a disposable Linux container without a systemd
user manager. Omit `"$cache"` on 0.21.x. Select the source from the table below.

```sh
"$python" scripts/check_upgrade.py "$host" "$cache" --cli-release \
  --source "$candidate"
```

This mode installs 3.59.0 with the real repository identifier and exact release
revision. Each case invokes `hermes bighelp update` through the host CLI module.
The released plugin copies its own worker, starts a detached process and records
progress in its normal journal. The probe waits for that operation, reads
`hermes bighelp update-status` from another process and checks that the worker
matches the one from 3.59.0. There is no gateway in these runs.

The release service and Git transfers stay local. The release worker requests
one GitHub `/releases/latest` object. It never downloads a full release list or
searches older releases for a compatible build. A temporary Python environment
supplies the three controlled HTTP responses in sequence. A Git transport fixture
advertises the corresponding branch commits as remote tag references without
writing tags. Git performs the clone, fetch, checkout and revision verification.
The host still controls scanner policy, Doctor, enablement and replacement.

| Host | Candidate | Prerelease | Incompatible stable | Compatible stable |
| --- | --- | --- | --- | --- |
| 0.21.1 | `9e8da31b` | Failed safely | Blocked | Installed, restart required |
| 0.21.2 | `bc15518e` | Failed safely | Blocked | Installed, restart required |
| 1.1.0 | `9e8da31b` | Failed safely | Blocked | Installed, restart required |
| 1.1.2 | `bc15518e` | Failed safely | Blocked | Installed, restart required |
| main | `9e8da31b` | Failed safely | Blocked | Installed, restart required |

The later candidate is `bc15518edb033fca0322f102c0616a4fcc552fb2` with
package tree `77fbb69f791fa0a1e6a901170bb237a3356aaf6f`. Only notification
retry handling changed from `9e8da31b`. The table reports separate runs
of the actual command and detached worker. It does not fill the unverified
cells in the earlier direct worker matrix.

The prerelease has a numeric tag and `prerelease=true` to exercise the flag
itself. The incompatible fixture is a temporary 3.59.2 with
`requires_hermes: ">=99.0.0"`. Doctor is also run directly on this exact
revision to distinguish a host mismatch from other reasons for worker refusal.
The compatible fixture is the temporary 3.59.1 described above.

* The prerelease response yielded `failed` before a Git ref lookup. The CLI said
  “The Bighelp plugin update failed. The previous installation remains available
  for recovery.”
* The incompatible release yielded `blocked` after resolving the revision and
  staging it. The CLI said “The Bighelp plugin update was blocked before
  installation. Review the host with Plugin Doctor.” Doctor identified
  `requires hermes >=99.0.0` and printed the running version.
* Both refusals left the exact released commit in place, a clean Git checkout,
  byte-identical installer metadata and no operation backup. The original status
  command still worked and both profile snapshots matched. The released updater's
  own pre-install checks matter on older hosts because their raw installer can
  replace a working plugin with an incompatible one.
* The compatible release reached `installed_restart_required`. The CLI said
  “The update is installed. Restart the Hermes gateway to activate it.” Checks
  verified the new commit and metadata, old backup and metadata, both profiles,
  repeated approval ID refusals and working status command. The worker never
  requested a restart and reported no active revision.

## Proposed host contract and rollout

Keep the global latest release compatible while older clients resolve it directly.
An SDK transition needs compatible selection for custom repositories across CLI,
installer and `plugins.manage` before any file replacement. The host should check
required SDK capabilities and the actual host version, refuse unknown or unsupported
versions before swapping files even on forced replacement, and preserve the working
installation, profile choices and disabled state. A minimal new `plugins.manage`
action `resolve_release(identifier)` could return a compatible version, immutable
revision and bounded reason for refusal before consent. Recheck the choice at
installation. An old client reads back the exact revision it requested, so silently
substituting another release would also break that contract.

An SDK-only channel becomes viable once old clients cannot resolve it as the
global latest and the host can select an appropriate release without manual
setup. Re-run these checks with the actual release
export and the oldest supported host, then verify activation and rollback with old
and current clients in the native simulator.

The [public SDK exposes profile inventory and a CLI prefix for instructions](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_sdk/services.py#L1484-L1498).
It lacks an equivalent self-update operation. Proposed upstream API
`plugins.update_self(expected_revision, target_revision, restart=False)` takes two
immutable revision IDs and an activation request. Hermes derives the caller, profile,
repository and target path. It owns source checks, recalls, capability approval, the
scanner, Doctor, atomic swap, backup, rollback and restart consent. Return an opaque
operation ID and bounded statuses for an incompatible host, a modified checkout,
required approval, pending activation, success or failure. Permit no arbitrary commands,
paths, credentials, alternate origins or control over another plugin. An equivalent
host-owned update flow can replace the worker only after it preserves these guarantees.
