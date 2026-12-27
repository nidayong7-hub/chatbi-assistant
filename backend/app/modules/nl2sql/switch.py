"""Opaque, user-bound Track 1 alternatives. Recompute still re-authorizes the dataset."""

import hashlib
import time
import uuid

from pydantic import BaseModel

from app.core.config import get_settings
from app.core.crypto import CredentialCipher, DecryptionError
from app.core.errors import BadRequestError
from app.modules.nl2sql.contracts import Alternative, SemanticFilter, SemanticQuerySpec
from app.modules.nl2sql.entities import Resolution


class SwitchPlan(BaseModel):
    dataset_id: uuid.UUID
    spec: SemanticQuerySpec
    expires: int


def _cipher() -> CredentialCipher:
    secret = get_settings().jwt_secret_key
    return CredentialCipher(hashlib.sha256(("dimension-switch:" + secret).encode()).digest())


def alternatives(
    resolution: Resolution, spec: SemanticQuerySpec, user: uuid.UUID, dataset: uuid.UUID
) -> list[Alternative]:
    result = []
    for choice in resolution.choices:
        for dim, value in choice.alternatives:
            replacement = spec.model_copy(deep=True)
            index = spec.filters.index(choice.predicate)
            replacement.filters[index] = SemanticFilter(field=dim.code, op="eq", value=value)
            plan = SwitchPlan(dataset_id=dataset, spec=replacement, expires=int(time.time()) + 3600)
            result.append(
                Alternative(
                    dimension=dim.code,
                    label=dim.name,
                    recompute_token=_cipher().encrypt(plan.model_dump_json(), aad=str(user)),
                )
            )
    return result


def read_plan(token: str, user: uuid.UUID) -> SwitchPlan:
    try:
        plan = SwitchPlan.model_validate_json(_cipher().decrypt(token, aad=str(user)))
        if plan.expires > time.time():
            return plan
    except (DecryptionError, ValueError):
        pass
    raise BadRequestError("切换方案已失效，请重新提问", code="INVALID_SWITCH")
