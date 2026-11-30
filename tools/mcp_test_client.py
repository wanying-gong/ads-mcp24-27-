"""Protocol assertions and owned-display allocation shared by acceptance tools."""

from pathlib import Path
import json


def invoke(pipe, name: str, arguments=None) -> dict:
    reply = pipe.request(
        "tools/call", {"name": name, "arguments": arguments or {}}, timeout=240
    )
    if "error" in reply:
        raise RuntimeError(str(reply["error"]))
    result = reply["result"]
    text = "".join(item.get("text", "") for item in result.get("content", []))
    if result.get("isError"):
        raise RuntimeError(text)
    return json.loads(text)


def unpack(reply: dict) -> dict:
    if "error" in reply:
        return {"rpc_error": reply["error"]}
    result = reply["result"]
    text = "".join(item.get("text", "") for item in result.get("content", []))
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = text
    return {"isError": bool(result.get("isError")), "payload": payload}


def free_display() -> str:
    for number in range(240, 300):
        if (
            not Path(f"/tmp/.X11-unix/X{number}").exists()
            and not Path(f"/tmp/.X{number}-lock").exists()
        ):
            return f":{number}"
    raise RuntimeError("No unused test display in the reserved range")
