"use client";

import { useCallback, useRef, useState } from "react";
import { apiStream, ApiError } from "@/services/api-client";
import type { PipelineEvent } from "@/types/api";

/**
 * Streams the two pipeline phases into one event timeline: `generate`
 * (code generation + review, ending in `awaiting_review`) starts a fresh
 * timeline; `execute` (apply + test + commit) continues it.
 */
export function usePipelineRun() {
  const [events, setEvents] = useState<PipelineEvent[]>([]);
  const [isRunning, setIsRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Guards against a stale run's late-arriving events landing after reset()
  // or a fresh run has started (fetch has no cancel-and-forget primitive
  // we're using here, so we filter by run identity instead).
  const runIdRef = useRef(0);

  const stream = useCallback(async (path: string, freshTimeline: boolean) => {
    const runId = ++runIdRef.current;
    if (freshTimeline) setEvents([]);
    setError(null);
    setIsRunning(true);

    try {
      await apiStream(path, (raw) => {
        if (runIdRef.current !== runId) return;
        setEvents((previous) => [...previous, raw as unknown as PipelineEvent]);
      });
    } catch (err) {
      if (runIdRef.current === runId) {
        setError(err instanceof ApiError ? err.detail : "The pipeline run failed unexpectedly.");
      }
    } finally {
      if (runIdRef.current === runId) {
        setIsRunning(false);
      }
    }
  }, []);

  const generate = useCallback((planId: string) => stream(`/plans/${planId}/run`, true), [stream]);
  const execute = useCallback((planId: string) => stream(`/plans/${planId}/execute`, false), [stream]);

  /** Adds an event for an action taken outside the stream (commit anyway, discard). */
  const pushEvent = useCallback((event: PipelineEvent) => {
    setEvents((previous) => [...previous, event]);
  }, []);

  const reset = useCallback(() => {
    runIdRef.current += 1;
    setEvents([]);
    setError(null);
    setIsRunning(false);
  }, []);

  return { events, isRunning, error, generate, execute, pushEvent, reset };
}
