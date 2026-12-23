"""Tests for the WebSocket client against a fake SimpleX CLI. Home Assistant is not needed.

Run: uv run --no-project --with pytest --with aiohttp python -m pytest tests
"""
import asyncio
import importlib.util
import json
from pathlib import Path

import pytest
from aiohttp import web

_PATH = Path(__file__).parents[1] / "custom_components" / "simplex" / "websocket_client.py"
_spec = importlib.util.spec_from_file_location("websocket_client", _PATH)
wc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wc)


def connected(contact_id: int) -> dict:
    return {"resp": {"type": "contactConnected", "contact": {"contactId": contact_id}}}


async def with_cli(test, on_command):
    """Run test(client, ws_of_the_server) with a client connected to a fake CLI."""
    server_ws = asyncio.get_running_loop().create_future()

    async def handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        server_ws.set_result(ws)
        async for msg in ws:
            await on_command(ws, json.loads(msg.data))
        return ws

    app = web.Application()
    app.router.add_get("/", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    client = wc.SimplexWsClient(f"ws://127.0.0.1:{port}/", asyncio.get_running_loop())
    await client.connect()
    try:
        await test(client, await server_ws)
    finally:
        await client.close()
        await runner.cleanup()


async def _settle(condition):
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def test_new_alias_does_not_get_the_chat_of_an_earlier_contact():
    async def on_command(ws, cmd):
        await ws.send_json({"corrId": cmd["corrId"], "resp": {"type": "sentInvitation"}})
        await ws.send_json(connected(2))

    async def scenario(client, ws):
        await ws.send_json(connected(1))  # somebody else, connected before
        await _settle(lambda: client._events.qsize() == 1)
        result = await client.accept_invite_link("https://simplex.chat/contact#/?v=1", timeout=5)
        assert result["chat_ref"] == "@2"

    asyncio.run(with_cli(scenario, on_command))


def test_an_event_that_beats_the_command_response_still_counts():
    async def on_command(ws, cmd):
        await ws.send_json(connected(7))
        await ws.send_json({"corrId": cmd["corrId"], "resp": {"type": "sentInvitation"}})

    async def scenario(client, ws):
        result = await client.accept_invite_link("https://simplex.chat/contact#/?v=1", timeout=5)
        assert result["chat_ref"] == "@7"

    asyncio.run(with_cli(scenario, on_command))


def test_unread_events_do_not_pile_up():
    async def scenario(client, ws):
        for i in range(wc.EVENT_BUFFER_SIZE + 50):
            await ws.send_json({"resp": {"type": "newChatItems", "n": i}})
        await _settle(lambda: client._events.full() and client._events._queue[-1]["resp"]["n"] == wc.EVENT_BUFFER_SIZE + 49)
        assert client._events.qsize() == wc.EVENT_BUFFER_SIZE
        assert client._events.get_nowait()["resp"]["n"] == 50  # the oldest were dropped

    async def on_command(ws, cmd):
        pass

    asyncio.run(with_cli(scenario, on_command))


@pytest.mark.parametrize("link,ok", [
    ("https://simplex.chat/contact#/?v=2-7&smp=x", True),
    ("https://smp15.simplex.im/a#abc", True),
    ("https://smp.example.org/i#id/key", True),
    ("https://smp.example.org/g#abc", True),
    ("simplex:/contact#/?v=2-7", True),
    ("https://example.org/page#section", False),
    ("https://simplex.chat/contact", False),
    ("hello", False),
])
def test_invite_link_check(link, ok):
    assert wc.is_invite_link(link) is ok
