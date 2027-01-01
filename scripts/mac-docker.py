"""Manage the existing Mac launch agent and one loopback Docker relay."""

import json
import os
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
            str(root / "compose.yaml"),
            *args,
        ],
        env=env,
        check=True,
    )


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


if __name__ == "__main__":
    if sys.argv[1:] == ["status"]:
        compose("ps")
    elif sys.argv[1:] == ["restart"]:
        compose("restart", "relay")
    elif sys.argv[1:] == ["apply"]:
        compose("up", "--no-build", "--wait", "--wait-timeout", "45", "-d")
    else:
        sys.exit("Use status, restart or apply")
    check()
