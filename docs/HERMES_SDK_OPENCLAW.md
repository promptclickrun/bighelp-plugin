# Keeping the OpenClaw companion working

**The Hermes SDK migration remains incomplete.** These checks cover the library the
[bighelp app's OpenClaw adapter](https://github.com/promptclickrun/bighelp/tree/311168fb1dacf4e170330d62dc31b50a04fc858b/openclaw)
uses and the boundary between two hosts. They do not qualify a new Hermes entry point or a release.

## What must stay compatible

OpenClaw owns the Gateway connection, sign-in, permissions, tools and sessions. An ordinary
Gateway works without the optional plugin. With the plugin, the app still connects directly to
OpenClaw. The Gateway authenticates requests at `/api/plugins/loopdy` and checks operator access.
Its Node service forwards a small set of headers over private pipes. The Gateway bearer token
stays out of the Python worker.

- `openclaw/companion/bridge.py` runs the worker in isolated Python. It imports `loopdy_plugin`
  as a library. Keep importing it and describing its tools possible without installing Hermes,
  initializing the Hermes entry point or opening a database.
- `registry.py` calls shared tool factories. It keeps the Gateway's reviewed tool list, removes
  Hermes-only guidance and limits board images to HTTPS references. The Swift installer reviews the
  same names in `Bighelp/DirectHermes/OpenClawPlugins.swift`. The probe compares the worker's schema
  output across library revisions and checks both lists. The running adapter still accepts compatible
  additive library updates.
- `host.py` supplies its own profile, session, workspace, store and notification bindings in the
  worker process. It mounts reviewed routes and operations only. Keep new Hermes SDK dependencies
  outside that import path. A change in a shared factory or callback needs a worker test even if
  ordinary Hermes registration passes.
- The adapter already excludes ten Hermes tools covering browser results, agent creation, the three
  Spaces tools, workflows, reactions, secure input and two catalog publication tools. It shows
  products supplied to `bighelp_show_app`. Rewriting priced links in a finished reply is specific
  to Hermes. See the [app's scope and checks](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/openclaw/README.md#scope-and-checks)
  for the existing differences.

## Evidence from Linux

The full companion suites ran in fresh homes using Git archives of the
[plugin candidate](https://github.com/promptclickrun/bighelp-plugin/commit/799cda7b9395a99bfcf166c26e62ff8c288a0bd1),
[app adapter](https://github.com/promptclickrun/bighelp/commit/311168fb1dacf4e170330d62dc31b50a04fc858b)
and [3.59.0 release](https://github.com/promptclickrun/bighelp-plugin/tree/d6feff83969a669fd39f3bce7ec38fdc1163f828).
The mixed runs used a disposable clone of [Hermes main](https://github.com/NousResearch/hermes-agent/tree/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf).
The adapter, manifests and Swift tool review list were unchanged from app revision
`dd88b821f43262b464d44f586ab4d422d46a0f5a` through `17d174c81179eb916b535576be4778417e208c47`.
The app declares an [OpenClaw minimum of 2026.12.21](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/openclaw/package.json).
These versions record the test inputs. They add no runtime version check.

The latest mixed run paired [plugin bc15518](https://github.com/promptclickrun/bighelp-plugin/commit/bc15518edb033fca0322f102c0616a4fcc552fb2)
and [app 17d174c8](https://github.com/promptclickrun/bighelp/commit/17d174c81179eb916b535576be4778417e208c47)
with OpenClaw 2026.12.24. Only `managed_notifications.py` changed in the production plugin
since `9e8da31`. The Python worker had no Hermes installation and matched all 43 schemas
and 25 results from 3.59.0. The separate Hermes dashboard advertised 64 features without
the extension header and 82 with it. The earlier run on `799cda7` returned 64 and 68.
OpenClaw advertised 42 to both clients on both runs. These counts describe the observed
hosts. The [gateway checks](HERMES_SDK_GATEWAY.md) cover differences in feature registration.
Each host refused the other's credential without echoing it.

| Check | Result |
| --- | --- |
| Candidate with Python 3.12.14 and no Hermes | All 17 Python tests passed in 49.21 seconds. All 52 Node tests passed in 162.62 seconds. None were skipped. Node 24.24.0 ran the complete app adapter suite with real workers, simulated Gateway events and stand-ins for provider and push delivery. |
| Released archive in a separate home | The same 17 Python tests passed in 66.11 seconds. All 52 Node tests passed in 142.11 seconds. None were skipped. |
| Computer Screen header revisions [plugin 9e8da31](https://github.com/promptclickrun/bighelp-plugin/commit/9e8da31bd4425d1da38da3dfae0e3e232c0f61a2) and [app cc81ec34](https://github.com/promptclickrun/bighelp/commit/cc81ec3442e17cecb11d38eb969f8600903654b7) | In a fresh home without Hermes, 17 of 17 Python tests passed in 43.74 seconds and 52 of 52 Node tests passed in 99.83 seconds. None were skipped. The pipe test took 1.12 seconds. This run exercised the companion and did not open a screen connection. |
| Notification recovery revision `bc15518` with app `17d174c8` | All 17 Python tests passed in 89.55 seconds under Python 3.12.14, including both alert cases. The complete Node 24.24.0 rerun passed all 52 tests in 96.71 seconds. None were skipped. The mixed run passed with the same archives and an isolated worker. |
| Released and candidate worker catalogs | All 43 reviewed names agreed with Swift and the Gateway. The catalog bytes matched in the dedicated worker and with Hermes installed under Python 3.14.10. |
| Renderer and form calls | 25 results matched byte for byte through the app's `Registry.invoke` with a fixed clock, fixed form ID and a real temporary store. This includes 16 accepted and rejected v2 fixtures, four simple cards, checklist, selection, automation, a static card and a wrong-session refusal. |
| [Official npm Gateways](https://www.npmjs.com/package/openclaw?activeTab=versions) 2026.12.21, 2026.12.22, 2026.12.23 and 2026.12.24 | The real Gateway loaded the adapter with a separate worker without Hermes. Each returned 42 features, rejected anonymous access, rejected stale ETags with 412, kept separate notification keys for two agents and refused unknown agents and an excluded file route. |
| Simultaneous Hermes and OpenClaw | Both served native HTTP on separate loopback ports. Each rejected the other host's credential and ETag. Separate writes with identical person and device IDs read back the expected layout on each host before any client sync. Older app requests stayed within 64 feature names. |
| Stock 2026.12.24 Gateway | Startup succeeded without the plugin and the native context returned 404. |
| Explicit denial on 2026.12.24 | With Hermes available in the worker and `bighelp` in both `tools.alsoAllow` and `tools.deny`, the context published 41 features and reported `tools_not_allowed`. The Gateway returned 404 for direct operator calls to both `bighelp_render_summary` and `bighelp_board`. Both boards stayed empty. |
| Operator chat on 2026.12.24 | The official CLI created a session using the app's key shape. The speaker route returned 200 for the owner and 404 for a different agent or session. `/tools/invoke` returned a native summary card and posted an idea visible only to its agent. No model turn ran. |

The 40 MiB pipe test uses a synthetic worker. Earlier concurrent runs of the released archive
exceeded its three-second limit on Node 24.22.3 and 24.24.0. It also failed on the untouched
plugin main with Node 24.22.3. The sequential full runs above passed the unchanged test on
Node 24.24.0 in 1.96 seconds for the candidate and 2.41 seconds for the released archive.
On `bc15518` the first Node run passed 51 tests. The synthetic worker returned all
40 MiB but took 3.38 seconds during host dependency preparation. After the mixed
hosts stopped, the full suite ran again in a fresh home with the original deadlines.
The pipe test passed in 1.83 seconds. Timing under load remains variable.

An early denial test returned HTTP 500 during teardown of concurrent startup checks. The
isolated denial run above passed on the [later plugin revision](https://github.com/promptclickrun/bighelp-plugin/commit/9e8da31bd4425d1da38da3dfae0e3e232c0f61a2)
with the same app adapter and Hermes installed in the worker. It repeated the catalog and
card comparisons and created an empty operator chat before attempting both direct calls.
The Computer Screen grant was the only production change between `799cda7` and `9e8da31`.

The catalog SHA-256 was `af8d0d1b6ca5b2c25a7e32bef9136f2b6ff02465f9b5ea66c4b90c8102725863`.
The 25 card results had SHA-256 `b719606bece0a19593d56ec273c64c9400c4e14bd66975264a8f029cb4307c8b`.

## Repeat the checks

Start in this checkout with the app next to it. Use Bash, a clean test account, a private
temporary directory, Node 24.24.0, Git and `uv`. Use only trusted source. Give the dashboard its
own disposable clone. Starting it against a shared clone can change that clone's launchers.
The probes use fresh homes, synthetic data and locally generated credentials. No device,
model key, push enrollment or existing sign-in is needed.

```bash
set -euo pipefail
umask 077
work="$(mktemp -d)"
app_source="$(cd ../bighelp && pwd)"
app="$work/app"
header_app="$work/header-app"
settings_app="$work/settings-app"
git -C "$app_source" rev-parse HEAD
git rev-parse HEAD
node --version
mkdir -p "$work/candidate" "$work/released" "$work/header" "$app" "$header_app"
mkdir -p "$work/notifications" "$settings_app"
git -C "$app_source" archive 311168fb1dacf4e170330d62dc31b50a04fc858b \
  openclaw openclaw.plugin.json Bighelp/DirectHermes/OpenClawPlugins.swift package.json | tar -xf - -C "$app"
git -C "$app_source" archive cc81ec3442e17cecb11d38eb969f8600903654b7 \
  openclaw openclaw.plugin.json Bighelp/DirectHermes/OpenClawPlugins.swift package.json | tar -xf - -C "$header_app"
git -C "$app_source" archive 17d174c81179eb916b535576be4778417e208c47 \
  openclaw openclaw.plugin.json Bighelp/DirectHermes/OpenClawPlugins.swift package.json | tar -xf - -C "$settings_app"
git archive 799cda7b9395a99bfcf166c26e62ff8c288a0bd1 | tar -xf - -C "$work/candidate"
git archive 9e8da31bd4425d1da38da3dfae0e3e232c0f61a2 | tar -xf - -C "$work/header"
git archive bc15518edb033fca0322f102c0616a4fcc552fb2 | tar -xf - -C "$work/notifications"
git fetch --no-tags origin refs/tags/v3.59.0
git archive d6feff83969a669fd39f3bce7ec38fdc1163f828 | tar -xf - -C "$work/released"
uv venv --python 3.12 "$work/worker"
export PYTHON="$work/worker/bin/python"
uv pip install --python "$PYTHON" -r "$app/openclaw/companion/requirements.txt"
git clone https://github.com/NousResearch/hermes-agent.git "$work/hermes"
(
  cd "$work/hermes"
  git checkout --detach 2785c352a15684e0a0c4c16790c4dd5d2ce31bcf
  uv sync --frozen --python 3.14
)
uv pip install --python "$work/hermes/.venv/bin/python" -r tests/requirements.txt
gateways=()
for version in 2026.12.21 2026.12.22 2026.12.23 2026.12.24
do
  mkdir -p "$work/$version"
  (cd "$work/$version" && npm install --ignore-scripts --no-audit --no-fund "openclaw@$version")
  gateways+=(--openclaw "$work/$version/node_modules/.bin/openclaw")
done
```

Run the complete companion suites against each library. Setting `BIGHELP_PLUGIN_PATH`
matters because the Node suite otherwise skips cases requiring the real worker.

```bash
run_companion_suites() (
  library="$1"
  cd "$2/openclaw"
  run="$(mktemp -d "$work/suite.XXXXXX")"
  mkdir -p "$run/home" "$run/tmp" "$run/profile"
  isolated=(env -i HOME="$run/home" TMPDIR="$run/tmp" HERMES_HOME="$run/profile"
    USER=fixture_user LOGNAME=fixture_user LANG=C.UTF-8 PATH="$PATH" PYTHON="$PYTHON"
    BIGHELP_PLUGIN_PATH="$library" BIGHELP_TELEMETRY=0 HERMES_DISABLE_LAZY_INSTALLS=1
    HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1
    NO_PROXY=127.0.0.1,localhost npm_config_update_notifier=false)
  "${isolated[@]}" PYTHONPATH="$library:$PWD/companion" "$PYTHON" -B -m unittest discover -s test -p '*_test.py' -v
  "${isolated[@]}" npm test
)
run_companion_suites "$work/candidate" "$app"
run_companion_suites "$work/released" "$app"
run_companion_suites "$work/header" "$header_app"
run_companion_suites "$work/notifications" "$settings_app"
```

[The host probe](../scripts/openclaw_probe.py) starts only disposable processes. It accepts
`--plugin` for an unpacked candidate. It runs [the card comparison](../scripts/openclaw_cards.py)
in a separate interpreter per library. The operator option uses the Gateway's own
[RPC interface](https://docs.openclaw.ai/cli/gateway/query) and
[tool policy](https://docs.openclaw.ai/gateway/tools-invoke-http-api).

```bash
probe=("$PYTHON" scripts/openclaw_probe.py --app "$app" --plugin "$work/candidate" --baseline "$work/released")
latest="$work/2026.12.24/node_modules/.bin/openclaw"
"$PYTHON" scripts/openclaw_probe.py --app "$settings_app" --plugin "$work/notifications" \
  --baseline "$work/released" --python "$PYTHON" --hermes "$work/hermes" --openclaw "$latest"
"${probe[@]}" --python "$PYTHON" --hermes "$work/hermes" "${gateways[@]}"
"${probe[@]}" --python "$PYTHON" --openclaw "$latest" --operator
"${probe[@]}" --python "$work/hermes/.venv/bin/python" --with-hermes --openclaw "$latest" --stock --deny
"$PYTHON" scripts/openclaw_probe.py --app "$app" --plugin "$work/header" --baseline "$work/released" \
  --python "$work/hermes/.venv/bin/python" --with-hermes --openclaw "$latest" --operator --deny
```

## Remaining app checks

Linux had no Xcode, `xcrun` or iOS Simulator. On a Mac with Xcode, Swift 6 and an available
iOS 17 or later simulator, run the full app suite. Follow the [app's build guidance](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/AGENTS.md).
These focused checks cover saved transport, credential
selection, installation policy, reconnects, the list of computers and cross-computer rooms.

```bash
cd "$app_source"
xcrun simctl list devices available
# Set SIMULATOR_UDID to the chosen iPhone simulator.
Scripts/with-build-lock.sh xcodebuild test -project Bighelp.xcodeproj -scheme Bighelp \
  -destination "platform=iOS Simulator,id=$SIMULATOR_UDID" -derivedDataPath "$work/DerivedData" \
  -only-testing:BighelpTests/IndependentHostScopeTests -only-testing:BighelpTests/OpenClawGatewayTests \
  -only-testing:BighelpTests/OpenClawPluginsTests -only-testing:BighelpTests/HostManagementTests \
  -only-testing:BighelpTests/FleetStoreTests -only-testing:BighelpTests/CrossComputerRoomsTests
```

The app tests use fixtures. Its `HostSignInMatrixProbe.py --modes fleet` exercises two Hermes hosts.
A mixed pass still needs the current and previously supported app builds connecting to both types
of disposable host. Switch between them, restart and reconnect, check credentials and stale callbacks,
try OpenClaw with and without the companion and verify the correct chat receives each approval and
phone-tool request. Check notification privacy and delivery separately. These probes do not exercise
real push delivery, live voice, paid providers, the managed installer, full model-driven turns or
physical phone behavior. Keep those release gates open.
