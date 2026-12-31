# Bighelp registration inventory

Generated with `scripts/sdk_inventory.py` on the Hermes main revision in the [migration report](HERMES_SDK_MIGRATION.md). The report maps the boundaries and lists validation gaps. SDK names below identify candidate APIs from Hermes 1.1.0 onward. A matching name alone does not establish equivalent behavior.

## Tools

The JSON contains every schema and its full SHA-256. The table shows the first 16 hex digits of each digest over sorted compact JSON. The historical toolset alias is `loopdy`.

| Tool | Toolset | Async | Schema SHA-256 prefix |
| --- | --- | --- | --- |
| `bighelp_await_form_response` | `bighelp` | False | `ecba5c5d20fb11a6` |
| `bighelp_board` | `bighelp` | False | `29f98c822bf7ec3b` |
| `bighelp_catalog_login` | `bighelp_templates` | False | `dd8636e32aa07e63` |
| `bighelp_draft_contact` | `bighelp` | False | `c6c33c92d6acba0d` |
| `bighelp_draft_event` | `bighelp` | False | `14c7ea3c54e18447` |
| `bighelp_draft_space` | `bighelp` | False | `4511da3f84e24b7d` |
| `bighelp_get_card_template` | `bighelp` | False | `5cb920738c632bac` |
| `bighelp_offer_photo_action` | `bighelp` | False | `ce99e4e362580c4c` |
| `bighelp_people` | `bighelp` | False | `7028e5427a66ac62` |
| `bighelp_react_to_message` | `bighelp` | False | `66f08bb397ffb6f4` |
| `bighelp_render_automation` | `bighelp` | False | `63a4e701f10736aa` |
| `bighelp_render_card` | `bighelp` | False | `a7f76779592ab35f` |
| `bighelp_render_card_template` | `bighelp` | False | `cd5f36c0b54d4b81` |
| `bighelp_render_chart` | `bighelp` | False | `569e49454abc6728` |
| `bighelp_render_checklist` | `bighelp` | False | `5f0f36722bf91159` |
| `bighelp_render_dashboard` | `bighelp` | False | `0bc3c9ccf535efcd` |
| `bighelp_render_form` | `bighelp` | False | `202835890ec97756` |
| `bighelp_render_list` | `bighelp` | False | `97d3ef7740ca805e` |
| `bighelp_render_metrics` | `bighelp` | False | `6d7e0c94f0a5fb6d` |
| `bighelp_render_selection` | `bighelp` | False | `d4ab16151d007c97` |
| `bighelp_render_sports_game` | `bighelp` | False | `bb1d539f9b3f5836` |
| `bighelp_render_stock_quote` | `bighelp` | False | `1c8e7e2870007cba` |
| `bighelp_render_summary` | `bighelp` | False | `5b22ec7703e660c1` |
| `bighelp_render_timeline` | `bighelp` | False | `28de0c1c1309a1e6` |
| `bighelp_render_weather_forecast` | `bighelp` | False | `93f57ca7e89e5ced` |
| `bighelp_request_secure_input` | `bighelp` | False | `abd818c8b4e27eef` |
| `bighelp_save_ui_template` | `bighelp` | False | `4dc89839c8881c5d` |
| `bighelp_search_card_templates` | `bighelp` | False | `55e87a7006726a32` |
| `bighelp_send_notification` | `bighelp` | False | `06598279fbce6046` |
| `bighelp_show_app` | `bighelp` | False | `4d3b3f4c624ce5c4` |
| `bighelp_show_browser_result` | `bighelp` | False | `a282ed295fe8272c` |
| `bighelp_space_settings` | `bighelp` | False | `d00c0dd3162cf089` |
| `bighelp_submit_catalog_template` | `bighelp_templates` | False | `b94e926c773f0ce0` |
| `bighelp_templates_create_agent` | `bighelp_templates` | False | `9758580b55aa3d66` |
| `bighelp_templates_fill` | `bighelp_templates` | False | `3543e2c13658ca68` |
| `bighelp_templates_get` | `bighelp_templates` | False | `6a15bcecbd98f47b` |
| `bighelp_templates_search` | `bighelp_templates` | False | `346f2e1056d2a639` |
| `bighelp_update_app_data` | `bighelp` | False | `01bebfcc32927690` |
| `bighelp_update_space` | `bighelp` | False | `dc12366dfbfe88bd` |
| `bighelp_workflows` | `bighelp_workflows` | False | `612cea171565d283` |
| `iphone_alarms` | `bighelp` | True | `c08f1a29fd5f9fc4` |
| `iphone_appearance` | `bighelp` | True | `cee846c001930a1a` |
| `iphone_calendar` | `bighelp` | True | `856a1fb37dbce7b0` |
| `iphone_contacts` | `bighelp` | True | `5384fde357f441a0` |
| `iphone_focus` | `bighelp` | True | `241726c859d9a8c5` |
| `iphone_geofences` | `bighelp` | True | `987cf693fe658c2f` |
| `iphone_health` | `bighelp` | True | `e1cb6dfbb593bf97` |
| `iphone_location` | `bighelp` | True | `ae11d80139765596` |
| `iphone_music` | `bighelp` | True | `99a55ddeb2eab3c0` |
| `iphone_navigation` | `bighelp` | True | `fbe087b64be0b6a8` |
| `iphone_photos` | `bighelp` | True | `8c62a60546a88328` |
| `iphone_reminders` | `bighelp` | True | `068dc2e178ebb27f` |
| `iphone_shortcuts` | `bighelp` | True | `0dfa3bbc061b2909` |

## Observers and wrappers

Repeated names are separate registrations. The old `pre_tool_call` branch becomes `tool.observe_call` where a host lacks the request wrapper.

| Legacy name | Public SDK candidate | Registration sites |
| --- | --- | --- |
| `kanban_task_blocked` | `kanban.task.blocked` | `registration.py` |
| `kanban_task_claimed` | `kanban.task.claimed` | `registration.py` |
| `kanban_task_completed` | `kanban.task.completed` | `registration.py` |
| `on_room_member_activity` | `gateway.room.member_activity` | `room_activity.py` |
| `on_session_end` | `turn.end` | `agent_board.py`, `browser_previews.py`, `host_telemetry.py`, `registration.py`, `registration.py` |
| `on_stream_delta` | `stream.delta` | `room_activity.py` |
| `on_stream_start` | `stream.started` | `host_telemetry.py` |
| `post_api_request` | `model.request.finished` | `registration.py` |
| `post_approval_response` | `approval.resolved` | `agent_board.py`, `registration.py` |
| `post_llm_call` | `turn.reply_ready` | `agent_board.py`, `browser_previews.py`, `catalog_submissions.py`, `host_telemetry.py`, `registration.py`, `registration.py` |
| `post_tool_call` | `tool.finished` | `agent_board.py`, `browser_previews.py`, `host_telemetry.py`, `registration.py`, `registration.py` |
| `pre_api_request` | `model.request.started` | `host_telemetry.py` |
| `pre_approval_request` | `approval.requested` | `registration.py` |
| `pre_llm_call` | `turn.before_start` | `agent_board.py`, `people.py`, `image_drafts.py`, `team.py`, `host_telemetry.py`, `registration.py`, `registration.py` |
| `subagent_start` | `subagent.started` | `registration.py`, `registration.py` |
| `subagent_stop` | `subagent.stopped` | `registration.py`, `registration.py` |
| `transform_llm_output` | `model.output` | `browser_previews.py` |
| `tool_execution` | `middleware.tool_execution` | `native_device_tools.py` |
| `tool_request` | `middleware.tool_request` | `browser_previews.py`, `registration.py`, `registration.py` |

## Entry points

- `Plugin.system_prompt_section` has `bighelp` on the legacy side.
- `Plugin.approval_transport` has `loopdy` on the legacy side.
- `Plugin.platform` has `loopdy` on the legacy side.
- `Plugin.rpc` has no declarations on the legacy side.
- `Plugin.skill` would declare `bighelp` from `skills/bighelp/SKILL.md`.
- `Plugin.skill` would declare `bighelp-feed-and-ideas` from `skills/bighelp-feed-and-ideas/SKILL.md`.
- `Plugin.skill` would declare `custom-theme-authoring` from `skills/custom-theme-authoring/SKILL.md`.
- `Plugin.skill` would declare `generative-ui` from `skills/generative-ui/SKILL.md`.

### `hermes bighelp`

Each leaf needs a `Plugin.cli_command` handler.

- `bighelp catalog login`
- `bighelp catalog logout`
- `bighelp catalog status`
- `bighelp configure-apns`
- `bighelp files diff`
- `bighelp files grant`
- `bighelp files list`
- `bighelp files read`
- `bighelp files revoke`
- `bighelp files roots`
- `bighelp files status`
- `bighelp provider`
- `bighelp remove-apns`
- `bighelp space update`
- `bighelp status`
- `bighelp telemetry`
- `bighelp test`
- `bighelp update`
- `bighelp update-status`

### `hermes loopdy`

Each leaf needs a `Plugin.cli_command` handler.

- `loopdy catalog login`
- `loopdy catalog logout`
- `loopdy catalog status`
- `loopdy configure-apns`
- `loopdy files diff`
- `loopdy files grant`
- `loopdy files list`
- `loopdy files read`
- `loopdy files revoke`
- `loopdy files roots`
- `loopdy files status`
- `loopdy provider`
- `loopdy remove-apns`
- `loopdy space update`
- `loopdy status`
- `loopdy telemetry`
- `loopdy test`
- `loopdy update`
- `loopdy update-status`

## Core RPC clients

These calls consume host methods. `Plugin.rpc` declares a plugin method.

- `config.get` in `loopdy_plugin/workspace_root.py`. Session working directory is partial. Need authorized agent project defaults.
- `groups.state` in `loopdy_plugin/room_activity_api.py`. Room events lack complete membership and state.
- `profiles.get_asset` in `loopdy_plugin/managed_notifications.py`. Need a media handle scoped to the authorized profile.
- `projects.get` in `loopdy_plugin/native_project_git.py`. Need an immutable workspace handle for the chat's project.
- `session.create` in `loopdy_plugin/bot_chat.py`. Session posting cannot reserve a hidden chat or return its creation receipt.
- `session.events.since` in `loopdy_plugin/chat_live.py`. Stream hooks lack a durable ordered cursor and gap recovery.
- `session.interrupt` in `loopdy_plugin/chat_live.py`. Need a generation-bound stop on the actual owner.
- `session.resume` in `loopdy_plugin/chat_live.py`. History reads cannot restore an active conversation and its leases.

## Dashboard

The disposable registration process reported 82 features. Older clients receive up to 64. The full set depends on the host, listener, profile, available services and registration lifecycle. The deterministic all-services fixture also covers capabilities absent here.

~~~text
native-context-v1
serving-profile-v1
native-card-templates-v1
native-voice-v1
native-device-tools-v1
native-device-location-v1
native-device-appearance-v1
native-device-contacts-v1
native-device-photos-v1
native-device-geofences-v1
native-device-alarms-v1
native-device-music-v1
native-device-focus-v1
native-device-shortcuts-v1
native-device-navigation-v1
native-device-tools-agents-v1
native-device-tools-wait-v1
native-device-permission-request-v1
native-room-activity-v1
native-room-typing-v1
native-room-peer-typing-v1
native-project-git-read-v1
native-agent-templates-v1
native-workspace-files-v1
native-workspace-recent-v1
native-workspace-hermes-home-v1
native-workspace-files-agents-v1
native-agent-board-v1
native-agent-board-feedback-v1
native-agent-board-goal-categories-v1
native-agent-board-answers-v1
native-agent-attachments-v1
native-agent-media-v1
native-agent-board-files-v1
native-host-restart-v1
native-people-v1
native-card-objects-v1
native-provider-usage-v1
native-usage-activity-v1
native-provider-sign-in-v1
native-workflows-v1
native-workflows-edit-v1
native-workflows-parallel-v1
native-workflows-delivery-v1
native-workflows-outcomes-v1
native-workflows-trigger-v1
native-workflows-code-v1
native-live-alerts-v1
native-notification-quiet-hours-v1
native-composio-v1
native-agent-talk-v1
native-chat-activity-v1
native-agents-activity-v1
native-team-v1
native-my-templates-v1
native-agent-plugin-links-v1
native-image-drafts-v1
native-host-telemetry-v1
native-bot-chat-v1
native-voice-catalog-v1
native-skills-import-v1
native-vault-link-v1
native-voice-gemini-v1
native-voice-context-v1
native-uploads-v1
native-marketplace-v1
native-core-files-v1
native-core-files-chat-v1
native-app-state-v1
native-html-apps-v1
native-html-products-v1
native-browser-previews-v1
native-agents-background-v1
native-agents-today-v1
native-agents-today-detail-v1
native-computer-screen-v1
native-uploads-small-pieces-v1
native-agent-deliveries-v1
native-chat-live-v1
native-spaces-v1
native-voice-history-v1
native-goal-categories-v1
~~~

### Routes

Paths are relative to `/api/plugins/loopdy`. Preserve these paths and verbs through the dashboard router, including its WebSocket.

~~~text
DELETE /devices/{device_id}
DELETE /events/{event_id}
DELETE /notifications/enrollments/{grant_id}
DELETE /notifications/enrollments/{grant_id}/live-activities/{activity_id}
GET /approvals/{approval_id}
GET /attachments/{attachment_id}
GET /capabilities
GET /devices
GET /events
GET /events/{event_id}
GET /generative-ui/v2/forms/{request_id}/status
GET /native/context
GET /native/telemetry
GET /notifications/capabilities
GET /notifications/enrollments/{grant_id}
GET /notifications/enrollments/{grant_id}/channels
GET /notifications/enrollments/{grant_id}/events/{event_id}
GET /notifications/enrollments/{grant_id}/preferences
GET /notifications/provider
GET /provider
GET /workspace-files/capabilities
GET /workspace-git/capabilities
PATCH /events/{event_id}
POST /approvals/{approval_id}/respond
POST /attachments/resolve
POST /devices
POST /events/dismiss
POST /generative-ui/v2/forms/{request_id}/submit
POST /live-activities
POST /native/agent-templates/derive
POST /native/agent-templates/list
POST /native/agent-templates/read
POST /native/agent-templates/save
POST /native/agents/activity
POST /native/agents/deliveries
POST /native/agents/plugins/share
POST /native/agents/talk
POST /native/agents/today
POST /native/agents/today/detail
POST /native/alerts/ack
POST /native/alerts/listen
POST /native/alerts/stop
POST /native/app-state/{operation}
POST /native/attachments/{operation}
POST /native/board/accept
POST /native/board/activity
POST /native/board/approvals
POST /native/board/categories
POST /native/board/identity
POST /native/board/list
POST /native/board/media
POST /native/board/promote
POST /native/board/read
POST /native/board/update
POST /native/bot-chat/create
POST /native/browser-previews/{operation}
POST /native/cards/templates/install
POST /native/cards/templates/list
POST /native/cards/templates/remove
POST /native/chat/activity
POST /native/chat/live
POST /native/chat/stop
POST /native/composio/install
POST /native/composio/status
POST /native/computer-screen/observe
POST /native/computer-screen/status
POST /native/core-files/list
POST /native/core-files/read
POST /native/core-files/write
POST /native/device-tools/{operation}
POST /native/groups/activity/close
POST /native/groups/activity/open
POST /native/groups/activity/poll
POST /native/host/restart
POST /native/html-apps/{operation}
POST /native/image-actions/{operation}
POST /native/image-drafts/{operation}
POST /native/marketplace/plugins
POST /native/my-templates/{operation}
POST /native/notifications/quiet-hours
POST /native/people/speaking
POST /native/projects/git/capabilities
POST /native/projects/git/diff
POST /native/projects/git/status
POST /native/provider-sign-in/{operation}
POST /native/skills/import
POST /native/spaces/{operation}
POST /native/team
POST /native/uploads/{operation}
POST /native/usage/activity
POST /native/usage/list
POST /native/vault/link
POST /native/voice-catalog
POST /native/voice/{operation}
POST /native/workflows/archive
POST /native/workflows/artifacts/read
POST /native/workflows/bind
POST /native/workflows/draft/save
POST /native/workflows/get
POST /native/workflows/list
POST /native/workflows/pin
POST /native/workflows/publish
POST /native/workflows/runs/control
POST /native/workflows/runs/events
POST /native/workflows/runs/get
POST /native/workflows/runs/list
POST /native/workflows/runs/signoff
POST /native/workflows/runs/start
POST /native/workflows/status
POST /native/workflows/templates/delete
POST /native/workflows/templates/list
POST /native/workflows/templates/save
POST /native/workflows/templates/use
POST /native/workflows/trigger/set
POST /native/workflows/unarchive
POST /native/workflows/validate
POST /native/workspace-files/{operation}
POST /notifications/enroll
POST /notifications/enrollments/{grant_id}/work
POST /test
POST /workspace-files/diff
POST /workspace-files/list
POST /workspace-files/read
POST /workspace-files/status
POST /workspace-git/commit
POST /workspace-git/fetch
POST /workspace-git/prepare
POST /workspace-git/pull
POST /workspace-git/push
POST /workspace-git/stage
POST /workspace-git/status
PUT /devices/{device_id}/preferences
PUT /native/telemetry
PUT /notifications/enrollments/{grant_id}/live-activities/{activity_id}
PUT /notifications/enrollments/{grant_id}/live-activities/{activity_id}/card-key
PUT /notifications/enrollments/{grant_id}/preferences
PUT /notifications/enrollments/{grant_id}/recipient-key
PUT /notifications/enrollments/{grant_id}/sessions
PUT /provider
WS /native/computer-screen/ws
~~~

## Hermes dependencies

The 122 runtime Python files include 299 static and literal dynamic references in 75 files. Repeated sites are counted. The JSON includes line numbers and expressions. This excludes tests and scripts, includes the dashboard entry, and cannot detect arbitrary runtime lookup. A module name here describes a legacy dependency, never an SDK import allowance.

| Module | References | Runtime files | SDK 1.1.0 candidate or missing contract |
| --- | ---: | --- | --- |
| `agent.account_usage` | 1 | `provider_usage.py` | Read-only limits through `models.account_usage`. See the account comparison gap. |
| `agent.anthropic_credentials` | 1 | `provider_usage.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `agent.codex_headers` | 1 | `live_voice_auth.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `agent.credential_sources` | 1 | `provider_usage.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `agent.prompt_builder` | 2 | `core_files.py`, `native_skills_import.py` | Use `Plugin.system_prompt_section` and host session facts. Verify prompt limits. |
| `agent.redact` | 2 | `agents_background.py`, `spaces.py` | Use `services.redaction` plus the existing stricter egress allowlists. |
| `agent.secret_scope` | 3 | `gemini_live.py`, `provider_sign_in.py`, `secure_input.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `agent.skill_utils` | 1 | `native_skills_import.py` | `services.skills` offers discovery. Need an approved install transaction. |
| `agent.tts_registry` | 2 | `voice_catalog.py` | `media.settings` and speech actions lack provider voice discovery. |
| `agent.vault_store` | 2 | `vault_link.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `browser.supervisor` | 2 | `browser_previews.py` | No browser supervisor or owned tab preview contract. |
| `cron` | 1 | `spaces.py` | `services.cron` is limited to owned jobs. Need authorization for existing jobs and worker execution. |
| `cron.execution_identity` | 1 | `scheduled_links.py` | `services.cron` is limited to owned jobs. Need authorization for existing jobs and worker execution. |
| `cron.jobs` | 5 | `spaces.py`, `workflow_api.py`, `workflow_trigger.py` | `services.cron` is limited to owned jobs. Need authorization for existing jobs and worker execution. |
| `cron.scheduler_worker_env` | 2 | `plugin_update.py`, `workflow_runner.py` | `services.cron` is limited to owned jobs. Need authorization for existing jobs and worker execution. |
| `gateway.config` | 1 | `adapter.py` | Use `Plugin.platform` and `PlatformTraits`. Verify lifecycle and target handling in process. |
| `gateway.hosted_rooms` | 2 | `room_activity_api.py` | `gateway.room.member_activity` observes events. Need authorized membership and typing state. |
| `gateway.platform_registry` | 1 | `notification_channels.py` | Use `Plugin.platform` and `PlatformTraits`. Verify lifecycle and target handling in process. |
| `gateway.platforms` | 1 | `device_photos.py` | Use `Plugin.platform` and `PlatformTraits`. Verify lifecycle and target handling in process. |
| `gateway.platforms.base` | 7 | `adapter.py`, `agent_board.py`, `attachments.py`, `image_drafts.py`, `native_attachments.py` | Use `Plugin.platform` and `PlatformTraits`. Verify lifecycle and target handling in process. |
| `gateway.response_filters` | 1 | `managed_notifications.py` | `model.output` composes transforms. Check first-rewrite behavior and streaming. |
| `gateway.session_context` | 4 | `reactions.py`, `secure_input.py`, `tool_session.py` | `ToolCall` and session facts cover identity only partly. No source retention policy override. |
| `gateway.session_policy` | 1 | `workflow_runner.py` | `ToolCall` and session facts cover identity only partly. No source retention policy override. |
| `gateway.status` | 1 | `agents_background.py` | No process liveness, safe restart or authoritative background process snapshot. |
| `hermes_cli` | 5 | `agent_profiles.py`, `core_files.py`, `host_telemetry.py`, `native_project_git.py` | `DashboardServices` needs operation-scoped profile delegation and authenticated identity. |
| `hermes_cli._parser` | 1 | `workflow_runner.py` | `Plugin.cli_command` and `CliArgument`. Preserve hidden names, input and output. |
| `hermes_cli.active_sessions` | 3 | `chat_activity.py`, `host_restart.py` | No process liveness, safe restart or authoritative background process snapshot. |
| `hermes_cli.auth` | 3 | `provider_sign_in.py`, `provider_usage.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `hermes_cli.config` | 17 | `agent_templates.py`, `composio.py`, `legacy_cleanup.py`, `provider_sign_in.py`, `provider_sign_in_helper.py`, `provider_usage.py`, `team.py`, `voice_catalog.py`, `workspace_root.py` | `settings` and `host_settings` narrow access. Never write arbitrary host config. |
| `hermes_cli.config_backend` | 1 | `team.py` | `settings` and `host_settings` narrow access. Never write arbitrary host config. |
| `hermes_cli.copilot_auth` | 3 | `provider_sign_in.py`, `provider_sign_in_helper.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `hermes_cli.dashboard_auth.base` | 1 | `native_context.py` | `DashboardServices` needs operation-scoped profile delegation and authenticated identity. |
| `hermes_cli.gateway_client` | 2 | `bot_chat.py` | `Plugin.rpc` declares methods. Need named host actions on the session owner. See RPC table. |
| `hermes_cli.gateway_runtime` | 2 | `bot_chat.py` | `Plugin.rpc` declares methods. Need named host actions on the session owner. See RPC table. |
| `hermes_cli.mcp_config` | 1 | `composio.py` | `services.mcp` lacks general integration sign-in and profile configuration. |
| `hermes_cli.middleware` | 1 | `native_device_tools.py` | `Plugin.middleware` and `Next`. Phone execution requires a lease on the owner. |
| `hermes_cli.nous_account` | 1 | `provider_usage.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `hermes_cli.plugin_catalog` | 2 | `marketplace.py` | `inventory` gives information. Need safe host-owned install, update, scan and rollback. |
| `hermes_cli.plugins` | 7 | `browser_previews.py`, `host_telemetry.py`, `registration.py`, `room_activity.py`, `voice_catalog.py` | `inventory` gives information. Need safe host-owned install, update, scan and rollback. |
| `hermes_cli.plugins_cmd` | 1 | `marketplace.py` | `inventory` gives information. Need safe host-owned install, update, scan and rollback. |
| `hermes_cli.plugins_cmd_catalog` | 1 | `marketplace.py` | `inventory` gives information. Need safe host-owned install, update, scan and rollback. |
| `hermes_cli.profiles` | 72 | `agent_board.py`, `agent_deliveries.py`, `agent_profiles.py`, `agent_talk.py`, `agent_templates.py`, `agents_activity.py`, `bot_chat.py`, `chat_activity.py`, `chat_live.py`, `composio.py`, `core_files.py`, `device_photos.py`, `durable_sessions.py`, `image_drafts.py`, `native_api.py`, `native_attachments.py`, `native_context.py`, `native_device_tools.py`, `native_project_git.py`, `native_uploads.py`, `native_voice.py`, `notification_channels.py`, `people.py`, `plugin_links.py`, `provider_sign_in.py`, `provider_usage.py`, `session_state.py`, `team.py`, `usage_activity.py`, `voice_brief.py`, `voice_history.py`, `workflow_api.py`, `workflow_tools.py`, `workspace_artifacts.py`, `workspace_capabilities.py`, `workspace_root.py` | `DashboardServices` needs operation-scoped profile delegation and authenticated identity. |
| `hermes_cli.provider_catalog` | 1 | `provider_sign_in.py` | `models.providers` and `backends` expose facts. No delegated provider account management. |
| `hermes_cli.quiet_single_query` | 1 | `workflow_runner.py` | `services.llm` cannot replace a supervised scheduled process with scoped execution policy. |
| `hermes_cli.runtime_provider` | 2 | `live_voice_auth.py`, `provider_usage.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `hermes_cli.web_routers._common` | 2 | `composio.py`, `team.py` | `DashboardServices` needs operation-scoped profile delegation and authenticated identity. |
| `hermes_cli.web_routers.cron` | 1 | `completion_events.py` | `services.cron` is limited to owned jobs. Need authorization for existing jobs and worker execution. |
| `hermes_cli.web_routers.sessions` | 2 | `completion_events.py` | `services.sessions` covers bounded reads. Need exact chat creation, reactions, lineage and append operations. |
| `hermes_cli.web_routers.skills` | 1 | `native_skills_import.py` | `services.skills` offers discovery. Need an approved install transaction. |
| `hermes_cli.web_server_profiles` | 1 | `native_voice.py` | `DashboardServices` needs operation-scoped profile delegation and authenticated identity. |
| `hermes_constants` | 62 | `adapter.py`, `agent_board.py`, `app_state.py`, `bot_chat.py`, `catalog_submissions.py`, `device_photos.py`, `goal_categories.py`, `host_telemetry.py`, `html_apps.py`, `image_drafts.py`, `live_alerts.py`, `managed_notifications.py`, `marketplace.py`, `my_templates.py`, `native_api.py`, `native_attachments.py`, `native_context.py`, `native_device_tools.py`, `native_project_git.py`, `native_uploads.py`, `native_voice.py`, `people.py`, `plugin_update.py`, `provider_sign_in.py`, `provider_usage.py`, `registration.py`, `room_activity_api.py`, `room_presence.py`, `spaces.py`, `team.py`, `template_tools.py`, `workflow_api.py`, `workflow_trigger.py`, `workspace_capabilities.py`, `workspace_files_api.py`, `workspace_root.py` | `DashboardServices` needs operation-scoped profile delegation and authenticated identity. |
| `hermes_state` | 7 | `agents_activity.py`, `durable_sessions.py`, `native_device_tools.py`, `session_state.py`, `voice_history.py` | `services.sessions` covers bounded reads. Need exact chat creation, reactions, lineage and append operations. |
| `hermes_state_local` | 1 | `bot_chat.py` | `services.sessions` covers bounded reads. Need exact chat creation, reactions, lineage and append operations. |
| `hermes_state_registry` | 2 | `reactions.py`, `session_state.py` | `services.sessions` covers bounded reads. Need exact chat creation, reactions, lineage and append operations. |
| `model_tools` | 1 | `native_device_tools.py` | `Plugin.tool` and `services.tools`. Preserve toolset selection and alias semantics. |
| `persistence_assembly` | 1 | `session_state.py` | `services.sessions` covers bounded reads. Need exact chat creation, reactions, lineage and append operations. |
| `process_identity` | 1 | `agents_activity.py` | No process liveness, safe restart or authoritative background process snapshot. |
| `providers` | 3 | `provider_sign_in.py`, `provider_sign_in_helper.py`, `provider_usage.py` | `models.providers` and `backends` expose facts. No delegated provider account management. |
| `providers.base` | 1 | `provider_usage.py` | `models.providers` and `backends` expose facts. No delegated provider account management. |
| `tools` | 7 | `native_skills_import.py`, `reactions.py`, `secure_input.py`, `template_tools.py` | Mixed desktop, skill and secret operations need distinct authorized services. |
| `tools.approval` | 3 | `agents_activity.py`, `template_tools.py`, `workflow_tools.py` | `Plugin.approval_transport` presents a decision. Need host requests for nested actions and masked input. |
| `tools.clarify_gateway` | 1 | `dashboard/plugin_api.py` | `Plugin.approval_transport` presents a decision. Need host requests for nested actions and masked input. |
| `tools.env_passthrough` | 2 | `secure_input.py` | Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients. |
| `tools.environments.local` | 1 | `spaces.py` | `services.llm` cannot replace a supervised scheduled process with scoped execution policy. |
| `tools.environments.local_env_policy` | 1 | `secure_input.py` | `services.llm` cannot replace a supervised scheduled process with scoped execution policy. |
| `tools.mcp_oauth` | 1 | `composio.py` | `services.mcp` lacks general integration sign-in and profile configuration. |
| `tools.mcp_tool_common` | 1 | `composio.py` | `services.mcp` lacks general integration sign-in and profile configuration. |
| `tools.memory_tool_store` | 1 | `core_files.py` | Only curated memory is exposed. No general workspace or memory-store access. |
| `tools.plugin_guard` | 1 | `plugin_update_worker.py` | `inventory` gives information. Need safe host-owned install, update, scan and rollback. |
| `tools.process_registry` | 1 | `durable_sessions.py` | No process liveness, safe restart or authoritative background process snapshot. |
| `tools.registry` | 1 | `naming.py` | `Plugin.tool` and `services.tools`. Preserve toolset selection and alias semantics. |
| `tools.skills_guard` | 1 | `native_skills_import.py` | `services.skills` offers discovery. Need an approved install transaction. |
| `toolsets` | 1 | `workflow_api.py` | `Plugin.tool` and `services.tools`. Preserve toolset selection and alias semantics. |
| `tui_gateway.hosted_room_driver` | 1 | `room_activity.py` | `gateway.room.member_activity` observes events. Need authorized membership and typing state. |
| `tui_gateway.mcp_rpc_helpers` | 1 | `composio.py` | `services.mcp` lacks general integration sign-in and profile configuration. |
| `tui_gateway.owner_forward` | 4 | `chat_live.py` | `Plugin.rpc` declares methods. Need named host actions on the session owner. See RPC table. |
| `tui_gateway.server` | 7 | `agents_activity.py`, `durable_sessions.py`, `managed_notifications.py`, `native_device_tools.py`, `native_project_git.py`, `room_activity_api.py`, `workspace_root.py` | `Plugin.rpc` declares methods. Need named host actions on the session owner. See RPC table. |
| `tui_gateway.server_requests` | 1 | `agents_activity.py` | `Plugin.approval_transport` presents a decision. Need host requests for nested actions and masked input. |
| `utils` | 1 | `agent_profiles.py` | Replace with local helpers only for plugin-owned data and within filesystem policy. |
| `yaml_compat` | 1 | `plugin_update_worker.py` | Replace with local helpers only for plugin-owned data and within filesystem policy. |
