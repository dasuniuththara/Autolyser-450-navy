"""
Store-and-Forward Background Synchronization Worker
Navy Hospital HHIMS Middleware Integration Specification
"""

import time
import logging
import threading
from typing import Optional

from config import AppConfig
from db_manager import DatabaseManager
from data_store import LocalDataStore

logger = logging.getLogger("selectra_bridge.sync_worker")


class StoreAndForwardSyncWorker:
    """
    Continuously monitors the local SQLite buffer for unsynced results.
    Retries pushing pending records to MariaDB/MySQL every 60 seconds (configurable).
    """

    def __init__(self, config: AppConfig, db_manager: DatabaseManager, data_store: LocalDataStore):
        self.config = config
        self.db = db_manager
        self.store = data_store
        self.is_running = False
        self.worker_thread: Optional[threading.Thread] = None
        self.retry_interval = max(5, self.config.db.retry_interval)

    def start(self):
        if self.is_running:
            return
        self.is_running = True
        self.worker_thread = threading.Thread(
            target=self._run_loop,
            name="StoreAndForwardSyncWorker",
            daemon=True
        )
        self.worker_thread.start()
        logger.info(f"Store-and-Forward Sync Worker started (Retry interval: {self.retry_interval}s).")

    def stop(self):
        self.is_running = False
        logger.info("Store-and-Forward Sync Worker stopped.")

    def reconfigure(self, config: AppConfig, db_manager: DatabaseManager):
        """Updates configurations and DB references for the sync worker."""
        self.config = config
        self.db = db_manager
        self.retry_interval = max(5, self.config.db.retry_interval)
        logger.info(f"Store-and-Forward Sync Worker reconfigured (Target DB: {self.config.db.host}:{self.config.db.port}).")

    def sync_pending_now(self) -> dict:
        """
        Executes an immediate synchronization cycle.
        """
        unsynced = self.store.get_unsynced_results(limit=100)
        if not unsynced:
            return {"synced_count": 0, "failed_count": 0, "message": "No pending results to synchronize."}

        synced_count = 0
        failed_count = 0

        # Check DB connectivity first
        if not self.db.test_connection():
            self.store.log_connectivity_event(
                "SYNC_WORKER", "OFFLINE", "WARNING",
                "HHIMS Database unreachable during sync attempt",
                details=f"{len(unsynced)} pending records remain cached in local SQLite buffer",
                client_info=f"{self.config.db.host}:{self.config.db.port}/{self.config.db.database}"
            )
            return {
                "synced_count": 0,
                "failed_count": len(unsynced),
                "message": "HHIMS database is currently unreachable. Results remain safely cached in local buffer."
            }

        for item in unsynced:
            result_id = item["id"]
            lab_order_id = item["lab_order_id"]
            lab_id = item.get("lab_id")
            machine_code = item.get("machine_code")
            test_value = item["test_value"]
            raw_value = item["raw_value"]
            machine_flag = item["machine_flag"]
            target_test_code = lab_id or machine_code or "UNKNOWN"

            success = self.db.update_hhims_result(
                lab_order_id=lab_order_id,
                lab_id=target_test_code,
                processed_value=test_value,
                machine_flag=machine_flag,
                raw_value=raw_value,
                machine_code=machine_code or "",
                unit=item.get("unit", ""),
                ranges=item.get("reference_range", "")
            )

            if success:
                self.store.mark_result_synced(result_id, status="Updated")
                synced_count += 1
            else:
                self.store.mark_result_pending_error(
                    result_id,
                    reason="Queued for auto-push to Navy HHIMS (awaiting matching HHIMS order)"
                )
                failed_count += 1

        logger.info(f"Sync Cycle Completed: {synced_count} pushed to HHIMS, {failed_count} pending/failed.")
        if synced_count > 0:
            self.store.log_connectivity_event(
                "SYNC_WORKER", "ONLINE", "SUCCESS",
                f"Sync completed: {synced_count} records pushed to HHIMS DB",
                client_info=f"{self.config.db.host}:{self.config.db.port}/{self.config.db.database}"
            )
        return {
            "synced_count": synced_count,
            "failed_count": failed_count,
            "message": f"Processed {len(unsynced)} records: {synced_count} synced to HHIMS, {failed_count} pending."
        }


    def _run_loop(self):
        while self.is_running:
            try:
                unsynced = self.store.get_unsynced_results(limit=50)
                if unsynced:
                    logger.info(f"Store-and-Forward: Found {len(unsynced)} unsynced results. Attempting push to HHIMS...")
                    self.sync_pending_now()
            except Exception as e:
                logger.error(f"Error in sync worker loop: {e}")

            # Sleep in 1s increments for fast responsiveness to stop requests
            for _ in range(self.retry_interval):
                if not self.is_running:
                    break
                time.sleep(1.0)
