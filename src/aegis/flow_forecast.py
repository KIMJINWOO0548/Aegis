"""Opt-in local SHADOW scoring isolated from acquisition and existing alerts."""

import re
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from .contracts import Observation
from .flow_risk_model import (
    FEATURES,
    MAX_MODEL_BYTES,
    MODEL_VERSION,
    FlowRiskFeatures,
    FlowRiskModel,
)

FORECAST_SCHEMA_VERSION = "flow-forecast-1"
FORECAST_STALE_SECONDS = 3
FEATURE_UNITS = dict(FEATURES)
MODEL_ENV = "AEGIS_FLOW_FORECAST_MODEL"
SHA_ENV = "AEGIS_FLOW_FORECAST_SHA256"


def configured_model(
    environment: Mapping[str, str],
) -> tuple[FlowRiskModel | None, str | None] | None:
    path = environment.get(MODEL_ENV)
    digest = environment.get(SHA_ENV)
    if path is None and digest is None:
        return None
    if (
        not isinstance(path, str)
        or not path.strip()
        or path.startswith(("\\\\", "//"))
        or not isinstance(digest, str)
        or re.fullmatch(r"[a-f0-9]{64}", digest) is None
    ):
        return None, "CONFIGURATION_INVALID"
    try:
        model_path = Path(path)
        if not model_path.is_file():
            return None, "MODEL_UNAVAILABLE"
        with model_path.open("rb") as file:
            payload = file.read(MAX_MODEL_BYTES + 1)
    except (OSError, ValueError):
        return None, "MODEL_UNAVAILABLE"
    if len(payload) > MAX_MODEL_BYTES:
        return None, "MODEL_INVALID"
    if sha256(payload).hexdigest() != digest:
        return None, "MODEL_HASH_MISMATCH"
    try:
        return FlowRiskModel.from_json(payload), None
    except (ValueError, RecursionError):
        return None, "MODEL_INVALID"


def inactive_forecast(forecast: dict) -> dict:
    if forecast["state"] == "UNAVAILABLE":
        return forecast
    return {
        **forecast,
        "state": "UNAVAILABLE",
        "riskScore": None,
        "evidence": [],
        "reason": "INACTIVE",
    }


class ShadowFlowForecast:
    def __init__(self, model: FlowRiskModel | None, reason: str | None):
        self._model = model
        self._run_id: UUID | None = None
        self._features = FlowRiskFeatures()
        self._observed_at: datetime | None = None
        self._forecast = {
            "schemaVersion": FORECAST_SCHEMA_VERSION,
            "modelVersion": MODEL_VERSION,
            "mode": "SHADOW",
            "state": "WARMING" if model is not None else "UNAVAILABLE",
            "observedAtUtc": None,
            "riskScore": None,
            "threshold": model.threshold if model is not None else None,
            "evidence": [],
            "reason": reason or "WARMUP",
        }

    def unavailable(self):
        if self._model is not None and (
            self._observed_at is not None or self._forecast["state"] != "UNAVAILABLE"
        ):
            self._features = FlowRiskFeatures()
            self._observed_at = None
            self._forecast = inactive_forecast(self._forecast)

    def accept(
        self,
        rows: list[Observation],
        run_id: UUID,
        observed_at: datetime,
        *,
        continuous: bool,
    ):
        if self._model is None:
            return
        if run_id != self._run_id:
            self._run_id = run_id
            self._features = FlowRiskFeatures()
        self._observed_at = observed_at
        self._forecast.update(
            observedAtUtc=observed_at.isoformat(), riskScore=None, evidence=[]
        )
        try:
            features = self._features.accept(rows, continuous=continuous)
            if features is None:
                if self._features.has_samples:
                    self._forecast.update(state="WARMING", reason="WARMUP")
                else:
                    self._forecast.update(state="UNAVAILABLE", reason="INVALID_INPUT")
                return

            score, contributions = self._model.score_with_contributions(features)
            ranked = sorted(
                zip(FEATURES, features, contributions, strict=True),
                key=lambda item: abs(item[2]),
                reverse=True,
            )
            evidence = [
                {
                    "featureId": key,
                    "value": value,
                    "unit": unit,
                    "contribution": contribution,
                }
                for (key, unit), value, contribution in ranked[:3]
            ]
            self._forecast.update(
                state="READY", riskScore=score, evidence=evidence, reason=None
            )
        except Exception:  # noqa: BLE001 - SHADOW failures must not interrupt acquisition.
            # This optional scorer must never interrupt acquisition or promote a stale score.
            self._features = FlowRiskFeatures()
            self._forecast.update(state="UNAVAILABLE", reason="SCORING_FAILED")

    def diagnostics(self, *, current: bool, now: datetime) -> dict:
        if not current or (
            self._observed_at is not None
            and not -1
            <= (now - self._observed_at).total_seconds()
            <= FORECAST_STALE_SECONDS
        ):
            self.unavailable()
        return deepcopy(self._forecast)
