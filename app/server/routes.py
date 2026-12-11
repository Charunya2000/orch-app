from fastapi import APIRouter


server_router = APIRouter()


@server_router.get('/health', tags=["Health Check"])
@server_router.get('/livenessprobe', tags=["Health Check"])
async def health_check():
    return {"status": "UP"}
