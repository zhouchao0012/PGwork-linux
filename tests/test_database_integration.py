import os

import pytest


pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    os.environ.get("PGWORK_RUN_DB_TESTS") != "1",
    reason="set PGWORK_RUN_DB_TESTS=1 to create/drop local PostgreSQL test databases",
)
def test_incremental_regression_against_local_postgres():
    import test_incremental_regression

    test_incremental_regression.main()
