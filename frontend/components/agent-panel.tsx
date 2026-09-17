"use client";

import { useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ChangeCard } from "@/components/change-card";
import { PipelineTimeline } from "@/components/pipeline-timeline";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Textarea } from "@/components/ui/textarea";
import { usePipelineRun } from "@/hooks/use-pipeline-run";
import { useRepository } from "@/hooks/use-repositories";
import {
  useApprovePlan,
  useCommitPlan,
  useCreatePlan,
  useCreateSession,
  useDiscardPlan,
  useRejectPlan,
} from "@/hooks/use-sessions";
import { ApiError } from "@/services/api-client";
import { getPlan } from "@/services/sessions";
import type { Change, CodingSession, ComplexityLevel, PipelineEvent, Plan } from "@/types/api";

/** The most recent change list any pipeline event carried (review notes and
 * apply status are only on the later events). */
function latestChanges(events: PipelineEvent[]): Change[] | null {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const changes = events[index].changes;
    if (changes) return changes;
  }
  return null;
}

const COMPLEXITY_VARIANT: Record<ComplexityLevel, "default" | "secondary" | "destructive" | "outline"> = {
  trivial: "outline",
  moderate: "secondary",
  complex: "destructive",
};

export function AgentPanel({ repositoryId }: { repositoryId: string }) {
  const [session, setSession] = useState<CodingSession | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [prompt, setPrompt] = useState("");

  const createSession = useCreateSession();
  const createPlan = useCreatePlan();
  const approvePlan = useApprovePlan();
  const rejectPlan = useRejectPlan();
  const commitPlan = useCommitPlan();
  const discardPlan = useDiscardPlan();
  const pipeline = usePipelineRun();
  const queryClient = useQueryClient();
  const { data: repository } = useRepository(repositoryId);
  const isRepositoryReady = repository?.status === "ready";

  const changes = latestChanges(pipeline.events);
  const isSubmittingPrompt = createSession.isPending || createPlan.isPending;
  const isPlanPending = plan?.status === "pending_approval";
  const isDeciding = commitPlan.isPending || discardPlan.isPending;
  // The plan must be finished (committed, failed, rejected) before the next
  // prompt — otherwise its applied-but-uncommitted files would mix into the
  // next plan's diff.
  const isPlanOpen = plan?.status === "approved" || plan?.status === "executing";
  const inputDisabled =
    !isRepositoryReady || isSubmittingPrompt || isPlanPending || isPlanOpen || pipeline.isRunning;

  const isIdle = !pipeline.isRunning && !isDeciding;
  const canGenerate = plan?.status === "approved" && pipeline.events.length === 0 && isIdle;
  const awaitingReview =
    plan?.status === "executing" && isIdle && Boolean(changes?.some((c) => c.status === "proposed"));
  const awaitingDecision =
    plan?.status === "executing" && isIdle && Boolean(changes?.some((c) => c.status === "applied"));

  /** Re-read the plan and everything a pipeline step may have changed on
   * disk or in history, so the file tree, editor and session list are current. */
  async function syncAfterStep(planId: string) {
    try {
      setPlan(await getPlan(planId));
    } catch {
      // keep the last known plan; the queries below still refresh
    }
    queryClient.invalidateQueries({ queryKey: ["repositories", repositoryId, "files"] });
    queryClient.invalidateQueries({ queryKey: ["repositories", repositoryId, "sessions"] });
    queryClient.invalidateQueries({ queryKey: ["plans", planId] });
    if (session) queryClient.invalidateQueries({ queryKey: ["sessions", session.id] });
  }

  async function handleSubmitPrompt(event: FormEvent) {
    event.preventDefault();
    const trimmed = prompt.trim();
    if (!trimmed) return;

    try {
      let activeSession = session;
      if (!activeSession) {
        activeSession = await createSession.mutateAsync(repositoryId);
        setSession(activeSession);
      }
      const newPlan = await createPlan.mutateAsync({ sessionId: activeSession.id, prompt: trimmed });
      setPlan(newPlan);
      setPrompt("");
      pipeline.reset();
      queryClient.invalidateQueries({ queryKey: ["repositories", repositoryId, "sessions"] });
      queryClient.invalidateQueries({ queryKey: ["sessions", activeSession.id] });
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : "Couldn't create a plan for that request.");
    }
  }

  async function handleApprove() {
    if (!plan) return;
    try {
      setPlan(await approvePlan.mutateAsync(plan.id));
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : "Couldn't approve the plan.");
    }
  }

  async function handleReject() {
    if (!plan) return;
    try {
      setPlan(await rejectPlan.mutateAsync(plan.id));
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : "Couldn't reject the plan.");
    }
  }

  async function handleGenerate() {
    if (!plan) return;
    await pipeline.generate(plan.id);
    await syncAfterStep(plan.id);
  }

  async function handleApply() {
    if (!plan) return;
    await pipeline.execute(plan.id);
    await syncAfterStep(plan.id);
  }

  async function handleCommitAnyway() {
    if (!plan) return;
    try {
      const commit = await commitPlan.mutateAsync(plan.id);
      pipeline.pushEvent({ stage: "commit", status: "completed", commit });
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : "Couldn't commit the changes.");
    }
    await syncAfterStep(plan.id);
  }

  async function handleDiscard() {
    if (!plan) return;
    if (!window.confirm("Discard this plan? Any files it changed are restored.")) return;
    try {
      await discardPlan.mutateAsync(plan.id);
      pipeline.pushEvent({ stage: "pipeline", status: "completed", message: "Plan discarded — files restored." });
    } catch (error) {
      toast.error(error instanceof ApiError ? error.detail : "Couldn't discard the plan.");
    }
    await syncAfterStep(plan.id);
  }

  function handleStartOver() {
    setSession(null);
    setPlan(null);
    setPrompt("");
    pipeline.reset();
  }

  return (
    <aside className="border-border/60 flex w-96 shrink-0 flex-col border-l">
      <div className="border-border/60 flex items-center justify-between border-b px-4 py-2.5">
        <span className="text-sm font-medium">Agent</span>
        {(session || plan) && (
          <Button
            variant="ghost"
            size="sm"
            onClick={handleStartOver}
            disabled={plan?.status === "executing" || pipeline.isRunning}
            title={plan?.status === "executing" ? "Commit or discard the current plan first" : undefined}
          >
            New session
          </Button>
        )}
      </div>

      <ScrollArea className="flex-1">
        <div className="flex flex-col gap-4 p-4">
          {!plan && (
            <p className="text-muted-foreground text-sm">
              Describe a change below. The Planning Agent will read this repository&apos;s structure and
              propose concrete steps for you to review before anything happens.
            </p>
          )}

          {plan && (
            <div className="flex flex-col gap-3 rounded-lg border p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-muted-foreground text-xs font-medium tracking-wide uppercase">
                  Plan
                </span>
                <div className="flex items-center gap-1.5">
                  <Badge variant={COMPLEXITY_VARIANT[plan.complexity]}>{plan.complexity}</Badge>
                  <Badge variant="outline">{plan.status.replace(/_/g, " ")}</Badge>
                </div>
              </div>

              {plan.summary && <p className="text-sm">{plan.summary}</p>}

              <ol className="flex flex-col gap-2">
                {plan.steps.map((step, index) => (
                  <li key={index} className="bg-muted/50 rounded-md p-2 text-xs">
                    <p className="font-medium">
                      {index + 1}. {step.title}
                    </p>
                    <p className="text-muted-foreground mt-0.5">{step.description}</p>
                    {step.affected_files.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {step.affected_files.map((file) => (
                          <Badge key={file} variant="outline" className="font-mono text-[10px]">
                            {file}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </li>
                ))}
              </ol>

              {isPlanPending && (
                <div className="flex gap-2">
                  <Button size="sm" onClick={handleApprove} disabled={approvePlan.isPending}>
                    Approve
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={handleReject}
                    disabled={rejectPlan.isPending}
                  >
                    Reject
                  </Button>
                </div>
              )}

              {plan.status === "rejected" && (
                <p className="text-muted-foreground text-xs">
                  Plan rejected. Describe what you&apos;d like instead below.
                </p>
              )}

              {canGenerate && (
                <Button size="sm" onClick={handleGenerate}>
                  Generate changes
                </Button>
              )}

              {plan.status === "failed" && (
                <p className="text-muted-foreground text-xs">
                  This plan failed. Describe the change again below to try a new plan.
                </p>
              )}
            </div>
          )}

          {pipeline.events.length > 0 && <PipelineTimeline events={pipeline.events} />}

          {pipeline.error && <p className="text-destructive text-xs">{pipeline.error}</p>}

          {changes && changes.length > 0 && (
            <div className="flex flex-col gap-2">
              <span className="text-muted-foreground text-xs font-medium tracking-wide uppercase">
                Changes
              </span>
              {changes.map((change) => (
                <ChangeCard key={change.id} change={change} />
              ))}
            </div>
          )}

          {(awaitingReview || awaitingDecision) && (
            <div className="flex gap-2">
              {awaitingReview && (
                <Button size="sm" onClick={handleApply}>
                  Apply &amp; test
                </Button>
              )}
              {awaitingDecision && (
                <Button size="sm" onClick={handleCommitAnyway}>
                  Commit anyway
                </Button>
              )}
              <Button size="sm" variant="outline" onClick={handleDiscard}>
                Discard
              </Button>
            </div>
          )}
        </div>
      </ScrollArea>

      <form onSubmit={handleSubmitPrompt} className="border-border/60 flex flex-col gap-2 border-t p-3">
        <Textarea
          placeholder={
            !isRepositoryReady
              ? repository?.status === "error"
                ? "This repository failed to import — refresh or re-import it"
                : "Waiting for the repository to finish importing…"
              : isPlanPending
              ? "Approve or reject the plan above first"
              : isPlanOpen
                ? "Finish or discard the current plan first"
                : 'Describe a change, e.g. "add input validation to the login form"'
          }
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
          disabled={inputDisabled}
          rows={3}
        />
        <Button type="submit" size="sm" disabled={inputDisabled || !prompt.trim()}>
          {isSubmittingPrompt ? "Thinking…" : "Send"}
        </Button>
      </form>
    </aside>
  );
}
