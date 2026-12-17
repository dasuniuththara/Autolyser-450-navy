"""
ASTM E1394 / CLSI LIS2-A High-Level Message and Record Parser
Dialab Autolyser 450 & 250 Integration Bridge - Navy Hospital HHIMS Specification
"""

import re
import time
import logging
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any

logger = logging.getLogger("selectra_bridge.astm_parser")


@dataclass
class TestResult:
    sequence: int
    raw_machine_code: str
    clean_machine_code: str
    raw_value: str
    machine_flag: str = ""  # From R record, Field 7 (e.g., H, L, <, >, N)
    units: str = ""
    reference_range: str = ""
    status: str = "F"
    completion_time: str = ""


@dataclass
class SampleOrder:
    sequence: int
    sample_id: str  # LAB_ORDER_ID (Specimen ID / Barcode from 'O' Record, Field 3)
    patient_id: str = ""  # HIN
    patient_name: str = ""
    results: List[TestResult] = field(default_factory=list)


@dataclass
class ASTMSessionData:
    header_sender: str = ""
    message_timestamp: str = ""
    orders: List[SampleOrder] = field(default_factory=list)
    raw_records: List[str] = field(default_factory=list)


class ASTMParser:
    """
    Parses ASTM E1394 record streams into structured data according to Navy Hospital HHIMS specification.
    """

    def __init__(self):
        self.field_sep = "|"
        self.repeat_sep = "\\"
        self.comp_sep = "^"
        self.escape_char = "&"

    def clean_test_code(self, raw_code_field: str) -> str:
        """
        Extracts clean MachineCode from Universal Test ID (Field 3 of 'R' record).
        Handles formats like '^^^GPSL', 'GPSL', '^^^ALSL\\F'.
        """
        if not raw_code_field:
            return ""

        primary_part = raw_code_field.split(self.repeat_sep)[0].strip()
        components = primary_part.split(self.comp_sep)
        non_empty = [c.strip() for c in components if c.strip()]

        if not non_empty:
            return primary_part.strip("^")

        # In Dialab / ASTM standard format is ^^^<CODE> (4th component)
        if len(components) >= 4 and components[3].strip():
            return components[3].strip().upper()

        return non_empty[0].strip().upper()

    def clean_order_id(self, raw_id_field: str) -> str:
        """
        Extracts clean LAB_ORDER_ID (Specimen ID / Barcode) from 'O' record, Field 3.
        Strips surrounding whitespace and Dialab trailing '*' rerun marker.
        """
        if not raw_id_field:
            return ""

        parts = raw_id_field.split(self.comp_sep)
        for part in parts:
            p = part.strip().rstrip("*").strip()
            if p:
                return p
        return raw_id_field.strip().rstrip("*").strip()

    def parse_stream(self, data_stream: str) -> ASTMSessionData:
        """
        Parses raw text stream containing ASTM records.
        """
        session = ASTMSessionData()
        normalized = data_stream.replace("\r\n", "\r").replace("\n", "\r")
        raw_records = [r for r in normalized.split("\r") if r.strip()]
        session.raw_records = raw_records

        current_order: Optional[SampleOrder] = None
        current_patient_hin = ""
        current_patient_name = ""

        for record_str in raw_records:
            record_str = record_str.strip()
            if not record_str:
                continue

            # Header Record (H)
            if record_str.startswith("H"):
                self._parse_header(record_str, session)
                continue

            fields = record_str.split(self.field_sep)
            rec_type = fields[0].strip().upper()

            # Patient Record (P)
            if rec_type == "P":
                # Reset current_order so a new patient block always starts a fresh sample order
                current_order = None
                # P | Sequence | Practice ID | Lab ID (HIN) | Patient ID No. 3 / Name | Patient Name
                raw_pat_id = fields[3].strip() if len(fields) > 3 and fields[3].strip() else (fields[2].strip() if len(fields) > 2 else "")
                current_patient_hin = self.clean_order_id(raw_pat_id) if raw_pat_id else ""
                p_name = fields[5].strip() if len(fields) > 5 else ""
                if not p_name and len(fields) > 4 and fields[4].strip():
                    p_name = fields[4].strip()
                current_patient_name = p_name

            # Order Record (O) -> Field 2 (Specimen ID) / Field 3 (Instrument Specimen ID)
            elif rec_type == "O":
                seq = int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else (len(session.orders) + 1)
                raw_order_id = fields[2].strip() if len(fields) > 2 else ""
                clean_id = self.clean_order_id(raw_order_id)
                if not clean_id and len(fields) > 3 and fields[3].strip():
                    clean_id = self.clean_order_id(fields[3].strip())
                if not clean_id and current_patient_hin:
                    clean_id = current_patient_hin

                current_order = SampleOrder(
                    sequence=seq,
                    sample_id=clean_id,
                    patient_id=current_patient_hin,
                    patient_name=current_patient_name
                )
                session.orders.append(current_order)
                logger.info(f"Parsed Order Record: LAB_ORDER_ID='{clean_id}', Seq={seq}, HIN='{current_patient_hin}'")

            # Result Record (R) -> Field 3 is Test Code, Field 4 is Raw Value, Field 7 is Machine Flag
            elif rec_type == "R":
                if current_order is None:
                    current_order = SampleOrder(
                        sequence=len(session.orders) + 1,
                        sample_id=current_patient_hin or "UNKNOWN_ORDER",
                        patient_id=current_patient_hin,
                        patient_name=current_patient_name
                    )
                    session.orders.append(current_order)

                seq = int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else (len(current_order.results) + 1)

                # Field 3: Machine Test Code (e.g. ^^^GPSL)
                raw_test_code = fields[2].strip() if len(fields) > 2 else ""
                clean_test_code = self.clean_test_code(raw_test_code)

                # Field 4: Raw Result Value
                raw_val = fields[3].strip() if len(fields) > 3 else ""

                # Field 5: Units
                units = fields[4].strip() if len(fields) > 4 else ""

                # Field 6: Reference Range (normalize Dialab 'low^high' -> 'low-high')
                ref_range = fields[5].strip() if len(fields) > 5 else ""
                if "^" in ref_range:
                    rr_parts = [p.strip() for p in ref_range.split("^") if p.strip()]
                    if len(rr_parts) == 2:
                        ref_range = f"{rr_parts[0]}-{rr_parts[1]}"

                # Field 7: Machine Flag (e.g., H, L, <, >, N)
                machine_flag = fields[6].strip() if len(fields) > 6 else ""

                # Field 9: Status (F = Final)
                status = fields[8].strip() if len(fields) > 8 else "F"
                completion_time = fields[12].strip() if len(fields) > 12 else ""

                result = TestResult(
                    sequence=seq,
                    raw_machine_code=raw_test_code,
                    clean_machine_code=clean_test_code,
                    raw_value=raw_val,
                    machine_flag=machine_flag,
                    units=units,
                    reference_range=ref_range,
                    status=status,
                    completion_time=completion_time
                )
                current_order.results.append(result)
                logger.info(
                    f"Parsed Result Record: LAB_ORDER_ID='{current_order.sample_id}', "
                    f"Code='{clean_test_code}', RawValue='{raw_val}', Flag='{machine_flag}', Units='{units}'"
                )

            elif rec_type == "Q":
                # Query Record: Q | Sequence | ^SampleID | ... (Logged to traffic log; not a result record)
                clean_sample_id = self.parse_query_specimen_id(record_str)
                logger.debug(f"Parsed Host Query Record: Sample ID='{clean_sample_id}'")
                session.raw_records.append(record_str)

            elif rec_type == "L":
                logger.debug(f"Parsed Terminator Record: {record_str}")

        return session

    def parse_query_specimen_ids(self, record_str: str) -> List[str]:
        """
        Extracts all specimen / sample IDs from an ASTM 'Q' record (supports single and batch queries).
        Example formats:
            Q|1|^D108||ALL||||||||O
            Q|1|^D108^^^||ALL||||||||O
            Q|1|PAT1^D108||ALL||||||||O
            Q|1|^D108\\^D109||ALL||||||||O
            Q|1|D108||ALL
        """
        fields = record_str.split(self.field_sep)
        if len(fields) <= 2:
            return []

        raw_field = fields[2].strip()
        if not raw_field:
            return []

        specimen_ids: List[str] = []
        seen = set()

        for item in raw_field.split(self.repeat_sep):
            item = item.strip()
            if not item:
                continue

            parts = item.split(self.comp_sep)
            sid = ""
            # Standard ASTM E1394 Q.3 is PatientID^SpecimenID
            if len(parts) >= 2 and parts[1].strip():
                sid = parts[1].strip()
            elif parts[0].strip():
                sid = parts[0].strip()
            else:
                for p in parts:
                    if p.strip():
                        sid = p.strip()
                        break

            if not sid:
                sid = item.strip(self.comp_sep).strip()

            sid = sid.strip().rstrip("*").strip()
            if sid and sid.upper() not in ("ALL", "*") and sid not in seen:
                seen.add(sid)
                specimen_ids.append(sid)

        return specimen_ids

    def parse_query_specimen_id(self, record_str: str) -> str:
        """
        Extracts primary specimen / sample ID from ASTM 'Q' record.
        """
        ids = self.parse_query_specimen_ids(record_str)
        return ids[0] if ids else ""

    def _sanitize_astm_field(self, value: str, max_len: int = 30, allow_caret: bool = False) -> str:
        """Strips ASTM control/delimiter characters to keep outgoing frames structurally safe."""
        if not value:
            return ""
        text = str(value).replace("\r", " ").replace("\n", " ")
        text = text.replace("|", " ").replace("\\", " ").replace("&", " ")
        if not allow_caret:
            text = text.replace("^", " ")
        text = "".join(ch for ch in text if ord(ch) >= 32)
        return " ".join(text.split())[:max_len]

    def _format_astm_dob(self, dob_val: str) -> str:
        """Formats a date string into ASTM YYYYMMDD format."""
        if not dob_val:
            return ""
        digits = re.sub(r"[^0-9]", "", str(dob_val).strip())
        if len(digits) >= 8:
            return digits[:8]
        return ""

    def _format_astm_sex(self, sex_val: str) -> str:
        """Normalizes gender values to ASTM M, F, or U."""
        val = str(sex_val or "").strip().upper()
        if val in ("M", "MALE"):
            return "M"
        if val in ("F", "FEMALE"):
            return "F"
        return "U"

    def _build_patient_and_order_records(
        self,
        seq: int,
        sample_id: str,
        test_codes: List[str],
        hin: str = "",
        patient_name: str = "",
        patient_dob: str = "",
        patient_sex: str = "U",
        priority: str = "R",
        specimen_type: str = "SERUM",
        action_code: str = "N",
        report_type: str = "Q",
        now_str: str = ""
    ) -> List[str]:
        clean_sid = self._sanitize_astm_field(sample_id, max_len=32)
        clean_hin = self._sanitize_astm_field(hin, max_len=20)
        clean_name = self._sanitize_astm_field(patient_name, max_len=30, allow_caret=True)
        clean_dob = self._format_astm_dob(patient_dob)
        clean_sex = self._format_astm_sex(patient_sex)
        clean_prio = "S" if str(priority or "R").strip().upper() in ("S", "STAT", "URGENT", "U") else "R"
        clean_spec = self._sanitize_astm_field(specimen_type or "SERUM", max_len=15).upper() or "SERUM"
        clean_action = (str(action_code or "N").strip().upper()[:1] or "N")
        clean_rtype = (str(report_type or "Q").strip().upper()[:1] or "Q")

        # Deduplicate test codes preserving order
        deduped_codes: List[str] = []
        seen_codes = set()
        for code in test_codes:
            c = self._sanitize_astm_field(code, max_len=15).upper()
            if c and c not in seen_codes:
                seen_codes.add(c)
                deduped_codes.append(c)

        formatted_tests = "\\".join([f"^^^{c}" for c in deduped_codes])
        return [
            f"P|{seq}||{clean_hin}||{clean_name}||{clean_dob}|{clean_sex}\r",
            f"O|1|{clean_sid}||{formatted_tests}|{clean_prio}|{now_str}|||||{clean_action}||||{clean_spec}||||||||||{clean_rtype}\r"
        ]

    def build_astm_query_response(
        self,
        sample_id: str,
        test_codes: List[str],
        hin: str = "",
        patient_name: str = "",
        single_frame: bool = False,
        patient_dob: str = "",
        patient_sex: str = "U",
        priority: str = "R",
        specimen_type: str = "SERUM",
        action_code: str = "N",
        report_type: str = "Q",
        protocol_version: str = "LIS2-A",
        sender_name: str = "Autolyser250Bridge",
        no_order_mode: str = "L_I",
        max_frame_len: int = 240
    ) -> List[bytes]:
        r"""
        Constructs standard ASTM E1381/E1394/LIS2-A response frames for Dialab Autolyser 250 worklist auto-population:
        - Header (H)
        - Patient (P)
        - Order (O) with repeated test codes: ^^^TEST1\^^^TEST2\...
        - Terminator (L|1|N or L|1|I)
        If single_frame=True, packs all records into one <STX>0...<ETX> frame (Selectra Pro XL TCP direct mode).
        Otherwise chunks records exceeding max_frame_len using <ETB>/<ETX>.
        """
        from astm_protocol import split_records_into_frames

        now_str = time.strftime("%Y%m%d%H%M%S")
        clean_sender = self._sanitize_astm_field(sender_name or "MedicconBridge", max_len=24) or "MedicconBridge"
        clean_proto = self._sanitize_astm_field(protocol_version or "LIS2-A", max_len=16) or "LIS2-A"
        records: List[str] = [
            f"H|\\^&|||{clean_sender}|||||||P|{clean_proto}|{now_str}\r"
        ]

        if test_codes:
            records.extend(self._build_patient_and_order_records(
                seq=1,
                sample_id=sample_id,
                test_codes=test_codes,
                hin=hin,
                patient_name=patient_name,
                patient_dob=patient_dob,
                patient_sex=patient_sex,
                priority=priority,
                specimen_type=specimen_type,
                action_code=action_code,
                report_type=report_type,
                now_str=now_str
            ))
            records.append("L|1|N\r")
        else:
            if str(no_order_mode or "L_I").strip().upper() == "O_Y":
                clean_sid = self._sanitize_astm_field(sample_id, max_len=32)
                clean_spec = self._sanitize_astm_field(specimen_type or "SERUM", max_len=15).upper() or "SERUM"
                clean_action = (str(action_code or "N").strip().upper()[:1] or "N")
                records.append("P|1\r")
                records.append(f"O|1|{clean_sid}|||||||||||{clean_action}||||{clean_spec}||||||||||Y\r")
                records.append("L|1|N\r")
            else:
                records.append("L|1|I\r")

        return split_records_into_frames(
            records=records,
            max_frame_data_len=max_frame_len,
            single_frame=single_frame
        )

    def build_batch_astm_query_response(
        self,
        order_entries: List[Dict[str, Any]],
        single_frame: bool = False,
        default_specimen_type: str = "SERUM",
        action_code: str = "N",
        report_type: str = "Q",
        protocol_version: str = "LIS2-A",
        sender_name: str = "Autolyser250Bridge",
        no_order_mode: str = "L_I",
        max_frame_len: int = 240
    ) -> List[bytes]:
        """
        Builds a single ASTM LIS2-A batch response containing multiple Patient/Order blocks
        for a multi-barcode Host Query (e.g., Q|1|^D108\\^D109||ALL).
        """
        from astm_protocol import split_records_into_frames

        if len(order_entries) == 1:
            entry = order_entries[0]
            return self.build_astm_query_response(
                sample_id=entry.get("sample_id", ""),
                test_codes=entry.get("test_codes") or [],
                hin=entry.get("hin", ""),
                patient_name=entry.get("patient_name", ""),
                single_frame=single_frame,
                patient_dob=entry.get("patient_dob", ""),
                patient_sex=entry.get("patient_sex", "U"),
                priority=entry.get("priority", "R"),
                specimen_type=entry.get("specimen_type") or default_specimen_type,
                action_code=action_code,
                report_type=report_type,
                protocol_version=protocol_version,
                sender_name=sender_name,
                no_order_mode=no_order_mode,
                max_frame_len=max_frame_len
            )

        now_str = time.strftime("%Y%m%d%H%M%S")
        clean_sender = self._sanitize_astm_field(sender_name or "MedicconBridge", max_len=24) or "MedicconBridge"
        clean_proto = self._sanitize_astm_field(protocol_version or "LIS2-A", max_len=16) or "LIS2-A"
        records: List[str] = [
            f"H|\\^&|||{clean_sender}|||||||P|{clean_proto}|{now_str}\r"
        ]

        matched_seq = 0
        for entry in order_entries:
            codes = entry.get("test_codes") or []
            if not codes:
                continue
            matched_seq += 1
            records.extend(self._build_patient_and_order_records(
                seq=matched_seq,
                sample_id=entry.get("sample_id", ""),
                test_codes=codes,
                hin=entry.get("hin", ""),
                patient_name=entry.get("patient_name", ""),
                patient_dob=entry.get("patient_dob", ""),
                patient_sex=entry.get("patient_sex", "U"),
                priority=entry.get("priority", "R"),
                specimen_type=entry.get("specimen_type") or default_specimen_type,
                action_code=action_code,
                report_type=report_type,
                now_str=now_str
            ))

        records.append("L|1|N\r" if matched_seq > 0 else "L|1|I\r")
        return split_records_into_frames(
            records=records,
            max_frame_data_len=max_frame_len,
            single_frame=single_frame
        )

    def _parse_header(self, header_str: str, session: ASTMSessionData):
        if len(header_str) >= 2:
            self.field_sep = header_str[1]
            if len(header_str) >= 5:
                delims = header_str[2:5]
                if len(delims) >= 3:
                    self.repeat_sep = delims[0]
                    self.comp_sep = delims[1]
                    self.escape_char = delims[2]

        fields = header_str.split(self.field_sep)
        if len(fields) > 4:
            session.header_sender = fields[4]
        if len(fields) > 13:
            session.message_timestamp = fields[13]
