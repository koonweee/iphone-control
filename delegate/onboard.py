"""Run interactively in the relay container. Never put the invitation in logs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time
from urllib.parse import urlsplit
from renew import save


def invite(directory, url):
    u = urlsplit(url)
    if (u.scheme != "https" or not u.hostname or u.username is not None
            or u.path != "/mcp" or u.query or u.fragment):
        raise ValueError("Expected an HTTPS MCP endpoint")
    secret = secrets.token_hex(32)
    save(directory / "invite.json", {
        "digest": hashlib.sha256(secret.encode()).hexdigest(),
        "expires": int(time.time()) + 300,
    })
    return f"https://{u.netloc}/control-event#{secret}"


def main():
    import qrcode
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["init", "pair"])
    parser.add_argument("--png", action="store_true", help="Write a private PNG to stdout")
    args = parser.parse_args()
    root = Path.home()
    if root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid():
        sys.exit("Require an owner-only credentials directory")
    key = root / "runner-device"
    if args.operation == "init":
        with key.open("x") as f:
            f.write(secrets.token_hex(32))
        return
    if not key.is_file() or (root / "paired").exists():
        sys.exit("Initialize a fresh unpaired relay first")
    if not args.png and not sys.stdout.isatty():
        sys.exit("Use an interactive terminal or --png")
    qr = qrcode.QRCode(border=4, box_size=7)
    qr.add_data(invite(root, os.environ["MCP_URL"]))
    qr.make()
    if args.png:
        from qrcode.image.pure import PyPNGImage
        qr.make_image(image_factory=PyPNGImage).save(sys.stdout.buffer)
    else:
        print("Scan in iPhone Control within five minutes. Keep this QR private.")
        qr.print_ascii(tty=True)


if __name__ == "__main__":
    main()
