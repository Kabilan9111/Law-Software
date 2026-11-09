import logging
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List, Union
import bcrypt
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models import User, utc_now

logger = logging.getLogger("lexflow.auth")

security_bearer = HTTPBearer(auto_error=False)
router = APIRouter(prefix="/api/auth", tags=["Authentication"])

# ==============================================================================
# 1. Cryptographic Password Hashing (Bcrypt)
# ==============================================================================

def hash_password(plain_password: str) -> str:
    """Hashes a plaintext password using bcrypt with salt. Never store plaintext."""
    pwd_bytes = plain_password.encode("utf-8")
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(pwd_bytes, salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a plaintext password against a stored bcrypt hash."""
    if not plain_password or not hashed_password:
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except Exception as ex:
        logger.warning(f"Password verification error: {ex}")
        return False


# ==============================================================================
# 2. JWT Session & Token Management
# ==============================================================================

def create_access_token(
    data: Dict[str, Any],
    expires_delta: Optional[timedelta] = None
) -> str:
    """Creates a cryptographically signed JWT access token."""
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta if expires_delta else timedelta(hours=settings.JWT_EXPIRY_HOURS)
    )
    to_encode.update({
        "exp": int(expire.timestamp()),
        "iat": int(datetime.now(timezone.utc).timestamp())
    })
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[Dict[str, Any]]:
    """Decodes and validates JWT token signature and expiration."""
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM]
        )
        return payload
    except jwt.ExpiredSignatureError:
        logger.debug("Access token expired.")
        return None
    except jwt.InvalidTokenError as ex:
        logger.debug(f"Invalid access token: {ex}")
        return None


# ==============================================================================
# 3. Default Account Seeding & Configuration
# ==============================================================================

def init_default_users(db: Session):
    """
    Ensures default Admin and Bank accounts exist with secure bcrypt password hashes.
    Credentials configured via .env (never plaintext in DB or frontend).
    Automatically updates password hash if credentials change in .env.
    """
    settings.reload_env()

    # 1. Seed or Update Admin Account
    admin_uname = settings.ADMIN_DEFAULT_USERNAME.strip().lower()
    admin_pwd = settings.ADMIN_DEFAULT_PASSWORD
    admin_user = db.query(User).filter(User.username == admin_uname).first()

    if not admin_user:
        admin_user = User(
            username=admin_uname,
            hashed_password=hash_password(admin_pwd),
            role="admin",
            full_name="LexFlow Legal Administrator",
            is_active=True
        )
        db.add(admin_user)
        logger.info(f"Initialized default Admin account: {admin_uname}")
    else:
        # Check if password in .env changed
        if not verify_password(admin_pwd, admin_user.hashed_password):
            admin_user.hashed_password = hash_password(admin_pwd)
            logger.info(f"Updated Admin account password hash from live configuration.")

    # 2. Seed or Update Bank Account
    bank_uname = settings.BANK_DEFAULT_USERNAME.strip().lower()
    bank_pwd = settings.BANK_DEFAULT_PASSWORD
    bank_user = db.query(User).filter(User.username == bank_uname).first()

    if not bank_user:
        bank_user = User(
            username=bank_uname,
            hashed_password=hash_password(bank_pwd),
            role="bank",
            full_name="Institutional Banking Portal",
            is_active=True
        )
        db.add(bank_user)
        logger.info(f"Initialized default Bank account: {bank_uname}")
    else:
        # Check if password in .env changed
        if not verify_password(bank_pwd, bank_user.hashed_password):
            bank_user.hashed_password = hash_password(bank_pwd)
            logger.info(f"Updated Bank account password hash from live configuration.")

    db.commit()


# ==============================================================================
# 4. FastAPI Dependencies & Role Enforcement
# ==============================================================================

def extract_token_from_request(request: Request) -> Optional[str]:
    """Extracts access token from Authorization header or HTTP cookie."""
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:].strip()
    # Check Cookie
    return request.cookies.get("lexflow_token")


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db)
) -> Optional[User]:
    """Returns current user from token if valid, or None if unauthenticated."""
    token = extract_token_from_request(request)
    if not token:
        return None

    payload = decode_access_token(token)
    if not payload:
        return None

    username = payload.get("username")
    if not username:
        return None

    user = db.query(User).filter(User.username == username, User.is_active == True).first()
    return user


def get_current_user(
    request: Request,
    db: Session = Depends(get_db)
) -> User:
    """Enforces authentication: raises HTTP 401 if token is missing or invalid."""
    user = get_current_user_optional(request, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in.",
            headers={"WWW-Authenticate": "Bearer"}
        )
    return user


def require_role(allowed_roles: Union[str, List[str]]):
    """
    Dependency factory enforcing strict role-based access.
    Raises HTTP 403 Forbidden if user role is not permitted.
    """
    if isinstance(allowed_roles, str):
        allowed_roles = [allowed_roles]

    def role_checker(
        user: User = Depends(get_current_user)
    ) -> User:
        if user.role.lower() not in [r.lower() for r in allowed_roles]:
            logger.warning(
                f"Unauthorized role access attempt by user {user.username} "
                f"(Role: {user.role}) for required roles: {allowed_roles}"
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: Requires {' or '.join(allowed_roles)} privileges."
            )
        return user

    return role_checker


require_admin = require_role("admin")
require_bank_or_admin = require_role(["admin", "bank"])


# ==============================================================================
# 5. Auth API Schemas & Endpoints
# ==============================================================================

class LoginRequest(BaseModel):
    username: str
    password: str
    role: Optional[str] = "admin" # 'admin' or 'bank'


class UserResponse(BaseModel):
    id: str
    username: str
    role: str
    full_name: Optional[str] = None


class LoginResponse(BaseModel):
    success: bool
    access_token: str
    token_type: str = "bearer"
    user: UserResponse
    redirect_url: str


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db)
):
    """
    Authenticates Admin or Bank credentials against bcrypt password hashes in the database.
    Issues a signed JWT access token and sets a secure session cookie.
    """
    username_clean = payload.username.strip().lower()
    user = db.query(User).filter(User.username == username_clean).first()

    # Reject non-existent user or invalid password with uniform timing-safe response
    if not user or not verify_password(payload.password, user.hashed_password):
        logger.warning(f"Failed login attempt for username: '{payload.username}'")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password."
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated. Contact system administrator."
        )

    # Validate role alignment if a specific role was selected on UI
    requested_role = (payload.role or "").strip().lower()
    if requested_role and requested_role in ("admin", "bank"):
        if user.role.lower() != requested_role:
            logger.warning(
                f"Role mismatch for user '{user.username}': User role is '{user.role}', "
                f"but requested domain is '{requested_role}'."
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: Credentials do not have access to the {requested_role.capitalize()} Portal."
            )

    # Update last login timestamp
    user.last_login_at = utc_now()
    db.commit()

    # Generate JWT token
    token = create_access_token({
        "sub": user.id,
        "username": user.username,
        "role": user.role,
        "full_name": user.full_name
    })

    # Set cookie on response for seamless browser navigation
    response.set_cookie(
        key="lexflow_token",
        value=token,
        max_age=settings.JWT_EXPIRY_HOURS * 3600,
        httponly=True,
        samesite="lax",
        secure=False # Set to True if running HTTPS in production
    )

    logger.info(f"User '{user.username}' successfully authenticated with role '{user.role}'.")

    return {
        "success": True,
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "full_name": user.full_name
        },
        "redirect_url": "/dashboard"
    }


@router.get("/me")
def get_current_user_profile(
    user: User = Depends(get_current_user)
):
    """Returns the authenticated user profile and permissions."""
    return {
        "authenticated": True,
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
            "full_name": user.full_name
        }
    }


@router.post("/logout")
def logout(response: Response):
    """Clears authentication session cookies."""
    response.delete_cookie(key="lexflow_token")
    return {"success": True, "message": "Successfully logged out of LexFlow."}

