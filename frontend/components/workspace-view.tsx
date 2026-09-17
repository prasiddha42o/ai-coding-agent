"use client";

import { useState } from "react";
import { AgentPanel } from "@/components/agent-panel";
import { CodeEditor } from "@/components/code-editor";
import { FileTree } from "@/components/file-tree";
import { ScrollArea } from "@/components/ui/scroll-area";
import { useFileContent, useFileTree } from "@/hooks/use-files";
import { useRepository } from "@/hooks/use-repositories";
import { ApiError } from "@/services/api-client";

export function WorkspaceView({ repositoryId }: { repositoryId: string }) {
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const { data: repository } = useRepository(repositoryId);
  // The workspace only exists once cloning/extraction has finished; fetching
  // earlier just errors. The tree loads by itself when the status flips.
  const isReady = repository?.status === "ready";
  const {
    data: tree,
    isLoading: isTreeLoading,
    isError: isTreeError,
  } = useFileTree(repositoryId, isReady);
  const {
    data: fileContent,
    isLoading: isContentLoading,
    error: contentError,
  } = useFileContent(repositoryId, selectedPath);
  const contentErrorMessage = contentError
    ? contentError instanceof ApiError
      ? contentError.detail
      : "Couldn't load this file."
    : null;

  return (
    <>
      <aside className="border-border/60 w-64 shrink-0 border-r">
        <ScrollArea className="h-full">
          <div className="p-2">
            {repository && !isReady && (
              <p className="text-muted-foreground px-2 py-1 text-xs">
                {repository.status === "error"
                  ? (repository.error_message ?? "This repository failed to import.")
                  : `Repository is ${repository.status}…`}
              </p>
            )}
            {isReady && isTreeLoading && (
              <p className="text-muted-foreground px-2 py-1 text-xs">Loading files…</p>
            )}
            {isTreeError && (
              <p className="text-destructive px-2 py-1 text-xs">Couldn&apos;t load the file tree.</p>
            )}
            {tree && <FileTree root={tree} selectedPath={selectedPath} onSelect={setSelectedPath} />}
          </div>
        </ScrollArea>
      </aside>
      <div className="flex flex-1 flex-col overflow-hidden">
        <CodeEditor
          path={selectedPath}
          content={fileContent?.content ?? null}
          language={fileContent?.language ?? null}
          isLoading={isContentLoading}
          error={contentErrorMessage}
        />
      </div>
      <AgentPanel repositoryId={repositoryId} />
    </>
  );
}
