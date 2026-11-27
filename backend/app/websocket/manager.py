import json
import threading
from typing import List, Dict, Any, Optional
from fastapi import WebSocket


class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []
        self._connection_meta: Dict[WebSocket, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    async def connect(
        self,
        websocket: WebSocket,
        user_id: Optional[str] = None,
        role: Optional[str] = None,
        session_id: Optional[str] = None
    ):
        await websocket.accept()
        with self._lock:
            self.active_connections.append(websocket)
            self._connection_meta[websocket] = {
                "user_id": user_id,
                "role": role,
                "session_id": session_id
            }

    def disconnect(self, websocket: WebSocket):
        with self._lock:
            if websocket in self.active_connections:
                self.active_connections.remove(websocket)
            self._connection_meta.pop(websocket, None)

    async def broadcast(self, event_type: str, data: Dict[str, Any]):
        """
        Broadcasts an operational event message with payload to all active client WebSockets.
        """
        message = json.dumps({"event": event_type, "data": data}, default=str)
        dead_connections = []
        with self._lock:
            connections = list(self.active_connections)

        for connection in connections:
            try:
                await connection.send_text(message)
            except Exception:
                dead_connections.append(connection)

        for dead in dead_connections:
            self.disconnect(dead)

    async def send_to_user(self, user_id: str, event_type: str, data: Dict[str, Any]):
        """
        Delivers a private notification event exclusively to active connections belonging to user_id.
        """
        message = json.dumps({"event": event_type, "data": data}, default=str)
        dead_connections = []
        with self._lock:
            targets = [
                ws for ws, meta in self._connection_meta.items()
                if meta.get("user_id") == user_id
            ]

        for ws in targets:
            try:
                await ws.send_text(message)
            except Exception:
                dead_connections.append(ws)

        for dead in dead_connections:
            self.disconnect(dead)

    async def send_to_roles(self, roles: List[str], event_type: str, data: Dict[str, Any]):
        """
        Delivers an event exclusively to active connections whose users have an authorized role.
        """
        message = json.dumps({"event": event_type, "data": data}, default=str)
        dead_connections = []
        with self._lock:
            targets = [
                ws for ws, meta in self._connection_meta.items()
                if meta.get("role") in roles
            ]

        for ws in targets:
            try:
                await ws.send_text(message)
            except Exception:
                dead_connections.append(ws)

        for dead in dead_connections:
            self.disconnect(dead)

    async def disconnect_user(self, user_id: str):
        """
        Immediately closes and disconnects all active WebSocket connections for a user.
        Used when a user account is suspended, rejected, or sessions are revoked.
        """
        with self._lock:
            targets = [
                ws for ws, meta in self._connection_meta.items()
                if meta.get("user_id") == user_id
            ]

        for ws in targets:
            try:
                await ws.close(code=1008, reason="Unauthorized: Account suspended or session revoked.")
            except Exception:
                pass
            self.disconnect(ws)

    async def disconnect_session(self, session_id: str):
        """
        Immediately closes and disconnects all active connections for a specific revoked session.
        """
        with self._lock:
            targets = [
                ws for ws, meta in self._connection_meta.items()
                if meta.get("session_id") == session_id
            ]

        for ws in targets:
            try:
                await ws.close(code=1008, reason="Unauthorized: Session expired or revoked.")
            except Exception:
                pass
            self.disconnect(ws)


manager = ConnectionManager()
