"""Validation tests for the model-metrics DTOs.

These tests need no database. They check the rules the DTOs state themselves: the
model-name literal, the fixture and match counts, the coverage ratio, the metric
and calibration ranges, the non-finite floats, the run identity and the empty
calibration bin. The JSON shape is pinned by ``packages/api-client/openapi.json``,
which ``make api-client-check`` compares with what the API produces.
"""

import math
from datetime import UTC, datetime, timedelta
from typing import get_args
from uuid import uuid4

import pytest
from lmi_core.results.schemas import (
    BACKTEST_MODEL_NAMES,
    BacktestRunOut,
    CalibrationBin,
    MetricRow,
    ModelInfo,
    ModelMetricsResponse,
    ModelName,
)
from pydantic import ValidationError


def model_info(name: ModelName = "home_win") -> ModelInfo:
    """Return one valid model description."""
    return ModelInfo(
        name=name,
        kind="baseline" if name in {"home_win", "base_rate"} else "model",
        version="1.0",
        hyperparameters={"clip": 1e-15, "home_advantage": 60, "variant": "base"},
    )


def metric_row(**overrides: object) -> MetricRow:
    """Return one valid metric row, with ``overrides`` applied."""
    values: dict[str, object] = {
        "model": "home_win",
        "season_code": "2024-25",
        "subset": "all",
        "n_matches": 300,
        "n_fixtures": 380,
        "coverage": 300 / 380,
        "log_loss": 0.9,
        "brier": 0.55,
        "rps": 0.2,
        "accuracy": 0.5,
    }
    values.update(overrides)
    return MetricRow.model_validate(values)


def calibration_bin(**overrides: object) -> CalibrationBin:
    """Return one valid calibration bin, with ``overrides`` applied."""
    values: dict[str, object] = {
        "model": "elo",
        "outcome": "H",
        "bin_index": 0,
        "bin_lower": 0.0,
        "bin_upper": 0.1,
        "n": 100,
        "mean_predicted": 0.05,
        "observed_frequency": 0.04,
    }
    values.update(overrides)
    return CalibrationBin.model_validate(values)


def run_out(**overrides: object) -> BacktestRunOut:
    """Return one valid run header of a ``--no-save`` run, with ``overrides`` applied."""
    values: dict[str, object] = {
        "seed": 42,
        "from_year": 2007,
        "step_days": 7,
        "code_version": "0.1.0",
        "data_fingerprint": "a" * 64,
        "n_matches": 380,
    }
    values.update(overrides)
    return BacktestRunOut.model_validate(values)


def test_backtest_model_names_match_the_literal_in_report_order() -> None:
    assert BACKTEST_MODEL_NAMES == ("home_win", "base_rate", "market", "elo", "dixon_coles")
    assert set(get_args(ModelName)) == set(BACKTEST_MODEL_NAMES)


def test_unknown_model_name_is_rejected() -> None:
    with pytest.raises(ValidationError, match="home_win"):
        ModelInfo.model_validate(
            {"name": "gradient_boost", "kind": "model", "version": "1", "hyperparameters": {}}
        )
    with pytest.raises(ValidationError, match="home_win"):
        metric_row(model="gradient_boost")
    with pytest.raises(ValidationError, match="home_win"):
        calibration_bin(model="gradient_boost")


def test_metric_row_rejects_more_matches_than_fixtures() -> None:
    with pytest.raises(ValidationError, match="n_fixtures"):
        metric_row(n_matches=380, n_fixtures=300)


def test_metric_row_rejects_coverage_that_contradicts_the_counts() -> None:
    accepted = metric_row(n_matches=300, n_fixtures=380, coverage=300 / 380)
    assert accepted.coverage == 300 / 380

    with pytest.raises(ValidationError, match="coverage"):
        metric_row(coverage=0.5)
    with pytest.raises(ValidationError, match="coverage"):
        metric_row(coverage=300 / 380 + 0.01)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"n_matches": 0}, id="zero-matches"),
        pytest.param({"log_loss": -0.1}, id="negative-log-loss"),
        pytest.param({"brier": 2.5}, id="brier-above-two"),
        pytest.param({"rps": 1.5}, id="rps-above-one"),
        pytest.param({"accuracy": -0.1}, id="negative-accuracy"),
        pytest.param({"coverage": 1.5}, id="coverage-above-one"),
    ],
)
def test_metric_row_rejects_out_of_range_values(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        metric_row(**overrides)


def test_metric_row_accepts_the_range_boundaries() -> None:
    """Each metric sits on its own bounds, with coverage derived from the counts.

    ``coverage`` is ``n_matches / n_fixtures`` and ``n_matches`` is positive, so
    its lower end is one match out of the fixture count, not zero.
    """
    lowest = metric_row(
        n_matches=1,
        n_fixtures=380,
        coverage=1 / 380,
        brier=0.0,
        rps=0.0,
        accuracy=0.0,
        log_loss=0.0,
    )
    assert lowest.log_loss == 0.0
    assert lowest.brier == 0.0
    assert lowest.rps == 0.0
    assert lowest.accuracy == 0.0
    assert lowest.coverage == 1 / 380

    highest = metric_row(
        n_matches=380,
        n_fixtures=380,
        coverage=1.0,
        brier=2.0,
        rps=1.0,
        accuracy=1.0,
    )
    assert highest.brier == 2.0
    assert highest.rps == 1.0
    assert highest.accuracy == 1.0
    assert highest.coverage == 1.0


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"coverage": math.nan}, id="nan-coverage"),
        pytest.param({"coverage": math.inf}, id="inf-coverage"),
        pytest.param({"log_loss": math.nan}, id="nan-log-loss"),
        pytest.param({"log_loss": math.inf}, id="inf-log-loss"),
        pytest.param({"brier": math.nan}, id="nan-brier"),
        pytest.param({"brier": math.inf}, id="inf-brier"),
        pytest.param({"rps": math.nan}, id="nan-rps"),
        pytest.param({"rps": math.inf}, id="inf-rps"),
        pytest.param({"accuracy": math.nan}, id="nan-accuracy"),
        pytest.param({"accuracy": math.inf}, id="inf-accuracy"),
    ],
)
def test_metric_row_rejects_a_non_finite_metric(overrides: dict[str, object]) -> None:
    """No metric may be NaN or infinite, including ``log_loss``, which has no ceiling."""
    with pytest.raises(ValidationError, match="finite number"):
        metric_row(**overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"bin_lower": math.nan}, id="nan-bin-lower"),
        pytest.param({"bin_lower": math.inf}, id="inf-bin-lower"),
        pytest.param({"bin_upper": math.nan}, id="nan-bin-upper"),
        pytest.param({"bin_upper": math.inf}, id="inf-bin-upper"),
        pytest.param({"mean_predicted": math.nan}, id="nan-mean-predicted"),
        pytest.param({"mean_predicted": math.inf}, id="inf-mean-predicted"),
        pytest.param({"observed_frequency": math.nan}, id="nan-observed-frequency"),
        pytest.param({"observed_frequency": math.inf}, id="inf-observed-frequency"),
    ],
)
def test_calibration_bin_rejects_a_non_finite_value(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="finite number"):
        calibration_bin(**overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"mean_predicted": -0.01}, id="mean-predicted-below-zero"),
        pytest.param({"mean_predicted": 1.01}, id="mean-predicted-above-one"),
        pytest.param({"observed_frequency": -0.01}, id="observed-frequency-below-zero"),
        pytest.param({"observed_frequency": 1.01}, id="observed-frequency-above-one"),
        pytest.param({"bin_lower": -0.01}, id="bin-lower-below-zero"),
        pytest.param(
            {"bin_lower": -0.01, "bin_upper": -0.01},
            id="bin-upper-below-zero",
        ),
        pytest.param(
            {"bin_lower": 1.01, "bin_upper": 1.01},
            id="bin-lower-above-one",
        ),
        pytest.param({"bin_upper": 1.01}, id="bin-upper-above-one"),
    ],
)
def test_calibration_bin_rejects_out_of_range_values(overrides: dict[str, object]) -> None:
    """Every calibration value is a probability or a probability bin edge.

    ``bin_lower`` cannot leave ``0..1`` while staying below ``bin_upper``, so the
    cases that put an edge out of range move both edges together. That way the
    ordering rule of :func:`test_calibration_bin_rejects_a_lower_edge_above_the_upper_edge`
    is not the reason a case fails.
    """
    with pytest.raises(ValidationError):
        calibration_bin(**overrides)


def test_calibration_bin_accepts_the_range_boundaries() -> None:
    """The first bin starts at zero, the last one ends at one, and both ends are valid."""
    first = calibration_bin(bin_lower=0.0, mean_predicted=0.0, observed_frequency=0.0)
    assert (first.bin_lower, first.mean_predicted, first.observed_frequency) == (0.0, 0.0, 0.0)

    last = calibration_bin(bin_lower=0.9, bin_upper=1.0, mean_predicted=1.0, observed_frequency=1.0)
    assert (last.bin_upper, last.mean_predicted, last.observed_frequency) == (1.0, 1.0, 1.0)


def test_calibration_bin_rejects_a_lower_edge_above_the_upper_edge() -> None:
    with pytest.raises(ValidationError, match="bin_lower"):
        calibration_bin(bin_lower=0.5, bin_upper=0.4)


def test_calibration_bin_rejects_a_summary_on_an_empty_bin() -> None:
    with pytest.raises(ValidationError, match="mean_predicted"):
        calibration_bin(n=0, mean_predicted=0.5, observed_frequency=0.5)
    with pytest.raises(ValidationError, match="observed_frequency"):
        calibration_bin(n=0, mean_predicted=None, observed_frequency=0.4)


def test_calibration_bin_accepts_an_empty_bin() -> None:
    row = calibration_bin(n=0, mean_predicted=None, observed_frequency=None)
    assert row.n == 0


def test_response_accepts_a_well_formed_report() -> None:
    response = ModelMetricsResponse(
        run=BacktestRunOut(
            seed=42,
            from_year=2007,
            step_days=7,
            code_version="0.1.0",
            data_fingerprint="a" * 64,
            n_matches=380,
        ),
        models=[model_info()],
        metrics=[metric_row()],
        calibration=[calibration_bin()],
    )
    assert response.run.id is None
    assert response.models[0].name == "home_win"


def test_backtest_run_out_accepts_the_two_real_identity_states() -> None:
    no_save = run_out()
    assert (no_save.id, no_save.started_at, no_save.finished_at) == (None, None, None)

    started_at = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
    stored = run_out(
        id=uuid4(),
        started_at=started_at,
        finished_at=started_at + timedelta(minutes=4),
    )
    assert stored.id is not None
    assert stored.started_at == started_at
    assert stored.finished_at is not None
    assert stored.finished_at > stored.started_at


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"id": uuid4()}, id="only-id"),
        pytest.param(
            {"started_at": datetime(2026, 11, 15, 12, 0, tzinfo=UTC)}, id="only-started-at"
        ),
        pytest.param(
            {"finished_at": datetime(2026, 11, 15, 12, 4, tzinfo=UTC)}, id="only-finished-at"
        ),
        pytest.param(
            {
                "id": uuid4(),
                "started_at": datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
            },
            id="missing-finished-at",
        ),
        pytest.param(
            {
                "id": uuid4(),
                "finished_at": datetime(2026, 11, 15, 12, 4, tzinfo=UTC),
            },
            id="missing-started-at",
        ),
        pytest.param(
            {
                "started_at": datetime(2026, 11, 15, 12, 0, tzinfo=UTC),
                "finished_at": datetime(2026, 11, 15, 12, 4, tzinfo=UTC),
            },
            id="missing-id",
        ),
    ],
)
def test_backtest_run_out_rejects_a_partial_identity(
    overrides: dict[str, object],
) -> None:
    with pytest.raises(ValidationError, match="set together"):
        run_out(**overrides)
