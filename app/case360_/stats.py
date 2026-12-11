import time
import httpx
import os
import sys

import logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    stream=sys.stderr  # Log to stderr 
)

from app.config import Config
global_config = Config()

STATS_API_URL = global_config.APP_STATS_URL
APP_EVENT_API_KEY = global_config.APP_STATS_API_KEY



async def post_app_event(variant: str, nuid: str, teamName: str, assistantName:str):
    """
    Send an app event. No-op if EVENT_API_URL is unset.
    Body:
      { "variant": "...", "nuid": "...", "teamName": "...", "assistantName": "..." }
    """
    if not STATS_API_URL:
        return
    payload = {
        "variant": variant,
        "nuid": nuid,
        "teamName": teamName,
        "assistantName": assistantName
    }

    headers = {}
    if APP_EVENT_API_KEY:
        headers["x-api-key"] = APP_EVENT_API_KEY

    try:
        async with httpx.AsyncClient(timeout=10.0, headers=headers) as client:
            logging.info(f"Posting app event for variant={variant}, teamName={teamName}, assistantName={assistantName}")
            await client.post(STATS_API_URL, json=payload)
    except Exception as e:
        logging.debug(f"post_app_event failed for variant={variant}: {e}")
