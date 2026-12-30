"""Profile the pinned Hermes contracts, each in its own Python process.

Use the isolated test environment in AGENTS.md. With no arguments the full
compatibility suite runs. --base HEAD^1 scopes a local run to the tested merge.
--shadow compares that selection against all ten contracts before any CI skips.
"""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
ALL = ("runtime_compatibility", "plugin_update_installation", "room_activity", "native_voice", "native_api",
       "host_restart", "provider_sign_in", "adapter", "registration", "host_telemetry")
FIXED = {"runtime_compatibility", "plugin_update_installation", "registration", "native_api",
         "provider_sign_in", "host_telemetry"}
# Only reviewed leaves can narrow a run. Native routing, authorization, packaging,
# hooks, provider selection and the compatibility harness itself always expand to all.
LEAVES = {
    "native_voice": {"native_voice"},
    "live_voice_provider": {"native_voice"},
    "voice_brief": {"native_voice"},
    "room_activity": {"room_activity", "adapter"},
    "room_activity_api": {"room_activity", "adapter"},
    "host_restart": {"host_restart"},
}
CONTRACTS = {pattern.format(name): suites for name, suites in LEAVES.items()
             for pattern in ("loopdy_plugin/{}.py", "tests/test_{}.py")}


def select(changes):
    affected = set()
    for status, path in changes:
        if status not in ("M", "A"):
            return ALL
        if path.startswith("docs/") and path.endswith(".md"):
            continue
        if path not in CONTRACTS:
            return ALL
        affected.update(CONTRACTS[path])
    return tuple(name for name in ALL if name in affected | FIXED) if affected else ALL


def diff(base):
    if not base:
        return []
    try:
        data = subprocess.check_output(
            ["git", "diff", "--no-renames", "--name-status", "-z", "--end-of-options", base, "HEAD", "--"],
            cwd=ROOT, text=True)
    except (OSError, subprocess.CalledProcessError, UnicodeError):
        return []
    fields = data.split("\0")
    if fields.pop() or len(fields) % 2:
        return []
    return list(zip(fields[::2], fields[1::2]))


def count_tests(code, text):
    match = re.search(r"^Ran ([1-9][0-9]*) tests? in ", text, re.MULTILINE)
    skipped = re.search(r"skipped=(\d+)", text)
    if code or not match or (skipped and int(skipped[1]) >= int(match[1])):
        raise RuntimeError("Failed or empty compatibility suite")
    return int(match[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base")
    parser.add_argument("--shadow", action="store_true")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    selected = select(diff(args.base))
    reason = "full (manual, shared or unknown inputs)" if selected == ALL else "affected leaves and fixed runtime contracts"
    print(f"{reason}: {', '.join(selected)}", flush=True)
    if args.plan:
        return
    if not os.environ.get("HERMES_HOME"):
        parser.error("Set HERMES_HOME to a separate test home first")
    for name in ALL if args.shadow else selected:
        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", f"test_{name}.py", "-v"],
            cwd=ROOT, env=dict(os.environ, BIGHELP_TELEMETRY="0", HERMES_DISABLE_LAZY_INSTALLS="1"),
            stderr=subprocess.PIPE, text=True)
        sys.stderr.write(result.stderr)
        label = "selected" if name in selected else "outside proposal"
        try:
            count = count_tests(result.returncode, result.stderr)
        except RuntimeError as exc:
            raise RuntimeError(f"{name} ({label}): {exc}") from exc
        print(f"{name} · {label} · {count} discovered · {time.monotonic() - started:.2f}s including startup", flush=True)


if __name__ == "__main__":
    main()
