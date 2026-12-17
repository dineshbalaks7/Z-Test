import { apiClient, API_BASE_URL } from './client';
export type Json = null | boolean | number | string | Json[] | {
    [key: string]: Json;
};
export interface Application {
    id: string;
    name: string;
    base_url: string;
    description: string | null;
}
export interface Execution {
    id: string;
    application_id: string;
    test_plan_id: string;
    status: string;
    total_test_cases: number;
    completed_test_cases: number;
    passed_count: number;
    failed_count: number;
    blocked_count: number;
    inconclusive_count: number;
    created_at: string;
    started_at: string | null;
    completed_at: string | null;
    stats_json?: {
        parent_execution_id?: string;
    };
}
export interface Score {
    planned_tests: number;
    evaluated_tests: number;
    passed_tests: number;
    failed_tests: number;
    health_score: number | null;
    evaluation_coverage: number | null;
    interpretation: string;
    insufficient_coverage: boolean;
    excluded_outcomes: Record<string, number>;
}
export interface Area {
    area_id: string;
    title: string;
    functionality: string;
    severity: string;
    priority: string;
    affected_test_count: number;
    actual_behaviour: string;
    recommended_investigation: Json;
    related_defect_ids: string[];
}
export interface Insights extends Score {
    execution_id: string;
    application_id: string;
    critical_defect_count: number;
    execution_completion: number | null;
    functionality: (Score & {
        name: string;
    })[];
    areas_to_fix: Area[];
    severity_distribution: Record<string, number>;
    healing: {
        attempts: number;
        verified: number;
    };
    limitations: string[];
}
export interface Dashboard {
    applications: Application[];
    executions: Execution[];
    latest_insights: Insights | null;
}
export interface Discovery {
    id: string;
    application_id: string;
    status: string;
    pages_discovered: number;
    pages_visited: number;
    warnings: string[];
    coverage_limitations: string[];
    error_message: string | null;
}
export interface TestCase {
    id: string;
    title: string;
    description: string;
    suite_name: string;
    category: string;
    priority: string;
    risk_level: string;
    steps: Json[];
    assertions: Json[];
    preconditions: Json[];
    expected_results: string[];
    test_data_refs: Json[];
}
export interface Plan {
    id: string;
    discovery_run_id: string;
    requirements_text?: string;
    name: string;
    application_id: string;
    status: string;
    test_case_count: number;
    approved_version_number: number | null;
    warnings: string[];
    error_message: string | null;
    validation?: {
        is_valid: boolean;
        errors: {
            code: string;
            message: string;
            test_case_id?: string | null;
        }[];
        warnings: {
            code: string;
            message: string;
        }[];
    } | null;
    test_cases?: TestCase[];
}
export interface TestResult {
    id: string;
    test_case_id: string;
    title: string;
    outcome: string;
    error_message: string | null;
    assertion_results: Json[];
    evidence_refs: Json;
    healing_status: string;
}
export interface Defect {
    id: string;
    title: string;
    affected_functionality: string;
    suggested_severity: string;
    suggested_priority: string;
    expected_behaviour: string;
    actual_behaviour: string;
    reproduction_status: string;
    reproduction_steps: string[];
    root_cause_hypotheses: Json;
    investigation_recommendations: Json;
    observed_facts: Json;
    evidence_references: string[];
}
export interface Approval {
    approval_id: string;
    message: string;
    scope: {
        test_case_ids: string[];
        state_changes_possible: boolean;
        approved_version_id: string;
    };
}
export interface Answer {
    text: string;
    intent: string;
    execution_id: string;
    data: Json;
    approval: Approval | null;
    report_url: string | null;
    suggestions: string[];
}
export interface Conversation {
    id: string;
    application_id: string;
    execution_id: string;
    messages: ({
        role: string;
        text: string;
    } & Partial<Answer>)[];
}
export const get = async <T,>(path: string): Promise<T> => (await apiClient.get<T>(path)).data;
export const post = async <T,>(path: string, body: unknown = {}): Promise<T> => (await apiClient.post<T>(path, body)).data;
export const downloadUrl = (path: string) => path.startsWith('/api/v1/') ? API_BASE_URL.replace(/\/api\/v1$/, '') + path : API_BASE_URL + path;
