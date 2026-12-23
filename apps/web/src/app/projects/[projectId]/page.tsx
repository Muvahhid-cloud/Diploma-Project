"use client";

import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback } from "react";

import { PageLoading } from "@/components/PageLoading";
import { RequireAuth } from "@/features/auth/components/RequireAuth";
import { ProjectEditor } from "@/features/editor/components/ProjectEditor";

function Editor() {
  const { projectId } = useParams<{ projectId: string }>();
  const router = useRouter();
  const pathname = usePathname();
  // ?generation=<id>: follow an AI generation started from the projects dashboard.
  const params = useSearchParams();
  const generationId = params.get("generation");
  // ?start=drawing: a floor-plan import started from the projects dashboard.
  const startWithDrawing = params.get("start") === "drawing";
  // Once another version is open, the link must not reopen the generation's (older) version.
  const releaseGeneration = useCallback(
    () => router.replace(pathname, { scroll: false }),
    [router, pathname],
  );
  return (
    <ProjectEditor
      key={projectId}
      projectId={projectId}
      generationId={generationId}
      startWithDrawing={startWithDrawing}
      onGenerationReleased={generationId ? releaseGeneration : undefined}
    />
  );
}

export default function ProjectEditorPage() {
  return (
    <RequireAuth>
      <Suspense fallback={<PageLoading />}>
        <Editor />
      </Suspense>
    </RequireAuth>
  );
}
