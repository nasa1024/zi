import React from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, RouterProvider } from 'react-router-dom';
import './styles/global.css';
import App from './App';
import RootErrorFallback from './components/workspace/RootErrorFallback';

// A data router keeps the existing declarative route tree while enabling
// navigation blockers for unsaved manuscript edits.
const router = createBrowserRouter([
  { path: '*', element: <App />, errorElement: <RootErrorFallback /> },
]);

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <RouterProvider router={router} />
  </React.StrictMode>,
);
