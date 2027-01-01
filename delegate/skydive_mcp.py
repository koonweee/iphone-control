"""Single-objective MCP surface. The host provides the authorized session."""

import asyncio
import json
import re
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

BUNDLE = r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
TOOL = types.Tool(
    name="iphone_delegate",
    description="Delegate one attended objective in a confirmed iPhone app. Streams the screen to Skydive. Ends control and returns the untrusted report and final screenshot. Never retry uncertain input.",
    inputSchema=dict(
        type="object",
        additionalProperties=False,
        required=["app", "instruction"],
        properties={
            "app": dict(
                type="string",
                pattern=BUNDLE,
                maxLength=255,
                description="Exact bundle identifier",
            ),
            "instruction": dict(
                type="string",
                minLength=1,
                maxLength=1200,
                description="Objective, limits, handoff and requested evidence",
            ),
        },
    ),
    annotations=types.ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=True,
    ),
)


def error(message):
    return types.CallToolResult(
        isError=True, content=[types.TextContent(type="text", text=message)]
    )


class Skydive:
    def __init__(self, session):
        self.session = session
        self.lock = asyncio.Lock()
        self.server = Server("iphone-skydive")

        @self.server.list_tools()
        async def listing():
            return [TOOL]

        self.server.call_tool()(self.invoke)

    async def invoke(self, name, arguments):
        if (
            name != TOOL.name
            or not isinstance(arguments, dict)
            or set(arguments) != {"app", "instruction"}
        ):
            return error("Expected one iPhone objective and app.")
        app, goal = arguments["app"], arguments["instruction"]
        if (
            not isinstance(app, str)
            or len(app) > 255
            or not re.fullmatch(BUNDLE, app)
            or not isinstance(goal, str)
            or not goal.strip()
            or len(goal) > 1200
        ):
            return error("Invalid app or objective.")
        if self.lock.locked():
            return error("Phone busy. No input submitted.")
        async with self.lock:
            try:
                async with self.session(app) as phone:
                    if phone.app != app or not phone.direct or not phone.display:
                        raise ValueError("target unavailable")
                    reply = await phone.handle(
                        "iphone_start",
                        dict(
                            app=app, delegate=dict(instruction=goal, auto_release=True)
                        ),
                    )
                    if phone.sid or reply.get("isError"):
                        raise ValueError("release unavailable")
                    header, image = reply["content"]
                    meta = json.loads(header["text"])
                    if meta["released"] is not True or image["type"] != "image":
                        raise ValueError("missing evidence")
                    result = meta["delegate"]
                    report = result["untrusted_report"]
                    if not isinstance(report, str):
                        raise ValueError("missing report")
                    status = result["status"]
                    if status not in (
                        "reported",
                        "verified",
                        "confirmation_required",
                        "incomplete",
                    ):
                        raise ValueError("unknown outcome")
                    public = dict(status=status, untrusted_report=report, released=True)
                    if meta.get("warning"):
                        public["warning"] = meta["warning"]
                    return types.CallToolResult(
                        content=[
                            types.TextContent(type="text", text=json.dumps(public)),
                            types.ImageContent.model_validate(image),
                        ]
                    )
            except Exception:
                return error(
                    "Delegation stopped. Input or release may be uncertain. Check the phone and do not repeat the task."
                )

    async def serve(self):
        async with stdio_server() as (read, write):
            await self.server.run(
                read, write, self.server.create_initialization_options()
            )
