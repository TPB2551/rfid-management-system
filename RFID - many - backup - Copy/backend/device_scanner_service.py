"""
Standalone scanner service สำหรับ device เดียว
รันแยก process ต่อ device
"""
import sys
import time
import json
import logging
from multiprocessing import Queue, Process
from uhf.handle import Api
from uhf.struct import TagInfo, GetDeviceInfo as GDI_Struct
from ctypes import c_void_p, c_byte, pointer
import argparse
import queue as _queue

logger = logging.getLogger(__name__)

class DeviceScannerService:
    def __init__(self, device_config):
        self.device_id = device_config['device_id']
        self.location_id = device_config['location_id']
        self.connection_type = device_config['connection_type']
        self.connection_info = device_config['connection_info']
        self.api = Api()
        self.hComm = None
        self.is_connected = False
        self.running = True
        # อ่านค่าที่ส่งมาจาก main process (ถ้ามี)
        self.scan_interval = float(device_config.get('scan_interval', 0.3))
        self.db_update_interval = float(device_config.get('db_update_interval', 1.0))
        self.result_queue = None
        self.cmd_queue = None

    def get_device_sn_internal(self):
        """ดึง SN จริงจากเครื่องภายใน subprocess"""
        max_retries = 3
        
        for attempt in range(max_retries):
            try:
                if attempt > 0:
                    time.sleep(1.0)
                    
                # ใช้ GetDeviceInfo แทน GetDevicePara
                dev_info = GDI_Struct()
                res = self.api.GetDeviceInfo(self.hComm, pointer(dev_info))
                
                if res != 0:
                    logger.warning(f"GetDeviceInfo failed (attempt {attempt + 1}): {res}")
                    continue
                
                # ตรวจสอบค่าที่ dev_info.DeviceSN
                if all(b == 0 for b in dev_info.DeviceSN):
                    logger.warning(f"DeviceSN is all zeros (attempt {attempt + 1})")
                    if attempt == max_retries - 1:
                        return None
                    continue
                
                # ดึงค่า DeviceSN และแปลงเป็น string
                device_sn = ''.join(f"{b:02X}" for b in dev_info.DeviceSN)
                logger.info(f"Device {self.device_id} real SN: {device_sn}")
                return device_sn
            
            except Exception as e:
                logger.error(f"Error retrieving DeviceSN (attempt {attempt + 1}): {e}")
                if attempt == max_retries - 1:
                    return None
                continue
        
        return None
        
    def connect(self):
        """เชื่อมต่อ device และดึง SN จริง"""
        try:
            h = c_void_p()
            
            if self.connection_type == "com":
                com_port, baud_rate = self.connection_info.split('@')
                baud_rate = int(baud_rate)
                port_bytes = com_port.encode('ascii')
                baud_code_map = {9600: 0x00, 19200: 0x01, 38400: 0x02, 57600: 0x03, 115200: 0x04}
                baud_code = baud_code_map.get(baud_rate, 0x04)
                res = self.api.OpenDevice(h, port_bytes, c_byte(baud_code))
            else:
                ip, port = self.connection_info.split(':')
                port = int(port)
                ip_bytes = ip.encode('ascii')
                res = self.api.OpenNetConnection(h, ip_bytes, port, 5000)
            
            if res == 0 and h.value:
                self.hComm = h
                self.is_connected = True
                
                # ดึง SN จริงจากเครื่อง
                try:
                    real_sn = self.get_device_sn_internal()
                    if real_sn:
                        self.real_sn = str(real_sn)
                    else:
                        self.real_sn = None
                except Exception as e:
                    logger.error(f"Device {self.device_id} SN detection failed: {e}")
                    self.real_sn = None
                
                logger.info(f"Device {self.device_id} connected successfully")
                return True
            else:
                logger.error(f"Device {self.device_id} connection failed: {res}")
                return False
                
        except Exception as e:
            logger.error(f"Device {self.device_id} connection error: {e}")
            return False
    
    def scan_loop(self, result_queue, cmd_queue):
        """หลักของการสแกน — ใช้ self.scan_interval แทนค่าคงที่"""
        self.result_queue = result_queue
        self.cmd_queue = cmd_queue
        
        while self.running and self.is_connected:
            try:
                # ตรวจสอบคำสั่งจาก parent (non-blocking) - ย้ายมาด้านบน
                cmd = None
                try:
                    # เช็คคำสั่งก่อนทำ scan หลัก
                    cmd = self.cmd_queue.get_nowait()
                except _queue.Empty:
                    cmd = None
                except Exception as e:
                    logger.debug(f"Device {self.device_id} cmd_queue error: {e}")
                    cmd = None

                if cmd:
                    #logger.info(f"Device {self.device_id} received command: {cmd}")
                    if isinstance(cmd, dict) and cmd.get('cmd') == 'get_params':
                        # อ่านพารามิเตอร์ปัจจุบันจากอุปกรณ์แล้วส่งกลับ
                        try:
                            #logger.info(f"Device {self.device_id} processing get_params...")
                            from uhf.struct import DeviceFullInfo
                            from ctypes import byref
                            info = DeviceFullInfo()
                            res = self.api.GetDevicePara(self.hComm, byref(info))
                            if res == 0:
                                params = {
                                    'WORKMODE': info.WORKMODE,
                                    'REGION': info.REGION,
                                    'RFIDPOWER': info.RFIDPOWER,
                                    'ANT': info.ANT,
                                    'QVALUE': info.QVALUE,
                                    'SESSION': info.SESSION,
                                    'INTERFACE': hex(info.INTERFACE),
                                    'BAUDRATE': info.BAUDRATE,
                                    'FILTERTIME': info.FILTERTIME,
                                    'BUZZERTIME': info.BUZZERTIME
                                }
                                response = {'cmd': 'params', 'device_id': self.device_id, 'params': params, 'timestamp': time.time()}
                                self.result_queue.put(response, timeout=1.0)
                                #logger.info(f"Device {self.device_id} sent params response: {len(params)} parameters")
                            else:
                                response = {'cmd': 'params', 'device_id': self.device_id, 'error': f'GetDevicePara failed: {res}', 'timestamp': time.time()}
                                self.result_queue.put(response, timeout=1.0)
                                logger.error(f"Device {self.device_id} GetDevicePara failed: {res}")
                        except Exception as e:
                            response = {'cmd': 'params', 'device_id': self.device_id, 'error': str(e), 'timestamp': time.time()}
                            self.result_queue.put(response, timeout=1.0)
                            logger.error(f"Device {self.device_id} get_params exception: {e}")
                        # หลังจากตอบคำสั่งแล้ว ให้สานงานสแกนต่อ (ไม่หยุด subprocess)
                        continue  # ข้ามการสแกนรอบนี้ ให้ตอบคำสั่งก่อน

                # --- existing scanning logic ---
                collected = set()
                # เริ่ม inventory
                res = self.api.InventoryContinue(self.hComm, 0, None)
                if res != 0:
                    logger.debug(f"Device {self.device_id} InventoryContinue failed: {res}")
                    time.sleep(0.1)
                    continue
                # อ่าน tags — เวลาการอ่านใช้ scan_interval (หรือ cap ที่เล็กสุดถ้าต้องการ)
                scan_start = time.time()
                read_window = max(0.05, min(self.scan_interval, 0.5))
                while time.time() - scan_start < read_window:
                    try:
                        tagInfo = TagInfo()
                        r = self.api.GetTagUii(self.hComm, tagInfo, 20)
                        if r == 0:
                            if 1 <= tagInfo.m_ant <= 4:
                                length = tagInfo.m_len
                                raw = list(tagInfo.m_code)[:length]
                                code = ''.join(f"{b:02X}" for b in raw)
                                collected.add(code.upper())
                        elif r == -249:
                            break
                        elif r == -238:
                            continue
                        else:
                            continue
                    except Exception:
                        break
                # หยุด inventory
                try:
                    self.api.InventoryStop(self.hComm, 50)
                except:
                    pass
                if collected:
                    try:
                        result_data = {
                            'device_id': self.device_id,
                            'location_id': self.location_id,
                            'tags': list(collected),
                            'timestamp': time.time(),
                            'real_sn': getattr(self, 'real_sn', None)
                        }
                        result_queue.put(result_data, timeout=0.1)
                    except:
                        pass
                # ใช้ scan_interval เป็น delay ระหว่างรอบ
                time.sleep(self.scan_interval)
            except Exception as e:
                logger.error(f"Device {self.device_id} scan error: {e}")
                time.sleep(1.0)
    
    def disconnect(self):
        """ตัดการเชื่อมต่อ"""
        self.running = False
        if self.hComm and self.hComm.value:
            try:
                self.api.CloseDevice(self.hComm)
            except:
                pass
        self.is_connected = False

def run_device_scanner(device_config, result_queue, cmd_queue):
    """Entry point สำหรับ subprocess"""
    logging.basicConfig(level=logging.INFO)
    logger.info(f"Starting scanner service for device {device_config['device_id']}")
    
    service = DeviceScannerService(device_config)
    
    # ส่งสถานะการเชื่อมต่อกลับไป main process
    if service.connect():
        # ส่งสัญญาณว่าเชื่อมต่อสำเร็จ
        result_queue.put({
            'device_id': service.device_id,
            'status': 'connected',
            'real_sn': getattr(service, 'real_sn', None),
            'timestamp': time.time()
        })
        
        # เริ่มสแกน (ส่ง cmd_queue เข้าไปด้วย)
        service.scan_loop(result_queue, cmd_queue)
    else:
        # ส่งสัญญาณว่าเชื่อมต่อล้มเหลว
        result_queue.put({
            'device_id': service.device_id,
            'status': 'connection_failed',
            'timestamp': time.time()
        })
    
    service.disconnect()

if __name__ == "__main__":
    # สำหรับทดสอบ standalone
    parser = argparse.ArgumentParser()
    parser.add_argument('--device-id', type=int, required=True)
    parser.add_argument('--location-id', type=int, required=True)
    parser.add_argument('--connection-type', required=True)
    parser.add_argument('--connection-info', required=True)
    args = parser.parse_args()
    
    config = {
        'device_id': args.device_id,
        'location_id': args.location_id,
        'connection_type': args.connection_type,
        'connection_info': args.connection_info
    }
    
    from multiprocessing import Queue
    q = Queue()
    cmdq = Queue()
    run_device_scanner(config, q, cmdq)