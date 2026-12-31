"""Transport fixtures for scripts/check_upgrade.py --cli-release. Linux only.

The host CLI, copied update worker, Git commits, scanner, Doctor, installer and
stores are real. The only release service in this test is a local JSON file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def _fixture_http(directory):
    """Installed in the temporary interpreter only, including its detached worker."""
    from io import BytesIO
    import urllib.request
    from urllib.response import addinfourl

    root = Path(directory)
    os.environ.update(GIT_ALLOW_PROTOCOL="file", DO_NOT_TRACK="1", BIGHELP_TELEMETRY="0", UV_OFFLINE="1")
    if (root / "empty-index").is_dir():
        os.environ.update(UV_DEFAULT_INDEX=(root / "empty-index").as_uri(),
                          UV_FIND_LINKS=str(root / ".hermes/wheels"))

    def offline(event, args):
        if event in ("socket.connect", "socket.getaddrinfo"):
            raise OSError("No network in the release fixture")

    sys.addaudithook(offline)

    class Latest(urllib.request.BaseHandler):
        handler_order = 0

        def https_open(self, request):
            url = "https://api.github.com/repos/promptclickrun/bighelp-plugin/releases/latest"
            if request.full_url != url or request.get_method() != "GET":
                raise OSError("Unexpected URL in the release fixture")
            with (root / "requests").open("a") as log:
                print("latest", file=log)
            response = addinfourl(BytesIO((root / "latest.json").read_bytes()), {}, url, code=200)
            response.msg = "OK"
            return response

    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({}), Latest()))


def _fixture_git(executable, directory, source):
    """Advertise fixture branches as remote refs without writing a single tag."""
    root = Path(directory)
    local = (root / "mirror").as_uri()
    args = sys.argv[1:]
    os.environ["GIT_ALLOW_PROTOCOL"] = "file"
    if args[:2] == ["ls-remote", source]:
        ref = "refs/tags/" + json.loads((root / "latest.json").read_text())["tag_name"]
        if args[2:] != [ref, ref + "^{}"]:
            raise SystemExit("Unexpected ref lookup")
        branch = json.loads((root / "refs.json").read_text())[ref]
        listing = subprocess.check_output([executable, "ls-remote", local, branch], text=True)
        revision, actual = listing.split()
        if actual != branch:
            raise SystemExit("Missing branch in release fixture")
        with (root / "requests").open("a") as log:
            print(ref, file=log)
        print(revision, ref, sep="\t")
        return
    if "fetch" in args or "clone" in args:
        # Only transfer commands use the file mirror. An installed checkout
        # retains its original repository URL for the worker's ownership checks.
        args = ["-c", f"url.{local}.insteadOf={source}", "-c", f"url.{local}.insteadOf={source}.git", *args]
    os.execv(executable, [executable, *args])


def mirror_git(root, directory, source):
    """Give only the disposable test process a file-backed Git transport."""
    executable = shutil.which("git")
    assert executable
    hook = f"from runpy import run_path\nprobe = run_path({str(Path(__file__).resolve())!r})\n"
    shim = directory / "git"
    assert not shim.exists()
    shim.write_text(f"#!{sys.executable} -IS\n" + hook +
                    f"probe['_fixture_git']({executable!r}, {str(root)!r}, {source!r})\n")
    shim.chmod(0o700)


def _interpreter(root, host, source):
    """A throwaway venv delegates imports to the disposable host, even after env -i."""
    import sysconfig
    import venv

    env = root / "cli"
    venv.EnvBuilder(symlinks=True, with_pip=False).create(env)
    packages = Path(sysconfig.get_path("purelib")).resolve()
    site = env / packages.relative_to(Path(sys.prefix).resolve())
    hook = f"from runpy import run_path\nprobe = run_path({str(Path(__file__).resolve())!r})\n"
    (site / "host.pth").write_text(f"import site; site.addsitedir({str(packages)!r})\n")
    (site / "sitecustomize.py").write_text(hook + f"probe['_fixture_http']({str(root)!r})\n")
    mirror_git(root, env / "bin", source)
    os.environ.update(PATH=str(env / "bin") + os.pathsep + os.environ["PATH"], PYTHONPATH=str(host))
    return env / "bin/python"


def _terminal(data, operation):
    # The public CLI is the source of the result. Wait on the journal to avoid
    # repeatedly starting an entire CLI process while the update is being checked.
    deadline = time.monotonic() + 600
    last = None
    while time.monotonic() < deadline:
        record = json.loads((data / "journal.json").read_text())["operations"][operation]
        phase = record["phase"]
        if last != phase:
            print("Worker", phase, flush=True)
            last = phase
        if phase in {"blocked", "failed", "up_to_date", "installed_restart_required", "complete"}:
            return record
        time.sleep(0.3)
    raise TimeoutError(f"Worker did not finish. Last phase {last}")


def check_cli(home, host, source):
    from check_upgrade import BASE, SOURCE, check_floor, fixture, git, run
    import check_upgrade

    if sys.platform != "linux" or Path(f"/run/user/{os.getuid()}/systemd/private").exists():
        raise SystemExit("Use a disposable Linux container without a user service manager")
    root = home.parent
    tree = root / "mirror"
    check_floor(root)
    target, version = fixture(tree, source)
    # Only test a forward update. The version of the working tree is untouched.
    future = ".".join([*version.split(".")[:-1], str(int(version.split(".")[-1]) + 1)])
    git(tree, "switch", "-q", "-c", "incompatible")
    for file in ("plugin.yaml", "dashboard/manifest.json", "loopdy_plugin/version.py"):
        path = tree / file
        text = path.read_text()
        assert text.count(f'"{version}"') == 1
        if file == "plugin.yaml":
            assert "requires_hermes:" not in text
            text += '\nrequires_hermes: ">=99.0.0"\n'
        path.write_text(text.replace(f'"{version}"', f'"{future}"'))
    git(tree, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qam", "Incompatible release fixture")
    incompatible = git(tree, "rev-parse", "HEAD")
    # The worker intentionally redacts detailed errors. Confirm the reason on
    # exactly this immutable revision through a separate stock Doctor command.
    doctor = subprocess.run([sys.executable, "-m", "hermes_cli.main", "plugins", "doctor", tree, "--ci"],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    detail = next((line for line in (doctor.stdout + doctor.stderr).splitlines()
                   if "requires hermes >=99.0.0" in line), None)
    assert doctor.returncode == 1 and detail, doctor.stdout[-600:]
    print("Incompatible fixture", detail.strip(), flush=True)
    git(tree, "switch", "-q", "candidate")
    (root / "refs.json").write_text(json.dumps({
        f"refs/tags/v{future}": "refs/heads/incompatible",
        f"refs/tags/v{version}": "refs/heads/candidate",
    }))

    python = _interpreter(root, host, SOURCE)
    installed = home / "plugins/loopdy"
    data = home / "plugin-data/loopdy/plugin-update"
    metadata = home / "plugins/.install-metadata.json"

    def cli(*args):
        return run(python, "-m", "hermes_cli.main", *args)

    print("Installing 3.59.0 through the stock host CLI.", flush=True)
    output = cli("plugins", "install", SOURCE, "--ref", BASE, "--enable")
    assert (home / "config.yaml").is_file(), output[-1800:]
    assert git(installed, "rev-parse", "HEAD") == BASE
    assert git(installed, "remote", "get-url", "origin").removesuffix(".git") == SOURCE
    original = metadata.read_bytes()
    before = run(python, check_upgrade.__file__, "--populate")
    status = json.loads(cli("bighelp", "status"))
    assert [device["label"] for device in status["devices"]] == ["default"]
    worker = (installed / "loopdy_plugin/plugin_update_worker.py").read_bytes()
    for name, number, expected, revision in (
        ("prerelease", future, "failed", None),
        ("incompatible", future, "blocked", incompatible),
        ("compatible", version, "installed_restart_required", target),
    ):
        (root / "requests").write_text("")
        (root / "latest.json").write_text(json.dumps({
            "tag_name": f"v{number}", "draft": False, "prerelease": name == "prerelease",
        }))
        print("Offering", name, number, flush=True)
        started = json.loads(cli("bighelp", "update"))
        operation = started["operation_id"]
        record = _terminal(data, operation)
        result = json.loads(cli("bighelp", "update-status"))
        print(name, result["phase"], result["message"], flush=True)
        assert (data / "workers" / operation / "plugin_update_worker.py").read_bytes() == worker
        assert record["restart"] is False and not record["restart_requested_at"]
        requests = (root / "requests").read_text().splitlines()
        assert requests == (["latest", f"refs/tags/v{number}"] if revision else ["latest"]), requests
        assert result["phase"] == expected and result["operation_id"] == operation, result
        assert result["target_revision"] == revision and result["active_revision"] is None, result
        changed = name == "compatible"
        actual = target if changed else BASE
        assert result["installed_revision"] == git(installed, "rev-parse", "HEAD") == actual
        assert json.loads(metadata.read_text())["loopdy"]["revision"] == actual
        assert not git(installed, "status", "--porcelain", "--untracked-files=all")
        backup = data / "backups" / operation
        if changed:
            assert git(backup / "plugin", "rev-parse", "HEAD") == BASE
            assert (backup / ".install-metadata.json").read_bytes() == original
        else:
            assert not backup.exists() and metadata.read_bytes() == original
        current = cli("bighelp", "status")
        assert json.loads(current) == status and "endpoint-" not in current and '"second"' not in current
        assert run(python, check_upgrade.__file__, "--verify" if changed else "--read") == before
        print(name, "verified installed revision, prior data and working CLI.", flush=True)
    print("PASS. Released CLI and detached workers exercised all three local responses without restart.")
