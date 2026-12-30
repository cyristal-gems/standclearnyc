from datetime import datetime
from unittest.mock import MagicMock
import pytest
from etl.jobs.retention import retention_cutoff, maintain


def test_retention_includes_thirty_source_dates_not_calendar_today():
    assert retention_cutoff(datetime(2026,12,10,23,59),30)==datetime(2026,11,11)


def test_retention_empty_source_and_one_day_boundary():
    assert retention_cutoff(None,30) is None
    assert retention_cutoff(datetime(2026,12,10,23),1)==datetime(2026,12,10)


@pytest.mark.parametrize("days",[0,-1,367])
def test_invalid_retention_is_rejected(days):
    with pytest.raises(ValueError):
        retention_cutoff(datetime(2026,12,10),days)


def connection_with_results(values):
    engine=MagicMock()
    conn=engine.connect.return_value.__enter__.return_value
    results=[]
    for value in values:
        result=MagicMock()
        result.scalar.return_value=value
        results.append(result)
    conn.execute.side_effect=results
    return engine,conn


def test_preview_never_deletes_or_vacuums():
    engine,conn=connection_with_results([None,datetime(2026,12,10,23),3500000,None])
    assert maintain(engine,30)==3500000
    statements=[str(call.args[0]) for call in conn.execute.call_args_list]
    assert not any(sql.startswith(("DELETE","VACUUM","UPDATE","REFRESH")) for sql in statements)
    assert statements[-1]=="SELECT pg_advisory_unlock(726013)"
    assert conn.execute.call_args_list[2].args[1]["cutoff"]==datetime(2026,11,11)


def test_retry_compacts_even_if_prior_delete_already_committed():
    engine,conn=connection_with_results([None,datetime(2026,12,10,23),0,991*1024*1024,None,None,None,None])
    assert maintain(engine,30,apply=True)==0
    statements=[str(call.args[0]) for call in conn.execute.call_args_list]
    assert not any(sql.startswith("DELETE") for sql in statements)
    assert "VACUUM (FULL, ANALYZE) ridership_hourly" in statements
    assert any(sql.startswith("REFRESH MATERIALIZED VIEW") for sql in statements)


def test_cleanup_commits_before_vacuum_and_uses_normal_daily_maintenance():
    engine,conn=connection_with_results([None,datetime(2026,12,10,23),100,None,300*1024*1024,None,None,None,None])
    assert maintain(engine,30,apply=True)==100
    statements=[str(call.args[0]) for call in conn.execute.call_args_list]
    assert statements.index("DELETE FROM ridership_hourly WHERE timestamp < :cutoff")<statements.index("VACUUM (ANALYZE) ridership_hourly")
    assert "VACUUM (FULL, ANALYZE) ridership_hourly" not in statements
    conn.execution_options.assert_any_call(isolation_level="AUTOCOMMIT")
    conn.execution_options.assert_any_call(isolation_level="READ COMMITTED")


def test_empty_database_never_deletes():
    engine,conn=connection_with_results([None,None,None])
    assert maintain(engine,30,apply=True)==0
    assert len(conn.execute.call_args_list)==3
