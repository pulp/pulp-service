"""The content app /healthz endpoint used by the Clowder liveness/readiness probes."""

from unittest.mock import MagicMock

import pytest
from aiohttp import web

from pulp_service.app.content import healthz


@pytest.mark.asyncio
async def test_healthz_returns_200_without_touching_dependencies():
    response = await healthz(MagicMock())

    assert isinstance(response, web.Response)
    assert response.status == 200
