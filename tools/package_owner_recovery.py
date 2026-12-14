"""Build a public, secret-free kit with exact accepted production bytes."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from deploy.release_candidate.bundle import export, verify

PRODUCTION = "c2428c8b301c61112b9bb93f98204fd9c4ffaa65"
TOOLS = ("Invoke-OwnerRelease.ps1", "Invoke-ManagedPostgres.ps1", "Test-ManagedPostgresBackup.ps1")

def git(*args):
    return subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", *args],
                          check=True, capture_output=True).stdout

def package(output):
    root = Path(output)
    if root.exists():
        raise FileExistsError("New output required")
    root.mkdir(parents=True)
    export(PRODUCTION, root / "source", "postgresql")
    for name in TOOLS:
        target = root / "owner-tools" / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(git("show", PRODUCTION + ":tools/" + name))
        assert target.read_bytes() == Path("tools", name).read_bytes(), "Accepted owner tool changed"
    root.joinpath("Restore-OwnerEnvironment.ps1").write_bytes(Path("tools/Restore-OwnerEnvironment.ps1").read_bytes())
    assert root.joinpath("Restore-OwnerEnvironment.ps1").read_bytes().startswith(b"\xef\xbb\xbf"), "PS5 needs UTF-8 BOM"
    root.joinpath("helpers").mkdir()
    shutil.copyfile("tools/owner_recovery/access_probe.py", root / "helpers/access_probe.py")
    shutil.copyfile("docs/OWNER_SECOND_LAPTOP.md", root / "README.md")
    shutil.copyfile("docs/MANAGER_PASSWORD_RECOVERY.md", root / "MANAGER-PASSWORD.md")
    root.joinpath("Start.cmd").write_bytes(
        b'@echo off\r\n"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" '
        b'-NoProfile -ExecutionPolicy Bypass -File "%~dp0Restore-OwnerEnvironment.ps1"\r\n'
        b'if errorlevel 1 (echo Recovery did not finish. Keep files and run Start.cmd again.)\r\npause\r\n')
    # Next-release context only. This is not a publishable release-info or permission to redeploy.
    context = dict(format="ksu-owner-recovery-context-v1", production_sha=PRODUCTION,
                   expected_production_sha=PRODUCTION, recovery_tools_sha=git("rev-parse", "HEAD").decode().strip(),
                   release_driver="Invoke-OwnerRelease.ps1", deploy_allowed=False)
    root.joinpath("next-release-context.json").write_text(json.dumps(context, indent=2) + "\n")
    files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(root.rglob("*")) if p.is_file()}
    manifest = dict(format="ksu-owner-recovery-v1", production_sha=PRODUCTION,
                    tools_sha=context["recovery_tools_sha"], files=files)
    root.joinpath("kit-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    assert verify(root / "source") == PRODUCTION
    assert len(files) > 60
    return manifest

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = package(args.output)
    print(json.dumps({"production_sha": result["production_sha"], "files": len(result["files"]),
                      "secrets_included": False, "production_modified": False}))
