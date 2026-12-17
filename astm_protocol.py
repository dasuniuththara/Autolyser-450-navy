"""
ASTM E1381 / CLSI LIS2-A Low-Level Framing and Transport Protocol
Dialab Autolyser 450 & 250 Integration Bridge - Navy Hospital HHIMS
"""

from __future__ import annotations
import logging
from typing import List, Tuple

logger = logging.getLogger("selectra_bridge.astm_protocol")

# Control Characters (ASTM E1381 / ASCII)
NUL = b"\x00"
SOH = b"\x01"
STX = b"\x02"  # Start of Text
ETX = b"\x03"  # End of Text (Last frame)
EOT = b"\x04"  # End of Transmission
ENQ = b"\x05"  # Enquiry
ACK = b"\x06"  # Acknowledge
LF  = b"\x0A"  # Line Feed
CR  = b"\x0D"  # Carriage Return
NAK = b"\x15"  # Negative Acknowledge
ETB = b"\x17"  # End of Transmission Block (Intermediate frame)

CRLF = CR + LF


def calculate_checksum(frame_bytes: bytes) -> str:
    """
    Calculates ASTM E1381 2-digit hex checksum.
    The checksum is the sum of characters starting after STX up to and including ETX/ETB, modulo 256.
    """
    chk_sum = sum(frame_bytes) % 256
    return f"{chk_sum:02X}"


def validate_frame(raw_frame: bytes) -> Tuple[bool, str, bytes]:
    """
    Validates an incoming ASTM data frame.
    Supports standard: <STX>[FrameNumber][Data...]<ETX or ETB>[Chk1][Chk2]<CR><LF>
    Also supports permissive variations (single CR/LF without ETX/checksum).
    When an explicit checksum is present and does not match, returns is_valid=False
    along with the extracted payload so callers can send <NAK> or audit permissively.

    Returns:
        (is_valid: bool, error_msg: str, extracted_data: bytes)
    """
    if not raw_frame.startswith(STX):
        return False, "Frame does not start with STX (0x02)", b""

    # Find ETX or ETB
    etx_pos = raw_frame.find(ETX)
    etb_pos = raw_frame.find(ETB)

    end_pos = -1
    if etx_pos != -1 and etb_pos != -1:
        end_pos = min(etx_pos, etb_pos)
    elif etx_pos != -1:
        end_pos = etx_pos
    elif etb_pos != -1:
        end_pos = etb_pos

    if end_pos == -1:
        # Fallback: check if frame ends with CR or LF without ETX
        if raw_frame.endswith(CR) or raw_frame.endswith(LF):
            extracted = raw_frame[1:].strip(CRLF)
            return True, "Permissive frame without ETX", extracted
        return False, "Frame missing ETX (0x03) or ETB (0x17) delimiter", b""

    # Extract data between FrameNumber and ETX/ETB
    # Frame number is char at index 1 if digit, else start from index 1
    if len(raw_frame) > 2 and chr(raw_frame[1]).isdigit():
        extracted_data = raw_frame[2:end_pos]
    else:
        extracted_data = raw_frame[1:end_pos]

    # Checksum validation
    if len(raw_frame) >= end_pos + 3:
        chk_data = raw_frame[1 : end_pos + 1]
        expected_chk = calculate_checksum(chk_data)
        received_chk = raw_frame[end_pos + 1 : end_pos + 3].decode("ascii", errors="ignore").upper()
        if expected_chk != received_chk:
            err_msg = f"Checksum mismatch: expected {expected_chk}, got {received_chk}"
            logger.warning(f"Frame {err_msg}")
            return False, err_msg, extracted_data

    return True, "", extracted_data


def build_frame(frame_number: int, content: str, is_last: bool = True) -> bytes:
    """
    Builds a standard ASTM E1381 frame with STX, frame number, content, ETX/ETB, checksum, and CRLF.
    """
    fn_char = str(frame_number % 8).encode("ascii")
    end_char = ETX if is_last else ETB
    body = fn_char + content.encode("latin1", errors="replace") + end_char
    chk = calculate_checksum(body).encode("ascii")
    return STX + body + chk + CRLF


def split_records_into_frames(
    records: List[str],
    max_frame_data_len: int = 240,
    single_frame: bool = False
) -> List[bytes]:
    """
    Packages ASTM records into valid E1381 frames.
    - Ensures each record terminates with CR.
    - When single_frame=True, packs all records into a single frame #0 (Selectra TCP direct mode).
    - When single_frame=False, numbers frames 1..7,0,1... and chunks any record exceeding
      max_frame_data_len (default 240 bytes) using <ETB> intermediate frames and <ETX> final frame.
    """
    normalized: List[str] = []
    for rec in records:
        if not rec:
            continue
        clean = rec.rstrip("\r\n") + "\r"
        normalized.append(clean)

    if not normalized:
        return []

    if single_frame:
        combined_payload = "".join(normalized)
        return [build_frame(0, combined_payload, is_last=True)]

    chunk_limit = max(32, int(max_frame_data_len or 240))
    frames: List[bytes] = []
    frame_num = 1

    for rec in normalized:
        if len(rec) <= chunk_limit:
            frames.append(build_frame(frame_num, rec, is_last=True))
            frame_num = (frame_num + 1) % 8
        else:
            offset = 0
            total_len = len(rec)
            while offset < total_len:
                chunk = rec[offset : offset + chunk_limit]
                is_last_chunk = (offset + chunk_limit) >= total_len
                frames.append(build_frame(frame_num, chunk, is_last=is_last_chunk))
                frame_num = (frame_num + 1) % 8
                offset += chunk_limit

    return frames
