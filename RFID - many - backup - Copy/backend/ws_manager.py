import asyncio
import logging
from typing import Set, Optional
from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder
import json
import traceback
from datetime import datetime

logger = logging.getLogger(__name__)

class WebSocketManager:
    def __init__(self):
        self.active_connections: Set[WebSocket] = set()
        self._queue: Optional[asyncio.Queue] = None
        self._bg_task: Optional[asyncio.Task] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._send_timeout = 5.0  # seconds per client send

    async def connect(self, websocket: WebSocket):
        # initialize queue/task on first connection using running loop
        if self._queue is None:
            self._loop = asyncio.get_running_loop()
            self._queue = asyncio.Queue()
            self._bg_task = self._loop.create_task(self._broadcast_loop())
            logger.info("WS manager background task started")
        await websocket.accept()
        self.active_connections.add(websocket)
        logger.info("WebSocket connected (client=%s:%s). total=%d",
                    *(websocket.client or ("?", "?")), len(self.active_connections))

    def disconnect(self, websocket: WebSocket):
        try:
            client = websocket.client if hasattr(websocket, "client") else None
            self.active_connections.discard(websocket)
            logger.info("WebSocket disconnected (client=%s). total=%d", client, len(self.active_connections))
            try:
                # ensure socket closed
                if not websocket.client_state and hasattr(websocket, "close"):
                    asyncio.create_task(websocket.close())
            except Exception:
                pass
        except Exception:
            logger.exception("Error during disconnect")

    async def _broadcast_loop(self):
        assert self._queue is not None
        while True:
            try:
                payload = await self._queue.get()
                try:
                    payload_type = payload.get("type") if isinstance(payload, dict) else str(type(payload))
                except Exception:
                    payload_type = "<unknown>"
                logger.debug("ws_manager: dequeued payload type=%s", payload_type)

                if not self.active_connections:
                    logger.debug("No WS clients, skipping broadcast (type=%s)", payload_type)
                    continue

                # make payload JSON-serializable
                safe_payload = jsonable_encoder(payload)
                text = json.dumps(safe_payload, ensure_ascii=False, separators=(",", ":"))

                disconnected = []
                # send to each connection with timeout
                for ws in list(self.active_connections):
                    client = getattr(ws, "client", None)
                    try:
                        # protect per-client send with timeout
                        await asyncio.wait_for(ws.send_text(text), timeout=self._send_timeout)
                    except asyncio.TimeoutError:
                        logger.warning("WS send timeout to client=%s (type=%s) -> marking disconnected", client, payload_type)
                        disconnected.append(ws)
                    except Exception:
                        logger.exception("Error sending WS message to client=%s (type=%s). will disconnect", client, payload_type)
                        disconnected.append(ws)

                for ws in disconnected:
                    self.disconnect(ws)

                logger.info("Broadcasted payload type=%s to %d clients", payload_type, len(self.active_connections))
            except asyncio.CancelledError:
                logger.info("ws_manager broadcast loop cancelled")
                break
            except Exception:
                logger.error("Unexpected error in ws_manager broadcast loop: %s", traceback.format_exc())

    def queue_message(self, payload: dict):
        """Thread-safe: schedule payload for broadcast on the manager's loop."""
        if not self._loop or not self._queue:
            logger.debug("queue_message: no running loop yet, skipping payload type=%s", getattr(payload, "get", lambda k: "<>")( "type"))
            return
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, payload)
            logger.debug("queue_message: scheduled payload type=%s", getattr(payload, "get", lambda k: "<>")("type"))
        except Exception:
            logger.exception("Failed to schedule websocket broadcast")

    async def shutdown(self):
        # cancel background task cleanly
        try:
            if self._bg_task:
                self._bg_task.cancel()
                await self._bg_task
        except Exception:
            logger.exception("Error shutting down ws_manager background task")
        # close active connections
        for ws in list(self.active_connections):
            try:
                await ws.close()
            except Exception:
                pass
        self.active_connections.clear()
        logger.info("ws_manager shutdown complete")

    def broadcast_device_status(device_id, status, message=""):
        """ส่ง notification เมื่อสถานะ device เปลี่ยน"""
        try:
            notification = {
                "type": "device_status",
                "title": f"📡 Device {device_id} Status",
                "message": f"Device {device_id}: {message}",
                "device_id": device_id,
                "status": status,
                "timestamp": datetime.now().isoformat(),
                "priority": "high" if status == "offline" else "normal"
            }
            manager.queue_message(notification)
        except Exception as e:
            logger.error(f"Failed to broadcast device status: {e}")

# single shared instance used by routers / main
manager = WebSocketManager()