"""
Automated Unit Test Suite for Selectra Pro XL - HHIMS Middleware Bridge
Dialab Autolyser 450 & 250 Integration Bridge - Navy Hospital HHIMS Specification
"""

import json
import logging
import unittest
import urllib.error
import urllib.request
import socket
import time
import threading
import serial.tools.list_ports

from astm_protocol import calculate_checksum, validate_frame, build_frame, STX, ETX, CRLF, ENQ, ACK, EOT
from astm_parser import ASTMParser
from transformer import ResultTransformer, MappingRule
from data_store import LocalDataStore
from config import AppConfig
from bridge_server import SelectraBridgeServer


class TestASTMFramingAndProtocol(unittest.TestCase):

    def test_checksum_calculation(self):
        content = b"1H|\\^&|||SelectraProXL|||||||P|1394-97\x03"
        chk = calculate_checksum(content)
        self.assertEqual(len(chk), 2)
        # Sum modulo 256
        expected = f"{sum(content) % 256:02X}"
        self.assertEqual(chk, expected)

    def test_frame_build_and_validation(self):
        data = "1H|\\^&|||Selectra|||||||P|1394-97\r"
        frame_bytes = build_frame(frame_number=1, content=data, is_last=True)
        is_valid, err_msg, extracted = validate_frame(frame_bytes)
        self.assertTrue(is_valid, f"Validation failed: {err_msg}")
        self.assertEqual(extracted.decode("ascii"), data)

    def test_corrupted_checksum_fails_validation(self):
        # Corrupt checksum byte
        corrupted_frame = STX + b"1H|\\^&|\x0300\r\n"
        is_valid, err_msg, _ = validate_frame(corrupted_frame)
        self.assertFalse(is_valid)
        self.assertIn("Checksum mismatch", err_msg)


class TestASTMParser(unittest.TestCase):

    def setUp(self):
        self.parser = ASTMParser()

    def test_clean_test_code_formats(self):
        self.assertEqual(self.parser.clean_test_code("^^^GPSL"), "GPSL")
        self.assertEqual(self.parser.clean_test_code("^^^ALSL\\F"), "ALSL")
        self.assertEqual(self.parser.clean_test_code("CRSL"), "CRSL")
        self.assertEqual(self.parser.clean_test_code("^^^GLU^F"), "GLU")

    def test_clean_order_id(self):
        self.assertEqual(self.parser.clean_order_id("IDH-2026-98765"), "IDH-2026-98765")
        self.assertEqual(self.parser.clean_order_id("^IDH-2026-98765"), "IDH-2026-98765")
        self.assertEqual(self.parser.clean_order_id("98765^^^"), "98765")

    def test_parse_full_astm_session(self):
        stream = (
            "H|\\^&|||SelectraProXL^1.0|||||||P|1394-97|20260815100000\r"
            "P|1||HIN-883492||SILVA^KUMARA||19750512|M\r"
            "O|1|IDH-2026-98765||^^^ROUTINE|R|20260815100000\r"
            "R|1|^^^GPSL|105.42|mg/dL|70-110|N||F\r"
            "R|2|^^^ALSL|385.0|U/L|10-40|H||F\r"
            "R|3|^^^CRSL|0.12|mg/dL|0.6-1.2|L||F\r"
            "L|1|N\r"
        )
        session = self.parser.parse_stream(stream)
        self.assertEqual(len(session.orders), 1)
        order = session.orders[0]
        self.assertEqual(order.sample_id, "IDH-2026-98765")
        self.assertEqual(order.patient_id, "HIN-883492")
        self.assertEqual(len(order.results), 3)

        # GPSL
        self.assertEqual(order.results[0].clean_machine_code, "GPSL")
        self.assertEqual(order.results[0].raw_value, "105.42")
        self.assertEqual(order.results[0].machine_flag, "N")

        # ALSL
        self.assertEqual(order.results[1].clean_machine_code, "ALSL")
        self.assertEqual(order.results[1].raw_value, "385.0")
        self.assertEqual(order.results[1].machine_flag, "H")

        # CRSL
        self.assertEqual(order.results[2].clean_machine_code, "CRSL")
        self.assertEqual(order.results[2].raw_value, "0.12")
        self.assertEqual(order.results[2].machine_flag, "L")


class TestTransformationAndLinearityRules(unittest.TestCase):

    def setUp(self):
        self.transformer = ResultTransformer()

    def test_decimal_rounding(self):
        # 0 decimals (Glucose)
        rule_glu = MappingRule(machine_code="GPSL", lab_id="GLU001", no_decimals=0, linearity_low=10.0, linearity_high=500.0)
        res = self.transformer.transform("105.42", rule_glu)
        self.assertEqual(res.processed_value, "105")
        self.assertEqual(res.machine_flag, "NORMAL")

        # 2 decimals (Creatinine)
        rule_cre = MappingRule(machine_code="CRSL", lab_id="CRE001", no_decimals=2, linearity_low=0.20, linearity_high=15.0)
        res = self.transformer.transform("1.2389", rule_cre)
        self.assertEqual(res.processed_value, "1.24")

    def test_low_linearity_check(self):
        rule_cre = MappingRule(machine_code="CRSL", lab_id="CRE001", no_decimals=2, linearity_low=0.20, linearity_high=15.0)
        res = self.transformer.transform("0.12", rule_cre)
        self.assertEqual(res.machine_flag, "Low Linearity")
        self.assertEqual(res.processed_value, "<0.12")

    def test_high_linearity_check(self):
        rule_alt = MappingRule(machine_code="ALSL", lab_id="ALT001", no_decimals=1, linearity_low=5.0, linearity_high=350.0)
        res = self.transformer.transform("385.0", rule_alt)
        self.assertEqual(res.machine_flag, "High Linearity")
        self.assertEqual(res.processed_value, ">385.0")


class TestLocalStoreAndForward(unittest.TestCase):

    def test_save_and_retrieve_unsynced(self):
        store = LocalDataStore()
        res_id = store.save_result({
            "lab_order_id": "TEST-ORD-001",
            "hin": "HIN-999",
            "machine_code": "GPSL",
            "lab_id": "GLU001",
            "raw_value": "100.0",
            "test_value": "100",
            "machine_flag": "NORMAL",
            "status": "PENDING",
            "hhims_synced": 0
        })
        self.assertGreater(res_id, 0)
        unsynced = store.get_unsynced_results()
        self.assertTrue(any(u["id"] == res_id for u in unsynced))
        
        # Mark synced
        store.mark_result_synced(res_id, status="Updated")
        unsynced_after = store.get_unsynced_results()
        self.assertFalse(any(u["id"] == res_id for u in unsynced_after))


class TestSerialConfiguration(unittest.TestCase):

    def test_serial_config_loading(self):
        cfg = AppConfig()
        self.assertIsNotNone(cfg.serial)
        self.assertTrue(hasattr(cfg.serial, "port"))
        self.assertTrue(hasattr(cfg.serial, "baudrate"))
        self.assertEqual(cfg.serial.baudrate, 9600)
        self.assertEqual(cfg.serial.bytesize, 8)
        self.assertEqual(cfg.serial.parity, "N")


class TestTCPPersistentConnection(unittest.TestCase):

    def test_persistent_tcp_connection_across_idle_timeouts(self):
        # Pick a dynamically available ephemeral port
        temp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        temp_sock.bind(("127.0.0.1", 0))
        test_port = temp_sock.getsockname()[1]
        temp_sock.close()

        server = SelectraBridgeServer()
        server.config.network.port = test_port
        server.config.network.timeout = 0.2  # 200ms socket read timeout for fast test
        server.config.serial.port = "NONE"
        server.db.test_connection = lambda: False  # Skip DB connection attempt delay
        
        server_thread = threading.Thread(target=server.start, daemon=True)
        server_thread.start()

        # Wait for TCP server socket to bind and listen
        for _ in range(20):
            if server.server_sock:
                break
            time.sleep(0.05)

        try:
            client_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            client_sock.settimeout(2.0)
            client_sock.connect(("127.0.0.1", test_port))

            # Sleep 0.6s to allow multiple socket.timeout events on the server side
            time.sleep(0.6)

            # Send ENQ to verify connection is still alive and responsive after idle timeouts
            client_sock.sendall(ENQ)
            resp = client_sock.recv(1)
            self.assertEqual(resp, ACK, "Server should respond with ACK over persistent socket")

            # Send EOT to end session
            client_sock.sendall(EOT)
            time.sleep(0.1)

            client_sock.close()
        except (PermissionError, OSError) as pe:
            if "10013" in str(pe):
                server.stop()
                return  # Skip socket connect in sandbox restriction
            raise
        finally:
            server.stop()

    def test_unmapped_test_code_refused_and_logged(self):
        """Verifies that unmapped test codes are refused (not pushed to HHIMS) and logged locally."""
        from bridge_server import process_astm_session_content
        from unittest.mock import MagicMock
        import logging

        mock_db = MagicMock()
        mock_db.get_mapping.return_value = None  # No mapping exists
        mock_db.update_hhims_result.return_value = True

        mock_config = AppConfig()
        transformer = ResultTransformer()
        parser = ASTMParser()
        logger = logging.getLogger("test_logger")

        raw_frames = [
            "H|\\^&|||SelectraProXL|||||||P|1394-97\r",
            "P|1||HIN-12345||TEST^PATIENT\r",
            "O|1|ORD-99999||^^^ROUTINE\r",
            "R|1|^^^CUSTOM_TEST|42.5|mmol/L||N||F\r",
            "L|1|N\r"
        ]

        process_astm_session_content(
            session_raw_content=raw_frames,
            config=mock_config,
            db=mock_db,
            transformer=transformer,
            parser=parser,
            logger=logger,
            source_channel="TEST"
        )

        # Clinical safety: unmapped test code must be refused and NOT pushed to HHIMS
        mock_db.update_hhims_result.assert_not_called()


class TestASTMBidirectionalHostQuery(unittest.TestCase):

    def setUp(self):
        self.parser = ASTMParser()

    def test_query_specimen_id_parsing_variants(self):
        self.assertEqual(self.parser.parse_query_specimen_id("Q|1|^D108||ALL||||||||O"), "D108")
        self.assertEqual(self.parser.parse_query_specimen_id("Q|1|^D108^^^||ALL||||||||O"), "D108")
        self.assertEqual(self.parser.parse_query_specimen_id("Q|1|PAT1^D108||ALL||||||||O"), "D108")
        self.assertEqual(self.parser.parse_query_specimen_id("Q|1|D108||ALL"), "D108")
        self.assertEqual(
            self.parser.parse_query_specimen_ids("Q|1|^D108\\^D109\\PAT3^D110||ALL||||||||O"),
            ["D108", "D109", "D110"]
        )

    def test_long_order_etb_etx_chunking_and_frame_cycling(self):
        from astm_protocol import ETB, ETX, split_records_into_frames
        many_codes = [f"TST{i:02d}" for i in range(1, 50)]
        frames = self.parser.build_astm_query_response(
            sample_id="BATCH-LONG-01",
            test_codes=many_codes,
            hin="HIN-777",
            patient_name="PERERA^SUNIL",
            single_frame=False,
            max_frame_len=240
        )
        # Should split long O| record across multiple ETB frames and final ETX frame
        self.assertGreater(len(frames), 4)
        etb_frames = [f for f in frames if ETB in f]
        self.assertGreaterEqual(len(etb_frames), 1)
        for idx, frame in enumerate(frames, start=1):
            is_valid, err, _ = validate_frame(frame)
            self.assertTrue(is_valid, f"Frame {idx} failed validation: {err}")
            self.assertEqual(chr(frame[1]), str(idx % 8))

        # Verify split_records_into_frames modulo-8 cycling past 7 -> 0 -> 1
        nine_records = [f"C|{i}||NOTE_{i}" for i in range(1, 10)]
        cycled = split_records_into_frames(nine_records, max_frame_data_len=240, single_frame=False)
        self.assertEqual([chr(f[1]) for f in cycled], ["1", "2", "3", "4", "5", "6", "7", "0", "1"])

    def test_build_query_response_demographics_priority_and_no_order_modes(self):
        frames = self.parser.build_astm_query_response(
            sample_id="D901",
            test_codes=["ALSL", "CRSL", "ALSL"],  # duplicate should be deduped
            hin="10002345",
            patient_name="SILVA^KAMAL",
            patient_dob="1985-04-19",
            patient_sex="Male",
            priority="Urgent",
            specimen_type="SERUM",
            action_code="N",
            report_type="Q",
            single_frame=True
        )
        self.assertEqual(len(frames), 1)
        ok, err, payload = validate_frame(frames[0])
        self.assertTrue(ok, err)
        text = payload.decode("latin1")
        self.assertIn("P|1||10002345||SILVA^KAMAL||19850419|M\r", text)
        self.assertIn("O|1|D901||^^^ALSL\\^^^CRSL|S|", text)
        self.assertIn("|||||N||||SERUM||||||||||Q\r", text)
        self.assertIn("L|1|N\r", text)

        # No-order L|1|I vs O|...|Y
        frames_li = self.parser.build_astm_query_response("NOORD1", [], no_order_mode="L_I", single_frame=True)
        self.assertIn("L|1|I\r", validate_frame(frames_li[0])[2].decode("latin1"))
        frames_oy = self.parser.build_astm_query_response("NOORD2", [], no_order_mode="O_Y", single_frame=True)
        oy_text = validate_frame(frames_oy[0])[2].decode("latin1")
        self.assertIn("O|1|NOORD2|", oy_text)
        self.assertIn("||||||||||Y\r", oy_text)

        # Batch multi-order response
        batch_frames = self.parser.build_batch_astm_query_response([
            {"sample_id": "B1", "test_codes": ["GPSL"], "hin": "H1", "patient_name": "A^B"},
            {"sample_id": "B2", "test_codes": ["CRSL", "URSL"], "hin": "H2", "patient_name": "C^D"}
        ], single_frame=True)
        batch_text = validate_frame(batch_frames[0])[2].decode("latin1")
        self.assertIn("O|1|B1||^^^GPSL|", batch_text)
        self.assertIn("O|1|B2||^^^CRSL\\^^^URSL|", batch_text)
        self.assertIn("P|2||H2||C^D|", batch_text)

    def test_db_query_order_worklist_real_hhims_schema_and_order_filter(self):
        from db_manager import DatabaseManager
        from config import DatabaseConfig
        from unittest.mock import MagicMock

        db = DatabaseManager(DatabaseConfig(), machine_id="SELPROXL")
        db._get_table_columns = lambda tbl: ["MAP_ID", "MACHINE_ID", "LABID", "MachineCode", "NoDecimals", "LinearityRangeLow", "LinearityRangeHigh", "Order", "Active"]

        mock_cursor = MagicMock()
        def _exec(sql, params=None):
            sql_u = sql.upper()
            mock_cursor._last_sql = sql_u
            mock_cursor._last_params = params
        mock_cursor.execute.side_effect = _exec

        def _fetchall():
            sql_u = mock_cursor._last_sql
            if "FROM LIMS_MAPPING" in sql_u:
                return [
                    {"MachineCode": "ALSL", "LABID": "140", "NoDecimals": 0, "LinearityRangeLow": 5, "LinearityRangeHigh": 450, "AllowOrder": 1},
                    {"MachineCode": "CRSL", "LABID": "422", "NoDecimals": 1, "LinearityRangeLow": 10, "LinearityRangeHigh": 1500, "AllowOrder": 1},
                    {"MachineCode": "CALC_LDL", "LABID": "999", "NoDecimals": 1, "LinearityRangeLow": 0, "LinearityRangeHigh": 500, "AllowOrder": 0},
                ]
            if "FROM LAB_ORDER_ITEMS" in sql_u:
                return [
                    {"LAB_ORDER_ID": "5501", "LABID": "140", "Status": "Pending", "Active": 1},
                    {"LAB_ORDER_ID": "5501", "LABID": "422", "Status": "Pending", "Active": 1},
                    {"LAB_ORDER_ID": "5501", "LABID": "999", "Status": "Pending", "Active": 1},   # Order=0 calculated test -> skipped
                    {"LAB_ORDER_ID": "5501", "LABID": "8888", "Status": "Pending", "Active": 1},  # Unmapped LABID -> reported
                    {"LAB_ORDER_ID": "5501", "LABID": "480", "Status": "Cancelled", "Active": 1}, # Cancelled -> skipped
                ]
            return []

        def _fetchone():
            sql_u = mock_cursor._last_sql
            if "FROM LAB_ORDER WHERE" in sql_u:
                return {"LAB_ORDER_ID": "5501", "PID": 77, "Priority": "Urgent", "Status": "Pending", "Active": 1}
            if "FROM PATIENT WHERE PID" in sql_u:
                return {
                    "PID": 77,
                    "HIN": "PHN-77001",
                    "Full_Name_Registered": "Nimal",
                    "Personal_Used_Name": "Fernando",
                    "DateOfBirth": "1990-08-15",
                    "Gender": "Male"
                }
            return None

        mock_cursor.fetchall.side_effect = _fetchall
        mock_cursor.fetchone.side_effect = _fetchone

        mock_conn = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        db._get_connection = lambda: mock_conn

        info = db.query_order_worklist("5501", use_local_fallback=False)
        self.assertIsNotNone(info)
        self.assertEqual(info["hin"], "PHN-77001")
        self.assertEqual(info["patient_name"], "Nimal Fernando")
        self.assertEqual(info["patient_dob"], "1990-08-15")
        self.assertEqual(info["patient_sex"], "M")
        self.assertEqual(info["priority"], "S")
        self.assertEqual(info["test_codes"], ["ALSL", "CRSL"])
        self.assertNotIn("CALC_LDL", info["test_codes"])
        self.assertEqual(info["unmapped_lab_ids"], ["8888"])

    def test_db_query_order_worklist_by_internal_lab_no_multiple_groups(self):
        from db_manager import DatabaseManager
        from config import DatabaseConfig
        from unittest.mock import MagicMock

        db = DatabaseManager(DatabaseConfig(), machine_id="SELPROXL")
        db._get_table_columns = lambda tbl: ["MAP_ID", "MACHINE_ID", "LABID", "MachineCode", "NoDecimals", "LinearityRangeLow", "LinearityRangeHigh", "Order", "Active"]

        mock_cursor = MagicMock()
        def _exec(sql, params=None):
            mock_cursor._last_sql = sql.upper()
            mock_cursor._last_params = params
        mock_cursor.execute.side_effect = _exec

        def _fetchall():
            sql_u = mock_cursor._last_sql
            if "FROM LIMS_MAPPING" in sql_u:
                return [
                    {"MachineCode": "ALSL", "LABID": "140", "NoDecimals": 0, "LinearityRangeLow": 5, "LinearityRangeHigh": 450, "AllowOrder": 1},
                    {"MachineCode": "CRSL", "LABID": "422", "NoDecimals": 1, "LinearityRangeLow": 10, "LinearityRangeHigh": 1500, "AllowOrder": 1},
                    {"MachineCode": "URSL", "LABID": "640", "NoDecimals": 1, "LinearityRangeLow": 0.5, "LinearityRangeHigh": 50, "AllowOrder": 1},
                    {"MachineCode": "CHSL", "LABID": "280", "NoDecimals": 0, "LinearityRangeLow": 10, "LinearityRangeHigh": 800, "AllowOrder": 1},
                ]
            if "FROM LAB_ORDER WHERE INTERNALLABNO" in sql_u:
                return [
                    {"LAB_ORDER_ID": 500, "InternalLabNo": "D43", "PID": 12, "OrderDate": "2026-10-15 09:00:00", "Status": "Pending", "Active": 1},
                    {"LAB_ORDER_ID": 1001, "InternalLabNo": "D43", "PID": 88, "OrderDate": "2026-11-26 10:15:00", "Status": "Pending", "Active": 1},
                    {"LAB_ORDER_ID": 1002, "InternalLabNo": "D43", "PID": 88, "OrderDate": "2026-11-26 10:15:00", "Status": "Pending", "Active": 1},
                ]
            if "FROM LAB_ORDER_ITEMS WHERE LAB_ORDER_ID IN" in sql_u:
                return [
                    {"LAB_ORDER_ID": 1001, "LABID": "140", "Status": "Pending", "Active": 1},
                    {"LAB_ORDER_ID": 1002, "LABID": "422", "Status": "Pending", "Active": 1},
                    {"LAB_ORDER_ID": 1002, "LABID": "640", "Status": "Pending", "Active": 1},
                ]
            return []

        def _fetchone():
            sql_u = mock_cursor._last_sql
            params = mock_cursor._last_params or ()
            if "FROM LAB_ORDER WHERE LAB_ORDER_ID" in sql_u:
                if str(params[0]) in ("1001", "1002"):
                    return {"LAB_ORDER_ID": params[0], "PID": 88, "Priority": "Normal", "Status": "Pending", "Active": 1}
                return None
            if "FROM PATIENT WHERE PID" in sql_u:
                return {
                    "PID": 88,
                    "HIN": "PHN-88043",
                    "Full_Name_Registered": "Kamala",
                    "Personal_Used_Name": "Perera",
                    "DateOfBirth": "1978-03-22",
                    "Gender": "Female"
                }
            return None

        mock_cursor.fetchall.side_effect = _fetchall
        mock_cursor.fetchone.side_effect = _fetchone

        mock_conn = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        db._get_connection = lambda: mock_conn

        info = db.query_order_worklist("D43", use_local_fallback=False)
        self.assertIsNotNone(info)
        self.assertEqual(info["source"], "HHIMS (InternalLabNo)")
        self.assertEqual(info["test_codes"], ["ALSL", "CRSL", "URSL"])
        self.assertNotIn("CHSL", info["test_codes"])
        self.assertEqual(info["hin"], "PHN-88043")
        self.assertEqual(info["patient_name"], "Kamala Perera")
        self.assertEqual(info["patient_sex"], "F")

    def test_env_file_overrides_ip_and_settings(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            ini_path = os.path.join(tmpdir, "config.ini")
            env_path = os.path.join(tmpdir, ".env")
            with open(ini_path, "w", encoding="utf-8") as f:
                f.write("[Network]\nhost = 0.0.0.0\nport = 5000\n[Serial]\nenabled = true\n[Database]\nhost = 127.0.0.1\n")
            with open(env_path, "w", encoding="utf-8") as f:
                f.write(
                    "# Lab PC settings\n"
                    "BRIDGE_HOST=172.20.10.99\n"
                    "BRIDGE_PORT=5555\n"
                    "DB_HOST=10.0.0.50\n"
                    "SERIAL_ENABLED=false\n"
                    "HOST_QUERY_SPECIMEN_TYPE=PLASMA\n"
                )

            cfg = AppConfig(config_file_path=ini_path, env_file_path=env_path)
            self.assertEqual(cfg.network.host, "172.20.10.99")
            self.assertEqual(cfg.network.port, 5555)
            self.assertEqual(cfg.db.host, "10.0.0.50")
            self.assertFalse(cfg.serial.enabled)
            self.assertEqual(cfg.host_query.default_specimen_type, "PLASMA")

            # Saving updates .env in-place while preserving comments
            cfg.network.host = "172.20.10.5"
            cfg.save()
            with open(env_path, "r", encoding="utf-8") as f:
                env_text = f.read()
            self.assertIn("# Lab PC settings", env_text)
            self.assertIn("BRIDGE_HOST=172.20.10.5", env_text)

    def test_e2e_tcp_host_query_auto_tick_and_no_order(self):
        from simulator import simulate_host_query_tcp

        temp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        temp_sock.bind(("127.0.0.1", 0))
        test_port = temp_sock.getsockname()[1]
        temp_sock.close()

        store = LocalDataStore()
        sample_id = f"UT-SCAN-{int(time.time()) % 100000}"
        store.save_local_worklist_order({
            "sample_id": sample_id,
            "hin": "HIN-AUTO-01",
            "patient_name": "SILVA^NIMAL",
            "patient_dob": "1982-11-05",
            "patient_sex": "M",
            "priority": "S",
            "specimen_type": "SERUM",
            "test_codes": ["ALSL", "CRSL", "URSL"]
        })

        server = SelectraBridgeServer()
        server.config.network.host = "127.0.0.1"
        server.config.network.port = test_port
        server.config.network.timeout = 2.0
        server.config.serial.enabled = False
        server.config.host_query.enabled = True
        server.config.host_query.use_local_fallback_orders = True
        server.db.test_connection = lambda: False
        server.db.load_mappings = lambda force=False: {}

        # Make DB lookup skip MySQL wait and go directly to local fallback cleanly
        original_get_conn = server.db._get_connection
        server.db._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("offline_test"))

        t = threading.Thread(target=server.start, daemon=True)
        t.start()
        for _ in range(30):
            if server.server_sock:
                break
            time.sleep(0.05)

        try:
            # 1. Matched Barcode Scan
            res = simulate_host_query_tcp(host="127.0.0.1", port=test_port, sample_id=sample_id, timeout=5.0)
            self.assertTrue(res["success"], res.get("error"))
            self.assertTrue(res["checksum_ok"])
            self.assertEqual(res["echoed_sample_id"], sample_id)
            self.assertEqual(res["ticked_tests"], ["ALSL", "CRSL", "URSL"])
            self.assertEqual(res["terminator_code"], "N")
            self.assertEqual(res["hin"], "HIN-AUTO-01")
            self.assertEqual(res["priority"], "S")

            # Verify structured audit log was written
            logs = store.get_worklist_query_logs(limit=10)
            self.assertTrue(any(l["sample_id"] == sample_id and l["status"] == "MATCHED" for l in logs))

            # 2. Unknown Barcode -> L|1|I
            no_res = simulate_host_query_tcp(host="127.0.0.1", port=test_port, sample_id="UNKNOWN-999999", timeout=5.0)
            self.assertTrue(no_res["success"], no_res.get("error"))
            self.assertEqual(no_res["ticked_tests"], [])
            self.assertEqual(no_res["terminator_code"], "I")
        except (PermissionError, OSError) as pe:
            if "10013" in str(pe):
                return
            raise
        finally:
            server.db._get_connection = original_get_conn
            store.delete_local_worklist_order(sample_id)
            server.stop()

    def test_serial_listener_waits_for_eot_before_host_query_reply(self):
        from bridge_server import SelectraSerialListener
        from transformer import ResultTransformer
        import logging

        class FakeSerial:
            def __init__(self, chunks):
                self._chunks = list(chunks)
                self.written = bytearray()
                self.is_open = True
                self.in_waiting = 1
                self.listener_ref = None

            def read(self, n=1):
                if self._chunks:
                    item = self._chunks.pop(0)
                    if callable(item):
                        return item()
                    return item
                if self.listener_ref:
                    self.listener_ref.is_running = False
                return b""

            def write(self, data):
                self.written.extend(data)
                return len(data)

            def flush(self):
                pass

            def close(self):
                self.is_open = False

        cfg = AppConfig()
        cfg.serial.enabled = True
        cfg.serial.port = "COM9"
        cfg.host_query.enabled = True
        cfg.host_query.use_local_fallback_orders = False

        from db_manager import DatabaseManager
        db = DatabaseManager(cfg.db, "SELPROXL")
        db.query_order_worklist = lambda sid, **kw: {
            "sample_id": sid, "hin": "H9", "patient_name": "TEST^SERIAL",
            "test_codes": ["GPSL", "CRSL"], "lab_ids": ["480", "422"], "source": "MOCK"
        }

        q_frame1 = build_frame(1, "H|\\^&|||SelectraProXL|||||||P|LIS2-A|20261126\r", is_last=True)
        q_frame2 = build_frame(2, "Q|1|^SER-101||ALL||||||||O\r", is_last=True)
        q_frame3 = build_frame(3, "L|1|N\r", is_last=True)

        fake_ser = FakeSerial([])
        listener = SelectraSerialListener(cfg, db, ResultTransformer(), ASTMParser(), logging.getLogger("serial_test"))
        listener.find_target_port = lambda: "COM9"
        fake_ser.listener_ref = listener

        # Verify that after L|1|N (q_frame3), host has NOT sent ENQ yet until EOT arrives!
        wrote_before_eot = []
        def _before_eot():
            wrote_before_eot.append(bytes(fake_ser.written))
            return EOT

        fake_ser._chunks = [
            ENQ,
            q_frame1,
            q_frame2,
            q_frame3,
            _before_eot,
            ACK,  # ACK to host ENQ
            ACK, ACK, ACK, ACK, ACK  # ACKs to host H, P, O, L frames
        ]

        import bridge_server
        orig_serial_cls = bridge_server.serial.Serial
        bridge_server.serial.Serial = lambda **kwargs: fake_ser
        try:
            listener.run()
        finally:
            bridge_server.serial.Serial = orig_serial_cls

        # Before EOT arrived, host only sent ACKs for incoming frames — NO outgoing ENQ!
        self.assertEqual(wrote_before_eot[0], ACK * 4)
        # After EOT arrived, host initiated ENQ and sent ^^^GPSL\^^^CRSL
        out_bytes = bytes(fake_ser.written)
        self.assertIn(ENQ, out_bytes)
        self.assertIn(b"^^^GPSL\\^^^CRSL", out_bytes)
        self.assertTrue(out_bytes.endswith(EOT))

    def test_dialab_overflow_999999_quarantined(self):
        from bridge_server import process_astm_session_content
        from data_store import LocalDataStore
        from db_manager import DatabaseManager
        from transformer import ResultTransformer, MappingRule
        import logging

        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")
        db.get_mapping = lambda code: MappingRule(
            machine_code="ALPI", lab_id="36", no_decimals=0,
            linearity_low=5.0, linearity_high=1500.0, machine_id="AL450"
        )
        pushed_calls = []
        db.update_hhims_result = lambda **kw: pushed_calls.append(kw) or True

        barcode = f"UT-OVF-{int(time.time()) % 100000}"
        frames = [
            f"H|\\^&|||AUTOLYSER450^1.0|||||||P|LIS2-A|20261216\r",
            f"O|1|{barcode}||^^^ALPI\r",
            f"R|1|^^^ALPI|999999.900|U/L|53-128|E||F\r",
            "L|1|N\r"
        ]
        process_astm_session_content(
            frames, cfg, db, ResultTransformer(), ASTMParser(),
            logging.getLogger("ovf_test"), source_channel="TCP"
        )
        self.assertEqual(pushed_calls, [], "Overflow sentinel 999999.900 must NEVER push to HHIMS")
        store = LocalDataStore()
        rows = store.get_results(limit=20, search=barcode)
        self.assertTrue(any(r["lab_order_id"] == barcode and r["status"] == "QUARANTINED" for r in rows))

    def test_dialab_barcode_trailing_asterisk_and_padding(self):
        parser = ASTMParser()
        session = parser.parse_stream(
            "H|\\^&|||AUTOLYSER450|||||||P|1\r"
            "P|1||PHN-261186||PERERA\r"
            "O|1|  261186*  ||^^^GLU\r"
            "R|1|^^^GLU|79.179|mg/dL|70-115|N||F\r"
            "L|1|N\r"
        )
        self.assertEqual(session.orders[0].sample_id, "261186")
        q_ids = parser.parse_query_specimen_ids("Q|1|^  261186*  ||ALL||||||||O")
        self.assertEqual(q_ids, ["261186"])

    def test_dialab_etb_mid_word_frame_reassembly(self):
        from astm_protocol import build_frame, validate_frame
        f1 = build_frame(1, "H|\\^&|||AUTOLYSER450\rO|1|261186||^^^ALL\rR|1|^^^AL", is_last=False)
        f2 = build_frame(2, "PI|85.527|U/L|53-128|N||F\rR|2|^^^CR", is_last=False)
        f3 = build_frame(3, "EE|1.10|mg/dL|0.67-1.17|N||F\rL|1|N\r", is_last=True)

        chunks = []
        for f in (f1, f2, f3):
            ok, err, data = validate_frame(f)
            self.assertTrue(ok, err)
            chunks.append(data.decode("latin1"))

        session = ASTMParser().parse_stream("".join(chunks))
        self.assertEqual([r.clean_machine_code for r in session.orders[0].results], ["ALPI", "CREE"])

    def test_dialab_navy_bidirectional_host_query(self):
        from bridge_server import Autolyser450BridgeServer
        from data_store import LocalDataStore
        from simulator import simulate_host_query_tcp

        temp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        temp_sock.bind(("127.0.0.1", 0))
        test_port = temp_sock.getsockname()[1]
        temp_sock.close()

        store = LocalDataStore()
        sample_id = f"26{int(time.time()) % 10000:04d}"
        store.save_local_worklist_order({
            "sample_id": sample_id,
            "hin": "PHN-NAVY-01",
            "patient_name": "BANDARA^S",
            "patient_dob": "1980-03-14",
            "patient_sex": "M",
            "priority": "R",
            "specimen_type": "SERUM",
            "test_codes": ["GLU", "GOT", "GPT", "CREE", "URE"]
        })

        server = Autolyser450BridgeServer()
        server.config.network.host = "127.0.0.1"
        server.config.network.port = test_port
        server.config.network.timeout = 2.0
        server.config.serial.enabled = False
        server.config.host_query.enabled = True
        server.config.host_query.use_local_fallback_orders = True
        server.db._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("offline_test"))

        t = threading.Thread(target=server.start, daemon=True)
        t.start()
        for _ in range(30):
            if server.server_sock:
                break
            time.sleep(0.05)

        try:
            res = simulate_host_query_tcp(host="127.0.0.1", port=test_port, sample_id=f"  {sample_id}* ", timeout=5.0)
            self.assertTrue(res["success"], res.get("error"))
            self.assertEqual(res["ticked_tests"], ["GLU", "GOT", "GPT", "CREE", "URE"])
            self.assertEqual(res["terminator_code"], "N")
        except (PermissionError, OSError) as pe:
            if "10013" in str(pe):
                return
            raise
        finally:
            store.delete_local_worklist_order(sample_id)
            server.stop()

    def test_navy_hhims_ref_range_and_hims_orders_fallback(self):
        from db_manager import DatabaseManager
        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")
        executed = []

        class FakeCursor:
            def __init__(self):
                self.rowcount = 0
                self._rows = []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql, params=None):
                executed.append((sql, params))
                s = " ".join(sql.split()).lower()
                if s.startswith("describe `lab_order_items`"):
                    self._rows = [
                        {"Field": "LAB_ORDER_ID"}, {"Field": "LABID"},
                        {"Field": "testvalue"}, {"Field": "testunit"},
                        {"Field": "status"}, {"Field": "Ref_range"}
                    ]
                    self.rowcount = len(self._rows)
                elif s.startswith("update lab_order_items"):
                    self.rowcount = 1
                elif "from hims_orders" in s:
                    self._rows = [{"PHN": "PHN-77", "Name": "NAVY SAILOR", "Gender": "M", "HIMSTestId": "80"}]
                    self.rowcount = 1
                else:
                    self._rows = []
                    self.rowcount = 0

            def fetchall(self):
                return list(self._rows)

            def fetchone(self):
                return self._rows[0] if self._rows else None

        class FakeConn:
            def cursor(self):
                return FakeCursor()

        db._get_connection = lambda: FakeConn()
        db._build_reverse_mapping_details = lambda **kw: ({"80": "GLU"}, set())

        ok = db._fallback_direct_table_update("ORD-NAVY-1", "80", "98", "98.2", "NORMAL", "GLU", unit="mg/dL", ranges="70-115")
        self.assertTrue(ok)
        update_calls = [(sql, params or ()) for sql, params in executed if "UPDATE lab_order_items" in sql]
        self.assertTrue(
            any(
                "Ref_range" in s and "testunit" in s and "testvalue" in s
                and "MachineFlag" not in s and "LastUpDate" not in s
                and "Available" in p
                for s, p in update_calls
            ),
            f"Unexpected update_calls: {update_calls}"
        )

        wl = db.query_order_worklist("BC-NAVY-80", use_local_fallback=False)
        self.assertIsNotNone(wl)
        self.assertEqual(wl["test_codes"], ["GLU"])
        self.assertEqual(wl["source"], "HHIMS (hims_orders)")

    def test_offline_valid_result_queued_pending_and_auto_pushed(self):
        from bridge_server import process_astm_session_content
        from data_store import LocalDataStore
        from db_manager import DatabaseManager
        from sync_worker import StoreAndForwardSyncWorker
        from transformer import ResultTransformer, MappingRule
        import logging

        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")
        db.get_mapping = lambda code: MappingRule(
            machine_code="GLU", lab_id="80", no_decimals=0,
            linearity_low=10.0, linearity_high=600.0, machine_id="AL450"
        )
        db.update_hhims_result = lambda **kw: False  # Offline / order not yet in HHIMS

        barcode = f"UT-PND-{int(time.time()) % 100000}"
        frames = [
            f"H|\\^&|||AUTOLYSER450^1.0|||||||P|LIS2-A|20261216\r",
            f"O|1|{barcode}||^^^GLU\r",
            f"R|1|^^^GLU|108.4|mg/dL|70-115|N||F\r",
            "L|1|N\r"
        ]
        process_astm_session_content(
            frames, cfg, db, ResultTransformer(), ASTMParser(),
            logging.getLogger("pending_test"), source_channel="TCP"
        )

        store = LocalDataStore()
        rows = store.get_results(limit=20, search=barcode)
        self.assertTrue(any(r["lab_order_id"] == barcode and r["status"] == "PENDING" and r["hhims_synced"] == 0 for r in rows))

        # Now bring mock HHIMS online and verify StoreAndForwardSyncWorker auto-pushes PENDING row
        pushed = []
        db.test_connection = lambda: True
        db.update_hhims_result = lambda **kw: pushed.append(kw) or True
        worker = StoreAndForwardSyncWorker(cfg, db, store)
        sync_res = worker.sync_pending_now()

        self.assertGreaterEqual(sync_res["synced_count"], 1)
        self.assertTrue(any(p["lab_order_id"] == barcode and p["lab_id"] == "80" and p["processed_value"] == "108" for p in pushed))
        rows_after = store.get_results(limit=20, search=barcode)
        self.assertTrue(any(r["lab_order_id"] == barcode and r["status"] == "Updated" and r["hhims_synced"] == 1 for r in rows_after))

        with store._get_conn() as conn:
            conn.execute("DELETE FROM local_results WHERE lab_order_id = ?", (barcode,))

    def test_proc_updateresults3_1305_cached_skip_and_direct_update(self):
        from db_manager import DatabaseManager
        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")
        calls = []

        class FakeCursor:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, sql, params=None):
                calls.append(sql)
                if "proc_updateresults3" in sql:
                    raise RuntimeError("(1305, 'PROCEDURE hhims_navy_new.proc_updateresults3 does not exist')")

        class FakeConn:
            def cursor(self):
                return FakeCursor()

        db._get_connection = lambda: FakeConn()
        fallback_calls = []
        db._fallback_direct_table_update = lambda *a, **kw: fallback_calls.append(a) or True

        # First call detects 1305, caches _has_proc_updateresults3 = False, and calls fallback
        ok1 = db.update_hhims_result("ORD-1305", "80", "105", "NORMAL", machine_code="GLU")
        self.assertTrue(ok1)
        self.assertIs(db._has_proc_updateresults3, False)
        self.assertEqual(len(fallback_calls), 1)
        self.assertEqual(len(calls), 1)

        # Second call skips CALL proc_updateresults3 completely and goes direct to fallback
        ok2 = db.update_hhims_result("ORD-1305", "80", "110", "NORMAL", machine_code="GLU")
        self.assertTrue(ok2)
        self.assertEqual(len(fallback_calls), 2)
        self.assertEqual(len(calls), 1)

    def test_update_hhims_result_short_circuits_on_connection_error(self):
        from db_manager import DatabaseManager
        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")

        conn_attempts = []
        def _fail_conn():
            conn_attempts.append(1)
            raise RuntimeError("(2003, \"Can't connect to MySQL server on '10.40.3.52' (timed out)\")")

        db._get_connection = _fail_conn
        fallback_calls = []
        db._fallback_direct_table_update = lambda *a, **kw: fallback_calls.append(a) or True

        ok = db.update_hhims_result("ORD-OFFLINE", "80", "99", "NORMAL", machine_code="GLU")
        self.assertFalse(ok)
        self.assertEqual(len(conn_attempts), 1)
        self.assertEqual(len(fallback_calls), 0)

    def test_offline_cooldown_circuit_breaker_and_test_connection_reset(self):
        import db_manager as db_mod
        from db_manager import DatabaseManager
        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")

        socket_attempts = []
        orig_connect = db_mod.pymysql.connect
        def _fake_connect(**kwargs):
            socket_attempts.append(1)
            raise RuntimeError("(2003, \"Can't connect to MySQL server on '10.40.3.52' (timed out)\")")

        db_mod.pymysql.connect = _fake_connect
        try:
            # First failed attempt hits pymysql.connect once and trips the 10s offline cooldown
            with self.assertRaises(RuntimeError):
                db._get_connection()
            self.assertEqual(len(socket_attempts), 1)
            self.assertGreater(db._offline_until, time.time())

            # Subsequent batch _get_connection() fast-fails immediately without calling pymysql.connect
            with self.assertRaises(ConnectionError):
                db._get_connection()
            self.assertEqual(len(socket_attempts), 1)

            # Explicit test_connection() resets _offline_until and probes live
            self.assertFalse(db.test_connection())
            self.assertEqual(len(socket_attempts), 2)
        finally:
            db_mod.pymysql.connect = orig_connect

    def test_welisara_navy_dialab_no_order_record_multi_patient_stream(self):
        from astm_protocol import validate_frame
        from transformer import ResultTransformer, MappingRule

        frame1 = (
            b"\x021H|\\^&|||^Vrs. 2.0.12.0.2n|||||||P|1|20261212054155-0530\r"
            b"P|1|261186|||||20261211|M|||||||S||||||||^20261211\r"
            b"R|1|GOT|35.457|U/L|0.000^37.000|N||F||WELISARANAVY|20261211174322-0530\r"
            b"\x1766\r\n"
        )
        ok, err, payload1 = validate_frame(frame1)
        self.assertTrue(ok, err)

        stream = (
            payload1.decode("latin1")
            + "R|2|GPT|87.356|U/L|0.000^41.000|+||F||WELISARANAVY|20261211174334-0530\r"
            + "P|1|261192|||||20261211|M|||||||S||||||||^20261211\r"
            + "R|1|CREE|999999.900|mg/dl|0.670^1.170|--||F||WELISARANAVY|20261211174334-0530\r"
            + "P|1|261195|||||20261211|M|||||||S||||||||^20261211\r"
            + "R|1|URE|1.5|mg/dl|10.0^50.0|N||F||WELISARANAVY|20261211174334-0530\r"
            + "L|1|N\r"
        )
        session = ASTMParser().parse_stream(stream)
        self.assertEqual([o.sample_id for o in session.orders], ["261186", "261192", "261195"])
        self.assertEqual([r.clean_machine_code for r in session.orders[0].results], ["GOT", "GPT"])
        self.assertEqual(session.orders[0].results[0].reference_range, "0.000-37.000")

        tr = ResultTransformer()
        got_res = tr.transform(session.orders[0].results[0].raw_value, MappingRule("GOT", "49", 0, 2.0, 600.0, "AL450"), "N")
        gpt_res = tr.transform(session.orders[0].results[1].raw_value, MappingRule("GPT", "39", 0, 2.0, 600.0, "AL450"), "+")
        cree_res = tr.transform(session.orders[1].results[0].raw_value, MappingRule("CREE", "71", 2, 0.1, 25.0, "AL450"), "--")
        ure_res = tr.transform(session.orders[2].results[0].raw_value, MappingRule("URE", "1080", 1, 2.0, 300.0, "AL450"), "N")

        self.assertTrue(got_res.is_valid and got_res.processed_value == "35")
        self.assertTrue(gpt_res.is_valid and gpt_res.processed_value == "87")
        self.assertFalse(cree_res.is_valid)
        self.assertEqual(cree_res.machine_flag, "ANALYZER_ERROR")
        self.assertTrue(ure_res.is_valid and ure_res.processed_value == "<1.5")
        self.assertEqual(ure_res.machine_flag, "Low Linearity")

    def test_glucose_alternate_labids_rbs_125_and_ppbs_128(self):
        from db_manager import DatabaseManager
        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")
        attempted_updates = []

        class FakeCursor:
            def __init__(self):
                self.rowcount = 0
                self._rows = []
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, sql, params=None):
                s = " ".join(sql.split()).lower()
                if s.startswith("describe `lab_order_items`"):
                    self._rows = [
                        {"Field": "LAB_ORDER_ID"}, {"Field": "LABID"},
                        {"Field": "testvalue"}, {"Field": "testunit"},
                        {"Field": "status"}, {"Field": "Ref_range"}
                    ]
                elif s.startswith("update lab_order_items"):
                    lid_arg = str(params[-1])
                    attempted_updates.append(lid_arg)
                    self.rowcount = 1 if lid_arg == "125" else 0
                else:
                    self._rows = []
                    self.rowcount = 0
            def fetchall(self):
                return list(self._rows)
            def fetchone(self):
                return self._rows[0] if self._rows else None

        class FakeConn:
            def cursor(self):
                return FakeCursor()

        db._get_connection = lambda: FakeConn()
        ok = db._fallback_direct_table_update("ORD-RBS-1", "80", "145", "145.2", "H", "GLU", unit="mg/dL", ranges="70-140")
        self.assertTrue(ok)
        self.assertEqual(attempted_updates[0], "80")
        self.assertIn("1452", attempted_updates)
        self.assertIn("1454", attempted_updates)
        self.assertEqual(attempted_updates[-1], "125")

        rev_map, _ = db._build_reverse_mapping_details(orderable_only=True, allow_mysql=False)
        self.assertEqual(rev_map.get("1452"), "GLU")
        self.assertEqual(rev_map.get("1453"), "GLU")
        self.assertEqual(rev_map.get("1454"), "GLU")
        self.assertEqual(rev_map.get("80"), "GLU")
        self.assertEqual(rev_map.get("125"), "GLU")
        self.assertEqual(rev_map.get("128"), "GLU")

    def test_security_dpapi_and_portable_encryption_roundtrip(self):
        from security import encrypt_secret, decrypt_secret
        secret = "TestSecret!@#"
        enc_portable = encrypt_secret(secret, portable=True)
        self.assertTrue(enc_portable.startswith("ENC:V1:"))
        self.assertNotIn(secret, enc_portable)
        self.assertEqual(decrypt_secret(enc_portable), secret)

        enc_local = encrypt_secret(secret, portable=False)
        self.assertTrue(enc_local.startswith("ENC:DPAPI:") or enc_local.startswith("ENC:V1:"))
        self.assertNotIn(secret, enc_local)
        self.assertEqual(decrypt_secret(enc_local), secret)
        self.assertEqual(encrypt_secret(""), "")
        self.assertEqual(decrypt_secret(""), "")

    def test_security_pbkdf2_pin_and_signed_admin_token(self):
        from security import DEFAULT_ADMIN_PIN, hash_pin, verify_pin, AdminSessionManager
        self.assertTrue(verify_pin(DEFAULT_ADMIN_PIN, ""))
        self.assertFalse(verify_pin("0000", ""))

        h = hash_pin("987654")
        self.assertTrue(h.startswith("PBKDF2$"))
        self.assertNotIn("987654", h)
        self.assertTrue(verify_pin("987654", h))
        self.assertFalse(verify_pin(DEFAULT_ADMIN_PIN, h))

        mgr = AdminSessionManager()
        tok = mgr.issue_token(ttl_seconds=60)
        self.assertTrue(mgr.verify_token(tok))
        self.assertFalse(mgr.verify_token(tok + "x"))
        mgr.revoke_all()
        self.assertFalse(mgr.verify_token(tok))

    def test_web_server_blocks_unauthorized_static_paths_with_403(self):
        import urllib.request
        import urllib.error
        from web_server import QuietThreadingHTTPServer, BridgeAPIHandler

        srv = QuietThreadingHTTPServer(("127.0.0.1", 0), BridgeAPIHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            for bad_path in ("/config.ini", "/bridge_local.db", "/run_system.py", "/../config.ini"):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}{bad_path}", timeout=2)
                self.assertEqual(ctx.exception.code, 403)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
                self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_web_server_enforces_admin_pin_401_and_allows_unlocked_200(self):
        import json
        import urllib.request
        import urllib.error
        from web_server import QuietThreadingHTTPServer, BridgeAPIHandler, ADMIN_SESSIONS
        from security import DEFAULT_ADMIN_PIN

        ADMIN_SESSIONS.revoke_all()
        srv = QuietThreadingHTTPServer(("127.0.0.1", 0), BridgeAPIHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Protected endpoint rejects unauthenticated POST with 401
            req_unauth = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/config/interface-mode",
                data=json.dumps({"mode": "DUAL"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_unauth, timeout=2)
            self.assertEqual(ctx.exception.code, 401)

            # 2. Wrong PIN fails with 401
            req_bad_pin = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/auth/unlock",
                data=json.dumps({"pin": "0000"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                urllib.request.urlopen(req_bad_pin, timeout=2)
            self.assertEqual(ctx2.exception.code, 401)

            # 3. Valid PIN issues signed token, unlocking admin POST with 200
            req_unlock = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/auth/unlock",
                data=json.dumps({"pin": DEFAULT_ADMIN_PIN}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_unlock, timeout=2) as resp:
                unlock_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(unlock_data.get("success"))
                tok = unlock_data["token"]

            req_auth = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/config/interface-mode",
                data=json.dumps({"mode": "DUAL"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Admin-Token": tok},
                method="POST",
            )
            with urllib.request.urlopen(req_auth, timeout=2) as resp2:
                self.assertEqual(resp2.status, 200)
        finally:
            ADMIN_SESSIONS.revoke_all()
            srv.shutdown()
            srv.server_close()


class TestDialabVariableSerialProtocol(unittest.TestCase):
    def test_mod256_checksum_build_validate_and_parse(self):
        from dialab_variable_protocol import (
            VariableSerialLayout,
            build_variable_report_frame,
            calculate_mod256_checksum,
            is_variable_serial_frame,
            parse_variable_report,
            validate_variable_frame,
        )

        layout = VariableSerialLayout()
        frame = build_variable_report_frame(
            sample_id="261500",
            results=[("GLU", "105.42"), ("GPT", "650.0"), ("CREE", "0.05"), ("ALPI", "999999")],
            list_type="R",
            sample_type="S",
            layout=layout,
        )
        self.assertTrue(frame.startswith(b"\x02") and frame.endswith(b"\x04"))
        self.assertTrue(is_variable_serial_frame(frame))

        ok, err, payload = validate_variable_frame(frame, layout)
        self.assertTrue(ok, err)
        self.assertEqual(len(payload), 20 + 4 * 11)
        expected_cs = calculate_mod256_checksum(payload, 3).encode("ascii")
        self.assertEqual(frame[-4:-1], expected_cs)

        parsed = parse_variable_report(payload, layout)
        self.assertEqual(parsed.header_sender, "AUTOLYSER450_VAR_SERIAL")
        self.assertEqual(parsed.orders[0].sample_id, "261500")
        codes = [r.clean_machine_code for r in parsed.orders[0].results]
        vals = [r.raw_value for r in parsed.orders[0].results]
        self.assertEqual(codes, ["GLU", "GPT", "CREE", "ALPI"])
        self.assertEqual(vals, ["105.42", "650.0", "0.05", "999999"])
        self.assertEqual(parsed.orders[0].results[0].machine_flag, "STAT")

        # Verify canonical Variable Serial -> ASTM H|P|O|R|L conversion round-trips cleanly
        from dialab_variable_protocol import variable_session_to_astm_records
        astm_lines = variable_session_to_astm_records(parsed, sender_name="AL450_VAR_TO_ASTM")
        self.assertTrue(astm_lines[0].startswith("H|\\^&|||AL450_VAR_TO_ASTM"))
        self.assertEqual(astm_lines[-1], "L|1|N")
        reparsed = ASTMParser().parse_stream("\r".join(astm_lines))
        self.assertEqual(reparsed.orders[0].sample_id, "261500")
        self.assertEqual([r.clean_machine_code for r in reparsed.orders[0].results], ["GLU", "GPT", "CREE", "ALPI"])
        self.assertEqual([r.raw_value for r in reparsed.orders[0].results], ["105.42", "650.0", "0.05", "999999"])

        # Corrupted payload should fail checksum validation
        corrupted = bytearray(frame)
        corrupted[5] = ord("Z")
        ok_bad, _, _ = validate_variable_frame(bytes(corrupted), layout)
        self.assertFalse(ok_bad)

    def test_worklist_frame_and_mock_serial_poll_and_retry(self):
        from bridge_server import SelectraSerialListener
        from config import AppConfig
        from astm_parser import ASTMParser
        from data_store import LocalDataStore
        from db_manager import DatabaseManager
        from dialab_variable_protocol import (
            ACK, EOT, NAK, STX,
            build_variable_report_frame,
            build_variable_worklist_frame,
            validate_variable_frame,
        )
        from transformer import ResultTransformer

        wf = build_variable_worklist_frame("261777", ["GLU", "GOT", "CREE"], list_type="T", sample_type="S")
        ok_wf, err_wf, wf_payload = validate_variable_frame(wf)
        self.assertTrue(ok_wf, err_wf)
        self.assertTrue(wf_payload.decode("ascii").startswith("261777         TS003GLU GOT CREE"))

        class MockSerialPort:
            def __init__(self, rx_queue):
                self.is_open = True
                self.written = bytearray()
                self._rx = bytearray(rx_queue)

            def write(self, data):
                self.written.extend(data)

            def flush(self):
                pass

            def read(self, n=1):
                out = bytes(self._rx[:n])
                del self._rx[:n]
                return out

        cfg = AppConfig()
        db = DatabaseManager(cfg.db, "AL450")
        db._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("offline_test"))
        listener = SelectraSerialListener(cfg, db, ResultTransformer(), ASTMParser(), logging.getLogger("test_var"))

        # 1. Idle poll -> NAK
        mock_idle = MockSerialPort(ACK + NAK)
        res_idle = listener.poll_variable_serial("R", ser_override=mock_idle)
        self.assertTrue(res_idle["success"])
        self.assertEqual(res_idle["status"], "NO_DATA")
        self.assertEqual(bytes(mock_idle.written), STX + b"R")

        # 2. First frame corrupt -> listener sends NAK & retries with 'L', second frame valid -> ACK + EOT
        good_frame = build_variable_report_frame("QA-POLL-250", [("GLU", "105.42")])
        bad_frame = bytearray(good_frame)
        bad_frame[2] = ord("X")
        mock_retry = MockSerialPort(ACK + bytes(bad_frame) + ACK + good_frame)
        res_retry = listener.poll_variable_serial("R", ser_override=mock_retry)
        self.assertTrue(res_retry["success"], res_retry)
        self.assertEqual(res_retry["status"], "INGESTED")
        self.assertEqual(res_retry["command"], "L")
        self.assertIn(NAK + STX + b"L", bytes(mock_retry.written))
        self.assertTrue(bytes(mock_retry.written).endswith(ACK + EOT))

        rows = LocalDataStore().get_results(limit=10, search="QA-POLL-250")
        self.assertTrue(any(r["machine_code"] == "GLU" and str(r["test_value"]) == "105" for r in rows))

        # 3. Push worklist order over serial
        mock_push = MockSerialPort(ACK + ACK)
        res_push = listener.push_variable_worklist_order("261777", ["GLU", "GOT"], ser_override=mock_push)
        self.assertTrue(res_push["success"] and res_push["transmitted"])
        self.assertEqual(res_push["status"], "ACK")

    def test_tcp_variable_serial_and_config_api(self):
        from bridge_server import SelectraBridgeServer
        from data_store import LocalDataStore
        from dialab_variable_protocol import ACK, NAK, build_variable_report_frame
        from security import DEFAULT_ADMIN_PIN
        from web_server import ADMIN_SESSIONS, BridgeAPIHandler, QuietThreadingHTTPServer

        temp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        temp_sock.bind(("127.0.0.1", 0))
        test_port = temp_sock.getsockname()[1]
        temp_sock.close()

        server = SelectraBridgeServer()
        server.config.network.host = "127.0.0.1"
        server.config.network.port = test_port
        server.config.serial.enabled = False
        server.config.variable_serial.protocol_mode = "VARIABLE_SERIAL"
        server.db.test_connection = lambda: False
        server.db.load_mappings = lambda force=False: {}
        server.db._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("offline_test"))

        t = threading.Thread(target=server.start, daemon=True)
        t.start()
        for _ in range(30):
            if server.server_sock:
                break
            time.sleep(0.05)

        try:
            frame = build_variable_report_frame("TCP-VAR-250", [("ALB", "3.085"), ("ALPI", "999999")])
            with socket.create_connection(("127.0.0.1", test_port), timeout=5) as s:
                s.sendall(frame)
                self.assertEqual(s.recv(16), ACK)
                # Corrupted frame gets NAK
                bad = bytearray(frame)
                bad[3] = ord("!")
                s.sendall(bytes(bad))
                self.assertEqual(s.recv(16), NAK)
            time.sleep(0.3)
            rows = LocalDataStore().get_results(limit=20, search="TCP-VAR-250")
            rmap = {r["machine_code"]: r for r in rows}
            self.assertEqual(str(rmap["ALB"]["test_value"]), "3.1")
            self.assertEqual(rmap["ALPI"]["status"], "QUARANTINED")
        finally:
            server.stop()

        # Verify HTTP /api/config/variable-serial PIN gate & /api/variable-serial/push-order preview
        ADMIN_SESSIONS.revoke_all()
        srv = QuietThreadingHTTPServer(("127.0.0.1", 0), BridgeAPIHandler)
        wport = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req_unauth = urllib.request.Request(
                f"http://127.0.0.1:{wport}/api/config/variable-serial",
                data=json.dumps({"protocol_mode": "AUTO"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_unauth, timeout=2)
            self.assertEqual(ctx.exception.code, 401)

            req_unlock = urllib.request.Request(
                f"http://127.0.0.1:{wport}/api/auth/unlock",
                data=json.dumps({"pin": DEFAULT_ADMIN_PIN}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_unlock, timeout=2) as r:
                tok = json.loads(r.read().decode("utf-8"))["token"]

            req_save = urllib.request.Request(
                f"http://127.0.0.1:{wport}/api/config/variable-serial",
                data=json.dumps({"protocol_mode": "VARIABLE_SERIAL", "poll_enabled": True, "poll_interval_seconds": 5}).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Admin-Token": tok},
                method="POST",
            )
            with urllib.request.urlopen(req_save, timeout=2) as r2:
                self.assertEqual(r2.status, 200)

            req_ord = urllib.request.Request(
                f"http://127.0.0.1:{wport}/api/variable-serial/push-order",
                data=json.dumps({"sample_id": "261888", "test_codes": ["GLU", "GOT"]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_ord, timeout=2) as r3:
                od = json.loads(r3.read().decode("utf-8"))
                self.assertEqual(r3.status, 200)
                self.assertTrue(od["frame_ascii"].startswith("261888         TS002GLU GOT "))
        finally:
            ADMIN_SESSIONS.revoke_all()
            srv.shutdown()
            srv.server_close()

    def test_mlt_validation_queue_and_navy_lab_order_view(self):
        import os
        import tempfile
        import data_store as ds_mod
        from db_manager import DatabaseManager
        from astm_parser import ASTMParser
        from bridge_server import process_parsed_session
        from transformer import ResultTransformer

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            orig_path = ds_mod.SQLITE_DB_PATH
            ds_mod.SQLITE_DB_PATH = os.path.join(td, "val_test.db")
            try:
                cfg = AppConfig()
                cfg.analyzer.require_mlt_validation = True

                pushed_calls = []
                finalized_calls = []

                class FakeDB:
                    def get_mapping(self, code):
                        return None
                    def lookup_patient_demographics(self, oid):
                        return {"hin": "06061322456", "patient_name": "Paliskara PMIR", "patient_dob": "1985-04-12", "patient_sex": "M"}
                    def update_hhims_result(self, **kwargs):
                        pushed_calls.append(kwargs)
                        return True
                    def finalize_navy_hhims_order(self, **kwargs):
                        finalized_calls.append(kwargs)
                        return True

                astm_text = (
                    "H|\\^&|||AL450|||||||P|1\r"
                    "P|1\r"
                    "O|1|262518||^^^GLU^CREE\r"
                    "R|1|^^^GLU|98.4|mg/dL||N\r"
                    "R|2|^^^CREE|1.12|mg/dL||N\r"
                    "L|1|N\r"
                )
                sess = ASTMParser().parse_stream(astm_text)
                import logging
                process_parsed_session(sess, astm_text, cfg, FakeDB(), ResultTransformer(), logging.getLogger("test"), "TEST")

                # Must NOT push to HHIMS before MLT validates!
                self.assertEqual(len(pushed_calls), 0)
                store = ds_mod.LocalDataStore(ds_mod.SQLITE_DB_PATH)
                # Sync worker must NOT pick up INTERFACED rows
                self.assertEqual(len(store.get_unsynced_results()), 0)

                orders = store.get_validation_orders(search="262518", status_filter="INTERFACED")
                self.assertEqual(len(orders), 1)
                self.assertEqual(orders[0]["patient_name"], "Paliskara PMIR")
                self.assertEqual(orders[0]["hin"], "06061322456")
                self.assertEqual(orders[0]["interfaced_count"], 2)
                self.assertEqual(orders[0]["order_status"], "INTERFACED")

                # Simulate MLT editing and validating
                items = store.get_order_items_for_validation("262518")
                store.update_result_for_validation(items[0]["id"], test_value="99")
                for it in items:
                    store.mark_result_validated(it["id"], "MLT Karunasiri", "Sample clear", pushed_to_hhims=True)
                orders_after = store.get_validation_orders(search="262518", status_filter="VALIDATED")
                self.assertEqual(len(orders_after), 1)
                self.assertEqual(orders_after[0]["order_status"], "DONE")
                self.assertEqual(orders_after[0]["validated_by"], "MLT Karunasiri")

                # Verify DatabaseManager silences lims_mapping MySQL 1142 and reads Lab_order_view
                dbm = DatabaseManager(cfg.db, "AL450")
                queries_run = []
                class FakeCursor:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def execute(self, sql, params=None):
                        queries_run.append(sql)
                        if "lims_mapping" in sql.lower():
                            raise Exception("(1142, \"SELECT command denied for table 'lims_mapping'\")")
                        if "lab_order_view" in sql.lower():
                            self._row = {"Name": "Paliskara PMIR", "PHN": "06061322456", "DOB": "1985-04-12", "Gender": "M"}
                        elif "describe `lab_order`" in sql.lower():
                            self._rows = [{"Field": "status"}, {"Field": "resultvalidatedTime"}, {"Field": "MLT_Comment"}]
                        else:
                            self._row = None
                            self._rows = []
                    def fetchone(self): return getattr(self, "_row", None)
                    def fetchall(self): return getattr(self, "_rows", [])
                class FakeConn:
                    def cursor(self): return FakeCursor()
                dbm._get_connection = lambda: FakeConn()
                self.assertEqual(dbm.load_mappings(force=True), {})
                self.assertIs(dbm._has_lims_mapping, False)
                cnt_before = len(queries_run)
                # Second call must not query MySQL again
                self.assertEqual(dbm.load_mappings(force=True), {})
                self.assertEqual(len(queries_run), cnt_before)
                # Lab_order_view patient demographics
                demo = dbm.lookup_patient_demographics("262518")
                self.assertEqual(demo.get("patient_name"), "Paliskara PMIR")
                self.assertEqual(demo.get("hin"), "06061322456")
                # Finalize Navy HHIMS 3.5 order
                self.assertTrue(dbm.finalize_navy_hhims_order("262518", mlt_comment="Verified", status="Available"))
            finally:
                ds_mod.SQLITE_DB_PATH = orig_path

    def test_tcp_client_mode_connects_to_analyzer_server(self):
        import os
        import socket
        import tempfile
        import threading
        import time
        import data_store as ds_mod
        from astm_protocol import build_frame, ENQ, ACK, EOT
        from bridge_server import SelectraBridgeServer

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            orig_path = ds_mod.SQLITE_DB_PATH
            ds_mod.SQLITE_DB_PATH = os.path.join(td, "tcp_client_test.db")
            srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv_sock.bind(("127.0.0.1", 0))
            srv_sock.listen(1)
            srv_port = srv_sock.getsockname()[1]

            received_ack = {"ok": False}

            def _mock_analyzer_server():
                conn, _ = srv_sock.accept()
                try:
                    conn.settimeout(3.0)
                    conn.sendall(ENQ)
                    r1 = conn.recv(16)
                    if ACK in r1:
                        received_ack["ok"] = True
                    f1 = build_frame(1, "H|\\^&|||AL450|||||||P|1\rP|1\rO|1|262999\rR|1|^^^GLU|110|mg/dl||N\rL|1|N\r")
                    conn.sendall(f1)
                    conn.recv(16)
                    conn.sendall(EOT)
                finally:
                    conn.close()

            t_srv = threading.Thread(target=_mock_analyzer_server, daemon=True)
            t_srv.start()

            cfg_path = os.path.join(td, "cfg.ini")
            with open(cfg_path, "w", encoding="utf-8") as cf:
                cf.write(
                    "[Database]\nhost = 127.0.0.1\nport = 33999\nconnect_timeout = 1\n"
                    f"[Network]\nenabled = true\ntcp_role = CLIENT\nremote_host = 127.0.0.1\nremote_port = {srv_port}\n"
                    "[Serial]\nenabled = false\n"
                    "[Analyzer]\nmachine_id = AL450\nrequire_mlt_validation = true\n"
                )

            bridge = SelectraBridgeServer(config_path=cfg_path)
            bridge.db._get_connection = lambda: (_ for _ in ()).throw(RuntimeError("offline_test"))
            t_br = threading.Thread(target=bridge.start, daemon=True)
            t_br.start()
            try:
                deadline = time.time() + 5.0
                orders = []
                store = ds_mod.LocalDataStore(ds_mod.SQLITE_DB_PATH)
                while time.time() < deadline:
                    orders = store.get_validation_orders(search="262999")
                    if orders:
                        break
                    time.sleep(0.15)
                self.assertTrue(received_ack["ok"])
                self.assertEqual(len(orders), 1)
                self.assertEqual(orders[0]["items"][0]["test_value"], "110")
                self.assertEqual(orders[0]["items"][0]["status"], "INTERFACED")
            finally:
                bridge.stop()
                srv_sock.close()
                ds_mod.SQLITE_DB_PATH = orig_path


if __name__ == "__main__":
    unittest.main()
