"""Bounded SiliconFlow text classification using the pinned OCR model.

The adapter deliberately shares SiliconFlow's single-dispatch transport,
strict response envelope, dated token prices, credential isolation, and
sanitized failures. It never retries and never selects another model.
"""

from finance_receipts.providers import siliconflow_ocr
from finance_receipts.providers.base import (
    ClassificationCandidate,
    DocumentKind,
    ProviderPayloadError,
    canonical_uuid,
)
from finance_receipts.providers.glm_flash import (
    CLASSIFICATION_SYSTEM_PROMPT,
    MAX_CLASSIFICATION_CONTENT_CHARACTERS,
    MAX_CLASSIFIER_OUTPUT_TOKENS,
    _classification_content,
    _load_json,
    _message_content,
    _validate_credentials_reader,
)
from finance_receipts.security.credentials import CredentialReader


class SiliconFlowClassifier:
    """Text-only, fixed-model classifier; runtime owns recovery decisions."""

    provider = "siliconflow"
    model = siliconflow_ocr.DEFAULT_MODEL

    def __init__(self, credentials: CredentialReader) -> None:
        _validate_credentials_reader(credentials)
        self._credentials = credentials

    def __repr__(self) -> str:
        return (
            "SiliconFlowClassifier(provider='siliconflow', "
            "model='Qwen/Qwen3.5-9B')"
        )

    def estimate_max_cost_fen(
        self,
        ocr_text: str,
        candidates: tuple[DocumentKind, ...],
    ) -> int:
        _classification_content(ocr_text, candidates)
        return siliconflow_ocr.budget_fen(
            siliconflow_ocr.usd_cost(
                siliconflow_ocr.MAX_INPUT_TOKENS,
                MAX_CLASSIFIER_OUTPUT_TOKENS,
                self.model,
            )
        )

    async def classify(
        self,
        ocr_text: str,
        candidates: tuple[DocumentKind, ...],
        correlation_id: str,
    ) -> ClassificationCandidate:
        content, checked = _classification_content(ocr_text, candidates)
        request_id = canonical_uuid(correlation_id, "correlation_id")
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": CLASSIFICATION_SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": MAX_CLASSIFIER_OUTPUT_TOKENS,
            "stream": False,
            "temperature": 0,
            "enable_thinking": False,
        }
        # Bound the exact serialized request before the first credential read.
        siliconflow_ocr._request_bytes(payload)
        raw = await siliconflow_ocr._post(
            payload,
            request_id=request_id,
            secret=siliconflow_ocr._read_secret(self._credentials),
        )
        response, usage = siliconflow_ocr._validated_response(raw, self.model)
        actual_cost_fen = siliconflow_ocr.budget_fen(
            siliconflow_ocr.usd_cost(
                usage["prompt_tokens"],
                usage["completion_tokens"],
                self.model,
            )
        )
        answer = _load_json(
            _message_content(response, MAX_CLASSIFICATION_CONTENT_CHARACTERS)
        )
        if (
            type(answer) is not dict
            or set(answer) != {"document_kind", "confidence"}
            or type(answer["document_kind"]) is not str
        ):
            raise ProviderPayloadError()
        try:
            kind = DocumentKind(answer["document_kind"])
            if kind not in checked:
                raise ProviderPayloadError()
            return ClassificationCandidate(
                document_kind=kind,
                confidence=answer["confidence"],
                actual_cost_fen=actual_cost_fen,
            )
        except ProviderPayloadError:
            raise
        except (TypeError, ValueError, OverflowError):
            raise ProviderPayloadError() from None
