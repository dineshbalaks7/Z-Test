import { createContext, useContext, useEffect, useRef, useState, type ReactNode, type FormEvent } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowUpRight, Play, Activity, Sparkles, CheckCircle2, AlertTriangle, Download, Send, Plus, Lock } from 'lucide-react';
import { API_BASE_URL, apiClient } from '../api/client';
import { get, post, downloadUrl, type Dashboard, type Execution, type Insights, type Discovery, type Plan, type TestResult, type TestCase, type Defect, type Approval, type Answer, type Conversation, type Json } from '../api/workspace';

interface ArtifactItem {
    id: string;
    artifact_type: string;
    sensitivity_level?: string;
    retention_status?: string;
    filename?: string;
}

const Context = createContext<{
    dashboard?: Dashboard;
    dashboardError?: unknown;
    appId: string;
    executionId: string;
    selectApp: (id: string) => void;
    selectExecution: (id: string) => void;
}>({ appId: '', executionId: '', selectApp: () => { }, selectExecution: () => { } });

export function useWorkspace() {
    return useContext(Context);
}

export function WorkspaceProvider({ children }: {
    children: ReactNode;
}) {
    const data = useQuery({ queryKey: ['dashboard'], queryFn: () => get<Dashboard>('/workspace/dashboard'), refetchInterval: 5000 });
    const [params, setParams] = useSearchParams();
    const [app, setApp] = useState(localStorage.getItem('ztest-app') || '');
    const [execution, setExecution] = useState(localStorage.getItem('ztest-execution') || '');

    const requested = params.get('execution') || execution;
    const requestedRun = data.data?.executions.find((r) => r.id === requested);
    const appId = (requestedRun?.application_id) || (data.data?.applications.some((a) => a.id === app) ? app : '') || data.data?.applications[0]?.id || '';
    const runs = data.data?.executions.filter((r) => r.application_id === appId) || [];
    const executionId = runs.find((r) => r.id === requested)?.id || runs[0]?.id || '';

    function selectApp(id: string) {
        setApp(id);
        setExecution('');
        localStorage.setItem('ztest-app', id);
        localStorage.removeItem('ztest-execution');
        setParams({});
    }
    function selectExecution(id: string) {
        setExecution(id);
        localStorage.setItem('ztest-execution', id);
        setParams(id ? { execution: id } : {});
    }

    return (
        <Context.Provider value={{ dashboard: data.data, dashboardError: data.error, appId, executionId, selectApp, selectExecution }}>
            {children}
        </Context.Provider>
    );
}

function ErrorBox({ error }: { error: unknown }) {
    return <div role="alert" className="notice error">{error instanceof Error ? error.message : String(error)}</div>;
}

function Empty({ text = 'No execution yet. Register an application and start your first test.' }: { text?: string }) {
    return (
        <div className="empty">
            <Activity size={32} />
            <h3>Ready when you are</h3>
            <p>{text}</p>
            <Link className="primary" to="/tests/new">Start a new test <ArrowUpRight size={16} /></Link>
        </div>
    );
}

function Badge({ children }: { children: ReactNode }) {
    return <span className={`status status-${String(children).toLowerCase()}`}>{children}</span>;
}

function JsonView({ value }: { value: unknown }) {
    return <pre className="json-view">{JSON.stringify(value, null, 2)}</pre>;
}

function Title({ eyebrow, title, text, action }: {
    eyebrow: string;
    title: string;
    text: string;
    action?: ReactNode;
}) {
    return (
        <div className="page-title">
            <div>
                <div className="eyebrow">{eyebrow}</div>
                <h2>{title}</h2>
                <p>{text}</p>
            </div>
            {action}
        </div>
    );
}

function useInsights() {
    const { executionId } = useContext(Context);
    return useQuery({
        queryKey: ['insights', executionId],
        queryFn: () => get<Insights>(`/workspace/executions/${executionId}/insights`),
        enabled: !!executionId,
        refetchInterval: 5000,
    });
}

function Metrics({ data }: { data: Insights }) {
    return (
        <div className="metrics">
            {[
                ['Observed health', data.health_score === null ? 'Not Assessed' : `${data.health_score}%`, data.interpretation],
                ['Evaluation coverage', data.evaluation_coverage === null ? 'Not Assessed' : `${data.evaluation_coverage}%`, `${data.evaluated_tests} / ${data.planned_tests} approved instances`],
                ['Passed tests', data.passed_tests, 'Verified assertion outcomes'],
                ['Failed tests', data.failed_tests, `${data.critical_defect_count} critical defects`],
            ].map(([label, value, caption]) => (
                <div className="metric panel" key={String(label)}>
                    <span>{label}</span>
                    <strong>{value}</strong>
                    <small>{caption}</small>
                </div>
            ))}
        </div>
    );
}

function Areas({ data }: { data: Insights }) {
    return (
        <div className="panel">
            <div className="panel-heading">
                <h3>Investigation queue</h3>
                <span>{data.areas_to_fix.length} areas to fix</span>
            </div>
            {data.areas_to_fix.length ? data.areas_to_fix.map((a, idx) => (
                <Link className="area-row" key={a.area_id} to={`/bugs?execution=${data.execution_id}&defect=${a.area_id}`}>
                    <span className="area-index">{idx + 1}</span>
                    <div>
                        <strong>{a.title}</strong>
                        <p>{a.functionality} · {a.affected_test_count} affected tests</p>
                    </div>
                    <Badge>{a.severity}</Badge>
                    <ArrowUpRight size={16} />
                </Link>
            )) : (
                <p className="muted">No defect drafts recorded. Review excluded outcomes and evaluation coverage before drawing conclusions.</p>
            )}
        </div>
    );
}

export function Overview() {
    const { dashboard, appId, executionId } = useContext(Context);
    const insights = useInsights();
    const appRuns = dashboard?.executions.filter((r) => !appId || r.application_id === appId) || [];

    return (
        <>
            <Title
                eyebrow="QUALITY, WITH EVIDENCE"
                title="Your quality workspace."
                text="Discover, test and investigate. Every result has a trail."
                action={<Link className="primary" to="/tests/new"><Plus size={16} /> New test</Link>}
            />
            {!insights.data ? <Empty /> : (
                <>
                    <Metrics data={insights.data} />
                    <div className="two-col">
                        <Areas data={insights.data} />
                        <div className="panel">
                            <div className="panel-heading">
                                <h3>Recovery & analysis</h3>
                                <Sparkles size={18} />
                            </div>
                            <div className="big-number">{insights.data.healing.verified}<small> verified recoveries</small></div>
                            <p className="muted">{insights.data.healing.attempts} healing attempts recorded for this execution.</p>
                            <p>RCA findings remain hypotheses until supported by verification.</p>
                            <Link className="secondary" to="/ask">Ask Z-Test <ArrowUpRight size={16} /></Link>
                        </div>
                    </div>
                </>
            )}
            <div className="panel">
                <div className="panel-heading">
                    <h3>Recent executions</h3>
                    <Link to="/history">View history →</Link>
                </div>
                <RunTable runs={appRuns} />
            </div>
            <div className="quick-links">
                <Link to="/applications">{dashboard?.applications.length ?? 0} registered applications</Link>
                {executionId && (
                    <>
                        <Link to="/executions/live">Open execution</Link>
                        <a href={downloadUrl(`/workspace/executions/${executionId}/report`)}>Download report</a>
                    </>
                )}
            </div>
        </>
    );
}

function RunTable({ runs }: { runs: Execution[] }) {
    const { selectExecution } = useContext(Context);
    return runs.length ? (
        <div className="table-scroll">
            <table>
                <thead>
                    <tr>
                        <th>Execution</th>
                        <th>Created</th>
                        <th>Outcome</th>
                        <th>Passed / failed</th>
                        <th>Completion</th>
                        <th />
                    </tr>
                </thead>
                <tbody>
                    {runs.map((r) => (
                        <tr key={r.id}>
                            <td><code>{r.id.slice(0, 8)}</code></td>
                            <td>{new Date(r.created_at).toLocaleString()}</td>
                            <td><Badge>{r.status}</Badge></td>
                            <td>{r.passed_count} / {r.failed_count}</td>
                            <td>{r.completed_test_cases} / {r.total_test_cases}</td>
                            <td>
                                <Link onClick={() => selectExecution(r.id)} to={`/executions/live?execution=${r.id}`}>
                                    Open <ArrowUpRight size={14} />
                                </Link>
                            </td>
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    ) : (
        <p className="muted">No executions recorded.</p>
    );
}

export function Applications() {
    const { dashboard, selectApp } = useContext(Context);
    return (
        <>
            <Title
                eyebrow="AUTHORISED TARGETS"
                title="Applications"
                text="Your approved websites and testing environments."
                action={<Link className="primary" to="/tests/new">Register application</Link>}
            />
            <div className="application-grid">
                {dashboard?.applications.map((a) => (
                    <div className="panel" key={a.id}>
                        <div>
                            <div className="app-icon">{a.name.slice(0, 1).toUpperCase()}</div>
                            <h3>{a.name}</h3>
                            <p className="muted break-all">{a.base_url}</p>
                        </div>
                        <Link onClick={() => selectApp(a.id)} className="secondary" to="/tests/new">
                            Discover & test <ArrowUpRight size={16} />
                        </Link>
                    </div>
                ))}
            </div>
            {!dashboard?.applications.length && <Empty text="Register a website you are authorised to test." />}
        </>
    );
}

export function NewTest() {
    const { dashboard, appId, selectApp, selectExecution } = useContext(Context);
    const navigate = useNavigate();
    const cache = useQueryClient();
    const existing = dashboard?.applications.find((a) => a.id === appId);
    const [step, setStep] = useState(0);
    const [name, setName] = useState(existing?.name || '');
    const [url, setUrl] = useState(existing?.base_url || 'http://127.0.0.1:8765');
    const [env, setEnv] = useState('testing');
    const [authorised, setAuthorised] = useState(false);
    const [requirements, setRequirements] = useState('Verify navigation and form validation.');
    const [runId, setRunId] = useState('');
    const [planId, setPlanId] = useState('');
    const [error, setError] = useState<unknown>(null);
    const [busy, setBusy] = useState(false);
    const dirtyRef = useRef(false);

    useEffect(() => {
        if (step === 0 && !dirtyRef.current && existing) {
            setName(existing.name);
            setUrl(existing.base_url);
        }
    }, [step, existing?.id]);

    const discovery = useQuery({
        queryKey: ['discovery', runId],
        queryFn: () => get<Discovery>(`/discovery/runs/${runId}`),
        enabled: !!runId,
        refetchInterval: (q) => ['pending', 'running'].includes(q.state.data?.status || '') ? 1000 : false,
    });
    const plan = useQuery({
        queryKey: ['plan', planId],
        queryFn: () => get<Plan>(`/planning/plans/${planId}`),
        enabled: !!planId,
        refetchInterval: (q) => ['pending', 'generating'].includes(q.state.data?.status || '') ? 1000 : false,
    });

    async function perform(fn: () => Promise<void>) {
        setBusy(true);
        setError(null);
        try {
            await fn();
        } catch (e) {
            setError(e);
        } finally {
            setBusy(false);
        }
    }

    async function next() {
        await perform(async () => {
            if (step === 0) {
                if (!name.trim()) throw Error('Enter an application name.');
                if (!url.trim()) throw Error('Enter a target website URL.');
                if (!authorised) throw Error('Confirm you are authorised to test this website.');
                const app = await post<{ id: string }>('/workspace/applications', { name: name.trim(), target_url: url.trim(), environment: env, requirements, authorised });
                selectApp(app.id);
                await cache.invalidateQueries({ queryKey: ['dashboard'] });
                setStep(1);
            } else if (step === 1) {
                if (!requirements.trim()) throw Error('Enter testing requirements to guide discovery and planning.');
                const run = await post<Discovery>('/discovery/runs', { target_url: url.trim(), application_name: name.trim(), max_pages: 8, max_depth: 2 });
                setRunId(run.id);
                setStep(2);
            } else if (step === 2) {
                const p = await post<Plan>('/planning/plans', { discovery_run_id: runId, requirements_text: requirements });
                setPlanId(p.id);
                setStep(3);
            } else if (step === 3) {
                setStep(4);
            } else if (step === 4) {
                await post(`/planning/plans/${planId}/approve`, { reviewer: 'local-reviewer' });
                await plan.refetch();
                setStep(5);
            } else {
                const execution = await post<Execution>('/executions', { test_plan_id: planId });
                await cache.invalidateQueries({ queryKey: ['dashboard'] });
                selectExecution(execution.id);
                navigate(`/executions/live?execution=${execution.id}`);
            }
        });
    }

    async function continueWithoutAI() {
        await perform(async () => {
            const source = plan.data;
            const replacement = await post<Plan>('/planning/plans', {
                discovery_run_id: source?.discovery_run_id || runId,
                requirements_text: source?.requirements_text || requirements,
                use_llm: false,
                bypass_cache: true,
            });
            setPlanId(replacement.id);
            setStep(3);
        });
    }

    const discoveryReady = ['completed', 'partially_completed'].includes(discovery.data?.status || '');
    const planReady = !!plan.data && ['pending_review', 'approved'].includes(plan.data.status);

    return (
        <>
            <Title eyebrow="FROM REQUIREMENT TO EVIDENCE" title="Start a new test" text="A bounded workflow. Review the scope before any execution." />
            <ol className="steps">
                {['Application', 'Requirements', 'Discovery', 'Test planning', 'Review & approve', 'Execute'].map((label, i) => (
                    <li key={label} className={step === i ? 'active' : step > i ? 'done' : ''}>
                        <span>{step > i ? '✓' : i + 1}</span>{label}
                    </li>
                ))}
            </ol>
            <div className="panel wizard">
                {(error || discovery.error || plan.error) && <ErrorBox error={error || discovery.error || plan.error} />}
                {step === 0 && (
                    <>
                        <h3>Where are we testing?</h3>
                        <label>Application name
                            <input
                                value={name}
                                onChange={(e) => { dirtyRef.current = true; setName(e.target.value); }}
                                required
                                placeholder="Customer workspace"
                            />
                        </label>
                        <label>Target website URL
                            <input
                                value={url}
                                onChange={(e) => { dirtyRef.current = true; setUrl(e.target.value); }}
                                type="url"
                                required
                            />
                        </label>
                        <label>Environment
                            <select value={env} onChange={(e) => setEnv(e.target.value)}>
                                <option>testing</option>
                                <option>development</option>
                                <option>staging</option>
                            </select>
                        </label>
                        <label className="check">
                            <input type="checkbox" checked={authorised} onChange={(e) => setAuthorised(e.target.checked)} />
                            I am authorised to discover and test this website.
                        </label>
                    </>
                )}
                {step === 1 && (
                    <>
                        <h3>What should Z-Test verify?</h3>
                        <label>Testing requirements
                            <textarea rows={7} value={requirements} onChange={(e) => setRequirements(e.target.value)} />
                        </label>
                        <p className="muted">Describe expected behaviour, approved accounts and safe testing boundaries. Discovery does not submit forms.</p>
                    </>
                )}
                {step === 2 && (
                    <>
                        <h3>Discovering your application</h3>
                        <Badge>{discovery.data?.status || 'pending'}</Badge>
                        <div className="big-number">{discovery.data?.pages_discovered || 0}<small> pages discovered</small></div>
                        <p>{discovery.data?.pages_visited || 0} pages visited</p>
                        {discovery.data?.warnings.map((w) => <p className="notice" key={w}>{w}</p>)}
                        {discovery.data?.coverage_limitations.map((w) => <p className="muted" key={w}>{w}</p>)}
                        {discovery.data?.error_message && <ErrorBox error={discovery.data.error_message} />}
                        <DiscoveryMap id={runId} />
                    </>
                )}
                {(step === 3 || step === 4) && (
                    <>
                        <h3>{step === 3 ? 'Review generated test cases' : 'Approve this execution scope'}</h3>
                        <Badge>{plan.data?.status || 'generating'}</Badge>
                        <p className="muted">Approval preserves an immutable plan version. State-changing steps may pause for additional approval. Synthetic data and configured preconditions apply.</p>
                        {plan.data?.warnings.map((w) => <p className="notice" key={w}>{w}</p>)}
                        {plan.data?.error_message && <ErrorBox error={plan.data.error_message} />}
                        {plan.data?.validation?.errors?.map((err, idx) => (
                            <div role="alert" className="notice error" key={`${err.code}-${idx}`}>
                                <strong>{err.code}:</strong> {err.message}
                            </div>
                        ))}
                        <CaseList plan={plan.data} refresh={() => void plan.refetch()} />
                        {!!plan.data && !plan.data.test_cases?.length && !['pending', 'generating'].includes(plan.data.status) && (
                            <p className="muted">No executable test cases are present in this draft.</p>
                        )}
                    </>
                )}
                {step === 5 && (
                    <>
                        <CheckCircle2 size={40} className="text-emerald-600" />
                        <h3>Plan approved. Ready to execute.</h3>
                        <p>{plan.data?.test_cases?.length || plan.data?.test_case_count} tests · {name} · {env}</p>
                        <p className="muted">Starting opens an isolated browser context. Evidence collection begins before browser actions.</p>
                    </>
                )}
                {step === 3 && ['failed', 'validation_failed'].includes(plan.data?.status || '') && (
                    <div className="notice">
                        <p>
                            {plan.data?.status === 'failed'
                                ? 'AI planning is unavailable. You can create a new discovery-derived draft without calling Groq. It will still require review and approval, and may cover fewer requirements.'
                                : 'This draft failed validation and cannot be approved as-is. You can regenerate a clean discovery-derived draft without calling AI or go Back to adjust your requirements.'}
                        </p>
                        <button type="button" className="secondary" disabled={busy} onClick={() => void continueWithoutAI()}>Continue without AI</button>
                    </div>
                )}
                <div className="wizard-actions">
                    <span>Step {step + 1} of 6</span>
                    <div className="actions">
                        {step > 0 && step < 5 && (
                            <button type="button" className="secondary" disabled={busy} onClick={() => { setError(null); setStep(step - 1); }}>
                                Back
                            </button>
                        )}
                        <button
                            type="button"
                            className="primary"
                            disabled={busy || (step === 2 && !discoveryReady) || ((step === 3 || step === 4) && !planReady)}
                            onClick={() => void next()}
                        >
                            {busy ? 'Working…' : ['Save application', 'Start discovery', 'Generate test plan', 'Review approval', 'Approve plan', 'Start approved execution'][step]}
                            <ArrowUpRight size={16} />
                        </button>
                    </div>
                </div>
            </div>
        </>
    );
}

function DiscoveryMap({ id }: { id: string }) {
    const map = useQuery({
        queryKey: ['map', id],
        queryFn: () => get<{ pages: { id: string; title: string; url: string }[]; forms: Json[]; potential_workflows: Json[] }>(`/discovery/runs/${id}/map`),
        enabled: !!id,
        refetchInterval: 3000,
    });
    return map.data ? (
        <details>
            <summary>Application map · {map.data.forms.length} forms · {map.data.potential_workflows.length} potential workflows</summary>
            {map.data.pages.map((p) => <p key={p.id}>{p.title} <small>{p.url}</small></p>)}
        </details>
    ) : null;
}

function CaseList({ plan, refresh }: { plan?: Plan; refresh: () => void }) {
    const [error, setError] = useState<unknown>(null);
    const [editingId, setEditingId] = useState<string | null>(null);
    const [draftTitle, setDraftTitle] = useState('');
    const [saving, setSaving] = useState(false);

    async function saveTitle(caseId: string) {
        if (!draftTitle.trim() || !plan?.id) return;
        setSaving(true);
        setError(null);
        try {
            await apiClient.patch(`/planning/plans/${plan.id}/cases/${caseId}`, { title: draftTitle.trim() });
            setEditingId(null);
            refresh();
        } catch (e) {
            setError(e);
        } finally {
            setSaving(false);
        }
    }

    return (
        <div className="case-list">
            {!!error && <ErrorBox error={error} />}
            {plan?.test_cases?.map((c: TestCase) => (
                <details key={c.id}>
                    <summary>
                        <span><Badge>{c.priority}</Badge> {c.title}</span>
                        <small>{c.suite_name} · {c.risk_level} risk</small>
                    </summary>
                    <p>{c.description}</p>
                    <p>Expected: {c.expected_results.join('; ')}</p>
                    {plan.status !== 'approved' && (
                        editingId === c.id ? (
                            <div className="inline-edit-row">
                                <input
                                    aria-label="Edit draft test case title"
                                    value={draftTitle}
                                    onChange={(e) => setDraftTitle(e.target.value)}
                                />
                                <button type="button" className="primary" disabled={saving || !draftTitle.trim()} onClick={() => void saveTitle(c.id)}>Save</button>
                                <button type="button" className="secondary" disabled={saving} onClick={() => setEditingId(null)}>Cancel</button>
                            </div>
                        ) : (
                            <button
                                type="button"
                                className="secondary"
                                onClick={() => { setEditingId(c.id); setDraftTitle(c.title); }}
                            >
                                Edit draft title
                            </button>
                        )
                    )}
                    <h4>Preconditions & test data</h4>
                    <JsonView value={{ preconditions: c.preconditions, test_data: c.test_data_refs }} />
                    <h4>Steps & assertions</h4>
                    <JsonView value={{ steps: c.steps, assertions: c.assertions }} />
                </details>
            ))}
        </div>
    );
}

export function TestPlans() {
    const { appId, selectExecution } = useContext(Context);
    const navigate = useNavigate();
    const cache = useQueryClient();
    const plans = useQuery({
        queryKey: ['plans', appId],
        queryFn: () => get<Plan[]>(`/planning/plans?application_id=${appId}`),
        enabled: !!appId,
        refetchInterval: 3000,
    });
    const [id, setId] = useState('');
    const [error, setError] = useState<unknown>(null);
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        setId('');
        setError(null);
    }, [appId]);

    const detail = useQuery({
        queryKey: ['plan', id],
        queryFn: () => get<Plan>(`/planning/plans/${id}`),
        enabled: !!id,
    });

    async function action(kind: string) {
        setBusy(true);
        try {
            setError(null);
            if (kind === 'execute') {
                const ex = await post<Execution>('/executions', { test_plan_id: id });
                await cache.invalidateQueries({ queryKey: ['dashboard'] });
                selectExecution(ex.id);
                navigate(`/executions/live?execution=${ex.id}`);
            } else {
                await post(`/planning/plans/${id}/${kind}`, { reviewer: 'local-reviewer' });
                await detail.refetch();
                await plans.refetch();
            }
        } catch (e) {
            setError(e);
        } finally {
            setBusy(false);
        }
    }

    return (
        <>
            <Title eyebrow="REVIEW BEFORE RUNNING" title="Test plans" text="Drafts are editable. Approved versions remain immutable." />
            {!!error && <ErrorBox error={error} />}
            <div className="two-col">
                <div className="panel">
                    {!appId ? (
                        <p className="muted">Select an application.</p>
                    ) : plans.data?.length ? (
                        plans.data.map((p) => (
                            <button
                                type="button"
                                className={`list-button ${id === p.id ? 'is-selected' : ''}`}
                                key={p.id}
                                onClick={() => setId(p.id)}
                            >
                                <strong>{p.name}</strong>
                                <Badge>{p.status}</Badge>
                                <small>{p.test_case_count} cases</small>
                            </button>
                        ))
                    ) : (
                        <p className="muted">No test plans generated for this application yet.</p>
                    )}
                </div>
                <div className="panel">
                    {detail.data ? (
                        <>
                            <h3>{detail.data.name}</h3>
                            <div className="actions">
                                {detail.data.status === 'approved' ? (
                                    <button type="button" className="primary" disabled={busy} onClick={() => void action('execute')}>
                                        <Play size={14} /> Start approved execution
                                    </button>
                                ) : (
                                    <>
                                        <button type="button" className="primary" disabled={busy || detail.data.status === 'validation_failed'} onClick={() => void action('approve')}>Approve plan</button>
                                        <button type="button" className="secondary" disabled={busy} onClick={() => void action('reject')}>Reject</button>
                                    </>
                                )}
                            </div>
                            {detail.data.validation?.errors?.map((err, idx) => (
                                <div role="alert" className="notice error" key={`${err.code}-${idx}`}>
                                    <strong>{err.code}:</strong> {err.message}
                                </div>
                            ))}
                            <CaseList plan={detail.data} refresh={() => void detail.refetch()} />
                        </>
                    ) : (
                        <p className="muted">Select a plan to review its tests and assertions.</p>
                    )}
                </div>
            </div>
        </>
    );
}

export function LiveExecution() {
    const { executionId } = useContext(Context);
    const cache = useQueryClient();
    const run = useQuery({ queryKey: ['execution', executionId], queryFn: () => get<Execution>(`/executions/${executionId}`), enabled: !!executionId, refetchInterval: 2000 });
    const cases = useQuery({ queryKey: ['results', executionId], queryFn: () => get<TestResult[]>(`/executions/${executionId}/cases`), enabled: !!executionId, refetchInterval: 2000 });
    const events = useQuery({ queryKey: ['events', executionId], queryFn: () => get<{ id: string; message: string; event_type: string; created_at: string }[]>(`/executions/${executionId}/events`), enabled: !!executionId, refetchInterval: 3000 });
    const approvals = useQuery({ queryKey: ['approvals', executionId], queryFn: () => get<{ id: string; action: string; status: string; risk_reasons: string[] }[]>(`/executions/${executionId}/approvals?status=pending`), enabled: !!executionId, refetchInterval: 2000 });
    const [error, setError] = useState<unknown>(null);
    const [busy, setBusy] = useState(false);
    const [connected, setConnected] = useState(false);

    useEffect(() => {
        if (['completed', 'failed', 'cancelled', 'interrupted'].includes(run.data?.status || '')) {
            void cache.invalidateQueries({ queryKey: ['dashboard'] });
        }
    }, [run.data?.status, cache]);

    const healingApprovals = useQuery({
        queryKey: ['healing-approvals', executionId],
        queryFn: () => get<{ id: string; action: string; message: string; original_locator: Json; proposed_locator: Json }[]>(`/healing/proposals?execution_id=${executionId}&awaiting_only=true`),
        enabled: !!executionId,
        refetchInterval: 2000,
    });

    useEffect(() => {
        if (!executionId) return;
        let lastRefresh = 0;
        const es = new EventSource(`${API_BASE_URL}/workspace/executions/${executionId}/stream`);
        es.onopen = () => setConnected(true);
        es.onerror = () => setConnected(false);
        es.onmessage = () => {
            if (Date.now() - lastRefresh < 500) return;
            lastRefresh = Date.now();
            void events.refetch();
            void run.refetch();
        };
        es.addEventListener('complete', () => {
            void events.refetch();
            void run.refetch();
            void cases.refetch();
            es.close();
            setConnected(false);
        });
        return () => es.close();
    }, [executionId]);

    async function command(path: string, body: unknown = {}) {
        setBusy(true);
        setError(null);
        try {
            await post(`/executions/${executionId}/${path}`, body);
            await approvals.refetch();
            await run.refetch();
        } catch (e) {
            setError(e);
        } finally {
            setBusy(false);
        }
    }

    async function decideHealing(id: string, decision: string) {
        setBusy(true);
        setError(null);
        try {
            await post(`/healing/attempts/${id}/decision`, { decision, reviewer: 'local-reviewer' });
            await healingApprovals.refetch();
        } catch (e) {
            setError(e);
        } finally {
            setBusy(false);
        }
    }

    if (!executionId) return <Empty />;
    const isTerminal = ['completed', 'failed', 'cancelled', 'interrupted'].includes(run.data?.status || '');

    return (
        <>
            <Title
                eyebrow="EXECUTION CONTROL ROOM"
                title="Watch the evidence build."
                text={connected ? 'Connected to live events · polling fallback active' : 'Polling execution updates every 2 seconds'}
                action={
                    <button type="button" className="secondary" disabled={busy || isTerminal} onClick={() => void command('cancel')}>
                        Cancel execution
                    </button>
                }
            />
            {(error || run.error || cases.error || events.error) && <ErrorBox error={error || run.error || cases.error || events.error} />}
            <div className="panel">
                <div className="panel-heading">
                    <h3><code>{executionId.slice(0, 8)}</code></h3>
                    <Badge>{run.data?.status || 'loading'}</Badge>
                </div>
                <progress max={run.data?.total_test_cases || 1} value={run.data?.completed_test_cases || 0} />
                <p>
                    {run.data?.completed_test_cases || 0} / {run.data?.total_test_cases || 0} completed · {run.data?.passed_count || 0} passed · {run.data?.failed_count || 0} failed · {run.data?.blocked_count || 0} blocked · {run.data?.inconclusive_count || 0} inconclusive
                </p>
            </div>

            {approvals.data?.map((a) => (
                <div className="notice" key={a.id}>
                    <strong>Approval required: {a.action}</strong>
                    <p>{a.risk_reasons?.join('; ')}</p>
                    <button type="button" className="primary" disabled={busy} onClick={() => void command(`approvals/${a.id}/decide`, { decision: 'approved' })}>Approve this action</button>
                    <button type="button" className="secondary" disabled={busy} onClick={() => void command(`approvals/${a.id}/decide`, { decision: 'rejected' })}>Reject</button>
                </div>
            ))}

            {['awaiting_approval', 'paused', 'interrupted'].includes(run.data?.status || '') && (
                <div className="actions">
                    <button type="button" className="primary" disabled={busy} onClick={() => void command('resume')}>Resume after review</button>
                </div>
            )}

            {healingApprovals.data?.map((a) => (
                <div className="approval-card" key={a.id}>
                    <h3>Review locator recovery: {a.action}</h3>
                    <p>{a.message}</p>
                    <JsonView value={{ original: a.original_locator, proposed: a.proposed_locator }} />
                    <div className="actions">
                        <button type="button" className="primary" disabled={busy} onClick={() => void decideHealing(a.id, 'approved')}>Approve locator recovery</button>
                        <button type="button" className="secondary" disabled={busy} onClick={() => void decideHealing(a.id, 'rejected')}>Reject locator recovery</button>
                    </div>
                </div>
            ))}

            <div className="two-col">
                <div className="panel">
                    <h3>Test outcomes</h3>
                    {cases.data?.map((c) => (
                        <details key={c.id}>
                            <summary>
                                <span>{c.title}</span>
                                <Badge>{c.outcome}</Badge>
                            </summary>
                            {c.error_message && <p>{c.error_message}</p>}
                            <JsonView value={{ assertions: c.assertion_results, healing: c.healing_status, evidence: c.evidence_refs }} />
                        </details>
                    ))}
                </div>
                <div className="panel">
                    <h3>Execution timeline</h3>
                    <div className="timeline">
                        {events.data?.map((e) => (
                            <div key={e.id}>
                                <time>{new Date(e.created_at).toLocaleTimeString()}</time>
                                <p>{e.message}</p>
                                <small>{e.event_type}</small>
                            </div>
                        ))}
                    </div>
                </div>
            </div>
            <Evidence executionId={executionId} />
        </>
    );
}

function Evidence({ executionId }: { executionId: string }) {
    const data = useQuery({
        queryKey: ['evidence', executionId],
        queryFn: () => get<ArtifactItem[]>(`/evidence/executions/${executionId}/artifacts`),
        enabled: !!executionId,
        refetchInterval: 5000,
    });
    const visible = (data.data || []).filter((e) => e.retention_status !== 'deleted');
    return (
        <div className="panel">
            <h3>Evidence artifacts</h3>
            {data.error && <ErrorBox error={data.error} />}
            <div className="evidence-grid">
                {visible.map((e) => {
                    const isRestricted = e.sensitivity_level === 'restricted';
                    const isScreenshot = !isRestricted && e.artifact_type.includes('screenshot');
                    const href = downloadUrl(
                        isRestricted
                            ? `/evidence/artifacts/${e.id}/download?allow_restricted=true`
                            : `/evidence/artifacts/${e.id}/download`,
                    );
                    return (
                        <a key={e.id} target="_blank" rel="noreferrer" href={href}>
                            {isScreenshot ? (
                                <img alt={`Captured evidence ${e.id}`} loading="lazy" src={downloadUrl(`/evidence/artifacts/${e.id}/download`)} />
                            ) : isRestricted ? (
                                <Lock size={20} />
                            ) : (
                                <Download size={20} />
                            )}
                            <span>{e.artifact_type} · {e.id.slice(0, 8)}{isRestricted ? ' (restricted)' : ''}</span>
                        </a>
                    );
                })}
            </div>
            {!visible.length && <p className="muted">No downloadable evidence available yet.</p>}
        </div>
    );
}

export function HealthInsights() {
    const data = useInsights();
    if (data.error) return <ErrorBox error={data.error} />;
    if (!data.data) return <Empty />;
    const d = data.data;
    const severities = Object.entries(d.severity_distribution);

    return (
        <>
            <Title eyebrow="OBSERVED FUNCTIONAL QUALITY" title="Health & insights" text="A deterministic score for one execution and its approved scope." />
            <Metrics data={d} />
            {d.insufficient_coverage && (
                <div className="notice">
                    <AlertTriangle size={18} /> Evaluation coverage is below the configured threshold. Untested outcomes cannot support a health claim.
                </div>
            )}
            {d.critical_defect_count > 0 && (
                <div className="notice error">{d.critical_defect_count} critical defects require attention regardless of score.</div>
            )}
            <div className="two-col">
                <div className="panel">
                    <h3>Functionality health</h3>
                    {d.functionality.length ? d.functionality.map((f) => (
                        <div className="functionality" key={f.name}>
                            <div><strong>{f.name}</strong><span>{f.health_score === null ? 'Not Assessed' : `${f.health_score}%`}</span></div>
                            <progress max={100} value={f.health_score || 0} />
                            <small>{f.evaluated_tests}/{f.planned_tests} evaluated · {f.failed_tests} failed · coverage {f.evaluation_coverage ?? '—'}%</small>
                        </div>
                    )) : <p className="muted">No functional area metrics available.</p>}
                </div>
                <div className="panel">
                    <h3>Outcome distribution</h3>
                    {Object.entries({ passed: d.passed_tests, failed: d.failed_tests, ...d.excluded_outcomes })
                        .filter(([, v]) => v > 0)
                        .map(([k, v]) => (
                            <div className="distribution" key={k}>
                                <span>{k.replace(/_/g, ' ')}</span>
                                <div style={{ width: `${Math.max(2, (v / Math.max(1, d.planned_tests)) * 100)}%` }} />
                                <strong>{v}</strong>
                            </div>
                        ))}
                    <h3>Defect severity</h3>
                    {severities.length ? severities.map(([k, v]) => (
                        <p key={k}><Badge>{k}</Badge> <strong>{v}</strong></p>
                    )) : <p className="muted">No defect drafts recorded.</p>}
                </div>
            </div>
            <Areas data={d} />
            <div className="notice">{d.limitations.map((l) => <p key={l}>{l}</p>)}</div>
        </>
    );
}

export function BugExplorer() {
    const { executionId } = useContext(Context);
    const [params] = useSearchParams();
    const data = useQuery({
        queryKey: ['defects', executionId],
        queryFn: () => get<Defect[]>(`/workspace/executions/${executionId}/defects`),
        enabled: !!executionId,
    });
    const [filter, setFilter] = useState('');
    const [selected, setSelected] = useState<Defect | null>(null);

    useEffect(() => {
        setSelected(null);
    }, [executionId]);

    useEffect(() => {
        const defectParam = params.get('defect');
        if (defectParam && data.data?.length) {
            const found = data.data.find((d) => d.id === defectParam);
            if (found) setSelected(found);
        }
    }, [params, data.data]);

    if (!executionId) return <Empty />;

    const filtered = data.data?.filter((d) =>
        `${d.title} ${d.suggested_severity} ${d.affected_functionality}`.toLowerCase().includes(filter.toLowerCase()),
    ) || [];

    const facts = Array.isArray(selected?.observed_facts) ? selected.observed_facts : [];
    const hyps = Array.isArray(selected?.root_cause_hypotheses) ? selected.root_cause_hypotheses : [];
    const recs = Array.isArray(selected?.investigation_recommendations) ? selected.investigation_recommendations : [];

    return (
        <>
            <Title eyebrow="FOLLOW THE FAILURE" title="Bug explorer" text="Confirmed observations. Suspected causes. Actionable investigations." />
            <div style={{ marginBottom: 18 }}>
                <input
                    aria-label="Filter defects"
                    placeholder="Filter by title, severity or functionality…"
                    value={filter}
                    onChange={(e) => setFilter(e.target.value)}
                />
            </div>
            {data.error && <ErrorBox error={data.error} />}
            <div className="two-col">
                <div className="panel">
                    {filtered.map((d) => (
                        <button
                            type="button"
                            className={`list-button ${selected?.id === d.id ? 'is-selected' : ''}`}
                            key={d.id}
                            onClick={() => setSelected(d)}
                        >
                            <Badge>{d.suggested_severity}</Badge>
                            <strong>{d.title}</strong>
                            <small>{d.affected_functionality} · {d.reproduction_status.replace(/_/g, ' ')}</small>
                        </button>
                    ))}
                    {!filtered.length && <p className="muted">{data.data?.length ? 'No matching defects.' : 'No defect drafts recorded in this execution.'}</p>}
                </div>
                <div className="panel">
                    {selected ? (
                        <>
                            <div className="actions" style={{ marginTop: 0 }}>
                                <Badge>{selected.suggested_severity}</Badge>
                                <Badge>{selected.suggested_priority}</Badge>
                                <Badge>{selected.reproduction_status}</Badge>
                            </div>
                            <h3>{selected.title}</h3>
                            <h4>Expected behaviour</h4>
                            <p>{selected.expected_behaviour}</p>
                            <h4>Actual behaviour</h4>
                            <p>{selected.actual_behaviour}</p>
                            <h4>Reproduction steps</h4>
                            <ol className="rca-list">
                                {selected.reproduction_steps.map((s, i) => (
                                    <li className="rca-item" key={i}>{i + 1}. {s}</li>
                                ))}
                            </ol>
                            <h4>Confirmed observations</h4>
                            {facts.length ? (
                                <ul className="rca-list">
                                    {facts.map((f, i) => {
                                        const rec = typeof f === 'object' && f !== null ? (f as Record<string, unknown>) : null;
                                        return (
                                            <li className="rca-item" key={i}>
                                                <p>{String(rec?.statement || JSON.stringify(f))}</p>
                                            </li>
                                        );
                                    })}
                                </ul>
                            ) : <p className="muted">No confirmed facts extracted.</p>}

                            <h4>Root cause hypotheses · unverified</h4>
                            {hyps.length ? (
                                <ul className="rca-list">
                                    {hyps.map((h, i) => {
                                        const rec = typeof h === 'object' && h !== null ? (h as Record<string, unknown>) : null;
                                        return (
                                            <li className="rca-item" key={i}>
                                                <strong>{String(rec?.suspected_failure_layer || 'Suspected cause')}</strong>
                                                <p>{String(rec?.description || JSON.stringify(h))}</p>
                                            </li>
                                        );
                                    })}
                                </ul>
                            ) : <p className="muted">No root cause hypotheses recorded.</p>}

                            <h4>Recommended investigation</h4>
                            {recs.length ? (
                                <ul className="rca-list">
                                    {recs.map((r, i) => {
                                        const rec = typeof r === 'object' && r !== null ? (r as Record<string, unknown>) : null;
                                        return (
                                            <li className="rca-item" key={i}>
                                                <strong>{String(rec?.title || 'Recommendation')}</strong>
                                                <p>{String(rec?.action_description || rec?.action || JSON.stringify(r))}</p>
                                            </li>
                                        );
                                    })}
                                </ul>
                            ) : <p className="muted">No recommendations recorded.</p>}

                            <details>
                                <summary>Raw RCA evidence payload</summary>
                                <JsonView value={{ observed_facts: selected.observed_facts, root_cause_hypotheses: selected.root_cause_hypotheses, investigation_recommendations: selected.investigation_recommendations, evidence_references: selected.evidence_references }} />
                            </details>

                            <div className="actions">
                                <Link to={`/ask?execution=${executionId}&defect=${selected.id}`} className="secondary">Ask about this defect</Link>
                                <Link to="/history" className="secondary">Prepare retest</Link>
                                <a className="secondary" href={downloadUrl(`/workspace/executions/${executionId}/report?defect_id=${selected.id}`)}>Defect PDF</a>
                            </div>
                        </>
                    ) : (
                        <p className="muted">Select a defect to investigate its evidence and RCA.</p>
                    )}
                </div>
            </div>
            <Evidence executionId={executionId} />
        </>
    );
}

function ApprovalCard({ approval, onStarted }: {
    approval: Approval;
    onStarted: (execution: Execution) => void;
}) {
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<unknown>(null);
    return (
        <div className="approval-card">
            <h4>Review retest scope</h4>
            <p>{approval.scope.test_case_ids.length} tests · plan version {approval.scope.approved_version_id.slice(0, 8)}</p>
            <p>{approval.scope.state_changes_possible ? 'Browser actions may change test application data.' : 'Approved read-only steps will run in an isolated browser.'}</p>
            <JsonView value={approval.scope.test_case_ids} />
            <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={async () => {
                    setBusy(true);
                    setError(null);
                    try {
                        const ex = await post<Execution>(`/workspace/approvals/${approval.approval_id}/confirm`, { confirm: true });
                        onStarted(ex);
                    } catch (e) {
                        setError(e);
                        setBusy(false);
                    }
                }}
            >
                Confirm and start retest
            </button>
            {!!error && <ErrorBox error={error} />}
        </div>
    );
}

export function AskZTest() {
    const { appId, executionId, selectExecution } = useContext(Context);
    const cache = useQueryClient();
    const navigate = useNavigate();
    const [params] = useSearchParams();
    const [conversation, setConversation] = useState<Conversation | null>(null);
    const defectParam = params.get('defect');
    const [text, setText] = useState(defectParam ? `Explain defect ${defectParam}` : '');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<unknown>(null);
    const messagesEndRef = useRef<HTMLDivElement>(null);

    const history = useQuery({
        queryKey: ['conversations', appId],
        queryFn: () => get<Conversation[]>(`/workspace/conversations?application_id=${appId}`),
        enabled: !!appId,
    });

    useEffect(() => {
        setConversation(null);
    }, [executionId]);

    useEffect(() => {
        if (defectParam) {
            setText(`Explain defect ${defectParam}`);
        }
    }, [defectParam]);

    useEffect(() => {
        messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }, [conversation?.messages.length, busy]);

    async function send(e?: FormEvent, suggestion?: string) {
        e?.preventDefault();
        const question = suggestion || text;
        if (!question.trim() || busy) return;
        setBusy(true);
        setError(null);
        try {
            const c = conversation || await post<Conversation>('/workspace/conversations', { application_id: appId, execution_id: executionId });
            const answer = await post<Answer>(`/workspace/conversations/${c.id}/messages`, { message: question });
            setConversation({ ...c, messages: [...c.messages, { role: 'user', text: question }, { role: 'assistant', ...answer }] });
            if (!suggestion) setText('');
            await history.refetch();
        } catch (err) {
            setError(err);
        } finally {
            setBusy(false);
        }
    }

    return (
        <>
            <Title
                eyebrow="ANSWERS, GROUNDED IN YOUR RUN"
                title="Ask Z-Test"
                text="An assistant connected to your execution, evidence and existing analysis."
                action={<button type="button" className="secondary" onClick={() => setConversation(null)}>New conversation</button>}
            />
            {!executionId ? <Empty /> : (
                <div className="chat-layout">
                    <aside className="panel chat-history">
                        <h3>Conversations</h3>
                        {history.data?.filter((c) => c.execution_id === executionId).map((c) => (
                            <button
                                type="button"
                                className={`list-button ${conversation?.id === c.id ? 'is-selected' : ''}`}
                                key={c.id}
                                onClick={() => setConversation(c)}
                            >
                                {c.messages[0]?.text.slice(0, 45) || 'New conversation'}
                            </button>
                        ))}
                    </aside>
                    <div className="panel chat">
                        <div className="chat-context"><Sparkles size={16} /> Execution {executionId.slice(0, 8)} · selected application only</div>
                        <div className="messages" aria-live="polite">
                            {!conversation?.messages.length && (
                                <div className="chat-welcome">
                                    <Sparkles size={32} />
                                    <h3>What would you like to investigate?</h3>
                                    <p>Ask a question about this execution. Answers come from stored results.</p>
                                    <div className="suggestions">
                                        {['Summarise my latest execution', 'What are the critical defects?', 'What should I fix first?', 'Show failure screenshots', 'Did self-healing work?', 'Compare my latest executions'].map((s) => (
                                            <button type="button" key={s} onClick={() => void send(undefined, s)}>
                                                {s}
                                                <ArrowUpRight size={14} />
                                            </button>
                                        ))}
                                    </div>
                                </div>
                            )}
                            {conversation?.messages.map((m, i) => (
                                <article className={`message ${m.role}`} key={i}>
                                    <small>{m.role === 'user' ? 'YOU' : 'Z-TEST'}</small>
                                    <p>{m.text}</p>
                                    {m.data && (
                                        <details>
                                            <summary>Retrieved records · {m.intent}</summary>
                                            <JsonView value={m.data} />
                                            {Array.isArray(m.data) && m.data.map((record: Json, j) => (
                                                typeof record === 'object' && record !== null && 'download_url' in record && typeof record.download_url === 'string' ? (
                                                    <a className="secondary" key={j} href={downloadUrl(record.download_url)} target="_blank" rel="noreferrer">Open evidence</a>
                                                ) : null
                                            ))}
                                        </details>
                                    )}
                                    {m.report_url && <a className="secondary" href={downloadUrl(m.report_url)}>Download PDF</a>}
                                    {m.approval && (
                                        <ApprovalCard
                                            approval={m.approval}
                                            onStarted={async (ex) => {
                                                await cache.invalidateQueries({ queryKey: ['dashboard'] });
                                                selectExecution(ex.id);
                                                navigate(`/executions/live?execution=${ex.id}`);
                                            }}
                                        />
                                    )}
                                </article>
                            ))}
                            {busy && <div className="loading-pulse">Retrieving execution records…</div>}
                            <div ref={messagesEndRef} />
                        </div>
                        {!!error && <ErrorBox error={error} />}
                        <form className="chat-input" onSubmit={(e) => void send(e)}>
                            <input
                                aria-label="Message Ask Z-Test"
                                value={text}
                                onChange={(e) => setText(e.target.value)}
                                placeholder="Ask about this execution…"
                                maxLength={4000}
                            />
                            <button type="submit" className="primary" disabled={busy || !text.trim()} aria-label="Send message">
                                <Send size={18} />
                            </button>
                        </form>
                    </div>
                </div>
            )}
        </>
    );
}

export function TestHistory() {
    const { dashboard, appId, executionId, selectExecution } = useContext(Context);
    const navigate = useNavigate();
    const cache = useQueryClient();
    const [safe, setSafe] = useState(false);
    const [approval, setApproval] = useState<Approval | null>(null);
    const [error, setError] = useState<unknown>(null);
    const [comparison, setComparison] = useState<Json | null>(null);
    const [selected, setSelected] = useState<string[]>([]);
    const runs = dashboard?.executions.filter((r) => r.application_id === appId) || [];
    const otherRuns = runs.filter((r) => r.id !== executionId);
    const [compareId, setCompareId] = useState('');
    const failed = useQuery({
        queryKey: ['failed', executionId],
        queryFn: () => get<TestResult[]>(`/executions/${executionId}/cases`),
        enabled: !!executionId,
    });

    useEffect(() => {
        setApproval(null);
        setSelected([]);
        setComparison(null);
        setError(null);
        setCompareId(otherRuns[0]?.id || '');
    }, [executionId, appId]);

    const failedCases = failed.data?.filter((r) => r.outcome === 'failed') || [];

    return (
        <>
            <Title eyebrow="A PRESERVED AUDIT TRAIL" title="Test history" text="Historical outcomes stay intact. Retests create a linked execution." />
            <div className="panel"><RunTable runs={runs} /></div>
            {executionId && (
                <div className="panel">
                    <h3>Retest selected execution</h3>
                    {failedCases.length ? (
                        <>
                            <p className="muted">Select failed tests. Leave all unchecked to prepare every eligible failure.</p>
                            {failedCases.map((r) => (
                                <label className="check" key={r.id}>
                                    <input
                                        type="checkbox"
                                        checked={selected.includes(r.test_case_id)}
                                        onChange={(e) => setSelected(e.target.checked ? [...selected, r.test_case_id] : selected.filter((id) => id !== r.test_case_id))}
                                    />
                                    {r.title}
                                </label>
                            ))}
                        </>
                    ) : (
                        <p className="muted">No failed tests recorded in this execution to retest.</p>
                    )}
                    <label className="check">
                        <input type="checkbox" checked={safe} onChange={(e) => setSafe(e.target.checked)} />
                        An isolated testing environment and approved preconditions are available for state-changing actions.
                    </label>
                    <div className="actions">
                        <button
                            type="button"
                            className="primary"
                            disabled={!failedCases.length}
                            onClick={async () => {
                                try {
                                    setApproval(await post<Approval>(`/workspace/executions/${executionId}/retest`, {
                                        safe_environment_confirmed: safe,
                                        test_case_ids: selected.length ? selected : undefined,
                                    }));
                                    setError(null);
                                } catch (e) {
                                    setError(e);
                                }
                            }}
                        >
                            Prepare retest
                        </button>
                        {otherRuns.length > 0 && (
                            <>
                                <select aria-label="Comparison execution" value={compareId || otherRuns[0]?.id} onChange={(e) => setCompareId(e.target.value)}>
                                    {otherRuns.map((r) => (
                                        <option key={r.id} value={r.id}>Compare vs {r.id.slice(0, 8)} ({r.status})</option>
                                    ))}
                                </select>
                                <button
                                    type="button"
                                    className="secondary"
                                    onClick={async () => {
                                        try {
                                            setError(null);
                                            const targetId = compareId || otherRuns[0]?.id;
                                            setComparison(await get<Json>(`/workspace/executions/${executionId}/compare/${targetId}`));
                                        } catch (e) {
                                            setError(e);
                                        }
                                    }}
                                >
                                    Compare executions
                                </button>
                            </>
                        )}
                        <a className="secondary" href={downloadUrl(`/workspace/executions/${executionId}/report`)}>Download report</a>
                    </div>
                    {!!error && <ErrorBox error={error} />}
                    {approval && (
                        <ApprovalCard
                            approval={approval}
                            onStarted={async (ex) => {
                                await cache.invalidateQueries({ queryKey: ['dashboard'] });
                                selectExecution(ex.id);
                                navigate(`/executions/live?execution=${ex.id}`);
                            }}
                        />
                    )}
                    {comparison && <JsonView value={comparison} />}
                </div>
            )}
        </>
    );
}

export function Reports() {
    const { dashboard, appId, executionId } = useContext(Context);
    const runs = dashboard?.executions.filter((r) => r.application_id === appId) || [];
    return (
        <>
            <Title eyebrow="SHARE THE FINDINGS" title="Testing reports" text="Reports are generated on demand from recorded results and redacted evidence." />
            <div className="panel">
                {runs.map((r) => (
                    <div className="report-row" key={r.id}>
                        <div>
                            <h3>
                                Application testing summary {r.id === executionId && <Badge>selected</Badge>}
                            </h3>
                            <p className="muted">
                                {r.id.slice(0, 8)} · {new Date(r.created_at).toLocaleString()} · {r.status} · {r.passed_count} passed / {r.failed_count} failed
                            </p>
                        </div>
                        <div className="actions">
                            <a className="primary" href={downloadUrl(`/workspace/executions/${r.id}/report`)}><Download size={16} /> PDF</a>
                            <a className="secondary" href={downloadUrl(`/workspace/executions/${r.id}/report?format=json`)}>JSON</a>
                        </div>
                    </div>
                ))}
                {!runs.length && <p className="muted">Complete an execution to generate a report.</p>}
            </div>
        </>
    );
}

export function Settings() {
    return (
        <>
            <Title eyebrow="LOCAL WORKSPACE" title="Settings & guardrails" text="Runtime limits are configured in the backend environment file." />
            <div className="panel">
                <h3>Authorised execution</h3>
                <p>Target URL allowlists and private-network restrictions apply to discovery, execution and retests. High-risk steps require review.</p>
                <h3>Model & privacy</h3>
                <p>Groq configuration, budgets and redaction policies use the existing backend settings. Credentials are supplied only at execution time and are never displayed here.</p>
                <h3>Local session</h3>
                <p>This prototype uses the existing local owner scope. It is intended for a trusted, single-user localhost demonstration, not an internet-facing multi-user deployment.</p>
                <h3>Useful endpoints</h3>
                <a className="secondary" href={API_BASE_URL.replace('/api/v1', '/docs')} target="_blank" rel="noreferrer">Open API documentation <ArrowUpRight size={16} /></a>
            </div>
        </>
    );
}
