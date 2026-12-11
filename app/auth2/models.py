#from passlib.context import CryptContext
from jose import jwt, JWTError
from datetime import datetime, timedelta
#from pymongo.errors import DuplicateKeyError
from fastapi import HTTPException, Depends
from fastapi.security import OAuth2PasswordBearer

import bcrypt


from app.services.db_service import DBService

# JWT Configuration
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60

# Password hashing context
#pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
# OAuth2 scheme for login
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login")

class AuthService:
    def __init__(self, db_service: DBService, SECRET_KEY: str):
        self.user_collection = db_service.get_user_collection("user")
        self.SECRET_KEY = SECRET_KEY

    #def hash_password(self, password: str) -> str:
    #    """Hash a password."""
    #    return pwd_context.hash(password)

    #def verify_password(self, plain_password: str, hashed_password: str) -> bool:
    #    """Verify a password against its hash."""
    #    return pwd_context.verify(plain_password, hashed_password)


    def create_access_token(self, data: dict, expires_delta: timedelta = None) -> str:
        """Generate JWT access token."""
        to_encode = data.copy()
        expire = datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
        to_encode.update({"exp": expire})
        return jwt.encode(to_encode, self.SECRET_KEY, algorithm=ALGORITHM)

    def register_or_update_user(self, username: str, password: str, role: str, token: str):
        """Register a new user or update existing one, only by an admin."""
        # Extract role and username from token

        
        creator_info = self.get_current_user(token)
        #created_by = creator_info.get("username")
        creator_role = creator_info.get("role")

        if creator_role != "admin":
            raise HTTPException(status_code=403, detail="Only admins can register or update users.")

        hashed_password = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())
        existing_user = self.user_collection.find_one({"username": username})

        if existing_user:
            # Update existing user
            self.user_collection.update_one(
                {"username": username},
                {"$set": {"password": hashed_password, "role": role}}
            )
            return {"message": f"User '{username}' updated successfully."}
        else:
            # Insert new user
            self.user_collection.insert_one({
                "username": username,
                "password": hashed_password,
                "role": role
            })
            return {"message": f"User '{username}' registered successfully."}
        
    def delete_user(self, username: str,  token: str):
        """Delete User if exists"""

        # Extract role and username from token
        creator_info = self.get_current_user(token)
        created_by = creator_info.get("username")
        creator_role = creator_info.get("role")

        if creator_role != "admin":
            raise HTTPException(status_code=403, detail="Only admins can register or update users.")

        user = self.user_collection.find_one({"username": username})
        if user:
            # Delete the user
            result = self.user_collection.delete_one({"username": username})
            if result.deleted_count == 1:
                return {"status": "success", "message": f"User '{username}' deleted successfully."}
            else:
                return {"status": "error", "message": "Failed to delete user. Please try again."}
        else:
            return {"status": "error", "message": f"User '{username}' not registered."}

    def authenticate_user(self, username: str, password: str) -> dict:
        """Authenticate a user and return a JWT token if valid."""
        user = self.user_collection.find_one({"username": username})
    
        if not bcrypt.checkpw(password.encode("utf-8"), user["password"]):
            raise HTTPException(status_code=401, detail="Invalid credentials.")


        token = self.create_access_token({"sub": username, "role": user["role"]})
        return {"access_token": token, "token_type": "bearer", "role": user["role"], "user": username}

    def get_users(self, token: str):
        """Get all users (Admin only)."""
        user_info = self.get_current_user(token)
        if user_info["role"] != "admin":
            raise HTTPException(status_code=403, detail="Only admins can view user list.")

        users = self.user_collection.find({}, {"_id": 0, "password": 0})
        return list(users)

    def get_current_user(self, token: str = Depends(oauth2_scheme)) -> dict:
        """Retrieve the current user from the JWT token."""
        try:
            payload = jwt.decode(token, self.SECRET_KEY, algorithms=[ALGORITHM])
            username = payload.get("sub")
            role = payload.get("role")
            if username is None or role is None:
                raise HTTPException(status_code=401, detail="Invalid token.")
            return {"username": username, "role": role}
        except JWTError:
            raise HTTPException(status_code=401, detail="Invalid token.")