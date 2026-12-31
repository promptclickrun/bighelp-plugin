"""Compile the app's Settings update and refresh methods and check their response to synthetic manager replies.

Use only a trusted app checkout. A failed safety check exits nonzero, including on the shipped
build. This fixture has no socket or installer and cannot confirm a running dashboard or gateway.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import tempfile


SHIPPED = "dd88b821f43262b464d44f586ab4d422d46a0f5a"


def swift_source(app: Path, revision: str | None) -> str:
    def read(name):
        path = f"Bighelp/{name}.swift"
        if revision is None:
            return (app / path).read_text()
        return subprocess.check_output(["git", "-C", app, "show", f"{revision}:{path}"], text=True, timeout=30)

    def section(source, start, end):
        offset = source.index(start)
        return source[offset:source.index(end, offset)]

    setup = read("Hosts/HostNotificationSetup")
    update = read("Hosts/HostPluginUpdate")
    latest = read("Hosts/PluginLatestRelease")
    # Keep the method bodies intact. Supply just the observable properties and services they touch.
    return "\n".join([
        read("Workspace/BighelpJSONValue"),
        section(setup, "struct HostPluginPin:", "@MainActor\n@Observable\nfinal class HostNotificationSetupModel"),
        section(latest, "struct PluginRelease:", "@MainActor\nprotocol PluginReleaseResolving:"),
        FIXTURE,
        section(update, "    enum State:", "    let hostID:"),
        section(update, "    var isWorking:", "    /// The model for a computer"),
        section(update, "    private func ownCheck(", "    /// Restarts the messaging gateway"),
        section(update, "    private func refresh(", "    /// Waits for the restarted process"),
        section(update, "    private func fail(", "\n}"),
        CASES,
    ])


FIXTURE = """
enum DirectHermesError: Error { case invalidResponse }
enum WorkspaceClientError: Error {
    enum Reason { case pluginRequired }
    case unavailable(Reason)
}
@MainActor final class Registry {
    struct Host { let id = UUID(); let isOpenClaw = false }
    let hosts = [Host]()
    func workspace(for host: Host) -> DirectHermesWorkspaceStore { fatalError() }
    var held = false
    func beginPluginManagement(hostID: UUID) -> UUID? {
        precondition(!held)
        held = true
        return UUID()
    }
    func endPluginManagement(hostID: UUID, owner: UUID) { held = false }
}
@MainActor final class DirectHermesWorkspaceStore {
    var response: BighelpJSONValue = .null
    var calls = [String]()
    var lostReply = false
    let isConnected = true
    func reconnect() async { fatalError() }
    func managePlugins(_ params: [String: BighelpJSONValue]) async throws -> BighelpJSONValue {
        guard let action = params["action"]?.string else { fatalError() }
        calls.append(action)
        if action == "install" {
            precondition(params["force"] == .boolean(true) && params["enable"] == .boolean(true))
            precondition(params["ref"] == .string(String(repeating: "a", count: 40)))
            if lostReply { throw DirectHermesError.invalidResponse }
            return .null
        }
        precondition(action == "list")
        return response
    }
}
enum DirectHermesNativePluginClient { static let hostRestartFeature = "restart" }
@MainActor final class SettingsProbe {
    let hostID = UUID()
    var registry: Registry? = Registry()
    var release: PluginRelease?
    var unconfirmedRelease: PluginRelease?
    var advertised: PluginRelease?
    var releases: SettingsProbe { self }
    var plugin: SettingsProbe { self }
    var pluginVersion = "3.59.0"
    var runtimeID: String?
    var isLoaded = true
    let features = ["restart"]
    func loadContext(force: Bool) async throws -> SettingsProbe { self }
    func latest(refresh: Bool) async throws -> PluginRelease { (advertised ?? release)! }
    var latestVersion: String? { release?.version }
    var state: State = .updateAvailable
    var installedVersion: String?
    var runningVersion: String?
    var message: String?
    var canRestartHost = true
    let workspace = DirectHermesWorkspaceStore()
    func currentConnection() -> SettingsProbe? { self }
    static func notLoadedMessage(installed: String?) -> String { fatalError() }
    static func restartOnComputerMessage(installed: String?, running: String?) -> String { fatalError() }
"""


CASES = """
}
@main struct Run {
    @MainActor static func main() async throws {
        let expected = String(repeating: "a", count: 40), other = String(repeating: "b", count: 40)
        let pin = try HostPluginPin(revision: expected)
        let matrix: [(String, String?, String?, String, Bool)] = [
            ("exact", expected, "3.60.0", "enabled", true),
            ("missing-version", expected, nil, "enabled", false),
            ("empty-version", expected, "", "enabled", false),
            ("null-version", expected, nil, "enabled", false),
            ("old", other, "3.59.0", "enabled", false),
            ("no-row", nil, nil, "enabled", false),
            ("duplicate", expected, "3.60.0", "enabled", false),
            ("missing-version-wrong-sha", other, nil, "enabled", false),
            ("different-sha", other, "3.60.0", "enabled", false),
            ("disabled", expected, "3.60.0", "disabled", false),
            ("not-enabled", expected, "3.60.0", "not enabled", false),
            ("old-with-exact-sha", expected, "3.59.0", "enabled", false),
            ("newer-with-exact-sha", expected, "3.61.0", "enabled", false),
            ("malformed-version", expected, "garbage", "enabled", false),
            ("other-newer", other, "3.61.0", "enabled", false),
            ("no-sha", nil, "3.60.0", "enabled", false)
        ]
        var checks = 0, failures = 0
        func record(_ passed: Bool, _ test: String) {
            checks += 1
            if !passed { failures += 1 }
            print(passed ? "PASS" : "FAIL", test)
        }
        for lost in [true, false] {
            for (name, sha, version, status, shouldConfirm) in matrix {
                let model = SettingsProbe()
                model.release = PluginRelease(version: "3.60.0", pin: pin, notes: "")
                model.workspace.lostReply = lost
                var row: [String: BighelpJSONValue] = [
                    "name": .string("loopdy"), "key": .string("loopdy"), "status": .string(status)
                ]
                if let version { row["version"] = .string(version) }
                if name == "null-version" { row["version"] = .null }
                if let sha { row["pinned_sha"] = .string(sha) }
                let count = name == "no-row" ? 0 : name == "duplicate" ? 2 : 1
                model.workspace.response = .object(["plugins": .array(Array(repeating: .object(row), count: count))])
                let result = await model.update()
                let passed = result == shouldConfirm && model.state == (shouldConfirm ? .restartNeeded : .failed)
                    && model.workspace.calls == ["install", "list"] && model.registry?.held == false
                let test = (lost ? "throw " : "reply ") + name
                record(passed, test + " update " + String(describing: model.state))
                let rechecked: SettingsProbe.State = switch name {
                case "exact": .restartNeeded
                case "old": .updateAvailable
                case "no-row": .notInstalled
                default: .failed
                }
                await model.check()
                record(model.state == rechecked && model.workspace.calls == ["install", "list", "list"],
                       test + " check " + String(describing: model.state))
                model.pluginVersion = "3.60.0"
                await model.reload()
                let reloaded: SettingsProbe.State = shouldConfirm ? .upToDate : rechecked
                record(model.state == reloaded && model.workspace.calls == ["install", "list", "list", "list"],
                       test + " reload " + String(describing: model.state))
                model.workspace.response = .object(["plugins": .array([.object([
                    "name": .string("loopdy"), "key": .string("loopdy"), "status": .string("enabled"),
                    "version": .string("3.60.0"), "pinned_sha": .string(expected)
                ])])])
                if name == "old" {
                    let retried = await model.update()
                    record(retried && model.workspace.calls.suffix(2) == ["install", "list"], test + " retry")
                }
                await model.check()
                record(model.state == .upToDate, test + " confirmed")
            }
        }
        let model = SettingsProbe()
        model.release = PluginRelease(version: "3.60.0", pin: pin, notes: "")
        func serve(_ version: String, _ sha: String?) {
            var row: [String: BighelpJSONValue] = [
                "name": .string("loopdy"), "key": .string("loopdy"), "status": .string("enabled"),
                "version": .string(version)
            ]
            if let sha { row["pinned_sha"] = .string(sha) }
            model.workspace.response = .object(["plugins": .array([.object(row)])])
        }
        serve("3.60.0", nil)
        await model.check()
        record(model.state == .restartNeeded, "local install with no previous request")
        serve("3.59.0", other)
        await model.check()
        serve("3.60.0", other)
        _ = await model.update()
        await model.checkIfNeeded()
        record(model.state == .failed, "automatic recheck retains failure")
        let next = try HostPluginPin(revision: String(repeating: "c", count: 40))
        model.advertised = PluginRelease(version: "3.61.0", pin: next, notes: "")
        await model.check()
        record(model.state == .updateAvailable, "newer release offered")
        serve("3.61.0", other)
        await model.check()
        record(model.state == .failed, "newer release still unverified")
        serve("3.61.0", next.revision)
        await model.check()
        record(model.state == .restartNeeded, "verified newer release")
        serve("3.61.0", nil)
        model.pluginVersion = "3.61.0"
        await model.check()
        record(model.state == .upToDate, "local install after confirmed recovery")
        print(checks, "checks,", failures, "failures")
        if failures != 0 { exit(1) }
    }
}
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    version = parser.add_mutually_exclusive_group()
    version.add_argument("--app-revision", default=SHIPPED)
    version.add_argument("--worktree", action="store_true", help="Read the trusted checkout including local changes")
    args = parser.parse_args()
    app = args.app.resolve()
    revision = None if args.worktree else subprocess.check_output(
        ["git", "-C", app, "rev-parse", "--verify", "--end-of-options", args.app_revision + "^{commit}"],
        text=True, timeout=30).strip()
    print("App", revision or "worktree", flush=True)
    with tempfile.TemporaryDirectory(prefix="bighelp-settings-") as directory:
        root = Path(directory).resolve()
        path, executable = root / "Settings.swift", root / "probe"
        path.write_text(swift_source(app, revision))
        env = dict(PATH=os.environ["PATH"], HOME=directory, TMPDIR=directory)
        subprocess.run(["swiftc", "-parse-as-library", "-module-cache-path", root / "swift-cache",
                        path, "-o", executable], check=True, timeout=120, env=env, cwd=root)
        result = subprocess.run([executable], timeout=30, env=env, cwd=root)
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
