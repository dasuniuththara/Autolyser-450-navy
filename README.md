# Dialab Autolyser 450 & 250 — Navy Hospital HHIMS Bridge

Standalone ASTM E1381/E1394 middleware bridge and management dashboard connecting **Dialab Autolyser 450** and **Dialab Autolyser 250** biochemistry analyzers directly to **Navy Hospital HHIMS (MariaDB/MySQL)** with bidirectional worklist host-query, store-and-forward offline recovery, and hardened local security.

---

## Architecture Overview

1. **Dual Hardware Ingestion (`bridge_server.py`, `astm_protocol.py`)**:
   - Simultaneous RS-232 Serial COM Port listener (`9600` bps, `8-N-1`) and TCP/IP ASTM socket listener.
   - Handles `<ETB>` mid-word frame continuations, trailing `*` barcode trimming, mid-frame `<ENQ>` resets, and Welisara Navy `P|`-only patient frames (with or without explicit `O|` records).
2. **Parser & Clinical Validation (`astm_parser.py`, `transformer.py`)**:
   - Decimal rounding (`NoDecimals`), linearity `<Low` / `>High` flagging, `^` reference range normalization (`0.000^37.000` -> `0.000-37.000`).
   - Automatic quarantine of Dialab overflow/photometric error sentinels (`999999.900`) as `QUARANTINED` (never pushed to HHIMS).
3. **Navy HHIMS Auto-Transfer & Bidirectional Worklist (`db_manager.py`, `sync_worker.py`, `data_store.py`)**:
   - **Worklist Pull:** Queries `lab_order` + `lab_order_items` + `patient` and `hims_orders` (`barcodeid`) and replies with ASTM `H->P->O->L` auto-tick test download.
   - **Result Push:** Updates `lab_order_items` (`testvalue`, `testunit`, `Ref_range`, `status='Available'`) dynamically.
   - **Auto-Transfer Engine:** Pushes valid results immediately and automatically retries queued `PENDING` rows every `15s` with a `10s` offline circuit-breaker cooldown.
   - **Preloaded 23 Dialab Mappings:** `ALB=33`, `ALPI=36`, `AMYI=42`, `BIDD=77`, `BILT=137`, `CAAS=138`, `CHO=139`, `CK=66`, `CREE=71`, `CRP=68`, `CRPN=68`, `GGT=86`, `GLU=80` (with automatic `125`/`128` RBS/PPBS fallback), `GOT=49`, `GPT=39`, `HDL=90`, `LDLC=141`, `PHO=121`, `PT=1081`, `TCR=142`, `TRI=144`, `UAT=149`, `URE=1080`.
4. **Hardened Security (`security.py`, `web_server.py`, `config.py`)**:
   - Bundled-only UI (`_MEIPASS/ui` inside compiled `.exe`) + static path `403` whitelist (blocks `config.ini`, `.db`, `.py` reads over HTTP).
   - Web UI bound to `127.0.0.1` (`web_ui_host = 127.0.0.1`) with `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff`.
   - PBKDF2-HMAC-SHA256 Admin PIN lock (`X-Admin-Token` ephemeral HMAC tokens) guarding all configuration/mapping writes.
   - Windows `CryptProtectData` DPAPI (`ENC:DPAPI:...`) + portable HMAC-authenticated (`ENC:V1:...`) password encryption.

---

## Autolyser 450 vs Autolyser 250 Configuration Presets

| Parameter | Dialab Autolyser 450 | Dialab Autolyser 250 |
|---|---|---|
| Example Config | `config.autolyser450.example.ini` | `config.autolyser250.example.ini` |
| Machine ID | `AL450` | `AL250` |
| RS-232 COM Port | `COM2 @ 9600` (8-N-1) | `COM3 @ 9600` (8-N-1) |
| ASTM TCP Port | `0.0.0.0:5001` | `0.0.0.0:5002` |
| Web UI URL | `http://127.0.0.1:5156` | `http://127.0.0.1:5155` |
| HHIMS Server | `10.40.3.52:3306 / hhims_navy_new` | `10.40.3.52:3306 / hhims_navy_new` |
| Build Spec | `Autolyser_450_Navy_Bridge.spec` | `Autolyser_250_Navy_Bridge.spec` |

---

## Running Tests & Building Standalone Executables

```powershell
# 1. Install runtime & build dependencies
pip install pyserial pymysql pyinstaller

# 2. Seed clean SQLite mappings (optional; also seeded automatically on first run)
python seed_mappings.py

# 3. Copy the matching example config to config.ini and set your DB password
copy config.autolyser450.example.ini config.ini

# 4. Run full automated unit test suite (36 tests)
python test_bridge_logic.py

# 5. Build hardened standalone executable (optimize=2 bytecode, UI compiled inside)
pyinstaller --clean --noconfirm Autolyser_450_Navy_Bridge.spec
# or for Autolyser 250:
pyinstaller --clean --noconfirm Autolyser_250_Navy_Bridge.spec
```
