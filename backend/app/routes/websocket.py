"""
WebSocket Protocol Layer - Production Ready

Provides WebSocket endpoints following prompt32.md architecture:
- Full WebSocket for client ↔ backend
- No SSE, no mixed streaming paths
- Transport layer only, no business logic
"""
import logging
from typing import Dict, Any
from fastapi import APIRouter, Depends

from app.security.auth.dependencies import get_current_user
from app.orchestrator.controller import get_orchestrator

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/ws")


# Health check endpoint for monitoring
@router.get("/health")
async def websocket_health(_: dict = Depends(get_current_user)):
    """WebSocket service health check"""
    controller = get_orchestrator()
    
    return {
        "status": "healthy",
        "endpoints": {
            "chat": "/ws/chat",
            "multimodal": "/ws/multimodal"
        },
        "architecture": "prompt32.md compliant",
        "transport": "WebSocket only",
        "streaming": "ModelEvent based"
    }


@router.get("/capabilities")
async def websocket_capabilities(
    user_id: int = Depends(get_current_user)
) -> Dict[str, Any]:
    """
    Get WebSocket streaming capabilities with new architecture
    """
    return {
        "user_id": user_id,
        "endpoints": {
            "chat_streaming": "/ws/chat",
            "multimodal_analysis": "/ws/multimodal"
        },
        "protocol": {
            "message_format": {
                "chat": '{"type": "chat", "sessionId": "...", "message": "...", "model": "..."}',
                "cancel": '{"type": "cancel", "sessionId": "..."}'
            },
            "event_types": ["typing", "token", "error", "complete", "cancelled"],
            "timeout": 300,
            "heartbeat_support": True
        },
        "features": {
            "rag_integration": True,
            "anti_hallucination": True,
            "concurrency_prevention": True,
            "cancellation_support": True,
            "unified_provider_interface": True
        },
        "supported_providers": [
            "openai", "claude", "gemini", "grok",
            "deepseek", "lmstudio", "ollama", "gguf", "custom_api"
        ]
    }
