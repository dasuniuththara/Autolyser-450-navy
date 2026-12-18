"""
Navy Hospital - Dialab Autolyser 450 Middleware & HHIMS Integration Bridge
Unified Standalone Application:
- Direct RS-232 Serial COM Port Listener (COM2 @ 9600)
- TCP/IP ASTM Socket Listener (0.0.0.0:5001)
- HHIMS Database Store-and-Forward Sync Engine (10.40.3.52:3306/hhims_navy_new)
- Embedded Management Web UI Dashboard (http://localhost:5156)
"""

import sys
import os
import time
import signal
import socket
import threading
import webbrowser
import logging

from bridge_server import SelectraBridgeServer
from web_server import run_web_server
from config import AppConfig

# Single-instance lock (Windows Named Mutex immune to Windows excluded TCP port ranges)
INSTANCE_MUTEX_NAME = "Local\\DialabAutolyser450NavyBridge_SingleInstance"
INSTANCE_LOCK_PORT = 51545
_instance_mutex = None
_instance_socket = None

def acquire_single_instance_lock():
    global _instance_mutex, _instance_socket
    if os.name == "nt":
        try:
            import ctypes
            ERROR_ALREADY_EXISTS = 183
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_bool
            handle = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX_NAME)
            last_err = ctypes.get_last_error()
            if handle:
                if last_err == ERROR_ALREADY_EXISTS:
                    kernel32.CloseHandle(handle)
                    return False
                _instance_mutex = handle
                return True
        except Exception:
            pass
    try:
        _instance_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        _instance_socket.bind(("127.0.0.1", INSTANCE_LOCK_PORT))
        return True
    except OSError:
        # Another instance is already running
        return False

def main():
    # Ensure working directory is always the application/executable directory
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        try:
            os.chdir(exe_dir)
        except Exception:
            pass
    else:
        app_dir = os.path.dirname(os.path.abspath(__file__))
        try:
            os.chdir(app_dir)
        except Exception:
            pass

    # Single-instance enforcement (bypassable with --allow-multiple or BRIDGE_ALLOW_MULTIPLE=1 for isolated tests)
    allow_multiple = "--allow-multiple" in sys.argv or os.environ.get("BRIDGE_ALLOW_MULTIPLE", "").strip().lower() in ("1", "true", "yes")
    if not allow_multiple and not acquire_single_instance_lock():
        target_port = 5156
        try:
            port_file = os.path.join("logs", ".active_web_port")
            if os.path.exists(port_file):
                with open(port_file, "r", encoding="utf-8") as pf:
                    target_port = int(pf.read().strip())
        except Exception:
            try:
                target_port = getattr(AppConfig().network, "web_ui_port", 5156) or 5156
            except Exception:
                target_port = 5156
        try:
            webbrowser.open(f"http://127.0.0.1:{target_port}")
        except Exception:
            pass
        sys.exit(0)

    config_file = "config.ini"
    for arg in sys.argv[1:]:
        if not arg.startswith("-"):
            config_file = arg
            break

    config = AppConfig(config_file)
    web_port = getattr(config.network, "web_ui_port", 5156) or 5156
    quiet_mode = "--quiet" in sys.argv or "-q" in sys.argv or not getattr(config.log, "console_logging", True)

    if not quiet_mode:
        print("=" * 75)
        print("  Navy Hospital - Dialab Autolyser 450 Middleware & HHIMS Bridge")
        print("=" * 75)
        print(f"  Primary Interface:   RS-232 Serial Port ({config.serial.port} @ {config.serial.baudrate} bps)")
        print(f"  Secondary Socket:    TCP/IP Listener ({config.network.host}:{config.network.port})")
        print(f"  Target Machine ID:   {config.analyzer.machine_id} ({config.analyzer.name})")
        print(f"  HHIMS Database:      {config.db.host}:{config.db.port}/{config.db.database}")
        print(f"  Management UI:       http://127.0.0.1:{web_port}")
        print("=" * 75)
        print("Starting background engines & launching Web UI Dashboard...\n")

    # 1. Start Bridge Server (Serial Listener + TCP Listener + DB Sync) in background thread
    bridge = SelectraBridgeServer(config_path=config_file)
    bridge_thread = threading.Thread(target=bridge.start, name="Bridge-Server-Thread", daemon=True)
    bridge_thread.start()

    time.sleep(1.0)

    # 2. Open the Web Management UI on the ACTUAL bound HTTP port once ready
    no_browser = "--no-browser" in sys.argv
    def _on_web_ready(bound_port):
        if not quiet_mode:
            print(f"  Dashboard Web UI LIVE at: http://127.0.0.1:{bound_port}")
        if not no_browser:
            threading.Timer(0.4, lambda: webbrowser.open(f"http://127.0.0.1:{bound_port}")).start()

    # 3. Handle graceful shutdown
    def handle_sig(sig, frame):
        print("\nShutdown signal received. Stopping Dialab Autolyser 450 Navy Bridge...")
        bridge.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_sig)
    signal.signal(signal.SIGTERM, handle_sig)

    # 4. Run the embedded HTTP Server for the UI Dashboard
    try:
        run_web_server(port=web_port, on_ready=_on_web_ready)
    except KeyboardInterrupt:
        bridge.stop()
        print("System shutdown complete.")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        import traceback
        err_msg = traceback.format_exc()
        try:
            with open("crash.log", "w", encoding="utf-8") as f:
                f.write(err_msg)
        except Exception:
            pass
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                f"Autolyser 450 Navy Bridge Error:\n\n{e}\n\nFull details written to crash.log",
                "Dialab Autolyser 450 — Navy Hospital Bridge",
                0x10
            )
        except Exception:
            pass
        raise
