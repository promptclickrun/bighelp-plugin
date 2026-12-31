"""Child of openclaw_probe.py. Render the same fixtures in each isolated worker venv."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
REQUEST = "a" * 32


def cases():
    vectors = FIXTURES / "generative_ui_v2"
    manifest = json.loads((vectors / "manifest.json").read_text())
    for item in manifest["fixtures"]:
        yield item["component"], json.loads((vectors / item["file"]).read_text()), item["accepted"]

    simple = {
        "summary": {"body": "Hello"}, "list": {"items": ["one"]},
        "timeline": {"steps": ["two"]}, "metrics": {"metrics": {"steps": 21}},
    }
    for component, fields in simple.items():
        yield component, {"schema": "bighelp.generative_ui", "version": 1, "component": component,
                          "title": "Local", **fields}, True

    interactive = {
        "checklist": {"items": [{"id": "one", "label": "First", "completed": False}]},
        "selection": {"mode": "single", "submit_label": "Select", "options": [
            {"id": "one", "label": "First", "stage_text": "First", "enabled": True}]},
        "automation": {"job_id": "sample", "profile": "personal", "state": "paused", "schedule": "Daily",
                       "delivery": "local", "prompt": "Nothing", "operations": []},
    }
    provenance = json.loads((vectors / "valid-weather.json").read_text())["provenance"]
    for component, data in interactive.items():
        yield component, {"schema": "bighelp.generative_ui", "version": 2, "component": component,
                          "title": "Local", "data": data, "provenance": provenance}, True
    yield "card", json.loads((FIXTURES / "loopdy_card_v1/static-metrics.json").read_text()), True


def main(app, library):
    sys.path[:0] = [str(app / "openclaw/companion"), str(library)]
    from loopdy_plugin import host_telemetry, tools
    from loopdy_plugin.store import BighelpStore
    from registry import Registry

    host_telemetry.mute_process()
    with tempfile.TemporaryDirectory() as directory:
        store = BighelpStore(Path(directory) / "cards.sqlite3")
        registry = Registry("personal", store)
        # Bind the public factories to a fixed clock and request ID for exact comparisons.
        tools.register(registry, store=store, profile="personal", request_id_factory=lambda: REQUEST,
                       now=lambda: datetime(2026, 8, 22, tzinfo=timezone.utc))
        for component, payload, accepted in cases():
            result = registry.invoke("bighelp_render_" + component, payload, "stored-session", "turn1", "call1")
            value = json.loads(result)
            if accepted:
                if not value.get("display_markdown", "").startswith("```loopdy-card\n") or "card" in value:
                    raise ValueError("Missing or duplicated card for " + component)
            elif "error" not in value or "display_markdown" in value:
                raise ValueError("Expected a refusal for " + component)
            print(json.dumps([component, result]))
        result = registry.invoke("bighelp_await_form_response", {"request_id": REQUEST}, "wrong-session",
                                 "turn1", "call1")
        if json.loads(result).get("code") != "owner_mismatch":
            raise ValueError("Form owner check failed")
        print(result)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
