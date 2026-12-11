"""Analytics engine: overview metrics, comparisons, charts, error classes."""
from __future__ import annotations

import logging

log = logging.getLogger('NX.analytics')


def overview(store, llm_status: dict | None = None) -> dict:
    """Overview page data: counts, success rate, recency, LLM status."""
    with store.connection() as db:
        job_counts = {r['status']: r['n'] for r in db.execute(
            'SELECT status,COUNT(*) AS n FROM jobs GROUP BY status')}
        bench_counts = {r['status']: r['n'] for r in db.execute(
            'SELECT status,COUNT(*) AS n FROM benchmark_runs GROUP BY status')}
        avg_job = db.execute(
            """SELECT AVG((julianday(completed_at)-julianday(started_at))*86400000)
               FROM jobs WHERE status='completed' AND started_at AND completed_at"""
        ).fetchone()[0]
        avg_bench = db.execute(
            """SELECT AVG(duration_ms) FROM benchmark_agent_runs
               WHERE status='completed'"""
        ).fetchone()[0]
        recent = [dict(r) for r in db.execute(
            """SELECT id AS run_id, 'benchmark' AS kind, status, created_at
               FROM benchmark_runs ORDER BY created_at DESC LIMIT 5""")]
        recent_jobs = [dict(r) for r in db.execute(
            """SELECT r.id AS run_id, 'task' AS kind, r.status, r.created_at, r.title
               FROM runs r ORDER BY r.created_at DESC LIMIT 5""")]
        active = db.execute(
            "SELECT COUNT(*) FROM agents WHERE is_active=1").fetchone()[0]
        archived = db.execute(
            "SELECT COUNT(*) FROM agents WHERE is_active=0").fetchone()[0]

    total_jobs = sum(job_counts.values())
    done_jobs = job_counts.get('completed', 0)
    total_bench = sum(bench_counts.values())
    verified = 0
    with store.connection() as db:
        verified = db.execute(
            'SELECT COUNT(*) FROM benchmark_agent_runs WHERE verified=1').fetchone()[0]
    attempted_bench = 0
    with store.connection() as db:
        attempted_bench = db.execute(
            "SELECT COUNT(*) FROM benchmark_agent_runs WHERE status NOT IN ('queued')"
        ).fetchone()[0]
    return {
        'agents_total': active + archived,
        'agents_active': active,
        'agents_archived': archived,
        'tasks_completed': done_jobs,
        'tasks_failed': job_counts.get('failed', 0),
        'tasks_running': job_counts.get('running', 0) + job_counts.get('queued', 0),
        'benchmarks_completed': bench_counts.get('completed', 0),
        'benchmarks_partial': bench_counts.get('partial', 0),
        'benchmarks_failed': bench_counts.get('failed', 0),
        'benchmarks_running': bench_counts.get('running', 0) + bench_counts.get('queued', 0),
        'success_rate': round(done_jobs / total_jobs, 3) if total_jobs else None,
        'benchmark_verification_rate': round(verified / attempted_bench, 3)
        if attempted_bench else None,
        'avg_execution_ms': int(avg_job) if avg_job else int(avg_bench or 0),
        'recent': recent + recent_jobs,
        'llm': llm_status or {},
    }


def analytics(store) -> dict:
    """Analytics page data: comparison table, charts, distributions."""
    with store.connection() as db:
        job_counts = {r['status']: r['n'] for r in db.execute(
            'SELECT status,COUNT(*) AS n FROM jobs GROUP BY status')}
        durations = [dict(r) for r in db.execute(
            """SELECT a.name AS agent,
                      AVG((julianday(j.completed_at)-julianday(j.started_at))*86400000)
                      AS avg_ms, COUNT(*) AS runs
               FROM jobs j JOIN agents a ON a.id=j.agent_id
               WHERE j.status='completed' AND j.started_at AND j.completed_at
               GROUP BY a.id ORDER BY avg_ms DESC LIMIT 20""")]
        action_dist = [dict(r) for r in db.execute(
            """SELECT action, COUNT(*) AS n FROM execution_events
               GROUP BY action ORDER BY n DESC LIMIT 20""")]
        error_classes = [dict(r) for r in db.execute(
            """SELECT COALESCE(error_class,'unknown') AS error_class, COUNT(*) AS n
               FROM execution_events WHERE status='failed'
               GROUP BY error_class ORDER BY n DESC LIMIT 20""")]
        skills = [dict(r) for r in db.execute(
            """SELECT a.name AS agent, m.skill, m.successes, m.failures, m.updated_at
               FROM agent_skill_memory m JOIN agents a ON a.id=m.agent_id
               ORDER BY m.updated_at DESC LIMIT 50""")]
        bench_history = [dict(r) for r in db.execute(
            """SELECT r.id AS run_id, b.name AS benchmark, r.status, r.created_at,
                      (SELECT COUNT(*) FROM benchmark_agent_runs WHERE run_id=r.id) AS agents,
                      (SELECT COUNT(*) FROM benchmark_agent_runs
                       WHERE run_id=r.id AND verified=1) AS verified
               FROM benchmark_runs r LEFT JOIN benchmark_schemas b ON b.id=r.benchmark_id
               ORDER BY r.created_at DESC LIMIT 30""")]
        comparison_rows = [dict(r) for r in db.execute(
            """SELECT bar.run_id, a.name AS agent, bar.status, bar.verified,
                      bar.sections_completed, bar.sections_total, bar.actions,
                      bar.failed_actions, bar.recoveries, bar.duration_ms,
                      bar.llm_ms, bar.tokens, bar.error, bar.completed_at
               FROM benchmark_agent_runs bar
               LEFT JOIN agents a ON a.id=bar.agent_id
               ORDER BY bar.completed_at DESC LIMIT 100""")]
    total = sum(job_counts.values())
    return {
        'job_counts': job_counts,
        'success_failure': {'completed': job_counts.get('completed', 0),
                            'failed': job_counts.get('failed', 0),
                            'total': total},
        'durations': durations,
        'action_distribution': action_dist,
        'error_classification': error_classes,
        'skill_performance': skills,
        'benchmark_history': bench_history,
        'comparison_rows': comparison_rows,
    }
