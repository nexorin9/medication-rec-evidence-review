"""单一模型网关：提示词契约、结构化调用、不可达降级。

业务层只从本包取 :class:`ModelGateway` 与降级接口，不接触任何厂商 SDK。
"""

from rxrec.gateway.degrade import (
    assert_not_degraded,
    degradation_header,
    degraded_from_package,
    idempotency_key_for,
    is_normalization_dependent,
    mark_normalization_not_executed,
    run_with_fallback,
)
from rxrec.gateway.model import (
    CallMetadata,
    ModelGateway,
    ModelUnavailableError,
    model_manifest_patch,
)
from rxrec.gateway.prompts import (
    JUDGEMENT_FIELDS,
    JUDGEMENTS_SCHEMA,
    PROMPT_NORMALIZE,
    PROMPT_RECALL,
    validate_judgements,
)

__all__ = [
    "CallMetadata",
    "JUDGEMENT_FIELDS",
    "JUDGEMENTS_SCHEMA",
    "ModelGateway",
    "ModelUnavailableError",
    "PROMPT_NORMALIZE",
    "PROMPT_RECALL",
    "assert_not_degraded",
    "degradation_header",
    "degraded_from_package",
    "idempotency_key_for",
    "is_normalization_dependent",
    "mark_normalization_not_executed",
    "model_manifest_patch",
    "run_with_fallback",
    "validate_judgements",
]
