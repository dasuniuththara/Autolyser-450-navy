"""
Data Transformation & Linearity Validation Logic for Selectra Pro XL
Navy Hospital HHIMS Middleware Integration Specification
"""

import re
import logging
from dataclasses import dataclass
from typing import Optional, Tuple

logger = logging.getLogger("selectra_bridge.transformer")


@dataclass
class MappingRule:
    machine_code: str
    lab_id: str
    no_decimals: int
    linearity_low: Optional[float]
    linearity_high: Optional[float]
    machine_id: str = "AL250"
    active: int = 1
    allow_order: int = 1


@dataclass
class TransformedResult:
    machine_code: str
    lab_id: str
    raw_value: str
    processed_value: str
    numeric_value: Optional[float]
    machine_flag: str  # 'Low Linearity', 'High Linearity', or parsed machine flag (e.g. 'H', 'L', 'NORMAL')
    is_valid: bool
    message: str = ""


class ResultTransformer:
    """
    Applies rounding, linearity validation, and formatting based on Navy Hospital HHIMS mapping rules.
    """

    @staticmethod
    def extract_numeric(raw_val: str) -> Tuple[Optional[float], Optional[str]]:
        """
        Extracts numeric float value and any existing prefix (<, >, <=, >=, etc.) from raw string.
        """
        if not raw_val or not raw_val.strip():
            return None, None

        cleaned = raw_val.strip()
        match = re.search(r"([<>]=?|\+|-)?\s*([0-9]+(?:\.[0-9]+)?)", cleaned)
        if match:
            prefix = match.group(1)
            num_str = match.group(2)
            try:
                val = float(num_str)
                return val, prefix
            except ValueError:
                pass
        
        return None, None

    def transform(
        self,
        raw_value: str,
        rule: MappingRule,
        parsed_machine_flag: str = ""
    ) -> TransformedResult:
        """
        Transforms raw analyzer value according to Navy Hospital HHIMS business rules:
          1. Rounding: convert raw value to float and round to rule.no_decimals.
          2. Linearity Check:
             - If RawValue < LinearityRangeLow: set MachineFlag to "Low Linearity" and prefix result with '<'.
             - If RawValue > LinearityRangeHigh: set MachineFlag to "High Linearity" and prefix result with '>'.
             - Otherwise: use parsed machine flag or "NORMAL".
        """
        raw_clean = raw_value.strip()
        num_val, existing_prefix = self.extract_numeric(raw_clean)

        if raw_clean.startswith("999999") or (num_val is not None and abs(num_val) >= 999999.0):
            logger.warning(
                f"Dialab overflow/photometric error sentinel '{raw_value}' for MachineCode '{rule.machine_code}'. Quarantining result."
            )
            return TransformedResult(
                machine_code=rule.machine_code,
                lab_id=rule.lab_id,
                raw_value=raw_value,
                processed_value=raw_clean,
                numeric_value=None,
                machine_flag="ANALYZER_ERROR",
                is_valid=False,
                message="Dialab overflow/photometric error (999999.900) — rerun required"
            )

        if num_val is None:
            # Qualitative or non-numeric raw value (e.g., POSITIVE, REACTIVE)
            logger.warning(
                f"Non-numeric raw value '{raw_value}' for MachineCode '{rule.machine_code}'. Preserving raw string."
            )
            return TransformedResult(
                machine_code=rule.machine_code,
                lab_id=rule.lab_id,
                raw_value=raw_value,
                processed_value=raw_clean,
                numeric_value=None,
                machine_flag=parsed_machine_flag or "NON_NUMERIC",
                is_valid=True,
                message="Preserved non-numeric value"
            )

        # 1. Rounding Logic
        decimals = max(0, int(rule.no_decimals if rule.no_decimals is not None else 2))
        rounded_val = round(num_val, decimals)

        if decimals == 0:
            formatted_num = f"{int(rounded_val)}"
        else:
            formatted_num = f"{rounded_val:.{decimals}f}"

        # 2. Linearity Check & Machine Flag Assignment
        machine_flag = parsed_machine_flag.strip() if parsed_machine_flag else "NORMAL"
        prefix = existing_prefix or ""

        # Low Linearity Check
        if rule.linearity_low is not None and num_val < rule.linearity_low:
            machine_flag = "Low Linearity"
            prefix = "<"
            logger.info(
                f"Test {rule.machine_code} (LABID: {rule.lab_id}): RawValue {num_val} < LinearityLow {rule.linearity_low}. Set flag='Low Linearity' and prefix='<'"
            )

        # High Linearity Check
        elif rule.linearity_high is not None and num_val > rule.linearity_high:
            machine_flag = "High Linearity"
            prefix = ">"
            logger.info(
                f"Test {rule.machine_code} (LABID: {rule.lab_id}): RawValue {num_val} > LinearityHigh {rule.linearity_high}. Set flag='High Linearity' and prefix='>'"
            )

        # Build final processed value string
        if prefix and not formatted_num.startswith(prefix):
            processed_str = f"{prefix}{formatted_num}"
        else:
            processed_str = formatted_num

        return TransformedResult(
            machine_code=rule.machine_code,
            lab_id=rule.lab_id,
            raw_value=raw_value,
            processed_value=processed_str,
            numeric_value=rounded_val,
            machine_flag=machine_flag,
            is_valid=True,
            message="Transformed and validated successfully"
        )
