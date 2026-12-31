"""Record the actual legacy declarations and host dependencies in a throwaway profile.

Run with the target Hermes interpreter. No calls to a provider, a phone or the update service.
The JSON is intended for comparisons across revisions and host versions.
"""
from __future__ import annotations

import argparse
import ast
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HOST = frozenset("""
agent browser cron gateway hermes_cli hermes_constants hermes_state hermes_state_local
hermes_state_registry model_tools persistence persistence_assembly process_identity providers
tools toolsets tui_gateway utils yaml_compat
""".split())


def dependencies(root):
    paths = [root / "__init__.py", root / "dashboard/plugin_api.py",
             *sorted((root / "loopdy_plugin").rglob("*.py"))]
    references = defaultdict(list)
    methods = defaultdict(set)
    for path in paths:
        source = path.read_text(encoding="utf-8")
        name = str(path.relative_to(root))
        for node in ast.walk(ast.parse(source)):
            modules = []
            if isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module]
            elif isinstance(node, ast.Import):
                modules = [item.name for item in node.names]
            elif isinstance(node, ast.Call):
                operation = ast.unparse(node.func)
                if operation in {"importlib.import_module", "sys.modules.get", "__import__", "_importable"} and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        modules = [arg.value]
                if operation == "client.rpc" and node.args and isinstance(node.args[0], ast.Constant):
                    methods[node.args[0].value].add(name)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if (isinstance(key, ast.Constant) and key.value == "method"
                            and isinstance(value, ast.Constant) and isinstance(value.value, str)):
                        methods[value.value].add(name)
            for module in modules:
                if module.split(".")[0] in HOST:
                    references[module].append([name, node.lineno, ast.unparse(node)])
    return len(paths), references, {key: sorted(values) for key, values in methods.items()}


def cli_paths(parser):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                children = list(cli_paths(sub))
                if children:
                    yield from (f"{name} {child}" for child in children)
                else:
                    yield name


class Registrations:
    """Capture each declaration, including duplicate observers and omitted tools."""

    profile_name = "default"

    def __init__(self, root):
        self.root = root
        self.tools = {}
        self.skills = {}
        self.hooks = defaultdict(list)
        self.middleware = defaultdict(list)
        self.cli = {}
        self.prompts = []
        self.approvals = []
        self.platforms = []
        self.rpc = []
        self.cleanup = []

    def register_tool(self, *, name, toolset, schema, handler, **kwargs):
        if name in self.tools:
            raise ValueError(f"Duplicate tool {name}")
        self.tools[name] = dict(toolset=toolset, schema=schema, emoji=kwargs.get("emoji", ""),
                                is_async=kwargs.get("is_async", False))

    def register_skill(self, name, path, **kwargs):
        self.skills[name] = str(Path(path).relative_to(self.root))

    def register_cli_command(self, *, name, setup_fn, **kwargs):
        parser = argparse.ArgumentParser(prog=name)
        setup_fn(parser)
        self.cli[name] = sorted(cli_paths(parser))

    def register_hook(self, name, callback):
        self.hooks[name].append(Path(sys._getframe(1).f_code.co_filename).name)

    def register_middleware(self, name, callback):
        self.middleware[name].append(Path(sys._getframe(1).f_code.co_filename).name)

    def register_platform(self, *, name, **kwargs):
        self.platforms.append(name)
        self.platform_options = {key: "callback" if callable(value) else value
                                 for key, value in kwargs.items()}

    def register_approval_transport(self, name, callback):
        self.approvals.append(name)

    def register_system_prompt_section(self, name, callback):
        self.prompts.append(name)

    def register_rpc(self, name, *args, **kwargs):
        self.rpc.append(name)

    def on_unload(self, callback):
        self.cleanup.append(callback)


def snapshot(root):
    from loopdy_plugin import registration
    from dashboard.plugin_api import router
    from fastapi import FastAPI

    captured = Registrations(root)
    try:
        registration.register(captured)
        app = FastAPI()
        app.include_router(router)
        routes = [f"{verb.upper()} {path}" for path, operations in app.openapi()["paths"].items()
                  for verb in operations if verb in {"get", "put", "post", "patch", "delete", "head", "options"}]
        from loopdy_plugin.native_api import router as native
        routes.extend(f"WS {route.path}" for route in native.routes if not hasattr(route, "methods")
                      and hasattr(route, "path"))
        parts = {key: value for key, value in vars(captured).items() if key not in {"cleanup", "root"}}
        # This probe runs without an HTTP caller. A real gateway can advertise a
        # different subset depending on registration ownership and process mode.
        from loopdy_plugin import native_context
        _, features = native_context._native_features()
        parts.update(routes=sorted(routes), process_features=features,
                     legacy_limit=native_context.LEGACY_FEATURE_LIMIT, late_features=native_context.LATE_FEATURES)
        return parts
    finally:
        for cleanup in reversed(captured.cleanup):
            cleanup()


HOOKS = {
    "pre_llm_call": "turn.before_start", "post_llm_call": "turn.reply_ready", "on_session_end": "turn.end",
    "pre_api_request": "model.request.started", "post_api_request": "model.request.finished",
    "post_tool_call": "tool.finished", "pre_tool_call": "tool.observe_call",
    "pre_approval_request": "approval.requested", "post_approval_response": "approval.resolved",
    "on_room_member_activity": "gateway.room.member_activity", "on_stream_delta": "stream.delta",
    "on_stream_start": "stream.started", "subagent_start": "subagent.started", "subagent_stop": "subagent.stopped",
    "transform_llm_output": "model.output", "kanban_task_blocked": "kanban.task.blocked",
    "kanban_task_claimed": "kanban.task.claimed", "kanban_task_completed": "kanban.task.completed",
}


RPC_MAP = {
    "config.get": "Session working directory is partial. Need authorized agent project defaults.",
    "groups.state": "Room events lack complete membership and state.",
    "profiles.get_asset": "Need a media handle scoped to the authorized profile.",
    "projects.get": "Need an immutable workspace handle for the chat's project.",
    "session.create": "Session posting cannot reserve a hidden chat or return its creation receipt.",
    "session.events.since": "Stream hooks lack a durable ordered cursor and gap recovery.",
    "session.interrupt": "Need a generation-bound stop on the actual owner.",
    "session.resume": "History reads cannot restore an active conversation and its leases.",
}


# Group by authority required, not by which Python module happens to expose it.
HOST_MAP = {
    "Read-only limits through `models.account_usage`. See the account comparison gap.": "agent.account_usage",
    "Profile provider authentication stays in Hermes. Plugin OAuth covers only declared clients.":
        "agent.anthropic_credentials agent.codex_headers agent.credential_sources agent.secret_scope "
        "agent.vault_store hermes_cli.auth hermes_cli.copilot_auth hermes_cli.nous_account "
        "hermes_cli.runtime_provider tools.env_passthrough",
    "`models.providers` and `backends` expose facts. No delegated provider account management.":
        "hermes_cli.provider_catalog providers providers.base",
    "`media.settings` and speech actions lack provider voice discovery.":
        "agent.tts_registry tools.tts_tool_plugins",
    "Use `Plugin.system_prompt_section` and host session facts. Verify prompt limits.": "agent.prompt_builder",
    "Use `services.redaction` plus the existing stricter egress allowlists.": "agent.redact",
    "`services.skills` offers discovery. Need an approved install transaction.":
        "agent.skill_utils hermes_cli.web_routers.skills tools.skills_guard",
    "No browser supervisor or owned tab preview contract.": "browser.supervisor",
    "`services.cron` is limited to owned jobs. Need authorization for existing jobs and worker execution.":
        "cron cron.execution_identity cron.jobs cron.scheduler_worker_env hermes_cli.web_routers.cron",
    "Use `Plugin.platform` and `PlatformTraits`. Verify lifecycle and target handling in process.":
        "gateway.config gateway.platform_registry gateway.platforms gateway.platforms.base",
    "`gateway.room.member_activity` observes events. Need authorized membership and typing state.":
        "gateway.hosted_rooms tui_gateway.hosted_room_driver",
    "`model.output` composes transforms. Check first-rewrite behavior and streaming.": "gateway.response_filters",
    "`ToolCall` and session facts cover identity only partly. No source retention policy override.":
        "gateway.session_context gateway.session_policy",
    "No process liveness, safe restart or authoritative background process snapshot.":
        "gateway.status hermes_cli.active_sessions process_identity tools.process_registry",
    "`DashboardServices` needs operation-scoped profile delegation and authenticated identity.":
        "hermes_cli.dashboard_auth.base hermes_cli.profiles hermes_cli.web_server_profiles "
        "hermes_cli.web_routers._common hermes_cli hermes_constants",
    "`settings` and `host_settings` narrow access. Never write arbitrary host config.":
        "hermes_cli.config hermes_cli.config_backend",
    "`Plugin.cli_command` and `CliArgument`. Preserve hidden names, input and output.": "hermes_cli._parser",
    "`Plugin.middleware` and `Next`. Phone execution requires a lease on the owner.": "hermes_cli.middleware",
    "`services.mcp` lacks general integration sign-in and profile configuration.":
        "hermes_cli.mcp_config tools.mcp_oauth tools.mcp_tool_common tui_gateway.mcp_rpc_helpers",
    "`inventory` gives information. Need safe host-owned install, update, scan and rollback.":
        "hermes_cli.plugin_catalog hermes_cli.plugins hermes_cli.plugins_cmd hermes_cli.plugins_cmd_catalog tools.plugin_guard",
    "`services.llm` cannot replace a supervised scheduled process with scoped execution policy.":
        "hermes_cli.quiet_single_query tools.environments.local tools.environments.local_env_policy",
    "`services.sessions` covers bounded reads. Need exact chat creation, reactions, lineage and append operations.":
        "hermes_state hermes_state_local hermes_state_registry persistence_assembly hermes_cli.web_routers.sessions",
    "`Plugin.rpc` declares methods. Need named host actions on the session owner. See RPC table.":
        "hermes_cli.gateway_client hermes_cli.gateway_runtime tui_gateway.owner_forward tui_gateway.server",
    "`Plugin.tool` and `services.tools`. Preserve toolset selection and alias semantics.":
        "model_tools tools.registry toolsets",
    "`Plugin.approval_transport` presents a decision. Need host requests for nested actions and masked input.":
        "tools.approval tools.clarify_gateway tui_gateway.server_requests",
    "Only curated memory is exposed. No general workspace or memory-store access.": "tools.memory_tool_store",
    "Mixed desktop, skill and secret operations need distinct authorized services.": "tools",
    "Replace with local helpers only for plugin-owned data and within filesystem policy.": "utils yaml_compat",
}
MODULE_MAP = {name: mapping for mapping, names in HOST_MAP.items() for name in names.split()}


TOOL_BOUNDARIES = {
    "Exercised in the isolated SDK package":
        "await_form_response render_automation render_chart render_checklist render_dashboard render_form "
        "render_list render_metrics render_selection render_sports_game render_stock_quote render_summary "
        "render_timeline render_weather_forecast",
    "Profile store and turn ownership": "board people",
    "Authorized catalog and template operations":
        "catalog_login submit_catalog_template templates_create_agent templates_fill templates_get templates_search",
    "Session ownership and app confirmation": "draft_contact draft_event offer_photo_action",
    "Owned jobs, file grants and action approval": "draft_space space_settings update_space workflows",
    "Stored UI scope, action authorization and provenance":
        "get_card_template render_card render_card_template save_ui_template search_card_templates "
        "show_app update_app_data",
    "Owned transcript write": "react_to_message",
    "Host secret prompt": "request_secure_input",
    "Grant, recipient and delivery binding": "send_notification",
    "Owned browser tab and media": "show_browser_result",
}
TOOL_MAP = {"bighelp_" + name: gate for gate, names in TOOL_BOUNDARIES.items() for name in names.split()}


# Each link locates a legacy regression suite, not an assertion of SDK or UI acceptance.
FEATURE_BOUNDARIES = (
    ("native_api", "Authenticated principal and profile delegation", "context"),
    ("saved_card_templates", "Profile storage and template authorization", "card-templates"),
    ("native_voice", "Delegated live session", "voice voice-context"),
    ("native_device_tools", "Owner lease, permission and gateway handoff",
     "device-tools device-location device-appearance device-contacts device-photos device-geofences "
     "device-alarms device-music device-focus device-shortcuts device-navigation"),
    ("native_device_tools_agents", "Agent and deadline binding", "device-tools-agents device-tools-wait"),
    ("native_device_permission_request", "Interactive permission", "device-permission-request"),
    ("room_activity", "Membership and ordered events", "room-activity room-typing room-peer-typing"),
    ("native_project_git", "Scoped project handle", "project-git-read"),
    ("agent_templates", "Approved profile creation", "agent-templates"),
    ("workspace_artifacts", "Path and profile grants",
     "workspace-files workspace-recent workspace-hermes-home workspace-files-agents"),
    ("agent_board", "Scoped store and revisions",
     "agent-board agent-board-feedback agent-board-goal-categories agent-board-answers goal-categories"),
    ("native_attachments", "Authorized media handles", "agent-attachments agent-media agent-board-files"),
    ("host_restart", "Host restart consent and receipt", "host-restart"),
    ("people", "Scoped store and ownership", "people"),
    ("card_objects", "Owned object references", "card-objects"),
    ("provider_usage", "Partial account windows", "provider-usage"),
    ("usage_activity", "Authorized session usage", "usage-activity"),
    ("provider_sign_in", "Host sign-in operation", "provider-sign-in"),
    ("workflow_api", "Owned jobs and approved actions", "workflows workflows-edit workflows-trigger"),
    ("workflow_parallel", "Worker ownership", "workflows-parallel"),
    ("workflow_delivery", "Bound recipients", "workflows-delivery"),
    ("workflow_outcomes", "Structured completion", "workflows-outcomes"),
    ("workflow_code", "Host review and sandbox", "workflows-code"),
    ("live_alerts", "Ordered events and delivery", "live-alerts"),
    ("quiet_hours", "Recipient preferences", "notification-quiet-hours"),
    ("composio", "Host connection grant", "composio"),
    ("agent_talk", "Owned conversation", "agent-talk"),
    ("chat_activity", "Active turn ownership", "chat-activity"),
    ("agents_activity", "Activity snapshot and worker status", "agents-activity agents-background"),
    ("team", "Member authorization", "team"),
    ("my_templates", "Scoped template store", "my-templates"),
    ("plugin_links", "Authorized discovery and linking", "agent-plugin-links"),
    ("image_drafts", "Owned media and drafts", "image-drafts"),
    ("host_telemetry", "Opt-out and redaction", "host-telemetry"),
    ("bot_chat", "Hidden chat creation and receipts", "bot-chat"),
    ("voice_catalog", "Speech provider catalog", "voice-catalog"),
    ("native_skills_import", "Host-scanned installation", "skills-import"),
    ("vault_link", "Host vault operation", "vault-link"),
    ("gemini_live", "Delegated live session", "voice-gemini"),
    ("native_uploads", "Bounded uploads and policy", "uploads uploads-small-pieces"),
    ("marketplace", "Authorized discovery and installation", "marketplace"),
    ("core_files", "Workspace grants and chat ownership", "core-files core-files-chat"),
    ("app_state", "Scoped state and revisions", "app-state"),
    ("html_apps_api", "App origin, policy and stored data", "html-apps html-products"),
    ("browser_previews", "Browser ownership and transformation order", "browser-previews"),
    ("agents_today", "Profile activity snapshots", "agents-today"),
    ("agents_today_detail", "Detailed owned activity", "agents-today-detail"),
    ("computer_screen", "Socket admission and dual grants", "computer-screen"),
    ("agent_deliveries", "Recipient-bound delivery receipts", "agent-deliveries"),
    ("chat_live", "Durable event cursor", "chat-live"),
    ("spaces_api", "Scoped assets and approved schedules", "spaces"),
    ("voice_history", "Atomic transcript append", "voice-history"),
)
FEATURE_MAP = {f"native-{name}-v1": (test, gate)
               for test, gate, names in FEATURE_BOUNDARIES for name in names.split()}
FEATURE_MAP["serving-profile-v1"] = ("native_api", "Verified process identity")


def markdown(report):
    """A compact companion to the full machine-readable declarations and source positions."""
    lines = ["# Bighelp registration inventory", "",
             "Generated with `scripts/sdk_inventory.py` on the Hermes main revision in the "
             "[migration report](HERMES_SDK_MIGRATION.md). The report maps the boundaries and lists "
             "validation gaps. SDK names below identify candidate APIs from Hermes 1.1.0 onward. "
             "A matching name alone does not establish equivalent behavior.", "",
             "## Tools", "",
             "The JSON contains every schema and its full SHA-256. The table shows the first 16 hex "
             "digits of each digest over sorted compact JSON. The historical toolset alias is `loopdy`. "
             "All need `Plugin.tool`. Only rows marked exercised have SDK declaration checks.", "",
             "| Tool | Toolset | Async | Schema SHA-256 prefix | SDK evidence or outstanding gate |",
             "| --- | --- | --- | --- | --- |"]
    for name, tool in sorted(report["tools"].items()):
        gate = "Phone lease and host policy" if name.startswith("iphone_") else TOOL_MAP[name]
        lines.append(f'| `{name}` | `{tool["toolset"]}` | {tool["is_async"]} | `{tool["schema_sha256"][:16]}` | {gate} |')
    lines += ["", "## Observers and wrappers", "",
              "Repeated names are separate registrations. The old `pre_tool_call` branch becomes "
              "`tool.observe_call` where a host lacks the request wrapper.", "",
              "| Legacy name | Public SDK candidate | Registration sites |", "| --- | --- | --- |"]
    for kind in ("hooks", "middleware"):
        for name, owners in sorted(report[kind].items()):
            sdk = HOOKS[name] if kind == "hooks" else f"middleware.{name}"
            lines.append(f'| `{name}` | `{sdk}` | ' + ", ".join(f"`{owner}`" for owner in owners) + " |")
    lines += ["", "## Entry points", ""]
    for key, target in (("prompts", "system_prompt_section"), ("approvals", "approval_transport"),
                        ("platforms", "platform"), ("rpc", "rpc")):
        names = ", ".join(f"`{value}`" for value in report[key]) or "no declarations"
        lines.append(f"- `Plugin.{target}` has {names} on the legacy side.")
    for name, path in sorted(report["skills"].items()):
        lines.append(f"- `Plugin.skill` would declare `{name}` from `{path}`.")
    for name, children in sorted(report["cli"].items()):
        lines += ["", f"### `hermes {name}`", "", "Each leaf needs a `Plugin.cli_command` handler.", "",
                  *(f"- `{name} {child}`" for child in children)]
    lines += ["", "## Core RPC clients", "",
              "These calls consume host methods. `Plugin.rpc` declares a plugin method.", ""]
    for name, files in sorted(report["outbound_rpc"].items()):
        lines.append(f"- `{name}` in " + ", ".join(f"`{file}`" for file in files) + ". " + RPC_MAP[name])
    features = report["process_features"]
    lines += ["", "## Dashboard", "",
              f"The disposable registration process reported {len(features)} features. "
              f"Older clients receive up to {report['legacy_limit']}. The full set depends on the host, "
              "listener, profile, available services and registration lifecycle. The deterministic "
              "all-services fixture also covers capabilities absent here. Every row needs authenticated "
              "`DashboardServices` delegation. The linked test is a legacy regression starting point. "
              "No row has completed SDK and native app qualification.", "",
              "| Advertised feature | Remaining boundary | Legacy suite |", "| --- | --- | --- |"]
    for name in features:
        test, gate = FEATURE_MAP[name]
        filename = f"test_{test}.py"
        if not (ROOT / "tests" / filename).is_file():
            raise ValueError(f"Missing regression suite for {name}")
        lines.append(f"| `{name}` | {gate} | [{test}](../tests/{filename}) |")
    lines += ["", "### Routes", "", "Paths are relative to `/api/plugins/loopdy`. "
              "Preserve these paths and verbs through the dashboard router, including its WebSocket.",
              "", "~~~text", *report["routes"], "~~~"]
    imports = report["imports"]
    refs = [entry for entries in imports.values() for entry in entries]
    lines += ["", "## Hermes dependencies", "",
              f"The {report['modules']} runtime Python files include {len(refs)} static and literal dynamic "
              f"references in {len(set(ref[0] for ref in refs))} files. Repeated sites are counted. "
              "The JSON includes line numbers and expressions. This excludes tests and scripts, "
              "includes the dashboard entry, and cannot detect arbitrary runtime lookup. "
              "A module name here describes a legacy dependency, never an SDK import allowance.", "",
              "| Module | References | Runtime files | SDK 1.1.0 candidate or missing contract |",
              "| --- | ---: | --- | --- |"]
    for module, sites in sorted(imports.items()):
        owners = sorted({site[0].removeprefix("loopdy_plugin/") for site in sites})
        lines.append(f"| `{module}` | {len(sites)} | " + ", ".join(f"`{owner}`" for owner in owners)
                     + f" | {MODULE_MAP[module]} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT, help="Source tree or exported plugin")
    parser.add_argument("--markdown", type=Path, help="Write the review inventory for this host")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--restored-feature", action="append", default=[],
                        help="Require these exact capability additions without accepting losses")
    parser.add_argument("--compare", type=Path, help="Fail if a public declaration or schema changed")
    args = parser.parse_args()
    root = args.source.resolve()
    sys.path.insert(0, str(root))
    with tempfile.TemporaryDirectory(prefix="bighelp-inventory-") as home:
        os.environ.update(HOME=home, HERMES_HOME=home, BIGHELP_TELEMETRY="0", HERMES_DISABLE_LAZY_INSTALLS="1")
        report = snapshot(root)
    modules, references, methods = dependencies(root)
    report.update(modules=modules, imports=references, outbound_rpc=methods)
    for name, tool in report["tools"].items():
        encoded = json.dumps(tool["schema"], sort_keys=True, separators=(",", ":")).encode()
        tool["schema_sha256"] = hashlib.sha256(encoded).hexdigest()
    serialized = json.dumps(report, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
    args.output.write_text(serialized, encoding="utf-8")
    print(" ".join(f"{key}={len(value)}" for key, value in report.items() if isinstance(value, (dict, tuple, list))))
    if args.markdown:
        args.markdown.write_text(markdown(report), encoding="utf-8")
    if args.compare:
        before = json.loads(args.compare.read_text(encoding="utf-8"))
        after = json.loads(serialized)
        if args.restored_feature:
            old = before["process_features"]
            new = after["process_features"]
            if (set(new) - set(old) != set(args.restored_feature)
                    or [name for name in new if name not in args.restored_feature] != old):
                raise SystemExit("Unexpected changes to process features")
            print("Confirmed restored features: " + ", ".join(args.restored_feature))
            before["process_features"] = new
        changed = [key for key in before.keys() | after.keys() if key not in {"imports", "modules"}
                   and before.get(key) != after.get(key)]
        if changed:
            raise SystemExit("Review changed contracts: " + ", ".join(sorted(changed)))


if __name__ == "__main__":
    main()
