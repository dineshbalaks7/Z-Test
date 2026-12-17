"""Deterministic observed functional scores and evidence-based investigation order."""
from collections import Counter, defaultdict
from sqlalchemy.inspection import inspect
from fastapi.encoders import jsonable_encoder
from app.models import TestExecution, TestCaseExecution, TestPlanVersion, DefectDraft, RootCauseAnalysis
from app.core.exceptions import NotFoundError, ExecutionAccessDeniedError
from app.evidence.redaction import RedactionService


def public_record(row):
    return RedactionService().redact_payload(jsonable_encoder({c.key: getattr(row, c.key) for c in inspect(row).mapper.column_attrs}))[0]


def owned_execution(db, execution_id, owner):
    row = db.get(TestExecution, execution_id)
    if row is None:
        raise NotFoundError("Execution not found")
    if row.owner_id != owner:
        raise ExecutionAccessDeniedError(execution_id)
    return row


def score(outcomes, planned, settings):
    counts = Counter(outcomes)
    passed = counts['passed'] + counts['passed_with_healing']
    failed = counts['failed']
    evaluated = passed + failed
    value = round(passed / evaluated * 100, 2) if evaluated else None
    coverage = round(evaluated / planned * 100, 2) if planned else None
    interpretation = 'Not Assessed'
    if value is not None:
        interpretation = next((label for threshold, label in [
            (settings.HEALTH_SCORE_HEALTHY_THRESHOLD, 'Healthy'),
            (settings.HEALTH_SCORE_IMPROVEMENT_THRESHOLD, 'Needs Improvement'),
            (settings.HEALTH_SCORE_POOR_THRESHOLD, 'Poor')] if value >= threshold), 'Critical Attention Required')
    return dict(planned_tests=planned, evaluated_tests=evaluated, passed_tests=passed, failed_tests=failed,
        excluded_outcomes={k: counts[k] for k in ['blocked', 'automation_error', 'inconclusive', 'skipped', 'cancelled', 'pending', 'running']},
        health_score=value, interpretation=interpretation, evaluation_coverage=coverage,
        insufficient_coverage=coverage is None or coverage < settings.HEALTH_SCORE_MIN_EVALUATION_COVERAGE)


def execution_insights(db, execution_id, owner, settings):
    ex = owned_execution(db, execution_id, owner)
    results = db.query(TestCaseExecution).filter_by(execution_id=ex.id).order_by(TestCaseExecution.order_index).all()
    version = db.get(TestPlanVersion, ex.approved_version_id)
    cases = (version.snapshot_json or {}).get('test_cases', []) if version else []
    selected = (ex.stats_json or {}).get('selected_test_case_ids')
    if selected:
        cases = [c for c in cases if c['id'] in selected]
    case_map = {c['id']: c for c in cases}
    defects = db.query(DefectDraft).filter_by(execution_id=ex.id, owner_id=owner).all()
    # Latest analysis per test only; reanalysis must never multiply defect counts.
    latest = {}
    for d in sorted(defects, key=lambda d: str(d.created_at)):
        latest[d.test_case_id] = d
    defects = list(latest.values())
    totals = score([r.outcome for r in results], ex.total_test_cases, settings)
    categories = defaultdict(lambda: dict(cases=[], outcomes=[], defects=[]))
    for c in cases:
        categories[c.get('suite_name') or c.get('category', 'General')]['cases'].append(c)
    for r in results:
        base = r.test_case_id.split('__row_')[0]
        c = case_map.get(base, {})
        categories[c.get('suite_name') or c.get('category', 'General')]['outcomes'].append(r.outcome)
    for d in defects:
        c = case_map.get(d.test_case_id.split('__row_')[0], {})
        categories[c.get('suite_name') or c.get('category', 'General')]['defects'].append(d)
    functionality = []
    # Dataset executions expand only the dataset target (same rule as the graph).
    from app.models import TestDataset, TestDatasetVersion
    ds = db.get(TestDataset, ex.dataset_id) if ex.dataset_id else None
    dv = db.get(TestDatasetVersion, ex.dataset_version_id) if ex.dataset_version_id else None
    row_scope = (ex.stats_json or {}).get('dataset_row_indices')
    rows = (dv.snapshot_json or {}).get('rows', []) if dv else []
    if row_scope is not None:
        rows = [r for r in rows if r.get('row_index') in row_scope]
    for name, group in categories.items():
        planned = len(group['cases'])
        if ds:
            planned = sum(1 for c in group['cases'] if ds.test_case_id is None or c['id'] == ds.test_case_id) * len(rows)
        functionality.append(dict(name=name, **score(group['outcomes'], planned, settings),
            critical_defect_count=sum(d.suggested_severity.lower() == 'critical' for d in group['defects']),
            high_severity_defect_count=sum(d.suggested_severity.lower() == 'high' for d in group['defects'])))
    areas = defaultdict(list)
    from app.models import FailureFingerprintRecord
    fingerprints = {f.fingerprint_hash: f for f in db.query(FailureFingerprintRecord).filter_by(application_id=ex.application_id, owner_id=owner).all()}
    for d in defects:
        fp = fingerprints.get(d.failure_fingerprint)
        areas[(d.affected_functionality, tuple(d.failure_categories), tuple(d.suspected_failure_layers),
               fp.normalised_endpoint if fp else d.failure_fingerprint, fp.requirement_ref if fp else None)].append(d)
    ordered = []
    severity_rank = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
    for group in areas.values():
        d = min(group, key=lambda d: severity_rank.get(d.suggested_severity.lower(), 4))
        analysis = db.get(RootCauseAnalysis, d.analysis_id)
        business_importance = min((severity_rank.get(case_map.get(x.test_case_id.split('__row_')[0], {}).get('priority', 'medium'), 2) for x in group), default=2)
        workflow_interruption = any(case_map.get(x.test_case_id.split('__row_')[0], {}).get('category') == 'workflow' for x in group)
        ordered.append(dict(area_id=d.id, functionality=d.affected_functionality, title=d.title,
            description=d.description, severity=d.suggested_severity, priority=d.suggested_priority,
            affected_test_count=len({x.test_case_id for x in group}), expected_behaviour=d.expected_behaviour,
            actual_behaviour=d.actual_behaviour, evidence_references=list(dict.fromkeys(e for x in group for e in x.evidence_references)),
            suspected_failure_layers=d.suspected_failure_layers, root_cause_hypotheses=d.root_cause_hypotheses,
            recommended_investigation=d.investigation_recommendations, reproduction_status=d.reproduction_status,
            business_importance_rank=business_importance, workflow_interruption=workflow_interruption,
            evidence_strength=analysis.evidence_strength if analysis else 'insufficient',
            related_defect_ids=[x.id for x in group]))
    strength_rank = {'strong':0, 'moderate':1, 'weak':2, 'insufficient':3}
    ordered.sort(key=lambda a: (severity_rank.get(a['severity'].lower(), 4), a['business_importance_rank'],
        -a['affected_test_count'], -int(a['workflow_interruption']), strength_rank.get(a['evidence_strength'], 3), a['area_id']))
    return dict(execution_id=ex.id, application_id=ex.application_id, **totals,
        execution_completion=round(ex.completed_test_cases / ex.total_test_cases * 100, 2) if ex.total_test_cases else None,
        critical_defect_count=sum(d.suggested_severity.lower() == 'critical' for d in defects),
        severity_distribution=dict(Counter(d.suggested_severity for d in defects)),
        functionality=functionality, areas_to_fix=ordered[:settings.AREAS_TO_FIX_MAX_ITEMS] if settings.AREAS_TO_FIX_ENABLED else [],
        healing=dict(attempts=ex.healing_attempts_count, verified=ex.verified_healings_count),
        limitations=['Observed functional testing score; not security, accessibility or production readiness certification.',
            'Discovered functionality coverage is not measured by execution pass rate.',
            'Suspected causes require investigation; a single passing retest does not prove a permanent fix.'])
