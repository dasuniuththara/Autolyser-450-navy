"""
Data Store Layer with SQLite Local Buffer and Store-and-Forward Mirror
Navy Hospital HHIMS Middleware Integration Specification
"""

import os
import sqlite3
import logging
from datetime import datetime
from typing import List, Dict, Optional, Any
from contextlib import contextmanager

logger = logging.getLogger("selectra_bridge.data_store")

import sys
if getattr(sys, "frozen", False):
    DB_DIR = os.path.dirname(sys.executable)
else:
    DB_DIR = os.path.dirname(os.path.abspath(__file__))

SQLITE_DB_PATH = os.path.join(DB_DIR, "bridge_local.db")

# Official Navy General Hospital (hhims_navy_new) Dialab Autolyser 450 Biochemistry mappings
# Verified from complete Navy HHIMS 3.5 `lab_tests` CSV export (Biochemistry, Sugar, ISE, HbA1c, Corrected Calcium)
# Format: (machine_id, machine_code, lab_id, test_name, no_decimals, linearity_low, linearity_high, unit, active, allow_order)
NAVY_AUTOLYSER450_MAPPINGS = [
    ("AL450", "ALB",   "1450", "Albumin",                              1, 0.5,  8.0,    "g/dl",    1, 1),
    ("AL450", "ALPI",  "1444", "ALP - Alkaline Phosphatase",           0, 5.0,  1500.0, "U/L",     1, 1),
    ("AL450", "AMYI",  "1479", "Serum Amylase",                        1, 5.0,  2000.0, "U/L",     1, 1),
    ("AL450", "BIDD",  "1446", "Direct Bilirubin",                     1, 0.05, 20.0,   "mg/dl",   1, 1),
    ("AL450", "BILT",  "1445", "Total Bilirubin",                      1, 0.05, 30.0,   "mg/dl",   1, 1),
    ("AL450", "CAAS",  "1470", "Serum Calcium",                        2, 2.0,  20.0,   "mg/dl",   1, 1),
    ("AL450", "CHO",   "1457", "Total Cholesterol",                    0, 10.0, 800.0,  "mg/dl",   1, 1),
    ("AL450", "CK",    "1476", "CK - CPK",                             1, 5.0,  2000.0, "IU/L",    1, 1),
    ("AL450", "CL",    "1597", "Chloride (ISE)",                       1, 60.0, 150.0,  "mmol/l",  1, 1),
    ("AL450", "CREE",  "1469", "Serum Creatinine",                     2, 0.10, 25.0,   "mg/dl",   1, 1),
    ("AL450", "CRP",   "1477", "CRP (Alias)",                          1, 0.2,  300.0,  "mg/l",    1, 0),
    ("AL450", "CRPN",  "1477", "CRP",                                  1, 0.2,  300.0,  "mg/l",    1, 1),
    ("AL450", "GGT",   "1448", "GGT - Gamma Glutamyl Transpeptidase",  0, 2.0,  1200.0, "IU/L",    1, 1),
    ("AL450", "GLU",   "1452", "Blood Glucose (FBS/RBS/PPBS/OGTT)",    0, 10.0, 600.0,  "mg/dl",   1, 1),
    ("AL450", "GOT",   "1442", "AST - SGOT",                           0, 2.0,  600.0,  "U/L",     1, 1),
    ("AL450", "GPT",   "1443", "ALT - SGPT",                           0, 2.0,  600.0,  "U/L",     1, 1),
    ("AL450", "HBA1C", "1482", "HbA1c",                                1, 3.0,  18.0,   "%",       1, 1),
    ("AL450", "HDL",   "1458", "HDL Cholesterol",                      0, 3.0,  180.0,  "mg/dl",   1, 1),
    ("AL450", "ICAL",  "1487", "Ionized Calcium",                      2, 0.5,  3.0,    "mmol/L",  1, 1),
    ("AL450", "K",     "1474", "Potassium (ISE)",                      2, 1.5,  10.0,   "mmol/l",  1, 1),
    ("AL450", "LDH",   "1475", "LDH - Lactate Dehydrogenase",          0, 10.0, 3000.0, "U/L",     1, 1),
    ("AL450", "MG",    "1478", "Serum Magnesium",                      2, 0.2,  10.0,   "mg/dl",   1, 1),
    ("AL450", "NA",    "1473", "Sodium (ISE)",                         1, 80.0, 200.0,  "mmol/l",  1, 1),
    ("AL450", "PHO",   "1471", "Serum Phosphorus",                     2, 0.5,  20.0,   "mg/dl",   1, 1),
    ("AL450", "PT",    "1449", "Total Protein",                        1, 1.0,  15.0,   "g/dl",    1, 1),
    ("AL450", "TRI",   "1460", "Triglyceride",                         0, 10.0, 1000.0, "mg/dl",   1, 1),
    ("AL450", "UAT",   "1472", "Serum Uric Acid",                      1, 0.5,  25.0,   "mg/dl",   1, 1),
    ("AL450", "UMA",   "1193", "Urine Microalbumin",                   1, 2.0,  400.0,  "mg/l",    1, 1),
    ("AL450", "URE",   "1468", "Blood Urea",                           1, 2.0,  300.0,  "mg/dl",   1, 1),
    ("AL450", "CCAL",  "1495", "Corrected Calcium (Calculated)",       2, 2.0,  20.0,   "mg/dL",   1, 0),
    ("AL450", "EGFR",  "764",  "eGFR (Calculated)",                    0, 5.0,  200.0,  "mL/min",  1, 0),
    ("AL450", "GLOB",  "1451", "Globulin (Calculated)",                1, 0.5,  10.0,   "g/dl",    1, 0),
    ("AL450", "INDB",  "1447", "Indirect Bilirubin (Calculated)",      1, 0.05, 25.0,   "mg/dl",   1, 0),
    ("AL450", "LDLC",  "1459", "LDL Cholesterol (Calculated)",         1, 5.0,  500.0,  "mg/dl",   1, 0),
    ("AL450", "TCR",   "1461", "CHO-HDL Ratio (Calculated)",           2, 0.5,  20.0,   "ratio",   1, 0),
]
NAVY_AUTOLYSER250_MAPPINGS = NAVY_AUTOLYSER450_MAPPINGS

# Legacy (eHealthcare guardianlab) LABIDs shipped in earlier builds -> auto-migrated on startup
LEGACY_NAVY_LABIDS = {
    "ALB": "33", "ALPI": "36", "AMYI": "42", "BIDD": "77", "BILT": "137", "CAAS": "138",
    "CHO": "139", "CK": "66", "CREE": "71", "CRP": "68", "CRPN": "68", "GGT": "86",
    "GLU": "80", "GOT": "49", "GPT": "39", "HDL": "90", "PHO": "121", "PT": "1081",
    "TRI": "144", "UAT": "149", "URE": "1080", "LDLC": "141", "TCR": "142",
}


class LocalDataStore:
    """
    Maintains a high-performance local SQLite database for UI queries,
    zero-data-loss Store-and-Forward caching, ASTM frame audits, and offline recovery.
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or SQLITE_DB_PATH
        self._init_db()

    @contextmanager
    def _get_conn(self):
        conn = sqlite3.connect(self.db_path, timeout=20.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            
            # Local Mappings Cache
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS local_mappings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    machine_id TEXT NOT NULL DEFAULT 'AL450',
                    machine_code TEXT NOT NULL UNIQUE,
                    lab_id TEXT NOT NULL,
                    test_name TEXT,
                    no_decimals INTEGER NOT NULL DEFAULT 2,
                    linearity_low REAL,
                    linearity_high REAL,
                    unit TEXT,
                    active INTEGER NOT NULL DEFAULT 1,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Store-and-Forward Processed Results
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS local_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lab_order_id TEXT NOT NULL,
                    hin TEXT,
                    patient_name TEXT,
                    machine_code TEXT NOT NULL,
                    lab_id TEXT,
                    test_name TEXT,
                    raw_value TEXT,
                    test_value TEXT,
                    numeric_value REAL,
                    no_decimals INTEGER,
                    unit TEXT,
                    machine_flag TEXT DEFAULT 'NORMAL',
                    status TEXT DEFAULT 'PENDING',
                    hhims_synced INTEGER DEFAULT 0,
                    error_message TEXT,
                    raw_astm_frame TEXT,
                    received_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    synced_at DATETIME
                )
            """)

            # ASTM Transmission Packet Log
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS astm_traffic_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    direction TEXT NOT NULL, -- 'IN' or 'OUT'
                    event_type TEXT NOT NULL, -- 'ENQ', 'ACK', 'FRAME', 'EOT', 'NAK'
                    frame_number INTEGER,
                    raw_hex TEXT,
                    raw_content TEXT,
                    checksum_status TEXT,
                    client_ip TEXT,
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Connectivity & Connection Lifecycle Event Log
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS connectivity_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel TEXT NOT NULL,      -- 'SERIAL', 'TCP', 'DATABASE', 'SYNC_WORKER', 'SYSTEM'
                    event_type TEXT NOT NULL,   -- 'CONNECTED', 'DISCONNECTED', 'LISTENING', 'ONLINE', 'OFFLINE', 'ERROR', 'RECONNECTING', 'HANDSHAKE'
                    status TEXT NOT NULL,       -- 'SUCCESS', 'WARNING', 'ERROR', 'INFO'
                    message TEXT NOT NULL,
                    details TEXT,
                    client_info TEXT,           -- e.g. 'COM1', '192.168.1.50:5000', '127.0.0.1:3306'
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Ensure reference_range & MLT validation columns exist in local_results
            try:
                cursor.execute("PRAGMA table_info(local_results)")
                existing_cols = [row[1] for row in cursor.fetchall()]
                for col_name, col_def in (
                    ("reference_range", "TEXT DEFAULT ''"),
                    ("validated_by", "TEXT DEFAULT ''"),
                    ("validated_at", "TEXT DEFAULT ''"),
                    ("mlt_comment", "TEXT DEFAULT ''"),
                    ("patient_dob", "TEXT DEFAULT ''"),
                    ("patient_sex", "TEXT DEFAULT ''"),
                ):
                    if col_name not in existing_cols:
                        cursor.execute(f"ALTER TABLE local_results ADD COLUMN {col_name} {col_def}")
            except Exception:
                pass

            # Ensure allow_order column exists in local_mappings
            try:
                cursor.execute("PRAGMA table_info(local_mappings)")
                map_cols = [row[1] for row in cursor.fetchall()]
                if "allow_order" not in map_cols:
                    cursor.execute("ALTER TABLE local_mappings ADD COLUMN allow_order INTEGER NOT NULL DEFAULT 1")
            except Exception:
                pass

            # Structured Bidirectional Host Query Audit Log
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS worklist_query_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sample_id TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'TCP',
                    client_info TEXT DEFAULT '',
                    hin TEXT DEFAULT '',
                    patient_name TEXT DEFAULT '',
                    lab_ids TEXT DEFAULT '',
                    test_codes TEXT DEFAULT '',
                    unmapped_lab_ids TEXT DEFAULT '',
                    source TEXT DEFAULT 'HHIMS',
                    status TEXT NOT NULL DEFAULT 'NO_ORDER',
                    frames_sent INTEGER DEFAULT 0,
                    ack_status TEXT DEFAULT '',
                    response_ms REAL DEFAULT 0,
                    raw_query TEXT DEFAULT '',
                    raw_response TEXT DEFAULT '',
                    timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Local Bench-Test / Offline Fallback Worklist Orders
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS local_worklist_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sample_id TEXT NOT NULL UNIQUE,
                    hin TEXT DEFAULT '',
                    patient_name TEXT DEFAULT '',
                    patient_dob TEXT DEFAULT '',
                    patient_sex TEXT DEFAULT 'U',
                    priority TEXT DEFAULT 'R',
                    specimen_type TEXT DEFAULT 'SERUM',
                    test_codes TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Seed default Navy Hospital Dialab Autolyser 450 mappings if table empty
            cursor.execute("SELECT COUNT(*) FROM local_mappings")
            if cursor.fetchone()[0] == 0:
                cursor.executemany("""
                    INSERT INTO local_mappings
                    (machine_id, machine_code, lab_id, test_name, no_decimals, linearity_low, linearity_high, unit, active, allow_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, NAVY_AUTOLYSER450_MAPPINGS)
            else:
                self._migrate_legacy_navy_labids(cursor, NAVY_AUTOLYSER450_MAPPINGS)
            conn.commit()

    @staticmethod
    def _migrate_legacy_navy_labids(cursor, official_rows):
        """
        Upgrades installations seeded with legacy eHealthcare/guardianlab LABIDs (33, 36, 49, 71, 80, 1080...)
        to the real Navy HHIMS 3.5 `lab_tests` LABIDs (1442-1479). Only rows still holding the
        exact legacy ID are changed, so hospital custom edits are preserved.
        """
        try:
            for row in official_rows:
                m_code, new_lid, t_name, unit = row[1], row[2], row[3], row[7]
                legacy_lid = LEGACY_NAVY_LABIDS.get(m_code)
                if legacy_lid:
                    cursor.execute(
                        "UPDATE local_mappings SET lab_id = ?, test_name = ?, unit = ?, updated_at = CURRENT_TIMESTAMP "
                        "WHERE machine_code = ? AND lab_id = ?",
                        (new_lid, t_name, unit, m_code, legacy_lid),
                    )
                cursor.execute(
                    """
                    INSERT OR IGNORE INTO local_mappings
                    (machine_id, machine_code, lab_id, test_name, no_decimals, linearity_low, linearity_high, unit, active, allow_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    row,
                )
        except Exception as e:
            logger.warning(f"Legacy Navy LABID migration skipped: {e}")

    def log_astm_event(
        self,
        direction: str,
        event_type: str,
        raw_content: str,
        frame_number: Optional[int] = None,
        checksum_status: str = "OK",
        client_ip: str = "127.0.0.1",
        raw_hex: Optional[str] = None,
        **kwargs
    ):
        try:
            with self._get_conn() as conn:
                if not raw_hex:
                    raw_hex = raw_content.encode("latin1", errors="ignore").hex()
                local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute("""
                    INSERT INTO astm_traffic_log 
                    (direction, event_type, frame_number, raw_hex, raw_content, checksum_status, client_ip, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (direction, event_type, frame_number, raw_hex, raw_content, checksum_status, client_ip, local_now))
        except Exception as e:
            logger.error(f"Failed to log ASTM traffic: {e}")

    def save_result(self, result_dict: Dict[str, Any]) -> int:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            order_id = result_dict.get("lab_order_id") or result_dict.get("barcode") or ""
            local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cursor.execute("""
                INSERT INTO local_results 
                (lab_order_id, hin, patient_name, machine_code, lab_id, test_name,
                 raw_value, test_value, numeric_value, no_decimals, unit, reference_range, machine_flag,
                 status, hhims_synced, error_message, raw_astm_frame, synced_at, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                order_id,
                result_dict.get("hin") or result_dict.get("patient_hin") or "",
                result_dict.get("patient_name", ""),
                result_dict.get("machine_code", ""),
                result_dict.get("lab_id", ""),
                result_dict.get("test_name", ""),
                result_dict.get("raw_value", ""),
                result_dict.get("test_value") or result_dict.get("processed_value") or "",
                result_dict.get("numeric_value"),
                result_dict.get("no_decimals", 2),
                result_dict.get("unit", ""),
                result_dict.get("reference_range", ""),
                result_dict.get("machine_flag", "NORMAL"),
                result_dict.get("status", "Updated"),
                1 if result_dict.get("hhims_synced") else 0,
                result_dict.get("error_message", ""),
                result_dict.get("raw_astm_frame", ""),
                result_dict.get("synced_at"),
                result_dict.get("received_at") or local_now
            ))
            conn.commit()
            return cursor.lastrowid

    def get_unsynced_results(self, limit: int = 50) -> List[Dict[str, Any]]:
        """
        Retrieves pending results that need to be synchronized to HHIMS.
        """
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM local_results 
                WHERE hhims_synced = 0 AND status = 'PENDING'
                ORDER BY id ASC LIMIT ?
            """, (limit,))
            return [dict(row) for row in cursor.fetchall()]

    def mark_result_synced(self, result_id: int, status: str = "Updated"):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cursor.execute("""
                UPDATE local_results 
                SET hhims_synced = 1, status = ?, synced_at = ?, error_message = NULL
                WHERE id = ?
            """, (status, local_now, result_id))
            conn.commit()

    def mark_result_refused(self, result_id: int, reason: str = "Refused by HHIMS"):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE local_results 
                SET status = 'REFUSED', error_message = ?
                WHERE id = ?
            """, (reason, result_id))
            conn.commit()

    def mark_result_pending_error(self, result_id: int, reason: str = "Queued for auto-push to Navy HHIMS"):
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE local_results
                SET status = 'PENDING', hhims_synced = 0, error_message = ?
                WHERE id = ?
            """, (reason, result_id))
            conn.commit()

    def get_result_by_id(self, result_id: int) -> Optional[Dict[str, Any]]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM local_results WHERE id = ?", (result_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_validation_orders(self, search: str = "", status_filter: str = "ALL", limit: int = 100) -> List[Dict[str, Any]]:
        """
        Groups analyzer results by LAB_ORDER_ID (Barcode) for the Biochemistry
        Preview & MLT Validation worklist (Navy HHIMS 3.5 workflow).
        """
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM local_results ORDER BY id DESC LIMIT 1000")
            rows = [dict(r) for r in cursor.fetchall()]

        grouped: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            oid = str(r.get("lab_order_id") or "").strip() or "UNKNOWN"
            g = grouped.get(oid)
            if not g:
                g = {
                    "lab_order_id": oid,
                    "hin": str(r.get("hin") or "").strip(),
                    "patient_name": str(r.get("patient_name") or "").strip(),
                    "patient_dob": str(r.get("patient_dob") or "").strip(),
                    "patient_sex": str(r.get("patient_sex") or "").strip(),
                    "order_date": str(r.get("received_at") or ""),
                    "total_tests": 0,
                    "interfaced_count": 0,
                    "validated_count": 0,
                    "pending_push_count": 0,
                    "alert_count": 0,
                    "validated_by": str(r.get("validated_by") or "").strip(),
                    "validated_at": str(r.get("validated_at") or "").strip(),
                    "mlt_comment": str(r.get("mlt_comment") or "").strip(),
                    "test_codes": [],
                    "items": [],
                }
                grouped[oid] = g

            if not g["hin"] and r.get("hin"):
                g["hin"] = str(r["hin"]).strip()
            if not g["patient_name"] and r.get("patient_name"):
                g["patient_name"] = str(r["patient_name"]).strip()
            if not g["patient_dob"] and r.get("patient_dob"):
                g["patient_dob"] = str(r["patient_dob"]).strip()
            if not g["patient_sex"] and r.get("patient_sex"):
                g["patient_sex"] = str(r["patient_sex"]).strip()
            if not g["validated_by"] and r.get("validated_by"):
                g["validated_by"] = str(r["validated_by"]).strip()
            if not g["validated_at"] and r.get("validated_at"):
                g["validated_at"] = str(r["validated_at"]).strip()
            if not g["mlt_comment"] and r.get("mlt_comment"):
                g["mlt_comment"] = str(r["mlt_comment"]).strip()

            g["total_tests"] += 1
            st = str(r.get("status") or "").upper()
            flag = str(r.get("machine_flag") or "").upper()
            if st in ("VALIDATED", "UPDATED") and int(r.get("hhims_synced") or 0) == 1:
                g["validated_count"] += 1
            elif st == "INTERFACED":
                g["interfaced_count"] += 1
            elif st == "PENDING":
                g["pending_push_count"] += 1
            if st in ("REFUSED", "QUARANTINED", "UNMAPPED") or "LINEARITY" in flag or flag in ("H", "L", "HIGH", "LOW"):
                g["alert_count"] += 1

            mc = str(r.get("machine_code") or "").strip()
            if mc and mc not in g["test_codes"]:
                g["test_codes"].append(mc)
            g["items"].append(r)

        orders = []
        s_term = (search or "").strip().lower()
        sf = (status_filter or "ALL").strip().upper()
        for g in grouped.values():
            if g["interfaced_count"] > 0:
                g["order_status"] = "INTERFACED"
            elif g["pending_push_count"] > 0:
                g["order_status"] = "PENDING"
            elif g["validated_count"] > 0 and g["validated_count"] == g["total_tests"]:
                g["order_status"] = "DONE"
            elif g["validated_count"] > 0:
                g["order_status"] = "VALIDATED"
            elif g["alert_count"] > 0:
                g["order_status"] = "ALERT"
            else:
                g["order_status"] = "PENDING"

            if s_term:
                hay = f"{g['lab_order_id']} {g['hin']} {g['patient_name']} {' '.join(g['test_codes'])}".lower()
                if s_term not in hay:
                    continue
            if sf and sf != "ALL":
                if sf == "INTERFACED" and g["interfaced_count"] == 0:
                    continue
                elif sf in ("VALIDATED", "DONE", "REPORTED") and g["order_status"] not in ("DONE", "VALIDATED"):
                    continue
                elif sf == "PENDING" and g["order_status"] not in ("PENDING", "INTERFACED"):
                    continue
                elif sf == "ALERT" and g["alert_count"] == 0:
                    continue

            # Keep items ordered chronologically inside order preview
            g["items"] = list(reversed(g["items"]))
            orders.append(g)

        return orders[:limit]

    def get_order_items_for_validation(self, lab_order_id: str) -> List[Dict[str, Any]]:
        clean_id = str(lab_order_id or "").strip()
        if not clean_id:
            return []
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM local_results WHERE lab_order_id = ? ORDER BY id ASC",
                (clean_id,)
            )
            return [dict(row) for row in cursor.fetchall()]

    def update_result_for_validation(
        self,
        result_id: int,
        test_value: Optional[str] = None,
        unit: Optional[str] = None,
        reference_range: Optional[str] = None,
        lab_id: Optional[str] = None,
    ) -> bool:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            sets = []
            vals: List[Any] = []
            if test_value is not None:
                sets.append("test_value = ?")
                vals.append(str(test_value).strip())
            if unit is not None:
                sets.append("unit = ?")
                vals.append(str(unit).strip())
            if reference_range is not None:
                sets.append("reference_range = ?")
                vals.append(str(reference_range).strip())
            if lab_id is not None and str(lab_id).strip() != "":
                sets.append("lab_id = ?")
                vals.append(str(lab_id).strip())
            if not sets:
                return False
            vals.append(int(result_id))
            cursor.execute(f"UPDATE local_results SET {', '.join(sets)} WHERE id = ?", tuple(vals))
            conn.commit()
            return cursor.rowcount > 0

    def enrich_order_patient_info(
        self,
        lab_order_id: str,
        hin: str = "",
        patient_name: str = "",
        patient_dob: str = "",
        patient_sex: str = "",
    ):
        clean_id = str(lab_order_id or "").strip()
        if not clean_id or not (hin or patient_name or patient_dob or patient_sex):
            return
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE local_results
                SET hin = CASE WHEN COALESCE(hin, '') = '' THEN ? ELSE hin END,
                    patient_name = CASE WHEN COALESCE(patient_name, '') = '' THEN ? ELSE patient_name END,
                    patient_dob = CASE WHEN COALESCE(patient_dob, '') = '' THEN ? ELSE patient_dob END,
                    patient_sex = CASE WHEN COALESCE(patient_sex, '') = '' THEN ? ELSE patient_sex END
                WHERE lab_order_id = ?
            """, (hin, patient_name, patient_dob, patient_sex, clean_id))
            conn.commit()

    def mark_result_validated(
        self,
        result_id: int,
        validated_by: str,
        mlt_comment: str,
        pushed_to_hhims: bool,
        error_message: str = "",
    ):
        local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        new_status = "Validated" if pushed_to_hhims else "PENDING"
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE local_results
                SET status = ?,
                    hhims_synced = ?,
                    synced_at = CASE WHEN ? = 1 THEN ? ELSE synced_at END,
                    validated_by = ?,
                    validated_at = ?,
                    mlt_comment = ?,
                    error_message = ?
                WHERE id = ?
            """, (
                new_status,
                1 if pushed_to_hhims else 0,
                1 if pushed_to_hhims else 0,
                local_now,
                str(validated_by or "MLT").strip()[:80],
                local_now,
                str(mlt_comment or "").strip()[:500],
                None if pushed_to_hhims else (error_message or "Validated by MLT; queued for automatic push to Navy HHIMS"),
                int(result_id),
            ))
            conn.commit()

    def get_results(self, limit: int = 100, search: str = "", status_filter: str = "") -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            query = "SELECT * FROM local_results WHERE 1=1"
            params = []
            if search:
                query += " AND (lab_order_id LIKE ? OR hin LIKE ? OR patient_name LIKE ? OR machine_code LIKE ? OR test_name LIKE ?)"
                term = f"%{search}%"
                params.extend([term, term, term, term, term])
            if status_filter and status_filter != "ALL":
                if status_filter in ["Low Linearity", "High Linearity"]:
                    query += " AND machine_flag = ?"
                    params.append(status_filter)
                elif status_filter == "UNMAPPED":
                    query += " AND status = 'UNMAPPED'"
                elif status_filter == "UNSYNCED":
                    query += " AND hhims_synced = 0"
                else:
                    query += " AND status = ?"
                    params.append(status_filter)

            query += " ORDER BY id DESC LIMIT ?"
            params.append(limit)

            cursor = conn.cursor()
            cursor.execute(query, params)
            return [dict(row) for row in cursor.fetchall()]

    def clear_connectivity_logs(self):
        """Clears all logged connectivity events from SQLite database."""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM connectivity_log;")
            conn.commit()

    def get_mappings(self) -> List[Dict[str, Any]]:

        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM local_mappings WHERE active = 1 ORDER BY machine_code ASC")
            return [dict(row) for row in cursor.fetchall()]

    def save_mapping(self, mapping: Dict[str, Any]) -> bool:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            m_code = mapping["machine_code"].strip().upper()
            cursor.execute("""
                INSERT INTO local_mappings 
                (machine_id, machine_code, lab_id, test_name, no_decimals, linearity_low, linearity_high, unit, active, allow_order, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(machine_code) DO UPDATE SET
                    lab_id=excluded.lab_id,
                    test_name=excluded.test_name,
                    no_decimals=excluded.no_decimals,
                    linearity_low=excluded.linearity_low,
                    linearity_high=excluded.linearity_high,
                    unit=excluded.unit,
                    active=excluded.active,
                    allow_order=excluded.allow_order,
                    updated_at=CURRENT_TIMESTAMP
            """, (
                mapping.get("machine_id", "AL450"),
                m_code,
                mapping.get("lab_id", "").strip(),
                mapping.get("test_name", "").strip(),
                int(mapping.get("no_decimals", 2)),
                float(mapping["linearity_low"]) if mapping.get("linearity_low") not in (None, "") else None,
                float(mapping["linearity_high"]) if mapping.get("linearity_high") not in (None, "") else None,
                mapping.get("unit", "").strip(),
                int(mapping.get("active", 1)),
                int(mapping.get("allow_order", 1))
            ))
            conn.commit()
            return True

    def load_preset_autolyser450_mappings(self) -> int:
        """Populates all 23 official Navy Hospital Dialab Autolyser 450 mappings into local SQLite cache."""
        count = 0
        for row in NAVY_AUTOLYSER450_MAPPINGS:
            mapping = {
                "machine_id": row[0],
                "machine_code": row[1],
                "lab_id": row[2],
                "test_name": row[3],
                "no_decimals": row[4],
                "linearity_low": row[5],
                "linearity_high": row[6],
                "unit": row[7],
                "active": row[8],
                "allow_order": row[9],
            }
            if self.save_mapping(mapping):
                count += 1
        return count

    def load_preset_autolyser250_mappings(self) -> int:
        """Backwards-compatible alias delegating to load_preset_autolyser450_mappings."""
        return self.load_preset_autolyser450_mappings()

    def load_preset_selectra_mappings(self) -> int:
        """Backwards-compatible alias delegating to load_preset_autolyser450_mappings."""
        return self.load_preset_autolyser450_mappings()


    def delete_mapping(self, mapping_id: int) -> bool:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE local_mappings SET active = 0 WHERE id = ?", (mapping_id,))
            conn.commit()
            return cursor.rowcount > 0

    def get_astm_traffic(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM astm_traffic_log ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(row) for row in cursor.fetchall()]

    def get_worklist_queries(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Retrieves recent ASTM Host Query and Worklist dispatch transactions."""
        logs = self.get_worklist_query_logs(limit=limit)
        if logs:
            return logs
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM connectivity_log 
                WHERE event_type IN ('WORKLIST_SENT', 'WORKLIST_ERROR', 'QUERY') 
                   OR message LIKE '%worklist%' 
                   OR message LIKE '%Host Query%'
                ORDER BY id DESC LIMIT ?
            """, (limit,))
            return [dict(row) for row in cursor.fetchall()]

    def log_worklist_query(self, entry: Dict[str, Any]) -> int:
        """Records a structured bidirectional Host Query transaction."""
        def _join(val: Any) -> str:
            if isinstance(val, (list, tuple)):
                return ",".join(str(x).strip() for x in val if str(x).strip())
            return str(val or "").strip()

        try:
            with self._get_conn() as conn:
                cursor = conn.cursor()
                local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                cursor.execute("""
                    INSERT INTO worklist_query_log
                    (sample_id, channel, client_info, hin, patient_name, lab_ids, test_codes,
                     unmapped_lab_ids, source, status, frames_sent, ack_status, response_ms,
                     raw_query, raw_response, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    str(entry.get("sample_id") or "").strip(),
                    str(entry.get("channel") or "TCP").strip().upper(),
                    str(entry.get("client_info") or "").strip(),
                    str(entry.get("hin") or "").strip(),
                    str(entry.get("patient_name") or "").strip(),
                    _join(entry.get("lab_ids")),
                    _join(entry.get("test_codes")),
                    _join(entry.get("unmapped_lab_ids")),
                    str(entry.get("source") or "HHIMS").strip().upper(),
                    str(entry.get("status") or "NO_ORDER").strip().upper(),
                    int(entry.get("frames_sent") or 0),
                    str(entry.get("ack_status") or "").strip(),
                    float(entry.get("response_ms") or 0.0),
                    str(entry.get("raw_query") or "")[:400],
                    str(entry.get("raw_response") or "")[:1000],
                    local_now
                ))
                conn.commit()
                return cursor.lastrowid
        except Exception as e:
            logger.error(f"Failed to log worklist query: {e}")
            return 0

    def get_worklist_query_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Returns recent structured bidirectional Host Query audit logs."""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM worklist_query_log ORDER BY id DESC LIMIT ?", (limit,))
            rows = []
            for row in cursor.fetchall():
                d = dict(row)
                d["test_codes_list"] = [c for c in (d.get("test_codes") or "").split(",") if c]
                d["lab_ids_list"] = [c for c in (d.get("lab_ids") or "").split(",") if c]
                d["unmapped_lab_ids_list"] = [c for c in (d.get("unmapped_lab_ids") or "").split(",") if c]
                rows.append(d)
            return rows

    def save_local_worklist_order(self, order: Dict[str, Any]) -> bool:
        """Saves or updates a local bench-test / offline fallback worklist order."""
        sample_id = str(order.get("sample_id") or "").strip()
        if not sample_id:
            return False

        raw_codes = order.get("test_codes") or ""
        if isinstance(raw_codes, (list, tuple)):
            codes_list = [str(c).strip().upper() for c in raw_codes if str(c).strip()]
        else:
            codes_list = [c.strip().upper() for c in str(raw_codes).replace(";", ",").split(",") if c.strip()]

        if not codes_list:
            return False

        deduped = []
        for c in codes_list:
            if c not in deduped:
                deduped.append(c)

        with self._get_conn() as conn:
            cursor = conn.cursor()
            local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cursor.execute("""
                INSERT INTO local_worklist_orders
                (sample_id, hin, patient_name, patient_dob, patient_sex, priority, specimen_type, test_codes, active, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sample_id) DO UPDATE SET
                    hin=excluded.hin,
                    patient_name=excluded.patient_name,
                    patient_dob=excluded.patient_dob,
                    patient_sex=excluded.patient_sex,
                    priority=excluded.priority,
                    specimen_type=excluded.specimen_type,
                    test_codes=excluded.test_codes,
                    active=excluded.active,
                    updated_at=excluded.updated_at
            """, (
                sample_id,
                str(order.get("hin") or "").strip(),
                str(order.get("patient_name") or "").strip(),
                str(order.get("patient_dob") or "").strip(),
                str(order.get("patient_sex") or "U").strip().upper()[:1] or "U",
                str(order.get("priority") or "R").strip().upper()[:1] or "R",
                str(order.get("specimen_type") or "SERUM").strip().upper() or "SERUM",
                ",".join(deduped),
                int(order.get("active", 1)),
                local_now
            ))
            conn.commit()
            return True

    def get_local_worklist_order(self, sample_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves an active local fallback worklist order by sample_id (exact or lstrip('0'))."""
        clean_id = str(sample_id or "").strip()
        if not clean_id:
            return None
        candidates = [clean_id]
        stripped = clean_id.lstrip("0")
        if stripped and stripped != clean_id:
            candidates.append(stripped)

        with self._get_conn() as conn:
            cursor = conn.cursor()
            for cand in candidates:
                cursor.execute(
                    "SELECT * FROM local_worklist_orders WHERE sample_id = ? AND active = 1 LIMIT 1",
                    (cand,)
                )
                row = cursor.fetchone()
                if row:
                    d = dict(row)
                    codes = [c.strip().upper() for c in (d.get("test_codes") or "").split(",") if c.strip()]
                    return {
                        "sample_id": clean_id,
                        "hin": d.get("hin") or "",
                        "patient_name": d.get("patient_name") or "",
                        "patient_dob": d.get("patient_dob") or "",
                        "patient_sex": d.get("patient_sex") or "U",
                        "priority": d.get("priority") or "R",
                        "specimen_type": d.get("specimen_type") or "SERUM",
                        "test_codes": codes,
                        "lab_ids": [],
                        "unmapped_lab_ids": [],
                        "source": "LOCAL_FALLBACK"
                    }
        return None

    def get_local_worklist_orders(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Lists active local bench-test worklist orders."""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM local_worklist_orders WHERE active = 1 ORDER BY updated_at DESC, id DESC LIMIT ?",
                (limit,)
            )
            rows = []
            for row in cursor.fetchall():
                d = dict(row)
                d["test_codes_list"] = [c.strip().upper() for c in (d.get("test_codes") or "").split(",") if c.strip()]
                rows.append(d)
            return rows

    def delete_local_worklist_order(self, sample_id: str) -> bool:
        """Deletes a local worklist order by sample_id."""
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM local_worklist_orders WHERE sample_id = ?", (str(sample_id or "").strip(),))
            conn.commit()
            return cursor.rowcount > 0

    def log_connectivity_event(
        self,
        channel: str,
        event_type: str,
        status: str,
        message: str,
        details: str = "",
        client_info: str = ""
    ):
        """
        Logs connectivity lifecycle events (Serial connection state, TCP listener/session, DB status, Sync status).
        """
        try:
            with self._get_conn() as conn:
                local_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute("""
                    INSERT INTO connectivity_log 
                    (channel, event_type, status, message, details, client_info, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    channel.strip().upper(),
                    event_type.strip().upper(),
                    status.strip().upper(),
                    message.strip(),
                    details.strip() if details else "",
                    client_info.strip() if client_info else "",
                    local_now
                ))
        except Exception as e:
            logging.getLogger("selectra_bridge").error(f"Failed to log connectivity event: {e}")

    def get_connectivity_logs(self, limit: int = 100, channel_filter: str = "ALL") -> List[Dict[str, Any]]:
        """
        Retrieves recent connectivity log entries with optional channel filtering.
        """
        with self._get_conn() as conn:
            cursor = conn.cursor()
            if channel_filter and channel_filter.upper() != "ALL":
                cursor.execute("""
                    SELECT * FROM connectivity_log 
                    WHERE channel = ? 
                    ORDER BY id DESC LIMIT ?
                """, (channel_filter.strip().upper(), limit))
            else:
                cursor.execute("""
                    SELECT * FROM connectivity_log 
                    ORDER BY id DESC LIMIT ?
                """, (limit,))
            return [dict(row) for row in cursor.fetchall()]

    def get_kpi_stats(self) -> Dict[str, Any]:
        with self._get_conn() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(DISTINCT lab_order_id) FROM local_results")
            total_samples = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM local_results WHERE status = 'Updated'")
            updated_tests = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM local_results WHERE machine_flag IN ('Low Linearity', 'High Linearity')")
            linearity_alerts = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM local_results WHERE status = 'UNMAPPED' OR error_message LIKE '%Unmapped%'")
            unmapped_errors = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM local_results WHERE hhims_synced = 0 AND status != 'UNMAPPED'")
            pending_sync = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM astm_traffic_log")
            total_packets = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM local_mappings WHERE active = 1")
            total_mappings = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM connectivity_log")
            total_connectivity_events = cursor.fetchone()[0]

            cursor.execute("SELECT COUNT(*) FROM worklist_query_log")
            worklist_queries = cursor.fetchone()[0]

            return {
                "total_samples": total_samples,
                "updated_tests": updated_tests,
                "completed_tests": updated_tests,
                "linearity_alerts": linearity_alerts,
                "unmapped_errors": unmapped_errors,
                "pending_sync": pending_sync,
                "total_packets": total_packets,
                "total_mappings": total_mappings,
                "total_connectivity_events": total_connectivity_events,
                "worklist_queries": worklist_queries
            }

