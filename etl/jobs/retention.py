"""Preview or apply a rolling ridership retention window without exposing credentials."""
import argparse
import logging
import os
from datetime import timedelta
from sqlalchemy import create_engine, text
from etl.jobs.ingest import failure_summary

log=logging.getLogger(__name__)


def retention_cutoff(latest,days):
    if not 1<=days<=366:
        raise ValueError("Retention days must be 1 through 366")
    return latest.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=days-1) if latest else None


def maintain(engine,days=30,apply=False):
    # Use the ingestion lock for the whole maintenance session, including VACUUM.
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(726013)"))
        conn.commit()
        try:
            latest=conn.execute(text("SELECT MAX(timestamp) FROM ridership_hourly")).scalar()
            cutoff=retention_cutoff(latest,days)
            if cutoff is None:
                conn.rollback()
                log.info("No ridership records; nothing to prune")
                return 0
            count=conn.execute(text("SELECT COUNT(*) FROM ridership_hourly WHERE timestamp < :cutoff"),{"cutoff":cutoff}).scalar()
            conn.commit()
            log.info("Retention preview: keep %s source days from %s; remove %s older rows",days,cutoff.isoformat(),count)
            if not apply:
                return count
            if count:
                # Commit removal before VACUUM so an exhausted database can recover.
                with conn.begin():
                    deleted=conn.execute(text("DELETE FROM ridership_hourly WHERE timestamp < :cutoff"),{"cutoff":cutoff}).rowcount
                log.info("Removed %s rows",deleted)
            size=conn.execute(text("SELECT pg_total_relation_size('ridership_hourly')")).scalar()
            conn.commit()
            # Compact a large table even on a retry after DELETE already committed.
            # Ordinary daily maintenance reuses dead-row space without a full rewrite.
            vacuum="VACUUM (FULL, ANALYZE) ridership_hourly" if size>700*1024*1024 else "VACUUM (ANALYZE) ridership_hourly"
            conn.execution_options(isolation_level="AUTOCOMMIT")
            conn.execute(text(vacuum))
            conn.commit()
            conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("REFRESH MATERIALIZED VIEW station_hourly_profiles"))
                conn.execute(text("UPDATE source_metadata SET row_count=(SELECT COUNT(*) FROM ridership_hourly) WHERE source_name='ridership'"))
            log.info("Retention maintenance complete")
            return count
        finally:
            conn.rollback()
            conn.execute(text("SELECT pg_advisory_unlock(726013)"))
            conn.commit()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days",type=int,default=30)
    parser.add_argument("--apply",action="store_true",help="Permanently delete older rows and reclaim space; otherwise preview only")
    args=parser.parse_args()
    if not 1<=args.days<=366:
        parser.error("--days must be 1 through 366")
    logging.basicConfig(level=logging.INFO)
    url=os.environ["DATABASE_URL"].replace("postgres://","postgresql+psycopg://",1).replace("postgresql://","postgresql+psycopg://",1)
    engine=create_engine(url)
    try:
        maintain(engine,args.days,args.apply)
    except Exception as error:
        log.error("Retention failed: %s",failure_summary(error))
        raise SystemExit(1) from None
    finally:
        engine.dispose()


if __name__=="__main__":
    main()
