import type { JSX } from 'react';
import { Navigate, Route, Routes, useLocation } from 'react-router-dom';
import WorkspaceErrorBoundary from './components/workspace/WorkspaceErrorBoundary';
import { MotionPreferenceProvider } from './hooks/useMotionPreference';
import LandingPage from './pages/LandingPage';
import StudioPage from './pages/StudioPage';
import StudioWorkspacePage from './pages/StudioWorkspacePage';
import PlanWorkspacePage from './pages/workspace/PlanWorkspacePage';
import ReviewWorkspacePage from './pages/workspace/ReviewWorkspacePage';
import SettingsWorkspacePage from './pages/workspace/SettingsWorkspacePage';
import WorldWorkspacePage from './pages/workspace/WorldWorkspacePage';
import WritingWorkspacePage from './pages/workspace/WritingWorkspacePage';

export default function App(): JSX.Element {
  const location = useLocation();

  return (
    <MotionPreferenceProvider>
      <WorkspaceErrorBoundary
        resetKey={location.pathname}
        badge="页面异常"
        title="页面暂时无法显示"
        description="当前页面渲染时发生意外中断。你可以重试当前页面，或返回项目书架继续创作。"
        retryLabel="重试当前页面"
        showStudioLink
      >
        <Routes>
          <Route path="/" element={<LandingPage />} />
          <Route path="/studio" element={<StudioPage />} />
          <Route path="/studio/:projectId" element={<StudioWorkspacePage />}>
            <Route index element={<Navigate to="plan" replace />} />
            <Route path="write/:chapter" element={<WritingWorkspacePage />} />
            <Route path="plan" element={<PlanWorkspacePage />} />
            <Route path="world" element={<WorldWorkspacePage />} />
            <Route path="review" element={<ReviewWorkspacePage />} />
            <Route path="settings" element={<SettingsWorkspacePage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </WorkspaceErrorBoundary>
    </MotionPreferenceProvider>
  );
}
