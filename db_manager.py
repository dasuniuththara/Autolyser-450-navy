"""
Database Layer for HHIMS (MariaDB / MySQL)
Navy Hospital HHIMS Middleware Integration Specification
"""

import time
import logging
import threading
from datetime import datetime
from typing import Optional, Dict, List, Any, Tuple, Set
from config import DatabaseConfig
from transformer import MappingRule

logger = logging.getLogger("selectra_bridge.db_manager")

try:
    import pymysql
    import pymysql.cursors
    try:
        import pymysql.constants.CLIENT as PYMYSQL_CLIENT
    except Exception:
        PYMYSQL_CLIENT = None
    HAVE_PYMYSQL = True
except ImportError:
    HAVE_PYMYSQL = False
    PYMYSQL_CLIENT = None

try:
    # pyrefly: ignore [missing-import]
    import mysql.connector
    HAVE_MYSQL_CONNECTOR = True
except ImportError:
    HAVE_MYSQL_CONNECTOR = False


class DatabaseManager:
    """
    Manages MySQL/MariaDB connections, mapping lookups, and result injection into HHIMS.
    """

    ALTERNATE_LABIDS = {
        "GLU": (
            "1452", "1453", "1454", "1455", "1456", "1462", "1463", "1464", "1465", "1466", "1467",
            "710", "711", "712", "717", "718", "771", "774", "776", "777", "778", "779", "780",
            "890", "891", "902", "914", "918", "921", "962", "1372", "1411", "1422", "1498",
            "1544", "1545", "1585", "80", "125", "128",
        ),
        "1452": (
            "1452", "1453", "1454", "1455", "1456", "1462", "1463", "1464", "1465", "1466", "1467",
            "710", "711", "712", "717", "718", "771", "774", "776", "777", "778", "779", "780",
            "890", "891", "902", "914", "918", "921", "962", "1372", "1411", "1422", "1498",
            "1544", "1545", "1585",
        ),
        "80": ("80", "125", "128"),
        "GOT": ("1442", "1363", "1552", "1362"),
        "GPT": ("1443", "1365", "1553", "1364"),
        "ALPI": ("1444", "937", "1554"),
        "BILT": ("1445", "1596"),
        "BIDD": ("1446", "954"),
        "GGT": ("1448", "1555"),
        "PT": ("1449", "957"),
        "ALB": ("1450", "1494", "968"),
        "CHO": ("1457", "923", "940", "963", "1413", "1424", "1502", "1549"),
        "HDL": ("1458", "941", "964", "1339", "1414", "1425", "1547"),
        "LDLC": ("1459", "942", "965", "1340", "1415", "1426", "1503", "1548"),
        "TRI": ("1460", "943", "966", "1341", "1416", "1427", "1504", "1550"),
        "TCR": ("1461", "944", "967", "1342", "1417", "1428", "1505", "1506", "1551"),
        "URE": ("1468", "916", "1376", "1543"),
        "CREE": ("1469", "917", "1595"),
        "CAAS": ("1470", "1493"),
        "UAT": ("1472", "826"),
        "NA": ("1473", "1367", "1541"),
        "K": ("1474", "1368", "1542"),
        "LDH": ("1475", "770"),
        "HBA1C": ("1482", "1546"),
        "GLOB": ("1451", "792"),
        "UMA": ("1193", "1192"),
    }

    def __init__(self, config: DatabaseConfig, machine_id: str = "AL450"):
        self.config = config
        self.machine_id = machine_id
        self.mapping_cache: Dict[str, MappingRule] = {}
        self.last_cache_update: float = 0.0
        self.cache_ttl: float = 60.0  # 1 minute cache TTL
        self._local_conn = threading.local()
        self._conn_lock = threading.Lock()
        self._all_conns: List[Any] = []
        self._columns_cache: Dict[str, List[str]] = {}
        self._has_proc_updateresults3: Optional[bool] = None
        self._has_lims_mapping: Optional[bool] = None
        self._offline_until: float = 0.0

    @property
    def _conn(self):
        return getattr(self._local_conn, "conn", None)

    @_conn.setter
    def _conn(self, value):
        self._local_conn.conn = value
        if value is not None:
            with self._conn_lock:
                if value not in self._all_conns:
                    self._all_conns.append(value)

    def reconfigure(self, new_config: DatabaseConfig):
        """Reconfigures database parameters and resets connections."""
        self.close()
        self.config = new_config
        self.mapping_cache.clear()
        self.last_cache_update = 0.0
        self._columns_cache.clear()
        self._has_proc_updateresults3 = None
        self._has_lims_mapping = None
        self._offline_until = 0.0

    @staticmethod
    def _is_connection_error(exc: Exception) -> bool:
        err_str = str(exc).lower()
        return any(tok in err_str for tok in (
            "2003", "2006", "2013", "can't connect", "timed out",
            "actively refused", "10060", "10061", "lost connection",
            "no mysql driver", "not installed", "unable to connect",
            "offline backoff", "packet sequence number", "read of closed file",
            "already closed", "nonetype", "1040", "too many connections"
        ))

    def _get_connection(self):
        """
        Creates or returns an active connection with auto-reconnect and offline backoff cooldown.
        """
        now = time.time()
        if now < self._offline_until:
            raise ConnectionError(f"HHIMS DB ({self.config.host}:{self.config.port}) in offline backoff cooldown")

        try:
            if HAVE_PYMYSQL:
                if self._conn is None or not self._conn.open:
                    if not hasattr(self, "_last_conn_log_time") or (now - getattr(self, "_last_conn_log_time", 0) > 60):
                        logger.info(f"Connecting to MySQL/MariaDB ({self.config.host}:{self.config.port}/{self.config.database})...")
                        self._last_conn_log_time = now
                    client_flags = getattr(PYMYSQL_CLIENT, "FOUND_ROWS", 2) if PYMYSQL_CLIENT else 2
                    self._conn = pymysql.connect(
                        host=self.config.host,
                        port=self.config.port,
                        user=self.config.user,
                        password=self.config.password,
                        database=self.config.database,
                        connect_timeout=self.config.connect_timeout,
                        cursorclass=pymysql.cursors.DictCursor,
                        autocommit=True,
                        client_flag=client_flags
                    )
                else:
                    self._conn.ping(reconnect=True)
                self._offline_until = 0.0
                return self._conn
            elif HAVE_MYSQL_CONNECTOR:
                if self._conn is None or not self._conn.is_connected():
                    if not hasattr(self, "_last_conn_log_time") or (now - getattr(self, "_last_conn_log_time", 0) > 60):
                        logger.info(f"Connecting with mysql-connector to ({self.config.host}:{self.config.port}/{self.config.database})...")
                        self._last_conn_log_time = now
                    self._conn = mysql.connector.connect(
                        host=self.config.host,
                        port=self.config.port,
                        user=self.config.user,
                        password=self.config.password,
                        database=self.config.database,
                        connection_timeout=self.config.connect_timeout,
                        autocommit=True
                    )
                else:
                    self._conn.ping(reconnect=True, attempts=3, delay=1)
                self._offline_until = 0.0
                return self._conn
            else:
                raise RuntimeError("No MySQL driver available. Please install 'pymysql' or 'mysql-connector-python'.")
        except Exception as exc:
            if self._is_connection_error(exc):
                self._conn = None
                self._offline_until = time.time() + 10.0
            raise

    def test_connection(self) -> bool:
        """
        Verifies database connectivity (always probes live by clearing offline backoff cooldown).
        """
        self._offline_until = 0.0
        try:
            conn = self._get_connection()
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1 AS test")
                res = cursor.fetchone()
                return bool(res)
        except Exception as e:
            now = time.time()
            if not hasattr(self, "_last_db_err_time") or (now - getattr(self, "_last_db_err_time", 0) > 60):
                logger.error(f"Database connection failed: {e}")
                self._last_db_err_time = now
            return False

    def detailed_diagnostic_test(self, override_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        Runs a comprehensive diagnostic check on HHIMS MariaDB/MySQL connection,
        timing round-trip latency, inspecting server version, and checking table schemas.
        Supports testing custom/overridden credentials directly from UI form without saving first.
        """
        start_time = time.time()
        test_host = override_config.get("host", self.config.host) if override_config else self.config.host
        test_port = int(override_config.get("port", self.config.port)) if override_config else self.config.port
        test_user = override_config.get("user", self.config.user) if override_config else self.config.user
        test_password = override_config.get("password", self.config.password) if (override_config and override_config.get("password") is not None) else self.config.password
        test_database = override_config.get("database", self.config.database) if override_config else self.config.database
        test_timeout = self.config.connect_timeout

        host_info = f"{test_host}:{test_port}/{test_database}"
        test_conn = None
        try:
            if HAVE_PYMYSQL:
                client_flags = getattr(PYMYSQL_CLIENT, "FOUND_ROWS", 2) if PYMYSQL_CLIENT else 2
                test_conn = pymysql.connect(
                    host=test_host,
                    port=test_port,
                    user=test_user,
                    password=test_password,
                    database=test_database,
                    connect_timeout=test_timeout,
                    cursorclass=pymysql.cursors.DictCursor,
                    autocommit=True,
                    client_flag=client_flags
                )
            elif HAVE_MYSQL_CONNECTOR:
                test_conn = mysql.connector.connect(
                    host=test_host,
                    port=test_port,
                    user=test_user,
                    password=test_password,
                    database=test_database,
                    connection_timeout=test_timeout,
                    autocommit=True
                )
            else:
                return {
                    "connected": False,
                    "latency_ms": 0,
                    "db_version": "N/A",
                    "tables_status": {},
                    "host_info": host_info,
                    "error": "No MySQL driver available",
                    "message": "Missing driver: Please install pymysql or mysql-connector-python"
                }

            latency_ms = round((time.time() - start_time) * 1000, 2)
            tables_status = {}
            db_version = "Unknown"

            with test_conn.cursor() as cursor:
                cursor.execute("SELECT VERSION() AS version")
                v_row = cursor.fetchone()
                if v_row:
                    db_version = v_row.get("version") if isinstance(v_row, dict) else v_row[0]

                required_tables = ["lab_order", "lab_order_items", "patient", "lab_tests", "lims_mapping", "lims_analyser", "hims_orders"]
                for tbl in required_tables:
                    try:
                        cursor.execute(f"SHOW TABLES LIKE '{tbl}'")
                        found = cursor.fetchone()
                        tables_status[tbl] = "EXISTS" if found else "MISSING"
                    except Exception:
                        tables_status[tbl] = "ERROR"

            test_conn.close()
            return {
                "connected": True,
                "latency_ms": latency_ms,
                "db_version": str(db_version),
                "tables_status": tables_status,
                "host_info": host_info,
                "message": f"Connected to HHIMS Database successfully in {latency_ms} ms. Server: {db_version}"
            }
        except Exception as e:
            latency_ms = round((time.time() - start_time) * 1000, 2)
            err_str = str(e)
            user_msg = f"Connection failed to {host_info}: {err_str}"
            if "10061" in err_str or "actively refused" in err_str:
                user_msg = f"Connection refused on {test_host}:{test_port}. Please verify the LIS server IP, that MariaDB/MySQL is running, and port {test_port} is open."
            elif "1045" in err_str or "Access denied" in err_str:
                user_msg = f"Access denied for user '{test_user}' on {test_host}. Please check database username and password."
            elif "1049" in err_str or "Unknown database" in err_str:
                user_msg = f"Database '{test_database}' not found on {test_host}:{test_port}."

            return {
                "connected": False,
                "latency_ms": latency_ms,
                "db_version": "N/A",
                "tables_status": {},
                "host_info": host_info,
                "error": err_str,
                "message": user_msg
            }


    def load_mappings(self, force: bool = False) -> Dict[str, MappingRule]:
        """
        Loads mapping rules from `lims_mapping` for this MACHINE_ID where Active = 1.
        On Navy HHIMS where `lims_mapping` is absent or restricted (MySQL 1142/1146),
        caches unavailability quietly and relies on local SQLite Test Mappings.
        """
        if self._has_lims_mapping is False:
            return self.mapping_cache or {}
        now = time.time()
        if not force and self.mapping_cache and (now - self.last_cache_update < self.cache_ttl):
            return self.mapping_cache

        try:
            conn = self._get_connection()
            map_cols = self._get_table_columns("lims_mapping")
            has_order_col = "Order" in map_cols
            order_select = ", m.`Order` AS AllowOrder" if has_order_col else ""

            query = f"""
                SELECT 
                    m.MachineCode,
                    m.LABID, 
                    m.NoDecimals, 
                    m.LinearityRangeLow, 
                    m.LinearityRangeHigh
                    {order_select}
                FROM lims_mapping m
                WHERE m.MACHINE_ID IN (%s, 'AL450', 'AL-450', 'AUTOLYSER450', 'DIALAB450', '2')
                  AND m.Active = 1
            """

            with conn.cursor() as cursor:
                cursor.execute(query, (self.machine_id,))
                rows = cursor.fetchall()

                new_cache = {}
                for r in rows:
                    m_code = str(r["MachineCode"]).strip().upper()
                    allow_order_raw = r.get("AllowOrder") if isinstance(r, dict) else None
                    allow_order = 1 if allow_order_raw is None else int(allow_order_raw)
                    rule = MappingRule(
                        machine_code=m_code,
                        lab_id=str(r["LABID"]).strip(),
                        no_decimals=int(r["NoDecimals"]) if r["NoDecimals"] is not None else 2,
                        linearity_low=float(r["LinearityRangeLow"]) if r["LinearityRangeLow"] is not None else None,
                        linearity_high=float(r["LinearityRangeHigh"]) if r["LinearityRangeHigh"] is not None else None,
                        machine_id=self.machine_id,
                        active=1,
                        allow_order=allow_order
                    )
                    new_cache[m_code] = rule

                self._has_lims_mapping = True
                self.mapping_cache = new_cache
                self.last_cache_update = now
                logger.info(f"Loaded {len(new_cache)} active test mappings for MACHINE_ID='{self.machine_id}'.")
                return self.mapping_cache

        except Exception as e:
            err_lower = str(e).lower()
            if "1142" in err_lower or "command denied" in err_lower or "1146" in err_lower or "doesn't exist" in err_lower:
                if self._has_lims_mapping is not False:
                    logger.info("Navy HHIMS does not expose MySQL table 'lims_mapping'; using local SQLite Test Mappings.")
                self._has_lims_mapping = False
                return self.mapping_cache or {}
            logger.error(f"Failed to load active test mappings from database: {e}")
            if self.mapping_cache:
                return self.mapping_cache
            return {}

    def get_mapping(self, machine_code: str) -> Optional[MappingRule]:
        """
        Retrieves active mapping rule for a specific MachineCode.
        """
        clean_code = machine_code.strip().upper()
        cache = self.load_mappings()
        return cache.get(clean_code)

    def _build_reverse_mapping_details(self, orderable_only: bool = True, allow_mysql: bool = True) -> Tuple[Dict[str, str], Set[str]]:
        """
        Builds a reverse lookup mapping from HHIMS LABID -> Dialab Autolyser 450 MachineCode,
        plus the set of LABIDs explicitly marked non-orderable (Order=0, e.g. calculated tests).
        Always prefers alphabetic Autolyser 450 test mnemonics (e.g. 'GLU', 'CREE') over numeric LABIDs.
        """
        reverse_map: Dict[str, str] = {}
        non_orderable_lids: Set[str] = set()

        def _prefer_mnemonic(existing: Optional[str], candidate: str, lab_id: str) -> str:
            cand = candidate.strip().upper()
            if not existing:
                return cand
            cand_is_alpha = any(c.isalpha() for c in cand) and cand != lab_id.upper()
            exist_is_alpha = any(c.isalpha() for c in existing) and existing != lab_id.upper()
            if cand_is_alpha and not exist_is_alpha:
                return cand
            return existing

        # 1. Local SQLite mappings (bridge_local.db) - highest priority for hospital custom overrides
        try:
            from data_store import LocalDataStore
            local_rows = LocalDataStore().get_mappings()
            for m in local_rows:
                if m.get("active", 1) == 0:
                    continue
                lid = str(m.get("lab_id") or "").strip()
                mcode = str(m.get("machine_code") or "").strip().upper()
                allow_order = int(m.get("allow_order", 1)) if m.get("allow_order") is not None else 1
                if lid and allow_order == 0:
                    non_orderable_lids.add(lid)
                    if orderable_only:
                        continue
                if lid and mcode:
                    reverse_map[lid] = _prefer_mnemonic(reverse_map.get(lid), mcode, lid)
        except Exception as le:
            logger.debug(f"Could not load local mappings for reverse lookup: {le}")

        # 2. MySQL lims_mapping (if available)
        if allow_mysql:
            try:
                mysql_maps = self.load_mappings()
                for mcode, rule in mysql_maps.items():
                    lid = str(rule.lab_id or "").strip()
                    allow_order = getattr(rule, "allow_order", 1)
                    if lid and allow_order == 0:
                        non_orderable_lids.add(lid)
                        if orderable_only:
                            continue
                    if lid and mcode:
                        reverse_map[lid] = _prefer_mnemonic(reverse_map.get(lid), mcode, lid)
            except Exception:
                pass

        # Remove from non_orderable if an orderable alias exists for the same LABID
        non_orderable_lids -= set(reverse_map.keys())
        # Propagate all Navy clinic/panel alternate LABIDs to their canonical MachineCode
        for mcode, alt_lids in self.ALTERNATE_LABIDS.items():
            if mcode in ("80", "1452"):
                continue
            target_code = mcode
            if mcode == "GLU":
                target_code = reverse_map.get("1452") or reverse_map.get("80") or "GLU"
            if mcode in non_orderable_lids or mcode in ("LDLC", "TCR", "GLOB", "INDB", "EGFR", "CCAL"):
                for alt_lid in alt_lids:
                    if alt_lid not in reverse_map:
                        non_orderable_lids.add(alt_lid)
                continue
            if target_code in reverse_map.values() or target_code == "GLU":
                for alt_lid in alt_lids:
                    if alt_lid not in reverse_map:
                        reverse_map[alt_lid] = target_code
        return reverse_map, non_orderable_lids

    def _build_reverse_mapping(self, orderable_only: bool = True) -> Dict[str, str]:
        """Backwards-compatible reverse lookup wrapper returning LABID -> MachineCode."""
        reverse_map, _ = self._build_reverse_mapping_details(orderable_only=orderable_only)
        return reverse_map

    def _resolve_order_and_patient(self, cursor, order_id: str) -> Dict[str, Any]:
        """
        Resolves lab_order metadata (Active, Status, Priority, PID/HIN) and patient demographics
        supporting both the real HHIMS schema (PID -> Full_Name_Registered + Personal_Used_Name,
        DateOfBirth, Gender, HIN) and simplified schema.sql (HIN -> FirstName + LastName).
        """
        meta: Dict[str, Any] = {
            "found": False,
            "active": 1,
            "status": "",
            "priority": "R",
            "hin": "",
            "patient_name": "",
            "patient_dob": "",
            "patient_sex": "U",
            "specimen_type": "SERUM"
        }
        try:
            cursor.execute("SELECT * FROM lab_order WHERE LAB_ORDER_ID = %s LIMIT 1", (order_id,))
            row_o = cursor.fetchone()
            if isinstance(row_o, dict):
                meta["found"] = True
                active_val = row_o.get("Active") if "Active" in row_o else row_o.get("active", 1)
                meta["active"] = 1 if active_val is None else int(active_val)
                meta["status"] = str(row_o.get("Status") or row_o.get("status") or "").strip()
                prio_raw = str(row_o.get("Priority") or row_o.get("priority") or "").strip().upper()
                meta["priority"] = "S" if prio_raw in ("S", "STAT", "URGENT", "U") else "R"

                pid = row_o.get("PID") if row_o.get("PID") is not None else row_o.get("pid")
                hin = str(row_o.get("HIN") or row_o.get("hin") or "").strip()
                p_name = str(row_o.get("PatientName") or row_o.get("patient_name") or "").strip()

                row_p = None
                if pid is not None and str(pid).strip() != "":
                    try:
                        cursor.execute("SELECT * FROM patient WHERE PID = %s LIMIT 1", (pid,))
                        row_p = cursor.fetchone()
                    except Exception:
                        row_p = None

                if not row_p and hin:
                    try:
                        cursor.execute("SELECT * FROM patient WHERE HIN = %s LIMIT 1", (hin,))
                        row_p = cursor.fetchone()
                    except Exception:
                        row_p = None

                if isinstance(row_p, dict):
                    if not hin:
                        hin = str(row_p.get("HIN") or row_p.get("hin") or "").strip()
                    if not p_name:
                        reg_name = str(row_p.get("Full_Name_Registered") or "").strip()
                        used_name = str(row_p.get("Personal_Used_Name") or "").strip()
                        if reg_name or used_name:
                            p_name = f"{reg_name} {used_name}".strip()
                        else:
                            fn = str(row_p.get("FirstName") or row_p.get("first_name") or "").strip()
                            ln = str(row_p.get("LastName") or row_p.get("last_name") or "").strip()
                            full_n = str(row_p.get("Name") or row_p.get("FullName") or "").strip()
                            p_name = f"{fn} {ln}".strip() or full_n

                    dob_val = row_p.get("DateOfBirth") or row_p.get("DOB") or row_p.get("dob") or ""
                    meta["patient_dob"] = str(dob_val).strip() if dob_val else ""

                    sex_raw = str(row_p.get("Gender") or row_p.get("Sex") or row_p.get("gender") or "").strip().upper()
                    if sex_raw in ("M", "MALE"):
                        meta["patient_sex"] = "M"
                    elif sex_raw in ("F", "FEMALE"):
                        meta["patient_sex"] = "F"
                    else:
                        meta["patient_sex"] = "U"

                meta["hin"] = hin
                meta["patient_name"] = p_name
        except Exception as e:
            logger.debug(f"Could not resolve lab_order/patient info for '{order_id}': {e}")

        # Navy HHIMS fallback: Lab_order_view provides Name, DOB, Gender, PHN, Lab_order_id, LABID
        if not meta["patient_name"] or not meta["hin"]:
            for view_name in ("lab_intergration`.`Lab_order_view", "Lab_order_view", "lab_order_view"):
                try:
                    cursor.execute(f"SELECT * FROM `{view_name}` WHERE LAB_ORDER_ID = %s LIMIT 1", (order_id,))
                    row_v = cursor.fetchone()
                    if isinstance(row_v, dict):
                        meta["found"] = True
                        if not meta["hin"]:
                            meta["hin"] = str(row_v.get("PHN") or row_v.get("phn") or row_v.get("HIN") or row_v.get("hin") or "").strip()
                        if not meta["patient_name"]:
                            meta["patient_name"] = str(row_v.get("Name") or row_v.get("name") or row_v.get("PatientName") or row_v.get("Full_Name_Registered") or "").strip()
                        if not meta["patient_dob"]:
                            dob_v = row_v.get("DOB") or row_v.get("dob") or row_v.get("DateOfBirth") or ""
                            meta["patient_dob"] = str(dob_v).strip() if dob_v else ""
                        if meta["patient_sex"] == "U":
                            sex_v = str(row_v.get("Gender") or row_v.get("gender") or row_v.get("Sex") or "").strip().upper()
                            if sex_v in ("M", "MALE", "1"):
                                meta["patient_sex"] = "M"
                            elif sex_v in ("F", "FEMALE", "2"):
                                meta["patient_sex"] = "F"
                        break
                except Exception as ve:
                    logger.debug(f"Navy {view_name} patient lookup skipped for '{order_id}': {ve}")
        return meta

    def _resolve_patient_info(self, cursor, order_id: str) -> Tuple[str, str]:
        """Safely looks up patient HIN and name for an order ID."""
        meta = self._resolve_order_and_patient(cursor, order_id)
        return meta.get("hin", ""), meta.get("patient_name", "")

    def _find_order_ids_by_internal_lab_no(self, cursor, barcode: str) -> Tuple[List[str], Optional[Dict[str, Any]]]:
        """
        Looks up active, non-cancelled lab_order rows by daily InternalLabNo (e.g. 'D43', 'D108').
        Groups by the most recent order's date and PID so multiple ordered panels for today's
        tube are combined without mixing older days' reused numbers.
        """
        clean_bc = str(barcode or "").strip()
        if not clean_bc:
            return [], None

        try:
            cursor.execute("SELECT * FROM lab_order WHERE InternalLabNo = %s", (clean_bc,))
            rows = cursor.fetchall()
        except Exception as e:
            logger.debug(f"InternalLabNo query skipped on lab_order for '{clean_bc}': {e}")
            return [], None

        if not rows:
            return [], None

        valid_rows: List[Dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            active_val = r.get("Active") if "Active" in r else r.get("active", 1)
            if active_val == 0:
                continue
            o_status = str(r.get("Status") or r.get("status") or "").strip().lower()
            if o_status in ("cancelled", "canceled", "rejected"):
                continue
            valid_rows.append(r)

        if not valid_rows:
            return [], None

        def _sort_key(row: Dict[str, Any]) -> Tuple[str, int]:
            dt_val = (
                row.get("ReceivedDate")
                or row.get("OrderDate")
                or row.get("Lab_Order_Open_time")
                or row.get("Created_At")
                or ""
            )
            dt_str = str(dt_val).strip()
            try:
                oid_int = int(row.get("LAB_ORDER_ID") or 0)
            except Exception:
                oid_int = 0
            return (dt_str, oid_int)

        valid_rows.sort(key=_sort_key, reverse=True)
        newest = valid_rows[0]
        newest_dt = _sort_key(newest)[0][:10]
        newest_pid = newest.get("PID") if newest.get("PID") is not None else newest.get("pid")

        matched_ids: List[str] = []
        for r in valid_rows:
            r_dt = _sort_key(r)[0][:10]
            r_pid = r.get("PID") if r.get("PID") is not None else r.get("pid")
            if newest_dt and r_dt and r_dt != newest_dt:
                continue
            if newest_pid is not None and r_pid is not None and str(r_pid) != str(newest_pid):
                continue
            oid_str = str(r.get("LAB_ORDER_ID") or "").strip()
            if oid_str and oid_str not in matched_ids:
                matched_ids.append(oid_str)

        return matched_ids, newest

    def query_order_worklist(
        self,
        lab_order_id: str,
        exclude_completed: bool = False,
        use_local_fallback: bool = True
    ) -> Optional[Dict[str, Any]]:
        """
        Bidirectional Worklist Host Query:
        Retrieves doctor-ordered tests for a given specimen ID (LAB_ORDER_ID) from HHIMS.
        Uses HHIMS `lab_order` + `lab_order_items` + `patient` (via PID/HIN) + `hims_orders`
        and the combined MySQL + SQLite reverse mapping (`LABID -> Dialab Autolyser 450 MachineCode`, respecting Order=1).
        Falls back to local SQLite `local_worklist_orders` when HHIMS is unreachable or unpopulated.
        """
        clean_order_id = str(lab_order_id or "").strip()
        if not clean_order_id:
            return None

        candidate_ids = [clean_order_id]
        stripped_zeros = clean_order_id.lstrip("0")
        if stripped_zeros and stripped_zeros != clean_order_id:
            candidate_ids.append(stripped_zeros)

        test_codes: List[str] = []
        lab_ids: List[str] = []
        unmapped_lab_ids: List[str] = []
        hin = ""
        p_name = ""
        p_dob = ""
        p_sex = "U"
        priority = "R"
        specimen_type = "SERUM"
        matched_order_id = clean_order_id

        try:
            conn = self._get_connection()
            reverse_map, non_orderable_lids = self._build_reverse_mapping_details(orderable_only=True, allow_mysql=True)
            with conn.cursor() as cursor:
                for cand_id in candidate_ids:
                    order_meta = self._resolve_order_and_patient(cursor, cand_id)
                    if order_meta.get("found"):
                        if order_meta.get("active", 1) == 0:
                            logger.info(f"Bidirectional Host Query: Order '{cand_id}' is inactive (Active=0); skipping.")
                            continue
                        o_status = (order_meta.get("status") or "").strip().lower()
                        if o_status in ("cancelled", "canceled", "rejected"):
                            logger.info(f"Bidirectional Host Query: Order '{cand_id}' status is '{o_status}'; skipping.")
                            continue
                        hin = order_meta.get("hin", "")
                        p_name = order_meta.get("patient_name", "")
                        p_dob = order_meta.get("patient_dob", "")
                        p_sex = order_meta.get("patient_sex", "U")
                        priority = order_meta.get("priority", "R")
                        specimen_type = order_meta.get("specimen_type", "SERUM")

                    # 1. Direct query on lab_order_items (works even when lims_mapping doesn't exist in MySQL)
                    try:
                        cursor.execute("SELECT * FROM lab_order_items WHERE LAB_ORDER_ID = %s", (cand_id,))
                        item_rows = cursor.fetchall()
                        if item_rows:
                            matched_order_id = cand_id
                            for r in item_rows:
                                if isinstance(r, dict):
                                    if r.get("Active") == 0 or r.get("active") == 0:
                                        continue
                                    item_status = str(r.get("Status") or r.get("status") or "").strip().lower()
                                    if item_status in ("cancelled", "canceled", "rejected"):
                                        continue
                                    if exclude_completed and item_status in ("updated", "available", "completed"):
                                        continue
                                    lid = str(r.get("LABID") or r.get("labid") or r.get("TestCode") or r.get("testcode") or "").strip()
                                    direct_mcode = str(r.get("MachineCode") or r.get("machine_code") or "").strip().upper()
                                else:
                                    lid = str(r[2] if len(r) > 2 else "").strip()
                                    direct_mcode = ""

                                if lid and lid not in lab_ids:
                                    lab_ids.append(lid)

                                mcode = direct_mcode or reverse_map.get(lid, "")
                                # Skip calculated/non-orderable tests explicitly marked Order=0
                                if not mcode and lid in non_orderable_lids:
                                    continue
                                # Fallback: if LABID itself looks like an Autolyser 450 mnemonic (letters)
                                if not mcode and lid and any(ch.isalpha() for ch in lid):
                                    mcode = lid.upper()

                                if mcode:
                                    if mcode not in test_codes:
                                        test_codes.append(mcode)
                                elif lid and lid not in unmapped_lab_ids:
                                    unmapped_lab_ids.append(lid)

                            if test_codes or unmapped_lab_ids:
                                if not order_meta.get("found"):
                                    order_meta = self._resolve_order_and_patient(cursor, matched_order_id)
                                    hin = hin or order_meta.get("hin", "")
                                    p_name = p_name or order_meta.get("patient_name", "")
                                    p_dob = p_dob or order_meta.get("patient_dob", "")
                                    p_sex = order_meta.get("patient_sex", p_sex)
                                    priority = order_meta.get("priority", priority)

                                if test_codes:
                                    logger.info(
                                        f"Bidirectional Host Query for '{clean_order_id}': Found {len(test_codes)} tests in lab_order_items "
                                        f"(LABIDs={lab_ids}) -> Autolyser 450 Codes={test_codes}"
                                    )
                                if unmapped_lab_ids:
                                    logger.warning(
                                        f"Bidirectional Host Query for '{clean_order_id}': Unmapped HHIMS LABIDs={unmapped_lab_ids} "
                                        f"(Add mappings in Test Mappings to auto-tick these tests)."
                                    )
                                return {
                                    "sample_id": clean_order_id,
                                    "hin": hin,
                                    "patient_name": p_name,
                                    "patient_dob": p_dob,
                                    "patient_sex": p_sex,
                                    "priority": priority,
                                    "specimen_type": specimen_type,
                                    "test_codes": test_codes,
                                    "lab_ids": lab_ids,
                                    "unmapped_lab_ids": unmapped_lab_ids,
                                    "source": "HHIMS"
                                }
                    except Exception as qe1:
                        logger.debug(f"Direct lab_order_items query note for '{cand_id}': {qe1}")

                    # 2. Secondary fallback: joined query with MySQL lims_mapping (skipped on Navy HHIMS when absent/denied)
                    if self._has_lims_mapping is not False:
                        try:
                            map_cols = self._get_table_columns("lims_mapping")
                            order_clause = "AND (m.`Order` = 1 OR m.`Order` IS NULL)" if "Order" in map_cols else ""
                            query_items = f"""
                                SELECT i.LAB_ORDER_ID, m.MachineCode, i.LABID, i.Status
                                FROM lab_order_items i
                                JOIN lims_mapping m ON i.LABID = m.LABID
                                WHERE i.LAB_ORDER_ID = %s 
                                  AND m.MACHINE_ID IN (%s, 'AL450', 'AL-450', 'AUTOLYSER450', 'DIALAB450', '2')
                                  AND m.Active = 1
                                  AND (i.Active = 1 OR i.Active IS NULL)
                                  {order_clause}
                            """
                            cursor.execute(query_items, (cand_id, self.machine_id))
                            rows = cursor.fetchall()
                            if rows:
                                matched_order_id = cand_id
                                for r in rows:
                                    item_status = str(r.get("Status") if isinstance(r, dict) else "").strip().lower()
                                    if item_status in ("cancelled", "canceled", "rejected"):
                                        continue
                                    if exclude_completed and item_status in ("updated", "available", "completed"):
                                        continue
                                    code = str(r["MachineCode"] if isinstance(r, dict) else r[1]).strip().upper()
                                    lid = str(r["LABID"] if isinstance(r, dict) else r[2]).strip()
                                    if code and code not in test_codes:
                                        test_codes.append(code)
                                    if lid and lid not in lab_ids:
                                        lab_ids.append(lid)
                                if test_codes:
                                    if not order_meta.get("found"):
                                        order_meta = self._resolve_order_and_patient(cursor, matched_order_id)
                                        hin = hin or order_meta.get("hin", "")
                                        p_name = p_name or order_meta.get("patient_name", "")
                                        p_dob = p_dob or order_meta.get("patient_dob", "")
                                        p_sex = order_meta.get("patient_sex", p_sex)
                                        priority = order_meta.get("priority", priority)
                                    logger.info(f"Bidirectional Host Query (lims_mapping) for '{clean_order_id}': Found {len(test_codes)} tests: {test_codes}")
                                    return {
                                        "sample_id": clean_order_id,
                                        "hin": hin,
                                        "patient_name": p_name,
                                        "patient_dob": p_dob,
                                        "patient_sex": p_sex,
                                        "priority": priority,
                                        "specimen_type": specimen_type,
                                        "test_codes": test_codes,
                                        "lab_ids": lab_ids,
                                        "unmapped_lab_ids": [],
                                        "source": "HHIMS"
                                    }
                        except Exception as qe2:
                            if "1142" in str(qe2).lower() or "1146" in str(qe2).lower():
                                self._has_lims_mapping = False
                            logger.debug(f"Joined lims_mapping query skipped for '{cand_id}': {qe2}")

                    # 2b. InternalLabNo lookup (daily lab tube IDs like 'D43', 'D108', 'E00')
                    try:
                        iln_order_ids, _ = self._find_order_ids_by_internal_lab_no(cursor, cand_id)
                        if iln_order_ids:
                            placeholders = ", ".join(["%s"] * len(iln_order_ids))
                            cursor.execute(
                                f"SELECT * FROM lab_order_items WHERE LAB_ORDER_ID IN ({placeholders})",
                                tuple(iln_order_ids)
                            )
                            iln_items = cursor.fetchall()
                            for r in iln_items:
                                if isinstance(r, dict):
                                    if r.get("Active") == 0 or r.get("active") == 0:
                                        continue
                                    item_status = str(r.get("Status") or r.get("status") or "").strip().lower()
                                    if item_status in ("cancelled", "canceled", "rejected"):
                                        continue
                                    if exclude_completed and item_status in ("updated", "available", "completed"):
                                        continue
                                    lid = str(r.get("LABID") or r.get("labid") or r.get("TestCode") or r.get("testcode") or "").strip()
                                    direct_mcode = str(r.get("MachineCode") or r.get("machine_code") or "").strip().upper()
                                else:
                                    lid = str(r[2] if len(r) > 2 else "").strip()
                                    direct_mcode = ""

                                if lid and lid not in lab_ids:
                                    lab_ids.append(lid)

                                mcode = direct_mcode or reverse_map.get(lid, "")
                                if not mcode and lid in non_orderable_lids:
                                    continue
                                if not mcode and lid and any(ch.isalpha() for ch in lid):
                                    mcode = lid.upper()

                                if mcode:
                                    if mcode not in test_codes:
                                        test_codes.append(mcode)
                                elif lid and lid not in unmapped_lab_ids:
                                    unmapped_lab_ids.append(lid)

                            if test_codes or unmapped_lab_ids:
                                order_meta = self._resolve_order_and_patient(cursor, iln_order_ids[0])
                                hin = order_meta.get("hin", "")
                                p_name = order_meta.get("patient_name", "")
                                p_dob = order_meta.get("patient_dob", "")
                                p_sex = order_meta.get("patient_sex", "U")
                                priority = order_meta.get("priority", "R")
                                specimen_type = order_meta.get("specimen_type", "SERUM")

                                if test_codes:
                                    logger.info(
                                        f"Bidirectional Host Query (InternalLabNo) for '{clean_order_id}': "
                                        f"Orders={iln_order_ids}, LABIDs={lab_ids} -> Autolyser 450 Codes={test_codes}"
                                    )
                                if unmapped_lab_ids:
                                    logger.warning(
                                        f"Bidirectional Host Query (InternalLabNo) for '{clean_order_id}': "
                                        f"Unmapped HHIMS LABIDs={unmapped_lab_ids}"
                                    )
                                return {
                                    "sample_id": clean_order_id,
                                    "matched_order_ids": iln_order_ids,
                                    "hin": hin,
                                    "patient_name": p_name,
                                    "patient_dob": p_dob,
                                    "patient_sex": p_sex,
                                    "priority": priority,
                                    "specimen_type": specimen_type,
                                    "test_codes": test_codes,
                                    "lab_ids": lab_ids,
                                    "unmapped_lab_ids": unmapped_lab_ids,
                                    "source": "HHIMS (InternalLabNo)"
                                }
                    except Exception as qe_iln:
                        logger.debug(f"InternalLabNo worklist lookup skipped for '{cand_id}': {qe_iln}")

                    # 3. Tertiary fallback: vw_lis_order view
                    for col_name in ("LAB_ORDER_ID", "InternalLabNo", "orderid", "SampleID"):
                        try:
                            cursor.execute(f"SELECT * FROM vw_lis_order WHERE `{col_name}` = %s", (cand_id,))
                            v_rows = cursor.fetchall()
                            if v_rows:
                                for vr in v_rows:
                                    if isinstance(vr, dict):
                                        if not hin and (vr.get("HIN") or vr.get("hin")):
                                            hin = str(vr.get("HIN") or vr.get("hin")).strip()
                                        if not p_name and (vr.get("PatientName") or vr.get("patient_name")):
                                            p_name = str(vr.get("PatientName") or vr.get("patient_name")).strip()
                                        lid = str(vr.get("LABID") or vr.get("labid") or vr.get("testcode") or "").strip()
                                        direct_mcode = str(vr.get("MachineCode") or "").strip().upper()
                                    else:
                                        lid = ""
                                        direct_mcode = ""
                                    if lid:
                                        if lid not in lab_ids:
                                            lab_ids.append(lid)
                                        if lid in non_orderable_lids and not direct_mcode:
                                            continue
                                        mcode = direct_mcode or reverse_map.get(lid, "")
                                        if mcode:
                                            if mcode not in test_codes:
                                                test_codes.append(mcode)
                                        elif lid not in unmapped_lab_ids:
                                            unmapped_lab_ids.append(lid)
                                if test_codes or unmapped_lab_ids:
                                    logger.info(f"Bidirectional Host Query (via vw_lis_order.{col_name}) for '{clean_order_id}': Found {len(test_codes)} tests: {test_codes}")
                                    return {
                                        "sample_id": clean_order_id,
                                        "hin": hin,
                                        "patient_name": p_name,
                                        "patient_dob": p_dob,
                                        "patient_sex": p_sex,
                                        "priority": priority,
                                        "specimen_type": specimen_type,
                                        "test_codes": test_codes,
                                        "lab_ids": lab_ids,
                                        "unmapped_lab_ids": unmapped_lab_ids,
                                        "source": "HHIMS"
                                    }
                        except Exception:
                            pass

                    # 4. Quaternary fallback: Navy Hospital hims_orders table/view
                    try:
                        cursor.execute("SELECT * FROM hims_orders WHERE barcodeid = %s", (cand_id,))
                        h_rows = cursor.fetchall()
                        if h_rows:
                            for hr in h_rows:
                                if not isinstance(hr, dict):
                                    continue
                                if not hin:
                                    hin = str(hr.get("PHN") or hr.get("phn") or hr.get("PID") or hr.get("pid") or hr.get("HIN") or "").strip()
                                if not p_name:
                                    p_name = str(hr.get("Name") or hr.get("PatientName") or hr.get("Full_Name_Registered") or "").strip()
                                if p_sex == "U":
                                    sex_raw = str(hr.get("Gender") or hr.get("Sex") or "").strip().upper()
                                    if sex_raw in ("M", "MALE"):
                                        p_sex = "M"
                                    elif sex_raw in ("F", "FEMALE"):
                                        p_sex = "F"
                                if not p_dob:
                                    p_dob = str(hr.get("DOB") or hr.get("DateOfBirth") or "").strip()
                                lid = str(
                                    hr.get("HIMSTestId")
                                    or hr.get("TestId")
                                    or hr.get("LABID")
                                    or hr.get("TestParameterID")
                                    or hr.get("LAB_TEST_ID")
                                    or ""
                                ).strip()
                                direct_mcode = str(hr.get("MachineCode") or "").strip().upper()
                                if lid:
                                    if lid not in lab_ids:
                                        lab_ids.append(lid)
                                    if lid in non_orderable_lids and not direct_mcode:
                                        continue
                                    mcode = direct_mcode or reverse_map.get(lid, "")
                                    if not mcode and any(ch.isalpha() for ch in lid):
                                        mcode = lid.upper()
                                    if mcode:
                                        if mcode not in test_codes:
                                            test_codes.append(mcode)
                                    elif lid not in unmapped_lab_ids:
                                        unmapped_lab_ids.append(lid)
                            if test_codes or unmapped_lab_ids:
                                logger.info(
                                    f"Bidirectional Host Query (via hims_orders) for '{clean_order_id}': "
                                    f"Found {len(test_codes)} tests -> {test_codes}"
                                )
                                return {
                                    "sample_id": clean_order_id,
                                    "hin": hin,
                                    "patient_name": p_name,
                                    "patient_dob": p_dob,
                                    "patient_sex": p_sex,
                                    "priority": priority,
                                    "specimen_type": specimen_type,
                                    "test_codes": test_codes,
                                    "lab_ids": lab_ids,
                                    "unmapped_lab_ids": unmapped_lab_ids,
                                    "source": "HHIMS (hims_orders)"
                                }
                    except Exception as qe4:
                        logger.debug(f"Navy hims_orders fallback skipped for '{cand_id}': {qe4}")

                logger.info(f"Bidirectional Host Query: No pending tests found in HHIMS for Order ID '{clean_order_id}'.")
        except Exception as e:
            logger.warning(f"Error querying HHIMS worklist for '{clean_order_id}': {e}")

        if use_local_fallback:
            try:
                from data_store import LocalDataStore
                local_order = LocalDataStore().get_local_worklist_order(clean_order_id)
                if local_order:
                    logger.info(
                        f"Bidirectional Host Query for '{clean_order_id}': Matched LOCAL_FALLBACK order "
                        f"with {len(local_order.get('test_codes', []))} tests -> {local_order.get('test_codes')}"
                    )
                    return local_order
            except Exception as lfe:
                logger.debug(f"Local fallback worklist lookup error: {lfe}")

        return None

    def update_hhims_result(
        self,
        lab_order_id: str,
        lab_id: str,
        processed_value: str,
        machine_flag: str,
        raw_value: str = "",
        machine_code: str = "",
        unit: str = "",
        ranges: str = ""
    ) -> bool:
        """
        Pushes a processed biochemistry result into Navy HHIMS MySQL/MariaDB:
        1. Appends the pipe-delimited audit record to proc.txt.
        2. Attempts stored procedure `proc_updateresults3` if present (cached absent on MySQL 1305).
        3. Executes direct `UPDATE lab_order_items` + `lab_order` (primary path on Navy HHIMS).
        """
        order_id_param = str(lab_order_id or "").strip()[:11]
        machine_id_param = str(self.machine_id or "AL450").strip()[:10]
        test_code_param = str(lab_id or machine_code or "").strip()[:15]
        result_param = str(processed_value or "").strip()[:1000]
        unit_param = str(unit or "").strip()[:10]
        ranges_param = str(ranges or "").strip()[:50]
        flag_param = str(machine_flag or "").strip()[:5]

        # 1. Append audit record to proc.txt
        try:
            log_line = f"{order_id_param}|{machine_id_param}|{test_code_param}|{result_param}|{unit_param}{ranges_param}|{flag_param}\n"
            with open("proc.txt", "a", encoding="utf-8") as pf:
                pf.write(log_line)
        except Exception as fe:
            logger.debug(f"Could not append to proc.txt: {fe}")

        # 2. Execute stored procedure proc_updateresults3 (skipped once known absent on Navy HHIMS)
        proc_success = False
        if self._has_proc_updateresults3 is not False:
            try:
                conn = self._get_connection()
                with conn.cursor() as cursor:
                    try:
                        cursor.execute(
                            "CALL proc_updateresults3(%s, %s, %s, %s, %s, %s, %s)",
                            (order_id_param, machine_id_param, test_code_param, result_param, unit_param, ranges_param, flag_param)
                        )
                        logger.info(
                            f"SUCCESS [proc_updateresults3 7-param]: (orderid='{order_id_param}', "
                            f"machineid='{machine_id_param}', testcode='{test_code_param}', result='{result_param}', "
                            f"unit='{unit_param}', ranges='{ranges_param}', flag='{flag_param}')"
                        )
                        self._has_proc_updateresults3 = True
                        proc_success = True
                    except Exception as e7:
                        if self._is_connection_error(e7):
                            raise
                        err_str = str(e7).lower()
                        if "1305" in err_str or "does not exist" in err_str:
                            self._has_proc_updateresults3 = False
                            logger.info("Stored procedure proc_updateresults3 not present on Navy HHIMS; using direct UPDATE lab_order_items.")
                        elif "incorrect number of arguments" in err_str or "1318" in err_str:
                            cursor.execute(
                                "CALL proc_updateresults3(%s, %s, %s, %s, %s, %s)",
                                (order_id_param, machine_id_param, test_code_param, result_param, unit_param, flag_param)
                            )
                            logger.info(
                                f"SUCCESS [proc_updateresults3 6-param]: (orderid='{order_id_param}', "
                                f"machineid='{machine_id_param}', testcode='{test_code_param}', result='{result_param}', "
                                f"unit='{unit_param}', flag='{flag_param}')"
                            )
                            self._has_proc_updateresults3 = True
                            proc_success = True
                        else:
                            logger.warning(f"proc_updateresults3 call failed: {e7}")

                    # If machine_code differs from test_code_param, also call with machine_code in case procedure expects MachineCode
                    if self._has_proc_updateresults3 is not False and machine_code and machine_code.strip() != test_code_param:
                        try:
                            cursor.execute(
                                "CALL proc_updateresults3(%s, %s, %s, %s, %s, %s, %s)",
                                (order_id_param, machine_id_param, machine_code.strip()[:15], result_param, unit_param, ranges_param, flag_param)
                            )
                            proc_success = True
                        except Exception as emc:
                            if self._is_connection_error(emc):
                                raise
                            if "1305" in str(emc).lower() or "does not exist" in str(emc).lower():
                                self._has_proc_updateresults3 = False
            except Exception as e:
                if self._is_connection_error(e):
                    logger.warning(f"HHIMS database unreachable during push for Order='{lab_order_id}', Code='{test_code_param}': {e}")
                    return False
                logger.warning(f"Stored procedure execution error: {e}")

        # 3. Primary commit verification: if stored procedure succeeded, HHIMS was updated!
        if proc_success:
            logger.info(f"SUCCESS [proc_updateresults3]: HHIMS updated for Order='{lab_order_id}', Code='{test_code_param}', Result='{result_param}'")
            return True

        # Direct table update (primary path on Navy HHIMS when proc_updateresults3 is absent)
        return self._fallback_direct_table_update(
            lab_order_id, lab_id, processed_value, raw_value, machine_flag, machine_code, unit, ranges
        )

    def _get_table_columns(self, table_name: str) -> List[str]:
        """Retrieves and caches column names for a database table."""
        if table_name in self._columns_cache and self._columns_cache[table_name]:
            return self._columns_cache[table_name]
        try:
            conn = self._get_connection()
            with conn.cursor() as cursor:
                cursor.execute(f"DESCRIBE `{table_name}`")
                rows = cursor.fetchall()
                cols = [r["Field"] if isinstance(r, dict) else r[0] for r in rows]
                self._columns_cache[table_name] = cols
                return cols
        except Exception as e:
            logger.debug(f"Could not describe table {table_name}: {e}")
            return []

    def _fallback_direct_table_update(
        self,
        lab_order_id: str,
        lab_id: str,
        processed_value: str,
        raw_value: str,
        machine_flag: str,
        machine_code: str,
        unit: str = "",
        ranges: str = ""
    ) -> bool:
        """
        Direct table update fallback for Navy & IDH HHIMS tables (`lab_order` and `lab_order_items`).
        Supports both lowercase (`testvalue`, `testunit`, `Ref_range`) and PascalCase column names.
        """
        local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        target_code = str(lab_id or machine_code).strip()

        try:
            conn = self._get_connection()
            with conn.cursor() as cursor:
                # 1. Update lab_order header
                try:
                    cursor.execute(
                        """
                        UPDATE lab_order 
                        SET Status = 'Updated', MACHINE_ID = %s, MachineResultTime = %s 
                        WHERE LAB_ORDER_ID = %s
                        """,
                        (self.machine_id, local_now, lab_order_id)
                    )
                except Exception as ue:
                    logger.debug(f"Direct update of lab_order failed: {ue}")

                # 2. Update lab_order_items (case-insensitive schema discovery)
                item_cols = self._get_table_columns("lab_order_items")
                col_map = {str(c).lower(): str(c) for c in item_cols}

                test_val_col = col_map.get("testvalue", "TestValue")
                status_col = col_map.get("status", "Status")
                last_update_col = col_map.get("lastupdate", "LastUpDate")
                flag_col = col_map.get("machineflag", "MachineFlag")
                has_raw_value = "rawvalue" in col_map
                test_unit_col = col_map.get("testunit")
                machine_unit_col = col_map.get("machineunit")
                machine_ref_col = col_map.get("machinerefrange")
                ref_range_col = col_map.get("ref_range")
                result_date_col = col_map.get("resultdate")
                status_val = "Available" if ref_range_col else "Updated"

                set_clauses = [f"`{test_val_col}` = %s", f"`{status_col}` = %s"]
                params: List[Any] = [processed_value, status_val]
                if not col_map or "lastupdate" in col_map:
                    set_clauses.append(f"`{last_update_col}` = %s")
                    params.append(local_now)
                if result_date_col:
                    set_clauses.append(f"`{result_date_col}` = %s")
                    params.append(local_now)
                if not col_map or "machineflag" in col_map:
                    set_clauses.append(f"`{flag_col}` = %s")
                    params.append(machine_flag)
                if has_raw_value:
                    set_clauses.append(f"`{col_map['rawvalue']}` = %s")
                    params.append(raw_value)
                if test_unit_col and unit:
                    set_clauses.append(f"`{test_unit_col}` = %s")
                    params.append(unit)
                if machine_unit_col and unit:
                    set_clauses.append(f"`{machine_unit_col}` = %s")
                    params.append(unit)
                if machine_ref_col and ranges:
                    set_clauses.append(f"`{machine_ref_col}` = %s")
                    params.append(ranges)
                if ref_range_col and ranges:
                    set_clauses.append(f"`{ref_range_col}` = %s")
                    params.append(ranges)

                base_set_params = list(params)
                update_sql = f"UPDATE lab_order_items SET {', '.join(set_clauses)} WHERE LAB_ORDER_ID = %s AND LABID = %s"

                candidate_lab_ids: List[str] = []
                for cid in (
                    [target_code]
                    + list(self.ALTERNATE_LABIDS.get(str(machine_code or "").strip().upper(), ()))
                    + list(self.ALTERNATE_LABIDS.get(target_code, ()))
                ):
                    if cid and cid not in candidate_lab_ids:
                        candidate_lab_ids.append(cid)

                for cid in candidate_lab_ids:
                    cursor.execute(update_sql, tuple(base_set_params + [lab_order_id, cid]))
                    if cursor.rowcount > 0:
                        logger.info(
                            f"SUCCESS [Direct UPDATE]: Updated lab_order_items for Order='{lab_order_id}', "
                            f"LABID='{cid}', Value='{processed_value}', Status='{status_val}'"
                        )
                        return True

                    # Check if item exists in HHIMS (e.g., if values were already unchanged)
                    cursor.execute(
                        "SELECT 1 FROM lab_order_items WHERE LAB_ORDER_ID = %s AND LABID = %s LIMIT 1",
                        (lab_order_id, cid)
                    )
                    if cursor.fetchone():
                        logger.info(f"SUCCESS [Direct UPDATE]: Record verified in lab_order_items for Order='{lab_order_id}', LABID='{cid}'")
                        return True

                # Try resolving InternalLabNo -> LAB_ORDER_ID(s) for non-numeric daily lab numbers (e.g. 'D43')
                iln_ids, _ = self._find_order_ids_by_internal_lab_no(cursor, lab_order_id)
                if iln_ids:
                    placeholders = ", ".join(["%s"] * len(iln_ids))
                    iln_sql = update_sql.replace(
                        " WHERE LAB_ORDER_ID = %s AND LABID = %s",
                        f" WHERE LAB_ORDER_ID IN ({placeholders}) AND LABID = %s"
                    )
                    for cid in candidate_lab_ids:
                        iln_params = base_set_params + iln_ids + [cid]
                        cursor.execute(iln_sql, tuple(iln_params))
                        if cursor.rowcount > 0:
                            try:
                                cursor.execute(
                                    f"UPDATE lab_order SET Status = %s, MACHINE_ID = %s, MachineResultTime = %s WHERE LAB_ORDER_ID IN ({placeholders})",
                                    tuple([status_val, self.machine_id, local_now] + iln_ids)
                                )
                            except Exception:
                                pass
                            logger.info(f"SUCCESS [InternalLabNo UPDATE]: Updated lab_order_items for InternalLabNo='{lab_order_id}' (Orders={iln_ids}), LABID='{cid}', Value='{processed_value}'")
                            return True

                # Try resolving barcodeid -> LAB_ORDER_ID via Navy hims_orders
                try:
                    cursor.execute("SELECT LAB_ORDER_ID FROM hims_orders WHERE barcodeid = %s LIMIT 1", (lab_order_id,))
                    ho_row = cursor.fetchone()
                    mapped_oid = str(ho_row.get("LAB_ORDER_ID") if isinstance(ho_row, dict) else (ho_row[0] if ho_row else "")).strip()
                    if mapped_oid and mapped_oid != lab_order_id:
                        for cid in candidate_lab_ids:
                            cursor.execute(update_sql, tuple(base_set_params + [mapped_oid, cid]))
                            if cursor.rowcount > 0:
                                logger.info(
                                    f"SUCCESS [hims_orders UPDATE]: Updated lab_order_items for Barcode='{lab_order_id}' "
                                    f"(LAB_ORDER_ID='{mapped_oid}'), LABID='{cid}', Value='{processed_value}'"
                                )
                                return True
                except Exception as hoe:
                    logger.debug(f"Navy hims_orders LAB_ORDER_ID resolution skipped for '{lab_order_id}': {hoe}")

                # If item did not pre-exist in HHIMS, attempt insert only if permissions permit
                insert_cols = ["LAB_ORDER_ID", "LABID", test_val_col, status_col]
                insert_vals: List[Any] = [lab_order_id, target_code, processed_value, status_val]
                if not col_map or "lastupdate" in col_map:
                    insert_cols.append(last_update_col)
                    insert_vals.append(local_now)
                if not col_map or "machineflag" in col_map:
                    insert_cols.append(flag_col)
                    insert_vals.append(machine_flag)
                if not col_map or "active" in col_map:
                    insert_cols.append(col_map.get("active", "Active"))
                    insert_vals.append(1)

                if has_raw_value:
                    insert_cols.append(col_map["rawvalue"])
                    insert_vals.append(raw_value)
                if test_unit_col and unit:
                    insert_cols.append(test_unit_col)
                    insert_vals.append(unit)
                if machine_unit_col and unit:
                    insert_cols.append(machine_unit_col)
                    insert_vals.append(unit)
                if machine_ref_col and ranges:
                    insert_cols.append(machine_ref_col)
                    insert_vals.append(ranges)
                if ref_range_col and ranges:
                    insert_cols.append(ref_range_col)
                    insert_vals.append(ranges)

                cols_clause = ", ".join(f"`{c}`" for c in insert_cols)
                placeholders = ", ".join(["%s"] * len(insert_vals))
                update_assignments = ", ".join(
                    f"`{c}` = VALUES(`{c}`)" for c in insert_cols if c not in ("LAB_ORDER_ID", "LABID")
                )

                insert_sql = f"""
                    INSERT INTO lab_order_items ({cols_clause})
                    VALUES ({placeholders})
                    ON DUPLICATE KEY UPDATE {update_assignments}
                """
                try:
                    cursor.execute(insert_sql, tuple(insert_vals))
                    logger.info(f"SUCCESS [Direct INSERT/UPSERT]: Recorded lab_order_items for Order='{lab_order_id}', LABID='{target_code}', Value='{processed_value}'")
                    return True
                except Exception as ie:
                    err_txt = str(ie).lower()
                    if "1142" in err_txt or "denied" in err_txt:
                        logger.warning(
                            f"HHIMS User '{self.config.user}' has no INSERT permission on lab_order_items. "
                            f"Order '{lab_order_id}' with LABID '{target_code}' must be ordered in HHIMS before results can be attached."
                        )
                    else:
                        logger.error(f"Failed to insert lab_order_items: {ie}")
                    return False

        except Exception as fallback_err:
            err_txt = str(fallback_err).lower()
            if "1142" in err_txt or "denied" in err_txt:
                logger.warning(f"Database user has restricted permissions ({fallback_err})")
            else:
                logger.error(f"DATABASE ERROR updating HHIMS via direct table fallback for Order='{lab_order_id}', Code='{target_code}': {fallback_err}", exc_info=True)
            return False

    def log_unmapped_error(
        self,
        lab_order_id: str,
        machine_code: str,
        raw_value: str = "",
        machine_flag: str = "",
        error_message: str = "",
        raw_frame: str = ""
    ):
        """
        Inserts an unmapped test error record into lims_error_log.
        """
        query = """
            INSERT INTO lims_error_log 
            (LAB_ORDER_ID, MachineCode, MACHINE_ID, RawValue, MachineFlag, ErrorType, ErrorMessage, RawFrame, CreatedAt)
            VALUES (%s, %s, %s, %s, %s, 'UNMAPPED_TEST', %s, %s, NOW())
        """
        try:
            conn = self._get_connection()
            with conn.cursor() as cursor:
                cursor.execute(
                    query,
                    (lab_order_id, machine_code, self.machine_id, raw_value, machine_flag, error_message, raw_frame[:500])
                )
                logger.info(f"Logged unmapped error to lims_error_log for Code='{machine_code}', Order='{lab_order_id}'.")
        except Exception as e:
            logger.error(f"Failed to insert into lims_error_log: {e}")

    def discover_hhims_lab_tests(self, limit: int = 250) -> Dict[str, Any]:
        """
        Read-only helper to inspect real Navy HHIMS LABIDs and Test Names directly from hhims_navy_new
        (supports lab_tests, lab_test, Lab_order_view, and recent lab_order_items).
        """
        result: Dict[str, Any] = {
            "connected": False,
            "source_table": "",
            "accessible_tables": [],
            "tests": [],
            "message": "",
        }
        try:
            conn = self._get_connection()
            result["connected"] = True
            with conn.cursor() as cursor:
                try:
                    cursor.execute("SHOW TABLES")
                    trows = cursor.fetchall()
                    result["accessible_tables"] = [
                        str(list(r.values())[0] if isinstance(r, dict) else r[0]) for r in trows
                    ]
                except Exception:
                    pass

                # 1. Try catalog tables first (lab_tests / lab_test / lab_test_department)
                for tbl in ("lab_tests", "lab_test", "Lab_tests", "lab_test_parameters"):
                    try:
                        cursor.execute(f"SELECT * FROM `{tbl}` LIMIT %s", (int(limit),))
                        rows = cursor.fetchall()
                        if rows:
                            parsed = []
                            for r in rows:
                                if not isinstance(r, dict):
                                    continue
                                lid = str(
                                    r.get("LABID") or r.get("labid") or r.get("LabID")
                                    or r.get("id") or r.get("ID") or r.get("TestID") or ""
                                ).strip()
                                name = str(
                                    r.get("Name") or r.get("TestName") or r.get("test_name")
                                    or r.get("Test_Name") or r.get("LAB_TEST_NAME")
                                    or r.get("Description") or r.get("ShortName") or ""
                                ).strip()
                                unit = str(r.get("Unit") or r.get("unit") or r.get("testunit") or "").strip()
                                ref = str(r.get("Ref_range") or r.get("RefRange") or r.get("NormalRange") or "").strip()
                                if lid:
                                    parsed.append({
                                        "lab_id": lid,
                                        "test_name": name or f"HHIMS Test {lid}",
                                        "unit": unit,
                                        "ref_range": ref,
                                        "sample_order": "",
                                    })
                            if parsed:
                                result["source_table"] = tbl
                                result["tests"] = parsed
                                result["message"] = f"Loaded {len(parsed)} real HHIMS tests from `{tbl}`."
                                return result
                    except Exception:
                        continue

                # 2. Fallback: distinct LABIDs from Lab_order_view or recent lab_order_items
                for view_tbl in ("lab_intergration`.`Lab_order_view", "Lab_order_view", "lab_order_view", "lab_order_items"):
                    try:
                        cursor.execute(f"SELECT * FROM `{view_tbl}` ORDER BY 1 DESC LIMIT 500")
                        rows = cursor.fetchall()
                        if rows:
                            seen: Dict[str, Dict[str, Any]] = {}
                            for r in rows:
                                if not isinstance(r, dict):
                                    continue
                                lid = str(r.get("LABID") or r.get("labid") or r.get("HIMSTestID") or "").strip()
                                if not lid or lid in seen:
                                    continue
                                name = str(
                                    r.get("TestName") or r.get("test_name") or r.get("Test_Name")
                                    or r.get("LAB_TEST_NAME") or r.get("testname") or ""
                                ).strip()
                                unit = str(r.get("testunit") or r.get("Unit") or "").strip()
                                ref = str(r.get("Ref_range") or r.get("RefRange") or "").strip()
                                sample_oid = str(
                                    r.get("Lab_order_id") or r.get("LAB_ORDER_ID") or r.get("lab_order_id") or ""
                                ).strip()
                                seen[lid] = {
                                    "lab_id": lid,
                                    "test_name": name or f"Recent HHIMS LABID {lid}",
                                    "unit": unit,
                                    "ref_range": ref,
                                    "sample_order": sample_oid,
                                }
                            if seen:
                                result["source_table"] = view_tbl
                                result["tests"] = sorted(
                                    seen.values(),
                                    key=lambda x: (int(x["lab_id"]) if x["lab_id"].isdigit() else 999999, x["lab_id"])
                                )
                                result["message"] = f"Discovered {len(seen)} active HHIMS LABIDs from recent `{view_tbl}` orders."
                                return result
                    except Exception:
                        continue

                result["message"] = "Connected to HHIMS, but no readable test catalog rows were found."
        except Exception as e:
            result["message"] = f"HHIMS unavailable: {e}"
        return result

    def lookup_patient_demographics(self, lab_order_id: str) -> Dict[str, Any]:
        """Safely looks up patient demographics (PHN/HIN, Name, DOB, Sex) via lab_order/patient/Lab_order_view."""
        clean_id = str(lab_order_id or "").strip()
        if not clean_id:
            return {}
        try:
            conn = self._get_connection()
            with conn.cursor() as cursor:
                return self._resolve_order_and_patient(cursor, clean_id)
        except Exception:
            return {}

    def finalize_navy_hhims_order(
        self,
        lab_order_id: str,
        mlt_comment: str = "",
        status: str = "Available",
    ) -> bool:
        """
        Finalizes an MLT-validated order in Navy HHIMS 3.5 (`lab_order` table),
        stamping resultvalidatedTime = NOW(), MLT_Comment, and status = 'Available'
        matching Navy HHIMS 3.5 workflow.
        """
        clean_id = str(lab_order_id or "").strip()
        if not clean_id:
            return False
        local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            conn = self._get_connection()
            order_cols = self._get_table_columns("lab_order")
            col_map = {str(c).lower(): str(c) for c in order_cols}
            status_col = col_map.get("status", "status")
            val_time_col = col_map.get("resultvalidatedtime")
            comment_col = col_map.get("mlt_comment")
            machine_col = col_map.get("machine_id")
            res_time_col = col_map.get("machineresulttime")

            set_parts = [f"`{status_col}` = %s"]
            params: List[Any] = [status]
            if val_time_col:
                set_parts.append(f"`{val_time_col}` = %s")
                params.append(local_now)
            if comment_col and mlt_comment is not None:
                set_parts.append(f"`{comment_col}` = %s")
                params.append(str(mlt_comment)[:500])
            if machine_col:
                set_parts.append(f"`{machine_col}` = %s")
                params.append(self.machine_id)
            if res_time_col:
                set_parts.append(f"`{res_time_col}` = %s")
                params.append(local_now)

            params.append(clean_id)
            sql = f"UPDATE lab_order SET {', '.join(set_parts)} WHERE LAB_ORDER_ID = %s"
            with conn.cursor() as cursor:
                cursor.execute(sql, tuple(params))
                logger.info(f"SUCCESS [MLT VALIDATE]: Finalized Navy HHIMS lab_order '{clean_id}' -> status='{status}'")
                return True
        except Exception as e:
            logger.warning(f"Could not finalize lab_order header for '{clean_id}': {e}")
            return False

    def close(self):
        with self._conn_lock:
            conns = list(self._all_conns)
            self._all_conns.clear()
        for c in conns:
            try:
                c.close()
            except Exception:
                pass
        self._conn = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
