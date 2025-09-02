from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from database import get_db_connection
import logging
from datetime import datetime
from fastapi.websockets import WebSocket, WebSocketDisconnect
from ws_manager import manager
import asyncio
import os

# import routers
from routers.users import router as users_router
from routers.assets import router as assets_router
from routers.tags import router as tags_router
from routers.locations import router as locations_router
from routers.movements import router as movements_router
from routers.reports import router as reports_router
from routers.notifications import router as notifications_router
from routers.system_config import router as system_config_router
from routers.scanner_config import router as scanner_config_router
from routers.scan import router as scan_router
from routers.borrowing import router as borrowing_router

# ตั้งค่า logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="RFID Management System",
    description="RFID Asset Management API",
    version="1.0.0"
)

# CORS configuration สำหรับ production
origins = [
    "http://localhost:3000",
    "http://localhost:5173",
    "https://your-frontend-name.vercel.app",  # จะอัปเดตทีหลัง
]

# เพิ่ม origins จาก environment variable
if os.getenv("CORS_ORIGINS"):
    origins.extend(os.getenv("CORS_ORIGINS").split(","))

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ⭐ เพิ่ม health check endpoint
@app.get("/health")
def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "message": "RFID Management System is running",
        "timestamp": datetime.now().isoformat()
    }

# Include routers
app.include_router(users_router)
app.include_router(assets_router)
app.include_router(tags_router)
app.include_router(locations_router)
app.include_router(movements_router)
app.include_router(reports_router)
app.include_router(notifications_router)
app.include_router(system_config_router)
app.include_router(scanner_config_router)
app.include_router(scan_router)
app.include_router(borrowing_router)

# DEBUG: แสดงรายการ routes ที่ลงทะเบียน

@app.get("/")
def read_root():
    return {"message": "RFID Asset Management API"}

# เพิ่ม debug endpoint เพื่อดู available routes
@app.get("/debug/routes")
def list_routes():
    routes = []
    for route in app.routes:
        if hasattr(route, 'methods') and hasattr(route, 'path'):
            routes.append({
                "path": route.path,
                "methods": list(route.methods),
                "name": getattr(route, 'name', 'unknown')
            })
    return {"routes": routes}

# เพิ่มทดสอบ API connection
@app.get("/api/test")
def test_api():
    return {"status": "OK", "message": "API is working"}

# WebSocket endpoint for real-time updates
@app.websocket("/ws/realtime")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # รับข้อความจาก client (ถ้ามี) แต่ไม่ทำอะไร
            try:
                await websocket.receive_text()
            except WebSocketDisconnect:
                break
            except Exception:
                await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)