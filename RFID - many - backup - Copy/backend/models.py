from datetime import datetime, date
from enum import Enum
from typing import List, Optional
from pydantic import BaseModel

# ----------------------------
# Models: User & Login
# ----------------------------
class UserCreate(BaseModel):
    """payload สำหรับสร้าง user ใหม่"""
    username: str
    password: str
    full_name: Optional[str] = None
    email: Optional[str] = None

class User(BaseModel):
    """ข้อมูล user ที่ส่งกลับ (ไม่รวม password)"""
    user_id: Optional[int]
    username: str
    full_name: Optional[str] = None
    email: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

class UserLogin(BaseModel):
    """payload สำหรับล็อกอิน"""
    username: str
    password: str

class Token(BaseModel):
    """ตัวอย่าง token response (ใน production ควรใช้ JWT)"""
    access_token: str
    token_type: str = "bearer"

# ----------------------------
# Models for scan endpoint
# ----------------------------
class ScanResult(BaseModel):
    """ผลลัพธ์สรุปการรัน scan RFID"""
    status: str
    tags_found: List[str]
    tags_added: List[str]
    tags_removed: List[str]

# ----------------------------
# Models (Pydantic) – ใช้ตรวจสอบข้อมูลเข้า-ออก
# ----------------------------
class TagStatus(str, Enum):
    idle = "idle"
    available = "available"
    in_use = "in_use"
    borrowed = "borrowed"
    removed = "removed"


class AssetStatus(str, Enum):
    idle = "idle"
    in_use = "in_use"
    borrowed = "borrowed"
    maintenance = "maintenance"


class NotificationStatus(str, Enum):
    new = "new"
    read = "read"
    ack = "ack"


class MovementEvent(str, Enum):
    enter = "enter"
    exit = "exit"
    move = "move"
    borrow = "borrow"
    return_ = "return"


class LocationDirection(str, Enum):
    in_ = "in"
    out = "out"
    gate = "gate"

class AssetCreate(BaseModel):
    name: str
    type: str
    status: str = "idle"

class Asset(BaseModel):
    """ทรัพย์สินในระบบ"""
    asset_id: int
    name: str
    type: str
    status: str
    created_at: datetime
    updated_at: Optional[datetime] = None
    
    class Config:
        from_attributes = True

class AssetDetail(Asset):
    """Asset พร้อมรายละเอียด tags และ movements"""
    tags: List["Tag"] = []
    movements: List["Movement"] = []

class Tag(BaseModel):
    tag_id: str
    status: Optional[str] = None
    asset_id: Optional[int] = None
    current_location_id: Optional[int] = None
    last_seen: Optional[datetime] = None
    authorized: Optional[bool] = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

class TagOp(BaseModel):
    """payload สำหรับลงทะเบียน ยืม คืน tag"""
    tag_id: str
    action: str  # register|borrow|return
    asset_id: Optional[int]      # ใช้ตอน register หรือ bind พร้อมกัน
    borrower: Optional[str] = None      # ชื่อผู้ยืม (required เมื่อ action='borrow')
    operator: Optional[str] = None                       # ชื่อผู้ดำเนินการ (admin/system)
    timestamp: Optional[datetime] = None

class BindModel(BaseModel):
    """payload สำหรับ bind tag กับ asset"""
    asset_id: int

class ScanModel(BaseModel):
    """ข้อมูลสแกนจากมือถือ (handheld scanner)"""
    tag_id: str
    operator: Optional[str]
    timestamp: Optional[datetime]

class Movement(BaseModel):
    """ประวัติการเคลื่อนย้าย asset"""
    movement_id: Optional[int]
    asset_id: int
    from_location_id: Optional[int]
    to_location_id: Optional[int]
    timestamp: datetime
    operator: Optional[str]
    event_type: MovementEvent

class Notification(BaseModel):
    """แจ้งเตือน (alarm/notification)"""
    notif_id: Optional[int]
    tag_id: str
    message: str
    status: NotificationStatus = NotificationStatus.new
    timestamp: datetime

class AckModel(BaseModel):
    """payload สำหรับ ack แจ้งเตือน"""
    operator: str

class Location(BaseModel):
    location_id: int
    name: str
    description: Optional[str]
    direction: LocationDirection
    ip_address: Optional[str]
    port: Optional[int]
    timeout: Optional[int]

class SystemConfig(BaseModel):
    key: str
    value: str
    description: Optional[str]

class ScannerConfig(BaseModel):
    key: str
    value: str
    description: Optional[str]

class ReportSummary(BaseModel):
    status: TagStatus
    location_id: Optional[int]
    location_name: str
    cnt: int

class ReportHistory(BaseModel):
    period: str
    cnt: int

class LocationRead(BaseModel):
    id: int
    name: str
    description: Optional[str] = None
    active: bool = True
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True

class NotificationResponse(BaseModel):
    """Response model สำหรับ notifications API"""
    notif_id: int
    type: str
    title: str
    message: str
    asset_id: int
    user_id: int
    location_id: int
    is_read: bool
    is_acknowledged: bool
    timestamp: datetime
    read_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None
    tag_id: str

    class Config:
        from_attributes = True
class ConnectNetworkRequest(BaseModel):
    ip: str = "10.10.100.254"
    port: int = 8899
    timeout: int = 5000

class ConnectSerialRequest(BaseModel):
    port: str = "COM1"
    baudrate: int = 115200

class SetLocationRequest(BaseModel):
    location_id: int

class ChangeLocationRequest(BaseModel):
    location_id: int
# for forward refs
AssetDetail.update_forward_refs()