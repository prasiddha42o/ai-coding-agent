"use client";

import Editor from "@monaco-editor/react";
import { Skeleton } from "@/components/ui/skeleton";

// Maps backend/tools/constants.py's LANGUAGE_EXTENSIONS display names to
// Monaco's language ids.
const MONACO_LANGUAGE: Record<string, string> = {
  Python: "python",
  JavaScript: "javascript",
  TypeScript: "typescript",
  Go: "go",
  Rust: "rust",
  Java: "java",
  Kotlin: "kotlin",
  Ruby: "ruby",
  PHP: "php",
  C: "c",
  "C++": "cpp",
  "C#": "csharp",
  Swift: "swift",
  Scala: "scala",
};

// The backend only labels source-code languages; config/markup files get
// their highlighting from the extension instead.
const MONACO_LANGUAGE_BY_EXTENSION: Record<string, string> = {
  json: "json",
  md: "markdown",
  mdx: "markdown",
  yml: "yaml",
  yaml: "yaml",
  css: "css",
  scss: "scss",
  html: "html",
  xml: "xml",
  svg: "xml",
  sh: "shell",
  bash: "shell",
  sql: "sql",
  toml: "ini",
  ini: "ini",
  cfg: "ini",
};

function monacoLanguage(path: string, language: string | null): string | undefined {
  if (language && MONACO_LANGUAGE[language]) return MONACO_LANGUAGE[language];
  const name = path.split("/").pop() ?? "";
  if (name === "Dockerfile") return "dockerfile";
  const extension = name.includes(".") ? name.split(".").pop()!.toLowerCase() : "";
  return MONACO_LANGUAGE_BY_EXTENSION[extension];
}

interface CodeEditorProps {
  path: string | null;
  content: string | null;
  language: string | null;
  isLoading: boolean;
  /** Why the file can't be shown (binary, too large, deleted, ...). */
  error: string | null;
}

export function CodeEditor({ path, content, language, isLoading, error }: CodeEditorProps) {
  if (!path) {
    return (
      <div className="text-muted-foreground flex flex-1 items-center justify-center text-sm">
        Select a file to preview it
      </div>
    );
  }

  if (error) {
    return (
      <div className="text-muted-foreground flex flex-1 flex-col items-center justify-center gap-1 p-6 text-center text-sm">
        <span className="text-foreground font-mono text-xs">{path}</span>
        <span>{error}</span>
      </div>
    );
  }

  if (isLoading || content === null) {
    return (
      <div className="flex flex-1 flex-col gap-2 p-4">
        <Skeleton className="h-4 w-2/3" />
        <Skeleton className="h-4 w-1/2" />
        <Skeleton className="h-4 w-5/6" />
        <Skeleton className="h-4 w-1/3" />
      </div>
    );
  }

  return (
    <Editor
      key={path}
      height="100%"
      language={monacoLanguage(path, language)}
      value={content}
      theme="vs-dark"
      options={{
        readOnly: true,
        minimap: { enabled: false },
        fontSize: 13,
        scrollBeyondLastLine: false,
        automaticLayout: true,
      }}
    />
  );
}
