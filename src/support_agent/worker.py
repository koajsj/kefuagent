"""Optional single-enterprise PostgreSQL worker for bounded background batches.

Operator entry point only; product jobs are explicitly opt-in and retain model budgets.
No migrations or external notifications.
"""

import argparse
import logging
import time
from functools import partial
from signal import SIGINT, SIGTERM, signal
from types import SimpleNamespace

from sqlalchemy.exc import SQLAlchemyError

from support_agent.config import Settings
from support_agent.db import (
    authorization_gate,
    build_database,
    check_database,
    private_tenant,
    set_tenant,
)
from support_agent.models import Tenant
from support_agent.services.background import BatchResult
from support_agent.services.customer_memory import expire
from support_agent.services.desk import notify_overdue

logger = logging.getLogger("support_agent.worker")


def remind_active_tenant(db, tid):
    return notify_overdue(db, tid) if db.get(Tenant, tid).status == "active" else 0


def maintenance_batch(sessions, task):
    with sessions.begin() as db:
        tid = private_tenant(db)
        authorization_gate(db, tenant_id=tid)
        set_tenant(db, tid)
        changed = task(db, tid)
    return BatchResult.PROCESSED if changed else BatchResult.IDLE


def product_batch(sessions, task, state):
    # Product services commit their own lease/checkpoint transitions. Closing
    # this session rolls back any unfinished transaction before the next task.
    with sessions() as db:
        tid = private_tenant(db)
        set_tenant(db, tid)
        return task(db, tid, state)


def run_batch(tasks, *, report_idle, stop_requested):
    failed = False
    for name, task in tasks:
        if stop_requested():
            break
        try:
            result = task()
        except SQLAlchemyError:
            logger.error("worker_task task=%s status=database_error", name)
            failed = True
        except OSError:
            logger.error("worker_task task=%s status=io_error", name)
            failed = True
        except Exception:
            # Never log exception strings, tracebacks, SQL or task payloads.
            logger.error("worker_task task=%s status=unexpected_error", name)
            failed = True
        else:
            if result == BatchResult.FAILED:
                logger.error("worker_task task=%s status=failed", name)
                failed = True
            elif report_idle or result == BatchResult.PROCESSED:
                logger.info("worker_task task=%s status=%s", name, result)
    return failed


def configured_tasks(sessions, settings, *, product_jobs):
    tasks = [
        ("ticket_reminders", partial(maintenance_batch, sessions, remind_active_tenant)),
        ("customer_memory_expiry", partial(maintenance_batch, sessions, expire)),
    ]
    if not product_jobs:
        return tasks

    from support_agent.demo_provider import DemoProvider
    from support_agent.providers import OpenAICompatibleProvider
    from support_agent.retrieval import PostgresFTSRetriever
    from support_agent.services import background, customer_exports, drafts, vector_index
    from support_agent.storage import document_storage

    state = SimpleNamespace(
        settings=settings,
        storage=document_storage(settings),
        retriever=PostgresFTSRetriever(),
        provider=OpenAICompatibleProvider(
            settings.model_allowed_hosts,
            enabled=settings.allow_external_models,
            private_hosts=settings.model_private_hosts,
        ),
        demo_provider=DemoProvider(),
    )
    tasks.extend(
        (name, partial(product_batch, sessions, task, state))
        for name, task in (
            ("model_call_recovery", background.recover_expired),
            ("export_cleanup", customer_exports.cleanup_one),
            ("customer_export", customer_exports.process_one),
            ("staff_draft", drafts.process_one),
            ("vector_index", vector_index.process_one),
        )
    )
    return tasks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=30, choices=range(10, 3601))
    parser.add_argument(
        "--product-jobs",
        action="store_true",
        help="Process authorized embedding, export and staff-draft jobs",
    )
    args = parser.parse_args()
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())
    logger.propagate = False
    logger.setLevel(logging.INFO)
    stopping = False

    def request_stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    signal(SIGTERM, request_stop)
    signal(SIGINT, request_stop)
    try:
        settings = Settings()
        engine, sessions = build_database(settings)
    except Exception:
        raise SystemExit("worker_startup status=configuration_error") from None
    try:
        logger.info(
            "worker_configuration product_jobs=%s external_models=%s runtime_status=unknown",
            "configured" if args.product_jobs else "disabled",
            "configured" if args.product_jobs and settings.allow_external_models else "disabled",
        )
        try:
            check_database(engine)
        except (SQLAlchemyError, RuntimeError, OSError):
            raise SystemExit("worker_startup status=database_check_failed") from None
        try:
            tasks = configured_tasks(sessions, settings, product_jobs=args.product_jobs)
        except Exception:
            raise SystemExit("worker_startup status=task_configuration_error") from None
        previous_failure = None
        while not stopping:
            failed = run_batch(
                tasks, report_idle=previous_failure is None, stop_requested=lambda: stopping
            )
            if stopping:
                break
            if failed != previous_failure:
                logger.info("worker_batch status=%s", "failed" if failed else "completed")
                previous_failure = failed
            if args.once:
                if failed:
                    raise SystemExit(1)
                return
            deadline = time.monotonic() + args.interval
            while not stopping and (remaining := deadline - time.monotonic()) > 0:
                time.sleep(min(1, remaining))
        logger.info("worker_batch status=stopping")
        if args.once:
            raise SystemExit(1)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
