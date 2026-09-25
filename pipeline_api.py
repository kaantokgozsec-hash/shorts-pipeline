"""FastAPI Automation Webhook Server for n8n & Headless Pipelines.

Endpoints:
- POST /api/generate-shorts
  Body: {
    "url": "https://www.youtube.com/watch?v=..." or "C:/path/to/video.mp4",
    "num_clips": 3,
    "aspect_ratio": "9:16",
    "language": "en"
  }
  Returns: {
    "status": "success",
    "shorts": [
      {"title": "...", "clip_url": "...", "score": 95, "hook_sentence": "..."}
    ]
  }
- GET /health
"""

import os
from typing import Dict, List, Optional

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException
from pydantic import BaseModel

from shorts_generator import generate_shorts

app = FastAPI(
    title="Shorts Automation Pipeline API",
    description="Webhook server for n8n, OpenCode, and local automations",
    version="2.0.0",
)


class ShortsRequest(BaseModel):
    url: str
    num_clips: int = 3
    aspect_ratio: str = "9:16"
    format: str = "720"
    language: Optional[str] = None
    mode: str = "local"


@app.get("/health")
def health_check():
    return {"status": "online", "engine": "MediaPipe+Captacity+Whisper"}


@app.post("/api/generate-shorts")
def create_shorts(req: ShortsRequest):
    try:
        result = generate_shorts(
            youtube_url=req.url,
            num_clips=req.num_clips,
            aspect_ratio=req.aspect_ratio,
            download_format=req.format,
            language=req.language,
            mode=req.mode,
        )
        return {
            "status": "success",
            "source_video_url": result.get("source_video_url"),
            "shorts": result.get("shorts", []),
            "highlights_count": len(result.get("highlights", [])),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8555)
