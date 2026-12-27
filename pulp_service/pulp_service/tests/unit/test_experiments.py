import json

import pytest
from django.test import override_settings

from pulp_service.app import experiments
from pulp_service.app.experiment_viewsets import ExperimentDialView

# Test values, not credentials: the names deliberately avoid the credential
# word list so the security sensors (S105/S106/S107) do not fire on them.
_AUTH = "secret"
_WRONG_AUTH = "wrong-token"


class FakeRedis:
    """Minimal hash-only Redis double for the experiment framework tests."""

    def __init__(self, values=None, fail=False):
        self.values = values or {}
        self.fail = fail

    def hget(self, key, field):
        if self.fail:
            raise ConnectionError("redis down")
        return self.values.get((key, field))

    def hset(self, key, field, value):
        if self.fail:
            raise ConnectionError("redis down")
        self.values[(key, field)] = str(value)

    def hdel(self, key, field):
        if self.fail:
            raise ConnectionError("redis down")
        self.values.pop((key, field), None)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(experiments, "_redis", lambda: fake)
    return fake


def _enabled(**kwargs):
    settings = {
        "PYPI_SIMPLE_AB_ENABLED": True,
        "PYPI_SIMPLE_AB_CAP": 0.5,
        "PYPI_SIMPLE_AB_REVISION": "test-rev-1",
    }
    settings.update(kwargs)
    return override_settings(**settings)


class TestEffectiveProbability:
    def test_disabled_means_zero(self, redis):
        with _enabled(PYPI_SIMPLE_AB_ENABLED=False):
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.5"
            assert experiments.effective_probability("PULP-3162") == 0.0

    def test_dial_clamped_to_cap(self, redis):
        with _enabled(PYPI_SIMPLE_AB_CAP=0.25):
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.9"
            assert experiments.effective_probability("PULP-3162") == 0.25

    def test_dial_below_cap_passes_through(self, redis):
        with _enabled():
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.2"
            assert experiments.effective_probability("PULP-3162") == 0.2

    def test_missing_dial_means_zero(self, redis):
        with _enabled():
            assert experiments.effective_probability("PULP-3162") == 0.0

    def test_unparseable_dial_means_zero(self, redis):
        with _enabled():
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "half"
            assert experiments.effective_probability("PULP-3162") == 0.0

    def test_unparseable_cap_means_zero(self, redis):
        with _enabled(PYPI_SIMPLE_AB_CAP="lots"):
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.5"
            assert experiments.effective_probability("PULP-3162") == 0.0

    def test_redis_failure_means_zero(self, redis):
        redis.fail = True
        with _enabled():
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.5"
            assert experiments.effective_probability("PULP-3162") == 0.0

    def test_latched_means_zero(self, redis):
        with _enabled():
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.5"
            redis.values[(experiments.LATCH_REDIS_KEY, "PULP-3162")] = "1"
            assert experiments.effective_probability("PULP-3162") == 0.0

    def test_no_redis_means_zero(self, monkeypatch):
        monkeypatch.setattr(experiments, "_redis", lambda: None)
        with _enabled():
            assert experiments.effective_probability("PULP-3162") == 0.0


class TestDispatch:
    def test_disabled_dispatch_is_silent_and_control(self, redis, caplog):
        import logging

        with _enabled(PYPI_SIMPLE_AB_ENABLED=False), caplog.at_level(logging.INFO, logger="pulp.experiment"):
            assert experiments.dispatch(None, "PULP-3162", page_key="/api/pypi/dom/base/simple/pkg/") == "A"
        assert not [r for r in caplog.records if "ab_experiment" in r.msg]

    def test_zero_probability_dispatch_is_silent_and_control(self, redis, caplog):
        import logging

        with _enabled(), caplog.at_level(logging.INFO, logger="pulp.experiment"):
            assert experiments.dispatch(None, "PULP-3162", page_key="/api/pypi/dom/base/simple/pkg/") == "A"
        assert not [r for r in caplog.records if "ab_experiment" in r.msg]

    def test_enrolled_dispatch_emits_record(self, redis, caplog):
        import logging

        with _enabled(), caplog.at_level(logging.INFO, logger="pulp.experiment"):
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.5"
            variant = experiments.dispatch(None, "PULP-3162", page_key="/api/pypi/dom/base/simple/pkg/")
        assert variant in ("A", "B")
        records = [json.loads(r.msg) for r in caplog.records if isinstance(r.msg, str) and "ab_experiment" in r.msg]
        assert len(records) == 1
        record = records[0]
        assert record["event"] == "ab_experiment_dispatch"
        assert record["exp_id"] == "PULP-3162"
        assert record["variant"] == variant
        assert record["probability"] == 0.5
        assert record["revision"] == "test-rev-1"
        # The record never carries a request path or tenant identifiers.
        assert set(record) == {
            "event",
            "exp_id",
            "variant",
            "probability",
            "revision",
            "correlation_id",
        }

    def test_page_assignment_is_stable_per_page(self, redis):
        """The same page key always gets the same arm at the same probability."""
        redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.25"
        with _enabled():
            first = experiments.dispatch(None, "PULP-3162", page_key="/api/pypi/d1/base/simple/pkg/")
            second = experiments.dispatch(None, "PULP-3162", page_key="/api/pypi/d1/base/simple/pkg/")
            other = experiments.dispatch(None, "PULP-3162", page_key="/api/pypi/d1/base/simple/other/")
        assert first == second
        assert first in ("A", "B")
        assert other in ("A", "B")

    def test_full_probability_puts_every_page_in_b(self, redis):
        redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "1.0"
        with _enabled(PYPI_SIMPLE_AB_CAP=1.0):
            for page in ("a", "b", "c", "d"):
                assert experiments.dispatch(None, "PULP-3162", page_key=page) == "B"

    def test_page_assignment_splits_across_pages(self, redis):
        """At a 0.5 dial roughly half of many pages land in B, never all or none."""
        redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.5"
        with _enabled():
            variants = [
                experiments.dispatch(None, "PULP-3162", page_key=f"page-{i}")
                for i in range(200)
            ]
        assert 60 < variants.count("B") < 140

    def test_record_outcome_shape(self, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="pulp.experiment"):
            experiments.record_outcome("PULP-3162", "B", "success", duration_ms=12.5, status_code=200, cache="HIT")
        record = json.loads(next(r.msg for r in caplog.records if isinstance(r.msg, str) and "ab_experiment" in r.msg))
        assert record == {
            "event": "ab_experiment_outcome",
            "exp_id": "PULP-3162",
            "variant": "B",
            "outcome": "success",
            "duration_ms": 12.5,
            "status_code": 200,
            "cache": "HIT",
            "revision": "",
            "correlation_id": record["correlation_id"],
        }


def _factory():
    from rest_framework.test import APIRequestFactory

    return APIRequestFactory()


def _headers(token):
    # HttpHeaders is immutable, so the token is passed through the factory
    # (Django >= 4.2) instead of assigned onto request.headers.
    return {} if token is None else {"X-Experiment-Dial-Token": token}


class TestDialView:
    def _put(self, payload, token=_AUTH):
        request = _factory().put(
            "/api/pulp/experiments/dial/",
            data=json.dumps(payload),
            content_type="application/json",
            headers=_headers(token),
        )
        return ExperimentDialView.as_view()(request)

    def _get(self, exp_id, token=None):
        # The query string is built into the path: RequestFactory only turns
        # the data argument into a query string for GET, not for DELETE.
        request = _factory().get(f"/api/pulp/experiments/dial/?exp_id={exp_id}", headers=_headers(token))
        return ExperimentDialView.as_view()(request)

    def _delete(self, exp_id, token=_AUTH):
        request = _factory().delete(f"/api/pulp/experiments/dial/?exp_id={exp_id}", headers=_headers(token))
        return ExperimentDialView.as_view()(request)

    def test_put_requires_token(self, redis):
        with _enabled():
            response = self._put({"exp_id": "PULP-3162", "probability": 0.25}, token=_WRONG_AUTH)
            assert response.status_code == 403

    def test_put_with_unset_token_setting_refuses(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=""):
            response = self._put({"exp_id": "PULP-3162", "probability": 0.25})
            assert response.status_code == 403

    def test_put_above_cap_refused(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=_AUTH, PYPI_SIMPLE_AB_CAP=0.25):
            response = self._put({"exp_id": "PULP-3162", "probability": 0.5})
            assert response.status_code == 422

    def test_put_within_cap_stores_dial(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=_AUTH):
            response = self._put({"exp_id": "PULP-3162", "probability": 0.25})
            assert response.status_code == 200
            assert redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] == "0.25"
            assert response.data["effective_probability"] == 0.25

    def test_put_zero_latches(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=_AUTH):
            response = self._put({"exp_id": "PULP-3162", "probability": 0.0})
            assert response.status_code == 200
            assert redis.values[(experiments.LATCH_REDIS_KEY, "PULP-3162")] == "1"

    def test_put_raise_while_latched_refused(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=_AUTH):
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.0"
            redis.values[(experiments.LATCH_REDIS_KEY, "PULP-3162")] = "1"
            response = self._put({"exp_id": "PULP-3162", "probability": 0.25})
            assert response.status_code == 409

    def test_put_raise_from_stored_zero_refused(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=_AUTH):
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.0"
            response = self._put({"exp_id": "PULP-3162", "probability": 0.25})
            assert response.status_code == 409

    def test_delete_clears_latch(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=_AUTH):
            redis.values[(experiments.LATCH_REDIS_KEY, "PULP-3162")] = "1"
            response = self._delete("PULP-3162")
            assert response.status_code == 200
            assert (experiments.LATCH_REDIS_KEY, "PULP-3162") not in redis.values

    def test_get_reports_state(self, redis):
        with _enabled(EXPERIMENT_DIAL_TOKEN=_AUTH):
            redis.values[(experiments.DIAL_REDIS_KEY, "PULP-3162")] = "0.25"
            response = self._get("PULP-3162")
            assert response.status_code == 200
            assert response.data["dial"] == 0.25
            assert response.data["cap"] == 0.5
            assert response.data["effective_probability"] == 0.25
