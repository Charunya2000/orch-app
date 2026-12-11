from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from .automation import daily_incident_check

fs_automation_router = APIRouter()

# Global variables to track automation status
automation_running = False
automation_lock = Lock()  # To ensure thread-safe updates to the `automation_running` flag

# Thread pool executor for running background tasks
executor = ThreadPoolExecutor(max_workers=1)

class AutomationResponse(BaseModel):
    message: str
    status: str
    timestamp: str

class AutomationStatus(BaseModel):
    running: bool
    message: str
    timestamp: str

@fs_automation_router.post("/start", response_model=AutomationResponse)
async def start_automation():
    """Start the daily incident check automation."""
    global automation_running

    with automation_lock:  # Ensure thread-safe access to the `automation_running` flag
        if automation_running:
            return AutomationResponse(
                message="Automation is already running",
                status="running",
                timestamp=datetime.now().isoformat()
            )
        
        # Set the automation_running flag to True
        automation_running = True

    try:
        # Submit the `daily_incident_check` function to run in a background thread
        executor.submit(run_daily_incident_check)
        return AutomationResponse(
            message="Daily incident check automation started successfully",
            status="started",
            timestamp=datetime.now().isoformat()
        )
    except Exception as e:
        with automation_lock:
            automation_running = False  # Reset the status in case of failure
        raise HTTPException(status_code=500, detail=f"Failed to start automation: {str(e)}")

def run_daily_incident_check():
    """Wrapper function to run the daily_incident_check and handle its lifecycle."""
    global automation_running
    try:
        daily_incident_check()
    except Exception as e:
        # Log the error (you can use your logging setup here)
        print(f"Error in daily_incident_check: {str(e)}")
    finally:
        # Ensure the automation_running flag is reset when the task completes
        with automation_lock:
            automation_running = False
