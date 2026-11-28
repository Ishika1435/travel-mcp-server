import os

import pytest


def pytest_addoption(parser):
    parser.addoption("--url", default=os.environ.get("MCP_URL", "http://localhost:8000/mcp"))


@pytest.fixture
def mcp_url(request) -> str:
    return request.config.getoption("--url")
