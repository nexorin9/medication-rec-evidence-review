"""三路取数适配层。

* A 路：区域平台调阅 GET（`adapters/regional_http.py`，后续任务落盘）
* B 路：本院 HIS 只读视图（`adapters/his_view.py`，后续任务落盘）
* C 路：外院处方文件投递（`adapters/file_drop.py`，本轮已落盘）

三路必须产出逐字段相等的同一内部结构（`base.py` 的 `MedicationEntry`）。
"""

from rxrec.adapters.base import (
    BatchParseResult,
    MedicationEntry,
    ParseLevel,
    ParseWarning,
    SourceIndex,
    SourceRef,
    SourceSummary,
)

__all__ = [
    "BatchParseResult",
    "MedicationEntry",
    "ParseLevel",
    "ParseWarning",
    "SourceIndex",
    "SourceRef",
    "SourceSummary",
]
