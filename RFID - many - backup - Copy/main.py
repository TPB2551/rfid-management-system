"""
main.py – FastAPI server for RFID Asset Management

จุดประสงค์:
- จัดการข้อมูล Assets, Locations, RFID Tags, Movements, Notifications
- บริหารค่าคอนฟิก Scanner/ระบบ
- สั่งสแกน RFID และเก็บผลลัพธ์ลงฐานข้อมูลแบบ background
"""

import time
from datetime import datetime,date
from typing import List, Optional, Literal
from fastapi import FastAPI, HTTPException, BackgroundTasks,Query
from pydantic import BaseModel             # สำหรับ models
from ctypes import c_void_p, byref     # UHF SDK handle
from uhf.handle import Api                 # UHF SDK network API
from uhf.task import InventoryThread       # UHF SDK inventory thread
from enum import Enum
from passlib.context import CryptContext
from fastapi.middleware.cors import CORSMiddleware
from uhf.struct import DeviceFullInfo
import mysql.connector
from threading import Thread

# สร้าง FastAPI app และ UHF API handler
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # หรือ ["*"] สำหรับ dev
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=True,
)
api_dev = Api()

# สร้าง context สำหรับ hash/verify รหัสผ่าน
pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")

def get_db_connection():
    """
    สร้าง connection ใหม่ทุกครั้งที่เรียก
    ปรับ user/pass/db ตามจริง
    """
    return mysql.connector.connect(
        host="localhost",
        user="root",
        password="",
        database="rfid_system"
    )

# ----------------------------
# Models: User & Login
# ----------------------------
class UserCreate(BaseModel):
    """payload สำหรับสร้าง user ใหม่"""
    username: str
    password: str
    role: str = "user"           # ตัวอย่าง: 'user' | 'admin'

class User(BaseModel):
    """ข้อมูล user ที่ส่งกลับ (ไม่รวม password)"""
    user_id: int
    username: str
    role: str

class UserLogin(BaseModel):
    """payload สำหรับล็อกอิน"""
    username: str
    password: str

class Token(BaseModel):
    """ตัวอย่าง token response (ใน production ควรใช้ JWT)"""
    access_token: str
    token_type: str
# ----------------------------
# Models (Pydantic) – ใช้ตรวจสอบข้อมูลเข้า-ออก
# ----------------------------
class Asset(BaseModel):
    """ทรัพย์สินในระบบ"""
    asset_id: Optional[int]
    name: str
    type: str
    status: str = "idle"
    created_at: Optional[datetime]
    updated_at: Optional[datetime]

class GateDirection(str, Enum):
    in_ = "in"
    out = "out"
    gate = "gate"

# Models
class TagOp(BaseModel):
    """payload สำหรับลงทะเบียน ยืม คืน tag"""
    tag_id: str
    action: Literal['register','borrow','return']
    asset_id: Optional[int] = None      # ใช้ตอน register หรือ bind พร้อมกัน
    operator: str                       # ชื่อผู้ดำเนินการ (admin/system)
    borrower: Optional[str] = None      # ชื่อผู้ยืม (required เมื่อ action='borrow')
    timestamp: Optional[datetime] = None
class Location(BaseModel):
    location_id: int
    name: str
    description: Optional[str]
    direction: GateDirection
    ip_address: str
    port: int
    timeout: int

class ScanModel(BaseModel):
    """ข้อมูลสแกนจากมือถือ (handheld scanner)"""
    tag_id: str
    timestamp: datetime
    operator: str

class Movement(BaseModel):
    """ประวัติการเคลื่อนย้าย asset"""
    movement_id: Optional[int]
    asset_id: int
    from_location_id: Optional[int]
    to_location_id: Optional[int]  # ปรับจาก int → Optional[int] เพื่อรองรับ NULL
    timestamp: datetime
    operator: str
    event_type: str   # 'enter' | 'exit' | 'move'

class Notification(BaseModel):
    """แจ้งเตือน (alarm/notification)"""
    notif_id: Optional[int]
    tag_id: str
    message: str
    status: str = "new"
    timestamp: Optional[datetime]

class AckModel(BaseModel):
    """payload สำหรับ ack แจ้งเตือน"""
    operator: str

class ScannerConfig(BaseModel):
    key: str                # เช่น "RfPower", "WorkMode", "FreqBand", "FreqStart"
    value: str              # ค่าพารามิเตอร์
    description: Optional[str] = None

class SystemConfig(BaseModel):
    """ค่าคอนฟิกระบบ (Space key, thresholds)"""
    key: str
    value: str
    description: Optional[str]

class Tag(BaseModel):
    tag_id: str
    status: str = "idle"
    asset_id: Optional[int] = None
    current_location_id: Optional[int] = None   # <----- เพิ่มตรงนี้

class BindModel(BaseModel):
    """payload สำหรับ bind tag กับ asset"""
    asset_id: int

class AssetDetail(Asset):
    """Asset พร้อมรายละเอียด tags และ movements"""
    tags: List[Tag]
    movements: List[Movement]
# ----------------------------
# API Endpoints: User Management
# ----------------------------

@app.post("/api/users", response_model=User)
def create_user(u: UserCreate):
    """
    POST /api/users – ลงทะเบียน user ใหม่
    จะ hash รหัสผ่านก่อนเก็บในฐานข้อมูล
    """
    conn = get_db_connection(); cur = conn.cursor()
    hashed_pw = pwd_context.hash(u.password)
    try:
        cur.execute(
            "INSERT INTO users (username,password,role,created_at) "
            "VALUES (%s,%s,%s,NOW())",
            (u.username, hashed_pw, u.role)
        )
        conn.commit()
        uid = cur.lastrowid
    except mysql.connector.IntegrityError:
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Username already exists")
    cur.close(); conn.close()
    return {"user_id": uid, "username": u.username, "role": u.role}

@app.post("/api/login", response_model=Token)
def login(login: UserLogin):
    """
    POST /api/login – ตรวจสอบ username/password
    ตัวอย่างนี้จะคืน access_token แบบ simple string
    (ใน production ให้ใช้ JWT หรือ OAuth2)
    """
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute(
        "SELECT user_id,username,password,role FROM users WHERE username=%s",
        (login.username,)
    )
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row or not pwd_context.verify(login.password, row["password"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    # สร้าง token กลางๆ เพื่อ return (ใช้ JWT ในระบบจริง)
    token_str = f"{row['username']}:{row['role']}:{row['user_id']}"
    return {"access_token": token_str, "token_type": "bearer"}
# ----------------------------
# API Endpoints
# ----------------------------

@app.get("/api/assets", response_model=List[Asset])
def list_assets():
    """GET /api/assets – ดึงรายการทรัพย์สินทั้งหมด"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM assets")
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

@app.post("/api/assets", response_model=Asset)
def create_asset(a: Asset):
    """POST /api/assets – ลงทะเบียนทรัพย์สินใหม่"""
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute(
        "INSERT INTO assets (name,type,status,created_at) "
        "VALUES (%s,%s,%s,NOW())",
        (a.name, a.type, a.status)
    )
    conn.commit()
    aid = cur.lastrowid                # เก็บ ID ที่เพิ่งสร้าง
    cur.close(); conn.close()
    a.asset_id = aid
    return a

@app.get("/api/assets/{asset_id}", response_model=AssetDetail)
def get_asset(asset_id: int):
    """
    GET /api/assets/{asset_id} – 
    ดึงรายละเอียดทรัพย์สิน พร้อมข้อมูล RFID tags ที่ bind 
    และ movement history
    """
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    # 1) ดึงข้อมูล asset
    cur.execute("SELECT * FROM assets WHERE asset_id=%s", (asset_id,))
    asset = cur.fetchone()
    if not asset:
        cur.close(); conn.close()
        raise HTTPException(404, "Asset not found")
    # 2) ดึง tag ที่ผูกกับ asset นี้
    cur.execute(
        "SELECT tag_id, status, asset_id FROM tags WHERE asset_id=%s",
        (asset_id,)
    )
    tags = cur.fetchall()
    # 3) ดึง movement history
    cur.execute(
        "SELECT * FROM movements WHERE asset_id=%s ORDER BY timestamp DESC",
        (asset_id,)
    )
    movements = cur.fetchall()
    cur.close(); conn.close()
    # รวมผลลัพธ์แล้ว return
    return {
        **asset,
        "tags": tags,
        "movements": movements
    }

@app.put("/api/assets/{asset_id}", response_model=Asset)
def update_asset(asset_id: int, a: Asset):
    """PUT /api/assets/{asset_id} – แก้ไขข้อมูลทรัพย์สิน"""
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute(
        "UPDATE assets SET name=%s,type=%s,status=%s,updated_at=NOW() "
        "WHERE asset_id=%s",
        (a.name, a.type, a.status, asset_id)
    )
    conn.commit()
    cur.close(); conn.close()
    return {**a.dict(), "asset_id": asset_id}

@app.delete("/api/assets/{asset_id}")
def delete_asset(asset_id: int):
    """DELETE /api/assets/{asset_id} – ลบทรัพย์สิน"""
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute("DELETE FROM assets WHERE asset_id=%s", (asset_id,))
    conn.commit()
    cur.close(); conn.close()
    return {"message": "Asset deleted"}

# /api/locations
@app.get("/api/locations", response_model=List[Location])
def list_locations():
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute("""
      SELECT location_id,name,description,direction,ip_address,port,timeout 
      FROM locations
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

@app.post("/api/locations/{loc_id}/scan", response_model=Movement)
def scan_at_location(loc_id: int, s: ScanModel):
    """
    POST /api/locations/{loc_id}/scan –
    ถ้า tag ถูกสแกนจาก reader ตัวนี้ (loc_id) ให้ถือว่าอยู่ใน location A
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)

    # 1) หา asset_id จาก tag
    cur.execute("SELECT asset_id, current_location_id FROM tags WHERE tag_id=%s", (s.tag_id,))
    row = cur.fetchone()
    if not row or not row["asset_id"]:
        cur.close(); conn.close()
        raise HTTPException(404, "Tag not bound to any asset")
    aid = row["asset_id"]
    prev_loc = row["current_location_id"]

    # 2) ถ้าสถานที่เดิมต่างจาก loc_id ให้บันทึก movement
    if prev_loc != loc_id:
        cur.execute(
            "INSERT INTO movements "
            "(asset_id, from_location_id, to_location_id, timestamp, operator, event_type) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (aid, prev_loc, loc_id, s.timestamp, s.operator, "enter")
        )
        conn.commit()
    
        # 3) อัปเดต current_location_id ใน tags
        cur.execute(
            "UPDATE tags SET current_location_id=%s WHERE tag_id=%s",
            (loc_id, s.tag_id)
        )
        conn.commit()

    cur.close(); conn.close()

    return Movement(
        movement_id=None,        # หรือดึง cur.lastrowid มาใส่ก็ได้
        asset_id=aid,
        from_location_id=prev_loc,
        to_location_id=loc_id,
        timestamp=s.timestamp,
        operator=s.operator,
        event_type="enter"
    )

# /api/movements
@app.get("/api/movements", response_model=List[Movement])
def list_movements():
    """GET /api/movements – ดึงรายการประวัติการเคลื่อนย้ายทั้งหมด"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    # เรียงตามเวลาล่าสุดก่อน เพื่อให้ดูย้อนหลังได้ง่าย
    cur.execute("""
        SELECT 
            movement_id,
            asset_id,
            from_location_id,
            to_location_id,
            timestamp,
            operator,
            event_type
        FROM movements
        ORDER BY timestamp DESC
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

@app.post("/api/movements", response_model=Movement)
def create_movement(m: Movement):
    """POST /api/movements – บันทึกการเคลื่อนย้ายใหม่"""
    conn = get_db_connection(); cur = conn.cursor()

    # now also insert event_type
    cur.execute(
        "INSERT INTO movements "
        "(asset_id, from_location_id, to_location_id, timestamp, operator, event_type) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (m.asset_id, m.from_location_id, m.to_location_id, m.timestamp, m.operator, m.event_type)
    )
    conn.commit()
    mid = cur.lastrowid                # เก็บ ID ที่เพิ่งสร้าง
    cur.close(); conn.close()

    m.movement_id = mid
    return m

@app.get("/api/movements/{mov_id}", response_model=Movement)
def get_movement(mov_id: int):
    """GET /api/movements/{mov_id} – ดูรายละเอียดการเคลื่อนย้าย"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM movements WHERE movement_id=%s",(mov_id,))
    row=cur.fetchone()
    cur.close(); conn.close()
    if not row:
        raise HTTPException(404,"Movement not found")
    return row

# /api/notifications
@app.get("/api/notifications", response_model=List[Notification])
def list_notifs():
    """GET /api/notifications – ดึงรายการแจ้งเตือนทั้งหมด"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute("""
        SELECT 
            notif_id,
            tag_id,
            message,
            status,
            timestamp
        FROM notifications
        ORDER BY timestamp DESC
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

@app.post("/api/notifications", response_model=Notification)
def create_notif(n: Notification):
    """POST /api/notifications – สร้างการแจ้งเตือนใหม่"""
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute(
        "INSERT INTO notifications (tag_id, message, status, timestamp) VALUES (%s, %s, %s, NOW())",
        (n.tag_id, n.message, n.status)
    )
    conn.commit()
    n.notif_id = cur.lastrowid
    cur.close(); conn.close()
    return n

@app.post("/api/notifications/{notif_id}/ack", response_model=Notification)
def ack_notif(notif_id: int, a: AckModel):
    """POST /api/notifications/{notif_id}/ack – ยืนยันการแจ้งเตือน"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute(
        "UPDATE notifications SET status='ack', timestamp=NOW() WHERE notif_id=%s",
        (notif_id,)
    )
    conn.commit()
    cur.execute(
        "SELECT notif_id, tag_id, message, status, timestamp FROM notifications WHERE notif_id=%s",
        (notif_id,)
    )
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Notification not found")
    return row

# /api/reports
@app.get("/api/reports/summary")
def report_summary():
    """GET /api/reports/summary – สรุปสถานะทรัพย์สิน (count by status and location)"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute("""
        SELECT
            a.status,
            t.current_location_id AS location_id,
            l.name AS location_name,
            COUNT(*) AS cnt
        FROM assets a
        LEFT JOIN tags t ON a.asset_id = t.asset_id
        LEFT JOIN locations l ON t.current_location_id = l.location_id
        GROUP BY a.status, t.current_location_id, l.name
    """)
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

@app.get("/api/reports/history")
def report_history(
    period: str = Query('day', regex='^(day|month|year)$'),
    start_date: date = Query(None),
    end_date: date = Query(None)
):
    """GET /api/reports/history – สรุปจำนวน movement รายวัน/เดือน/ปี"""
    # map period to SQL expression
    fmt_map = {
        'day':    "DATE(timestamp)",
        'month':  "DATE_FORMAT(timestamp, '%%Y-%%m')",
        'year':   "YEAR(timestamp)"
    }
    grp = fmt_map[period]
    sql = f"SELECT {grp} AS period, COUNT(*) AS cnt FROM movements"
    filters, params = [], []
    if start_date:
        filters.append("timestamp >= %s"); params.append(start_date)
    if end_date:
        filters.append("timestamp <= %s"); params.append(end_date)
    if filters:
        sql += " WHERE " + " AND ".join(filters)
    sql += f" GROUP BY {grp} ORDER BY {grp}"

    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute(sql, tuple(params))
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

# /api/scanner-config
@app.get("/api/scanner-config", response_model=List[ScannerConfig])
def get_scanner_config():
    """
    ดึงค่ากำหนด Parameter ของ Scanner Manager จาก Reader จริง (DeviceFullInfo)
    """
    hComm = c_void_p()
    res = api_dev.OpenNetConnection(hComm, b"10.10.100.254", 8899, 3000)
    config = []
    if res == 0:
        try:
            info = DeviceFullInfo()
            res = api_dev.GetDevicePara(hComm, byref(info))
            config = [
                {"key": "WorkMode", "value": str(info.WORKMODE), "description": "โหมดการทำงานของเครื่องอ่าน RFID"},
                {"key": "FreqBand", "value": str(info.REGION), "description": "ย่านความถี่ที่ใช้งาน"},
                {"key": "FreqStart", "value": str(info.STRATFREI[0]), "description": "จุดเริ่มต้นความถี่ (MHz)"},
                {"key": "FreqEnd", "value": str(info.STRATFRED[0]), "description": "จุดสิ้นสุดความถี่ (MHz)"},
                {"key": "StepFreq", "value": str(info.STEPFRE[0]), "description": "ขนาดช่วงความถี่ (MHz)"},
                {"key": "ANT", "value": str(info.ANT), "description": "จำนวนเสาอากาศที่เปิดใช้งาน"},
                {"key": "INTERFACE", "value": str(hex(info.INTERFACE)), "description": "ประเภทการเชื่อมต่อกับเครื่องอ่าน"},
                {"key": "BAUDRATE", "value": str(info.BAUDRATE), "description": "ความเร็วสื่อสาร (baud)"},
                {"key": "RfPower", "value": str(info.RFIDPOWER), "description": "กำลังส่งสัญญาณ RFID (dBm)"},
                # เพิ่ม field อื่นๆ ตามความจำเป็น
            ]
        except Exception as e:
            print("GetDevicePara error:", e)
            return []
        finally:
            api_dev.CloseDevice(hComm)
    return config

@app.put("/api/scanner-config", response_model=ScannerConfig)
def set_scanner_workmode(cfg: ScannerConfig):
    """
    ตั้งค่า WORKMODE ของเครื่องอ่าน RFID
    -----------------------------------------------
    - WORKMODE: 0=Answer, 1=Active, 2=Trigger
    -----------------------------------------------
    """
    hComm = c_void_p()
    res = api_dev.OpenNetConnection(hComm, b"10.10.100.254", 8899, 3000)
    if res != 0:
        raise HTTPException(500, f"Connect reader failed: {res}")
    try:
        # ดึงค่าพารามิเตอร์ปัจจุบัน
        info = DeviceFullInfo()
        res = api_dev.GetDevicePara(hComm, byref(info))
        if res != 0:
            raise HTTPException(500, f"GetDevicePara failed: {res}")

        # อัปเดตค่าตาม cfg.key/cfg.value
        if cfg.key == "WorkMode":
            info.WORKMODE = int(cfg.value)
        elif cfg.key == "FreqBand":
            info.REGION = int(cfg.value, 16) if "x" in cfg.value else int(cfg.value)
        elif cfg.key == "FreqStart":
            val = int(cfg.value)
            info.STRATFREI[0] = (val >> 8) & 0xFF  # high byte
            info.STRATFREI[1] = val & 0xFF         # low byte
        elif cfg.key == "FreqEnd":
            val = int(cfg.value)
            info.STRATFRED[0] = (val >> 8) & 0xFF  # high byte
            info.STRATFRED[1] = val & 0xFF         # low byte
        elif cfg.key == "RfPower":
            info.RFIDPOWER = int(cfg.value)
        elif cfg.key == "INTERFACE":
            info.INTERFACE = int(cfg.value, 16) if "x" in cfg.value else int(cfg.value)
        elif cfg.key == "BAUDRATE":
            info.BAUDRATE = int(cfg.value)
        else:
            raise HTTPException(400, f"Unsupported key: {cfg.key}")

        param = DeviceFullInfo(
            info.DEVICEARRD,
            info.RFIDPRO,
            info.WORKMODE, 
            info.INTERFACE,
            info.BAUDRATE,
            info.WGSET,
            info.ANT,
            info.REGION,
            info.STRATFREI,
            info.STRATFRED,
            info.STEPFRE,
            info.CN,
            info.RFIDPOWER,
            info.INVENTORYAREA,
            info.QVALUE,
            info.SESSION,
            info.ACSADDR,
            info.ACSDATALEN,
            info.FILTERTIME,
            info.TRIGGLETIME,
            info.BUZZERTIME,
            info.INTERNELTIME
        )

        
        res = api_dev.SetDevicePara(hComm, (param))
        if res != 0:
            raise HTTPException(500, f"SetDevicePara failed: {res}")
        return cfg
    except Exception as e:
        raise HTTPException(500, f"SetDevicePara error: {e}")
    finally:
        api_dev.CloseDevice(hComm)
        raise HTTPException(200, "successfully set WORKMODE")

# /api/system/config
@app.get("/api/system/config", response_model=List[SystemConfig])
def get_system_config():
    """GET /api/system/config – ดึงค่าคอนฟิกของระบบ"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute("SELECT * FROM system_config")
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

@app.put("/api/system/config", response_model=SystemConfig)
def update_system_config(cfg: SystemConfig):
    """PUT /api/system/config – แก้ไขค่าคอนฟิกของระบบ"""
    conn = get_db_connection(); cur = conn.cursor()
    cur.execute(
        "REPLACE INTO system_config (key,value,description) VALUES (%s,%s,%s)",
        (cfg.key,cfg.value,cfg.description)
    )
    conn.commit()
    cur.close(); conn.close()
    return cfg

# /api/tags
@app.get("/api/tags", response_model=List[Tag])
def list_tags():
    """GET /api/tags – ดึงรายการ RFID tags ทั้งหมด"""
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    cur.execute("SELECT tag_id, status, asset_id, current_location_id FROM tags")
    rows = cur.fetchall()
    cur.close(); conn.close()
    return rows

@app.post("/api/tags", response_model=Tag)
def tag_operation(op: TagOp):
    """
    POST /api/tags – ลงทะเบียน (register), ยืม (borrow) หรือ คืน (return) tag
    action:
      - register: สร้าง tag ใหม่ หรือ update binding
      - borrow: ยืม asset ที่ bind กับ tag นี้ (status → 'borrowed')
      - return: คืน asset (status → 'idle')
    """
    conn = get_db_connection(); cur = conn.cursor(dictionary=True)
    ts = op.timestamp or datetime.now()

    if op.action == 'register':
        cur.execute(
            "INSERT INTO tags (tag_id,status,asset_id) VALUES (%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE status=%s,asset_id=%s",
            (op.tag_id, 'idle', op.asset_id, 'idle', op.asset_id)
        )

    elif op.action == 'borrow':
        if not op.borrower:
            raise HTTPException(status_code=400, detail="Missing borrower name")
        # ตรวจสอบ tag bind กับ asset
        cur.execute("SELECT asset_id FROM tags WHERE tag_id=%s", (op.tag_id,))
        row = cur.fetchone()
        if not row or not row['asset_id']:
            raise HTTPException(status_code=404, detail="Tag not bound to any asset")
        aid = row['asset_id']
        # ปรับสถานะ
        cur.execute("UPDATE tags   SET status='borrowed' WHERE tag_id=%s", (op.tag_id,))
        cur.execute("UPDATE assets SET status='borrowed' WHERE asset_id=%s", (aid,))
        # บันทึก movement
        cur.execute(
            "INSERT INTO movements "
            "(asset_id,from_location_id,to_location_id,timestamp,operator,event_type) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (aid, None, None, ts, op.borrower, "borrow")
        )

    elif op.action == 'return':
        # ตรวจสอบ tag bind กับ asset
        cur.execute("SELECT asset_id FROM tags WHERE tag_id=%s", (op.tag_id,))
        row = cur.fetchone()
        if not row or not row['asset_id']:
            raise HTTPException(status_code=404, detail="Tag not bound to any asset")
        aid = row['asset_id']
        # ปรับสถานะ
        cur.execute("UPDATE tags   SET status='idle' WHERE tag_id=%s", (op.tag_id,))
        cur.execute("UPDATE assets SET status='idle' WHERE asset_id=%s", (aid,))
        # บันทึก movement
        cur.execute(
            "INSERT INTO movements "
            "(asset_id,from_location_id,to_location_id,timestamp,operator,event_type) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (aid, None, None, ts, op.operator, "return")
        )

    else:
        raise HTTPException(status_code=400, detail="Unsupported action")

    conn.commit()
    # โหลดข้อมูลปัจจุบันของ tag
    cur.execute(
        "SELECT tag_id,status,asset_id,current_location_id FROM tags WHERE tag_id=%s",
        (op.tag_id,)
    )
    tag = cur.fetchone()
    cur.close(); conn.close()
    return tag

@app.post("/api/tags/{tag_id}/bind", response_model=Tag)
def bind_tag(tag_id: str, b: BindModel):
    conn = get_db_connection(); cur = conn.cursor()
    # 1) ผูก tag กับ asset
    cur.execute(
        "UPDATE tags SET asset_id=%s, status='in_use' WHERE tag_id=%s",
        (b.asset_id, tag_id)
    )
    conn.commit()

    # 2) ซิงก์สถานะ asset ให้เป็น in_use
    cur.execute(
        "UPDATE assets SET status='in_use' WHERE asset_id=%s",
        (b.asset_id,)
    )
    conn.commit()

    # 3) โหลดข้อมูลกลับส่งให้ client
    cur.execute(
        "SELECT tag_id, status, asset_id FROM tags WHERE tag_id=%s",
        (tag_id,)
    )
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row:
        raise HTTPException(404, "Tag not found")
    return {"tag_id": row[0], "status": row[1], "asset_id": row[2]}

@app.post("/api/tags/{tag_id}/unbind", response_model=Tag)
def unbind_tag(tag_id: str):
    conn = get_db_connection(); cur = conn.cursor()
    # 1) อ่าน asset เก่าไว้ก่อนจะ unbind
    cur.execute("SELECT asset_id FROM tags WHERE tag_id=%s", (tag_id,))
    prev = cur.fetchone()
    prev_asset = prev[0] if prev else None

    # 2) ยกเลิก binding และเซ็ต tag.status = idle
    cur.execute(
        "UPDATE tags SET asset_id=NULL, status='idle' WHERE tag_id=%s",
        (tag_id,)
    )
    conn.commit()

    # 3) ซิงก์สถานะ asset กลับเป็น idle
    if prev_asset:
        cur.execute(
            "UPDATE assets SET status='idle' WHERE asset_id=%s",
            (prev_asset,)
        )
        conn.commit()

    # 4) โหลดข้อมูลกลับส่งให้ client
    cur.execute(
        "SELECT tag_id, status, asset_id FROM tags WHERE tag_id=%s",
        (tag_id,)
    )
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row:
        raise HTTPException(404, "Tag not found")
    return {"tag_id": row[0], "status": row[1], "asset_id": row[2]}

@app.get("/api/scan")
def scan_rfid():
    """
    GET /api/scan
    - สแกน RFID 5 วินาที
    - เพิ่ม tag ใหม่ลง DB
    - อัปเดตตำแหน่ง tag ที่เจอ
    - ลบ tag ที่ไม่เจอออก (current_location_id = NULL)
    - บันทึก movement enter/exit
    """
    hComm = c_void_p()
    res = api_dev.OpenNetConnection(hComm, b"10.10.100.254", 8899, 3000)
    if res != 0:
        return {"error": f"Cannot connect to reader: {res}"}

    conn = cur = None
    try:
        # 1) Inventory 5 วินาที
        inv = InventoryThread(hComm, timeout=1000)
        inv.start()
        time.sleep(5)
        inv.terminate()
        inv.join()
        scanned = set(inv.info or [])

        conn = get_db_connection()
        cur = conn.cursor(dictionary=True)

        # 2) ดึง tag ปัจจุบันในระบบ
        cur.execute("SELECT tag_id, asset_id, current_location_id FROM tags")
        prev_tags = {r["tag_id"]: r for r in cur.fetchall()}

        loc_id = 1  # ถ้าต้องการกำหนด location แบบคงที่
        now = datetime.now()

        # 3) เพิ่ม tag ใหม่ + อัปเดต current_location_id
        for tag_id in scanned:
            cur.execute("INSERT IGNORE INTO tags (tag_id) VALUES (%s)", (tag_id,))
            cur.execute(
                "UPDATE tags SET current_location_id=%s WHERE tag_id=%s",
                (loc_id, tag_id)
            )

        # 4) Enter ของ tag ใหม่
        for tag_id in scanned - set(prev_tags.keys()):
            cur.execute("SELECT asset_id FROM tags WHERE tag_id=%s", (tag_id,))
            r2 = cur.fetchone()
            if r2 and r2["asset_id"] is not None:
                aid = r2["asset_id"]
                cur.execute("ALTER TABLE movements MODIFY COLUMN from_location_id INT NULL")
                cur.execute(
                    "INSERT INTO movements "
                    "(asset_id, from_location_id, to_location_id, timestamp, operator, event_type) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (aid, None, loc_id, now, "system", "enter")
                )
                # ซิงก์สถานะ asset → in_use
                cur.execute(
                    "UPDATE assets SET status='in_use' WHERE asset_id=%s",
                    (aid,)
                )

        # 5) Exit ของ tag เดิมที่ไม่เจอแล้ว
        for tag_id, tag_info in prev_tags.items():
            if tag_id not in scanned and tag_info["current_location_id"] == loc_id:
                aid = tag_info["asset_id"]
                cur.execute("ALTER TABLE movements MODIFY COLUMN to_location_id   INT NULL")
                if aid is not None:
                    cur.execute(
                        "INSERT INTO movements "
                        "(asset_id, from_location_id, to_location_id, timestamp, operator, event_type) "
                        "VALUES (%s,%s,%s,%s,%s,%s)",
                        (aid, loc_id, None, now, "system", "exit")
                    )
                    # ซิงก์สถานะ asset → idle
                    cur.execute(
                        "UPDATE assets SET status='idle' WHERE asset_id=%s",
                        (aid,)
                    )
                # เคลียร์ current_location_id บน tags
                cur.execute(
                    "UPDATE tags SET current_location_id=NULL WHERE tag_id=%s",
                    (tag_id,)
                )

        conn.commit()

        return {
            "status": "success",
            "tags_found": list(scanned),
            "tags_added": list(scanned - set(prev_tags.keys())),
            "tags_removed": [
                tag_id for tag_id in prev_tags.keys()
                if tag_id not in scanned and prev_tags[tag_id]["current_location_id"] == loc_id
            ]
        }

    except Exception as e:
        if conn:
            conn.rollback()
        return {"error": str(e)}
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()
        api_dev.CloseDevice(hComm)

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
print("=== REGISTERED ROUTES DEBUG ===")
for route in app.routes:
    if hasattr(route, 'path') and hasattr(route, 'methods'):
        if '/tags' in route.path and 'authorize' in route.path:
            print(f"🎯 AUTHORIZE ROUTE: {route.path} - {list(route.methods)}")
        elif '/api/tags' in route.path:
            print(f"📝 TAG ROUTE: {route.path} - {list(route.methods)}")
print("=====================================")


