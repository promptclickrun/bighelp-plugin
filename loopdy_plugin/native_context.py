"""Safe native HTTP identity; never a phone or model-turn authority."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import re
import time
import unicodedata
import uuid

from fastapi import Request

from .version import PLUGIN_VERSION


logger = logging.getLogger("hermes.plugins.bighelp")
RUNTIME_ID = uuid.uuid4().hex
# App releases before the full feature list refuse a context with more than this many features, and
# with them every plugin feature. A request without `X-Bighelp-Features: all` gets at most this many.
LEGACY_FEATURE_LIMIT = 64
# Features added after the list reached LEGACY_FEATURE_LIMIT. They go last, so they're the ones an older
# app doesn't get, and it doesn't know them anyway. Add each new feature here.
LATE_FEATURES = ("native-device-permission-request-v1", "native-marketplace-v1", "native-core-files-v1",
                 "native-core-files-chat-v1", "native-app-state-v1", "native-html-apps-v1", "native-html-products-v1",
                 "native-agents-background-v1", "native-agents-today-v1",
                 "native-agents-today-detail-v1", "native-computer-screen-v1",
                 "native-uploads-small-pieces-v1", "native-agent-deliveries-v1", "native-chat-live-v1",
                 "native-spaces-v1", "native-voice-history-v1", "native-goal-categories-v1",
                 "native-browser-previews-v1")
FULL_FEATURES_HEADER = "x-bighelp-features"
PROFILE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_startup_advertisement_logged = False


class NativeAPIError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        self.status, self.code, self.message = status, code, message
        # Safe, fixed-shape facts the app acts on (a draft's current state), never exception text.
        self.details = details or {}
        super().__init__(message)


def _identity_text(value: object, maximum: int) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Invalid identity")
    if len(value.encode("utf-8")) > maximum or any(
        unicodedata.category(character).startswith("C") for character in value
    ):
        raise ValueError("Invalid identity")
    return value


@dataclass(frozen=True)
class NativeContext:
    provider: str | None
    user_id: str | None
    display_name: str | None
    serving_profile_id: str | None
    features: tuple[str, ...]
    runtime_id: str
    # (feature, fixed reason code) for features this computer can't offer and the app can explain.
    unavailable: tuple[tuple[str, str], ...] = ()

    def payload(self, *, full: bool = True) -> dict:
        """What the app reads. ``full`` is false for an app that didn't ask for every feature."""
        features = [name for name in self.features if name not in LATE_FEATURES]
        features += [name for name in self.features if name in LATE_FEATURES]
        if not full:
            features = features[:LEGACY_FEATURE_LIMIT]
        return {
            "schemaVersion": 1,
            "pluginVersion": PLUGIN_VERSION,
            "runtimeId": self.runtime_id,
            "servingProfileId": self.serving_profile_id,
            "principal": {
                "provider": self.provider,
                "userId": self.user_id,
                "displayName": self.display_name,
            } if self.provider is not None else None,
            "features": features,
            **({"unavailable": dict(self.unavailable)} if self.unavailable else {}),
        }

    @property
    def etag(self) -> str:
        encoded = json.dumps(self.payload(), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        return '"sha256:' + hashlib.sha256(encoded).hexdigest() + '"'


def wants_every_feature(headers) -> bool:
    """Whether the app asked for the full feature list (`X-Bighelp-Features: all`)."""
    return str(headers.get(FULL_FEATURES_HEADER, "")).strip().lower() == "all"


def log_native_feature_startup(profile: str | None = None) -> None:
    """Log the context API's inventory once from its own router lifespan.

    The host may load registration and HTTP code in different namespaces;
    only the API namespace can describe what HTTP clients will actually see.
    The registration profile is diagnostic only: the API's verified process
    profile, not a caller-supplied fallback, determines device availability.
    """
    global _startup_advertisement_logged
    if _startup_advertisement_logged:
        return
    _startup_advertisement_logged = True
    skipped: list[tuple[str, str]] = []
    try:
        serving_profile, advertised = _native_features(skipped=skipped)
    except NativeAPIError as exc:
        logger.warning(
            "Bighelp native startup inventory unavailable: %s; "
            "the context API cannot advertise features.", exc.code)
        return
    except Exception as exc:
        # Diagnostics must not turn a failing capability probe into a plugin
        # registration failure. The request path retains its original errors.
        logger.warning(
            "Bighelp native startup inventory unavailable: capability probe "
            "failed (%s); no advertisement claimed.", type(exc).__name__)
        return
    if profile is not None and profile != serving_profile:
        logger.warning(
            "Bighelp registration profile %r differs from verified serving "
            "profile %r; startup inventory uses the serving profile.",
            profile, serving_profile)
    for feature, reason in skipped:
        logger.warning("Bighelp native feature %r NOT advertised: %s", feature, reason)
    logger.info(
        "Bighelp native features advertised at startup: %s",
        ", ".join(advertised))


def _journal_problem() -> str | None:
    """The fixed code for why the notification journal can't be opened in this process, or None.

    A host owner's cause is told by the code, never by a path or error text. It goes to host telemetry
    too (once a minute at most), because an unlisted capability means no route call reports it.
    """
    try:
        from .managed_notifications import journal_problem
        code = journal_problem()
    except Exception:
        return None
    if code is not None:
        try:
            from . import host_telemetry
            host_telemetry.error(code=code, stage="native_route")
        except Exception:
            pass
    return code


def native_context(request: Request) -> NativeContext:
    try:
        from hermes_cli.dashboard_auth.base import Session
    except ImportError:
        raise NativeAPIError(401, "native_identity_required",
                             "A verified native interactive session is required.") from None
    session = getattr(request.state, "session", None)
    # Hermes authenticates EVERY mounted /api/plugins/* request before invoking
    # this router, either by dashboard session token or its provider middleware.
    # A dashboard-wide grant has no person identity; do not fabricate a Session.
    dashboard_mode = (getattr(request.app.state, "auth_required", None) is False
                      and not getattr(request.state, "token_authenticated", False)
                      and request.url.path.startswith("/api/plugins/loopdy/native/"))
    if dashboard_mode and session is None:
        provider = user_id = display_name = None
    else:
        if not isinstance(session, Session):
            raise NativeAPIError(401, "native_identity_required",
                                 "A verified Hermes session is required.")
        try:
            provider = _identity_text(session.provider, 128)
            user_id = _identity_text(session.user_id, 512)
            display_name = None if session.display_name in ("", None) else _identity_text(session.display_name, 200)
            if type(session.expires_at) is not int or session.expires_at <= time.time():
                raise ValueError("Expired identity")
        except (ValueError, UnicodeError):
            raise NativeAPIError(401, "native_identity_invalid",
                                 "The Hermes identity is invalid or expired.") from None

    unavailable: dict[str, str] = {}
    profile, features = _native_features(unavailable=unavailable)
    return NativeContext(provider, user_id, display_name, profile, features, RUNTIME_ID,
                         tuple(sorted(unavailable.items())))


def _native_features(
    *, skipped: list[tuple[str, str]] | None = None,
    unavailable: dict[str, str] | None = None,
) -> tuple[str | None, tuple[str, ...]]:
    """Single source for API predicates/order and optional startup diagnostics."""
    def skip(feature: str, reason: str) -> None:
        if skipped is not None:
            skipped.append((feature, reason))

    profile = None
    features = ["native-context-v1"]
    try:
        from hermes_constants import get_process_hermes_home, profile_name_for_home
    except ImportError:
        # Older hosts cannot prove process profile; never infer "default".
        skip("serving-profile-v1", "process profile helpers are unimportable.")
    else:
        profile = profile_name_for_home(get_process_hermes_home())
        if profile is not None:
            if not isinstance(profile, str) or PROFILE_ID.fullmatch(profile) is None:
                raise NativeAPIError(503, "native_context_unavailable",
                                     "The serving profile could not be verified.")
            features.append("serving-profile-v1")
        else:
            skip("serving-profile-v1", "the process home has no verified serving profile.")
    try:
        from hermes_cli.profiles import profile_exists
        from hermes_constants import (
            get_process_hermes_home, set_hermes_home_override, reset_hermes_home_override,
        )
    except ImportError:
        # The routes fail closed when their public profile helpers are absent.
        skip("native-card-templates-v1", "public profile helpers are unimportable.")
        skip("native-voice-v1", "public profile helpers are unimportable.")
    else:
        if all(callable(function) for function in (
            profile_exists, get_process_hermes_home,
            set_hermes_home_override, reset_hermes_home_override,
        )):
            features.extend(("native-card-templates-v1", "native-voice-v1"))
        else:
            skip("native-card-templates-v1", "one or more public profile helpers are not callable.")
            skip("native-voice-v1", "one or more public profile helpers are not callable.")
    try:
        from .native_device_tools import (
            CAPABILITY as device_tools_capability,
            AGENTS_CAPABILITY as device_agents_capability,
            WAIT_CAPABILITY as device_wait_capability,
            PERMISSION_REQUEST_CAPABILITY as device_permission_request_capability,
            LOCATION_CAPABILITY as device_location_capability,
            APPEARANCE_CAPABILITY as device_appearance_capability,
            KIND_CAPABILITIES as device_kind_capabilities,
            available as device_tools_available,
        )
        if profile is not None and device_tools_available(profile):
            features.extend((device_tools_capability, device_location_capability, device_appearance_capability,
                             *device_kind_capabilities.values(), device_agents_capability, device_wait_capability,
                             device_permission_request_capability))
        else:
            reason = ("no unique lifecycle-owned middleware registration matches the "
                      "verified serving profile (missing profile/registration, "
                      "namespace/profile mismatch, or stale generations). "
                      "Restart `hermes serve` and check the middleware registration warnings.")
            skip(device_tools_capability, reason)
            skip(device_location_capability, reason)
            skip(device_appearance_capability, reason)
            for feature in (*device_kind_capabilities.values(), device_agents_capability, device_wait_capability,
                            device_permission_request_capability):
                skip(feature, reason)
    except ImportError:
        reason = "native device-tool support is unimportable."
        skip("native-device-tools-v1", reason)
        skip("native-device-location-v1", reason)
        skip("native-device-appearance-v1", reason)
        for feature in ("contacts", "photos", "geofences", "alarms", "music", "focus", "shortcuts", "navigation"):
            skip(f"native-device-{feature}-v1", reason)
        skip("native-device-tools-agents-v1", reason)
        skip("native-device-tools-wait-v1", reason)
        skip("native-device-permission-request-v1", reason)
    from .room_activity import CAPABILITY, PEER_TYPING_CAPABILITY, TYPING_CAPABILITY, activity_hub
    if activity_hub().available:
        features.extend((CAPABILITY, TYPING_CAPABILITY))
    else:
        skip(CAPABILITY, "the room activity hub is unavailable after registration.")
        skip(TYPING_CAPABILITY, "the room activity hub is unavailable after registration.")
    if activity_hub().peer_typing_available:
        features.append(PEER_TYPING_CAPABILITY)
    else:
        skip(PEER_TYPING_CAPABILITY, "Hermes has no agent stream hook here.")
    from .native_project_git import CAPABILITY as project_git_capability, supported as project_git_supported
    if project_git_supported():
        features.append(project_git_capability)
    else:
        skip(project_git_capability, "the host does not support native project Git reads.")
    try:
        from .agent_templates import CAPABILITY as agent_templates_capability
        from .agent_templates import available as agent_templates_available
        if agent_templates_available():
            features.append(agent_templates_capability)
        else:
            skip(agent_templates_capability, "agent template availability checks failed.")
    except ImportError:
        skip("native-agent-templates-v1", "agent template support is unimportable.")
    try:
        from .workspace_artifacts import CAPABILITY as workspace_files_capability
        from .workspace_artifacts import RECENT_CAPABILITY as workspace_recent_capability
        from .workspace_artifacts import HERMES_HOME_CAPABILITY as workspace_home_capability
        from .workspace_artifacts import AGENTS_CAPABILITY as workspace_agents_capability
        from .workspace_artifacts import available as workspace_files_available
        if workspace_files_available():
            features.extend((workspace_files_capability, workspace_recent_capability, workspace_home_capability,
                             workspace_agents_capability))
        else:
            skip(workspace_files_capability, "workspace file availability checks failed.")
            skip(workspace_recent_capability, "workspace file availability checks failed.")
            skip(workspace_home_capability, "workspace file availability checks failed.")
            skip(workspace_agents_capability, "workspace file availability checks failed.")
    except ImportError:
        skip("native-workspace-files-v1", "workspace file support is unimportable.")
        skip("native-workspace-recent-v1", "workspace file support is unimportable.")
        skip("native-workspace-hermes-home-v1", "workspace file support is unimportable.")
        skip("native-workspace-files-agents-v1", "workspace file support is unimportable.")
    try:
        from .agent_board import CAPABILITY as board_capability
        from .agent_board import FEEDBACK_CAPABILITY as board_feedback_capability
        from .agent_board import GOAL_CATEGORIES_CAPABILITY as board_categories_capability
        from .agent_board import ANSWERS_CAPABILITY as board_answers_capability
        from .agent_board import available as board_available
        if board_available():
            features.extend((board_capability, board_feedback_capability, board_categories_capability,
                             board_answers_capability))
        else:
            skip(board_capability, "public profile helpers are unimportable.")
            skip(board_feedback_capability, "public profile helpers are unimportable.")
            skip(board_categories_capability, "public profile helpers are unimportable.")
            skip(board_answers_capability, "public profile helpers are unimportable.")
    except ImportError:
        skip("native-agent-board-v1", "agent board support is unimportable.")
        skip("native-agent-board-feedback-v1", "agent board support is unimportable.")
        skip("native-agent-board-goal-categories-v1", "agent board support is unimportable.")
        skip("native-agent-board-answers-v1", "agent board support is unimportable.")
    try:
        from .native_attachments import CAPABILITY as attachments_capability
        from .native_attachments import MEDIA_CAPABILITY as media_capability
        from .native_attachments import available as attachments_available
        if profile is not None and attachments_available():
            features.extend((attachments_capability, media_capability))
        else:
            skip(attachments_capability, "gateway media policy or profile helpers are unavailable.")
            skip(media_capability, "gateway media policy or profile helpers are unavailable.")
    except ImportError:
        skip("native-agent-attachments-v1", "native attachment support is unimportable.")
        skip("native-agent-media-v1", "native attachment support is unimportable.")
    # Files on Feed posts ride the attachment routes, so they need both.
    if "native-agent-board-v1" in features and "native-agent-attachments-v1" in features:
        features.append("native-agent-board-files-v1")
    else:
        skip("native-agent-board-files-v1", "the agent board or native attachments are unavailable.")
    from .host_restart import CAPABILITY as restart_capability, available as restart_available
    if restart_available():
        features.append(restart_capability)
    else:
        skip(restart_capability, "in-place restart needs a POSIX host.")
    from .people import CAPABILITY as people_capability, available as people_available
    if people_available():
        features.append(people_capability)
    else:
        skip(people_capability, "public profile helpers are unimportable.")
    # The app's note on each turn is how a chat says it draws these, so they ride with it.
    from .card_objects import CAPABILITY as card_objects_capability
    if people_available():
        features.append(card_objects_capability)
    else:
        skip(card_objects_capability, "public profile helpers are unimportable.")
    from .provider_usage import CAPABILITY as usage_capability, available as usage_available
    if usage_available():
        features.append(usage_capability)
    else:
        skip(usage_capability, "public profile helpers are unimportable.")
    from .usage_activity import CAPABILITY as activity_capability, available as activity_available
    if activity_available():
        features.append(activity_capability)
    else:
        skip(activity_capability, "public profile helpers are unimportable.")
    from .provider_sign_in import CAPABILITY as sign_in_capability, available as sign_in_available
    if sign_in_available():
        features.append(sign_in_capability)
    else:
        skip(sign_in_capability, "sign-ins need a POSIX terminal and public profile helpers.")
    try:
        from .workflow_api import (CAPABILITY as workflows_capability, EDIT_CAPABILITY as workflows_edit_capability,
                                   TRIGGER_CAPABILITY as workflows_trigger_capability,
                                   PARALLEL_CAPABILITY as workflows_parallel_capability,
                                   DELIVERY_CAPABILITY as workflows_delivery_capability,
                                   OUTCOMES_CAPABILITY as workflows_outcomes_capability,
                                   CODE_CAPABILITY as workflows_code_capability,
                                   probe as workflows_probe, triggers_available, code_available)
        reason = workflows_probe()
        if reason is None:
            features.extend((workflows_capability, workflows_edit_capability, workflows_parallel_capability,
                             workflows_delivery_capability, workflows_outcomes_capability))
            if triggers_available():
                features.append(workflows_trigger_capability)
            else:
                skip(workflows_trigger_capability, "this Hermes has no cron jobs.")
            if code_available():
                features.append(workflows_code_capability)
            else:
                skip(workflows_code_capability, "git isn't installed on this computer.")
        else:
            why = {
                "not_posix": "workflows need a POSIX host.",
                "chat_runner_missing": "this Hermes has no `chat -q` runner.",
                "profile_helpers_missing": "public profile helpers are unimportable.",
            }.get(reason, "the workflow store can't be opened.")
            skip(workflows_capability, why)
            skip(workflows_edit_capability, why)
            skip(workflows_parallel_capability, why)
            skip(workflows_delivery_capability, why)
            skip(workflows_outcomes_capability, why)
            skip(workflows_trigger_capability, why)
            skip(workflows_code_capability, why)
            if unavailable is not None:
                # A fixed code, so the app can say what to do (update Hermes, for example).
                unavailable[workflows_capability] = reason
    except ImportError:
        skip("native-workflows-v1", "workflow support is unimportable.")
        skip("native-workflows-edit-v1", "workflow support is unimportable.")
        skip("native-workflows-parallel-v1", "workflow support is unimportable.")
        skip("native-workflows-delivery-v1", "workflow support is unimportable.")
        skip("native-workflows-outcomes-v1", "workflow support is unimportable.")
        skip("native-workflows-trigger-v1", "workflow support is unimportable.")
        skip("native-workflows-code-v1", "workflow support is unimportable.")
    from .live_alerts import CAPABILITY as live_alerts_capability, available as live_alerts_available
    from .quiet_hours import CAPABILITY as quiet_capability, available as quiet_available
    # Both keep their data in the notification journal, so neither is listed while it can't be opened here.
    # An app that doesn't see instant alerts relies on pushes, so an unlisted capability costs nothing.
    journal = None
    if live_alerts_available() or quiet_available():
        journal = _journal_problem()
    if live_alerts_available():
        if journal is None:
            features.append(live_alerts_capability)
        else:
            skip(live_alerts_capability, f"the notification journal can't be opened ({journal}).")
            if unavailable is not None:
                unavailable[live_alerts_capability] = journal
    else:
        skip(live_alerts_capability, "the notification journal needs a POSIX host and Hermes' home helpers.")
    if quiet_available():
        if journal is None:
            features.append(quiet_capability)
        else:
            skip(quiet_capability, f"the notification journal can't be opened ({journal}).")
            if unavailable is not None:
                unavailable[quiet_capability] = journal
    else:
        skip(quiet_capability, "notifications need a POSIX host that can read time zones.")
    from .composio import CAPABILITY as composio_capability, available as composio_available
    if composio_available():
        features.append(composio_capability)
    else:
        skip(composio_capability, "Hermes' MCP config helpers are unimportable.")
    from .agent_talk import CAPABILITY as agent_talk_capability, available as agent_talk_available
    if agent_talk_available():
        features.append(agent_talk_capability)
    else:
        skip(agent_talk_capability, "public profile helpers are unimportable.")
    from .chat_activity import CAPABILITY as chat_activity_capability, available as chat_activity_available
    if chat_activity_available():
        features.append(chat_activity_capability)
    else:
        skip(chat_activity_capability, "Hermes' chat leases are unreadable here.")
    from .agents_activity import CAPABILITY as agents_activity_capability, available as agents_activity_available
    if agents_activity_available():
        features.append(agents_activity_capability)
    else:
        skip(agents_activity_capability, "public profile helpers are unimportable.")
    from .team import CAPABILITY as team_capability, available as team_available
    if team_available():
        features.append(team_capability)
    else:
        skip(team_capability, "Hermes' profile and config helpers are unimportable.")
    from .my_templates import CAPABILITY as my_templates_capability, available as my_templates_available
    if my_templates_available():
        features.append(my_templates_capability)
    else:
        skip(my_templates_capability, "saved templates need a POSIX host and Hermes' home helpers.")
    from .plugin_links import CAPABILITY as plugin_links_capability, available as plugin_links_available
    if plugin_links_available():
        features.append(plugin_links_capability)
    else:
        skip(plugin_links_capability, "shared plugins need a POSIX host and Hermes' profile helpers.")
    # A chat says it draws drafts in its people/speaking note, so Photo actions ride with it.
    from .image_drafts import CAPABILITY as image_drafts_capability, available as image_drafts_available
    if image_drafts_available():
        features.append(image_drafts_capability)
    else:
        skip(image_drafts_capability, "public profile helpers are unimportable.")
    try:
        from .host_telemetry import CAPABILITY as telemetry_capability, available as telemetry_available
    except ImportError:
        skip("native-host-telemetry-v1", "host telemetry support is unimportable.")
    else:
        if telemetry_available():
            features.append(telemetry_capability)
        else:
            skip(telemetry_capability, "host telemetry support is unavailable.")
    from .bot_chat import CAPABILITY as bot_chat_capability, available as bot_chat_available
    if bot_chat_available():
        features.append(bot_chat_capability)
    else:
        skip(bot_chat_capability, "this Hermes has no gateway client to make Bot Chats with.")
    from .voice_catalog import CAPABILITY as voice_catalog_capability, available as voice_catalog_available
    if voice_catalog_available():
        features.append(voice_catalog_capability)
    else:
        skip(voice_catalog_capability, "this Hermes has no plugin speech providers.")
    from .native_skills_import import CAPABILITY as skills_import_capability, available as skills_import_available
    if skills_import_available():
        features.append(skills_import_capability)
    else:
        skip(skills_import_capability, "Hermes' skill writers are unimportable.")
    from .vault_link import CAPABILITY as vault_link_capability, available as vault_link_available
    if vault_link_available():
        features.append(vault_link_capability)
    else:
        skip(vault_link_capability, "this Hermes has no credential vault.")
    # Gemini live voice rides the same voice routes and profile helpers.
    if "native-voice-v1" in features:
        features.append("native-voice-gemini-v1")
    else:
        skip("native-voice-gemini-v1", "live voice is unavailable on this host.")
    # Who is talking and where, in the voice offer: the same routes again.
    if "native-voice-v1" in features:
        features.append("native-voice-context-v1")
    else:
        skip("native-voice-context-v1", "live voice is unavailable on this host.")
    # Big files from the phone are staged in this process' home and handed to Hermes' file.attach.
    from .native_uploads import CAPABILITY as uploads_capability, available as uploads_available
    if uploads_available():
        features.append(uploads_capability)
    else:
        skip(uploads_capability, "the process home or POSIX file writes are unavailable.")
    from .marketplace import CAPABILITY as marketplace_capability, available as marketplace_available
    if marketplace_available():
        features.append(marketplace_capability)
    else:
        skip(marketplace_capability, "Hermes has no plugin catalog here.")
    from .core_files import CAPABILITY as core_files_capability, CHAT_CAPABILITY as core_files_chat_capability
    from .core_files import available as core_files_available
    if core_files_available():
        features.extend((core_files_capability, core_files_chat_capability))
    else:
        skip(core_files_capability, "Hermes' profile helpers are unimportable.")
        skip(core_files_chat_capability, "Hermes' profile helpers are unimportable.")
    from .app_state import CAPABILITY as app_state_capability, available as app_state_available
    if app_state_available():
        features.append(app_state_capability)
    else:
        skip(app_state_capability, "app state needs a POSIX host and Hermes' home helpers.")
    # A chat says it draws apps in its people/speaking note too (renders: html_app).
    from .html_apps import (
        CAPABILITY as html_apps_capability, PRODUCTS_CAPABILITY, available as html_apps_available,
    )
    if html_apps_available():
        features.extend((html_apps_capability, PRODUCTS_CAPABILITY))
    else:
        skip(html_apps_capability, "public profile helpers are unimportable.")
        skip(PRODUCTS_CAPABILITY, "public profile helpers are unimportable.")
    from .browser_previews import CAPABILITY as browser_previews_capability, available as browser_previews_available
    if browser_previews_available():
        features.append(browser_previews_capability)
    else:
        skip(browser_previews_capability, "public profile helpers are unimportable.")
    # Background work rides the agents' activity read (a count on each row) and a read of its own (Today).
    from .agents_background import CAPABILITY as background_capability, available as background_available
    from .agents_today import (
        CAPABILITY as today_capability, DETAIL_CAPABILITY as today_detail_capability, available as today_available,
    )
    if background_available():
        features.append(background_capability)
    else:
        skip(background_capability, "public profile helpers are unimportable.")
    if today_available():
        features.append(today_capability)
    else:
        skip(today_capability, "public profile helpers are unimportable.")
    if today_available():
        features.append(today_detail_capability)
    else:
        skip(today_detail_capability, "public profile helpers are unimportable.")
    # A relay to the computer's own VNC server: always possible, the status route says if a server answers.
    from .computer_screen import CAPABILITY as computer_screen_capability
    features.append(computer_screen_capability)
    # Uploads in 512 KiB pieces, for a proxy in front of Hermes that refuses 4 MiB requests.
    from .native_uploads import SMALL_PIECES_CAPABILITY
    if uploads_available():
        features.append(SMALL_PIECES_CAPABILITY)
    else:
        skip(SMALL_PIECES_CAPABILITY, "the process home or POSIX file writes are unavailable.")
    # Hermes 0.23's `message_agent`: the other agent's receipt, and its gateway's turn as it runs.
    from .agent_deliveries import CAPABILITY as deliveries_capability, available as deliveries_available
    if deliveries_available():
        features.append(deliveries_capability)
    else:
        skip(deliveries_capability, "public profile helpers are unimportable.")
    from .chat_live import CAPABILITY as chat_live_capability, available as chat_live_available
    if chat_live_available():
        features.append(chat_live_capability)
    else:
        skip(chat_live_capability, "this Hermes has no gateway owner forward.")
    # Spaces: live panels on the app's Today tab, kept up to date by a Hermes scheduled task.
    from .spaces import CAPABILITY as spaces_capability, available as spaces_available
    if spaces_available():
        features.append(spaces_capability)
    else:
        skip(spaces_capability, "this Hermes has no scheduled tasks here.")
    # A voice call continues its chat: the offer reads it, and `voice/transcript` saves what was said into it.
    from .voice_history import CAPABILITY as voice_history_capability, available as voice_history_available
    if "native-voice-v1" in features and voice_history_available():
        features.append(voice_history_capability)
    else:
        skip(voice_history_capability, "live voice or Hermes' session store is unavailable on this host.")
    # The computer's own goal categories: `board/list` names them, and `board/categories` changes them.
    from .goal_categories import CAPABILITY as goal_categories_capability, available as goal_categories_available
    if "native-agent-board-goal-categories-v1" in features and goal_categories_available():
        features.append(goal_categories_capability)
    else:
        skip(goal_categories_capability, "the agent board or a POSIX host is unavailable.")
    return profile, tuple(features)
