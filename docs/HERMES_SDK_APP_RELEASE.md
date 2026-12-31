# How the Apple app installs Bighelp

**An incompatible stable release is unsafe for existing clients.** The native
app requests a GitHub release by commit. Every computer gets the same offer.
An authenticated test on Hermes 0.21.2 installed and subsequently served an
intentionally incompatible replacement. Even an exact enabled commit and matching
manifest version cannot prove that replacement was safe. Keep the working legacy
entry point until the [installer and recovery checks](HERMES_SDK_MIGRATION.md#app-installer-and-rollback)
and the Apple checks below pass.

## Which clients to run

This is a source audit of public GitHub Mac releases. The latest published Mac
release at the audit was [2.6.106 (250)](https://github.com/promptclickrun/bighelp/releases/tag/mac-v2.6.106-250),
published December 30 at 21:11 UTC with a DMG, checksum and appcast. The plugin
baseline was [v3.59.0](https://github.com/promptclickrun/bighelp-plugin/releases/tag/v3.59.0)
at `d6feff83969a669fd39f3bce7ec38fdc1163f828`. The Mac release records do not
identify the installed iOS App Store or TestFlight builds. Those distributions
and the signed Mac binary still need independent confirmation.

| App source | Commit | Why it matters |
| --- | --- | --- |
| `mac-v2.6.106-250` | `dd88b821f43262b464d44f586ab4d422d46a0f5a` | Shipped Settings, System and first-run baseline |
| `mac-v2.6.104-248` | `1014049f` | Prior public Mac release in the audit. There was a 2.6.105 (249) source change at `621592bf`, with no corresponding public Mac release |
| `mac-v2.6.103-247` | `00a0f741` | First mixed OpenClaw and Hermes release. Hermes plugin management excludes OpenClaw |
| `mac-v2.6.102-245` | `748fa58f` | Previous Hermes-only path |
| `mac-v2.6.72-215` and `mac-v2.6.71-214` | `bd52a1b6` and `1985021e` | Shared restart prompt introduced in 215. Build 214 already attempts both services in its earlier UI |
| `mac-v2.6.51-194` and `mac-v2.6.49-191` | `bebac8d3` and `aa2f581e` | Build 194 requests `X-Bighelp-Features: all` and accepts up to 256 names. Build 191 sends no extension header and rejects more than 64 names |
| Migration branch | `cc81ec3442e17cecb11d38eb969f8600903654b7` | Same release selection and Settings update method as 250, with newer authentication work |
| Settings fix | `96720254f57ac040599d4ba48cff8d5f45f54d6b` | Verifies enabled state, exact commit and exact plugin version after a replacement |

Recheck release records and tag targets separately. Save each actual revision and
distribution channel with the test evidence. The branch can share a marketing
version with the published app.

```sh
gh api --paginate 'repos/promptclickrun/bighelp/releases?per_page=100' \
  --jq '.[] | [.tag_name,.draft,.prerelease,.published_at] | @tsv'
gh api --paginate 'repos/promptclickrun/bighelp/tags?per_page=100' \
  --jq '.[] | [.name,.commit.sha] | @tsv'
gh api 'repos/promptclickrun/bighelp-plugin/releases/latest' \
  --jq '[.tag_name,.draft,.prerelease,.published_at] | @tsv'
```

## What each button actually does

Paths here are relative to `Bighelp/` in the app repository.

* [Hosts/PluginLatestRelease.swift](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/Bighelp/Hosts/PluginLatestRelease.swift)
  shares a successful response for ten minutes and coalesces concurrent requests.
  Explicit refresh asks again. If it fails, the model may retain a previously
  selected stable release. The client fetches GitHub's `releases/latest`
  (256 KiB maximum) and the repository's Git upload-pack advertisement (1 MiB
  maximum). It requires both `draft` and `prerelease` to be false, a leading
  `v`, a nonempty suffix of at most 32 ASCII digits or dots and at most four
  components. This is a limited character check. It rejects an RC suffix but
  does not validate every aspect of semantic versioning. The exact tag's peeled
  `^{}` commit takes precedence over the tag object. A lightweight tag points
  straight at its commit. A missing tag fails. There is no search for another
  stable tag, catalog entry or release compatible with a particular host.
* `Settings/SettingsView.swift` starts checks. In **Settings → Your computers**
  select the Hermes computer in `Hosts/BighelpConfiguredHostsView.swift`. The
  **System** view in `WorkspaceManagement/NativeAdministrationPresentation.swift`
  uses the same `WorkspaceManagement/HostOperations/HostOperationsView.swift`
  sections. Refresh with `system.hermes.check`. Choose `settings.plugin.update`
  for Bighelp. The `system.hermes.update` button updates Hermes itself.
  `Fleet/FleetMaintenance.swift` also uses the per-host update model.
* [Hosts/HostPluginUpdate.swift](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/Bighelp/Hosts/HostPluginUpdate.swift)
  compares the installed plugin, the dashboard's running plugin and the latest
  release separately. A known older installed version permits replacement.
  Equal or newer files are left alone. An unloaded dashboard or older runtime
  can still need a restart. With the host lock held, the app sends one
  `plugins.manage` install, then lists plugins even if the reply was lost.
  `DirectHermes/DirectHermesWorkspaceStore.swift` uses the authenticated socket
  and checks the connection generation. The request has `action=install`,
  `identifier=promptclickrun/bighelp-plugin`, `catalog_name=null`,
  `ref=<40 lowercase hex characters>`, `enable=true` and `force=true`.
  Only this operation is pinned. The installed identity stays `loopdy`.
* **First run** is separate. `Hosts/FirstRunOnboardingView.swift` and
  `Hosts/FirstRunOnboardingSteps.swift` expose `onboarding.plugin.install`.
  [Hosts/HostNotificationSetup.swift](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/Bighelp/Hosts/HostNotificationSetup.swift)
  uses `HostNotificationSetupModel(enrollNotifications: false)` for this step.
  An already enabled installation can continue without upgrade. A new install
  sets `force=false`, records the consented revision and reconciles the
  installed row before retrying an uncertain operation. A disabled matching
  revision can be toggled by key. The separate feature review in
  `Hosts/HostPluginFeatureSetup.swift` uses `hosts.install-loopdy-plugin.confirm`.
  Its replacement logic treats an unknown version as eligible and can use
  `force=true`. This path checks the pin and enablement independently of
  Settings. `Hosts/HostSetupView.swift` also offers `host-setup.install-plugin`
  for notification setup. Keep real push enrollment out of the fixture.
* `PluginRestartPrompt` offers `plugin-restart.later` and
  `plugin-restart.confirm`. Confirmation requests the messaging gateway restart
  first, polls the operation, then requests a dashboard restart when the running
  plugin offers `native-host-restart-v1`. It waits for a changed runtime ID and
  refreshes the connection. Without that feature the UI can require a dashboard
  restart on the computer. Verify service health and a gateway-only operation
  separately. A successful files check or dashboard response alone cannot
  establish gateway activation.

## Settings confirmation regression

The published method accepted an exact pin **or** a version that did not
appear older. A missing version, same version at a different commit, or disabled
row could lead to a restart prompt after a failed install. In `96720254`, the
single `loopdy` row must confirm the advertised commit and plugin version and
report `enabled`. A lost reply can still succeed with that evidence. Otherwise
the app reports an unconfirmed update without issuing another replacement.

Checking again on `96720254` still compared only versions. With 3.59.0 running,
Check for Updates could offer a restart for a disabled or wrong-commit 3.60.0.
With 3.60.0 running, Reload could label the same unverified files current.
App commit `17d174c81179eb916b535576be4778417e208c47` keeps the outstanding
release in that computer's model until the enabled row confirms it or an exact
newer advertised release. Known older files can still be updated by the user.
A contradictory version at the advertised commit stays unconfirmed. Ordinary
local installations keep the existing version checks. The pending request
lasts only for the lifetime of that model and is never persisted.

This checks the **plugin's** manifest version only after a requested Settings
replacement. The app keeps accepting missing Hermes versions. Its capability
checks, unknown running version handling and first-run handling of versionless
rows are unchanged. A host omitting the installed version never qualified for
the Settings replacement in the first place. If that field disappears after
the operation, Settings now treats confirmation as incomplete. All five tested
host sources emit `version` and `pinned_sha` in `tui_gateway/methods_tools.py`
for pinned Git installs. Even 0.21.1 returned both for 3.59.0 on the authenticated
socket. Additional custom or older hosts that omit either field remain unverified.

Run from the plugin checkout with Python 3.11+, Swift 6.2 and a trusted app
clone containing the listed commits. The first three commands deliberately exit
with status 1 on the recorded unsafe versions.

```sh
app=/absolute/path/to/bighelp
python3 scripts/check_app_update_readback.py "$app" --app-revision dd88b821
python3 scripts/check_app_update_readback.py "$app" --app-revision cc81ec34
python3 scripts/check_app_update_readback.py "$app" --app-revision 96720254
python3 scripts/check_app_update_readback.py "$app" --app-revision 17d174c8
```

On Linux the published source failed **74 of 136** checks, including **24 of 32**
immediate update checks. The extracted Swift code was identical on `cc81ec34`.
The immediate fix in `96720254` passed all 32 update checks but still failed
50 follow-up checks. The final app change passed **136 of 136**. The probe
compiles the actual update, check, reload, refresh and list decoding methods
with a fake registry, workspace, context and release source. It exercises
16 manager responses with an ordinary reply and again with an install error,
including wrong, missing and duplicate rows, invalid versions, disabled states,
lost replies, clean retries and recovery. It checks the request sequence and
lock release. All eight `HostPluginUpdateTests` also passed
in a small Linux Swift package using the extracted methods. Its bundle check
only saw the fixture bundle. Apple product tests are still required.

## Authenticated host checks

Follow [the disposable host and cache preparation](HERMES_SDK_UPGRADE.md#reproduce-in-disposable-checkouts).
Keep Swift on PATH, use a tagged Hermes checkout and its own Python environment
with assertions enabled. The app checkout supplies the test authentication
helpers from `Scripts/`. The selected revision supplies the Swift sources.

```sh
python="$host/.venv/bin/python"
candidate=bc15518edb033fca0322f102c0616a4fcc552fb2
run_install_check() {
  "$python" scripts/check_app_release.py "$host" "$app" \
    --app-revision dd88b821 --source "$candidate" "$@"
}
run_install_check --selection-only
# Hosts with a package manager
run_install_check --cache "$cache" --restart
run_install_check --cache "$cache" --fresh --restart
run_install_check --cache "$cache" --incompatible-first
# On 0.21.x use these instead
run_install_check --restart
run_install_check --fresh --restart
run_install_check --incompatible-first
```

The resolver receives controlled JSON and Git packets. It checks draft and
prerelease flags, an RC suffix without a flag, lightweight and peeled tags,
malformed and missing references, and no downgrade for current or newer rows.
The script sends the original request to disposable Hermes over the real
authenticated protocol. A process-local Git transport fetches only from the
fixture mirror. It checks the installed remote still names the real repository.
It tests `HostPluginPin`, the list decoder and Settings version comparison.
The choice of onboarding for an empty list is supplied by the driver. The
probe's strict pin, version, enabled and disk checks are independent acceptance
criteria. It does not execute SwiftUI or the complete first-run and Settings
models. With `--restart` the script stops and starts its own dashboard
processes, then restores the initial plugin tree while keeping profile data.
The original tree is 3.59.0 unless `--fresh` starts with the candidate.
With `--incompatible-first` the profile must remain uninstalled and unmodified.

The latest driver uses UUID request IDs and records management replies outside
the app's 45-second limit as failures. It also sends `gateway.ping` on slow
requests and flags responses over 15 seconds. For diagnosis it keeps observing
up to five minutes without retrying the install. An actual app may close the
connection and need to reconnect before it can reconcile. Earlier runs without
deadline checks establish host behavior only. Test production UI recovery,
including the app's actual heartbeat and proxy behavior, separately.
A nonzero result is expected on unsafe hosts. See the [per-host results and
rollback matrix](HERMES_SDK_MIGRATION.md#app-installer-and-rollback).

## Mac handoff

This cloud run had Linux Swift only. It could not build SwiftUI, run the iOS
Simulator or inspect signed Apple binaries. Use a clean Mac account with Swift
6, current Xcode, a dedicated iOS 17+ simulator, isolated Hermes homes and no
live accounts. Run one revision and simulator at a time. Use the committed
project and an empty simulator signing configuration. Set `app` and `host` to
absolute trusted checkouts and `SIMULATOR_UDID` to the disposable simulator.
Run against the published baseline and candidate in separate fresh directories.

```sh
xcrun simctl list devices available
work=$(mktemp -d)
git clone --no-local "$app" "$work/client"
cd "$work/client"
git checkout --detach 17d174c8
touch Config/Local.xcconfig
dd="$work/DerivedData"
destination="platform=iOS Simulator,id=$SIMULATOR_UDID"
Scripts/with-build-lock.sh xcodebuild build-for-testing \
  -project Bighelp.xcodeproj -scheme Bighelp -destination "$destination" \
  -derivedDataPath "$dd" -parallel-testing-enabled NO
Scripts/with-build-lock.sh xcodebuild test-without-building \
  -project Bighelp.xcodeproj -scheme Bighelp -destination "$destination" \
  -derivedDataPath "$dd" -parallel-testing-enabled NO \
  -resultBundlePath "$work/Focused.xcresult" \
  -only-testing:BighelpTests/PluginLatestReleaseTests \
  -only-testing:BighelpTests/HostPluginUpdateTests \
  -only-testing:BighelpTests/HostManagementTests \
  -only-testing:BighelpUITests/SystemPageUITests \
  -only-testing:BighelpUITests/FirstRunOnboardingUITests
```

The System page test uses fixtures. The first-run UI test skips plugin
installation. The existing live-host UI probe below needs public GitHub access
and installs real public releases into a disposable home. Use it only for the
published stable baseline. It seeds 2.18.2 at
`34f2a16938ba69185a7f5ed9fa4a963f9a9fe1b4`, opens Settings, taps Update, then
chooses Later. Inspect `plugin_on_host` and the screenshots in addition to
the test status. It has no candidate override, no first-run install assertion
and no restart assertion. The separate `fleet` mode uses two Hermes computers.

```sh
Scripts/with-build-lock.sh python3 Scripts/HostSignInMatrixProbe.py \
  --hermes "$host/.venv/bin/hermes" --simulator-id "$SIMULATOR_UDID" \
  --derived-data "$dd" --results "$work/results" --modes update
xcrun simctl shutdown "$SIMULATOR_UDID"
```

### Controlled candidate acceptance

For unpublished builds a dedicated Apple test fixture is still needed. Inject
the existing `GitHubPluginReleaseSource(fetch:)` dependency into **both** paths
in a disposable test build. The production shared resolver has no launch switch
for this. Serve the same two response shapes as the Linux check, including
`application/x-git-upload-pack-advertisement`, lightweight and annotated tags,
and an unrelated newer RC. Use an isolated host-side mirror and verify the
original request before substitution. Keep host authentication, scanning,
policy and dependency admission intact. Do not publish a release or change a
user's Git, certificate, credential or service settings to run this test.

| Case | Required observation |
| --- | --- |
| Stable plus draft or RC | Only the stable commit can be selected. Reject a draft, prerelease, RC suffix, missing exact tag or bad Git packet. Check refresh, caching and offline failure. No management call for a rejected release |
| First run | Test absent, disabled and already enabled `loopdy`. Check consent, one unforced fresh install, correct toggle, Continue and interruption recovery. No unintended replacement or notification registration |
| Settings and System | Seed 3.59.0 and distinct records in two profiles. Offer the controlled 3.59.1. Verify the exact enabled commit and version on disk. Exercise Later, reload and reconnect. Repeat with equal and newer versions and expect no downgrade |
| Denial or dropped reply | Retain the original on refusal. Check one install, one reconciliation and no false restart prompt. A completed install with lost reply can be recognized by exact readback |
| Incompatible stable | Offer 3.59.2 requiring Hermes 99.0.0 for both fresh install and replacement. Require refusal before altering installed code, enablement, pin, profile data or running services. A later loader error fails the test |
| Activation | Confirm restart in the app. Check independent gateway and dashboard generations, health, reconnect, loaded version, context feature counts and a gateway-only hook against a local stub. A manual restart requirement remains a gap for seamless upgrades |
| Recovery | Restore only the previous verified plugin tree in the disposable host, restart both services and compare both profiles including records written since upgrade. Do not restore stale user data or force a production downgrade |
| Older and mixed clients | Verify contexts with and without the feature header. Use the [OpenClaw checks](HERMES_SDK_OPENCLAW.md) and switch computers while an operation is pending. Only the selected Hermes host may receive a mutation or restart |

Record both service versions, HTTP and manager outcomes, revisions, profile
comparisons, test reports and sanitized screenshots. Keep all secrets out of
logs. Shut down only the simulators and services created for this run. These
focused checks leave the full Apple regression suite and signed-client checks
open.
