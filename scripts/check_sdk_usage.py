"""Compare read-only usage windows with the app contract. No providers, CLIs or logins."""
from datetime import datetime, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

from hermes_sdk.models import AccountUsage, UsageWindow

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from loopdy_plugin import provider_usage as legacy


def compare():
    # The SDK supplies epoch seconds. Bighelp's current window formatter expects UTC datetimes.
    reset = datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc)
    old = SimpleNamespace(windows=[
        SimpleNamespace(label="Day", used_percent=33.333, reset_at=reset, detail=None),
        SimpleNamespace(label="Week", used_percent=4, reset_at=None, detail=None),
    ])
    sdk = AccountUsage(provider="opencode-go", title="OpenCode", fetched_at=reset.timestamp() - 3600,
                       plan="Go", windows=(UsageWindow("Day", 33.333, reset.timestamp()), UsageWindow("Week", 4),
                                           UsageWindow("Unknown"), UsageWindow("Model", 5, scope="model")))
    # Account percentages are distinct from a single model's limits. Model shares
    # also need their own representation. Never invent an account-level quota.
    account = [legacy.Window(w.label, w.used_percent,
                            datetime.fromtimestamp(w.reset_at, timezone.utc) if w.reset_at is not None else None,
                            w.detail or None)
               for w in sdk.windows if w.scope == "account" and w.used_percent is not None]

    def wire(windows):
        return legacy.Report("opencode", "OpenCode", plan="Go", windows=windows, via=("hermes",)).payload(True)

    assert wire(account) == wire(legacy._snapshot_windows(old))
    assert wire(account)["windows"][0]["resetsAt"] == "2026-08-24T08:30:00Z"
    assert wire(account)["windows"][0]["usedPercent"] == 33.33
    print("Two synthetic SDK account windows matched the app after UTC conversion")

    # This is a deliberately failing parity condition. The release compares two
    # account identities locally and formats reset credits using provider fields.
    codex = AccountUsage(provider="openai-codex", title="Codex", fetched_at=reset.timestamp())
    assert legacy._codex_from_hermes(codex) is None
    print("Gap confirmed. Standard SDK usage cannot establish CLI account equality or credit resets.")


if __name__ == "__main__":
    compare()
