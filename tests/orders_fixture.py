"""Synthetic model only. Read the real WSS video in the isolated Orders lab."""

import asyncio
import io
import json
import os
import subprocess
from pathlib import Path

from phone import Video, serve

trace = Path("/credentials/fixture.log")


def record(kind, value):
    with trace.open("a") as out:
        print(kind, value, file=out)


def ocr(image):
    buf = io.BytesIO()
    image = image.convert("L").point(lambda p: 255 if p > 195 else 0)
    image.resize((image.width * 3, image.height * 3)).save(buf, format="PNG")
    rows = (
        subprocess.check_output(
            ["tesseract", "stdin", "stdout", "--psm", "6", "tsv"],
            input=buf.getvalue(),
            env={"OMP_THREAD_LIMIT": "1"},
        )
        .decode()
        .splitlines()
    )
    return [
        (fields[-1], round((int(fields[7]) + int(fields[9]) / 2) / 2.85))
        for line in rows[1:]
        if (fields := line.split("\t"))[-1].strip()
    ]


async def run():
    fault = trace.with_name("fault")
    mode = fault.read_text().strip() if fault.exists() else ""
    if not mode.startswith("help-"):
        fault.unlink(missing_ok=True)
    if mode == "exit":
        os._exit(9)
    if mode == "bad":
        print("bad", flush=True)
        return
    if mode == "timeout":
        await asyncio.sleep(12)
    print("ready", flush=True)
    cfg = json.loads(input())
    await asyncio.to_thread(record, "process", os.getpid())
    video = Video()
    async with video.open(cfg):

        async def read():
            await asyncio.sleep(1)
            video.check()
            seq, _, image = video.latest
            words = await asyncio.to_thread(ocr, image)
            await asyncio.to_thread(record, "frame", seq)
            return words

        async def step(**action):
            video.check()
            print(json.dumps(dict(action=action, revision=cfg["revision"], **video.binding)), flush=True)
            assert json.loads(await asyncio.to_thread(input))["outcome"] == "executed"

        if mode.startswith("help-"):
            assert video.binding["stream"] == cfg["stream"] and cfg["used"] == 0
            if cfg["handoffs"] < 2:
                instruction = "Please sign in to the test store." if not cfg["handoffs"] else ""
                print(
                    json.dumps(dict(status="assistance", help=instruction, revision=cfg["revision"], **video.binding)),
                    flush=True,
                )
                return
            assert cfg["previous_help"] == "User input required."
            await step(type="tap", x=860, y=91)
            print(
                json.dumps(dict(report="resumed", status="reported", revision=cfg["revision"], **video.binding)),
                flush=True,
            )
            return

        assert "names" not in cfg
        await asyncio.to_thread(record, "open", "store")
        for _ in range(200):
            if trace.with_name("store-ready").exists():
                break
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("Simulator did not open the store")
        words = await read()
        y = next(y for word, y in words if "Orders" in word)
        await step(type="tap", x=865, y=y)
        if mode == "crash":
            os._exit(10)
        for _ in range(8):
            words = await read()
            y = next(
                (
                    y
                    for word, y in words
                    if "Sage" in word
                    and any("750" in w and abs(row - y) < 10 for w, row in words)
                    and 130 < y < 965
                ),
                None,
            )
            if y:
                await step(type="tap", x=500, y=y)
                break
            assert any("Order" in w or "order" in w for w, _ in words)
            await step(type="drag", x=510, y=800, to_x=510, to_y=255)
        text = " ".join(w for w, _ in await read())
        assert all(s in text for s in ("8404", "Sage", "750", "Delivered", "54.80"))
        print(
            json.dumps(dict(status="reported", report=text, revision=cfg["revision"], **video.binding)),
            flush=True,
        )


if __name__ == "__main__":
    serve(run)
