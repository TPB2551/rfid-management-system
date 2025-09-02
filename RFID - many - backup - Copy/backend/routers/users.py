from fastapi import APIRouter, HTTPException
from typing import List
import hashlib
from database import get_db_connection
from models import UserCreate, User, UserLogin, Token

router = APIRouter(prefix="/api/users", tags=["users"])

@router.post("", response_model=User)
def create_user(u: UserCreate):
    """POST /api/users – ลงทะเบียนผู้ใช้งานใหม่"""
    pwd_hash = hashlib.sha256(u.password.encode()).hexdigest()
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "INSERT INTO users (username, hashed_password, full_name, email, created_at) "
            "VALUES (%s, %s, %s, %s, NOW())",
            (u.username, pwd_hash, u.full_name, u.email)
        )
        conn.commit()
        uid = cur.lastrowid
        cur.execute(
            "SELECT user_id, username, full_name, email, created_at, updated_at "
            "FROM users WHERE user_id=%s",
            (uid,)
        )
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=500, detail="Failed to fetch created user")
        return user
    finally:
        cur.close(); conn.close()

@router.get("", response_model=List[User])
def list_users():
    """GET /api/users – ดึงรายการผู้ใช้งานทั้งหมด"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT user_id, username, full_name, email, created_at, updated_at "
            "FROM users ORDER BY user_id"
        )
        return cur.fetchall()
    finally:
        cur.close(); conn.close()

@router.get("/{user_id}", response_model=User)
def get_user(user_id: int):
    """GET /api/users/{user_id} – ดูรายละเอียดผู้ใช้"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT user_id, username, full_name, email, created_at, updated_at "
            "FROM users WHERE user_id=%s",
            (user_id,)
        )
        user = cur.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="User not found")
        return user
    finally:
        cur.close(); conn.close()

@router.put("/{user_id}", response_model=User)
def update_user(user_id: int, u: UserCreate):
    """PUT /api/users/{user_id} – แก้ไขข้อมูลผู้ใช้ (และรหัสผ่านใหม่ถ้ามี)"""
    pwd_hash = hashlib.sha256(u.password.encode()).hexdigest()
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "UPDATE users SET username=%s, hashed_password=%s, full_name=%s, email=%s, updated_at=NOW() "
            "WHERE user_id=%s",
            (u.username, pwd_hash, u.full_name, u.email, user_id)
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="User not found")
        cur.execute(
            "SELECT user_id, username, full_name, email, created_at, updated_at "
            "FROM users WHERE user_id=%s",
            (user_id,)
        )
        return cur.fetchone()
    finally:
        cur.close(); conn.close()

@router.delete("/{user_id}", status_code=204)
def delete_user(user_id: int):
    """DELETE /api/users/{user_id} – ลบผู้ใช้"""
    conn = get_db_connection(); cur = conn.cursor()
    try:
        cur.execute("DELETE FROM users WHERE user_id=%s", (user_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="User not found")
    finally:
        cur.close(); conn.close()

@router.post("/login", response_model=Token)
def login(login: UserLogin):
    """POST /api/users/login – ตรวจสอบบัญชี, คืน token (demo)"""
    pwd_hash = hashlib.sha256(login.password.encode()).hexdigest()
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute(
            "SELECT user_id FROM users WHERE username=%s AND hashed_password=%s",
            (login.username, pwd_hash)
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="Invalid credentials")
        token = f"user-{row['user_id']}-{login.username}-token"
        return {"access_token": token, "token_type": "bearer"}
    finally:
        cur.close(); conn.close()
