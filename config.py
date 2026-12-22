"""
Configuration Module for Dialab Autolyser 450 Integration Bridge
Navy Hospital HHIMS Middleware Integration Specification
"""

import os
import sys
import configparser
from dataclasses import dataclass
from typing import Dict, Optional
from security import encrypt_secret, decrypt_secret


def parse_env_file(env_path: str) -> Dict[str, str]:
    """
    Lightweight stdlib .env parser (Python 3.7+ compatible).
    Supports KEY=VALUE, optional single/double quotes, and # / ; comments.
    """
    values: Dict[str, str] = {}
    if not env_path or not os.path.exists(env_path):
        return values

    try:
        with open(env_path, "r", encoding="utf-8-sig") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or line.startswith(";"):
                    continue
                if line.lower().startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip()
                if not key:
                    continue
                if (val.startswith('"') and val.endswith('"') and len(val) >= 2) or (
                    val.startswith("'") and val.endswith("'") and len(val) >= 2
                ):
                    val = val[1:-1]
                else:
                    for comment_marker in (" #", "\t#", " ;", "\t;"):
                        idx = val.find(comment_marker)
                        if idx != -1:
                            val = val[:idx].strip()
                values[key] = val
    except Exception:
        pass
    return values


def update_env_file(env_path: str, updates: Dict[str, str]) -> bool:
    """
    Updates existing keys in-place inside a .env file (preserving comments and order),
    or appends new keys if missing.
    """
    if not env_path or not os.path.exists(env_path):
        return False

    try:
        with open(env_path, "r", encoding="utf-8-sig") as f:
            lines = f.readlines()

        remaining = dict(updates)
        new_lines = []
        for raw_line in lines:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith(";") or "=" not in stripped:
                new_lines.append(raw_line)
                continue
            key_part = stripped.split("=", 1)[0].strip()
            if key_part in remaining:
                new_val = remaining.pop(key_part)
                eol = "\n" if raw_line.endswith("\n") else ""
                new_lines.append(f"{key_part}={new_val}{eol}")
            else:
                new_lines.append(raw_line)

        if remaining:
            if new_lines and not new_lines[-1].endswith("\n"):
                new_lines[-1] += "\n"
            for k, v in remaining.items():
                new_lines.append(f"{k}={v}\n")

        with open(env_path, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        return True
    except Exception:
        return False


@dataclass
class DatabaseConfig:
    host: str = "10.40.3.52"
    port: int = 3306
    user: str = "lab_analyzer"
    password: str = ""
    database: str = "hhims_navy_new"
    connect_timeout: int = 5
    retry_interval: int = 15


@dataclass
class NetworkConfig:
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 5001
    tcp_role: str = "SERVER"          # SERVER, CLIENT, or BOTH
    remote_host: str = ""             # Analyzer PC IP when tcp_role is CLIENT or BOTH
    remote_port: int = 5000           # Analyzer PC TCP port when tcp_role is CLIENT or BOTH
    web_ui_port: int = 5156
    web_ui_host: str = "127.0.0.1"
    timeout: int = 30
    handshake_timeout: float = 2.0
    buffer_size: int = 4096
    max_frame_retries: int = 3
    auto_open_browser: bool = False


@dataclass
class SecurityConfig:
    admin_lock_enabled: bool = True
    admin_pin_hash: str = ""




@dataclass
class SerialConfig:
    enabled: bool = True
    port: str = "COM2"
    baudrate: int = 9600
    bytesize: int = 8
    parity: str = "N"          # 'N', 'E', 'O', 'M', 'S'
    stopbits: float = 1        # 1, 1.5, 2
    timeout: float = 1.0       # Read timeout in seconds
    rtscts: bool = False
    xonxoff: bool = False


@dataclass
class AnalyzerConfig:
    machine_id: str = "AL450"
    name: str = "Dialab Autolyser 450 Biochemistry Analyzer"
    location: str = "Navy Hospital Biochemistry Lab"
    require_mlt_validation: bool = False


@dataclass
class LogConfig:
    log_level: str = "INFO"
    log_file: str = "logs/autolyser450_navy.log"
    max_bytes: int = 10485760
    backup_count: int = 10
    console_logging: bool = True


@dataclass
class SSHTunnelConfig:
    enabled: bool = False
    ssh_host: str = ""
    ssh_port: int = 22
    ssh_user: str = ""
    ssh_password: str = ""
    ssh_pkey: str = ""
    remote_bind_host: str = "127.0.0.1"
    remote_bind_port: int = 3306
    local_bind_port: int = 3307


@dataclass
class HostQueryConfig:
    enabled: bool = True
    default_specimen_type: str = "SERUM"
    action_code: str = "N"
    report_type: str = "Q"
    protocol_version: str = "LIS2-A"
    sender_name: str = "Autolyser450Bridge"
    frame_mode: str = "AUTO"           # AUTO, MULTI_FRAME, SINGLE_FRAME
    no_order_mode: str = "L_I"         # L_I (L|1|I) or O_Y (O|...|Y)
    exclude_completed_items: bool = False
    max_frame_len: int = 240
    use_local_fallback_orders: bool = True


@dataclass
class VariableSerialConfig:
    protocol_mode: str = "AUTO"             # AUTO (ASTM + Variable Serial Auto-Convert), VARIABLE_SERIAL, ASTM
    poll_enabled: bool = False
    poll_interval_seconds: int = 5
    patient_code_len: int = 15
    list_type_len: int = 1
    sample_type_len: int = 1
    report_count_len: int = 3
    test_code_len: int = 4
    result_value_len: int = 7
    flag_len: int = 0
    checksum_len: int = 3


class AppConfig:
    def __init__(self, config_file_path: str = "config.ini", env_file_path: Optional[str] = None):
        if not os.path.isabs(config_file_path):
            if getattr(sys, "frozen", False):
                exe_dir = os.path.dirname(sys.executable)
                candidate = os.path.join(exe_dir, config_file_path)
                if os.path.exists(candidate):
                    config_file_path = candidate
                else:
                    alt = os.path.join(getattr(sys, "_MEIPASS", exe_dir), config_file_path)
                    if os.path.exists(alt):
                        config_file_path = alt
        self.config_path = config_file_path

        if env_file_path is not None:
            self.env_path = env_file_path
        elif getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(sys.executable)
            self.env_path = os.path.join(exe_dir, ".env")
        else:
            cfg_dir = os.path.dirname(os.path.abspath(config_file_path))
            self.env_path = os.path.join(cfg_dir, ".env")

        self.db = DatabaseConfig()
        self.network = NetworkConfig()
        self.serial = SerialConfig()
        self.analyzer = AnalyzerConfig()
        self.log = LogConfig()
        self.ssh_tunnel = SSHTunnelConfig()
        self.host_query = HostQueryConfig()
        self.variable_serial = VariableSerialConfig()
        self.security = SecurityConfig()
        self.load()

    def load(self):
        if os.path.exists(self.config_path):
            parser = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
            parser.read(self.config_path, encoding="utf-8-sig")

            def _get_str(sec, key, default):
                val = sec.get(key, str(default))
                return val.split(";")[0].split("#")[0].strip()

            def _get_int(sec, key, default):
                val = _get_str(sec, key, str(default))
                try:
                    return int(val)
                except Exception:
                    return int(default)

            def _get_float(sec, key, default):
                val = _get_str(sec, key, str(default))
                try:
                    return float(val)
                except Exception:
                    return float(default)

            def _get_bool(sec, key, default):
                val = _get_str(sec, key, str(default)).lower()
                return val in ("true", "1", "yes", "on")

            if "Database" in parser:
                sec = parser["Database"]
                self.db.host = _get_str(sec, "host", self.db.host)
                self.db.port = _get_int(sec, "port", self.db.port)
                self.db.user = _get_str(sec, "user", self.db.user)
                self.db.password = _get_str(sec, "password", self.db.password)
                self.db.database = _get_str(sec, "database", self.db.database)
                self.db.connect_timeout = _get_int(sec, "connect_timeout", self.db.connect_timeout)
                self.db.retry_interval = _get_int(sec, "retry_interval", self.db.retry_interval)

            if "Network" in parser:
                sec = parser["Network"]
                self.network.enabled = _get_bool(sec, "enabled", self.network.enabled)
                self.network.host = _get_str(sec, "host", self.network.host)
                self.network.port = _get_int(sec, "port", self.network.port)
                role = _get_str(sec, "tcp_role", self.network.tcp_role).upper()
                if role in ("SERVER", "CLIENT", "BOTH"):
                    self.network.tcp_role = role
                self.network.remote_host = _get_str(sec, "remote_host", self.network.remote_host)
                self.network.remote_port = _get_int(sec, "remote_port", self.network.remote_port)
                self.network.web_ui_port = _get_int(sec, "web_ui_port", self.network.web_ui_port)
                self.network.web_ui_host = _get_str(sec, "web_ui_host", self.network.web_ui_host) or "127.0.0.1"
                self.network.timeout = _get_int(sec, "timeout", self.network.timeout)
                self.network.handshake_timeout = _get_float(sec, "handshake_timeout", self.network.handshake_timeout)
                self.network.buffer_size = _get_int(sec, "buffer_size", self.network.buffer_size)
                self.network.max_frame_retries = _get_int(sec, "max_frame_retries", self.network.max_frame_retries)
                self.network.auto_open_browser = _get_bool(sec, "auto_open_browser", self.network.auto_open_browser)

            if "Serial" in parser:
                sec = parser["Serial"]
                self.serial.enabled = _get_bool(sec, "enabled", self.serial.enabled)
                self.serial.port = _get_str(sec, "port", self.serial.port)
                self.serial.baudrate = _get_int(sec, "baudrate", self.serial.baudrate)
                self.serial.bytesize = _get_int(sec, "bytesize", self.serial.bytesize)
                self.serial.parity = _get_str(sec, "parity", self.serial.parity).upper()
                self.serial.stopbits = _get_float(sec, "stopbits", self.serial.stopbits)
                self.serial.timeout = _get_float(sec, "timeout", self.serial.timeout)
                self.serial.rtscts = _get_bool(sec, "rtscts", self.serial.rtscts)
                self.serial.xonxoff = _get_bool(sec, "xonxoff", self.serial.xonxoff)

            if "Analyzer" in parser:
                sec = parser["Analyzer"]
                self.analyzer.machine_id = _get_str(sec, "machine_id", self.analyzer.machine_id)
                self.analyzer.name = _get_str(sec, "name", self.analyzer.name)
                self.analyzer.location = _get_str(sec, "location", self.analyzer.location)
                self.analyzer.require_mlt_validation = _get_bool(sec, "require_mlt_validation", self.analyzer.require_mlt_validation)

            if "Logging" in parser:
                sec = parser["Logging"]
                self.log.log_level = _get_str(sec, "log_level", self.log.log_level)
                self.log.log_file = _get_str(sec, "log_file", self.log.log_file)
                self.log.max_bytes = _get_int(sec, "max_bytes", self.log.max_bytes)
                self.log.backup_count = _get_int(sec, "backup_count", self.log.backup_count)
                self.log.console_logging = _get_bool(sec, "console_logging", self.log.console_logging)

            if "SSHTunnel" in parser:
                sec = parser["SSHTunnel"]
                self.ssh_tunnel.enabled = _get_bool(sec, "enabled", self.ssh_tunnel.enabled)
                self.ssh_tunnel.ssh_host = _get_str(sec, "ssh_host", self.ssh_tunnel.ssh_host)
                self.ssh_tunnel.ssh_port = _get_int(sec, "ssh_port", self.ssh_tunnel.ssh_port)
                self.ssh_tunnel.ssh_user = _get_str(sec, "ssh_user", self.ssh_tunnel.ssh_user)
                self.ssh_tunnel.ssh_password = _get_str(sec, "ssh_password", self.ssh_tunnel.ssh_password)
                self.ssh_tunnel.ssh_pkey = _get_str(sec, "ssh_pkey", self.ssh_tunnel.ssh_pkey)
                self.ssh_tunnel.remote_bind_host = _get_str(sec, "remote_bind_host", self.ssh_tunnel.remote_bind_host)
                self.ssh_tunnel.remote_bind_port = _get_int(sec, "remote_bind_port", self.ssh_tunnel.remote_bind_port)
                self.ssh_tunnel.local_bind_port = _get_int(sec, "local_bind_port", self.ssh_tunnel.local_bind_port)

            if "HostQuery" in parser:
                sec = parser["HostQuery"]
                self.host_query.enabled = _get_bool(sec, "enabled", self.host_query.enabled)
                self.host_query.default_specimen_type = _get_str(sec, "default_specimen_type", self.host_query.default_specimen_type).upper() or "SERUM"
                self.host_query.action_code = _get_str(sec, "action_code", self.host_query.action_code).upper()[:1] or "N"
                self.host_query.report_type = _get_str(sec, "report_type", self.host_query.report_type).upper()[:1] or "Q"
                self.host_query.protocol_version = _get_str(sec, "protocol_version", self.host_query.protocol_version) or "LIS2-A"
                self.host_query.sender_name = _get_str(sec, "sender_name", self.host_query.sender_name) or "Autolyser450Bridge"
                self.host_query.frame_mode = _get_str(sec, "frame_mode", self.host_query.frame_mode).upper() or "AUTO"
                self.host_query.no_order_mode = _get_str(sec, "no_order_mode", self.host_query.no_order_mode).upper() or "L_I"
                self.host_query.exclude_completed_items = _get_bool(sec, "exclude_completed_items", self.host_query.exclude_completed_items)
                self.host_query.max_frame_len = _get_int(sec, "max_frame_len", self.host_query.max_frame_len)
                self.host_query.use_local_fallback_orders = _get_bool(sec, "use_local_fallback_orders", self.host_query.use_local_fallback_orders)

            if "Security" in parser:
                sec = parser["Security"]
                self.security.admin_lock_enabled = _get_bool(sec, "admin_lock_enabled", self.security.admin_lock_enabled)
                self.security.admin_pin_hash = _get_str(sec, "admin_pin_hash", self.security.admin_pin_hash)

            if "VariableSerial" in parser:
                sec = parser["VariableSerial"]
                pm = _get_str(sec, "protocol_mode", self.variable_serial.protocol_mode).upper()
                if pm in ("VARIABLE_SERIAL", "AUTO", "ASTM"):
                    self.variable_serial.protocol_mode = pm
                self.variable_serial.poll_enabled = _get_bool(sec, "poll_enabled", self.variable_serial.poll_enabled)
                self.variable_serial.poll_interval_seconds = max(1, _get_int(sec, "poll_interval_seconds", self.variable_serial.poll_interval_seconds))
                self.variable_serial.patient_code_len = max(1, _get_int(sec, "patient_code_len", self.variable_serial.patient_code_len))
                self.variable_serial.list_type_len = max(0, _get_int(sec, "list_type_len", self.variable_serial.list_type_len))
                self.variable_serial.sample_type_len = max(0, _get_int(sec, "sample_type_len", self.variable_serial.sample_type_len))
                self.variable_serial.report_count_len = max(1, _get_int(sec, "report_count_len", self.variable_serial.report_count_len))
                self.variable_serial.test_code_len = max(1, _get_int(sec, "test_code_len", self.variable_serial.test_code_len))
                self.variable_serial.result_value_len = max(1, _get_int(sec, "result_value_len", self.variable_serial.result_value_len))
                self.variable_serial.flag_len = max(0, _get_int(sec, "flag_len", self.variable_serial.flag_len))
                self.variable_serial.checksum_len = max(0, _get_int(sec, "checksum_len", self.variable_serial.checksum_len))

        self._apply_env_overrides()
        self.db.password = decrypt_secret(self.db.password)
        self.ssh_tunnel.ssh_password = decrypt_secret(self.ssh_tunnel.ssh_password)

    def _apply_env_overrides(self):
        """Applies overrides from .env file and OS environment variables."""
        env_map = parse_env_file(self.env_path)
        for k, v in os.environ.items():
            if k.startswith(("BRIDGE_", "TCP_", "WEB_UI_", "SERIAL_", "DB_", "HOST_QUERY_", "VAR_SERIAL_", "PROTOCOL_MODE", "MACHINE_ID")):
                env_map[k] = v

        if not env_map:
            return

        def _env_str(keys, current):
            for k in keys:
                if k in env_map and str(env_map[k]).strip() != "":
                    return str(env_map[k]).strip()
            return current

        def _env_int(keys, current):
            for k in keys:
                if k in env_map and str(env_map[k]).strip() != "":
                    try:
                        return int(str(env_map[k]).strip())
                    except Exception:
                        pass
            return current

        def _env_bool(keys, current):
            for k in keys:
                if k in env_map and str(env_map[k]).strip() != "":
                    return str(env_map[k]).strip().lower() in ("true", "1", "yes", "on")
            return current

        self.network.host = _env_str(("BRIDGE_HOST", "TCP_HOST"), self.network.host)
        self.network.port = _env_int(("BRIDGE_PORT", "TCP_PORT"), self.network.port)
        self.network.enabled = _env_bool(("BRIDGE_TCP_ENABLED", "TCP_ENABLED"), self.network.enabled)
        self.network.web_ui_port = _env_int(("WEB_UI_PORT",), self.network.web_ui_port)
        self.network.web_ui_host = _env_str(("WEB_UI_HOST",), self.network.web_ui_host)

        self.analyzer.machine_id = _env_str(("MACHINE_ID",), self.analyzer.machine_id)

        self.serial.enabled = _env_bool(("SERIAL_ENABLED",), self.serial.enabled)
        self.serial.port = _env_str(("SERIAL_PORT",), self.serial.port)
        self.serial.baudrate = _env_int(("SERIAL_BAUDRATE",), self.serial.baudrate)

        self.db.host = _env_str(("DB_HOST",), self.db.host)
        self.db.port = _env_int(("DB_PORT",), self.db.port)
        self.db.user = _env_str(("DB_USER",), self.db.user)
        if "DB_PASSWORD" in env_map:
            self.db.password = env_map["DB_PASSWORD"]
        self.db.database = _env_str(("DB_NAME", "DB_DATABASE"), self.db.database)

        self.host_query.enabled = _env_bool(("HOST_QUERY_ENABLED",), self.host_query.enabled)
        self.host_query.frame_mode = _env_str(("HOST_QUERY_FRAME_MODE",), self.host_query.frame_mode).upper() or self.host_query.frame_mode
        self.host_query.default_specimen_type = _env_str(("HOST_QUERY_SPECIMEN_TYPE",), self.host_query.default_specimen_type).upper() or self.host_query.default_specimen_type
        self.host_query.action_code = (_env_str(("HOST_QUERY_ACTION_CODE",), self.host_query.action_code).upper()[:1] or self.host_query.action_code)
        self.host_query.report_type = (_env_str(("HOST_QUERY_REPORT_TYPE",), self.host_query.report_type).upper()[:1] or self.host_query.report_type)
        self.host_query.no_order_mode = _env_str(("HOST_QUERY_NO_ORDER_MODE",), self.host_query.no_order_mode).upper() or self.host_query.no_order_mode
        self.host_query.use_local_fallback_orders = _env_bool(("HOST_QUERY_LOCAL_FALLBACK",), self.host_query.use_local_fallback_orders)

        pm_env = _env_str(("VAR_SERIAL_PROTOCOL_MODE", "PROTOCOL_MODE"), self.variable_serial.protocol_mode).upper()
        if pm_env in ("VARIABLE_SERIAL", "AUTO", "ASTM"):
            self.variable_serial.protocol_mode = pm_env
        self.variable_serial.poll_enabled = _env_bool(("VAR_SERIAL_POLL_ENABLED",), self.variable_serial.poll_enabled)
        self.variable_serial.poll_interval_seconds = max(1, _env_int(("VAR_SERIAL_POLL_INTERVAL",), self.variable_serial.poll_interval_seconds))

    def save(self):
        """Saves current configuration to the config.ini file."""
        parser = configparser.ConfigParser()
        if os.path.exists(self.config_path):
            parser.read(self.config_path, encoding="utf-8-sig")

        enc_db_password = encrypt_secret(self.db.password, portable=False)
        enc_ssh_password = encrypt_secret(self.ssh_tunnel.ssh_password, portable=False)

        if not parser.has_section("Database"):
            parser.add_section("Database")
        parser.set("Database", "host", str(self.db.host))
        parser.set("Database", "port", str(self.db.port))
        parser.set("Database", "user", str(self.db.user))
        parser.set("Database", "password", enc_db_password)
        parser.set("Database", "database", str(self.db.database))
        parser.set("Database", "connect_timeout", str(self.db.connect_timeout))
        parser.set("Database", "retry_interval", str(self.db.retry_interval))

        if not parser.has_section("Network"):
            parser.add_section("Network")
        parser.set("Network", "enabled", "true" if self.network.enabled else "false")
        parser.set("Network", "host", str(self.network.host))
        parser.set("Network", "port", str(self.network.port))
        parser.set("Network", "tcp_role", str(self.network.tcp_role))
        parser.set("Network", "remote_host", str(self.network.remote_host))
        parser.set("Network", "remote_port", str(self.network.remote_port))
        parser.set("Network", "web_ui_port", str(self.network.web_ui_port))
        parser.set("Network", "web_ui_host", str(self.network.web_ui_host))
        parser.set("Network", "timeout", str(self.network.timeout))
        parser.set("Network", "handshake_timeout", str(self.network.handshake_timeout))
        parser.set("Network", "buffer_size", str(self.network.buffer_size))
        parser.set("Network", "max_frame_retries", str(self.network.max_frame_retries))
        parser.set("Network", "auto_open_browser", "true" if self.network.auto_open_browser else "false")

        if not parser.has_section("Serial"):
            parser.add_section("Serial")
        parser.set("Serial", "enabled", "true" if self.serial.enabled else "false")
        parser.set("Serial", "port", str(self.serial.port))
        parser.set("Serial", "baudrate", str(self.serial.baudrate))
        parser.set("Serial", "bytesize", str(self.serial.bytesize))
        parser.set("Serial", "parity", str(self.serial.parity))
        parser.set("Serial", "stopbits", str(self.serial.stopbits))
        parser.set("Serial", "timeout", str(self.serial.timeout))
        parser.set("Serial", "rtscts", "true" if self.serial.rtscts else "false")
        parser.set("Serial", "xonxoff", "true" if self.serial.xonxoff else "false")

        if not parser.has_section("Analyzer"):
            parser.add_section("Analyzer")
        parser.set("Analyzer", "machine_id", str(self.analyzer.machine_id))
        parser.set("Analyzer", "name", str(self.analyzer.name))
        parser.set("Analyzer", "location", str(self.analyzer.location))
        parser.set("Analyzer", "require_mlt_validation", "true" if self.analyzer.require_mlt_validation else "false")

        if not parser.has_section("Logging"):
            parser.add_section("Logging")
        parser.set("Logging", "log_level", str(self.log.log_level))
        parser.set("Logging", "log_file", str(self.log.log_file))
        parser.set("Logging", "max_bytes", str(self.log.max_bytes))
        parser.set("Logging", "backup_count", str(self.log.backup_count))
        parser.set("Logging", "console_logging", "true" if self.log.console_logging else "false")

        if not parser.has_section("SSHTunnel"):
            parser.add_section("SSHTunnel")
        parser.set("SSHTunnel", "enabled", "true" if self.ssh_tunnel.enabled else "false")
        parser.set("SSHTunnel", "ssh_host", str(self.ssh_tunnel.ssh_host))
        parser.set("SSHTunnel", "ssh_port", str(self.ssh_tunnel.ssh_port))
        parser.set("SSHTunnel", "ssh_user", str(self.ssh_tunnel.ssh_user))
        parser.set("SSHTunnel", "ssh_password", enc_ssh_password)
        parser.set("SSHTunnel", "ssh_pkey", str(self.ssh_tunnel.ssh_pkey))
        parser.set("SSHTunnel", "remote_bind_host", str(self.ssh_tunnel.remote_bind_host))
        parser.set("SSHTunnel", "remote_bind_port", str(self.ssh_tunnel.remote_bind_port))
        parser.set("SSHTunnel", "local_bind_port", str(self.ssh_tunnel.local_bind_port))

        if not parser.has_section("HostQuery"):
            parser.add_section("HostQuery")
        parser.set("HostQuery", "enabled", "true" if self.host_query.enabled else "false")
        parser.set("HostQuery", "default_specimen_type", str(self.host_query.default_specimen_type))
        parser.set("HostQuery", "action_code", str(self.host_query.action_code))
        parser.set("HostQuery", "report_type", str(self.host_query.report_type))
        parser.set("HostQuery", "protocol_version", str(self.host_query.protocol_version))
        parser.set("HostQuery", "sender_name", str(self.host_query.sender_name))
        parser.set("HostQuery", "frame_mode", str(self.host_query.frame_mode))
        parser.set("HostQuery", "no_order_mode", str(self.host_query.no_order_mode))
        parser.set("HostQuery", "exclude_completed_items", "true" if self.host_query.exclude_completed_items else "false")
        parser.set("HostQuery", "max_frame_len", str(self.host_query.max_frame_len))
        parser.set("HostQuery", "use_local_fallback_orders", "true" if self.host_query.use_local_fallback_orders else "false")

        if not parser.has_section("Security"):
            parser.add_section("Security")
        parser.set("Security", "admin_lock_enabled", "true" if self.security.admin_lock_enabled else "false")
        parser.set("Security", "admin_pin_hash", str(self.security.admin_pin_hash))

        if not parser.has_section("VariableSerial"):
            parser.add_section("VariableSerial")
        parser.set("VariableSerial", "protocol_mode", str(self.variable_serial.protocol_mode))
        parser.set("VariableSerial", "poll_enabled", "true" if self.variable_serial.poll_enabled else "false")
        parser.set("VariableSerial", "poll_interval_seconds", str(self.variable_serial.poll_interval_seconds))
        parser.set("VariableSerial", "patient_code_len", str(self.variable_serial.patient_code_len))
        parser.set("VariableSerial", "list_type_len", str(self.variable_serial.list_type_len))
        parser.set("VariableSerial", "sample_type_len", str(self.variable_serial.sample_type_len))
        parser.set("VariableSerial", "report_count_len", str(self.variable_serial.report_count_len))
        parser.set("VariableSerial", "test_code_len", str(self.variable_serial.test_code_len))
        parser.set("VariableSerial", "result_value_len", str(self.variable_serial.result_value_len))
        parser.set("VariableSerial", "flag_len", str(self.variable_serial.flag_len))
        parser.set("VariableSerial", "checksum_len", str(self.variable_serial.checksum_len))

        with open(self.config_path, "w", encoding="utf-8") as f:
            parser.write(f)

        if self.env_path and os.path.exists(self.env_path):
            update_env_file(self.env_path, {
                "BRIDGE_HOST": str(self.network.host),
                "BRIDGE_PORT": str(self.network.port),
                "BRIDGE_TCP_ENABLED": "true" if self.network.enabled else "false",
                "WEB_UI_PORT": str(self.network.web_ui_port),
                "MACHINE_ID": str(self.analyzer.machine_id),
                "SERIAL_ENABLED": "true" if self.serial.enabled else "false",
                "SERIAL_PORT": str(self.serial.port),
                "SERIAL_BAUDRATE": str(self.serial.baudrate),
                "DB_HOST": str(self.db.host),
                "DB_PORT": str(self.db.port),
                "DB_USER": str(self.db.user),
                "DB_NAME": str(self.db.database),
                "HOST_QUERY_ENABLED": "true" if self.host_query.enabled else "false",
                "HOST_QUERY_FRAME_MODE": str(self.host_query.frame_mode),
                "HOST_QUERY_SPECIMEN_TYPE": str(self.host_query.default_specimen_type),
                "HOST_QUERY_ACTION_CODE": str(self.host_query.action_code),
                "HOST_QUERY_REPORT_TYPE": str(self.host_query.report_type),
                "HOST_QUERY_NO_ORDER_MODE": str(self.host_query.no_order_mode),
                "HOST_QUERY_LOCAL_FALLBACK": "true" if self.host_query.use_local_fallback_orders else "false",
            })
