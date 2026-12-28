"""Transport health/capabilities endpoints.

Chat streaming is SSE (`/api/chat/stream`); these GETs only report the available transport paths.
"""
import logging
from typing import Dict, Any
from fastapi import APIRouter, Depends

from app.security.auth.dependencies import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ws")


# Health check endpoint for monitoring
@router.get("/health")
async def websocket_health(_: dict = Depends(get_current_user)):
    """WebSocket service health check"""
    return {
        "status": "healthy",
        "endpoints": {
            "health": "/ws/health",
            "capabilities": "/ws/capabilities"
        },
    }


@router.get("/capabilities")
async def websocket_capabilities(
    user_id: int = Depends(get_current_user)
) -> Dict[str, Any]:
    """Report the available transport endpoints (chat streaming is SSE: /api/chat/stream)."""
    return {
        "user_id": user_id,
        "endpoints": {
            "health": "/ws/health",
            "capabilities": "/ws/capabilities",
            "chat_stream": "/api/chat/stream",
        },
    }
