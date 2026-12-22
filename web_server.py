"""
Web API Server & Dashboard Host
Navy Hospital - Dialab Autolyser 450 Integration Middleware
Supports RS-232 Serial COM Port, TCP/IP Network Socket, and HHIMS MySQL/MariaDB configuration.
"""

import os
import sys
import json
import time
import socket
import logging
import urllib
import urllib.parse
from urllib.parse import urlparse, parse_qs
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Any, Optional, List

import serial
import serial.tools.list_ports

from config import AppConfig
from data_store import LocalDataStore
from simulator import simulate_analyzer_run, simulate_variable_serial_tcp
from dialab_variable_protocol import VariableSerialLayout, build_variable_worklist_frame
from security import AdminSessionManager, hash_pin, verify_pin

logger = logging.getLogger("web_server")
ADMIN_SESSIONS = AdminSessionManager()

_cached_db_status = False
_last_db_check_time = 0.0

def check_db_cached(db, cache_ttl: float = 6.0) -> bool:
    global _cached_db_status, _last_db_check_time
    now = time.time()
    if now - _last_db_check_time < cache_ttl:
        return _cached_db_status
    try:
        _cached_db_status = db.test_connection()
    except Exception:
        _cached_db_status = False
    finally:
        try:
            db.close()
        except Exception:
            pass
    _last_db_check_time = now
    return _cached_db_status


if getattr(sys, "frozen", False):
    base_dir = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    UI_DIR = os.path.join(base_dir, "ui")
else:
    UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")

ALLOWED_STATIC_PATHS = {"", "/", "/index.html", "/app.js", "/style.css"}


class BridgeAPIHandler(SimpleHTTPRequestHandler):
    """
    HTTP Request Handler serving both the static Web UI SPA and REST API endpoints.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=UI_DIR, **kwargs)

    def log_message(self, format, *args):
        """
        Filters out high-frequency polling GET requests from spamming the CMD console.
        Logs errors (status >= 400) to web_server logger instead.
        """
        try:
            status_code = int(args[1]) if len(args) > 1 else 200
            if status_code >= 400:
                logger.warning(f"[HTTP {status_code}] {format % args}")
        except Exception:
            pass


    def _localhost_origin(self) -> Optional[str]:
        origin = (self.headers.get("Origin") or "").strip()
        if origin.startswith(("http://localhost", "http://127.0.0.1")):
            return origin
        return None

    def end_headers(self):
        """Forces no-cache and strict browser security headers."""
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-XSS-Protection", "1; mode=block")
        super().end_headers()

    def do_OPTIONS(self):
        """Handles CORS preflight requests (restricted to localhost origins)."""
        self.send_response(200)
        allowed_origin = self._localhost_origin()
        if allowed_origin:
            self.send_header("Access-Control-Allow-Origin", allowed_origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Admin-Token")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _is_admin_unlocked(self) -> bool:
        config = AppConfig()
        if not getattr(config.security, "admin_lock_enabled", True):
            return True
        token = (self.headers.get("X-Admin-Token") or "").strip()
        return ADMIN_SESSIONS.verify_token(token)

    def _require_admin(self) -> bool:
        if self._is_admin_unlocked():
            return True
        self._send_json(
            {"success": False, "error": "Admin PIN required to change configuration or mappings."},
            status=401,
        )
        return False

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/status":
            self.handle_get_status()
        elif path == "/api/health":
            self.handle_get_health()
        elif path == "/api/comports":
            self.handle_get_comports()
        elif path == "/api/config/all":
            self.handle_get_all_config()
        elif path == "/api/results":
            self.handle_get_results(query)
        elif path == "/api/mappings":
            self.handle_get_mappings()
        elif path == "/api/hhims/lab-tests":
            self.handle_get_hhims_lab_tests()
        elif path == "/api/validation/orders":
            self.handle_get_validation_orders(query)
        elif path == "/api/validation/order":
            self.handle_get_validation_order_detail(query)
        elif path == "/api/astm-traffic":
            self.handle_get_astm_traffic(query)
        elif path == "/api/connectivity-logs":
            self.handle_get_connectivity_logs(query)
        elif path == "/api/worklist/query":
            self.handle_get_worklist_query(query)
        elif path == "/api/worklist/history":
            self.handle_get_worklist_history(query)
        elif path == "/api/worklist/local-orders":
            self.handle_get_local_worklist_orders(query)
        elif path == "/api/logs":
            self.handle_get_logs()
        elif path == "/api/auth/status":
            self.handle_get_auth_status()
        elif path in ALLOWED_STATIC_PATHS:
            # Serve ONLY whitelisted static assets from bundled UI directory
            super().do_GET()
        else:
            self._send_json({"error": "Forbidden"}, status=403)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        content_len = int(self.headers.get("Content-Length", 0))
        post_body = self.rfile.read(content_len).decode("utf-8") if content_len > 0 else "{}"
        try:
            payload = json.loads(post_body)
        except Exception:
            payload = {}

        if path == "/api/auth/unlock":
            self.handle_post_auth_unlock(payload)
        elif path == "/api/auth/lock":
            self.handle_post_auth_lock()
        elif path == "/api/auth/change-pin":
            if not self._require_admin():
                return
            self.handle_post_auth_change_pin(payload)
        elif path == "/api/mappings":
            if not self._require_admin():
                return
            self.handle_post_mapping(payload)
        elif path == "/api/config/serial":
            if not self._require_admin():
                return
            self.handle_post_serial_config(payload)
        elif path == "/api/config/network":
            if not self._require_admin():
                return
            self.handle_post_network_config(payload)
        elif path == "/api/config/database":
            if not self._require_admin():
                return
            self.handle_post_database_config(payload)
        elif path == "/api/config/sshtunnel":
            if not self._require_admin():
                return
            self.handle_post_sshtunnel_config(payload)
        elif path == "/api/config/host-query":
            if not self._require_admin():
                return
            self.handle_post_host_query_config(payload)
        elif path == "/api/config/variable-serial":
            if not self._require_admin():
                return
            self.handle_post_variable_serial_config(payload)
        elif path == "/api/variable-serial/poll":
            self.handle_post_variable_serial_poll(payload)
        elif path == "/api/variable-serial/push-order":
            self.handle_post_variable_serial_push_order(payload)
        elif path == "/api/validation/validate":
            self.handle_post_validate_order(payload)
        elif path == "/api/config/validation-mode":
            if not self._require_admin():
                return
            self.handle_post_validation_mode(payload)
        elif path == "/api/worklist/local-orders":
            self.handle_post_local_worklist_order(payload)
        elif path == "/api/worklist/simulate-scan":
            self.handle_post_simulate_scan(payload)
        elif path == "/api/config/interface-mode":
            if not self._require_admin():
                return
            self.handle_post_interface_mode(payload)
        elif path == "/api/interface/toggle":
            if not self._require_admin():
                return
            self.handle_post_interface_toggle(payload)
        elif path == "/api/simulate":
            self.handle_post_simulate(payload)
        elif path == "/api/sync":
            self.handle_post_sync()
        elif path == "/api/connectivity-logs/clear":
            if not self._require_admin():
                return
            self.handle_delete_connectivity_logs()
        elif path == "/api/db/test":
            self.handle_post_db_test(payload)
        elif path == "/api/mappings/presets":
            if not self._require_admin():
                return
            self.handle_post_load_presets()
        elif path.startswith("/api/results/") and path.endswith("/push"):
            parts = path.strip("/").split("/")
            if len(parts) == 4 and parts[2].isdigit():
                self.handle_post_push_result(int(parts[2]))
            else:
                self._send_json({"success": False, "message": "Invalid result ID."}, status=400)
        else:
            self.send_error(404, "Endpoint not found")


    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/mappings/"):
            if not self._require_admin():
                return
            mapping_id_str = path.split("/")[-1]
            try:
                m_id = int(mapping_id_str)
                store = LocalDataStore()
                success = store.delete_mapping(m_id)
                self._send_json({"success": success})
            except Exception as e:
                self._send_json({"error": str(e)}, status=400)
        elif path == "/api/connectivity-logs":
            if not self._require_admin():
                return
            self.handle_delete_connectivity_logs()
        elif path.startswith("/api/worklist/local-orders/"):
            sample_id = urllib.parse.unquote(path.split("/api/worklist/local-orders/", 1)[-1]).strip()
            store = LocalDataStore()
            success = store.delete_local_worklist_order(sample_id)
            self._send_json({"success": success, "sample_id": sample_id})
        else:
            self.send_error(404, "Endpoint not found")


    def handle_get_status(self):
        config = AppConfig()
        store = LocalDataStore()
        stats = store.get_kpi_stats()

        from db_manager import DatabaseManager
        db = DatabaseManager(config.db, config.analyzer.machine_id)
        db_connected = check_db_cached(db)

        vs = getattr(config, "variable_serial", None)
        data = {
            "status": "ONLINE",
            "tcp_enabled": config.network.enabled,
            "tcp_host": config.network.host,
            "tcp_port": config.network.port,
            "serial_enabled": config.serial.enabled,
            "serial_port": config.serial.port,
            "serial_baudrate": config.serial.baudrate,
            "protocol_mode": getattr(vs, "protocol_mode", "AUTO"),
            "poll_enabled": getattr(vs, "poll_enabled", False),
            "poll_interval_seconds": getattr(vs, "poll_interval_seconds", 5),
            "machine_id": config.analyzer.machine_id,
            "machine_name": config.analyzer.name,
            "require_mlt_validation": bool(getattr(config.analyzer, "require_mlt_validation", False)),
            "db_status": "Connected (Live)" if db_connected else "Offline (SQLite Cache Active)",
            "db_connected": db_connected,
            "db_host": f"{config.db.host}:{config.db.port}/{config.db.database}",
            "stats": stats,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        self._send_json(data)

    def handle_get_health(self):
        config = AppConfig()
        from db_manager import DatabaseManager
        db = DatabaseManager(config.db, config.analyzer.machine_id)
        db_connected = check_db_cached(db)
        store = LocalDataStore()
        stats = store.get_kpi_stats()

        vs = getattr(config, "variable_serial", None)
        health = {
            "service": "Dialab Autolyser 450 HHIMS Middleware — Navy Hospital",
            "status": "HEALTHY" if db_connected else "DEGRADED (OFFLINE_CACHE_ACTIVE)",
            "protocol_mode": getattr(vs, "protocol_mode", "AUTO"),
            "tcp_enabled": config.network.enabled,
            "tcp_host": config.network.host,
            "tcp_listener_port": config.network.port,
            "serial_port": config.serial.port,
            "serial_enabled": config.serial.enabled,
            "database_connected": db_connected,
            "database_host": f"{config.db.host}:{config.db.port}/{config.db.database}",
            "pending_unsynced_results": stats.get("pending_sync", 0),
            "unmapped_errors": stats.get("unmapped_errors", 0),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        self._send_json(health)

    def handle_get_all_config(self):
        config = AppConfig()
        self._send_json({
            "network": {
                "enabled": config.network.enabled,
                "host": config.network.host,
                "port": config.network.port,
                "tcp_role": getattr(config.network, "tcp_role", "SERVER"),
                "remote_host": getattr(config.network, "remote_host", ""),
                "remote_port": getattr(config.network, "remote_port", 5000),
                "timeout": config.network.timeout,
                "handshake_timeout": config.network.handshake_timeout,
                "buffer_size": config.network.buffer_size
            },
            "serial": {
                "enabled": config.serial.enabled,
                "port": config.serial.port,
                "baudrate": config.serial.baudrate,
                "bytesize": config.serial.bytesize,
                "parity": config.serial.parity,
                "stopbits": config.serial.stopbits,
                "timeout": config.serial.timeout
            },
            "database": {
                "host": config.db.host,
                "port": config.db.port,
                "user": config.db.user,
                "database": config.db.database,
                "connect_timeout": config.db.connect_timeout,
                "retry_interval": config.db.retry_interval,
                "has_password": bool(config.db.password and str(config.db.password).strip())
            },
            "ssh_tunnel": {
                "enabled": config.ssh_tunnel.enabled,
                "ssh_host": config.ssh_tunnel.ssh_host,
                "ssh_port": config.ssh_tunnel.ssh_port,
                "ssh_user": config.ssh_tunnel.ssh_user,
                "remote_bind_host": config.ssh_tunnel.remote_bind_host,
                "remote_bind_port": config.ssh_tunnel.remote_bind_port,
                "local_bind_port": config.ssh_tunnel.local_bind_port
            },
            "analyzer": {
                "machine_id": config.analyzer.machine_id,
                "name": config.analyzer.name,
                "location": config.analyzer.location,
                "require_mlt_validation": bool(getattr(config.analyzer, "require_mlt_validation", False))
            },
            "host_query": {
                "enabled": config.host_query.enabled,
                "default_specimen_type": config.host_query.default_specimen_type,
                "action_code": config.host_query.action_code,
                "report_type": config.host_query.report_type,
                "protocol_version": config.host_query.protocol_version,
                "sender_name": config.host_query.sender_name,
                "frame_mode": config.host_query.frame_mode,
                "no_order_mode": config.host_query.no_order_mode,
                "exclude_completed_items": config.host_query.exclude_completed_items,
                "max_frame_len": config.host_query.max_frame_len,
                "use_local_fallback_orders": config.host_query.use_local_fallback_orders
            },
            "variable_serial": {
                "protocol_mode": config.variable_serial.protocol_mode,
                "poll_enabled": config.variable_serial.poll_enabled,
                "poll_interval_seconds": config.variable_serial.poll_interval_seconds,
                "patient_code_len": config.variable_serial.patient_code_len,
                "list_type_len": config.variable_serial.list_type_len,
                "sample_type_len": config.variable_serial.sample_type_len,
                "report_count_len": config.variable_serial.report_count_len,
                "test_code_len": config.variable_serial.test_code_len,
                "result_value_len": config.variable_serial.result_value_len,
                "flag_len": config.variable_serial.flag_len,
                "checksum_len": config.variable_serial.checksum_len,
            }
        })

    def handle_get_comports(self):
        """Scans and returns all available hardware and virtual serial COM ports."""
        ports_list = []
        try:
            available = serial.tools.list_ports.comports()
            for p in available:
                ports_list.append({
                    "port": p.device,
                    "description": p.description,
                    "hwid": p.hwid or ""
                })
        except Exception as e:
            logger.warning(f"Error enumerating COM ports: {e}")

        config = AppConfig()
        self._send_json({
            "ports": ports_list,
            "current_config": {
                "enabled": config.serial.enabled,
                "port": config.serial.port,
                "baudrate": config.serial.baudrate,
                "bytesize": config.serial.bytesize,
                "parity": config.serial.parity,
                "stopbits": config.serial.stopbits
            }
        })

    def handle_post_serial_config(self, payload: Dict[str, Any]):
        """Updates and persists Serial COM Port configuration to config.ini."""
        config = AppConfig()
        if "enabled" in payload:
            config.serial.enabled = bool(payload["enabled"])
        if "port" in payload and payload["port"]:
            config.serial.port = str(payload["port"]).strip()
        if "baudrate" in payload:
            config.serial.baudrate = int(payload["baudrate"])
        if "bytesize" in payload:
            config.serial.bytesize = int(payload["bytesize"])
        if "parity" in payload:
            config.serial.parity = str(payload["parity"]).strip().upper()
        if "stopbits" in payload:
            config.serial.stopbits = float(payload["stopbits"])

        try:
            config.save()
            store = LocalDataStore()
            store.log_connectivity_event("SERIAL", "CONFIG_CHANGE", "INFO", f"Serial configuration saved: {config.serial.port} @ {config.serial.baudrate} bps (Enabled: {config.serial.enabled})", client_info=config.serial.port)
            self._send_json({
                "success": True,
                "message": f"Serial configuration saved: {config.serial.port} @ {config.serial.baudrate} bps."
            })
        except Exception as e:
            self._send_json({"error": f"Failed to save configuration: {e}"}, status=500)

    def handle_post_network_config(self, payload: Dict[str, Any]):
        """Updates and persists TCP/IP Network configuration to config.ini."""
        config = AppConfig()
        if "enabled" in payload:
            config.network.enabled = bool(payload["enabled"])
        if "host" in payload:
            config.network.host = str(payload["host"]).strip()
        if "port" in payload:
            config.network.port = int(payload["port"])
        if payload.get("tcp_role"):
            role = str(payload["tcp_role"]).strip().upper()
            if role in ("SERVER", "CLIENT", "BOTH"):
                config.network.tcp_role = role
        if "remote_host" in payload:
            config.network.remote_host = str(payload["remote_host"]).strip()
        if payload.get("remote_port"):
            config.network.remote_port = int(payload["remote_port"])
        if "timeout" in payload:
            config.network.timeout = int(payload["timeout"])
        if "handshake_timeout" in payload:
            config.network.handshake_timeout = float(payload["handshake_timeout"])

        try:
            config.save()
            store = LocalDataStore()
            store.log_connectivity_event("TCP", "CONFIG_CHANGE", "INFO", f"TCP network configuration saved: {config.network.host}:{config.network.port} (Enabled: {config.network.enabled})", client_info=f"{config.network.host}:{config.network.port}")
            self._send_json({
                "success": True,
                "message": f"TCP/IP network configuration saved: {config.network.host}:{config.network.port}"
            })
        except Exception as e:
            self._send_json({"error": f"Failed to save network configuration: {e}"}, status=500)

    def handle_post_interface_mode(self, payload: Dict[str, Any]):
        """Updates interface mode: DUAL, SERIAL, or TCP."""
        mode = str(payload.get("mode", "DUAL")).upper().strip()
        config = AppConfig()
        if mode == "SERIAL":
            config.serial.enabled = True
            config.network.enabled = False
            msg = "Interface mode set to RS-232 Serial COM Port Only"
        elif mode == "TCP":
            config.serial.enabled = False
            config.network.enabled = True
            msg = "Interface mode set to TCP/IP Network Socket Only"
        else:
            config.serial.enabled = True
            config.network.enabled = True
            mode = "DUAL"
            msg = "Interface mode set to Dual Mode (RS-232 COM + TCP/IP Socket)"

        try:
            config.save()
            store = LocalDataStore()
            store.log_connectivity_event("SYSTEM", "CONFIG_CHANGE", "INFO", msg, client_info=f"Mode: {mode}")
            self._send_json({"success": True, "mode": mode, "message": msg})
        except Exception as e:
            self._send_json({"error": f"Failed to save interface mode: {e}"}, status=500)

    def handle_post_interface_toggle(self, payload: Dict[str, Any]):
        """Handles individual Click Buttons to Start, Stop, or Reconnect interfaces."""
        target = str(payload.get("target", "all")).lower().strip()
        action = str(payload.get("action", "toggle")).lower().strip()
        config = AppConfig()
        store = LocalDataStore()
        msg = ""

        if target == "serial":
            if action == "stop":
                config.serial.enabled = False
                msg = f"RS-232 Serial COM Port ({config.serial.port}) stopped by user button click."
                store.log_connectivity_event("SERIAL", "STOPPED", "INFO", msg, client_info=config.serial.port)
            elif action in ("start", "reconnect"):
                config.serial.enabled = True
                msg = f"RS-232 Serial COM Port ({config.serial.port}) started/reconnected by user button click."
                store.log_connectivity_event("SERIAL", "STARTED", "SUCCESS", msg, client_info=config.serial.port)
            else:
                config.serial.enabled = not config.serial.enabled
                msg = f"RS-232 Serial COM Port toggled: {'Enabled' if config.serial.enabled else 'Disabled'}."
                store.log_connectivity_event("SERIAL", "TOGGLED", "INFO", msg, client_info=config.serial.port)
        elif target == "tcp":
            if action == "stop":
                config.network.enabled = False
                msg = f"TCP/IP Socket Listener ({config.network.host}:{config.network.port}) stopped by user button click."
                store.log_connectivity_event("TCP", "STOPPED", "INFO", msg, client_info=f"{config.network.host}:{config.network.port}")
            elif action in ("start", "reconnect"):
                config.network.enabled = True
                msg = f"TCP/IP Socket Listener ({config.network.host}:{config.network.port}) started/reconnected by user button click."
                store.log_connectivity_event("TCP", "STARTED", "SUCCESS", msg, client_info=f"{config.network.host}:{config.network.port}")
            else:
                config.network.enabled = not config.network.enabled
                msg = f"TCP/IP Socket Listener toggled: {'Enabled' if config.network.enabled else 'Disabled'}."
                store.log_connectivity_event("TCP", "TOGGLED", "INFO", msg, client_info=f"{config.network.host}:{config.network.port}")
        else:
            config.serial.enabled = True
            config.network.enabled = True
            msg = "All Interfaces Reconnected and Activated (Serial COM + TCP Socket)."
            store.log_connectivity_event("SYSTEM", "RECONNECT_ALL", "SUCCESS", msg, client_info="Mode: DUAL")

        try:
            config.save()
            self._send_json({
                "success": True,
                "serial_enabled": config.serial.enabled,
                "tcp_enabled": config.network.enabled,
                "message": msg
            })
        except Exception as e:
            self._send_json({"error": f"Failed to toggle interface: {e}"}, status=500)

    def handle_delete_connectivity_logs(self):
        """Clears all stored connectivity log entries."""
        try:
            store = LocalDataStore()
            store.clear_connectivity_logs()
            store.log_connectivity_event("SYSTEM", "CLEARED_LOGS", "INFO", "User cleared all connectivity log history.")
            self._send_json({
                "success": True,
                "message": "All connectivity logs cleared successfully."
            })
        except Exception as e:
            self._send_json({"error": f"Failed to clear connectivity logs: {e}"}, status=500)

    def handle_post_db_test(self, payload: Optional[Dict[str, Any]] = None):
        """Runs a live diagnostic test against the HHIMS MariaDB/MySQL database."""
        try:
            config = AppConfig()
            from db_manager import DatabaseManager
            db = DatabaseManager(config.db, config.analyzer.machine_id)

            override = {}
            if payload and isinstance(payload, dict):
                if payload.get("host"):
                    override["host"] = str(payload["host"]).strip()
                if payload.get("port"):
                    override["port"] = int(payload["port"])
                if payload.get("user"):
                    override["user"] = str(payload["user"]).strip()
                if "password" in payload and str(payload["password"]).strip() != "":
                    override["password"] = str(payload["password"])
                elif payload.get("password") == "":
                    # Keep existing password from config
                    override["password"] = config.db.password
                if payload.get("database"):
                    override["database"] = str(payload["database"]).strip()

            diag = db.detailed_diagnostic_test(override_config=override if override else None)
            store = LocalDataStore()
            status_tag = "ONLINE" if diag.get("connected") else "OFFLINE"
            store.log_connectivity_event("DATABASE", status_tag, "INFO" if diag.get("connected") else "WARNING", diag.get("message", ""), client_info=diag.get("host_info"))
            self._send_json(diag)
        except Exception as e:
            self._send_json({"connected": False, "error": str(e), "message": f"Database test error: {e}"}, status=500)

    def handle_post_load_presets(self):
        """Loads all 23 official Dialab Autolyser 450 Navy Hospital mappings into local SQLite database."""
        try:
            store = LocalDataStore()
            count = store.load_preset_autolyser450_mappings()
            store.log_connectivity_event("SYSTEM", "LOAD_PRESETS", "SUCCESS", f"Loaded {count} official Dialab Autolyser 450 Navy Hospital test code mappings.")
            self._send_json({
                "success": True,
                "count": count,
                "message": f"Loaded {count} Dialab Autolyser 450 Navy Hospital mappings (ALB, ALPI, AMYI, BIDD, BILT, CAAS, CHO, CK, CREE, CRP, GGT, GLU, GOT, GPT, HDL, PHO, PT, TRI, UAT, URE)."
            })
        except Exception as e:
            self._send_json({"error": f"Failed to load preset mappings: {e}"}, status=500)

    def handle_post_database_config(self, payload: Dict[str, Any]):
        """Updates and persists HHIMS Database configuration to config.ini."""
        config = AppConfig()
        if payload.get("host"):
            config.db.host = str(payload["host"]).strip()
        if payload.get("port"):
            config.db.port = int(payload["port"])
        if payload.get("user"):
            config.db.user = str(payload["user"]).strip()
        if "password" in payload and str(payload["password"]).strip() != "":
            # Only update password if user supplied a non-empty string
            config.db.password = str(payload["password"])
        if payload.get("database"):
            config.db.database = str(payload["database"]).strip()

        try:
            config.save()

            # Dynamically reload active bridge server instance and sync worker
            try:
                from bridge_server import SelectraBridgeServer
                server_instance = SelectraBridgeServer.get_instance()
                if server_instance:
                    server_instance.reload_config()
            except Exception as re:
                logger.warning(f"Could not dynamically notify bridge server: {re}")

            # Test connection
            from db_manager import DatabaseManager
            db = DatabaseManager(config.db, config.analyzer.machine_id)
            connected = db.test_connection()
            store = LocalDataStore()
            db_info = f"{config.db.host}:{config.db.port}/{config.db.database}"
            store.log_connectivity_event(
                "DATABASE",
                "ONLINE" if connected else "OFFLINE",
                "SUCCESS" if connected else "WARNING",
                "Database settings saved." + (" Connected successfully to Main LIS database via TCP/IP!" if connected else " (Note: Database currently unreachable over network)."),
                client_info=db_info
            )
            self._send_json({
                "success": True,
                "connected": connected,
                "message": "Database settings saved." + (" Connected to Main LIS database successfully!" if connected else " (Note: Database unreachable currently, offline store active).")
            })
        except Exception as e:
            self._send_json({"error": f"Failed to save database configuration: {e}"}, status=500)


    def handle_post_sync(self):
        config = AppConfig()
        from db_manager import DatabaseManager
        from sync_worker import StoreAndForwardSyncWorker
        db = DatabaseManager(config.db, config.analyzer.machine_id)
        store = LocalDataStore()
        worker = StoreAndForwardSyncWorker(config, db, store)
        result = worker.sync_pending_now()
        self._send_json(result)

    def handle_post_push_result(self, result_id: int):
        store = LocalDataStore()
        item = store.get_result_by_id(result_id)
        if not item:
            self._send_json({"success": False, "message": f"Result #{result_id} not found."}, status=404)
            return
        if item.get("status") == "QUARANTINED" or item.get("machine_flag") == "ANALYZER_ERROR":
            self._send_json({"success": False, "message": "Quarantined analyzer error result cannot be pushed to HHIMS."}, status=400)
            return

        config = AppConfig()
        from db_manager import DatabaseManager
        db = DatabaseManager(config.db, config.analyzer.machine_id)
        lab_order_id = item.get("lab_order_id", "")
        lab_id = item.get("lab_id") or item.get("machine_code") or "UNKNOWN"
        ok = db.update_hhims_result(
            lab_order_id=lab_order_id,
            lab_id=lab_id,
            processed_value=item.get("test_value", ""),
            machine_flag=item.get("machine_flag", "NORMAL"),
            raw_value=item.get("raw_value", ""),
            machine_code=item.get("machine_code", ""),
            unit=item.get("unit", ""),
            ranges=item.get("reference_range", "")
        )
        if ok:
            store.mark_result_synced(result_id, status="Updated")
            self._send_json({
                "success": True,
                "message": f"Pushed {item.get('machine_code')} (Order #{lab_order_id}) to Navy HHIMS."
            })
        else:
            store.mark_result_pending_error(result_id, reason="Manual push failed (Navy HHIMS offline or order missing)")
            self._send_json({
                "success": False,
                "message": f"Could not push Order #{lab_order_id} ({item.get('machine_code')}) — kept in PENDING queue."
            })

    def handle_get_results(self, query):
        limit = int(query.get("limit", [100])[0])
        search = query.get("search", [""])[0]
        status_filter = query.get("status", ["ALL"])[0]

        store = LocalDataStore()
        results = store.get_results(limit=limit, search=search, status_filter=status_filter)
        self._send_json(results)

    def handle_get_hhims_lab_tests(self):
        """Read-only lookup of live Navy HHIMS LABIDs & test names for easy mapping setup."""
        try:
            config = AppConfig()
            from db_manager import DatabaseManager
            db = DatabaseManager(config.db, config.analyzer.machine_id)
            try:
                data = db.discover_hhims_lab_tests(limit=300)
            finally:
                db.close()
            self._send_json(data)
        except Exception as e:
            self._send_json({"connected": False, "tests": [], "message": f"Error: {e}"}, status=500)

    def handle_get_validation_orders(self, query):
        """Returns order-grouped Biochemistry validation worklist (Navy HHIMS 3.5 MLT validation queue)."""
        search = query.get("search", [""])[0]
        status_filter = query.get("status", ["ALL"])[0]
        limit = int(query.get("limit", [100])[0])
        store = LocalDataStore()
        orders = store.get_validation_orders(search=search, status_filter=status_filter, limit=limit)
        counts = {
            "total": len(orders),
            "interfaced": sum(1 for o in orders if o["interfaced_count"] > 0),
            "validated": sum(1 for o in orders if o["order_status"] in ("DONE", "VALIDATED")),
            "pending": sum(1 for o in orders if o["order_status"] in ("PENDING", "INTERFACED")),
            "alerts": sum(1 for o in orders if o["alert_count"] > 0),
        }
        config = AppConfig()
        self._send_json({
            "require_mlt_validation": bool(getattr(config.analyzer, "require_mlt_validation", False)),
            "counts": counts,
            "orders": orders,
        })

    def handle_get_validation_order_detail(self, query):
        """Returns full preview of a single barcode order, enriching patient info from Navy HHIMS Lab_order_view."""
        sample_id = (query.get("sample_id", [""])[0] or "").strip()
        if not sample_id:
            self._send_json({"error": "sample_id is required"}, status=400)
            return
        store = LocalDataStore()
        items = store.get_order_items_for_validation(sample_id)
        if not items:
            self._send_json({"error": f"No analyzer results found for barcode '{sample_id}'"}, status=404)
            return

        hin = next((str(i.get("hin") or "").strip() for i in items if i.get("hin")), "")
        p_name = next((str(i.get("patient_name") or "").strip() for i in items if i.get("patient_name")), "")
        p_dob = next((str(i.get("patient_dob") or "").strip() for i in items if i.get("patient_dob")), "")
        p_sex = next((str(i.get("patient_sex") or "").strip() for i in items if i.get("patient_sex")), "")

        # Live enrich from Navy HHIMS Lab_order_view if patient info is blank
        if not p_name or not hin:
            try:
                config = AppConfig()
                from db_manager import DatabaseManager
                db = DatabaseManager(config.db, config.analyzer.machine_id)
                try:
                    demo = db.lookup_patient_demographics(sample_id) or {}
                    hin = hin or str(demo.get("hin") or "").strip()
                    p_name = p_name or str(demo.get("patient_name") or "").strip()
                    p_dob = p_dob or str(demo.get("patient_dob") or "").strip()
                    p_sex = p_sex or str(demo.get("patient_sex") or "").strip()
                    if hin or p_name:
                        store.enrich_order_patient_info(sample_id, hin, p_name, p_dob, p_sex)
                finally:
                    db.close()
            except Exception:
                pass

        # Attach friendly test name from local mappings if missing
        maps_by_code = {m["machine_code"]: m for m in store.get_mappings()}
        for it in items:
            mc = str(it.get("machine_code") or "").strip().upper()
            lm = maps_by_code.get(mc)
            if lm:
                if not it.get("test_name") or it.get("test_name") == mc:
                    it["test_name"] = lm.get("test_name") or mc
                if not it.get("unit") and lm.get("unit"):
                    it["unit"] = lm.get("unit")

        validated_by = next((str(i.get("validated_by") or "").strip() for i in items if i.get("validated_by")), "")
        validated_at = next((str(i.get("validated_at") or "").strip() for i in items if i.get("validated_at")), "")
        mlt_comment = next((str(i.get("mlt_comment") or "").strip() for i in items if i.get("mlt_comment")), "")

        config = AppConfig()
        self._send_json({
            "lab_order_id": sample_id,
            "hin": hin,
            "patient_name": p_name,
            "patient_dob": p_dob,
            "patient_sex": p_sex or "U",
            "order_date": items[0].get("received_at", ""),
            "machine_id": config.analyzer.machine_id,
            "machine_name": config.analyzer.name,
            "validated_by": validated_by,
            "validated_at": validated_at,
            "mlt_comment": mlt_comment,
            "items": items,
        })

    def handle_post_validate_order(self, payload: Dict[str, Any]):
        """
        MLT Preview & Validation action: saves edited values/comments, pushes each test item to Navy HHIMS
        (`lab_order_items` -> status='Available') and finalizes `lab_order` (`resultvalidatedTime=NOW()`,
        `MLT_Comment`, `status='Available'`).
        """
        sample_id = str(payload.get("lab_order_id") or payload.get("sample_id") or "").strip()
        validated_by = str(payload.get("validated_by") or "MLT").strip()[:80]
        mlt_comment = str(payload.get("mlt_comment") or "").strip()[:500]
        edited_items = payload.get("items") or []

        if not sample_id:
            self._send_json({"success": False, "error": "lab_order_id is required"}, status=400)
            return

        store = LocalDataStore()
        for ed in edited_items:
            if isinstance(ed, dict) and ed.get("id"):
                store.update_result_for_validation(
                    result_id=int(ed["id"]),
                    test_value=ed.get("test_value"),
                    unit=ed.get("unit"),
                    reference_range=ed.get("reference_range"),
                    lab_id=ed.get("lab_id"),
                )

        items = store.get_order_items_for_validation(sample_id)
        if not items:
            self._send_json({"success": False, "error": f"No results found for barcode '{sample_id}'"}, status=404)
            return

        selected_ids = payload.get("selected_ids")
        if isinstance(selected_ids, list) and selected_ids:
            sel_set = {int(x) for x in selected_ids if str(x).isdigit()}
            target_items = [i for i in items if int(i["id"]) in sel_set]
        else:
            target_items = [i for i in items if str(i.get("status") or "").upper() not in ("REFUSED", "QUARANTINED")]

        if not target_items:
            self._send_json({"success": False, "error": "No valid mapped results selected to validate."}, status=400)
            return

        config = AppConfig()
        from db_manager import DatabaseManager
        db = DatabaseManager(config.db, config.analyzer.machine_id)
        pushed_count = 0
        queued_count = 0
        try:
            for item in target_items:
                target_code = str(item.get("lab_id") or item.get("machine_code") or "").strip()
                ok = db.update_hhims_result(
                    lab_order_id=sample_id,
                    lab_id=target_code,
                    processed_value=str(item.get("test_value") or "").strip(),
                    machine_flag=str(item.get("machine_flag") or "NORMAL"),
                    raw_value=str(item.get("raw_value") or ""),
                    machine_code=str(item.get("machine_code") or ""),
                    unit=str(item.get("unit") or ""),
                    ranges=str(item.get("reference_range") or ""),
                )
                store.mark_result_validated(
                    result_id=int(item["id"]),
                    validated_by=validated_by,
                    mlt_comment=mlt_comment,
                    pushed_to_hhims=bool(ok),
                )
                if ok:
                    pushed_count += 1
                else:
                    queued_count += 1

            header_ok = False
            if pushed_count > 0:
                header_ok = db.finalize_navy_hhims_order(
                    lab_order_id=sample_id,
                    mlt_comment=mlt_comment,
                    status="Available",
                )
        finally:
            db.close()

        store.log_connectivity_event(
            "DATABASE",
            "MLT_VALIDATED",
            "SUCCESS" if pushed_count > 0 else "WARNING",
            f"MLT '{validated_by}' validated Barcode '{sample_id}': {pushed_count} pushed to Navy HHIMS, {queued_count} queued",
            details=mlt_comment or "Navy HHIMS 3.5 Available",
            client_info=f"{config.db.host}:{config.db.port}/{config.db.database}",
        )
        msg = (
            f"Validated Barcode {sample_id} — {pushed_count} test(s) pushed to Navy HHIMS (Status: Available)."
            if pushed_count > 0 and queued_count == 0
            else f"Validated Barcode {sample_id} — {pushed_count} pushed, {queued_count} queued for automatic HHIMS push."
        )
        self._send_json({
            "success": True,
            "lab_order_id": sample_id,
            "pushed_count": pushed_count,
            "queued_count": queued_count,
            "header_finalized": header_ok,
            "message": msg,
        })

    def handle_post_validation_mode(self, payload: Dict[str, Any]):
        """Toggles between MLT Validation Queue (hold as INTERFACED) and Instant Auto-Push."""
        config = AppConfig()
        require_val = bool(payload.get("require_mlt_validation", True))
        config.analyzer.require_mlt_validation = require_val
        try:
            config.save()
            try:
                from bridge_server import SelectraBridgeServer
                srv = SelectraBridgeServer.get_instance()
                if srv:
                    srv.reload_config()
            except Exception:
                pass
            mode_label = "MLT Preview & Validation Queue" if require_val else "Instant Direct Auto-Push"
            LocalDataStore().log_connectivity_event(
                "SYSTEM", "VALIDATION_MODE", "INFO",
                f"Validation workflow switched to: {mode_label}"
            )
            self._send_json({
                "success": True,
                "require_mlt_validation": require_val,
                "message": f"Workflow mode saved: {mode_label}",
            })
        except Exception as e:
            self._send_json({"success": False, "error": f"Failed to save validation mode: {e}"}, status=500)

    def handle_get_mappings(self):
        store = LocalDataStore()
        mappings = store.get_mappings()
        self._send_json(mappings)

    def handle_post_mapping(self, payload):
        if not payload.get("machine_code") or not payload.get("lab_id"):
            self._send_json({"error": "machine_code and lab_id are required"}, status=400)
            return

        store = LocalDataStore()
        store.save_mapping(payload)
        self._send_json({"success": True, "message": "Mapping saved successfully"})

    def handle_get_astm_traffic(self, query):
        limit = int(query.get("limit", [50])[0])
        store = LocalDataStore()
        traffic = store.get_astm_traffic(limit=limit)
        self._send_json(traffic)

    def handle_get_connectivity_logs(self, query):
        limit = int(query.get("limit", [100])[0])
        channel = query.get("channel", ["ALL"])[0]
        store = LocalDataStore()
        logs = store.get_connectivity_logs(limit=limit, channel_filter=channel)
        self._send_json(logs)

    def handle_get_worklist_query(self, query):
        """Live Bidirectional Host Query tester: looks up doctor orders for a sample in HHIMS or local fallback."""
        sample_id = query.get("sample_id", [""])[0].strip()
        if not sample_id:
            self._send_json({"error": "sample_id parameter is required"}, status=400)
            return

        config = AppConfig()
        hq = config.host_query
        from db_manager import DatabaseManager
        from astm_parser import ASTMParser
        db = None
        try:
            from bridge_server import SelectraBridgeServer
            srv = SelectraBridgeServer.get_instance()
            if srv and srv.db:
                db = srv.db
        except Exception:
            db = None
        if db is None:
            db = DatabaseManager(config.db, config.analyzer.machine_id)
        parser = ASTMParser()

        order_info = db.query_order_worklist(
            sample_id,
            exclude_completed=hq.exclude_completed_items,
            use_local_fallback=hq.use_local_fallback_orders
        )
        if order_info and (order_info.get("test_codes") or order_info.get("unmapped_lab_ids")):
            test_codes = order_info.get("test_codes") or []
            hin = order_info.get("hin", "")
            p_name = order_info.get("patient_name", "")
            p_dob = order_info.get("patient_dob", "")
            p_sex = order_info.get("patient_sex", "U")
            priority = order_info.get("priority", "R")
            specimen_type = order_info.get("specimen_type") or hq.default_specimen_type
            lab_ids = order_info.get("lab_ids", [])
            unmapped_lab_ids = order_info.get("unmapped_lab_ids", [])
            source = order_info.get("source", "HHIMS")
            raw_frames = parser.build_astm_query_response(
                sample_id=sample_id,
                test_codes=test_codes,
                hin=hin,
                patient_name=p_name,
                patient_dob=p_dob,
                patient_sex=p_sex,
                priority=priority,
                specimen_type=specimen_type,
                action_code=hq.action_code,
                report_type=hq.report_type,
                protocol_version=hq.protocol_version,
                sender_name=hq.sender_name,
                no_order_mode=hq.no_order_mode,
                max_frame_len=hq.max_frame_len
            )
            frames_decoded = [
                f.decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n").replace("\x02", "<STX>").replace("\x03", "<ETX>").replace("\x17", "<ETB>")
                for f in raw_frames
            ]
            self._send_json({
                "success": True,
                "found": bool(test_codes),
                "sample_id": sample_id,
                "hin": hin,
                "patient_name": p_name,
                "patient_dob": p_dob,
                "patient_sex": p_sex,
                "priority": priority,
                "specimen_type": specimen_type,
                "test_codes": test_codes,
                "lab_ids": lab_ids,
                "unmapped_lab_ids": unmapped_lab_ids,
                "source": source,
                "astm_frames": frames_decoded,
                "message": (
                    f"Found {len(test_codes)} ordered tests ({source}) for Sample '{sample_id}'."
                    if test_codes
                    else f"Order found in {source} for '{sample_id}', but LABIDs {unmapped_lab_ids} have no Dialab Autolyser 450 MachineCode mapping."
                )
            })
        else:
            raw_frames = parser.build_astm_query_response(
                sample_id=sample_id,
                test_codes=[],
                specimen_type=hq.default_specimen_type,
                action_code=hq.action_code,
                protocol_version=hq.protocol_version,
                sender_name=hq.sender_name,
                no_order_mode=hq.no_order_mode,
                max_frame_len=hq.max_frame_len
            )
            frames_decoded = [
                f.decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n").replace("\x02", "<STX>").replace("\x03", "<ETX>").replace("\x17", "<ETB>")
                for f in raw_frames
            ]
            self._send_json({
                "success": True,
                "found": False,
                "sample_id": sample_id,
                "hin": "",
                "patient_name": "",
                "patient_dob": "",
                "patient_sex": "U",
                "priority": "R",
                "specimen_type": hq.default_specimen_type,
                "test_codes": [],
                "lab_ids": [],
                "unmapped_lab_ids": [],
                "source": "NONE",
                "astm_frames": frames_decoded,
                "message": f"No pending tests found for Sample ID '{sample_id}'. (Analyzer receives no-order terminator)."
            })

    def handle_get_worklist_history(self, query):
        """Returns recent Host Query and Worklist transactions."""
        limit = int(query.get("limit", [50])[0])
        store = LocalDataStore()
        queries = store.get_worklist_query_logs(limit=limit)
        self._send_json(queries)

    def handle_get_local_worklist_orders(self, query):
        """Returns active local bench-test worklist orders."""
        limit = int(query.get("limit", [100])[0])
        store = LocalDataStore()
        self._send_json(store.get_local_worklist_orders(limit=limit))

    def handle_post_local_worklist_order(self, payload: Dict[str, Any]):
        """Creates or updates a local bench-test / offline fallback worklist order."""
        sample_id = str(payload.get("sample_id") or "").strip()
        test_codes = payload.get("test_codes")
        if not sample_id or not test_codes:
            self._send_json({"error": "sample_id and test_codes are required"}, status=400)
            return
        store = LocalDataStore()
        ok = store.save_local_worklist_order(payload)
        if ok:
            self._send_json({"success": True, "message": f"Local worklist order saved for '{sample_id}'."})
        else:
            self._send_json({"error": "Failed to save local worklist order"}, status=400)

    def _get_active_tcp_endpoint(self, config: AppConfig):
        """Returns (connect_host, port) for the live TCP listener socket."""
        host = config.network.host if config.network.host not in ("0.0.0.0", "") else "127.0.0.1"
        port = config.network.port
        try:
            from bridge_server import SelectraBridgeServer
            srv = SelectraBridgeServer.get_instance()
            if srv and srv.server_sock:
                sockname = srv.server_sock.getsockname()
                if sockname and len(sockname) >= 2:
                    bound_host = str(sockname[0])
                    host = "127.0.0.1" if bound_host in ("0.0.0.0", "") else bound_host
                    port = int(sockname[1])
        except Exception:
            pass
        return host, port

    def handle_post_simulate_scan(self, payload: Dict[str, Any]):
        """Executes a live end-to-end ASTM Host Query (Q|) barcode scan simulation against the TCP bridge."""
        sample_id = str(payload.get("sample_id") or "").strip()
        if not sample_id:
            self._send_json({"error": "sample_id is required"}, status=400)
            return

        config = AppConfig()
        host, port = self._get_active_tcp_endpoint(config)

        from simulator import simulate_host_query_tcp
        result = simulate_host_query_tcp(
            host=host,
            port=port,
            sample_id=sample_id,
            protocol_version=config.host_query.protocol_version
        )
        status_code = 200 if result.get("success") else 500
        self._send_json(result, status=status_code)

    def handle_post_host_query_config(self, payload: Dict[str, Any]):
        """Updates and persists [HostQuery] settings to config.ini."""
        config = AppConfig()
        hq = config.host_query
        if "enabled" in payload:
            hq.enabled = bool(payload["enabled"])
        if payload.get("default_specimen_type"):
            hq.default_specimen_type = str(payload["default_specimen_type"]).strip().upper()[:15]
        if payload.get("action_code"):
            hq.action_code = str(payload["action_code"]).strip().upper()[:1]
        if payload.get("report_type"):
            hq.report_type = str(payload["report_type"]).strip().upper()[:1]
        if payload.get("protocol_version"):
            hq.protocol_version = str(payload["protocol_version"]).strip()
        if payload.get("sender_name"):
            hq.sender_name = str(payload["sender_name"]).strip()
        if payload.get("frame_mode"):
            hq.frame_mode = str(payload["frame_mode"]).strip().upper()
        if payload.get("no_order_mode"):
            hq.no_order_mode = str(payload["no_order_mode"]).strip().upper()
        if "exclude_completed_items" in payload:
            hq.exclude_completed_items = bool(payload["exclude_completed_items"])
        if "max_frame_len" in payload and payload["max_frame_len"]:
            hq.max_frame_len = max(64, int(payload["max_frame_len"]))
        if "use_local_fallback_orders" in payload:
            hq.use_local_fallback_orders = bool(payload["use_local_fallback_orders"])

        try:
            config.save()
            try:
                from bridge_server import SelectraBridgeServer
                server_instance = SelectraBridgeServer.get_instance()
                if server_instance:
                    server_instance.reload_config()
            except Exception as re_err:
                logger.warning(f"Could not dynamically notify bridge server: {re_err}")

            store = LocalDataStore()
            store.log_connectivity_event(
                "SYSTEM", "HOST_QUERY_CONFIG", "INFO",
                f"Host Query settings saved (Enabled: {hq.enabled}, FrameMode: {hq.frame_mode}, Specimen: {hq.default_specimen_type})",
                client_info=f"Action={hq.action_code} Report={hq.report_type}"
            )
            self._send_json({"success": True, "message": "Bidirectional Host Query settings saved!"})
        except Exception as e:
            self._send_json({"error": f"Failed to save Host Query settings: {e}"}, status=500)

    def handle_post_variable_serial_config(self, payload: Dict[str, Any]):
        """Updates and persists [VariableSerial] protocol layout & polling settings to config.ini."""
        config = AppConfig()
        vs = config.variable_serial
        if payload.get("protocol_mode"):
            pm = str(payload["protocol_mode"]).strip().upper()
            if pm in ("VARIABLE_SERIAL", "AUTO", "ASTM"):
                vs.protocol_mode = pm
        if "poll_enabled" in payload:
            vs.poll_enabled = bool(payload["poll_enabled"])
        if payload.get("poll_interval_seconds") is not None:
            vs.poll_interval_seconds = max(1, int(payload["poll_interval_seconds"]))
        for fld, min_v in [
            ("patient_code_len", 1),
            ("list_type_len", 0),
            ("sample_type_len", 0),
            ("report_count_len", 1),
            ("test_code_len", 1),
            ("result_value_len", 1),
            ("flag_len", 0),
            ("checksum_len", 0),
        ]:
            if payload.get(fld) is not None and str(payload[fld]).strip() != "":
                setattr(vs, fld, max(min_v, int(payload[fld])))

        try:
            config.save()
            try:
                from bridge_server import SelectraBridgeServer
                server_instance = SelectraBridgeServer.get_instance()
                if server_instance:
                    server_instance.reload_config()
            except Exception as re_err:
                logger.warning(f"Could not dynamically notify bridge server: {re_err}")

            store = LocalDataStore()
            store.log_connectivity_event(
                "SYSTEM", "VAR_SERIAL_CONFIG", "INFO",
                f"Variable Serial protocol settings saved (Mode: {vs.protocol_mode}, Poll: {vs.poll_enabled} @ {vs.poll_interval_seconds}s)",
                client_info=f"Layout={vs.patient_code_len}/{vs.test_code_len}/{vs.result_value_len}/CS{vs.checksum_len}",
            )
            self._send_json({"success": True, "message": "Dialab Variable Serial settings saved!", "variable_serial": {
                "protocol_mode": vs.protocol_mode,
                "poll_enabled": vs.poll_enabled,
                "poll_interval_seconds": vs.poll_interval_seconds,
                "patient_code_len": vs.patient_code_len,
                "test_code_len": vs.test_code_len,
                "result_value_len": vs.result_value_len,
                "checksum_len": vs.checksum_len,
            }})
        except Exception as e:
            self._send_json({"error": f"Failed to save Variable Serial settings: {e}"}, status=500)

    def handle_post_variable_serial_poll(self, payload: Dict[str, Any]):
        """Triggers an immediate STX -> ACK -> R/L/A poll on the active COM port."""
        cmd = str(payload.get("command") or "R").strip().upper()
        try:
            from bridge_server import SelectraBridgeServer
            srv = SelectraBridgeServer.get_instance()
            if srv and srv.serial_listener:
                res = srv.serial_listener.poll_variable_serial(command=cmd)
                self._send_json(res, status=200)
                return
            self._send_json({
                "success": False,
                "status": "SERVER_UNAVAILABLE",
                "command": cmd,
                "message": "Bridge serial listener is not initialized in this mode.",
            }, status=200)
        except Exception as e:
            self._send_json({"success": False, "status": "ERROR", "message": str(e)}, status=500)

    def handle_post_variable_serial_push_order(self, payload: Dict[str, Any]):
        """Builds and pushes (or previews when COM offline) a fixed-width Variable Serial patient order frame."""
        sample_id = str(payload.get("sample_id") or "").strip()
        test_codes = payload.get("test_codes") or []
        if isinstance(test_codes, str):
            test_codes = [c.strip() for c in test_codes.split(",") if c.strip()]
        list_type = str(payload.get("list_type") or "T").strip().upper()[:1] or "T"
        sample_type = str(payload.get("sample_type") or "S").strip().upper()[:1] or "S"
        if not sample_id or not test_codes:
            self._send_json({"error": "sample_id and test_codes are required"}, status=400)
            return

        try:
            from bridge_server import SelectraBridgeServer
            srv = SelectraBridgeServer.get_instance()
            if srv and srv.serial_listener:
                res = srv.serial_listener.push_variable_worklist_order(
                    sample_id=sample_id,
                    test_codes=test_codes,
                    list_type=list_type,
                    sample_type=sample_type,
                )
                self._send_json(res, status=200)
                return

            cfg = AppConfig()
            vs = cfg.variable_serial
            layout = VariableSerialLayout(
                patient_code_len=vs.patient_code_len,
                list_type_len=vs.list_type_len,
                sample_type_len=vs.sample_type_len,
                report_count_len=vs.report_count_len,
                test_code_len=vs.test_code_len,
                result_value_len=vs.result_value_len,
                flag_len=vs.flag_len,
                checksum_len=vs.checksum_len,
            )
            frame = build_variable_worklist_frame(sample_id, test_codes, list_type, sample_type, layout)
            self._send_json({
                "success": True,
                "transmitted": False,
                "status": "PREVIEW_ONLY",
                "frame_ascii": frame[1:-1].decode("latin1", errors="replace"),
                "frame_hex": frame.hex(" "),
                "message": f"Built fixed-width Dialab Variable Serial order frame for '{sample_id}' ({len(test_codes)} tests).",
            })
        except Exception as e:
            self._send_json({"success": False, "error": str(e)}, status=500)


    def handle_get_logs(self):
        config = AppConfig()
        log_file = config.log.log_file
        lines = []
        if os.path.exists(log_file):
            try:
                with open(log_file, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()[-80:]  # last 80 lines
            except Exception as e:
                lines = [f"Error reading log file: {e}"]
        else:
            lines = ["Log file initialized. Waiting for incoming transmissions..."]

        self._send_json({"logs": lines})

    def handle_post_simulate(self, payload):
        preset = payload.get("preset", "normal")
        protocol = str(payload.get("protocol") or "").strip().lower()
        channel = payload.get("channel", "tcp")
        config = AppConfig()
        host, port = self._get_active_tcp_endpoint(config)

        try:
            barcode = f"NAVY-{int(time.time()) % 100000:05d}"
            hin = f"HIN-{int(time.time()) % 900000 + 100000}"

            if protocol == "variable_serial" or preset == "variable_serial":
                target_barcode = payload.get("barcode") or barcode
                res = simulate_variable_serial_tcp(host=host, port=port, sample_order_id=target_barcode)
                self._send_json({
                    "success": res.get("success", False),
                    "protocol": "variable_serial",
                    "sample_id": target_barcode,
                    "frame_preview": res.get("frame_preview", ""),
                    "message": f"Variable Serial fixed-width report (STX/EOT Mod-256) dispatched for '{target_barcode}' (ACK={res.get('ack_received')}).",
                })
                return

            if channel == "serial":
                serial_port = payload.get("serial_port", config.serial.port)
                from simulator import simulate_analyzer_serial_run
                simulate_analyzer_serial_run(
                    port=serial_port,
                    baudrate=config.serial.baudrate,
                    sample_order_id=payload.get("barcode", barcode),
                    patient_hin=payload.get("patient_hin", hin)
                )
            else:
                if preset == "normal":
                    simulate_analyzer_run(host=host, port=port, sample_order_id=barcode, patient_hin=hin)
                elif preset == "linearity_low":
                    simulate_analyzer_run(host=host, port=port, sample_order_id=f"{barcode}-LOW", patient_hin=hin)
                elif preset == "linearity_high":
                    simulate_analyzer_run(host=host, port=port, sample_order_id=f"{barcode}-HIGH", patient_hin=hin)
                elif preset == "unmapped":
                    simulate_analyzer_run(host=host, port=port, sample_order_id=f"{barcode}-UNMAP", patient_hin=hin)
                elif preset == "custom":
                    b_code = payload.get("barcode", barcode)
                    p_hin = payload.get("patient_hin", hin)
                    simulate_analyzer_run(host=host, port=port, sample_order_id=b_code, patient_hin=p_hin)

            self._send_json({"success": True, "message": f"Simulation '{preset}' on {channel.upper()} dispatched successfully"})
        except Exception as e:
            self._send_json({"error": f"Simulation failed: {e}"}, status=500)

    def handle_post_sshtunnel_config(self, payload: Dict[str, Any]):
        """Updates and persists SSHTunnel configuration to config.ini."""
        config = AppConfig()
        if "enabled" in payload:
            config.ssh_tunnel.enabled = bool(payload["enabled"])
        if "ssh_host" in payload:
            config.ssh_tunnel.ssh_host = str(payload["ssh_host"]).strip()
        if "ssh_port" in payload:
            config.ssh_tunnel.ssh_port = int(payload["ssh_port"])
        if "ssh_user" in payload:
            config.ssh_tunnel.ssh_user = str(payload["ssh_user"]).strip()
        if "ssh_password" in payload:
            config.ssh_tunnel.ssh_password = str(payload["ssh_password"])
        if "ssh_pkey" in payload:
            config.ssh_tunnel.ssh_pkey = str(payload["ssh_pkey"]).strip()
        if "remote_bind_host" in payload:
            config.ssh_tunnel.remote_bind_host = str(payload["remote_bind_host"]).strip()
        if "remote_bind_port" in payload:
            config.ssh_tunnel.remote_bind_port = int(payload["remote_bind_port"])
        if "local_bind_port" in payload:
            config.ssh_tunnel.local_bind_port = int(payload["local_bind_port"])

        try:
            config.save()
            store = LocalDataStore()
            status_str = "ENABLED" if config.ssh_tunnel.enabled else "DISABLED"
            store.log_connectivity_event(
                "SSHTUNNEL",
                status_str,
                "INFO",
                f"SSH Tunnel config saved. Server: {config.ssh_tunnel.ssh_host}:{config.ssh_tunnel.ssh_port}",
                client_info=f"{config.ssh_tunnel.ssh_host}:{config.ssh_tunnel.ssh_port}"
            )
            self._send_json({
                "success": True,
                "message": f"Bitvise SSH Tunnel configuration saved ({status_str}).",
                "config": {
                    "enabled": config.ssh_tunnel.enabled,
                    "ssh_host": config.ssh_tunnel.ssh_host,
                    "ssh_port": config.ssh_tunnel.ssh_port,
                    "ssh_user": config.ssh_tunnel.ssh_user,
                    "remote_bind_host": config.ssh_tunnel.remote_bind_host,
                    "remote_bind_port": config.ssh_tunnel.remote_bind_port,
                    "local_bind_port": config.ssh_tunnel.local_bind_port
                }
            })
        except Exception as e:
            self._send_json({"error": f"Failed to save SSH Tunnel configuration: {e}"}, status=500)

    def handle_get_auth_status(self):
        config = AppConfig()
        lock_enabled = bool(getattr(config.security, "admin_lock_enabled", True))
        unlocked = self._is_admin_unlocked()
        self._send_json({"lock_enabled": lock_enabled, "unlocked": unlocked})

    def handle_post_auth_unlock(self, payload: Dict[str, Any]):
        config = AppConfig()
        pin = str(payload.get("pin", "")).strip()
        stored_hash = getattr(config.security, "admin_pin_hash", "")
        if verify_pin(pin, stored_hash):
            token = ADMIN_SESSIONS.issue_token(ttl_seconds=1800)
            self._send_json({"success": True, "token": token, "expires_in": 1800, "unlocked": True})
        else:
            self._send_json({"success": False, "error": "Invalid Admin PIN."}, status=401)

    def handle_post_auth_lock(self):
        ADMIN_SESSIONS.revoke_all()
        self._send_json({"success": True, "unlocked": False})

    def handle_post_auth_change_pin(self, payload: Dict[str, Any]):
        config = AppConfig()
        current_pin = str(payload.get("current_pin", "")).strip()
        new_pin = str(payload.get("new_pin", "")).strip()
        stored_hash = getattr(config.security, "admin_pin_hash", "")
        if not verify_pin(current_pin, stored_hash):
            self._send_json({"success": False, "error": "Current Admin PIN is incorrect."}, status=401)
            return
        if len(new_pin) < 4:
            self._send_json({"success": False, "error": "New PIN must be at least 4 characters."}, status=400)
            return
        try:
            config.security.admin_pin_hash = hash_pin(new_pin)
            config.security.admin_lock_enabled = True
            config.save()
            ADMIN_SESSIONS.revoke_all()
            new_token = ADMIN_SESSIONS.issue_token(ttl_seconds=1800)
            store = LocalDataStore()
            store.log_connectivity_event("SYSTEM", "ADMIN_PIN_CHANGED", "INFO", "Administrator PIN updated cleanly.")
            self._send_json({"success": True, "token": new_token, "message": "Admin PIN updated and stored safely."})
        except Exception as e:
            self._send_json({"success": False, "error": f"Failed to update PIN: {e}"}, status=500)

    def _send_json(self, data: Any, status: int = 200):
        body = json.dumps(data, indent=2).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            allowed_origin = self._localhost_origin()
            if allowed_origin:
                self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # Browser closed/aborted polling request before response finished; safe to ignore
            pass


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that suppresses harmless browser disconnect tracebacks and prevents Windows port shadowing."""
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


ACTIVE_WEB_PORT = 5156

def run_web_server(port: int = 5156, on_ready=None, bind_host: Optional[str] = None):
    global ACTIVE_WEB_PORT
    if bind_host is None:
        try:
            bind_host = getattr(AppConfig().network, "web_ui_host", "127.0.0.1") or "127.0.0.1"
        except Exception:
            bind_host = "127.0.0.1"

    httpd = None
    for try_port in range(port, port + 20):
        try:
            server_address = (bind_host, try_port)
            httpd = QuietThreadingHTTPServer(server_address, BridgeAPIHandler)
            ACTIVE_WEB_PORT = try_port
            try:
                os.makedirs("logs", exist_ok=True)
                with open(os.path.join("logs", ".active_web_port"), "w", encoding="utf-8") as pf:
                    pf.write(str(try_port))
            except Exception:
                pass
            logger.info(f"Dashboard Web UI running at http://localhost:{try_port} (bound to {bind_host})")
            if callable(on_ready):
                try:
                    on_ready(try_port)
                except Exception as cb_err:
                    logger.warning(f"on_ready callback error: {cb_err}")
            break
        except OSError:
            logger.warning(f"Port {try_port} in use, trying port {try_port + 1}...")
    
    if not httpd:
        logger.error("Could not find free port for Web UI server.")
        return

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Web server stopped.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    web_port = int(sys.argv[1]) if len(sys.argv) > 1 else 5156
    run_web_server(web_port)
