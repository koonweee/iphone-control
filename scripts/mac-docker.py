"""Manage the existing Mac launch agent and one loopback Docker relay."""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

os.umask(0o077)
root = Path(__file__).resolve().parents[1]
config = json.loads((root / "secrets/deployment.json").read_text())
support = Path.home() / "Library/Application Support"
app = support / config["app_dir"]
data = support / config["project"]
credentials = data / "credentials"
marker = app / "docker"
launcher = app / "scripts/tunnel-lab.py"
backup = data / "native-launcher.py"
domain = f"gui/{os.getuid()}"
label = config["label"]
job = domain + "/" + label
plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")


def compose(*args):
    env = dict(
        os.environ,
        RELAY_PROJECT=config["project"],
        RELAY_IMAGE=config["image"],
        AUTH0_ISSUER=config["issuer"],
        MCP_URL=config["resource"],
        CONTROL_APP=str(app),
        CONTROL_DATA=str(data),
        RELAY_UID=str(os.getuid()),
        RELAY_GID=str(os.getgid()),
        OWNER_HASH=(app / "secrets/owner.sha256").read_text().strip(),
    )
    subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            config["project"],
            "-f",
            str(data / "compose.mac.yaml"),
            *args,
        ],
        env=env,
        check=True,
    )


def unload():
    subprocess.run(
        ["launchctl", "bootout", job], check=False, stderr=subprocess.DEVNULL
    )
    for _ in range(100):
        if subprocess.run(
            ["launchctl", "print", job], capture_output=True, check=False
        ).returncode:
            return
        time.sleep(0.2)
    sys.exit("Mac agent still running")


def check():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(60):
        try:
            for path in ["18775/health", "18776/readyz", "18777/ready"]:
                with opener.open("http://127.0.0.1:" + path, timeout=2) as r:
                    if r.status != 200:
                        raise OSError("Not ready")
            print("Mac relay and both tunnels ready")
            return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("Mac readiness failed")


def start():
    subprocess.run(["launchctl", "bootstrap", domain, str(plist)], check=True)
    check()


def restore():
    if not backup.is_file():
        sys.exit("No native launcher backup")
    unload()
    compose("down")
    marker.unlink(missing_ok=True)
    shutil.copy2(backup, launcher)
    start()


def switch():
    if (
        marker.exists()
        or not (app / "outbound").is_file()
        or (app / "transport").read_text().strip() != "both"
    ):
        sys.exit("Expected the native outbound Mac service with both connectors")
    if not (credentials / "skydive.json").is_file():
        sys.exit("Provision the dedicated rotating grant first")
    shutil.copy2(root / "compose.mac.yaml", data / "compose.mac.yaml")
    compose("config", "--quiet")
    shutil.copy2(launcher, backup)
    unload()
    try:
        shutil.copy2(root / "secrets/deployment.json", app / "secrets/deployment.json")
        shutil.copy2(root / "scripts/tunnel-lab.py", launcher)
        marker.write_text("1")
        compose("up", "--no-build", "--wait", "--wait-timeout", "45", "-d")
        start()
    except BaseException:
        restore()
        raise


if __name__ == "__main__":
    if sys.argv[1:] == ["switch"]:
        switch()
    elif sys.argv[1:] == ["rollback"] and marker.is_file():
        restore()
    elif sys.argv[1:] == ["status"]:
        if marker.is_file():
            compose("ps")
        check()
    elif sys.argv[1:] == ["restart"] and marker.is_file():
        compose("restart", "relay")
        check()
    else:
        sys.exit("Use switch, status, restart or rollback")
