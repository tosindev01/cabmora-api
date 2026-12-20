"""Built-in WebRTC signaling router for Cabmora Connect native audio & video calls.

Replaces Jitsi with zero third-party account requirements: peers connect over
WebSocket to `/api/v1/calls/ws/{room_id}` and exchange WebRTC SDP offers,
answers, ICE candidates, and call control events directly.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.core.config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/calls", tags=["calls-signaling"])

DEFAULT_ICE_SERVERS: list[dict] = [
    {"urls": "stun:stun.l.google.com:19302"},
    {"urls": "stun:stun1.l.google.com:19302"},
    {"urls": "stun:stun.cloudflare.com:3478"},
]


@router.get("/ice-servers")
async def get_ice_servers() -> dict:
    """Return STUN plus any configured TURN servers (e.g. Cloudflare Realtime TURN)."""
    servers = list(DEFAULT_ICE_SERVERS)
    raw = (get_settings().webrtc_ice_servers_json or "").strip()
    has_turn = False
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict) and item.get("urls"):
                        servers.append(item)
                        urls = item.get("urls")
                        url_list = urls if isinstance(urls, list) else [str(urls)]
                        if any(str(u).startswith(("turn:", "turns:")) for u in url_list):
                            has_turn = True
        except Exception:
            logger.warning("Invalid WEBRTC_ICE_SERVERS_JSON; using default STUN servers only.")
    return {"ice_servers": servers, "turn_configured": has_turn}


@dataclass
class _Peer:
    peer_id: str
    name: str
    mode: str
    ws: WebSocket


# In-memory room registry: room_id -> {peer_id -> _Peer}
_ROOMS: dict[str, dict[str, _Peer]] = {}


async def _safe_send(ws: WebSocket, payload: dict) -> None:
    try:
        await ws.send_text(json.dumps(payload))
    except Exception:
        pass


@router.websocket("/ws/{room_id}")
async def call_room_websocket(
    websocket: WebSocket,
    room_id: str,
    peer_id: str = Query(..., min_length=2, max_length=80),
    name: str = Query(default="Participant", max_length=120),
    mode: str = Query(default="audio", max_length=16),
) -> None:
    await websocket.accept()
    clean_room = room_id.strip()[:120]
    room = _ROOMS.setdefault(clean_room, {})

    existing_peers = [
        {"peer_id": p.peer_id, "name": p.name, "mode": p.mode}
        for p in room.values()
        if p.peer_id != peer_id
    ]
    peer = _Peer(peer_id=peer_id, name=name, mode=mode, ws=websocket)
    room[peer_id] = peer

    # Tell the newcomer who is already waiting in the room so it can initiate the WebRTC offer
    await _safe_send(
        websocket,
        {
            "type": "room-state",
            "room_id": clean_room,
            "peers": existing_peers,
        },
    )

    # Notify existing peers that a participant joined
    for other in list(room.values()):
        if other.peer_id != peer_id:
            await _safe_send(
                other.ws,
                {
                    "type": "peer-joined",
                    "peer_id": peer_id,
                    "name": name,
                    "mode": mode,
                },
            )

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            msg_type = msg.get("type")
            if msg_type == "ping":
                await _safe_send(websocket, {"type": "pong"})
                continue

            target_id = msg.get("target")
            relay = {
                **msg,
                "from": peer_id,
                "from_name": name,
            }
            if target_id and target_id in room:
                await _safe_send(room[target_id].ws, relay)
            else:
                for other in list(room.values()):
                    if other.peer_id != peer_id:
                        await _safe_send(other.ws, relay)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("[calls-ws] room %s peer %s closed: %s", clean_room, peer_id, exc)
    finally:
        current = _ROOMS.get(clean_room)
        if current and peer_id in current:
            del current[peer_id]
            for other in list(current.values()):
                await _safe_send(
                    other.ws,
                    {
                        "type": "peer-left",
                        "peer_id": peer_id,
                        "name": name,
                    },
                )
            if not current:
                _ROOMS.pop(clean_room, None)
