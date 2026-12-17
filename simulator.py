"""
Dialab Autolyser 450 Analyzer Simulator
Simulates ASTM E1381/E1394 data transmissions over TCP and Serial COM Ports to test the Navy Hospital Middleware Bridge.
"""

import sys
import time
import socket
import logging
from typing import Optional, Dict, Any, List

import serial

from astm_protocol import (
    ENQ, ACK, NAK, EOT, STX, ETX, ETB, CR, LF, CRLF, build_frame, validate_frame
)
from dialab_variable_protocol import build_variable_report_frame, VariableSerialLayout

logger = logging.getLogger("simulator")



def generate_sample_records(
    sample_order_id: str = "261186*",
    patient_hin: str = "PHN-883492"
) -> list:
    timestamp = time.strftime("%Y%m%d%H%M%S")
    return [
        f"H|\\^&|||AUTOLYSER450^1.0|||||||P|1394-97|{timestamp}",
        f"P|1||{patient_hin}||PERERA^KASUN||19820410|M|||||DR_SILVA",
        f"O|1|{sample_order_id}||^^^ROUTINE|R|{timestamp}|||||A",
        # Result 1: GLU (Glucose) -> Normal (105.42 -> rounds to 105)
        f"R|1|^^^GLU|105.42|mg/dL|70-115|N||F||OP01||{timestamp}",
        # Result 2: GPT (ALT/SGPT) -> High Linearity (650.0 > 600.0)
        f"R|2|^^^GPT|650.0|U/L|0-41|H||F||OP01||{timestamp}",
        # Result 3: CREE (Serum Creatinine) -> Low Linearity (0.05 < 0.10)
        f"R|3|^^^CREE|0.05|mg/dL|0.67-1.17|L||F||OP01||{timestamp}",
        # Result 4: ALPI -> Dialab overflow/photometric error sentinel (quarantined)
        f"R|4|^^^ALPI|999999.900|U/L|53-128|E||F||OP01||{timestamp}",
        # Result 5: UNMAPPED_TEST -> Missing Mapping
        f"R|5|^^^XYZ_UNMAPPED|99.9|U/L||||F||OP01||{timestamp}",
        "L|1|N"
    ]


def simulate_analyzer_run(
    host: str = "127.0.0.1",
    port: int = 5001,
    sample_order_id: str = "261186*",
    patient_hin: str = "PHN-883492"
):
    """
    Simulates a Dialab Autolyser 450 transmission over TCP/IP socket.
    """
    logger.info(f"Connecting to Dialab Autolyser 450 Middleware on {host}:{port} via TCP...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(10.0)

    try:
        sock.connect((host, port))
        logger.info("Connected to middleware server.")

        # 1. Send ENQ (Session Initiation)
        logger.info(">> Sending <ENQ> to request ASTM transmission session...")
        sock.sendall(ENQ)
        resp = sock.recv(1)
        if resp != ACK:
            logger.error(f"Expected <ACK> (0x06) from server, but got: {resp!r}")
            return
        logger.info("<< Received <ACK> from middleware. Handshake successful.")

        # 2. Build ASTM Records
        records = generate_sample_records(sample_order_id, patient_hin)

        # 3. Send frames one by one with ASTM checksums
        for idx, rec in enumerate(records, start=1):
            frame_data = rec + "\r"
            frame_bytes = build_frame(frame_number=idx, content=frame_data, is_last=True)
            
            logger.info(f">> Sending Frame #{idx % 8}: {frame_data.strip()}")
            sock.sendall(frame_bytes)

            resp = sock.recv(1)
            if resp == ACK:
                logger.info(f"<< Received <ACK> for Frame #{idx % 8}")
            else:
                logger.error(f"<< Received <NAK> or error: {resp!r} for Frame #{idx % 8}")
                break
            time.sleep(0.05)

        # 4. Send EOT (End of Transmission)
        logger.info(">> Sending <EOT> to conclude transmission...")
        sock.sendall(EOT)
        time.sleep(0.5)
        logger.info("TCP Simulation completed successfully.")

    except Exception as e:
        logger.error(f"Simulation failed: {e}", exc_info=True)
    finally:
        sock.close()


def simulate_analyzer_serial_run(
    port: str = "COM2",
    baudrate: int = 9600,
    sample_order_id: str = "261186*",
    patient_hin: str = "PHN-883492"
):
    """
    Simulates a Dialab Autolyser 450 transmission over a Serial COM port.
    """
    logger.info(f"Connecting to Dialab Autolyser 450 Middleware on Serial {port} @ {baudrate} bps...")
    ser = None
    try:
        ser = serial.Serial(port=port, baudrate=baudrate, timeout=5.0)
        logger.info(f"Opened serial port {port}.")

        # 1. Send ENQ
        logger.info(">> Sending <ENQ> over Serial...")
        ser.write(ENQ)
        ser.flush()
        resp = ser.read(1)
        if resp != ACK:
            logger.error(f"Expected <ACK> from serial bridge, got {resp!r}")
            return
        logger.info("<< Received <ACK> over Serial.")

        # 2. Build ASTM Records
        records = generate_sample_records(sample_order_id, patient_hin)

        # 3. Send frames
        for idx, rec in enumerate(records, start=1):
            frame_data = rec + "\r"
            frame_bytes = build_frame(frame_number=idx, content=frame_data, is_last=True)
            logger.info(f">> Sending Serial Frame #{idx % 8}: {frame_data.strip()}")
            ser.write(frame_bytes)
            ser.flush()

            resp = ser.read(1)
            if resp == ACK:
                logger.info(f"<< Received <ACK> for Frame #{idx % 8}")
            else:
                logger.error(f"<< Received <NAK> or error: {resp!r} for Frame #{idx % 8}")
                break
            time.sleep(0.05)

        # 4. Send EOT
        logger.info(">> Sending <EOT> over Serial...")
        ser.write(EOT)
        ser.flush()
        time.sleep(0.5)
        logger.info("Serial Simulation completed successfully.")

    except Exception as e:
        logger.error(f"Serial simulation failed: {e}", exc_info=True)
    finally:
        if ser:
            try:
                ser.close()
            except Exception:
                pass


def _parse_worklist_response_records(raw_records: List[str], requested_sample_id: str) -> Dict[str, Any]:
    """Extracts ticked tests, patient info, and terminator status from ASTM host response records."""
    hin = ""
    patient_name = ""
    patient_dob = ""
    patient_sex = "U"
    echoed_sample_id = ""
    priority = "R"
    specimen_type = "SERUM"
    ticked_tests: List[str] = []
    terminator_code = ""

    for chunk in raw_records:
        for line in chunk.replace("\r\n", "\r").replace("\n", "\r").split("\r"):
            line = line.strip()
            if not line:
                continue
            fields = line.split("|")
            rec_type = fields[0].strip().upper()
            if rec_type == "P":
                hin = fields[3].strip() if len(fields) > 3 else ""
                patient_name = fields[5].strip() if len(fields) > 5 else ""
                patient_dob = fields[7].strip() if len(fields) > 7 else ""
                patient_sex = fields[8].strip() if len(fields) > 8 else "U"
            elif rec_type == "O":
                echoed_sample_id = fields[2].strip() if len(fields) > 2 else ""
                tests_raw = fields[4].strip() if len(fields) > 4 else ""
                for item in tests_raw.split("\\"):
                    item = item.strip()
                    if not item:
                        continue
                    parts = [p.strip() for p in item.split("^") if p.strip()]
                    if parts:
                        code = parts[-1].upper()
                        if code not in ticked_tests:
                            ticked_tests.append(code)
                if len(fields) > 5 and fields[5].strip():
                    priority = fields[5].strip().upper()
                if len(fields) > 15 and fields[15].strip():
                    specimen_type = fields[15].strip().upper()
            elif rec_type == "L":
                terminator_code = fields[2].strip().upper() if len(fields) > 2 else "N"

    return {
        "sample_id": requested_sample_id,
        "echoed_sample_id": echoed_sample_id,
        "hin": hin,
        "patient_name": patient_name,
        "patient_dob": patient_dob,
        "patient_sex": patient_sex,
        "priority": priority,
        "specimen_type": specimen_type,
        "ticked_tests": ticked_tests,
        "terminator_code": terminator_code or "N"
    }


def simulate_host_query_tcp(
    host: str = "127.0.0.1",
    port: int = 5001,
    sample_id: str = "261186",
    protocol_version: str = "LIS2-A",
    timeout: float = 5.0
) -> Dict[str, Any]:
    """
    Simulates a Dialab Autolyser 450 barcode scan performing a live ASTM E1381/E1394
    Host Query (Q|1|^<sample_id>) over TCP and receiving the bridge's H/P/O/L order download.
    """
    start_ts = time.time()
    timestamp = time.strftime("%Y%m%d%H%M%S")
    query_records = [
        f"H|\\^&|||AUTOLYSER450^1.0|||||||P|{protocol_version}|{timestamp}\r",
        f"Q|1|^{sample_id}||ALL||||||||O\r",
        "L|1|N\r"
    ]

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    frames_sent = 0
    frames_received: List[str] = []
    decoded_records: List[str] = []
    checksum_ok = True

    try:
        sock.connect((host, port))

        # 1. Initiate Host Query session: ENQ -> ACK
        sock.sendall(ENQ)
        resp = sock.recv(16)
        if ACK not in resp:
            return {
                "success": False,
                "error": f"Expected <ACK> to <ENQ>, got {resp!r}",
                "sample_id": sample_id,
                "ticked_tests": []
            }

        # 2. Send H, Q, L frames
        for idx, rec in enumerate(query_records, start=1):
            frame_bytes = build_frame(idx, rec, is_last=True)
            sock.sendall(frame_bytes)
            frames_sent += 1
            f_ack = sock.recv(16)
            if ACK not in f_ack:
                return {
                    "success": False,
                    "error": f"Expected <ACK> for query frame #{idx}, got {f_ack!r}",
                    "sample_id": sample_id,
                    "ticked_tests": []
                }

        # 3. End query upload with EOT
        sock.sendall(EOT)

        # 4. Receive bridge's worklist download (ENQ -> ACK -> STX frames -> EOT)
        rx_buf = bytearray()
        done = False
        deadline = time.time() + timeout
        while not done and time.time() < deadline:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            rx_buf.extend(chunk)

            while rx_buf:
                if rx_buf[0:1] == ENQ:
                    rx_buf.pop(0)
                    sock.sendall(ACK)
                    continue
                if rx_buf[0:1] == EOT:
                    rx_buf.pop(0)
                    done = True
                    break
                if rx_buf[0:1] == STX:
                    etx_pos = rx_buf.find(ETX)
                    etb_pos = rx_buf.find(ETB)
                    end_pos = min([p for p in (etx_pos, etb_pos) if p != -1], default=-1)
                    if end_pos == -1 or len(rx_buf) < end_pos + 3:
                        break
                    frame_end = end_pos + 3
                    if rx_buf[frame_end:frame_end + 2] == CRLF:
                        frame_end += 2
                    elif rx_buf[frame_end:frame_end + 1] in (CR, LF):
                        frame_end += 1

                    frame_bytes = bytes(rx_buf[:frame_end])
                    del rx_buf[:frame_end]
                    is_valid, _, extracted = validate_frame(frame_bytes)
                    if not is_valid:
                        checksum_ok = False
                    text = extracted.decode("latin1", errors="replace")
                    decoded_records.append(text)
                    frames_received.append(
                        frame_bytes.decode("latin1", errors="replace")
                        .replace("\x02", "<STX>").replace("\x03", "<ETX>").replace("\x17", "<ETB>")
                        .replace("\r", "\\r").replace("\n", "\\n")
                    )
                    sock.sendall(ACK if is_valid else NAK)
                    continue
                rx_buf.pop(0)

        parsed = _parse_worklist_response_records(decoded_records, sample_id)
        parsed.update({
            "success": True,
            "checksum_ok": checksum_ok,
            "frames_sent": frames_sent,
            "frames_received": frames_received,
            "decoded_records": [r.strip() for r in decoded_records if r.strip()],
            "roundtrip_ms": round((time.time() - start_ts) * 1000.0, 2)
        })
        return parsed
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "sample_id": sample_id,
            "ticked_tests": [],
            "frames_received": frames_received
        }
    finally:
        sock.close()


def simulate_host_query_serial(
    port: str = "COM2",
    baudrate: int = 9600,
    sample_id: str = "D108",
    timeout: float = 5.0
) -> Dict[str, Any]:
    """
    Simulates a Dialab Autolyser 450 PSID barcode scan Host Query over RS-232 Serial COM Port.
    """
    start_ts = time.time()
    timestamp = time.strftime("%Y%m%d%H%M%S")
    query_records = [
        f"H|\\^&|||Autolyser450^1.0|||||||P|LIS2-A|{timestamp}\r",
        f"Q|1|^{sample_id}||ALL||||||||O\r",
        "L|1|N\r"
    ]
    ser = None
    frames_sent = 0
    frames_received: List[str] = []
    decoded_records: List[str] = []
    checksum_ok = True

    try:
        ser = serial.Serial(port=port, baudrate=baudrate, timeout=timeout)
        ser.write(ENQ)
        ser.flush()
        if ser.read(1) != ACK:
            return {"success": False, "error": "Expected <ACK> to <ENQ> on serial", "sample_id": sample_id, "ticked_tests": []}

        for idx, rec in enumerate(query_records, start=1):
            ser.write(build_frame(idx, rec, is_last=True))
            ser.flush()
            frames_sent += 1
            if ser.read(1) != ACK:
                return {"success": False, "error": f"No <ACK> for serial frame #{idx}", "sample_id": sample_id, "ticked_tests": []}

        ser.write(EOT)
        ser.flush()

        rx_buf = bytearray()
        done = False
        deadline = time.time() + timeout
        while not done and time.time() < deadline:
            waiting = ser.in_waiting
            chunk = ser.read(max(waiting, 1))
            if not chunk:
                continue
            rx_buf.extend(chunk)
            while rx_buf:
                if rx_buf[0:1] == ENQ:
                    rx_buf.pop(0)
                    ser.write(ACK)
                    ser.flush()
                    continue
                if rx_buf[0:1] == EOT:
                    rx_buf.pop(0)
                    done = True
                    break
                if rx_buf[0:1] == STX:
                    crlf_pos = rx_buf.find(CRLF)
                    if crlf_pos == -1:
                        break
                    frame_bytes = bytes(rx_buf[:crlf_pos + 2])
                    del rx_buf[:crlf_pos + 2]
                    is_valid, _, extracted = validate_frame(frame_bytes)
                    if not is_valid:
                        checksum_ok = False
                    text = extracted.decode("latin1", errors="replace")
                    decoded_records.append(text)
                    frames_received.append(
                        frame_bytes.decode("latin1", errors="replace")
                        .replace("\x02", "<STX>").replace("\x03", "<ETX>").replace("\x17", "<ETB>")
                        .replace("\r", "\\r").replace("\n", "\\n")
                    )
                    ser.write(ACK if is_valid else NAK)
                    ser.flush()
                    continue
                rx_buf.pop(0)

        parsed = _parse_worklist_response_records(decoded_records, sample_id)
        parsed.update({
            "success": True,
            "checksum_ok": checksum_ok,
            "frames_sent": frames_sent,
            "frames_received": frames_received,
            "decoded_records": [r.strip() for r in decoded_records if r.strip()],
            "roundtrip_ms": round((time.time() - start_ts) * 1000.0, 2)
        })
        return parsed
    except Exception as e:
        return {"success": False, "error": str(e), "sample_id": sample_id, "ticked_tests": []}
    finally:
        if ser:
            try:
                ser.close()
            except Exception:
                pass


def simulate_variable_serial_tcp(
    host: str = "127.0.0.1",
    port: int = 5001,
    sample_order_id: str = "261500",
    list_type: str = "T",
    sample_type: str = "S",
) -> Dict[str, Any]:
    """
    Simulates a Dialab Autolyser 450 Variable Serial fixed-width report transmission
    (<STX> + 15/1/1/3/N*(4+7) + Mod-256 Checksum + <EOT>) over TCP.
    """
    frame = build_variable_report_frame(
        sample_id=sample_order_id,
        results=[
            ("GLU", "105.42"),
            ("GPT", "650.0"),
            ("CREE", "0.05"),
            ("ALPI", "999999"),
            ("XYZ1", "99.9"),
        ],
        list_type=list_type,
        sample_type=sample_type,
        layout=VariableSerialLayout(),
    )
    logger.info(f"Sending Dialab Variable Serial frame ({len(frame)} bytes) to {host}:{port}...")
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(frame)
        ack = sock.recv(16)
    return {
        "success": ack == ACK,
        "ack_received": ack == ACK,
        "ack_hex": ack.hex(),
        "frame_length": len(frame),
        "frame_preview": frame[1:-1].decode("latin1", errors="replace"),
        "sample_id": sample_order_id,
    }


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "tcp"
    if mode.lower() == "serial":
        port = sys.argv[2] if len(sys.argv) > 2 else "COM2"
        baud = int(sys.argv[3]) if len(sys.argv) > 3 else 9600
        simulate_analyzer_serial_run(port=port, baudrate=baud)
    elif mode.lower() == "query_tcp":
        host = sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1"
        port = int(sys.argv[3]) if len(sys.argv) > 3 else 5000
        sample = sys.argv[4] if len(sys.argv) > 4 else "D108"
        print(simulate_host_query_tcp(host=host, port=port, sample_id=sample))
    elif mode.lower() == "query_serial":
        port = sys.argv[2] if len(sys.argv) > 2 else "COM2"
        baud = int(sys.argv[3]) if len(sys.argv) > 3 else 9600
        sample = sys.argv[4] if len(sys.argv) > 4 else "D108"
        print(simulate_host_query_serial(port=port, baudrate=baud, sample_id=sample))
    else:
        host = sys.argv[2] if len(sys.argv) > 2 else "127.0.0.1"
        port = int(sys.argv[3]) if len(sys.argv) > 3 else 5000
        simulate_analyzer_run(host=host, port=port)
