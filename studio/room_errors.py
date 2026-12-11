"""Shared error type for Agent Room modules.

Rooms raise :class:`RoomError` with a machine-readable ``kind``; the API layer
maps kinds to HTTP status codes through :data:`ROOM_STATUS` so every Agent
Room endpoint returns structured errors like the rest of the application.
"""
from __future__ import annotations


class RoomError(RuntimeError):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


#: kind -> HTTP status
ROOM_STATUS: dict[str, int] = {
    'not_found': 404,
    'forbidden': 403,
    'self_elevation': 403,
    'admin_required': 403,
    'conflict': 409,
    'invalid': 400,
    'limit_reached': 409,
    'skill_timeout': 504,
    'session_required': 409,
    'skill_execution_unavailable': 501,
    'external_submission_blocked': 501,
    'approval_required': 403,
    'approval_expired': 409,
}


def status_for(kind: str) -> int:
    return ROOM_STATUS.get(kind, 400)
