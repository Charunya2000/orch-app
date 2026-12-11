from fastapi import APIRouter, Request, Header, HTTPException
from .models import AuthService
from .schemas import UserCreate, UserLogin, DeleteUserRequest, PromptQuery

auth_router = APIRouter()



@auth_router.post("/register", summary="Register or update a user")
def register_user(user: UserCreate, request: Request, authorization: str = Header(None)):
    if not authorization:
        raise HTTPException(status_code=401, detail="Authorization token missing")

    # Retrieve db_services from app.state
    db_services = request.app.state.db_service
    secret_key = request.app.state.config.FAST_SECRET_KEY
    auth_service = AuthService(db_services, secret_key)

    token = authorization.replace("Bearer ", "")
    return auth_service.register_or_update_user(user.username, user.password, user.role, token)


@auth_router.post("/login", summary="Login and get JWT token")
def login_user(user: UserLogin, request: Request):
    db_services = request.app.state.db_service
    secret_key = request.app.state.config.FAST_SECRET_KEY
    auth_service = AuthService(db_services, secret_key)
    return auth_service.authenticate_user(user.username, user.password)


@auth_router.post('/delete', summary="Delete a user (Admin only)")
def delete_user(user: DeleteUserRequest, request: Request, authorization: str = Header(None)):
    """
    Endpoint to delete a user by username.
    """
    if not authorization:
        raise HTTPException(status_code=401, detail="Authorization token missing")

    db_services = request.app.state.db_service
    secret_key = request.app.state.config.FAST_SECRET_KEY
    auth_service = AuthService(db_services, secret_key)

    token = authorization.replace("Bearer ", "")
    response = auth_service.delete_user(user.username, token)
    if response["status"] == "success":
        return response
    else:
        raise HTTPException(status_code=400, detail=response["message"])


@auth_router.get("/get_users", summary="Get all users (Admin only)")
def get_users(request: Request, authorization: str = Header(None)):
    if not authorization:
        raise HTTPException(status_code=401, detail="Authorization token missing")

    db_services = request.app.state.db_service
    secret_key = request.app.state.config.FAST_SECRET_KEY
    auth_service = AuthService(db_services, secret_key)

    token = authorization.replace("Bearer ", "")
    return auth_service.get_users(token)


@auth_router.post("/test")
def test(user_prompt: PromptQuery, request: Request):
    if not user_prompt:
        return {"error": "Missing data"}, 400
    prompt = user_prompt.prompt
    if not prompt:
        return {"error": "User prompt or query not provided"}, 400
    return {"message": "success", "query": prompt}


@auth_router.get("/check")
def check():
    return {"mesage": "Working!"}
