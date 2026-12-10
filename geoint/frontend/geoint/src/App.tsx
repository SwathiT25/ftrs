import { DirectionProvider } from "@geoint/ui";
import { lazy, Suspense } from "react";
import { useTranslation } from "react-i18next";
import { languageDirection } from "./i18n/languages";
import { LoadingScreen } from "./components/LoadingScreen";

const WorkspaceRuntime = lazy(() => import("./WorkspaceRuntime"));

/** Lightweight post-login boundary; the map/toolchain is loaded inside WorkspaceRuntime. */
export default function App() {
  const { i18n } = useTranslation();
  return (
    <DirectionProvider dir={languageDirection(i18n.language)}>
      <Suspense fallback={<LoadingScreen label="Preparing workspace…" />}>
        <WorkspaceRuntime />
      </Suspense>
    </DirectionProvider>
  );
}
