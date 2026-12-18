"""
 Copyright 2024 vivo Mobile Communication Co., Ltd.
 Licensed under the Apache License, Version 2.0 (the "License");

    http://www.apache.org/licenses/LICENSE-2.0
"""

import asyncio
import ctypes
import os
import pickle
import platform
import re
import shlex
import signal
import socket
import struct
import subprocess
import sys
import threading
import queue
import json
from concurrent.futures import ThreadPoolExecutor
from ctypes import c_char_p, c_void_p, c_int, c_char, c_int, POINTER
from pathlib import Path
from typing import Callable, Optional, Tuple
import logging

_LOGGER = logging.getLogger("py_vhome")
system = platform.system()
machine = platform.machine()
LIBVERSION = "1.1.2"

# C 调用专用单工作线程池。
_c_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vhome_c")
"""
检测机器架构

Args:
 machine (str): 机器的架构名称

Returns:
 str: 规范化的机器架构名称
"""
def detect_arch(machine: str) -> str:
    m = machine.lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("aarch64", "arm64"):
        return "aarch64"
    if m in ("armv7l", "armv7", "armhf"):
        return "armv7"
    if m in ("armv6l", "armv6", "armel"):
        return "armv6"
    if m in ("i386", "i686", "x86"):
        return "x86"
    return m

def safe_process_run(cmd: str, timeout: float = 2.0) -> str:
    
    try:
        mproc = subprocess.run(
            shlex.split(cmd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
            text=True,
        )
        return mproc.stdout or ""
    except Exception as e:
        _LOGGER.error(f"Failed run process: {e}")
        return ""

def detect_libc() -> str:
    
    out = safe_process_run("ldd --version")
    s = out.lower()
    if "musl" in s:
        return "musl"
    if "glibc" in s or "gnu c library" in s or "gnu libc" in s:
        return "glibc"
    
    lname, lver = platform.libc_ver()
    if lname:        
        lname_l = lname.lower()
        if "glibc" in lname_l or "gnu" in lname_l:
            return "glibc"
        if "musl" in lname_l:
            return "musl"
    
    linker_candidates = [
        "/lib/ld-musl-x86_64.so.1",
        "/lib/ld-musl-aarch64.so.1",
        "/lib/ld-musl-armhf.so.1",
        "/lib/ld-musl-arm.so.1",
        "/lib64/ld-linux-x86-64.so.2",
        "/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2",
        "/lib/ld-linux-aarch64.so.1",
        "/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1",
    ]
    for p in linker_candidates:
        if Path(p).exists():
            return "musl" if "musl" in p else "glibc"

    return "unknown"  

def detect_platform() -> Tuple[str, str, Optional[str]]:
    sysplat = sys.platform
    arch = detect_arch(machine)

    if sysplat.startswith("win"):
        return ("windows", arch, None)
    elif sysplat.startswith("linux"):
        libc = detect_libc()
        return ("linux", arch, libc)
    else:
        return (sysplat, arch, libc)

def build_library_filename(base: str, os_name: str, arch: str, libc: Optional[str], libVersion: str) -> str:
    if os_name == "windows":
        # libvhome_windows_x86_64_1.0.0.dll
        return f"{base}_windows_{arch}_{libVersion}.dll"
    elif os_name == "linux":
        if arch == "aarch64":
            # libvhome_linux_aarch64_1.0.0.so
            return f"{base}_linux_musl_aarch64_{libVersion}.so"
        elif arch == "armv7":
            # libvhome_linux_arm7_1.0.0.so
            return f"{base}_linux_musl_armv7_{libVersion}.so"
        elif arch == "armv6":
            # libvhome_linux_arm6_1.0.0.so
            return f"{base}_linux_musl_armv6_{libVersion}.so"
        else:
            libc_tag = libc if libc in ("glibc", "musl") else "unknown"
            #libvhome_linux_glibc_x86_64_1.0.0.so libvhome_linux_musl_x86_64_1.0.0.so
            return f"{base}_linux_{libc_tag}_{arch}_{libVersion}.so"
    else:
        return f"{base}_{os_name}_{arch}_{libVersion}.so"

def lib_name(base_name: str, libVersion: str)-> str:
    os_name, arch, libc = detect_platform()
    return build_library_filename(base_name, os_name, arch, libc, libVersion)


"""void vhome_register_data_callback(void (*cb)(const char* data));"""
DATA_CALLBACK_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_char_p)
_vhome_lib = None


def _load_vhome_lib():
    """在子进程内加载原生库；父进程只做 IPC，不直接加载 .so。"""
    global _vhome_lib
    if _vhome_lib is not None:
        return _vhome_lib

    libpath = os.path.dirname(os.path.abspath(__file__)) + "/" + lib_name(
        "libvhome", LIBVERSION
    )
    try:
        lib = ctypes.CDLL(libpath)
    except OSError as e:
        _LOGGER.error(f"Failed to load library: {e}")
        raise Exception("Failed to load library: {}".format(e))

    """void vhome_init(char *url)"""
    lib.vhome_init.restype = None
    lib.vhome_init.argtypes = [c_void_p]
    """void vhome_deinit(void)"""
    lib.vhome_deinit.restype = None
    lib.vhome_deinit.argtypes = []
    """void vhome_memory_free( void* pData )"""
    lib.vhome_memory_free.argtypes = [c_void_p]
    """char* vhome_get_bind_code_by_mac( char* mac )"""
    lib.vhome_get_bind_code_by_mac.restype = POINTER(c_char)
    lib.vhome_get_bind_code_by_mac.argtypes = [c_char_p]
    """char* vhome_bind( char* bcode, char* mac )"""
    lib.vhome_bind.restype = POINTER(c_char)
    lib.vhome_bind.argtypes = [c_char_p, c_char_p, c_char_p]
    """char* vhome_access_host_get( char* dn )"""
    lib.vhome_access_host_get.restype = POINTER(c_char)
    lib.vhome_access_host_get.argtypes = [c_char_p]
    """char* vhome_sub_devices_register( char* bcode,char* dn,char* mac,char* sub_devices )"""
    lib.vhome_sub_devices_register.restype = POINTER(c_char)
    lib.vhome_sub_devices_register.argtypes = [c_char_p, c_char_p, c_char_p, c_char_p]
    """int vhome_data_upload( char* dn,char* data )"""
    lib.vhome_data_upload.restype = ctypes.c_int
    lib.vhome_data_upload.argtypes = [c_char_p, c_char_p]
    """int vhome_connect( char* ip,int port,char*bcode,char* dn )"""
    lib.vhome_connect.restype = ctypes.c_int
    lib.vhome_connect.argtypes = [c_char_p, c_int, c_char_p, c_char_p]
    """int vhome_disconnect( void )"""
    lib.vhome_disconnect.restype = ctypes.c_int
    lib.vhome_disconnect.argtypes = []
    """char* vhome_so_version(void)"""
    lib.vhome_so_version.restype = POINTER(c_char)
    lib.vhome_so_version.argtypes = []
    """char* vhome_so_build_time(void)"""
    lib.vhome_so_build_time.restype = POINTER(c_char)
    lib.vhome_so_build_time.argtypes = []

    """void vhome_network_shakehand_task_start(void);"""
    lib.vhome_network_shakehand_task_start.restype = None
    lib.vhome_network_shakehand_task_start.argtypes = []
    """void vhome_network_shakehand_task_stop(void);"""
    lib.vhome_network_shakehand_task_stop.restype = None
    lib.vhome_network_shakehand_task_stop.argtypes = []
    """int vhome_send_bind_code_to_app( char *bindCode );"""
    lib.vhome_send_bind_code_to_app.restype = ctypes.c_int
    lib.vhome_send_bind_code_to_app.argtypes = [c_char_p]
    """int get_local_net_target_port(void);"""
    lib.get_local_net_target_port.restype = ctypes.c_int
    lib.get_local_net_target_port.argtypes = []

    """void vhome_register_data_callback(void (*cb)(const char* data));"""
    lib.vhome_register_data_callback.restype = None
    lib.vhome_register_data_callback.argtypes = [DATA_CALLBACK_TYPE]

    _vhome_lib = lib
    return lib


def _recv_exact(sock: socket.socket, size: int):
    chunks = []
    while size:
        chunk = sock.recv(size)
        if not chunk:
            return None
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def _recv_frame(sock: socket.socket):
    header = _recv_exact(sock, 4)
    if header is None:
        return None
    length = struct.unpack("!I", header)[0]
    payload = _recv_exact(sock, length)
    if payload is None:
        return None
    return pickle.loads(payload)


def _send_frame(sock: socket.socket, obj, lock) -> None:
    payload = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    frame = struct.pack("!I", len(payload)) + payload
    with lock:
        sock.sendall(frame)


class VHome:
    def __init__(
        self,
        url: str,
        on_state: Optional[Callable[[dict], None]] = None,
        on_data_received: Optional[Callable[[dict], None]] = None,
        on_local_event: Optional[Callable[[str], None]] = None,
    ):
        """
        初始化方法

        Args:
         on_state (Optional[Callable[[dict], None]]): 状态变化时的回调函数，接收一个字典作为参数
         on_data_received (Optional[Callable[[dict], None]]): 数据接收时的回调函数，接收一个字典作为参数

        Returns:
         None
        """
        _LOGGER.info(f"VHome work on {system}+{machine}")
        self._url = url
        # C->Python 数据队列。用实例属性而非模块级全局，避免多实例/模块重载
        # 时 C 回调与消费线程引用到不同队列
        self._msg_queue = queue.Queue()
        self._on_state = (
            on_state if callable(on_state) else self._default_on_state_callback
        )
        self._on_data = (
            on_data_received
            if callable(on_data_received)
            else self._default_on_data_received_callback
        )
        self._on_local_event = (
            on_local_event
            if callable(on_local_event)
            else self._default_on_local_event_callback
        )
        self._process = None
        self._sock = None
        self._reader_thread = None
        self._send_lock = threading.Lock()
        self._worker_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending = {}
        self._next_request_id = 1
        self._stopping = False
        self._stopping_socks = set()
        self._ready_event = threading.Event()
        self._lib_version = ""
        self._build_time = ""
        self._local_port = 0

        self.start_data_listener()
        if self._start_worker():
            if not self._ready_event.wait(timeout=5.0):
                _LOGGER.warning("vhome worker start timeout")

    def _start_worker(self) -> bool:
        with self._worker_lock:
            if self._stopping:
                return False
            if (
                self._process is not None
                and self._sock is not None
                and self._process.poll() is None
            ):
                return True

            try:
                parent_sock, child_sock = socket.socketpair()
            except OSError as e:
                _LOGGER.error(f"create vhome worker socket failed: {e}")
                return False

            child_fd = child_sock.fileno()
            try:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-u",
                        os.path.abspath(__file__),
                        str(child_fd),
                        self._url,
                        str(os.getpid()),
                    ],
                    pass_fds=(child_fd,),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
            except Exception as e:
                _LOGGER.error(f"start vhome worker failed: {e}")
                parent_sock.close()
                child_sock.close()
                return False

            child_sock.close()
            self._process = process
            self._sock = parent_sock
            self._ready_event = threading.Event()
            reader = threading.Thread(
                target=self._reader_loop,
                args=(parent_sock, process, self._ready_event),
                name="vhome-worker-reader",
                daemon=True,
            )
            self._reader_thread = reader
            reader.start()
            return True

    def _reader_loop(self, sock: socket.socket, process, ready_event) -> None:
        try:
            while True:
                msg = _recv_frame(sock)
                if msg is None:
                    break
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "ready":
                    self._lib_version = msg.get("version", "")
                    self._build_time = msg.get("build_time", "")
                    self._local_port = msg.get("local_port", 0)
                    ready_event.set()
                elif msg_type == "event":
                    data = msg.get("data")
                    if data:
                        self._msg_queue.put(data)
                elif msg_type == "response":
                    request_id = msg.get("id")
                    with self._pending_lock:
                        entry = self._pending.pop(request_id, None)
                    if entry is not None:
                        event, holder, _ = entry
                        holder["result"] = msg.get("result")
                        holder["error"] = msg.get("error")
                        event.set()
        except Exception as e:
            if not self._stopping:
                _LOGGER.warning(f"vhome worker reader failed: {e}")
        finally:
            self._handle_worker_exit(process, sock, ready_event)

    def _handle_worker_exit(self, process, sock: socket.socket, ready_event) -> None:
        returncode = process.poll()
        if returncode is None:
            try:
                returncode = process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                try:
                    process.terminate()
                    returncode = process.wait(timeout=1.0)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
                    returncode = process.poll()
            except Exception:
                returncode = process.poll()

        with self._worker_lock:
            was_current = self._sock is sock
            intentional = sock in self._stopping_socks
            self._stopping_socks.discard(sock)
            if was_current:
                self._sock = None
                if self._process is process:
                    self._process = None

        ready_event.set()
        failed = []
        with self._pending_lock:
            for request_id, entry in list(self._pending.items()):
                if entry[2] is sock:
                    self._pending.pop(request_id, None)
                    failed.append(entry)
        for event, holder, _ in failed:
            holder["error"] = "vhome worker exited"
            event.set()

        try:
            sock.close()
        except OSError:
            pass

        if self._stopping or intentional:
            _LOGGER.info(f"vhome worker stopped, returncode={returncode}")
            return
        if was_current:
            _LOGGER.warning(
                f"vhome worker exited, returncode={returncode}, restarting on next call"
            )
            # 模拟一次连接失败状态，让现有重连/节点拉取流程重新拉起 worker。
            self._msg_queue.put(
                json.dumps(
                    {"type": 0, "state": 1, "payload": {"connect_result": -1}}
                ).encode("utf-8")
            )
        else:
            _LOGGER.info(
                f"stale vhome worker exited, returncode={returncode}"
            )

    def _request(self, method: str, *args, start_worker: bool = True):
        if start_worker:
            if not self._start_worker():
                raise RuntimeError("vhome worker unavailable")

        with self._worker_lock:
            sock = self._sock
            process = self._process
            if sock is None or process is None or process.poll() is not None:
                raise RuntimeError("vhome worker unavailable")
            request_id = self._next_request_id
            self._next_request_id += 1
            event = threading.Event()
            holder = {"result": None, "error": None}
            with self._pending_lock:
                self._pending[request_id] = (event, holder, sock)
            try:
                _send_frame(
                    sock,
                    {
                        "type": "request",
                        "id": request_id,
                        "method": method,
                        "args": list(args),
                    },
                    self._send_lock,
                )
            except Exception as e:
                with self._pending_lock:
                    self._pending.pop(request_id, None)
                raise RuntimeError(f"vhome worker send failed: {e}") from e

        event.wait()
        if holder["error"] is not None:
            raise RuntimeError(str(holder["error"]))
        return holder["result"]

    def _call(self, method: str, default, *args, start_worker: bool = True):
        try:
            return self._request(method, *args, start_worker=start_worker)
        except Exception as e:
            _LOGGER.warning(f"vhome worker call {method} failed: {e}")
            return default

    def close(self) -> None:
        self._stopping = True
        with self._worker_lock:
            sock = self._sock
            process = self._process
            if sock is not None:
                self._stopping_socks.add(sock)
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if process is not None:
            try:
                process.terminate()
                process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    process.wait(timeout=2.0)
                except Exception:
                    pass
            except Exception:
                pass
        with self._worker_lock:
            self._sock = None
            self._process = None
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for event, holder, _ in pending:
            if holder.get("error") is None:
                holder["error"] = "vhome worker stopped"
            event.set()

    def reopen(self) -> bool:
        """允许集成重载后重新拉起已停止的 worker。"""
        with self._worker_lock:
            if self._stopping:
                self._stopping = False
        return self._start_worker()

    def start_data_listener(self):
        thread = threading.Thread(target=self._data_from_c_to_python)
        thread.daemon = True  # 设置为守护线程，以便在主线程结束时自动退出
        thread.start()

    @ctypes.CFUNCTYPE(None, ctypes.c_char_p)
    def log_debug_callback(msg_ptr):
        msg = msg_ptr.decode("utf-8")
        _LOGGER.debug("[Native] %s", msg)

    @ctypes.CFUNCTYPE(None, ctypes.c_char_p)
    def log_info_callback(msg_ptr):
        msg = msg_ptr.decode("utf-8")
        _LOGGER.info("[Native] %s", msg)

    @ctypes.CFUNCTYPE(None, ctypes.c_char_p)
    def log_warning_callback(msg_ptr):
        msg = msg_ptr.decode("utf-8")
        _LOGGER.warning("[Native] %s", msg)

    @ctypes.CFUNCTYPE(None, ctypes.c_char_p)
    def log_error_callback(msg_ptr):
        msg = msg_ptr.decode("utf-8")
        _LOGGER.error("[Native] %s", msg)

    """
    处理默认状态回调

    Args:
     state (dict): 状态信息字典

    Returns:
     None
    """

    def _default_on_state_callback(self, state: dict):
        """默认回调处理"""
        _LOGGER.warning(f"[WARN] 未注册的回调被触发，参数: {state}")

    def _default_on_data_received_callback(self, data: dict):
        """默认回调处理"""
        _LOGGER.warning(f"[WARN] 未注册的回调被触发，参数: {data}")

    def _default_on_local_event_callback(self, state: dict):
        """默认回调处理"""
        _LOGGER.warning(f"[WARN] 未注册的回调被触发，参数: {state}")

    def _data_from_c_to_python(self):
        """消费线程: 从队列取出 C 侧回调投递的数据并分发"""
        _LOGGER.info("开始监听C传过来的数据:_data_from_c_to_python")
        while True:
            try:
                # 阻塞等待 C 侧回调 put 进来的 bytes
                result = self._msg_queue.get()
            except Exception as e:
                _LOGGER.error(f"msg_queue get error: {e}")
                continue
            if not result:
                continue
            try:
                self._dispatch_c_data(result)
            except Exception:
                # 任何一条消息的分发异常都不能让消费线程退出，否则后续
                # 所有 C->Python 数据都会被静默丢弃
                _LOGGER.exception("dispatch c data failed, skip this message")

    def _dispatch_c_data(self, result):
        """解析并按 type 分发。result 是 ctypes 从 c_char_p 拷贝出的 bytes"""
        result_str = result.decode("utf-8")
        _LOGGER.info(f"data from c-so: {result_str}")
        try:
            result_dict = json.loads(result_str)
        except Exception as e:
            _LOGGER.error(f"json parse error: {e}")
            return
        msg_type = result_dict.get("type")
        if msg_type == 0:
            del result_dict["type"]
            self._on_state(result_dict)
        elif msg_type == 1:
            del result_dict["type"]
            self._on_data(result_dict)
        elif msg_type == 2:
            # 配网数据。_on_local_event 是同步函数，内部自行通过
            # hass.loop.call_soon_threadsafe 调度到事件循环，这里直接调用
            _LOGGER.info(f"client sharkhand success : {result_dict}")
            self._on_local_event(result_dict)

    def _get_bcode(self, mac: str) -> dict:
        """获取绑定码"""
        return self._call("get_bcode", {}, mac)

    def _bind(self, bcode: str, mac: str, en: str) -> dict:
        """设备绑定"""
        return self._call("bind", {}, bcode, mac, en)

    def _sub_devices_register(
        self, bcode: str, dn: str, mac: str, sub_devices: list[dict]
    ) -> dict:
        return self._call("sub_devices_register", {}, bcode, dn, mac, sub_devices)

    def _connect(self, host: str, port: int, dn: str, user_code: str) -> int:
        return self._call("connect", -1, host, port, dn, user_code)

    def _disconnect(self, dn: str) -> int:
        return self._call("disconnect", 0, dn, start_worker=False)

    def _data_upload(self, dn: str, data: list[dict]) -> int:
        return self._call("data_upload", -1, dn, data)

    def _network_shakehand_task_start(self):
        self._call("network_shakehand_task_start", None)

    def _network_shakehand_task_stop(self):
        self._call("network_shakehand_task_stop", None, start_worker=False)

    def _send_bind_code_to_app(self, bindCode: dict) -> int:
        return self._call("send_bind_code_to_app", -1, bindCode)


    async def _run_c(self, func, *args):
        """把阻塞的 C 调用投递到专用单 worker 线程池执行。

        所有 async_* 包装都必须经此调用, 不要直接调 self._xxx:
        直接调会在事件循环线程上阻塞 HA
        """
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_c_executor, func, *args)

    async def async_get_bcode(self, mac: str) -> dict:
        """获取绑定码
        Args:
            mac: 网卡物理地址(mac)
        """
        return await self._run_c(self._get_bcode, mac)

    async def async_bind(self, bcode: str, mac: str, en: str) -> dict:
        """绑定设备.

        Args:
            bcode: 绑定码(bcode)
            mac: 网卡物理地址(mac)

        Returns:
            绑定设备结果

        """
        return await self._run_c(self._bind, bcode, mac, en)

    def _access_host_get_sync(self, dn: str) -> dict:
        return self._call("access_host_get", {}, dn)

    async def async_access_host_get(self, dn: str) -> dict:
        '''获取接入点列表
        Args:
            dn: device_name

        Result:
            {'code': 10000, 'data': {'ntp': '1789907882855', 'ip': ['AAA.AAA.AAA.AAA:XXXXX', 'BBB.BBB.BBB.BBB:XXXXX']}}

        调用方 async_access_host_get_task 是无限重试循环, 每次最长阻塞 10s,
        必须走 executor 避免卡住 HA 事件循环。
        '''
        return await self._run_c(self._access_host_get_sync, dn)

    async def async_send_bind_code_to_app(self, bcode: dict) -> int:
        return await self._run_c(self._send_bind_code_to_app, bcode)

    async def async_sub_devices_register(
        self, bcode: str, dn: str, mac: str, sub_devices: list[dict]
    ) -> dict:
        """子设备注册"""
        result_devices = []
        register_sub_device_result = await self._run_c(
            self._sub_devices_register, bcode, dn, mac, sub_devices
        )
        if (
            register_sub_device_result is None
            or register_sub_device_result.get("code", None) is None
        ):
            return {"fail": result_devices, "code": 6000}
        if register_sub_device_result["code"] == 10000:
            for success_sub_device in register_sub_device_result["data"]["succ"]:
                result_devices.append(
                    {
                        "logicMac": success_sub_device["logicMac"],
                        "dn": success_sub_device["pky"] + success_sub_device["dn"],
                    }
                )
            return {"success": result_devices, "code": 0}
        else:
            return {
                "fail": result_devices,
                "code": register_sub_device_result.get("code", 6001),
            }

    async def async_data_upload(self, dn: str, data: list[dict]) -> int:
        return await self._run_c(self._data_upload, dn, data)

    async def async_connect(self, host: str, port: int, dn: str, user_code: str) -> int:
        """
        连接到 VHome 服务

        Args:
         dn (str): 设备的唯一标识符

        Returns:
         0:接口调用成功，最终连接成功需要通过状态回调通知获取:{'state': 1, 'connect_result': 0}
         其他:失败

        注意: C 侧 mbedtls_net_connect 未设超时, 连不可达地址时阻塞可达
        约 127s(Linux tcp_syn_retries 默认 6), 必须走 executor。
        """
        return await self._run_c(self._connect, host, port, dn, user_code)

    async def async_disconnect(self, dn: str) -> int:
        """
        断开与 VHome 服务的连接
        Args:
         dn (str): 设备的唯一标识符
        """
        return await self._run_c(self._disconnect, dn)

    def version(self) -> str:
        return self._lib_version

    def build_time(self) -> str:
        return self._build_time

    def get_local_net_target_port(self) -> int:
        try:
            result = self._request(
                "get_local_net_target_port", start_worker=False
            )
            self._local_port = result
            return result
        except Exception as e:
            _LOGGER.debug(f"get_local_net_target_port failed: {e}")
            return self._local_port

    async def async_get_local_net_target_port(self) -> int:
        return await self._run_c(self.get_local_net_target_port)

    async def network_shakehand_task_start(self) -> None:
        _LOGGER.warning("Start network_shakehand ... ")
        await self._run_c(self._network_shakehand_task_start)
        return

    async def network_shakehand_task_stop(self) -> None:
        # 本身不阻塞(pthread_cancel 不 join), 但操作的 netcfg 全局
        # (taskHandle/tcpClientFd/net_task_running)与 send_bind_code_to_app
        # 共享, 走同一 executor 以保持串行
        _LOGGER.warning("Stop network_shakehand ... ")
        await self._run_c(self._network_shakehand_task_stop)


def _worker_version() -> str:
    result = _vhome_lib.vhome_so_version()
    if result:
        return ctypes.cast(result, c_char_p).value.decode("utf-8")
    return ""


def _worker_build_time() -> str:
    result = _vhome_lib.vhome_so_build_time()
    if result:
        return ctypes.cast(result, c_char_p).value.decode("utf-8")
    return ""


def _worker_dispatch(method: str, args: list):
    lib = _vhome_lib
    if method == "get_bcode":
        result_dict = {}
        result = lib.vhome_get_bind_code_by_mac(args[0].encode("utf-8"))
        if result:
            result_str = ctypes.cast(result, c_char_p).value.decode("utf-8")
            lib.vhome_memory_free(result)
            result_dict = json.loads(result_str)
        return result_dict

    if method == "bind":
        bcode, mac, en = args
        result_dict = {}
        result = lib.vhome_bind(
            bcode.encode("utf-8"), mac.encode("utf-8"), en.encode("utf-8")
        )
        if result:
            result_str = ctypes.cast(result, c_char_p).value.decode("utf-8")
            lib.vhome_memory_free(result)
            result_dict = json.loads(result_str)
        return result_dict

    if method == "sub_devices_register":
        bcode, dn, mac, sub_devices = args
        result_dict = {}
        try:
            json_sub_devices = json.dumps(sub_devices)
            result = lib.vhome_sub_devices_register(
                bcode.encode("utf-8"),
                dn.encode("utf-8"),
                mac.encode("utf-8"),
                json_sub_devices.encode("utf-8"),
            )
        except Exception:
            return result_dict
        if result:
            result_str = ctypes.cast(result, c_char_p).value.decode("utf-8")
            lib.vhome_memory_free(result)
            result_dict = json.loads(result_str)
        return result_dict

    if method == "connect":
        host, port, dn, user_code = args
        return lib.vhome_connect(
            host.encode("utf-8"),
            port,
            user_code.encode("utf-8"),
            dn.encode("utf-8"),
        )

    if method == "disconnect":
        return lib.vhome_disconnect()

    if method == "data_upload":
        dn, data = args
        return lib.vhome_data_upload(
            dn.encode("utf-8"), json.dumps(data).encode("utf-8")
        )

    if method == "network_shakehand_task_start":
        lib.vhome_network_shakehand_task_start()
        return None

    if method == "network_shakehand_task_stop":
        lib.vhome_network_shakehand_task_stop()
        return None

    if method == "send_bind_code_to_app":
        bindCode = args[0]
        try:
            json_bindCode = json.dumps(bindCode)
        except Exception:
            return -1
        return lib.vhome_send_bind_code_to_app(json_bindCode.encode("utf-8"))

    if method == "access_host_get":
        dn = args[0]
        result_dict = {}
        result = lib.vhome_access_host_get(dn.encode("utf-8"))
        if result:
            try:
                result_str = ctypes.cast(result, c_char_p).value.decode("utf-8")
                result_dict = json.loads(result_str)
            except Exception:
                pass
            finally:
                lib.vhome_memory_free(result)
        return result_dict

    if method == "get_local_net_target_port":
        return lib.get_local_net_target_port()

    raise ValueError(f"unknown native method: {method}")


def _set_parent_death_signal(expected_ppid: Optional[int] = None) -> None:
    if not sys.platform.startswith("linux"):
        return
    try:
        ctypes.CDLL(None).prctl(1, signal.SIGKILL)
    except Exception:
        pass
    if expected_ppid is not None and os.getppid() != expected_ppid:
        raise SystemExit(0)


def _worker_main(fd: int, url: str, parent_pid: Optional[int] = None) -> None:
    _set_parent_death_signal(parent_pid)
    sock = socket.socket(fileno=fd)
    send_lock = threading.Lock()
    event_queue = queue.Queue()
    stop = object()

    try:
        _load_vhome_lib()

        def _on_c_data(data):
            event_queue.put(data)

        callback = DATA_CALLBACK_TYPE(_on_c_data)
        _vhome_lib.vhome_init(url.encode("utf-8"))
        _vhome_lib.vhome_register_data_callback(callback)

        def _send_events():
            while True:
                data = event_queue.get()
                if data is stop:
                    return
                try:
                    _send_frame(sock, {"type": "event", "data": data}, send_lock)
                except Exception:
                    return

        threading.Thread(target=_send_events, daemon=True).start()
        _send_frame(
            sock,
            {
                "type": "ready",
                "version": _worker_version(),
                "build_time": _worker_build_time(),
                "local_port": _vhome_lib.get_local_net_target_port(),
            },
            send_lock,
        )

        while True:
            msg = _recv_frame(sock)
            if msg is None:
                break
            if not isinstance(msg, dict) or msg.get("type") != "request":
                continue
            request_id = msg.get("id")
            try:
                result = _worker_dispatch(msg.get("method"), msg.get("args") or [])
                _send_frame(
                    sock,
                    {"type": "response", "id": request_id, "result": result},
                    send_lock,
                )
            except Exception as e:
                try:
                    _send_frame(
                        sock,
                        {
                            "type": "response",
                            "id": request_id,
                            "error": repr(e),
                        },
                        send_lock,
                    )
                except Exception:
                    break
    except Exception:
        pass
    finally:
        try:
            event_queue.put(stop)
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(2)
    _worker_main(
        int(sys.argv[1]),
        sys.argv[2],
        int(sys.argv[3]) if len(sys.argv) > 3 else None,
    )
