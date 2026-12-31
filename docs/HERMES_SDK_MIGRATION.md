# Bighelp on the Hermes Python SDK

**Release blocked.** Bighelp still exports only `register(ctx)`. The isolated SDK package
under `scripts/sdk_cards` exercises a real subset. It must never replace an installed
`loopdy`. It has no phone channel, approval delivery, platform, dashboard or upgrade worker.
A successful check of that package cannot qualify the production plugin.

The [SDK guide](https://hermesagent.com/docs/developer-guide/plugins/sdk-guide) describes a
catalog submission requirement on January 31, 2027. Bighelp installs from its own GitHub
release. No runtime cutoff was established. The same guide says the legacy entry takes
precedence when both exports exist. Keep one production entry until the last required
capability is supported and tested. Do not hide imports, force the scanner, change the
user's listener configuration or ship an SDK package that falls back to legacy code.

## Baseline and scope

- Compared the exports at `9e8da31bd4425d1da38da3dfae0e3e232c0f61a2` and
  `bc15518edb033fca0322f102c0616a4fcc552fb2` with the actual
  [3.59.0 release](https://github.com/promptclickrun/bighelp-plugin/commit/d6feff83969a669fd39f3bce7ec38fdc1163f828).
  Development started at `b216c6de13c9024c85d99bb942b5c84448597a06`. The installable
  tree keeps the version, manifest, dashboard identity, `loopdy` home, skill prefix,
  platform, toolset alias, routes, settings and existing store formats.
- [Generated inventory](HERMES_SDK_INVENTORY.md) lists every tool, hook, middleware
  registration, CLI leaf, skill, named service, detected outbound RPC, HTTP and WebSocket path,
  process feature and Hermes module dependency. Run the inventory to get full schemas,
  platform parameters and source expressions. The scanner counts shipped Python, including
  the dashboard entry. It finds 120 files and 286 static imports plus 11 literal dynamic
  references in the release, 122 files and 288 static plus 11 dynamic in the candidate.
  Both touch 75 files when dynamic references count. Earlier repository-wide estimates
  used a different file set and module filter. This is an import count, not a measure of
  how many APIs are portable.
- No differences in the 53 production tool names, descriptions, argument schemas, async
  flags, toolset, emoji, 39 hooks across 17 names, four wrappers across two middleware
  targets, both CLI trees, four skills, prompt, platform options, approval name or
  140 route patterns. No inbound plugin RPC registration. The eight core RPC methods
  detected by the scanner are outbound uses. Method strings built dynamically and behavior
  inside route bodies still require runtime tests.
- On current main the registration process advertised 82 features versus 80 in the release.
  The two additions were restored `native-project-git-read-v1` and `native-voice-catalog-v1`.
  Keep `X-Bighelp-Features: all` and the 64-entry old-client limit. A connected app sees a
  listener-specific subset. WebSocket observation adds `ticketHeader`. Approval delivery now
  refuses reused IDs, and the relay aliases turn IDs containing a raw session ID. The
  original turn stays in the authenticated local event detail. These are observable changes.
- [Native checks and app requirements](HERMES_SDK_GATEWAY.md) cover the
  [app draft](https://github.com/promptclickrun/bighelp/pull/1176).
  [OpenClaw evidence](HERMES_SDK_OPENCLAW.md) and [installer evidence](HERMES_SDK_UPGRADE.md)
  are independent gates. [Shipped client selection, readback and Mac steps](HERMES_SDK_APP_RELEASE.md)
  cover the app paths separately. No live service, external issue or release is part of these tests.

## Version policy

Use **Hermes 1.1.0 or later for the isolated SDK experiment only**. The
[public reference](https://hermesagent.com/docs/developer-guide/plugins/sdk) and
[versioned SDK](https://github.com/NousResearch/hermes-agent/tree/v1.1.0/hermes_sdk)
are the baseline for the mappings below. The compared revisions are reproducibility
inputs, never runtime pins.

| Hermes | Tested source | Purpose |
| --- | --- | --- |
| 0.21.1 | `8226c2f6a283c48fb97c1750a0ec2907739146d0` | Existing plugin compatibility floor |
| 0.21.2 | `1c671beab29164d8931c5d01c5739502267089d8` | Second legacy CI target |
| 1.1.0 | `064c0c9df2d1df27a813b5978bcd11fd757dcb2d` | Earliest SDK host exercised |
| 1.1.2 | `d8778557d325ba4ad5c7da02ec9717c7e7b72e66` | Released SDK comparison |
| main | `2785c352a15684e0a0c4c16790c4dd5d2ce31bcf` | Current source snapshot |

A future production SDK floor is **unknown**. Raise it only after the required host
contracts land and work on the actual minimum. Keep the supported legacy distribution
compatible with 0.21.1 while old clients fetch the global latest. Both old installers can
replace a working copy with a future-floor package even when Doctor refuses it. A
tagless source checkout can also report an unknown base version. Admission must happen
before changing files across all paths. Preserve a working copy and data through
incompatible updates and rollback without per-user configuration.

The [legacy storage guide](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/apps/docs/content/en/developer-guide/plugins/index.md#hermes_state-deprecated-use-the-storage-interface)
documents `persistence_assembly` and the compatibility modules through 1.2, with removal
no earlier than 1.3. The older modules already lack some individual methods. This draft
uses read-only readers and a scoped reaction writer on newer legacy hosts. It selects
the earlier storage interface only when the newer module is absent. A failed open must
never try another store or another profile. Voice discovery uses Hermes' profile-scoped
provider registry with configured command precedence. Neither bridge belongs in the
SDK package. The remaining state readers, old SQL and lifecycle workarounds need host
support before the entry point can change.

## Feature and boundary matrix

The public candidates below refer to the 1.1.0 baseline unless stated otherwise.
**Exercised** means the named check ran. **Partial** identifies a usable declaration
with remaining semantic or integration work. **Missing** means no equivalent was
found on any of the three SDK revisions. **Unverified** includes live or simulator
behavior outside the fixture. Each row must reach verified parity before release.

| Surface and legacy dependency | Closest public contract | Evidence and remaining gate |
| --- | --- | --- |
| Loader, per-profile data, registration and unload | `Plugin`, `setup`, `SetupContext.on_cleanup`, `spawn`, `Services.profile`, `data_dir`, `legacy_data_dir`, `process_role` | **Partial.** The card package runs through the actual SDK loader in both modes. Discovery and activation differ. Prove one owner per profile, reload fencing, migrations, resource cleanup and restart of pending work. Legacy registration still wins at the root. |
| 13 display renderers and form response retrieval | `Plugin.tool`, `ToolParams`, `ToolCall.session_id`, `services.policy` | **Exercised.** All 14 use shared production handlers. TestHost checks 23 input vectors, forged context keys, wrong profile and session, one consume and answer erasure. Real dispatch checks summary and stored form retrieval. SDK emits empty `required` for the four v1 tools where legacy omits it. Typed arguments can reject bad input earlier. Literal schema and error parity remain gates. |
| Remaining 39 tools including native object cards, saved UI, drafts, photos, HTML apps and Spaces | `Plugin.tool(toolset="bighelp")`, injected call context, `services.events`, `services.state` | **Partial.** Preserve wire schemas `loopdy.card` and `loopdy.generative_ui`, rendered-object eligibility, refusal codes, per-turn attribution, retention and the `loopdy` saved-selection alias. SDK may not silently broaden an available toolset. No matching declaration for the global toolset alias was found. |
| Tool-request observers and phone execution in `native_device_tools` | `Plugin.middleware(middleware.tool_request)`, `middleware.tool_execution`, `tool.observe_call`, `Next` and `Forward` | **Missing owner transport.** Preserve all 13 iPhone tools, per-kind permission requests, leases, location, waiting, profile and active-session checks. An observer must preserve arguments and approvals. Call downstream once for unhandled calls. The dashboard and default session gateway do not share the lease in the real tests. |
| Approvals, secure input, templates, catalog and workflow mutations | `Plugin.approval_transport`, `ApprovalRequest.respond`, `approval.requested/resolved`, `tool.before_call` | **Partial.** The unchanged presenter interface runs with real SDK request types. A synthetic answer checks scope, denial, offline and timeout. Current transport registration requires in-process ownership. A hook or choice dialog cannot replace host-owned approval for an action inside a tool or the secret-capture callback. Test digest, owner, deadlines and late replies on the actual app. |
| Push, pairing, device settings, encrypted notification subscriptions, quiet hours, live alerts, delivery links and Live Activities | `turn`, `stream`, `model.request`, `tool` and `approval` observations, `services.redaction`, `http`, declared secrets | **Partial.** Legacy tests cover subscription, device-specific encryption, retries, expiry and retirement. Missing verified request identity, authorization over a sibling, cross-process observations, exact delivery filters and host receipts. Real APNs and notification extension delivery are unverified. Preserve existing recipient keys and grant identities. |
| Browser previews and shopping rewrites | `model.output` with `hold_stream=True`, `tool.finished`, `policy` | **Semantics change.** The SDK composes transforms and can withhold a reply on failure. The legacy first nonempty rewrite wins. Preserve one combined rewrite, original reply identity, media provenance, safe navigation and per-chat browser ownership. The SDK has no equivalent browser supervisor. Test competing transforms, streaming, failures and replay. |
| Feed, Ideas, Goals, categories, user feedback, activity, People, team, app state and templates | Profile data directory, `services.state`, session facts, `turn.before_start`, `turn.reply_ready`, `turn.end` and kanban hooks | **Partial.** Fixture writes and matching revisions on one profile cannot authorize another. Keep stable IDs, conditional requests, agent-scoped storage and ETags. The same turn ID must be isolated across hosts and people. The hooks inventory distinguishes `turn.end` from `session.close`. |
| Room member activity, typing, agent chat, background work, Today and deliveries | `gateway.room.member_activity`, `stream.delta`, `subagent.started/stopped`, `services.sessions` | **Missing.** SDK stream observations can drop older deltas. No authoritative owner stream, room-membership lookup, live lease status, worker progress, process output or resume/interrupt clients. Preserve revocation, ordering and gap recovery. |
| Durable chats, reactions, Bot Chat, transcript append, history and compression | `SessionReader.get/list/lineage/transcript/last_messages/usage` and `SessionService.post` | **Missing.** Reads are scoped to the current profile. A posted message does not supply exact row edits, reactions, hidden chat creation, creation receipts, compression ownership, atomic voice append or an active-turn lease. `durable_sessions.py` still contains legacy lifecycle rebinding and a private read. Keep these out of the SDK path. |
| Platform, target parser, standalone sending and scheduled delivery | `Plugin.platform`, `Platform`, `PlatformTraits`, `standalone_send`, `parse_target`, `config_connected` | **Partial.** Preserve `loopdy`, `LOOPDY_HOME_TARGET`, target validation, registration checks, PII-safe behavior, update-command refusal, 100,000 character limit and intact card envelopes. Test selection, retries and adapter cleanup. A platform and live approval transport cannot simply move into host isolation. |
| CLI, skills, per-session prompt and RPC | `Plugin.cli_command`, `CliArgument`, `CliUI`, `Plugin.skill`, `system_prompt_section`, `PromptSession`, `Plugin.rpc` | **Partial.** Two names with 19 leaves each, four skills and one frozen section. Preserve unlisted alias, flags, input, JSON, exit codes and prompt budget. Include shell-free scheduled `space update` input. Declaring a plugin RPC does not grant access to existing host RPCs. |
| Native API, profiles, workspaces, project Git, uploads, media and computer screen | `DashboardBackend.build_router(DashboardServices)`, request-bound `services`, `profiles`, `profile_home`, `policy`, `media` | **Missing.** Profile names do not confer authority. A buffered HTTP bridge cannot serve every socket or prove a person's identity. Scope each read and write, enforce path and upload limits, preserve file grants, symlink checks, chat-owned workspace, signed upgrade and separate screen ticket. The app draft adds no token to the plugin. |
| Workflow runs, schedules, routines, cron delivery, code review and Spaces | `services.cron`, `services.tools.call`, `services.llm`, setup tasks | **Missing.** SDK cron owns only plugin-created jobs. Existing user jobs, no-agent scripts, scheduler ownership, worker execution, approvals and structured results cannot be replaced with model prompts. Verify cancellation, idempotence and durable resume. |
| Account limits, CLI usage and provider selection | `services.models.account_usage`, `providers`, `route` and `SessionReader.usage` | **Partial.** The public service can read account windows without refreshing sign-in. Two synthetic window conversions matched the app. Local CLI comparisons, extra balances, reset credits and per-account attribution remain unresolved. Keep selected accounts and refresh authority with the host. |
| Sign-in, Composio, vault, live voice, speech catalog and media | `backends`, `oauth`, `mcp`, `llm`, `media.settings/transcribe/synthesize/stream_pcm` and `Plugin.speech` | **Partial.** Plugin OAuth applies to declared origins. Configured speech playback cannot replace a bidirectional voice conversation, expose a provider's voice catalog or authorize another provider. No supported general login, delegated live session or command credential capture was found. Fixture tests only. |
| Skill import, marketplace, plugin links, host restart, updater and diagnostics | `services.skills`, `inventory`, `cli_prefix`, `host_settings` and `policy` | **Missing.** Discovery provides no authorized skill installation, trusted scanner transaction, plugin replacement or restart. Keep explicit policy refusal, old installations, diagnostics privacy and opt-out. No remote host management in this draft. |
| OpenClaw companion and mixed connections | Host-independent card and store library | **Exercised separately.** The optional worker must import without Hermes. Keep the actual OpenClaw transport, tool allowlist, operator authorization, profile roots and independent connection identity. Existing differences and coverage are in the companion report. |

### Why current alternatives change behavior

The default standalone [socket relay](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/web_server_session_relay.py#L42-L100)
accepts a chat in a different process from the native HTTP routes.
[Phone leases](../loopdy_plugin/native_device_tools.py#L1221-L1242) are shared inside one
process. [Profile lookup](../loopdy_plugin/native_device_tools.py#L1254-L1304) refuses
missing or ambiguous registrations. A difference of 14 advertised capabilities matches
the device group, but the initial cold start did not prove the reason for the difference.
Legacy [client requests](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/gateway/session_plugin_rpc.py#L69-L103)
try attached viewers in order. They cannot bind the existing phone's lease or generation.
The [app](https://github.com/promptclickrun/bighelp/blob/cc81ec3442e17cecb11d38eb969f8600903654b7/Bighelp/Permissions/NativeDeviceToolSession.swift#L307-L331)
uses authenticated HTTP. Broadcasting a request to every viewer would disclose it.
[Per-turn secret capture](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/gateway/session_secret_prompt.py#L27-L52)
stays in the gateway. The plugin's old global capture check cannot see that turn binding.

[Account usage](https://github.com/NousResearch/hermes-agent/blob/v1.1.0/hermes_sdk/models.py#L134-L160)
has public typed windows, epoch reset times, plan and model shares. The
[host adapter](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/plugin_sdk/facts.py#L342-L348)
uses a read-only lookup. The existing [usage reader](../loopdy_plugin/provider_usage.py#L600-L655)
compares CLI and host account IDs locally and uses provider-specific credit fields.
It cannot consume the public result unchanged. Treat an unknown account relation as
unresolved. Never infer equality from a provider name or request raw credentials.

## App installer and rollback

**Do not offer a global stable requiring a higher host floor.** A single
incompatible offer broke the working installation on both 0.21 hosts. Even
after a cold restart the dashboard served the rejected-by-Doctor version.
The fixture uses compatible Python code with a deliberately impossible
minimum. A truly incompatible SDK import could leave the host without a
working plugin. A client-side readback cannot prevent the write.

Each case used disposable, tagged Hermes source at the [revisions above](#version-policy).
The [app probe](../scripts/check_app_release.py) compiles the Swift resolver,
list decoder, version comparison and parameter builder from Mac 2.6.106 build
250 (`dd88b821`). It injects a controlled GitHub latest response and Git
advertisement. GitHub returns one release, with no search through older
versions. The driver uses the normal authenticated socket and
`plugins.manage` in a temporary home. The [CLI probe](HERMES_SDK_UPGRADE.md#exercising-the-released-command-and-its-worker)
instead starts the installed 3.59.0 update worker and reads update-status.
Both keep the scanner, dependency manager and Doctor under host control.

The baseline is `d6feff83` (3.59.0). On the packaged `9e8da31b` candidate
only the disposable mirror changes the three embedded versions to 3.59.1
for a forward update. The incompatible 3.59.2 adds `requires_hermes: ">=99.0.0"`.
The scripts print the temporary commit IDs. No tags or releases are created.

| Path | Observed behavior | Gate |
| --- | --- | --- |
| Resolver on builds 191, 214 and 250 | Rejected drafts, flagged prereleases, an unflagged RC suffix, a missing ref and malformed Git packets. Resolved lightweight and annotated tags. Equal and newer rows did not qualify for an update. | Passed in compiled source. No signed app run. |
| First run on 0.21.1 | The exact unforced request for incompatible 3.59.2 installed and enabled the advertised commit on an empty host. | **Failed.** |
| Compatible first run on 0.21.1 | Build 250's request installed the final 3.59.1 fixture in 6.61 s. After restart the dashboard offered 77 features, 64 without the header. Settings then replaced it with 3.59.2 in 12.35 s, dropping to 63 after restart. Restoring 3.59.1 recovered the original features and data. | **Failed admission.** No client timeout. |
| First run on 1.1.0 | On an empty host, a direct unforced request for the incompatible final-package fixture returned code 5026 in 0.88 seconds. No plugin appeared and the entire config stayed unchanged. | Passed refusal and readback. |
| Compatible first run on 1.1.0 | Repeated with `--app-revision 17d174c8 --fresh --restart`. The unforced final candidate installed in 38.30 seconds. The dashboard reported 65 features before restart and 82 after, with 64 for the older client in each case. The incompatible replacement was refused in 0.57 seconds. | Passed through restart and recovery. No changed snapshots or missed deadlines. Apple UI open. |
| Settings on 0.21.1 and 0.21.2 | Both installed 3.59.1, then incorrectly accepted 3.59.2. The old dashboard still served 3.59.1 until restart, then reported 3.59.2. Restored 3.59.0 and both profile snapshots. | **Failed.** 0.21.2 reproduced with the exact repository identifier. Full feature counts after each restart were 79, 80, 63 and 79. |
| Settings on 1.1.0 and 1.1.2 | The original requests installed 3.59.1. The running dashboard initially reported 3.59.0. After restart the candidate reported 82 features with the header and 64 without. Both hosts refused 3.59.2 with code 5026 for the host floor. They served 3.59.1 through another restart. Restoring only the package brought back 3.59.0 with both profiles unchanged. | Passed for installation and cold rollback. Timing and Apple recovery are separate gates. |
| Settings on main | Installed 3.59.1. Refused 3.59.2 with code 5026 for the host floor. The pin and enabled state survived. The restarted dashboard served 3.59.1 and rollback served 3.59.0. | Partial. See config and transport controls below. |
| File activation and rollback on main | [Six new runtime IDs](HERMES_SDK_GATEWAY.md#service-activation-and-rollback), six signed chat turns, 53 tools, old and full feature lists, distinct profile identities, app-state revisions 1, 2 and 3. | Passed by cold start with exact packages. The real app restart action remains open. |
| Actual CLI on all five | The released worker refused a prerelease and incompatible stable before replacement. It installed 3.59.1, backed up 3.59.0 and reported restart required. 0.21.2 and 1.1.2 used the final package. The other three used `9e8da31b`. | All 15 outcomes matched through installation. No automatic activation claim. |
| Apple UI and signed distributions | The [Mac handoff](HERMES_SDK_APP_RELEASE.md#mac-handoff) includes the simulator, controlled responses, both buttons, independent service health, reconnect, data, expected refusals and recovery. | **Unverified.** Linux has no Apple SDK or simulator. The existing UI probe stops at Later. |

In early 0.21.1, 0.21.2 and main replacement runs the driver verified the
Swift parameters then substituted a local repository URI on the wire. The
current probe keeps the exact identifier and uses a process-local file mirror
only for Git transfers. It verifies the installed remote, commit, version,
enabled state and two profile snapshots. The cold restart comes from the
test driver. The 0.21.x dashboard returned 404 after first installation
until restarted. No test reconfigured a running service or used a live account.

The first main replacement run flagged a config change. Before any Settings
update, restarting **3.59.0** changed only `gateway.multiplex_profiles` from
unset to true. [Hermes writes that default](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/gateway_multiplex_mode.py#L196-L224).
The newer fixture starts modern hosts with their default already recorded.
Config bytes still participate in every snapshot. See [exact commands](HERMES_SDK_APP_RELEASE.md#authenticated-host-checks).

The timed main run repeated the original repository requests with the
`bc15518e` package, Swift from build 250 and temporary 3.59.1 commit
`a3927f5a55087836bdedd549f103edd6722c7d28`. With several test suites
competing for four CPUs, installing released 3.59.0 took 92.87 seconds and
replacing it took 61.68 seconds. Heartbeats still succeeded. **Both missed
the app's 45-second request deadline.** The probe stayed connected to
observe the late writes and did not send a second install. A real client
[closes the socket on expiry](https://github.com/promptclickrun/bighelp/blob/dd88b821f43262b464d44f586ab4d422d46a0f5a/Bighelp/DirectHermes/DirectHermesNetworking.swift#L1028-L1036).
The dashboard activated 82 features and served 64 without negotiation.
The incompatible update returned 5026 in 1.61 seconds with both profiles
unchanged. Another cold restart served 3.59.1. Restoring the backed-up
package then served 3.59.0 with identical data and configuration.
A late readback does not qualify actual app recovery. Require
an operation receipt or reconnect and verify the requested installation
without automatically resubmitting the mutation.

With fewer competing suites, installing the baseline still took 53.72 seconds.
The same 3.59.1 contents (temporary commit `5beda10b59e0db422de5fd3d5d90bea3261110a0`)
installed in 26.30 seconds and the incompatible request was refused in
1.06 seconds. The first timeout still fails the run. These are local test
timings with a prepared dependency cache. They do not predict user hardware,
network, proxy or Apple application behavior.

## Minimal host changes for review

These are proposals only. The names below do not exist as implemented contracts. Request
an upstream review separately before filing anything. Prefer a host-owned implementation
of each operation. Avoid generic access to core RPC, arbitrary profile overrides, raw
credentials, unchecked paths or unmanaged subprocesses. A refusal must leave the relevant
profile, pending decisions and installed plugin intact.

1. **Authenticated dashboard delegation.** Extend
   [DashboardServices](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_cli/plugin_events.py#L73-L106)
   with `request_identity() -> Principal | None` and `for_profile(name, operation) -> Services`.
   Hermes derives a stable opaque subject, auth class and effective profile from the admitted
   request. Check the named operation, user grant, plugin enablement and profile ownership on
   every call, including background use after revocation. Reject a bare admission bit or a
   client-supplied identity. Test two listeners, two users, matching chat IDs, stale ETags,
   disabled siblings and revoked grants. The same identity must survive isolation.
2. **Phone and event handoff.** Add `ctx.session.request_device(kind, payload, timeout)`
   and a dashboard-side `devices.connect(kinds)` lease with `receive` and `respond`.
   Hermes binds the principal, profile, session, turn, call and generation after normal
   tool authorization. Use one completion, bounded frames, deadline, cancellation and
   disconnect revocation. Reject cross-profile responses, replay, stale generations and
   ambiguous phones. Give observers a bounded ordered `session.events(since)` stream
   with gap signalling. Verify gateway, serve and hosted delivery without a second
   credential store. Extend one-use plugin socket tickets to all admitted listeners.
3. **Human decisions.** Add `ToolCall.request_approval(action, reason, rule_key) -> bool`
   with the legacy scope and deadline semantics. Add `ToolCall.capture_secret(name, purpose)`
   returning only a bounded outcome such as saved, denied, unavailable or cancelled.
   Hermes handles the prompt, provider-name restrictions, allowlisting and persistence.
   Test no interactive client, blocked provider key, late response and reconnect. No value
   enters prompts, logs, tool responses or plugin storage. A descriptive approval
   [presenter](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_sdk/surface.py#L28-L56)
   is a separate capability from requesting approval.
4. **Owned conversations.** Extend [session access](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_sdk/services.py#L751-L890)
   with `open_bot_chat(idempotency_key)`, `inspect(session)`, `react(user_row, emoji)`,
   `append_voice(items, idempotency_key)` and `interrupt(expected_turn)`. Bind all writes
   to the current owner and compression lineage. Report busy rather than interleaving
   transcript rows. Supply an opaque authorized workspace handle and bounded activity,
   room and delivery snapshots. Add a host-defined `keep_resumable` source policy for
   automatic disconnect reasons and pending child work. Preserve explicit archive,
   close, delete and retention. Test a disconnected phone, concurrent work, a compressed
   hidden chat and retried writes without patching host methods.
5. **Scheduling and workflow ownership.** Extend
   [CronService](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_sdk/services.py#L920-L1031)
   with `adopt(job_id, expected_revision)` only for proven former plugin ownership,
   `run_action(registered_action, inputs, schedule)` and a scoped execution receipt.
   User-owned jobs stay under a separate authenticated management permission. Run
   declared actions through the host's sandbox, review and approval path. Preserve
   existing job IDs, schedules, delivery targets, inspectable outcomes and cancellation
   across reloads. Test changed scripts, unowned jobs and crash recovery.
6. **Provider operations.** Extend `AccountUsage` with optional typed credit balance,
   remaining resets and a host-computed `cli_account_match` of same, different or unknown.
   Compare only locally authorized accounts. Never return their identifiers. Add
   `providers.catalog(kind)` for speech backends,
   `begin_sign_in(provider) -> operation_id` and `open_live_voice(provider, options)`
   for explicitly authorized app requests. Hermes chooses the configured backend and
   owns endpoint validation, account selection, refresh and any ephemeral media grant.
   Return sanitized catalog, status and usage DTOs. A plugin's own
   [OAuth service](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/hermes_sdk/services.py#L692-L750)
   cannot act as the profile's provider. Exercise expiry, refusal and simultaneous
   accounts without exposing tokens or changing selected credentials.
7. **Media and browser ownership.** Add `media.accept_upload(handle, limits)` and
   `session.browser_preview(authorized_ref)` with per-request policy checks,
   size and origin limits, immutable content references and revocation. Retain file
   grants and reject links, path replacements and attempts to reach another session.
   Expose an original-response view or a first-rewrite mode on
   [model.output](https://github.com/NousResearch/hermes-agent/blob/2785c352a15684e0a0c4c16790c4dd5d2ce31bcf/apps/docs/content/en/developer-guide/plugins/sdk-guide.md#L61-L68)
   if tested SDK composition cannot preserve shopping and preview behavior.
8. **Installation and declaration compatibility.** Support declarative
   `toolset_aliases={"loopdy":"bighelp"}` scoped to the plugin's tools and existing
   selections. Keep old CLI scripts and hidden aliases, bounded standard input for
   scheduled actions and the legacy platform's update refusal. Add a host-scanned
   `skills.install(upload, expected_digest)` with transaction rollback, explicit
   approval on an ask verdict and no partial files. Use the
   [self-update proposal](HERMES_SDK_UPGRADE.md#proposed-host-contract-and-rollout) for
   compatible selection, restart consent and rollback. Test old clients that install
   the latest custom Git release directly.

## Reproduce

Use a disposable Linux or Mac checkout of Hermes per revision and a separate home for
each command group. Verify the reported base version before trusting an admission check.
Keep the official release tags available in the disposable Hermes clone. Use the host's
dependency lock, matching Python and the plugin's `tests/requirements.txt`. Use Python
3.14 for the three modern clones and 3.12 for the older compatibility jobs. Never do
this in the profile or checkout serving an actual user. No provider or relay credentials
are required.

~~~bash
# Run in a clean checkout of this branch. H is the absolute Hermes source path.
work=$(mktemp -d)
export HOME="$work/home" HERMES_HOME="$work/profile" TMPDIR="$work"
mkdir -p "$HOME" "$HERMES_HOME"
export BIGHELP_TELEMETRY=0 HERMES_DISABLE_LAZY_INSTALLS=1
export PYTHONPATH="$H:$PWD:$PWD/tests" PATH="$H/.venv/bin:$PATH"
export USER=fixture_user LOGNAME=fixture_user
python scripts/publish_release.py --export "$work/candidate" --source HEAD
mkdir "$work/release"
git archive d6feff83969a669fd39f3bce7ec38fdc1163f828 | tar -x -C "$work/release"

# Use the current main host for this specific comparison.
python scripts/sdk_inventory.py --source "$work/release" --output "$work/before.json"
python scripts/sdk_inventory.py --source "$work/candidate" --output "$work/after.json" \
    --compare "$work/before.json" --restored-feature native-project-git-read-v1 \
    --restored-feature native-voice-catalog-v1 --markdown "$work/inventory.md"
diff -u docs/HERMES_SDK_INVENTORY.md "$work/inventory.md"

# Run on each modern host. The last two production commands currently fail.
python scripts/check_sdk_cards.py --release "$work/release"
python scripts/check_sdk_approval.py
python scripts/check_sdk_usage.py
python -m hermes_cli.main plugins doctor "$work/candidate" --ci
python -m hermes_cli.main plugins manifest "$work/candidate" --check
python -m hermes_cli.main plugins validate "$work/candidate" --require-sdk
~~~

`check_sdk_cards.py` stages only shared dependencies and a single SDK export in a new
directory. It compares the regenerated manifest byte for byte, runs the official
`--check` and `--require-sdk` checks, and invokes real registry dispatch in separate
processes with each isolation mode. It checks the module location so an accidental
in-process fallback cannot pass the host case. The host's loader and registry are used
in the external test driver only. `check_sdk_approval.py` calls the registered presenter
with public SDK requests and a synthetic delivery callback. That check does not activate
an approval transport in a real SDK plugin. The usage comparison uses SDK data types
and synthetic numbers only. Its success includes demonstrating missing fields.

~~~bash
# In fresh homes with the environment above
python -m unittest discover -s tests -v        # each modern Hermes clone
python scripts/runtime_plan.py                 # each 0.21 compatibility clone
python -m unittest test_approval test_store test_dashboard_api -v
python -m unittest test_chat_activity test_browser_previews test_session_state test_approval -v
python -m unittest test_managed_approval_notifications test_managed_sealed_alerts \
    test_managed_notifications test_managed_question_notifications test_alert_kinds \
    test_live_alerts test_card_notification_previews test_quiet_hours test_approval test_session_state -v
~~~

The compatibility plan runs ten production suites. Installation and publisher tests
use local fixture repositories. Allow enough space for the host's managed dependencies.
See the upgrade report for an offline cache. Do not relax the production scanner,
increase installer timeouts or use a live checkout to make a test pass.

## Validation record

These checks use synthetic profiles and loopback services. All three packages have
139 files. Their version remains 3.59.0. Match the tree before comparing results.

| Source | Package tree | Scope of production change |
| --- | --- | --- |
| `799cda7b` | `e3554f1b5124c0ffa24131b53edfb1702f09723a` | First compatibility and approval fixes |
| `9e8da31b` | `71edd1ed1ef26691781b6fc15fb61e2961340bed` | Screen bridge and observation response. The new header keeps the screen proof out of logged URLs. |
| `bc15518e` | `77fbb69f791fa0a1e6a901170bb237a3356aaf6f` | Only `managed_notifications.py`. Validate queued alert coordinates against local event detail. A missing or damaged entry must never revoke the phone's grant, disclose a raw session ID or stop other pending alerts. |

| Check | Result | Scope |
| --- | --- | --- |
| SDK subset on 1.1.0, 1.1.2 and main | Passed | Identical regenerated manifests. Official check, validation, 14 normalized schemas, 23 vectors, forged keys and form ownership. Real discovery and registry dispatch in both isolation modes. The SDK subset is unchanged across these exports. |
| SDK approval presenter on all three | Passed in a fixture | Checked permitted response, refusal of extra scope, replay, binding, offline, no choices and timeout with actual SDK request types. No actual SDK phone transport. |
| Stored forms from 3.59.0 on all three | Passed | The release wrote a submitted form. Real SDK registry dispatch refused another session, returned it once to the owner, then refused replay. The release reopened the store and verified erasure. Both modes passed. FakeServices separately blocked creating or reading forms on denied reads, denied writes and absent sessions. |
| Production on 1.1.0, 1.1.2 and main | Blocked | All three packages register 53 tools and 39 hooks in Doctor. The first 1.1.0 run needed a retry after a ten-second timeout under load. On the final export Doctor exited 0, manifest generation refused the entry point and exited 1, and validation exited 1. The validator reported 392 lines of SDK findings per host, seven undeclared hook names and two undeclared middleware names. Several capabilities are in-process only. |
| Legacy CI on 0.21.1 and 0.21.2 | Partial | All three packages ran all ten suites with 250 cases each. 233 passed and 17 skipped on 0.21.1. 249 passed and one skipped on 0.21.2. Both lack the tested main-model selector. The earlier host lacks 16 room activity cases. |
| Approval and store isolation on all five | Passed | Eight cases on each host, including two simultaneous digests for one ID, no delivery for the loser, denied store open and a missing transitive dependency. No fallback after an open failure. |
| Queued notifications and approvals on all five | Passed | 246 cases per host on the final production module, no skips. Missing, malformed and mismatched alert data failed locally without cancelling another valid send. An overlapping 188-case group including scheduled links, pictures and channel preferences passed on 0.21.2 and main. |
| Real installer, native clients and companion | Partial | See the linked reports. Preserve the distinctions between preinstalled fixtures, real installer runs, synthetic clients and Apple builds. |

The first main regression run during development discovered 2,570 cases with four
failures, ten errors and 19 skips. These exposed stale command formatters, middleware
fixtures, a telemetry code, channel subscriptions, a missing-CLI assumption, Linux
process cleanup and the installer timing out. A repeat was stopped when placing all
temporary test homes under `~/.hermes` changed profile resolution. Use a separate
temporary root and keep the dependency cache scoped to the installer. A targeted
rerun is insufficient for acceptance.

At `9e8da31b` the full runs found one error apiece. On main a browser fixture
still had a thread using SQLite during temporary directory removal. On both
1.1 tags the shell background launch left the test child ignoring Ctrl+C.
Closing the test watcher and running each suite as a foreground command fixed
the reproduction. No timeout or assertion was relaxed. Each host also passed
the separate 42-case foreground run covering chat, browser, storage and approvals.

The clean foreground repeats at `2ea1f7301099bd127d198840dd3475e394c259d8`
use exactly the `9e8da31b` production files with updated tests. All three
finished with 2,562 passes, 15 skips and no failures or errors per host.
Elapsed times were 1,052.893 s on 1.1.0, 1,043.760 s on 1.1.2 and 903.773 s
on main. The skipped cases cover eleven provider-plugin cases, prompt
sections, macOS paths, the launchd lifecycle and a real per-user runtime
directory. The runs also emitted unclosed SQLite resource warnings. These
are incomplete gates. Use a disposable checkout, an offline wheel cache in
the install fixture and the normal foreground unittest command above.

The full regression suite was repeated on the final production revision
`bc15518e`. The two new cases exercise malformed or inconsistent
notification queues. The same 15 cases remained skipped in each run.

| Hermes | Discovered | Passed | Skipped | Failures or errors | Elapsed seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1.1.0 | 2,579 | 2,564 | 15 | 0 | 460.496 |
| 1.1.2 | 2,579 | 2,564 | 15 | 0 | 439.061 |
| main at `2785c352` | 2,579 | 2,564 | 15 | 0 | 819.496 |

These are legacy results. The SDK entry point, signed Apple build and
independent acceptance remain open.
