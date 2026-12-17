import { Activity, AppWindow, Bug, ClipboardList, FileBarChart2, GitCompareArrows, LayoutDashboard, MessageSquareCode, PlusCircle, Settings, HeartPulse } from 'lucide-react';
export const NAV_ROUTES = [
    { path: '/', label: 'Overview', icon: LayoutDashboard, shortDescription: 'Evidence-led application testing' },
    { path: '/applications', label: 'Applications', icon: AppWindow, shortDescription: 'Authorised testing targets' },
    { path: '/tests/new', label: 'New Test', icon: PlusCircle, shortDescription: 'Discover, plan, review and execute' },
    { path: '/test-plans', label: 'Test Plans', icon: ClipboardList, shortDescription: 'Review immutable approved scope' },
    { path: '/executions/live', label: 'Live Execution', icon: Activity, shortDescription: 'Browser actions and recorded progress' },
    { path: '/bugs', label: 'Bug Explorer', icon: Bug, shortDescription: 'Investigate observations and hypotheses' },
    { path: '/insights', label: 'Health & Insights', icon: HeartPulse, shortDescription: 'Observed functional health' },
    { path: '/ask', label: 'Ask Z-Test', icon: MessageSquareCode, shortDescription: 'Questions grounded in your execution' },
    { path: '/history', label: 'Test History', icon: GitCompareArrows, shortDescription: 'Preserved results and approved retests' },
    { path: '/reports', label: 'Reports', icon: FileBarChart2, shortDescription: 'Professional PDF and JSON exports' },
    { path: '/settings', label: 'Settings', icon: Settings, shortDescription: 'Local runtime and guardrails' },
];
