"""Vercel serverless entrypoint for the Twitter Clone Social Platform API.

This module provides the FastAPI application that Vercel serves as a serverless
Python function. The endpoints below are placeholders demonstrating the API
surface. To serve live data, bind real BIL adapters (RestAdapter, RealtimeAdapter,
etc.) from the twitter_clone package into these route handlers.

Usage on Vercel:
    Vercel automatically discovers this file via vercel.json and serves it at
    the configured routes. No manual startup is required.

Local development:
    uvicorn api.index:app --reload
"""

from fastapi import FastAPI

app = FastAPI(title="Twitter Clone Social Platform API", version="0.1.0")


@app.get("/")
async def root():
    """Root health/info endpoint."""
    return {
        "status": "ok",
        "message": "Twitter Clone Social Platform API",
        "version": "0.1.0",
    }


@app.get("/api/health")
async def health():
    """Service health check."""
    return {"status": "healthy", "service": "twitter-clone-social-platform"}


@app.get("/api/feed")
async def feed():
    """Feed endpoint — returns posts for the authenticated user."""
    return {
        "items": [],
        "next_cursor": None,
        "message": "Feed endpoint ready. Connect a real backend adapter to serve posts.",
    }


@app.get("/api/reels")
async def reels():
    """Reels endpoint — returns short-form video content."""
    return {
        "items": [],
        "next_cursor": None,
        "message": "Reels endpoint ready.",
    }


@app.get("/api/conversations")
async def conversations():
    """DM conversations list endpoint."""
    return {
        "conversations": [],
        "message": "DM endpoint ready.",
    }


@app.get("/api/live")
async def live():
    """Live streaming discovery endpoint."""
    return {
        "streams": [],
        "message": "Live streaming endpoint ready.",
    }


@app.post("/api/messages/{conversation_id}")
async def send_message(conversation_id: str):
    """Send a message to a conversation."""
    return {
        "status": "pending",
        "message": "Message send endpoint ready. Wire a real RealtimeAdapter to enable delivery.",
    }
