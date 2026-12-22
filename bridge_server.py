"""
Dialab Autolyser 450 to HHIMS Integration Middleware Server
Navy Hospital HHIMS Middleware Integration Specification
Primary RS-232 Serial COM Port & Secondary TCP/IP Network Socket Integration.
"""

import sys
import os
import time
import socket
import logging
import threading
from logging.handlers import RotatingFileHandler
from typing import Optional, List, Dict, Any, Tuple

import serial
import serial.tools.list_ports

from config import AppConfig
from data_store import LocalDataStore
from sync_worker import StoreAndForwardSyncWorker
from astm_protocol import (
    ENQ, ACK, NAK, EOT, STX, ETX, ETB, CR, LF, CRLF,
    validate_frame
)
from astm_parser import ASTMParser, ASTMSessionData
from dialab_variable_protocol import (
    VariableSerialLayout,
    build_variable_command_frame,
    build_variable_worklist_frame,
    is_variable_serial_frame,
    parse_variable_report,
    validate_variable_frame,
    variable_session_to_astm_records,
)
from transformer import ResultTransformer, MappingRule
from db_manager import DatabaseManager


def setup_logger(config: AppConfig) -> logging.Logger:
    """Configures console and rotating file logging."""
    logger = logging.getLogger("selectra_bridge")
    logger.setLevel(getattr(logging, config.log.log_level.upper(), logging.INFO))
    logger.handlers.clear()

    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)-8s] [%(threadName)-16s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    # Console
    if getattr(config.log, "console_logging", True):
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(formatter)
        logger.addHandler(ch)


    # File logging with safe fallback
    try:
        log_file = config.log.log_file
        if not os.path.isabs(log_file):
            app_dir = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else os.path.abspath(".")
            log_file = os.path.join(app_dir, log_file)

        log_dir = os.path.dirname(log_file)
        if log_dir and not os.path.exists(log_dir):
            try:
                os.makedirs(log_dir, exist_ok=True)
            except Exception as me:
                logger.warning(f"Could not create log directory '{log_dir}': {me}")

        fh = RotatingFileHandler(
            log_file,
            maxBytes=config.log.max_bytes,
            backupCount=config.log.backup_count,
            encoding="utf-8"
        )
        fh.setFormatter(formatter)
        logger.addHandler(fh)
    except Exception as fe:
        try:
            import tempfile
            fallback_log = os.path.join(tempfile.gettempdir(), "autolyser450_navy.log")
            fh = RotatingFileHandler(fallback_log, maxBytes=1048576, backupCount=2, encoding="utf-8")
            fh.setFormatter(formatter)
            logger.addHandler(fh)
        except Exception:
            pass
        logger.warning(f"Using fallback logger due to: {fe}")

    return logger


def _get_variable_layout(config: AppConfig) -> VariableSerialLayout:
    vs = getattr(config, "variable_serial", None)
    if not vs:
        return VariableSerialLayout()
    return VariableSerialLayout(
        patient_code_len=int(getattr(vs, "patient_code_len", 15)),
        list_type_len=int(getattr(vs, "list_type_len", 1)),
        sample_type_len=int(getattr(vs, "sample_type_len", 1)),
        report_count_len=int(getattr(vs, "report_count_len", 3)),
        test_code_len=int(getattr(vs, "test_code_len", 4)),
        result_value_len=int(getattr(vs, "result_value_len", 7)),
        flag_len=int(getattr(vs, "flag_len", 0)),
        checksum_len=int(getattr(vs, "checksum_len", 3)),
    )


def process_variable_frame(
    frame_bytes: bytes,
    config: AppConfig,
    db: DatabaseManager,
    transformer: ResultTransformer,
    logger: logging.Logger,
    source_channel: str,
    client_ip: str = "",
) -> Tuple[bool, str, int]:
    """
    Validates, logs, parses, and ingests a Dialab Variable Serial STX...EOT frame.
    Returns (is_valid, status_detail, order_count).
    """
    layout = _get_variable_layout(config)
    store = LocalDataStore()
    is_valid, err_msg, payload_bytes = validate_variable_frame(frame_bytes, layout)
    decoded_var = payload_bytes.decode("latin1", errors="replace") if payload_bytes else ""
    if not is_valid:
        logger.warning(f"[{source_channel}] Variable Serial frame invalid: {err_msg}")
        store.log_astm_event("IN", "FRAME_CORRUPT", err_msg, checksum_status="ERROR", client_ip=client_ip)
        return False, err_msg, 0

    store.log_astm_event("IN", "VAR_SERIAL_FRAME", decoded_var.strip(), checksum_status="OK", client_ip=client_ip)
    session_data = parse_variable_report(payload_bytes, layout)
    astm_records = variable_session_to_astm_records(
        session_data, sender_name=f"{config.analyzer.machine_id}_VAR_TO_ASTM"
    )
    astm_stream_text = "\r".join(astm_records)
    store.log_astm_event("IN", "VAR_TO_ASTM", astm_stream_text, checksum_status="OK", client_ip=client_ip)
    process_parsed_session(
        session_data=session_data,
        raw_preview_str=astm_stream_text[:300],
        config=config,
        db=db,
        transformer=transformer,
        logger=logger,
        source_channel=source_channel,
    )
    res_count = sum(len(o.results) for o in session_data.orders)
    return True, f"Processed {res_count} result(s) for {session_data.orders[0].sample_id if session_data.orders else 'UNKNOWN'}", res_count


def process_astm_session_content(
    session_raw_content: List[str],
    config: AppConfig,
    db: DatabaseManager,
    transformer: ResultTransformer,
    parser: ASTMParser,
    logger: logging.Logger,
    source_channel: str = "SERIAL"
):
    """
    Parses accumulated ASTM stream and executes database updates according to Navy Hospital HHIMS specification.
    Shared by both Serial and TCP session handlers.
    """
    if not session_raw_content:
        logger.warning(f"[{source_channel}] No data frames accumulated in this session.")
        return

    combined_text = "".join(session_raw_content)
    logger.info(f"--- [{source_channel}] Processing ASTM Transmission ({len(session_raw_content)} frames, {len(combined_text)} bytes) ---")

    # Parse ASTM Records
    session_data: ASTMSessionData = parser.parse_stream(combined_text)
    process_parsed_session(
        session_data=session_data,
        raw_preview_str=combined_text[:300],
        config=config,
        db=db,
        transformer=transformer,
        logger=logger,
        source_channel=source_channel,
    )


def process_parsed_session(
    session_data: ASTMSessionData,
    raw_preview_str: str,
    config: AppConfig,
    db: DatabaseManager,
    transformer: ResultTransformer,
    logger: logging.Logger,
    source_channel: str = "SERIAL"
):
    """
    Processes parsed analyzer orders (from ASTM E1394 or Dialab Variable Serial Protocol)
    through mapping resolution, rounding, linearity, quarantine, SQLite caching, and HHIMS sync.
    """
    combined_text = raw_preview_str or ""

    if not session_data.orders:
        logger.debug(f"[{source_channel}] No order/specimen records found in stream (logged to traffic history).")
        return

    store = LocalDataStore()

    for order in session_data.orders:
        lab_order_id = order.sample_id  # Specimen ID / Barcode from 'O' Record, Field 3
        p_hin = str(order.patient_id or "").strip()
        p_name = str(order.patient_name or "").strip()
        if lab_order_id and (not p_name or not p_hin) and hasattr(db, "lookup_patient_demographics"):
            try:
                demo = db.lookup_patient_demographics(lab_order_id) or {}
                p_hin = p_hin or str(demo.get("hin") or "").strip()
                p_name = p_name or str(demo.get("patient_name") or "").strip()
            except Exception:
                pass
        logger.info(f"[{source_channel}] Processing LAB_ORDER_ID (Specimen ID): '{lab_order_id}' (HIN: '{p_hin}', Patient: '{p_name}')")

        local_maps_cache = {m["machine_code"]: m for m in store.get_mappings()}
        require_validation = bool(getattr(config.analyzer, "require_mlt_validation", False))

        for result in order.results:
            m_code = result.clean_machine_code  # MachineCode from 'R' Record, Field 3
            raw_val = result.raw_value          # RawValue from 'R' Record, Field 4
            raw_flag = result.machine_flag      # MachineFlag from 'R' Record, Field 7

            # 1. Validate if there is valid barcode and test result data
            has_valid_barcode = bool(lab_order_id and lab_order_id.strip() and lab_order_id.strip().upper() not in ("UNKNOWN_ORDER", "NONE", "NULL"))
            has_valid_value = bool(raw_val and raw_val.strip() and raw_val.strip().upper() not in ("NONE", "NULL", "EMPTY", "N/A"))

            # 2. Database Mapping Query
            rule = db.get_mapping(m_code) if m_code else None
            lm = local_maps_cache.get(m_code) if m_code else None
            if rule is None and lm:
                rule = MappingRule(
                    machine_code=m_code,
                    lab_id=lm["lab_id"],
                    no_decimals=lm["no_decimals"],
                    linearity_low=lm["linearity_low"],
                    linearity_high=lm["linearity_high"],
                    machine_id=config.analyzer.machine_id,
                    active=1
                )
            friendly_test_name = (lm.get("test_name") if lm else "") or m_code or "UNKNOWN"
            default_unit = result.units or (lm.get("unit") if lm else "") or ""

            # 3. IF NO VALID DATA (missing barcode, empty value, or unmapped test code):
            # REFUSE IT: Do NOT send any message to HHIMS! Log in our middleware!
            if not has_valid_barcode or not has_valid_value or rule is None:
                refusal_reason = (
                    "Missing Barcode/Order ID" if not has_valid_barcode
                    else ("No Result Data (Empty Reading)" if not has_valid_value
                    else f"Unmapped Test Code '{m_code}'")
                )
                logger.warning(
                    f"[{source_channel}] [REFUSED] Order='{lab_order_id}', Code='{m_code}' -> {refusal_reason}. "
                    f"Refused: Not sending to HHIMS. Logged in middleware."
                )

                # Store refused record in local middleware buffer
                store.save_result({
                    "lab_order_id": lab_order_id or "NO_BARCODE",
                    "hin": p_hin,
                    "patient_name": p_name,
                    "machine_code": m_code,
                    "lab_id": rule.lab_id if rule else (m_code or "UNMAPPED"),
                    "test_name": friendly_test_name,
                    "raw_value": raw_val,
                    "test_value": raw_val,
                    "numeric_value": None,
                    "no_decimals": rule.no_decimals if rule else 2,
                    "unit": default_unit,
                    "reference_range": result.reference_range or "",
                    "machine_flag": raw_flag or "REFUSED",
                    "status": "REFUSED",
                    "hhims_synced": 0,
                    "error_message": f"Refused: {refusal_reason}",
                    "raw_astm_frame": combined_text[:300]
                })
                continue

            # 4. OTHERWISE (o/w): Valid barcode, valid data, and test code mapped!
            # Transform and check for Dialab overflow/error sentinel before pushing to HHIMS
            transformed = transformer.transform(
                raw_value=raw_val,
                rule=rule,
                parsed_machine_flag=raw_flag
            )
            if not transformed.is_valid:
                logger.warning(
                    f"[{source_channel}] [QUARANTINED] Order='{lab_order_id}', Code='{m_code}', "
                    f"Raw='{raw_val}' -> {transformed.message}. Not sending to HHIMS."
                )
                store.save_result({
                    "lab_order_id": lab_order_id,
                    "hin": p_hin,
                    "patient_name": p_name,
                    "machine_code": m_code,
                    "lab_id": rule.lab_id,
                    "test_name": friendly_test_name,
                    "raw_value": raw_val,
                    "test_value": transformed.processed_value,
                    "numeric_value": None,
                    "no_decimals": rule.no_decimals,
                    "unit": default_unit,
                    "reference_range": result.reference_range or "",
                    "machine_flag": transformed.machine_flag,
                    "status": "QUARANTINED",
                    "hhims_synced": 0,
                    "error_message": transformed.message,
                    "raw_astm_frame": combined_text[:300]
                })
                continue

            target_lab_id = rule.lab_id
            final_value = transformed.processed_value
            final_flag = transformed.machine_flag
            numeric_val = transformed.numeric_value
            decimals = rule.no_decimals

            if require_validation:
                # Navy HHIMS 3.5 MLT Validation Mode: hold as INTERFACED for MLT preview & validation
                store.save_result({
                    "lab_order_id": lab_order_id,
                    "hin": p_hin,
                    "patient_name": p_name,
                    "machine_code": m_code,
                    "lab_id": target_lab_id,
                    "test_name": friendly_test_name,
                    "raw_value": raw_val,
                    "test_value": final_value,
                    "numeric_value": numeric_val,
                    "no_decimals": decimals,
                    "unit": default_unit,
                    "reference_range": result.reference_range or "",
                    "machine_flag": final_flag,
                    "status": "INTERFACED",
                    "hhims_synced": 0,
                    "error_message": "Interfaced — awaiting MLT preview & validation",
                    "raw_astm_frame": combined_text[:300]
                })
                logger.info(
                    f"[{source_channel}] [INTERFACED - AWAITING MLT VALIDATION] LAB_ORDER_ID: '{lab_order_id}' | "
                    f"{m_code} -> LABID: '{target_lab_id}' | Value: '{final_value}' | Flag: '{final_flag}'"
                )
                continue

            # Direct Auto-Push Mode: Push data directly to HHIMS
            db_success = db.update_hhims_result(
                lab_order_id=lab_order_id,
                lab_id=target_lab_id,
                processed_value=final_value,
                machine_flag=final_flag,
                raw_value=raw_val,
                machine_code=m_code,
                unit=default_unit,
                ranges=result.reference_range or ""
            )

            # 5. ALL HAVE TO LOG IN OUR MIDDLEWARE
            # Queue valid, mapped, non-quarantined results as PENDING so StoreAndForwardSyncWorker auto-pushes them
            record_status = "Updated" if db_success else "PENDING"
            error_msg = "" if db_success else "Queued for auto-push to Navy HHIMS (offline or order not yet created)"
            store.save_result({
                "lab_order_id": lab_order_id,
                "hin": p_hin,
                "patient_name": p_name,
                "machine_code": m_code,
                "lab_id": target_lab_id,
                "test_name": friendly_test_name,
                "raw_value": raw_val,
                "test_value": final_value,
                "numeric_value": numeric_val,
                "no_decimals": decimals,
                "unit": default_unit,
                "reference_range": result.reference_range or "",
                "machine_flag": final_flag,
                "status": record_status,
                "hhims_synced": 1 if db_success else 0,
                "error_message": error_msg,
                "raw_astm_frame": combined_text[:300]
            })

            if db_success:
                logger.info(
                    f"[{source_channel}] [HHIMS COMMITTED] LAB_ORDER_ID: '{lab_order_id}' | {m_code} -> LABID: '{target_lab_id}' | "
                    f"Raw: '{raw_val}' -> TestValue: '{final_value}' | Flag: '{final_flag}' | Status: 'Updated'"
                )
            else:
                logger.warning(
                    f"[{source_channel}] [HHIMS QUEUED] LAB_ORDER_ID: '{lab_order_id}' | LABID: '{target_lab_id}' | "
                    f"Queued as PENDING in local buffer for automatic Navy HHIMS push."
                )

    logger.info(f"--- [{source_channel}] ASTM Transmission Processing Completed ---\n")


class SelectraSessionHandler:
    """
    Handles a TCP connection session from Dialab Autolyser 450.
    """

    def __init__(
        self,
        client_sock: socket.socket,
        client_addr: tuple,
        config: AppConfig,
        db_manager: DatabaseManager,
        transformer: ResultTransformer,
        parser: ASTMParser,
        logger: logging.Logger
    ):
        self.sock = client_sock
        self.addr = client_addr
        self.config = config
        self.db = db_manager
        self.transformer = transformer
        self.parser = parser
        self.logger = logger
        self.buffer = bytearray()
        self.session_raw_content = []

    def handle(self):
        client_info = f"{self.addr[0]}:{self.addr[1]}"
        self.logger.info(f"[TCP] Dialab Autolyser 450 connected from {client_info}")
        self.sock.settimeout(self.config.network.timeout)
        
        try:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except Exception:
            pass

        store = LocalDataStore()
        store.log_connectivity_event("TCP", "CONNECTED", "SUCCESS", "Dialab Autolyser 450 TCP connection established", client_info=client_info)

        in_session = False
        frame_retries = 0

        try:
            while True:
                try:
                    data = self.sock.recv(self.config.network.buffer_size)
                except socket.timeout:
                    if in_session and self.session_raw_content:
                        self.logger.info(f"[TCP] Socket timeout waiting for EOT. Processing accumulated {len(self.session_raw_content)} frames automatically...")
                        self.handle_transmission()
                        self.session_raw_content.clear()
                        in_session = False
                        self.buffer.clear()
                    continue

                if not data:
                    self.logger.info(f"[TCP] Connection closed by analyzer ({self.addr})")
                    store.log_connectivity_event("TCP", "DISCONNECTED", "INFO", "Connection closed by analyzer", client_info=client_info)
                    break

                # Raw byte logging for full transparency in ASTM Protocol Inspector & logs
                raw_preview = data[:200].decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n")
                self.logger.info(f"[TCP] << RECV {len(data)} bytes: {raw_preview} (Hex: {data[:30].hex()})")
                try:
                    store.log_astm_event("IN", "RAW_INCOMING", raw_preview, raw_hex=data[:60].hex(), client_ip=self.addr[0])
                except Exception as log_err:
                    self.logger.warning(f"[TCP] Non-critical error logging raw ASTM traffic: {log_err}")

                self.buffer.extend(data)

                # Process buffer stream
                while self.buffer:
                    # 1. ENQ Handshake
                    if self.buffer[0:1] == ENQ:
                        self.logger.info("[TCP] << Received <ENQ> (Session Request from Dialab Autolyser 450)")
                        self.buffer.pop(0)
                        if self.session_raw_content:
                            self.logger.warning(
                                f"[TCP] Mid-frame <ENQ> reset detected; discarding {len(self.session_raw_content)} stale buffered frame(s)."
                            )
                            self.session_raw_content.clear()
                        in_session = True
                        frame_retries = 0
                        
                        store.log_astm_event("IN", "ENQ", "<ENQ>", client_ip=self.addr[0])
                        store.log_connectivity_event("TCP", "HANDSHAKE", "INFO", "Received <ENQ> session start request", client_info=client_info)

                        time.sleep(0.01)
                        self.sock.sendall(ACK)
                        store.log_astm_event("OUT", "ACK", "<ACK>", client_ip=self.addr[0])
                        self.logger.info("[TCP] >> Sent <ACK> to Dialab Autolyser 450 (Handshake Accepted)")
                        continue

                    # 2. EOT End of Transmission
                    if self.buffer[0:1] == EOT:
                        self.logger.info("[TCP] << Received <EOT> (End of Transmission from Dialab Autolyser 450)")
                        self.buffer.pop(0)
                        in_session = False
                        store.log_astm_event("IN", "EOT", "<EOT>", client_ip=self.addr[0])
                        store.log_connectivity_event("TCP", "HANDSHAKE", "SUCCESS", "Received <EOT> transmission completed", client_info=client_info)
                        
                        self.handle_transmission()
                        self.session_raw_content.clear()
                        continue

                    # 3. STX-framed Packet: Dialab Variable Serial (STX...EOT Mod-256) or ASTM E1381/E1394 (STX...ETX/ETB)
                    if self.buffer[0:1] == STX:
                        etx_pos = self.buffer.find(ETX)
                        etb_pos = self.buffer.find(ETB)
                        eot_pos = self.buffer.find(EOT, 1)

                        # Handle Dialab Autolyser 450 Variable Serial fixed-width frame (STX...EOT without ETX/ETB)
                        if etx_pos == -1 and etb_pos == -1 and eot_pos != -1 and is_variable_serial_frame(bytes(self.buffer[: eot_pos + 1])):
                            var_frame = bytes(self.buffer[: eot_pos + 1])
                            del self.buffer[: eot_pos + 1]
                            is_valid, _, _ = process_variable_frame(
                                frame_bytes=var_frame,
                                config=self.config,
                                db=self.db,
                                transformer=self.transformer,
                                logger=self.logger,
                                source_channel=f"TCP {self.addr[0]} VAR_SERIAL",
                                client_ip=self.addr[0],
                            )
                            try:
                                reply = ACK if is_valid else NAK
                                tag = "ACK" if is_valid else "NAK"
                                self.sock.sendall(reply)
                                store.log_astm_event("OUT", tag, f"<{tag}>", client_ip=self.addr[0])
                            except Exception:
                                pass
                            in_session = False
                            continue

                        # Find end of ASTM frame: search for ETX or ETB or CRLF/CR/LF
                        end_delimiter_pos = -1
                        if etx_pos != -1 and etb_pos != -1:
                            end_delimiter_pos = min(etx_pos, etb_pos)
                        elif etx_pos != -1:
                            end_delimiter_pos = etx_pos
                        elif etb_pos != -1:
                            end_delimiter_pos = etb_pos

                        frame_end = -1
                        if end_delimiter_pos != -1:
                            # Search for line end after ETX/ETB (up to 6 bytes ahead)
                            search_slice = self.buffer[end_delimiter_pos : min(len(self.buffer), end_delimiter_pos + 6)]
                            crlf_idx = search_slice.find(CRLF)
                            if crlf_idx != -1:
                                frame_end = end_delimiter_pos + crlf_idx + 2
                            else:
                                cr_idx = search_slice.find(CR)
                                if cr_idx != -1:
                                    frame_end = end_delimiter_pos + cr_idx + 1
                                else:
                                    lf_idx = search_slice.find(LF)
                                    if lf_idx != -1:
                                        frame_end = end_delimiter_pos + lf_idx + 1
                                    elif len(self.buffer) >= end_delimiter_pos + 3:
                                        # Has 2 checksum chars but no trailing newline
                                        frame_end = end_delimiter_pos + 3

                        if frame_end == -1:
                            # Check if simple newline exists
                            crlf_pos = self.buffer.find(CRLF)
                            if crlf_pos != -1:
                                frame_end = crlf_pos + 2
                            else:
                                cr_pos = self.buffer.find(CR)
                                if cr_pos != -1:
                                    frame_end = cr_pos + 1
                                else:
                                    # Waiting for more bytes
                                    break

                        frame_bytes = bytes(self.buffer[:frame_end])
                        del self.buffer[:frame_end]

                        is_valid, err_msg, extracted_data = validate_frame(frame_bytes)
                        frame_num = int(chr(frame_bytes[1])) if len(frame_bytes) > 1 and chr(frame_bytes[1]).isdigit() else None
                        
                        decoded = extracted_data.decode("latin1", errors="replace") if extracted_data else frame_bytes.decode("latin1", errors="replace").strip()
                        self.session_raw_content.append(decoded)
                        store.log_astm_event("IN", "FRAME", decoded.strip(), frame_number=frame_num, checksum_status="OK" if is_valid else "WARNING", client_ip=self.addr[0])
                        
                        try:
                            self.sock.sendall(ACK)
                            store.log_astm_event("OUT", "ACK", "<ACK>", frame_number=frame_num, client_ip=self.addr[0])
                            self.logger.info(f"[TCP] >> Accepted ASTM Frame #{frame_num} & Sent <ACK>: {decoded[:60]}")
                        except Exception:
                            pass

                        # If analyzer did NOT open with <ENQ> (no <EOT> expected), process immediately on Terminator Record (L|)
                        if not in_session and any(marker in decoded for marker in ("\rL|", "\nL|", "\rL ", "L|1|")):
                            self.logger.info("[TCP] Terminator Record (L|) detected inside frame (no-ENQ mode). Processing transmission...")
                            self.handle_transmission()
                            self.session_raw_content.clear()

                        continue

                    # 4. Direct ASTM Plain Text Record (H|, P|, O|, R|, C|, L| or MSH|) without STX envelope
                    decoded_buf = self.buffer.decode("latin1", errors="replace")
                    first_char = self.buffer[0:1].decode("latin1", errors="replace")
                    if first_char in ("H", "P", "O", "R", "C", "Q", "L", "M"):
                        # Find line ending
                        nl_pos = -1
                        for nl in (CRLF, CR, LF):
                            p = self.buffer.find(nl)
                            if p != -1 and (nl_pos == -1 or p < nl_pos):
                                nl_pos = p
                                nl_len = len(nl)

                        if nl_pos != -1:
                            record_bytes = bytes(self.buffer[:nl_pos])
                            del self.buffer[:nl_pos + nl_len]
                            rec_str = record_bytes.decode("latin1", errors="replace").strip()
                            if rec_str:
                                self.logger.info(f"[TCP] << Direct ASTM Record: {rec_str[:80]}")
                                self.session_raw_content.append(rec_str)
                                store.log_astm_event("IN", "DIRECT_RECORD", rec_str, client_ip=self.addr[0])
                                in_session = True
                                
                                # If Last Record (L|), trigger processing immediately
                                if rec_str.startswith("L|") or rec_str.startswith("L "):
                                    self.logger.info("[TCP] Received Terminator Record (L|). Processing entire transmission...")
                                    self.handle_transmission()
                                    self.session_raw_content.clear()
                                    in_session = False
                            continue

                    # Discard control chars like NUL, CR, LF between frames
                    stray = self.buffer.pop(0)
                    if stray not in (0x00, 0x0A, 0x0D):
                        self.logger.debug(f"[TCP] Discarded byte: 0x{stray:02X} ({chr(stray) if 32 <= stray <= 126 else '?'})")

        except ConnectionResetError:
            self.logger.warning(f"[TCP] Connection reset by peer ({self.addr})")
            store.log_connectivity_event("TCP", "DISCONNECTED", "WARNING", "Connection reset by peer", client_info=client_info)
        except Exception as e:
            self.logger.error(f"[TCP] Error handling Autolyser 450 session ({self.addr}): {e}", exc_info=True)
            store.log_connectivity_event("TCP", "ERROR", "ERROR", f"Error in TCP session: {e}", client_info=client_info)
        finally:
            # If session ended with unparsed content, process it before closing
            if self.session_raw_content:
                self.logger.info(f"[TCP] Processing remaining {len(self.session_raw_content)} records on session close...")
                try:
                    self.handle_transmission()
                except Exception as pe:
                    self.logger.error(f"[TCP] Error processing remaining records: {pe}")
                self.session_raw_content.clear()

            try:
                self.sock.close()
            except Exception:
                pass
            self.logger.info(f"[TCP] Session finished for {client_info}")
            store.log_connectivity_event("TCP", "DISCONNECTED", "INFO", "TCP Session closed", client_info=client_info)

    def handle_transmission(self):
        """Dispatches transmission to either Host Query responder or Result sync processor."""
        if not self.session_raw_content:
            return

        query_record = None
        for r in self.session_raw_content:
            for line in r.replace("\r\n", "\r").replace("\n", "\r").split("\r"):
                line_str = line.strip()
                if line_str.startswith("Q|") or line_str.startswith("Q "):
                    query_record = line_str
                    break
            if query_record:
                break

        if query_record:
            self.respond_to_host_query(query_record)
        else:
            process_astm_session_content(
                session_raw_content=self.session_raw_content,
                config=self.config,
                db=self.db,
                transformer=self.transformer,
                parser=self.parser,
                logger=self.logger,
                source_channel=f"TCP {self.addr[0]}"
            )

    def respond_to_host_query(self, query_record: str):
        """Handles ASTM Bidirectional Host Query (Q Record) from Dialab Autolyser 450 over TCP."""
        client_info = f"{self.addr[0]}:{self.addr[1]}"
        hq = getattr(self.config, "host_query", None)
        if hq and not getattr(hq, "enabled", True):
            self.logger.info(f"[TCP {client_info}] Host Query received, but [HostQuery] is disabled in config.")
            return

        start_ts = time.time()
        sample_ids = self.parser.parse_query_specimen_ids(query_record)
        primary_sample_id = sample_ids[0] if sample_ids else self.parser.parse_query_specimen_id(query_record)

        last_id = getattr(self, "_last_queried_sample", None)
        last_time = getattr(self, "_last_queried_time", 0.0)
        is_repeat = (last_id == primary_sample_id and (start_ts - last_time < 5.0))
        self._last_queried_sample = primary_sample_id
        self._last_queried_time = start_ts

        store = LocalDataStore()
        store.log_astm_event("IN", "QUERY", f"Host Query for Specimen ID(s): {', '.join(sample_ids) or primary_sample_id}", client_ip=self.addr[0])

        if not is_repeat:
            self.logger.info(f"[TCP {client_info}] Host Query for Barcode '{primary_sample_id}' (all IDs={sample_ids})")

        exclude_completed = bool(getattr(hq, "exclude_completed_items", False))
        use_local_fallback = bool(getattr(hq, "use_local_fallback_orders", True)) if hq else True

        order_entries: List[Dict[str, Any]] = []
        all_test_codes: List[str] = []
        all_lab_ids: List[str] = []
        all_unmapped: List[str] = []
        sources: List[str] = []
        first_hin = ""
        first_name = ""

        for sid in (sample_ids or [primary_sample_id]):
            info = self.db.query_order_worklist(
                sid,
                exclude_completed=exclude_completed,
                use_local_fallback=use_local_fallback
            )
            if info:
                order_entries.append(info)
                if not first_hin:
                    first_hin = info.get("hin", "")
                if not first_name:
                    first_name = info.get("patient_name", "")
                for tc in (info.get("test_codes") or []):
                    if tc not in all_test_codes:
                        all_test_codes.append(tc)
                for lid in (info.get("lab_ids") or []):
                    if lid not in all_lab_ids:
                        all_lab_ids.append(lid)
                for ulid in (info.get("unmapped_lab_ids") or []):
                    if ulid not in all_unmapped:
                        all_unmapped.append(ulid)
                src = info.get("source", "HHIMS")
                if src not in sources:
                    sources.append(src)
            else:
                order_entries.append({"sample_id": sid, "test_codes": []})

        if all_test_codes and not is_repeat:
            self.logger.info(f"[TCP {client_info}] Worklist matched ({'/'.join(sources) or 'HHIMS'}) for '{primary_sample_id}': {len(all_test_codes)} tests -> {all_test_codes}")
        elif all_unmapped and not is_repeat:
            self.logger.warning(f"[TCP {client_info}] Order found for '{primary_sample_id}', but LABIDs {all_unmapped} are unmapped.")
        elif not is_repeat:
            self.logger.info(f"[TCP {client_info}] No pending doctor orders for Barcode '{primary_sample_id}'.")

        frame_mode = str(getattr(hq, "frame_mode", "AUTO")).upper()
        def _build(single_f: bool):
            return self.parser.build_batch_astm_query_response(
                order_entries=order_entries,
                single_frame=single_f,
                default_specimen_type=getattr(hq, "default_specimen_type", "SERUM"),
                action_code=getattr(hq, "action_code", "N"),
                report_type=getattr(hq, "report_type", "Q"),
                protocol_version=getattr(hq, "protocol_version", "LIS2-A"),
                sender_name=getattr(hq, "sender_name", "Autolyser450Bridge"),
                no_order_mode=getattr(hq, "no_order_mode", "L_I"),
                max_frame_len=int(getattr(hq, "max_frame_len", 240))
            )

        frames_sent = 0
        ack_status = "PENDING"
        sent_previews: List[str] = []

        try:
            time.sleep(0.05)

            if frame_mode == "SINGLE_FRAME":
                combined_frames = _build(True)
                for cf in combined_frames:
                    self.sock.sendall(cf)
                    frames_sent += 1
                    f_preview = cf.decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n")
                    sent_previews.append(f_preview)
                    self.logger.info(f"[TCP {client_info}] >> Sent Combined Worklist Frame: {f_preview}")
                    store.log_astm_event("OUT", "WORKLIST_FRAME", f_preview, client_ip=self.addr[0])
                try:
                    self.sock.settimeout(0.8)
                    f_ack = self.sock.recv(16)
                    ack_status = "ACK" if (f_ack and ACK in f_ack) else "NO_ACK"
                except socket.timeout:
                    ack_status = "NO_ACK"
            else:
                # Standard ASTM LIS2-A ENQ handshake with contention/NAK retry
                enq_acked = False
                for enq_attempt in range(3):
                    self.sock.sendall(ENQ)
                    store.log_astm_event("OUT", "ENQ", "<ENQ>", client_ip=self.addr[0])
                    self.logger.info(f"[TCP {client_info}] >> Sent <ENQ> session initiation for worklist (attempt {enq_attempt + 1})")

                    self.sock.settimeout(1.2)
                    got_nak_or_enq = False
                    for _ in range(2):
                        try:
                            ack_reply = self.sock.recv(16)
                            if not ack_reply:
                                break
                            if EOT in ack_reply and ACK not in ack_reply and NAK not in ack_reply and ENQ not in ack_reply:
                                self.logger.debug(f"[TCP {client_info}] << Consumed trailing <EOT> from analyzer before ENQ ACK")
                                continue
                            store.log_astm_event("IN", "ACK_ENQ", str(ack_reply), client_ip=self.addr[0])
                            if ACK in ack_reply:
                                enq_acked = True
                                self.logger.info(f"[TCP {client_info}] << Analyzer replied <ACK> to ENQ")
                            elif ENQ in ack_reply:
                                got_nak_or_enq = True
                                self.logger.warning(f"[TCP {client_info}] << Line contention (<ENQ> received); backing off 1.0s")
                                time.sleep(1.0)
                            elif NAK in ack_reply:
                                got_nak_or_enq = True
                                self.logger.warning(f"[TCP {client_info}] << Analyzer replied <NAK> to ENQ; retrying...")
                                time.sleep(0.2)
                            break
                        except socket.timeout:
                            break
                    if enq_acked or not got_nak_or_enq:
                        break

                if enq_acked:
                    frames = _build(False)
                    max_retries = max(1, int(getattr(self.config.network, "max_frame_retries", 3)))
                    all_acked = True
                    for f in frames:
                        frame_ok = False
                        f_preview = f.decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n")
                        for attempt in range(max_retries):
                            time.sleep(0.02)
                            self.sock.sendall(f)
                            frames_sent += 1
                            if attempt == 0:
                                sent_previews.append(f_preview)
                            self.logger.info(f"[TCP {client_info}] >> Sent Worklist Frame: {f_preview}")
                            store.log_astm_event("OUT", "WORKLIST_FRAME", f_preview, client_ip=self.addr[0])

                            try:
                                self.sock.settimeout(1.5)
                                f_ack = self.sock.recv(16)
                                if ACK in f_ack:
                                    frame_ok = True
                                    self.logger.info(f"[TCP {client_info}] << Analyzer acknowledged frame with <ACK>")
                                    break
                                elif NAK in f_ack:
                                    self.logger.warning(f"[TCP {client_info}] << Analyzer replied <NAK> for frame (retry {attempt + 1}/{max_retries})")
                                    continue
                                else:
                                    self.logger.debug(f"[TCP {client_info}] << Analyzer response: {f_ack!r}")
                                    break
                            except socket.timeout:
                                self.logger.warning(f"[TCP {client_info}] Timeout waiting for frame ACK")
                                break
                        if not frame_ok:
                            all_acked = False
                    ack_status = "ACK" if all_acked else "PARTIAL_ACK"
                elif frame_mode == "AUTO":
                    # Dialab Autolyser 450 Direct TCP Single-Frame fallback when analyzer does not ACK ENQ
                    self.logger.info(f"[TCP {client_info}] Analyzer did not ACK ENQ; sending combined single-frame worklist...")
                    combined_frames = _build(True)
                    for cf in combined_frames:
                        self.sock.sendall(cf)
                        frames_sent += 1
                        f_preview = cf.decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n")
                        sent_previews.append(f_preview)
                        self.logger.info(f"[TCP {client_info}] >> Sent Combined Worklist Frame: {f_preview}")
                        store.log_astm_event("OUT", "WORKLIST_FRAME", f_preview, client_ip=self.addr[0])
                    try:
                        self.sock.settimeout(0.8)
                        f_ack = self.sock.recv(16)
                        ack_status = "SINGLE_FRAME_ACK" if (f_ack and ACK in f_ack) else "SINGLE_FRAME_SENT"
                    except socket.timeout:
                        ack_status = "SINGLE_FRAME_SENT"
                else:
                    ack_status = "ENQ_NO_ACK"

            # Record audit BEFORE sending final <EOT> so callers waiting on <EOT> immediately see the persisted log
            elapsed_ms = round((time.time() - start_ts) * 1000.0, 2)
            wl_status = "MATCHED" if all_test_codes else ("UNMAPPED_TESTS" if all_unmapped else "NO_ORDER")
            store.log_worklist_query({
                "sample_id": ", ".join(sample_ids) if sample_ids else primary_sample_id,
                "channel": "TCP",
                "client_info": client_info,
                "hin": first_hin,
                "patient_name": first_name,
                "lab_ids": all_lab_ids,
                "test_codes": all_test_codes,
                "unmapped_lab_ids": all_unmapped,
                "source": "/".join(sources) if sources else "HHIMS",
                "status": wl_status,
                "frames_sent": frames_sent,
                "ack_status": ack_status,
                "response_ms": elapsed_ms,
                "raw_query": query_record,
                "raw_response": "\n".join(sent_previews)
            })
            store.log_connectivity_event(
                "TCP", "WORKLIST_SENT", "SUCCESS",
                f"Dispatched worklist for '{primary_sample_id}' ({len(all_test_codes)} tests: {', '.join(all_test_codes) if all_test_codes else 'None'})",
                details=f"Source: {'/'.join(sources) or 'HHIMS'} | ACK: {ack_status} | {elapsed_ms}ms",
                client_info=client_info
            )

            # Complete transmission with EOT
            time.sleep(0.02)
            self.sock.sendall(EOT)
            store.log_astm_event("OUT", "EOT", "<EOT>", client_ip=self.addr[0])
            self.logger.info(f"[TCP {client_info}] >> Sent <EOT> to complete worklist transmission")
        except Exception as q_err:
            self.logger.error(f"[TCP {client_info}] Failed sending worklist to Dialab Autolyser 450: {q_err}", exc_info=True)
            store.log_worklist_query({
                "sample_id": primary_sample_id,
                "channel": "TCP",
                "client_info": client_info,
                "hin": first_hin,
                "patient_name": first_name,
                "lab_ids": all_lab_ids,
                "test_codes": all_test_codes,
                "unmapped_lab_ids": all_unmapped,
                "source": "/".join(sources) if sources else "HHIMS",
                "status": "ERROR",
                "frames_sent": frames_sent,
                "ack_status": str(q_err),
                "response_ms": round((time.time() - start_ts) * 1000.0, 2),
                "raw_query": query_record,
                "raw_response": "\n".join(sent_previews)
            })
            store.log_connectivity_event("TCP", "WORKLIST_ERROR", "ERROR", f"Error sending worklist: {q_err}", client_info=client_info)
        finally:
            try:
                self.sock.settimeout(self.config.network.timeout)
            except Exception:
                pass



class SelectraSerialListener:
    """
    Listens directly on hardware/virtual RS-232 Serial COM Ports for Dialab Autolyser 450 transmissions.
    Supports Auto-Port Scanning and Auto-Reconnect.
    """

    def __init__(
        self,
        config: AppConfig,
        db_manager: DatabaseManager,
        transformer: ResultTransformer,
        parser: ASTMParser,
        logger: logging.Logger
    ):
        self.config = config
        self.db = db_manager
        self.transformer = transformer
        self.parser = parser
        self.logger = logger
        self.is_running = False
        self.ser: Optional[serial.Serial] = None
        self.buffer = bytearray()
        self.session_raw_content = []
        self.status = "INITIALIZING"
        self.status_detail = ""
        self.active_port_name = config.serial.port
        self._serial_io_lock = threading.Lock()
        self.last_poll_time = time.time()
        self.last_poll_status = "IDLE"

    def find_target_port(self) -> Optional[str]:
        """Resolves target port or auto-detects connected serial device."""
        requested = self.config.serial.port.strip().upper()
        if requested and requested != "AUTO":
            return requested

        # Auto-detect first available COM port
        available = serial.tools.list_ports.comports()
        if available:
            detected = available[0].device
            self.logger.info(f"[SERIAL] Auto-detected Serial Port: {detected} ({available[0].description})")
            return detected
        return None

    def run(self):
        self.is_running = True
        self.logger.info(f"[SERIAL] Direct Serial COM Port Listener starting (Target: {self.config.serial.port})...")

        parity_map = {
            'N': serial.PARITY_NONE,
            'E': serial.PARITY_EVEN,
            'O': serial.PARITY_ODD,
            'M': serial.PARITY_MARK,
            'S': serial.PARITY_SPACE
        }
        stopbits_map = {
            1: serial.STOPBITS_ONE,
            1.5: serial.STOPBITS_ONE_POINT_FIVE,
            2: serial.STOPBITS_TWO
        }
        bytesize_map = {
            5: serial.FIVEBITS,
            6: serial.SIXBITS,
            7: serial.SEVENBITS,
            8: serial.EIGHTBITS
        }

        last_warn_time = 0
        while self.is_running:
            if not self.config.serial.enabled:
                self.status = "DISABLED"
                self.status_detail = "Serial mode disabled in config.ini"
                time.sleep(1.0)
                continue

            target_port = self.find_target_port()
            if not target_port:
                self.status = "WAITING_PORT"
                self.status_detail = "No COM port detected on system. Plug in USB-Serial cable."
                now = time.time()
                if now - last_warn_time > 30:
                    self.logger.info("[SERIAL] Scanning for connected COM ports... (Plug in Dialab Autolyser 450 serial cable)")
                    last_warn_time = now
                time.sleep(4.0)
                continue

            try:
                self.active_port_name = target_port
                baud = self.config.serial.baudrate
                bytesz = bytesize_map.get(self.config.serial.bytesize, serial.EIGHTBITS)
                par = parity_map.get(self.config.serial.parity.upper(), serial.PARITY_NONE)
                sb = stopbits_map.get(self.config.serial.stopbits, serial.STOPBITS_ONE)

                now = time.time()
                if now - last_warn_time > 30:
                    self.logger.info(f"[SERIAL] Opening RS-232 Serial Port {target_port} @ {baud} bps (8-N-1)...")
                    last_warn_time = now

                self.ser = serial.Serial(
                    port=target_port,
                    baudrate=baud,
                    bytesize=bytesz,
                    parity=par,
                    stopbits=sb,
                    timeout=self.config.serial.timeout,
                    rtscts=self.config.serial.rtscts,
                    xonxoff=self.config.serial.xonxoff
                )

                self.status = "ACTIVE_LISTENING"
                self.status_detail = f"Connected directly to {target_port} @ {baud} bps"
                self.logger.info(f"[SERIAL] >>> SERIAL COM PORT {target_port} READY! Listening for Dialab Autolyser 450 transmissions... <<<")
                store = LocalDataStore()
                store.log_connectivity_event("SERIAL", "LISTENING", "SUCCESS", f"Connected directly to serial port {target_port} @ {baud} bps", details="Parameters: 8-N-1", client_info=target_port)
                last_warn_time = 0

                frame_retries = 0
                in_session = False
                last_terminator_time = 0.0

                while self.is_running and self.ser and self.ser.is_open:
                    try:
                        with self._serial_io_lock:
                            waiting = self.ser.in_waiting
                            read_len = max(waiting, 1)
                            data = self.ser.read(read_len)
                    except Exception as e:
                        self.logger.warning(f"[SERIAL] Read error on {target_port}: {e}")
                        store.log_connectivity_event("SERIAL", "ERROR", "WARNING", f"Read error on port {target_port}: {e}", client_info=target_port)
                        break

                    if not data:
                        if in_session and last_terminator_time > 0 and (time.time() - last_terminator_time >= 3.0) and self.session_raw_content:
                            self.logger.info(f"[SERIAL {target_port}] Idle timeout after L| waiting for <EOT>; processing session...")
                            self.handle_transmission(target_port)
                            self.session_raw_content.clear()
                            in_session = False
                            last_terminator_time = 0.0
                        else:
                            vs_cfg = getattr(self.config, "variable_serial", None)
                            if (
                                vs_cfg
                                and not in_session
                                and not self.buffer
                                and getattr(vs_cfg, "protocol_mode", "VARIABLE_SERIAL") in ("VARIABLE_SERIAL", "AUTO")
                                and getattr(vs_cfg, "poll_enabled", True)
                                and (time.time() - self.last_poll_time >= max(1, int(getattr(vs_cfg, "poll_interval_seconds", 5))))
                            ):
                                self.poll_variable_serial("R")
                        continue

                    self.last_poll_time = time.time()
                    raw_preview = data[:200].decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n")
                    self.logger.info(f"[SERIAL {target_port}] << RECV {len(data)} bytes: {raw_preview} (Hex: {data[:30].hex()})")
                    try:
                        LocalDataStore().log_astm_event("IN", "RAW_INCOMING", raw_preview, raw_hex=data[:60].hex(), client_ip=target_port)
                    except Exception:
                        pass
                    self.buffer.extend(data)

                    # Process buffer stream
                    while self.buffer:
                        # 1. Handshake Initiation: Receiver listens for <ENQ> and responds with <ACK>
                        if self.buffer[0:1] == ENQ:
                            self.logger.info(f"[SERIAL] << Received <ENQ> on {target_port} (Dialab Autolyser 450 Session Start)")
                            self.buffer.pop(0)
                            if self.session_raw_content:
                                self.logger.warning(
                                    f"[SERIAL] Mid-frame <ENQ> reset detected on {target_port}; discarding {len(self.session_raw_content)} stale buffered frame(s)."
                                )
                                self.session_raw_content.clear()
                            frame_retries = 0
                            in_session = True
                            last_terminator_time = 0.0

                            store = LocalDataStore()
                            store.log_astm_event("IN", "ENQ", "<ENQ>", client_ip=target_port)
                            store.log_connectivity_event("SERIAL", "HANDSHAKE", "INFO", f"Received <ENQ> session start request on {target_port}", client_info=target_port)

                            time.sleep(0.02)
                            self.ser.write(ACK)
                            self.ser.flush()
                            store.log_astm_event("OUT", "ACK", "<ACK>", client_ip=target_port)
                            self.logger.info(f"[SERIAL] >> Sent <ACK> on {target_port} (Handshake Accepted)")
                            continue

                        # 2. Session Termination: End session on <EOT>
                        if self.buffer[0:1] == EOT:
                            self.logger.info(f"[SERIAL] << Received <EOT> on {target_port} (End of Transmission)")
                            self.buffer.pop(0)
                            in_session = False
                            last_terminator_time = 0.0

                            store = LocalDataStore()
                            store.log_astm_event("IN", "EOT", "<EOT>", client_ip=target_port)
                            store.log_connectivity_event("SERIAL", "HANDSHAKE", "SUCCESS", f"Received <EOT> transmission completed on {target_port}", client_info=target_port)

                            self.handle_transmission(target_port)
                            self.session_raw_content.clear()
                            continue

                        # 3. Data Frame: Starts with <STX> (Dialab Variable Serial STX...EOT or ASTM STX...ETX/ETB)
                        if self.buffer[0:1] == STX:
                            etx_pos = self.buffer.find(ETX)
                            etb_pos = self.buffer.find(ETB)
                            eot_pos = self.buffer.find(EOT, 1)
                            if etx_pos == -1 and etb_pos == -1 and eot_pos != -1 and is_variable_serial_frame(bytes(self.buffer[: eot_pos + 1])):
                                var_frame = bytes(self.buffer[: eot_pos + 1])
                                del self.buffer[: eot_pos + 1]
                                is_valid, _, _ = process_variable_frame(
                                    frame_bytes=var_frame,
                                    config=self.config,
                                    db=self.db,
                                    transformer=self.transformer,
                                    logger=self.logger,
                                    source_channel=f"SERIAL {target_port} VAR_SERIAL",
                                    client_ip=target_port,
                                )
                                store = LocalDataStore()
                                reply = ACK if is_valid else NAK
                                tag = "ACK" if is_valid else "NAK"
                                time.sleep(0.01)
                                self.ser.write(reply)
                                self.ser.flush()
                                store.log_astm_event("OUT", tag, f"<{tag}>", client_ip=target_port)
                                in_session = False
                                continue
                            end_delimiter_pos = -1
                            if etx_pos != -1 and etb_pos != -1:
                                end_delimiter_pos = min(etx_pos, etb_pos)
                            elif etx_pos != -1:
                                end_delimiter_pos = etx_pos
                            elif etb_pos != -1:
                                end_delimiter_pos = etb_pos

                            frame_end = -1
                            if end_delimiter_pos != -1:
                                search_slice = self.buffer[end_delimiter_pos : min(len(self.buffer), end_delimiter_pos + 6)]
                                crlf_idx = search_slice.find(CRLF)
                                if crlf_idx != -1:
                                    frame_end = end_delimiter_pos + crlf_idx + 2
                                else:
                                    cr_idx = search_slice.find(CR)
                                    if cr_idx != -1:
                                        frame_end = end_delimiter_pos + cr_idx + 1
                                    else:
                                        lf_idx = search_slice.find(LF)
                                        if lf_idx != -1:
                                            frame_end = end_delimiter_pos + lf_idx + 1
                                        elif len(self.buffer) >= end_delimiter_pos + 3:
                                            frame_end = end_delimiter_pos + 3

                            if frame_end == -1:
                                crlf_pos = self.buffer.find(CRLF)
                                if crlf_pos != -1:
                                    frame_end = crlf_pos + 2
                                else:
                                    cr_pos = self.buffer.find(CR)
                                    if cr_pos != -1:
                                        frame_end = cr_pos + 1
                                    else:
                                        break

                            frame_bytes = bytes(self.buffer[:frame_end])
                            del self.buffer[:frame_end]

                            is_valid, err_msg, extracted_data = validate_frame(frame_bytes)
                            store = LocalDataStore()
                            frame_num = int(chr(frame_bytes[1])) if len(frame_bytes) > 1 and chr(frame_bytes[1]).isdigit() else None

                            if is_valid:
                                decoded = extracted_data.decode("latin1", errors="replace")
                                self.session_raw_content.append(decoded)
                                store.log_astm_event("IN", "FRAME", decoded.strip(), frame_number=frame_num, checksum_status="OK", client_ip=target_port)

                                time.sleep(0.01)
                                self.ser.write(ACK)
                                self.ser.flush()
                                store.log_astm_event("OUT", "ACK", "<ACK>", frame_number=frame_num, client_ip=target_port)
                                self.logger.debug(f"[SERIAL] >> Sent <ACK> for Frame #{frame_num}")
                                frame_retries = 0

                                # Only process on L| immediately if NOT inside an <ENQ> session;
                                # otherwise wait for <EOT> so analyzer releases the RS-232 line cleanly.
                                if any(marker in decoded for marker in ("\rL|", "\nL|", "\rL ", "L|1|")):
                                    if not in_session:
                                        self.logger.info(f"[SERIAL {target_port}] Terminator Record (L|) detected inside frame (no-ENQ mode). Processing transmission...")
                                        self.handle_transmission(target_port)
                                        self.session_raw_content.clear()
                                    else:
                                        last_terminator_time = time.time()
                            else:
                                self.logger.error(f"[SERIAL] Frame validation failed: {err_msg}. Frame: {frame_bytes!r}")
                                store.log_astm_event("IN", "FRAME_CORRUPT", err_msg, frame_number=frame_num, checksum_status="ERROR", client_ip=target_port)
                                store.log_connectivity_event("SERIAL", "ERROR", "WARNING", f"Serial frame corrupt: {err_msg}", client_info=target_port)
                                frame_retries += 1

                                time.sleep(0.01)
                                self.ser.write(NAK)
                                self.ser.flush()
                                store.log_astm_event("OUT", "NAK", "<NAK>", frame_number=frame_num, client_ip=target_port)
                                self.logger.warning(f"[SERIAL] >> Sent <NAK> for Frame #{frame_num}")
                            continue

                        # 4. Direct ASTM Plain Text Record without STX envelope
                        first_char = self.buffer[0:1].decode("latin1", errors="replace")
                        if first_char in ("H", "P", "O", "R", "C", "Q", "L", "M"):
                            nl_pos = -1
                            nl_len = 1
                            for nl in (CRLF, CR, LF):
                                p = self.buffer.find(nl)
                                if p != -1 and (nl_pos == -1 or p < nl_pos):
                                    nl_pos = p
                                    nl_len = len(nl)

                            if nl_pos != -1:
                                record_bytes = bytes(self.buffer[:nl_pos])
                                del self.buffer[:nl_pos + nl_len]
                                rec_str = record_bytes.decode("latin1", errors="replace").strip()
                                if rec_str:
                                    self.logger.info(f"[SERIAL] << Direct ASTM Record: {rec_str[:80]}")
                                    self.session_raw_content.append(rec_str)
                                    store = LocalDataStore()
                                    store.log_astm_event("IN", "DIRECT_RECORD", rec_str, client_ip=target_port)
                                    if rec_str.startswith("L|") or rec_str.startswith("L "):
                                        self.logger.info(f"[SERIAL {target_port}] Received direct Terminator Record (L|). Processing...")
                                        self.handle_transmission(target_port)
                                        self.session_raw_content.clear()
                                        in_session = False
                                        last_terminator_time = 0.0
                                continue
                            break

                        stray = self.buffer.pop(0)
                        if stray not in (0x00, 0x0A, 0x0D):
                            self.logger.info(f"[SERIAL {target_port}] Unframed byte: 0x{stray:02X} ({chr(stray) if 32 <= stray <= 126 else '?'})")

            except serial.SerialException as se:
                self.status = "UNAVAILABLE"
                self.status_detail = f"Could not open {target_port}: {se}"
                now = time.time()
                if now - last_warn_time > 30:
                    self.logger.warning(f"[SERIAL] Serial port {target_port} not available: {se}. Retrying in 4 seconds...")
                    store = LocalDataStore()
                    store.log_connectivity_event("SERIAL", "ERROR", "ERROR", f"Could not open serial port {target_port}", details=str(se), client_info=target_port)
                    last_warn_time = now
                time.sleep(4.0)
            except Exception as e:
                self.status = "ERROR"
                self.status_detail = f"Unexpected error: {e}"
                store = LocalDataStore()
                store.log_connectivity_event("SERIAL", "ERROR", "ERROR", f"Unexpected error on port {target_port}", details=str(e), client_info=target_port)
                self.logger.error(f"[SERIAL] Unexpected error on port {target_port}: {e}", exc_info=True)
                time.sleep(4.0)
            finally:
                if self.ser:
                    try:
                        self.ser.close()
                    except Exception:
                        pass
                    self.ser = None

    def handle_transmission(self, target_port: str):
        """Dispatches transmission to either Host Query responder or Result sync processor."""
        if not self.session_raw_content:
            return

        query_record = None
        for r in self.session_raw_content:
            for line in r.replace("\r\n", "\r").replace("\n", "\r").split("\r"):
                line_str = line.strip()
                if line_str.startswith("Q|") or line_str.startswith("Q "):
                    query_record = line_str
                    break
            if query_record:
                break

        if query_record:
            self.respond_to_host_query(query_record, target_port)
        else:
            process_astm_session_content(
                session_raw_content=self.session_raw_content,
                config=self.config,
                db=self.db,
                transformer=self.transformer,
                parser=self.parser,
                logger=self.logger,
                source_channel=f"SERIAL {target_port}"
            )

    def respond_to_host_query(self, query_record: str, port_name: str):
        """Handles ASTM Bidirectional Host Query (Q Record) from Dialab Autolyser 450 over RS-232 Serial."""
        hq = getattr(self.config, "host_query", None)
        if hq and not getattr(hq, "enabled", True):
            self.logger.info(f"[SERIAL {port_name}] Host Query received, but [HostQuery] is disabled in config.")
            return

        start_ts = time.time()
        sample_ids = self.parser.parse_query_specimen_ids(query_record)
        primary_sample_id = sample_ids[0] if sample_ids else self.parser.parse_query_specimen_id(query_record)

        last_id = getattr(self, "_last_queried_sample", None)
        last_time = getattr(self, "_last_queried_time", 0.0)
        is_repeat = (last_id == primary_sample_id and (start_ts - last_time < 5.0))
        self._last_queried_sample = primary_sample_id
        self._last_queried_time = start_ts

        store = LocalDataStore()
        store.log_astm_event("IN", "QUERY", f"Host Query for Specimen ID(s): {', '.join(sample_ids) or primary_sample_id}", client_ip=port_name)

        if not is_repeat:
            self.logger.info(f"[SERIAL {port_name}] Host Query for Barcode '{primary_sample_id}' (all IDs={sample_ids})")

        exclude_completed = bool(getattr(hq, "exclude_completed_items", False))
        use_local_fallback = bool(getattr(hq, "use_local_fallback_orders", True)) if hq else True

        order_entries: List[Dict[str, Any]] = []
        all_test_codes: List[str] = []
        all_lab_ids: List[str] = []
        all_unmapped: List[str] = []
        sources: List[str] = []
        first_hin = ""
        first_name = ""

        for sid in (sample_ids or [primary_sample_id]):
            info = self.db.query_order_worklist(
                sid,
                exclude_completed=exclude_completed,
                use_local_fallback=use_local_fallback
            )
            if info:
                order_entries.append(info)
                if not first_hin:
                    first_hin = info.get("hin", "")
                if not first_name:
                    first_name = info.get("patient_name", "")
                for tc in (info.get("test_codes") or []):
                    if tc not in all_test_codes:
                        all_test_codes.append(tc)
                for lid in (info.get("lab_ids") or []):
                    if lid not in all_lab_ids:
                        all_lab_ids.append(lid)
                for ulid in (info.get("unmapped_lab_ids") or []):
                    if ulid not in all_unmapped:
                        all_unmapped.append(ulid)
                src = info.get("source", "HHIMS")
                if src not in sources:
                    sources.append(src)
            else:
                order_entries.append({"sample_id": sid, "test_codes": []})

        if all_test_codes and not is_repeat:
            self.logger.info(f"[SERIAL {port_name}] Worklist matched ({'/'.join(sources) or 'HHIMS'}) for '{primary_sample_id}': {len(all_test_codes)} tests -> {all_test_codes}")
        elif all_unmapped and not is_repeat:
            self.logger.warning(f"[SERIAL {port_name}] Order found for '{primary_sample_id}', but LABIDs {all_unmapped} are unmapped.")
        elif not is_repeat:
            self.logger.info(f"[SERIAL {port_name}] No pending doctor orders for Barcode '{primary_sample_id}'. Replying 'No Order'.")

        frames = self.parser.build_batch_astm_query_response(
            order_entries=order_entries,
            single_frame=False,
            default_specimen_type=getattr(hq, "default_specimen_type", "SERUM"),
            action_code=getattr(hq, "action_code", "N"),
            report_type=getattr(hq, "report_type", "Q"),
            protocol_version=getattr(hq, "protocol_version", "LIS2-A"),
            sender_name=getattr(hq, "sender_name", "MedicconBridge"),
            no_order_mode=getattr(hq, "no_order_mode", "L_I"),
            max_frame_len=int(getattr(hq, "max_frame_len", 240))
        )

        frames_sent = 0
        ack_status = "PENDING"
        sent_previews: List[str] = []
        max_retries = max(1, int(getattr(self.config.network, "max_frame_retries", 3)))

        try:
            # Step 1: Send ENQ handshake with retry & contention backoff
            enq_acked = False
            for enq_attempt in range(3):
                time.sleep(0.05)
                self.ser.write(ENQ)
                self.ser.flush()
                store.log_astm_event("OUT", "ENQ", "<ENQ>", client_ip=port_name)
                self.logger.info(f"[SERIAL {port_name}] >> Sent <ENQ> session initiation for worklist (attempt {enq_attempt + 1})")

                time.sleep(0.1)
                ack_reply = self.ser.read(1)
                if ack_reply == ACK:
                    enq_acked = True
                    self.logger.info(f"[SERIAL {port_name}] << Analyzer accepted ENQ with <ACK>")
                    break
                elif ack_reply == ENQ:
                    self.logger.warning(f"[SERIAL {port_name}] << Serial line contention (<ENQ>); backing off 1.0s")
                    time.sleep(1.0)
                elif ack_reply == NAK:
                    self.logger.warning(f"[SERIAL {port_name}] << Analyzer replied <NAK> to ENQ; retrying...")
                    time.sleep(0.2)
                else:
                    self.logger.warning(f"[SERIAL {port_name}] Received {ack_reply!r} instead of ACK. Transmitting frames...")
                    break

            # Step 2: Send frames with NAK retry
            all_acked = True
            for f in frames:
                f_preview = f.decode("latin1", errors="replace").replace("\r", "\\r").replace("\n", "\\n")
                frame_ok = False
                for attempt in range(max_retries):
                    time.sleep(0.02)
                    self.ser.write(f)
                    self.ser.flush()
                    frames_sent += 1
                    if attempt == 0:
                        sent_previews.append(f_preview)
                    self.logger.info(f"[SERIAL {port_name}] >> Sent Worklist Frame: {f_preview}")
                    store.log_astm_event("OUT", "WORKLIST_FRAME", f_preview, client_ip=port_name)

                    time.sleep(0.05)
                    f_ack = self.ser.read(1)
                    if f_ack == ACK:
                        frame_ok = True
                        self.logger.info(f"[SERIAL {port_name}] << Analyzer acknowledged frame with <ACK>")
                        break
                    elif f_ack == NAK:
                        self.logger.warning(f"[SERIAL {port_name}] << Analyzer replied <NAK> for frame (retry {attempt + 1}/{max_retries})")
                        continue
                    else:
                        break
                if not frame_ok:
                    all_acked = False

            ack_status = "ACK" if (enq_acked and all_acked) else ("PARTIAL_ACK" if enq_acked else "UNACKED")

            # Record audit BEFORE sending final <EOT>
            elapsed_ms = round((time.time() - start_ts) * 1000.0, 2)
            wl_status = "MATCHED" if all_test_codes else ("UNMAPPED_TESTS" if all_unmapped else "NO_ORDER")
            store.log_worklist_query({
                "sample_id": ", ".join(sample_ids) if sample_ids else primary_sample_id,
                "channel": "SERIAL",
                "client_info": port_name,
                "hin": first_hin,
                "patient_name": first_name,
                "lab_ids": all_lab_ids,
                "test_codes": all_test_codes,
                "unmapped_lab_ids": all_unmapped,
                "source": "/".join(sources) if sources else "HHIMS",
                "status": wl_status,
                "frames_sent": frames_sent,
                "ack_status": ack_status,
                "response_ms": elapsed_ms,
                "raw_query": query_record,
                "raw_response": "\n".join(sent_previews)
            })
            store.log_connectivity_event(
                "SERIAL", "WORKLIST_SENT", "SUCCESS",
                f"Dispatched worklist for '{primary_sample_id}' ({len(all_test_codes)} tests: {', '.join(all_test_codes) if all_test_codes else 'None'})",
                details=f"Source: {'/'.join(sources) or 'HHIMS'} | ACK: {ack_status} | {elapsed_ms}ms",
                client_info=port_name
            )

            # Step 3: Complete with EOT
            time.sleep(0.02)
            self.ser.write(EOT)
            self.ser.flush()
            store.log_astm_event("OUT", "EOT", "<EOT>", client_ip=port_name)
            self.logger.info(f"[SERIAL {port_name}] >> Sent <EOT> to complete worklist transmission")
        except Exception as q_err:
            self.logger.error(f"[SERIAL {port_name}] Failed sending worklist: {q_err}", exc_info=True)
            store.log_worklist_query({
                "sample_id": primary_sample_id,
                "channel": "SERIAL",
                "client_info": port_name,
                "hin": first_hin,
                "patient_name": first_name,
                "lab_ids": all_lab_ids,
                "test_codes": all_test_codes,
                "unmapped_lab_ids": all_unmapped,
                "source": "/".join(sources) if sources else "HHIMS",
                "status": "ERROR",
                "frames_sent": frames_sent,
                "ack_status": str(q_err),
                "response_ms": round((time.time() - start_ts) * 1000.0, 2),
                "raw_query": query_record,
                "raw_response": "\n".join(sent_previews)
            })
            store.log_connectivity_event("SERIAL", "WORKLIST_ERROR", "ERROR", f"Error sending worklist: {q_err}", client_info=port_name)

    def poll_variable_serial(self, command: str = "R", ser_override: Any = None) -> Dict[str, Any]:
        """
        Executes Host-Initiated Dialab Autolyser 450 Variable Serial poll over RS-232:
          1. Send <STX> (0x02), await <ACK> (0x06)
          2. Send command byte ('R' next, 'L' last, or 'A' all/first)
          3. Read <NAK> (no reports) OR <STX>...<checksum><EOT> report frame
          4. Validate Mod-256 checksum -> <ACK> + <EOT> (or <NAK> + 'L' retry once)
        """
        self.last_poll_time = time.time()
        cmd = str(command or "R").strip().upper()
        try:
            cmd_bytes = build_variable_command_frame(cmd)
        except ValueError as ve:
            return {"success": False, "status": "INVALID_COMMAND", "message": str(ve)}

        ser_obj = ser_override or self.ser
        port_name = self.active_port_name or self.config.serial.port
        if not ser_obj or (hasattr(ser_obj, "is_open") and not ser_obj.is_open):
            self.last_poll_status = "PORT_OFFLINE"
            return {
                "success": False,
                "status": "PORT_OFFLINE",
                "command": cmd,
                "port": port_name,
                "message": f"Serial COM port ({port_name}) is not connected.",
            }

        store = LocalDataStore()
        with self._serial_io_lock:
            for attempt in range(2):
                active_cmd = cmd if attempt == 0 else "L"
                active_cmd_bytes = cmd_bytes if attempt == 0 else b"L"
                try:
                    ser_obj.write(STX)
                    ser_obj.flush()
                    store.log_astm_event("OUT", "VAR_STX", "<STX>", client_ip=port_name)

                    ack_byte = ser_obj.read(1)
                    if ack_byte == NAK:
                        self.last_poll_status = "NO_DATA"
                        store.log_astm_event("IN", "NAK", "<NAK>", client_ip=port_name)
                        return {
                            "success": True,
                            "status": "NO_DATA",
                            "command": active_cmd,
                            "port": port_name,
                            "message": "Analyzer replied <NAK> to STX (no pending reports).",
                        }
                    if ack_byte != ACK:
                        self.last_poll_status = "HANDSHAKE_TIMEOUT"
                        return {
                            "success": False,
                            "status": "HANDSHAKE_TIMEOUT",
                            "command": active_cmd,
                            "port": port_name,
                            "message": f"Analyzer did not reply <ACK> to <STX> (got {ack_byte!r}).",
                        }

                    ser_obj.write(active_cmd_bytes)
                    ser_obj.flush()
                    store.log_astm_event("OUT", "VAR_CMD", active_cmd, client_ip=port_name)

                    # Read response bytes until EOT or first NAK
                    rx_buf = bytearray()
                    deadline = time.time() + 4.0
                    while time.time() < deadline:
                        chunk = ser_obj.read(1)
                        if not chunk:
                            if rx_buf and EOT in rx_buf:
                                break
                            continue
                        if not rx_buf and chunk == NAK:
                            rx_buf.extend(chunk)
                            break
                        rx_buf.extend(chunk)
                        if EOT in rx_buf:
                            break

                    if bytes(rx_buf) == NAK or not rx_buf:
                        self.last_poll_status = "NO_DATA"
                        if rx_buf:
                            store.log_astm_event("IN", "NAK", "<NAK>", client_ip=port_name)
                        return {
                            "success": True,
                            "status": "NO_DATA",
                            "command": active_cmd,
                            "port": port_name,
                            "message": f"No pending reports on Dialab Autolyser 450 (cmd='{active_cmd}').",
                        }

                    is_valid, detail, count = process_variable_frame(
                        frame_bytes=bytes(rx_buf),
                        config=self.config,
                        db=self.db,
                        transformer=self.transformer,
                        logger=self.logger,
                        source_channel=f"SERIAL {port_name} VAR_POLL({active_cmd})",
                        client_ip=port_name,
                    )
                    if is_valid:
                        ser_obj.write(ACK + EOT)
                        ser_obj.flush()
                        store.log_astm_event("OUT", "ACK", "<ACK><EOT>", client_ip=port_name)
                        self.last_poll_status = "INGESTED"
                        return {
                            "success": True,
                            "status": "INGESTED",
                            "command": active_cmd,
                            "port": port_name,
                            "results_count": count,
                            "message": detail,
                        }

                    ser_obj.write(NAK)
                    ser_obj.flush()
                    store.log_astm_event("OUT", "NAK", "<NAK>", client_ip=port_name)
                    if attempt == 0:
                        self.logger.warning(f"[SERIAL {port_name}] Variable Serial checksum failed; retrying with 'L' (last report)...")
                        continue
                    self.last_poll_status = "CHECKSUM_ERROR"
                    return {
                        "success": False,
                        "status": "CHECKSUM_ERROR",
                        "command": active_cmd,
                        "port": port_name,
                        "message": detail,
                    }
                except Exception as pe:
                    self.last_poll_status = "ERROR"
                    return {
                        "success": False,
                        "status": "ERROR",
                        "command": active_cmd,
                        "port": port_name,
                        "message": f"Poll error on {port_name}: {pe}",
                    }
        return {"success": False, "status": "UNKNOWN", "message": "Poll did not complete."}

    def push_variable_worklist_order(
        self,
        sample_id: str,
        test_codes: List[str],
        list_type: str = "T",
        sample_type: str = "S",
        ser_override: Any = None,
    ) -> Dict[str, Any]:
        """
        Builds and optionally transmits a fixed-width Dialab Autolyser 450 patient order frame.
        Returns frame preview even when COM port is offline.
        """
        layout = _get_variable_layout(self.config)
        frame = build_variable_worklist_frame(
            sample_id=sample_id,
            test_codes=test_codes,
            list_type=list_type,
            sample_type=sample_type,
            layout=layout,
        )
        preview = frame[1:-1].decode("latin1", errors="replace")
        hex_str = frame.hex(" ")

        ser_obj = ser_override or self.ser
        port_name = self.active_port_name or self.config.serial.port
        if not ser_obj or (hasattr(ser_obj, "is_open") and not ser_obj.is_open):
            return {
                "success": True,
                "transmitted": False,
                "status": "PREVIEW_PORT_OFFLINE",
                "port": port_name,
                "frame_ascii": preview,
                "frame_hex": hex_str,
                "message": f"Variable Serial order frame built ({len(test_codes)} tests); COM port '{port_name}' offline.",
            }

        store = LocalDataStore()
        with self._serial_io_lock:
            try:
                ser_obj.write(STX)
                ser_obj.flush()
                ack = ser_obj.read(1)
                if ack != ACK:
                    return {
                        "success": False,
                        "transmitted": False,
                        "status": "HANDSHAKE_TIMEOUT",
                        "port": port_name,
                        "frame_ascii": preview,
                        "frame_hex": hex_str,
                        "message": f"Analyzer did not ACK <STX> on {port_name} (got {ack!r}).",
                    }
                ser_obj.write(frame)
                ser_obj.flush()
                ack2 = ser_obj.read(1)
                store.log_astm_event("OUT", "VAR_WORKLIST", preview, raw_hex=frame.hex(), client_ip=port_name)
                store.log_connectivity_event(
                    "SERIAL", "WORKLIST_SENT", "SUCCESS" if ack2 == ACK else "WARNING",
                    f"Sent Variable Serial order for '{sample_id}' ({len(test_codes)} tests) -> {ack2!r}",
                    client_info=port_name,
                )
                return {
                    "success": ack2 == ACK,
                    "transmitted": True,
                    "status": "ACK" if ack2 == ACK else "NAK",
                    "port": port_name,
                    "frame_ascii": preview,
                    "frame_hex": hex_str,
                    "message": f"Variable Serial order transmitted to {port_name} ({'ACK' if ack2 == ACK else 'NAK'}).",
                }
            except Exception as we:
                return {
                    "success": False,
                    "transmitted": False,
                    "status": "ERROR",
                    "port": port_name,
                    "frame_ascii": preview,
                    "frame_hex": hex_str,
                    "message": f"Worklist transmit failed: {we}",
                }

    def stop(self):
        self.is_running = False
        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass


class SelectraBridgeServer:
    """
    Main Middleware Server managing Direct RS-232 Serial COM Port and TCP Socket Listeners.
    """
    _instance: Optional["SelectraBridgeServer"] = None

    @classmethod
    def get_instance(cls) -> Optional["SelectraBridgeServer"]:
        return cls._instance

    def __init__(self, config_path: str = "config.ini"):
        SelectraBridgeServer._instance = self
        self.config_path = config_path
        self.config = AppConfig(config_path)
        self.logger = setup_logger(self.config)
        self.db = DatabaseManager(self.config.db, self.config.analyzer.machine_id)
        self.transformer = ResultTransformer()
        self.parser = ASTMParser()
        self.store = LocalDataStore()
        self.sync_worker = StoreAndForwardSyncWorker(self.config, self.db, self.store)
        self.serial_listener = SelectraSerialListener(
            config=self.config,
            db_manager=self.db,
            transformer=self.transformer,
            parser=self.parser,
            logger=self.logger
        )
        self.server_sock: Optional[socket.socket] = None
        self.is_running = False
        self.tcp_thread: Optional[threading.Thread] = None
        self.serial_thread: Optional[threading.Thread] = None

    def reload_config(self):
        """
        Dynamically reloads configuration settings in real-time,
        reconnecting to the updated database and flushing the offline buffer.
        """
        self.logger.info("--- [CONFIG] Dynamically reloading middleware configuration ---")
        self.config = AppConfig(self.config_path)
        self.db.reconfigure(self.config.db)
        self.sync_worker.reconfigure(self.config, self.db)
        self.serial_listener.config = self.config
        self.serial_listener.db = self.db

        db_ok = self.db.test_connection()
        db_info = f"{self.config.db.host}:{self.config.db.port}/{self.config.db.database}"
        if db_ok:
            self.db.load_mappings(force=True)
            self.logger.info(f"[CONFIG] HHIMS Database online at {db_info}! Triggering instant sync...")
            self.store.log_connectivity_event("DATABASE", "ONLINE", "SUCCESS", f"Connected to HHIMS Database at {db_info}", client_info=db_info)
            threading.Thread(target=self.sync_worker.sync_pending_now, daemon=True).start()
        else:
            self.logger.warning(f"[CONFIG] HHIMS Database at {db_info} remains offline or unreachable.")
            self.store.log_connectivity_event("DATABASE", "OFFLINE", "WARNING", f"HHIMS Database at {db_info} is unreachable", client_info=db_info)

    def start(self):
        self.logger.info("==================================================================")
        self.logger.info("  Dialab Autolyser 450 to HHIMS Middleware Service - Navy Hospital ")
        self.logger.info(f"  Primary Interface:  RS-232 Serial COM Port ({self.config.serial.port} @ {self.config.serial.baudrate}bps)")
        self.logger.info(f"  Secondary Socket:   TCP Listener {self.config.network.host}:{self.config.network.port}")
        self.logger.info(f"  Target Machine ID:  {self.config.analyzer.machine_id} ({self.config.analyzer.name})")
        self.logger.info("==================================================================")
        
        self.store.log_connectivity_event(
            "SYSTEM", "START", "INFO",
            "Dialab Autolyser 450 Navy Middleware Service starting",
            details=f"Machine: {self.config.analyzer.machine_id}",
            client_info=f"COM: {self.config.serial.port} | TCP: {self.config.network.port}"
        )

        # Pre-check database connectivity & load active mappings in background so Serial/TCP listeners bind immediately
        def _startup_db_precheck():
            db_info = f"{self.config.db.host}:{self.config.db.port}/{self.config.db.database}"
            try:
                db_ok = self.db.test_connection()
                if db_ok:
                    self.db.load_mappings(force=True)
                    self.logger.info("Connected to Navy HHIMS MariaDB/MySQL database successfully.")
                    self.store.log_connectivity_event("DATABASE", "ONLINE", "SUCCESS", "Connected to Navy HHIMS MariaDB/MySQL database successfully", client_info=db_info)
                else:
                    self.logger.warning("HHIMS Database offline or unreachable on startup. Offline SQLite caching enabled.")
                    self.store.log_connectivity_event("DATABASE", "OFFLINE", "WARNING", "HHIMS Database unreachable on startup. Offline SQLite buffer active", client_info=db_info)
            except Exception as ex:
                self.logger.warning(f"Startup DB precheck warning: {ex}")

        threading.Thread(target=_startup_db_precheck, name="Startup-DB-Precheck", daemon=True).start()

        # Start Store-and-Forward background worker
        self.sync_worker.start()

        # 1. Start Primary RS-232 Serial COM Port Listener Thread
        self.serial_thread = threading.Thread(
            target=self.serial_listener.run,
            name="Serial-COM-Listener",
            daemon=True
        )
        self.serial_thread.start()

        # 2. Start TCP Socket Listener / Client Connector (if enabled)
        if self.config.network.enabled:
            self.is_running = True
            tcp_role = str(getattr(self.config.network, "tcp_role", "SERVER")).upper()
            remote_host = str(getattr(self.config.network, "remote_host", "") or "").strip()
            remote_port = int(getattr(self.config.network, "remote_port", 5000) or 5000)

            if tcp_role in ("CLIENT", "BOTH") and remote_host:
                threading.Thread(
                    target=self._run_tcp_client_loop,
                    args=(remote_host, remote_port),
                    name=f"TCP-Client-{remote_host}:{remote_port}",
                    daemon=True,
                ).start()

            if tcp_role in ("SERVER", "BOTH"):
                self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

                tcp_info = f"{self.config.network.host}:{self.config.network.port}"
                try:
                    self.server_sock.bind((self.config.network.host, self.config.network.port))
                    self.server_sock.listen(15)
                    self.is_running = True
                    self.logger.info(f"TCP Listener ready on {tcp_info}")
                    self.store.log_connectivity_event("TCP", "LISTENING", "SUCCESS", f"TCP Socket Listener ready on {tcp_info}", client_info=tcp_info)
                except Exception as e:
                    self.logger.warning(f"TCP bind on {tcp_info} failed ({e}). Attempting fallback bind to 0.0.0.0:{self.config.network.port}...")
                    try:
                        self.server_sock.bind(("0.0.0.0", self.config.network.port))
                        self.server_sock.listen(15)
                        self.is_running = True
                        fallback_info = f"0.0.0.0:{self.config.network.port}"
                        self.logger.info(f"TCP Listener ready on fallback address {fallback_info}")
                        self.store.log_connectivity_event("TCP", "LISTENING", "SUCCESS", f"TCP Socket Listener ready on fallback address 0.0.0.0:{self.config.network.port}", client_info=fallback_info)
                    except Exception as fe:
                        self.logger.error(f"TCP listener bind failed: {fe}")
                        self.store.log_connectivity_event("TCP", "ERROR", "ERROR", f"TCP listener bind failed: {fe}", client_info=tcp_info)
            else:
                self.is_running = True
        else:
            self.is_running = True
            self.logger.info("[TCP] TCP Socket Listener disabled in config.ini")
            self.store.log_connectivity_event("TCP", "DISABLED", "INFO", "TCP Socket Listener disabled in config.ini", client_info=f"{self.config.network.host}:{self.config.network.port}")


        try:
            while self.is_running:
                if not self.server_sock:
                    time.sleep(1)
                    continue
                try:
                    client_sock, client_addr = self.server_sock.accept()
                except Exception:
                    break

                handler = SelectraSessionHandler(
                    client_sock=client_sock,
                    client_addr=client_addr,
                    config=self.config,
                    db_manager=self.db,
                    transformer=self.transformer,
                    parser=self.parser,
                    logger=self.logger
                )
                t = threading.Thread(
                    target=handler.handle,
                    name=f"TCPWorker-{client_addr[0]}:{client_addr[1]}",
                    daemon=True
                )
                t.start()

        except KeyboardInterrupt:
            self.logger.info("Shutdown signal received (Ctrl+C).")
        except Exception as e:
            if self.is_running:
                self.logger.error(f"Server exception: {e}", exc_info=True)
        finally:
            self.stop()

    def _run_tcp_client_loop(self, remote_host: str, remote_port: int):
        """
        Active TCP Client connector for 2-PC setups where Dialab Autolyser 450 Operative software
        acts as a TCP Server (e.g., 10.40.14.211:5000). Auto-reconnects every 3 seconds.
        """
        target = f"{remote_host}:{remote_port}"
        last_err_log = 0.0
        self.logger.info(f"[TCP-CLIENT] Starting active TCP client connector -> {target}")
        while self.is_running and self.config.network.enabled:
            sock = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(5.0)
                sock.connect((remote_host, int(remote_port)))
                self.logger.info(f"[TCP-CLIENT] Connected to Dialab Autolyser 450 at {target}")
                self.store.log_connectivity_event(
                    "TCP", "CLIENT_CONNECTED", "SUCCESS",
                    f"Connected as TCP Client to Dialab Autolyser 450 ({target})",
                    client_info=target,
                )
                handler = SelectraSessionHandler(
                    client_sock=sock,
                    client_addr=(remote_host, int(remote_port)),
                    config=self.config,
                    db_manager=self.db,
                    transformer=self.transformer,
                    parser=self.parser,
                    logger=self.logger,
                )
                handler.handle()
            except Exception as e:
                now = time.time()
                if now - last_err_log > 30:
                    self.logger.warning(f"[TCP-CLIENT] Waiting for Autolyser 450 TCP Server at {target}: {e}")
                    self.store.log_connectivity_event(
                        "TCP", "CLIENT_RETRY", "WARNING",
                        f"Waiting for Autolyser 450 at {target}: {e}",
                        client_info=target,
                    )
                    last_err_log = now
            finally:
                if sock:
                    try:
                        sock.close()
                    except Exception:
                        pass
            for _ in range(3):
                if not self.is_running:
                    break
                time.sleep(1.0)

    def get_serial_status(self) -> Dict[str, Any]:
        return {
            "enabled": self.config.serial.enabled,
            "port": self.serial_listener.active_port_name or self.config.serial.port,
            "baudrate": self.config.serial.baudrate,
            "bytesize": self.config.serial.bytesize,
            "parity": self.config.serial.parity,
            "stopbits": self.config.serial.stopbits,
            "status": self.serial_listener.status,
            "detail": self.serial_listener.status_detail
        }

    def stop(self):
        self.is_running = False
        if self.sync_worker:
            self.sync_worker.stop()
        if self.serial_listener:
            self.serial_listener.stop()
        if self.server_sock:
            try:
                self.server_sock.close()
            except Exception:
                pass
        self.db.close()
        self.logger.info("Dialab Autolyser 450 Navy Middleware Service stopped.")
        self.store.log_connectivity_event("SYSTEM", "STOP", "INFO", "Dialab Autolyser 450 Navy Middleware Service stopped")


Autolyser450BridgeServer = SelectraBridgeServer
Autolyser250BridgeServer = SelectraBridgeServer


if __name__ == "__main__":
    config_file = sys.argv[1] if len(sys.argv) > 1 else "config.ini"
    server = SelectraBridgeServer(config_path=config_file)
    server.start()
