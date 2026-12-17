import sqlite3
from data_store import LocalDataStore, NAVY_AUTOLYSER450_MAPPINGS

store = LocalDataStore()
with store._get_conn() as conn:
    cursor = conn.cursor()
    cursor.execute("DELETE FROM local_mappings WHERE UPPER(machine_id) IN ('SELPROXL', 'SELECTRA', 'AL250')")
    conn.commit()

count = store.load_preset_autolyser450_mappings()

conn = sqlite3.connect(store.db_path)
total = conn.execute("SELECT COUNT(*) FROM local_mappings WHERE active = 1").fetchone()[0]
conn.close()
print(f"Successfully seeded {count} official Navy Hospital Dialab Autolyser 450 mappings (total active={total}, defined={len(NAVY_AUTOLYSER450_MAPPINGS)}) into {store.db_path}!")
