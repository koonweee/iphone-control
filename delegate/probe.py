"""Synthetic CLI check for the pinned client."""
import asyncio
import secrets
import json
from PIL import Image, ImageDraw, ImageFont
from lab_worker import offer, run
from worker import credential


class Card:
    def __init__(self):
        self.code = f"{secrets.randbelow(1_000_000):06d}"
        self.image = Image.new("RGB", (540, 960), "white")
        ImageDraw.Draw(self.image).text(
            (270, 480),
            self.code,
            fill="black",
            font=ImageFont.load_default(110),
            anchor="mm",
        )


async def probe():
    if not credential():
        return {"status": "login_required"}
    card = Card()
    result = await run(
        offer(),
        card,
        "Read the six digits. Reply with just the digits using text1.",
        verify=lambda text: text == card.code,
    )
    verified = result["status"] == "verified" and result["report"] == card.code
    return {
        "status": "verified" if verified else "unverified",
        "actions": result["actions"],
    }


if __name__ == "__main__":
    try:
        result = asyncio.run(probe())
    except Exception as exc:
        result = {
            "status": "failed",
            "error": type(exc).__name__,
            "http": getattr(exc, "status", None),
        }
    print(json.dumps(result))
    raise SystemExit(0 if result["status"] == "verified" else 1)
