"""
Dialab Autolyser 450 Variable Serial Protocol (Fixed-Width RS-232 / STX-EOT)
=============================================================================
Implements bidirectional fixed-width serial/TCP framing for Dialab Autolyser 450:
  - Host-initiated handshake: Host sends <STX> (0x02), Analyzer replies <ACK> (0x06)
  - Report poll commands: 'R' (next report), 'L' (last report retry), 'A' (all/first report)
  - Empty queue response: Analyzer replies <NAK> (0x15)
  - Fixed-width payload layout (configurable):
      Patient Code (15) | List Type (1: T/R) | Sample Type (1: S/U) |
      Report Count (3)  | N x [Test Code (4) + Result Value (7) + Flag (0)] |
      Mod-256 Checksum (3 decimal ASCII digits) + <EOT> (0x04)
"""

import time
import logging
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

from astm_parser import ASTMSessionData, SampleOrder, TestResult

STX = b"\x02"
ETX = b"\x03"
EOT = b"\x04"
ENQ = b"\x05"
ACK = b"\x06"
NAK = b"\x15"
ETB = b"\x17"
CR = b"\r"
LF = b"\n"

logger = logging.getLogger("selectra_bridge.variable_protocol")


@dataclass
class VariableSerialLayout:
    patient_code_len: int = 15
    list_type_len: int = 1
    sample_type_len: int = 1
    report_count_len: int = 3
    test_code_len: int = 4
    result_value_len: int = 7
    flag_len: int = 0
    checksum_len: int = 3

    @property
    def header_len(self) -> int:
        return (
            self.patient_code_len
            + self.list_type_len
            + self.sample_type_len
            + self.report_count_len
        )

    @property
    def block_len(self) -> int:
        return self.test_code_len + self.result_value_len + self.flag_len


def calculate_mod256_checksum(payload: bytes, width: int = 3) -> str:
    """
    Calculates algebraic ASCII byte sum modulo 256 per Dialab Autolyser Variable Serial spec.
    Returns zero-padded 3-digit decimal string by default (or 2-char uppercase hex if width == 2).
    """
    val = sum(payload) % 256
    if width == 2:
        return f"{val:02X}"
    return f"{val:0{max(1, width)}d}"


def validate_variable_frame(
    raw_frame: bytes, layout: Optional[VariableSerialLayout] = None
) -> Tuple[bool, str, bytes]:
    """
    Validates a Dialab Variable Serial frame (STX + payload + Mod-256 checksum + EOT).
    Strips envelope bytes and returns (is_valid, error_message, payload_bytes).
    """
    cfg = layout or VariableSerialLayout()
    frame = bytes(raw_frame or b"")
    if frame.startswith(STX):
        frame = frame[1:]
    # Strip trailing CR/LF and EOT delimiters in any order
    while frame.endswith((CR, LF, EOT)):
        if frame.endswith((CR, LF)):
            frame = frame[:-1]
        elif frame.endswith(EOT):
            frame = frame[:-1]

    if not frame:
        return False, "Empty Variable Serial frame", b""

    if cfg.checksum_len <= 0:
        return True, "", frame

    if len(frame) <= cfg.checksum_len:
        return False, f"Frame shorter than checksum width ({len(frame)} <= {cfg.checksum_len})", b""

    payload = frame[:-cfg.checksum_len]
    received_cs_bytes = frame[-cfg.checksum_len:]
    received_cs = received_cs_bytes.decode("latin1", errors="replace").strip()
    expected_cs = calculate_mod256_checksum(payload, cfg.checksum_len)

    if cfg.checksum_len == 2:
        if received_cs.upper() != expected_cs:
            return False, f"Checksum mismatch (received='{received_cs}', expected='{expected_cs}')", payload
        return True, "", payload

    if not received_cs.isdigit():
        return False, f"Non-numeric Mod-256 checksum '{received_cs}'", payload

    if int(received_cs) != int(expected_cs):
        return False, f"Mod-256 checksum mismatch (received={received_cs}, expected={expected_cs})", payload

    return True, "", payload


def parse_variable_report(
    payload: bytes, layout: Optional[VariableSerialLayout] = None
) -> ASTMSessionData:
    """
    Parses a validated Dialab Variable Serial report payload into an ASTMSessionData object
    so all Navy HHIMS mapping, linearity, quarantine, and Store-and-Forward pipelines apply uniformly.
    """
    cfg = layout or VariableSerialLayout()
    text = payload.decode("latin1", errors="replace")

    pos = 0
    raw_patient = text[pos : pos + cfg.patient_code_len]
    pos += cfg.patient_code_len
    sample_id = raw_patient.strip().rstrip("*").strip() or "UNKNOWN_SAMPLE"

    list_type = text[pos : pos + cfg.list_type_len].strip().upper()
    pos += cfg.list_type_len

    sample_type = text[pos : pos + cfg.sample_type_len].strip().upper()
    pos += cfg.sample_type_len

    count_str = text[pos : pos + cfg.report_count_len].strip()
    pos += cfg.report_count_len

    remaining = text[pos:]
    b_len = max(1, cfg.block_len)
    if count_str.isdigit():
        report_count = int(count_str)
    else:
        report_count = len(remaining) // b_len

    results: List[TestResult] = []
    for idx in range(report_count):
        offset = idx * b_len
        if offset >= len(remaining):
            break
        block = remaining[offset : offset + b_len]
        if len(block) < cfg.test_code_len:
            break
        raw_code = block[: cfg.test_code_len]
        raw_val = block[cfg.test_code_len : cfg.test_code_len + cfg.result_value_len]
        raw_flag = (
            block[cfg.test_code_len + cfg.result_value_len : cfg.test_code_len + cfg.result_value_len + cfg.flag_len]
            if cfg.flag_len > 0
            else ""
        )

        clean_code = raw_code.strip().upper()
        clean_val = raw_val.strip()
        clean_flag = raw_flag.strip()
        if not clean_code and not clean_val:
            continue

        # Normalize Dialab overflow sentinel (e.g. '999999.' fitting 7-char field) -> '999999.900' or keep cleanly
        results.append(
            TestResult(
                sequence=idx + 1,
                raw_machine_code=raw_code.strip(),
                clean_machine_code=clean_code,
                raw_value=clean_val,
                machine_flag=clean_flag or ("STAT" if list_type == "R" else ""),
                units="",
                reference_range="",
                status="F",
            )
        )

    order = SampleOrder(
        sequence=1,
        sample_id=sample_id,
        patient_id=sample_id,
        patient_name="",
        results=results,
    )
    meta_summary = f"VAR_SERIAL|ID={sample_id}|LIST={list_type or 'T'}|SAMPLE={sample_type or 'S'}|N={len(results)}|{text}"
    return ASTMSessionData(
        header_sender="AUTOLYSER450_VAR_SERIAL",
        message_timestamp=time.strftime("%Y%m%d%H%M%S"),
        orders=[order],
        raw_records=[meta_summary],
    )


def build_variable_report_frame(
    sample_id: str,
    results: Iterable[Tuple[str, str]],
    list_type: str = "T",
    sample_type: str = "S",
    layout: Optional[VariableSerialLayout] = None,
) -> bytes:
    """
    Constructs a Dialab Variable Serial report frame:
      <STX> + fixed-width header + N*(code, value) + Mod-256 checksum + <EOT>
    """
    cfg = layout or VariableSerialLayout()
    res_list = list(results)
    p_field = (str(sample_id or "").strip())[: cfg.patient_code_len].ljust(cfg.patient_code_len)
    l_field = (str(list_type or "T").strip().upper() or "T")[: cfg.list_type_len].ljust(cfg.list_type_len)
    s_field = (str(sample_type or "S").strip().upper() or "S")[: cfg.sample_type_len].ljust(cfg.sample_type_len)
    c_field = f"{len(res_list):0{cfg.report_count_len}d}"[-cfg.report_count_len :]

    body_parts = [p_field, l_field, s_field, c_field]
    for item in res_list:
        code = str(item[0] or "").strip().upper()[: cfg.test_code_len].ljust(cfg.test_code_len)
        val = str(item[1] or "").strip()[: cfg.result_value_len].ljust(cfg.result_value_len)
        body_parts.append(code)
        body_parts.append(val)
        if cfg.flag_len > 0:
            flg = (str(item[2]) if len(item) > 2 else "")[: cfg.flag_len].ljust(cfg.flag_len)
            body_parts.append(flg)

    payload = "".join(body_parts).encode("latin1", errors="replace")
    if cfg.checksum_len > 0:
        cs = calculate_mod256_checksum(payload, cfg.checksum_len).encode("ascii")
    else:
        cs = b""
    return STX + payload + cs + EOT


def build_variable_command_frame(cmd: str) -> bytes:
    """Validates and encodes a Dialab Variable Serial poll command ('R', 'L', or 'A')."""
    normalized = str(cmd or "").strip().upper()
    if normalized not in ("R", "L", "A"):
        raise ValueError(f"Unsupported Dialab Variable Serial poll command '{cmd}' (expected R, L, or A)")
    return normalized.encode("ascii")


def build_variable_worklist_frame(
    sample_id: str,
    test_codes: Iterable[str],
    list_type: str = "T",
    sample_type: str = "S",
    layout: Optional[VariableSerialLayout] = None,
) -> bytes:
    """
    Constructs a fixed-width Dialab Variable Serial patient order frame (Host -> Analyzer).
    """
    cfg = layout or VariableSerialLayout()
    clean_codes = [
        str(c or "").strip().upper()[: cfg.test_code_len].ljust(cfg.test_code_len)
        for c in test_codes
        if str(c or "").strip()
    ]
    p_field = (str(sample_id or "").strip())[: cfg.patient_code_len].ljust(cfg.patient_code_len)
    l_field = (str(list_type or "T").strip().upper() or "T")[: cfg.list_type_len].ljust(cfg.list_type_len)
    s_field = (str(sample_type or "S").strip().upper() or "S")[: cfg.sample_type_len].ljust(cfg.sample_type_len)
    c_field = f"{len(clean_codes):0{cfg.report_count_len}d}"[-cfg.report_count_len :]

    payload = (p_field + l_field + s_field + c_field + "".join(clean_codes)).encode("latin1", errors="replace")
    if cfg.checksum_len > 0:
        cs = calculate_mod256_checksum(payload, cfg.checksum_len).encode("ascii")
    else:
        cs = b""
    return STX + payload + cs + EOT


def is_variable_serial_frame(raw_bytes: bytes) -> bool:
    """
    Distinguishes a fixed-width Dialab Variable Serial frame (STX...EOT, no ETX/ETB, no ASTM pipes)
    from an ASTM E1381/E1394 frame.
    """
    if not raw_bytes:
        return False
    if ETX in raw_bytes or ETB in raw_bytes:
        return False
    text = raw_bytes.decode("latin1", errors="replace")
    for marker in ("H|", "P|", "O|", "R|", "Q|", "L|", "MSH|"):
        if marker in text:
            return False
    return STX in raw_bytes and EOT in raw_bytes


def variable_session_to_astm_records(
    session_data: ASTMSessionData,
    sender_name: str = "AUTOLYSER450_VAR_TO_ASTM",
) -> List[str]:
    """
    Converts a parsed Dialab Variable Serial ASTMSessionData object into canonical
    ASTM E1394 (H| / P| / O| / R| / L|) record lines for full ASTM audit trail and interoperability.
    """
    ts = session_data.message_timestamp or time.strftime("%Y%m%d%H%M%S")
    records: List[str] = [f"H|\\^&|||{sender_name}|||||||P|1|{ts}"]
    for o_idx, order in enumerate(session_data.orders, start=1):
        sid = (order.sample_id or "").strip()
        hin = (order.patient_id or sid).strip()
        records.append(f"P|{o_idx}||{hin}")
        test_list = "\\".join(f"^^^{r.clean_machine_code}" for r in order.results if r.clean_machine_code) or "^^^ROUTINE"
        priority = "S" if any((r.machine_flag or "").upper() == "STAT" for r in order.results) else "R"
        records.append(f"O|1|{sid}||{test_list}|{priority}|{ts}")
        for r_idx, res in enumerate(order.results, start=1):
            flg = (res.machine_flag or "N").strip()
            records.append(
                f"R|{r_idx}|^^^{res.clean_machine_code}|{res.raw_value}|{res.units}|{res.reference_range}|{flg}||F||||{ts}"
            )
    records.append("L|1|N")
    return records
