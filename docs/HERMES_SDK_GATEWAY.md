# Native gateway migration checks

**Hold the release.** A passing SDK package test cannot establish that the app
can talk to the process running its tools. These checks exercise the current
`loopdy` registration path. They do not establish a minimum compatible Hermes
version for a replacement SDK entry point.

## Reproduce on Linux or macOS

Use a separate disposable Hermes clone and its own populated virtual
environment for each revision. Never use the checkout serving a real user.
The app checkout must include the probes and screen changes at
[`cc81ec34`](https://github.com/promptclickrun/bighelp/commit/cc81ec3442e17cecb11d38eb969f8600903654b7).
These runs used websockets 15.0.1.
Run from the plugin repo. Set `H` to the absolute path of that disposable clone,
`APP` to the app checkout and `CANDIDATE` to a clean plugin checkout.
Use a fresh output directory per run. Run each command independently. A
failed check exits nonzero.

```bash
PY="$H/.venv/bin/python"
CLI="$H/.venv/bin/hermes"
OUT=$(mktemp -d)
export HERMES_DISABLE_LAZY_INSTALLS=1 BIGHELP_TELEMETRY=0
"$PY" "$APP/Scripts/DirectHermesAuthenticationProbe.py" --hermes "$CLI"
"$PY" "$APP/Scripts/DirectHermesPluginProbe.py" --hermes "$CLI" \
    --plugin "$CANDIDATE" --output "$OUT/alerts.json" \
    --preinstalled-fixture --approval-fixture

probe=("$PY" scripts/check_native_gateway.py --hermes "$CLI" --app "$APP" --plugin "$CANDIDATE")
"${probe[@]}" --sessions legacy --isolation in_process
"${probe[@]}" --sessions gateway --isolation in_process
"${probe[@]}" --sessions gateway --isolation host
"${probe[@]}" --webapp
"${probe[@]}" --webapp --screen-only
"${probe[@]}" --sessions gateway --screen-only
"${probe[@]}" --sessions legacy --screen-only
"${probe[@]}" --sessions legacy --dashboard-token
"${probe[@]}" --webapp --dashboard-token
```

For Hermes 0.21.1 and 0.21.2, run only the legacy cases. Each case creates temporary homes and synthetic
accounts, binds only to loopback and uses a local model fixture. The two
`--dashboard-token` cases exercise only Computer Screen. The Webapp case
runs the gateway's sessions-only listener with a local `webapp` configuration.
The others use `hermes serve --isolated --skip-build`. No command asks Hermes to
restart a service. The plugin is preinstalled for these tests. Installer,
scanner and updater acceptance are separate gates.

## Recorded evidence

The control used the tagged 3.59.0 release at `d6feff83`. Initial protocol
runs included the earlier screen change at `3146fce1`. The approval comparison
used all 139 release files exported from `799cda7b9395a99bfcf166c26e62ff8c288a0bd1`
(tree `e3554f1b5124c0ffa24131b53edfb1702f09723a`). The updated screen checks
used `9e8da31bd4425d1da38da3dfae0e3e232c0f61a2`
(tree `71edd1ed1ef26691781b6fc15fb61e2961340bed`). To reproduce either export
in a fresh directory, set `REV` to its commit, run
`python scripts/publish_release.py --export "$CANDIDATE" --source "$REV"`, then
`git -C "$CANDIDATE" init -q` for the app probe's file enumeration.

Runs with the Python client on Linux used the app's authentication
helper and scripted tool model. The simulated phone replies to a read-only
reminder listing with an empty list. The synthetic screen returns an RFB
greeting and echoes test bytes. No VNC login, device, provider or push
delivery is involved.

| Hermes revision | Listener and isolation | Observed result |
| --- | --- | --- |
| 0.21.1, `8226c2f6` | serve, legacy, in_process | Both phones and legacy screen passed. Profile files, board and app state were distinct. Notification capabilities returned the same host key for both profiles. Secure input refused the fixture as a provider credential. |
| 0.21.2, `1c671bea` | serve, legacy, in_process | Both phones and legacy screen passed. Profile files, board and app state were distinct. Both notification profiles reported the same host key. Secure input did not save. |
| 1.1.0, `064c0c9d` | serve, gateway, host | Sign-in succeeded, then authenticated context returned 401. |
| 1.1.0, `064c0c9d` | serve, gateway, in_process | Sign-in, profiles and screen passed. Secure input unavailable. Both phone leases opened but neither tool reached its phone. |
| 1.1.2, `d8778557` | serve, gateway, in_process | Sign-in, profiles and screen passed. Secure input and both phone turns unavailable. |
| 1.1.2, `d8778557` | gateway Webapp, in_process | Sign-in, profiles, scoped plugin screen handshake and both phones passed. Secure input unavailable. |
| 1.1.2, `d8778557` | serve, gateway, host | Sign-in and native chat connected, then authenticated `GET /api/plugins/loopdy/native/context` returned 401. |
| main, `2785c352` | serve, legacy, in_process | Passed sign-in, profiles, secure input, both phones and screen, including a separate run with the old plugin ticket name. |
| main, `2785c352` | serve, gateway, in_process | Both phone turns returned `phone_unavailable` despite successful connect. No secure input prompt or saved value. |
| main, `2785c352` | serve, gateway, host | Sign-in succeeded, then authenticated context returned 401. |
| main, `2785c352` | gateway Webapp, in_process | The first run exposed 68 features, lacked phone tools and returned unknown secure input tool. On the `9e8da31b` export, 82 features appeared. Both phone calls, profiles and scoped screen passed. Secure input was unavailable. The difference in registration remains unexplained. |
| main, `2785c352` | gateway Webapp, loopback dashboard token | Scoped plugin socket opened, echo passed and host ticket replay was refused. No personal identity was fabricated. |
| main, `2785c352` | serve, loopback dashboard token | Context accepted the dashboard credential and returned no personal identity. Scoped mint returned 404 and native mint returned 401. No safe screen upgrade found. |

The profile checks use identical board item IDs in two homes, promote the
writer's idea, mark its feed item read, then confirm the default board stayed
intact. They read the profiles' template, activity and approval lists, change
only the writer's SOUL file, reject a stale digest, and check app-state
revisions and separate people. The legacy context exposes the first 64
features with the same ETag as the full list. An omitted precondition returns
428 and a stale ETag returns 412. An unknown profile returns 404.

A successful simulated phone turn requires an exact agent and durable session,
a rejected wrong-profile connection, rejection of an ambiguous second phone,
a rejected wrong-agent result, a valid result, and refusal of a replay.
A successful secure input turn also checks the synthetic value was written to
the disposable profile and did not appear in the reply or stored messages.
The legacy comparison is diagnostic. Do not change a person's dashboard
session mode or disable isolation to get a green result.

## Registration and delivery

Repeated the legacy, gateway and Webapp commands above in sequence on
`2785c352` with the `9e8da31b` export, using a fresh pair of profiles each
time. The probe reads `native/context` and the public `plugins.manage` list
before and after the turns. It prints only feature and tool names known to
this checkout, counts of other names and fixed event categories. It discards
the underlying log text. A host omitting the tool list is marked unreported.

| Surface | Features, full / old client | Registered tools | Secure input | Simulated phones | Exit |
| --- | --- | --- | --- | --- | --- |
| Standalone, legacy | 82 / 64 | 53 | Saved, transcript clean | Both answered | 0 |
| Standalone, gateway | 82 / 64 | 53 | Unavailable | Both reported `no_channel` | 1 |
| Gateway Webapp | 82 / 64 | 53 | Unavailable | Both answered | 1 |

The inventories stayed the same throughout each run. All three passed
sign-in, profile and signed screen checks. Each logged middleware
registration in the default profile. Neither gateway-backed run logged
that event for the writer. No run reported a load timeout or discovery
error. The earlier 68-feature result remains unexplained. The stable
53-tool runs independently reproduce the delivery failures.

## Service activation and rollback

The activation probe needs the **two clean packages**, separate from the
source checkout containing the probe. Run from the plugin repo using the
disposable host and app variables above. The example uses the same release
and export inputs as [the updater check](HERMES_SDK_UPGRADE.md), with both
manifests left at 3.59.0.

```bash
set -o pipefail
PACKAGES=$(mktemp -d)
mkdir "$PACKAGES/release"
git archive d6feff83969a669fd39f3bce7ec38fdc1163f828 | tar -x -C "$PACKAGES/release"
"$PY" scripts/publish_release.py --export "$PACKAGES/candidate" \
    --source bc15518edb033fca0322f102c0616a4fcc552fb2
"$PY" scripts/check_native_gateway.py --hermes "$CLI" --app "$APP" \
    --activation-from "$PACKAGES/release" --plugin "$PACKAGES/candidate"
```

Each generation starts `hermes gateway run --quiet --sessions-only` with a
loopback Webapp, then `hermes serve --isolated --skip-build` on a second
loopback port. The signed dashboard must report a ready gateway relay with
no local sockets. The probe stops only those foreground child processes
with Ctrl+C, dashboard first. After both exit, it moves each profile's
installed package to a backup and copies the candidate. For rollback it
moves the saved packages back. It compares every installed file's SHA-256
with the package before starting either service, ignoring Git metadata and
Python cache files. It never restores the profile data from a snapshot.

Two runs on Linux used Hermes `2785c352a15684e0a0c4c16790c4dd5d2ce31bcf`.
The initial pair was plugin `9e8da31b` and app probes at `cc81ec34`.
The repeat used plugin `bc15518e` (package tree
`77fbb69f791fa0a1e6a901170bb237a3356aaf6f`) and app probes at `17d174c8`.
The latest repeat's first setup attempt correctly refused a reference
directory containing test helpers. Extracting the clean release with
`git archive` as above restored the exact baseline. Results below matched
on both completed runs. The two processes signed in separately
with the same synthetic user in each generation. Each opened an authenticated
WebSocket, checked the 53 registered tools and completed a new local
model turn. Each read back all transcripts so far through the HTTP session
API. Counts below are cumulative at the end of each generation.

| Installed package | Fresh runtimes | Full / old client | Screen header offered | App-state revision | Transcripts | Dashboard / gateway stop |
| --- | --- | --- | --- | --- | --- | --- |
| Released 3.59.0, 137 files | 1, 2 | 80 / 64 | No | 1 | 2 | 0 / 0 |
| Candidate, 139 files | 3, 4 | 82 / 64 | Yes | 2 | 4 | 0 / 0 |
| Restored backups, 137 files | 5, 6 | 80 / 64 | No | 3 | 6 | 0 / 0 |

The activation run exited 0. The restored release read the candidate's
app-state revision and both of its transcripts, then wrote a new revision
and two more chats. Runtime numbers are ordinals. The probe rejects reused runtime IDs and
checks the actual `computer-screen/observe` response on both services.
Every read must preserve both boards including the writer's promoted idea
and read flag, separate SOUL contents and distinct notification key IDs.
The gateway reads the previous app state before writing a new revision.
The dashboard checks that revision. No messaging bots or periodic cron
jobs run. This covers planned foreground stops and cold starts. System
service managers, live hot reload, token continuity, iOS and automatic
restart by the updater are outside this test.

The current host exposes two additional features on this candidate,
`native-project-git-read-v1` and `native-voice-catalog-v1`. They move
`native-device-permission-request-v1` and `native-marketplace-v1` outside
the capped first 64. Both remain in the full response. In the app history,
`dbcd2773` introduced the full feature header alongside permission requests.
Its descendant `38613609` added the marketplace. A search of Swift sources
at `81133018`, the parent of `dbcd2773`, found neither displaced label.

## Computer Screen

The new app and plugin negotiate `X-Bighelp-Screen-Ticket` through
`ticketHeader` in `observe`. Hermes' support redactor masked a synthetic
`ticket` query value but left the proposed `screen_ticket` visible. The
header keeps the proof out of URLs and access logs that capture URLs.
The app checks the fixed name, 43 base64url bytes and the absence of a
conflicting proxy header. It preserves existing proxy settings. Hermes'
own proof uses a separate fresh subprotocol ticket. No new reusable
Hermes credential is stored or sent on the plugin socket. As with
any secret, exclude both headers from proxy debug traces.

The `--screen-only` runs verified the upgrade, RFB greeting, echo, rejection
of a wrong screen ticket and rejection of a second use. Signed listeners
also rejected missing, wrong and replayed host tickets. Webapp negotiated
`hermes-plugin-v1` on 1.1.2 and main. Standalone runs used
`hermes-gateway-v1` on 1.1.0, 1.1.2 and main and no host ticket on 0.21.1 and 0.21.2.
Separate controls with the exact 3.59.0 plugin succeeded using its
`?ticket=` on 0.21.1 and main standalone. The tests exercise protocol
compatibility using Python. Actual Apple URLSession behavior is pending.

The focused `test_computer_screen` suite ran 24 tests on each of the five
Hermes revisions. All 24 passed on 1.1.0, 1.1.2 and main. The two older
revisions passed 22 and skipped two checks for the newer socket gate.

## Approvals and notification privacy

The app probe creates a temporary **pre-authorized** synthetic subscription,
registers a distinct ephemeral recipient public key via the real enrollment
endpoint, and checks the pending version 3 envelopes and their version 2 seals.
It advertises `client.capabilities`, answers a server request or the older
`approval.request` by exact request ID, and checks that the temporary file's
mode is unchanged, the approval retires, and the subscribed chat completes.
The test never approves a command. Classifying a real rejection as success
would hide missing observer hooks, so the probe requires the journal entries
as well as the socket response.

On 0.21.1 with 3.59.0, both `approval.required` and `session.completed` had the
stored session ID inside the outgoing top-level `turnId`. The command stayed
out of the outgoing body and `sessionReference` was already hashed. On
0.21.1, 0.21.2, 1.1.0, 1.1.2 and main the `799cda7b` export returned
`outgoingSessionIdFields: {}`. All five runs observed the pending alert, denied
the exact request, confirmed retirement and received sealed completion. The
first 1.1.0 run checked the journal too early. The successful rerun used the
bounded journal wait at app revision `311168fb` and denies the request even
on assertion failure. The other four ran the same assertions at `27ab6ef7`.
The relay alias keeps the original local turn and event identity. Separate
regressions must cover previously queued retries. This evidence covers the
local queue and recipient binding only. Cloud enrollment, actual notification
delivery and lock-screen presentation remain unverified.

## Required host contracts

* The separate session gateway can be in a different process from the
  dashboard. [Hermes selects the session owner here](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/web_server_session_relay.py#L42-L85).
  The current phone hub shares memory only within a process. A supported
  handoff needs to address the exact signed-in owner, plugin, profile,
  stored session, live turn and tool call. Keep cancellation, revocation,
  lease expiry and exactly-once results. The host should present and persist
  secure input and return only the outcome to the plugin.
* An isolated plugin needs an immutable, verified request identity, including
  the authenticated profile, distinct from a dashboard-wide grant. The
  [hosted HTTP bridge](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/plugin_host_http_auth.py)
  carries an admission bit. That bit alone cannot substitute for an individual
  login. Do not forward bearer tokens, cookies or unverified identity headers.
* [Webapp ticket policy](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/web_server_surface.py)
  restricts scoped minting to Webapp. Extend the same one-use plugin/profile
  ticket service to signed-in standalone listeners, including loopback
  dashboard sessions. [Scoped redemption](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/web_session_sockets.py#L264-L302)
  forbids `?ticket=`, hence the negotiated screen header. Current gated
  serve consumes a fresh native ticket in the gateway subprotocol. The old
  app's bare screen ticket alone fails the modern upgrade gate. Retain the
  original query spelling for legacy plugins and clients. Never send a reusable
  session credential to the plugin socket.

## Mac acceptance still required

This Linux environment has no Xcode, CoreSimulator or Apple URLSession
runtime. Linux Swift checks cannot establish an Apple build. On a Mac
with a dedicated disposable simulator and the test target dependencies ready,
run from the app checkout. Use one derived-data directory per worktree.

```bash
Scripts/with-build-lock.sh xcodebuild build-for-testing -project Bighelp.xcodeproj \
    -scheme Bighelp -destination "platform=iOS Simulator,id=$UDID" -derivedDataPath "$DD"
Scripts/with-build-lock.sh xcodebuild test-without-building -project Bighelp.xcodeproj \
    -scheme Bighelp -destination "platform=iOS Simulator,id=$UDID" -derivedDataPath "$DD" \
    -only-testing:BighelpTests/BotScreenStateTests
Scripts/with-build-lock.sh "$PY" Scripts/DirectHermesNativeProbe.py --hermes "$CLI" \
    --ios-tests --simulator-id "$UDID" --derived-data "$DD" --result-root "$OUT/native"
Scripts/with-build-lock.sh "$PY" Scripts/HostSignInMatrixProbe.py --hermes "$CLI" \
    --plugin "$CANDIDATE" --simulator-id "$UDID" --derived-data "$DD" --results "$OUT/matrix" \
    --modes open,password,sso,tools,device,features,fleet,reconnect,media,apps,bigfiles,drafts,appstate
```

Use empty simulator-only data. Check owner changes during socket mint, replay
and reconnect, old and new app/plugin combinations, proxy and TLS handling,
workspace acceptance and the two-host Hermes/OpenClaw switch. Also run the full
app regression suites and shared Catalyst and visionOS builds. Push delivery
and device-only permissions need a separate approved test environment. Nothing
here validates production account access or a release.
