import { CheckIcon } from "lucide-react"

import { cn } from "@/lib/utils"

import type { ProgressStep, SearchRound } from "./model"

/**
 * A running search's four steps (EPIC-06-08 §4.2 step 2): done, the one in
 * hand (`aria-current="step"`), and those to come. Under "Searching the pool",
 * the queries the agent ran. No spinner: motion is colour and opacity only
 * (design guide), and the live region above says what changed.
 */
export function RunProgress({ steps, rounds }: { steps: ProgressStep[]; rounds: SearchRound[] }) {
  const queries = rounds.flatMap((round) => round.queries)
  return (
    <ol aria-label="Progress" className="flex flex-col gap-4">
      {steps.map((step) => (
        <li
          key={step.key}
          aria-current={step.state === "active" ? "step" : undefined}
          className="flex items-start gap-3"
        >
          <StepMarker state={step.state} />
          <div className="flex min-w-0 flex-col gap-0.5">
            <span
              className={cn(
                "font-medium",
                step.state === "upcoming" ? "text-muted-foreground" : "text-foreground",
                step.state === "active" && "font-semibold",
              )}
            >
              {step.label}
              <span className="sr-only">
                {step.state === "done" ? " (done)" : step.state === "active" ? " (in progress)" : " (to come)"}
              </span>
            </span>
            {step.detail && <span className="text-dense text-muted-foreground">{step.detail}</span>}
            {step.key === "search" && step.state !== "upcoming" && queries.length > 0 && (
              <p className="text-dense text-ink-2">
                Searched for{" "}
                {queries.map((query, index) => (
                  <span key={`${index}-${query}`}>
                    {index > 0 && ", "}
                    <q className="break-words">{query}</q>
                  </span>
                ))}
              </p>
            )}
          </div>
        </li>
      ))}
    </ol>
  )
}

function StepMarker({ state }: { state: ProgressStep["state"] }) {
  if (state === "done") {
    return (
      <span
        aria-hidden="true"
        className="mt-0.5 flex size-5 flex-none items-center justify-center rounded-full bg-primary text-primary-foreground"
      >
        <CheckIcon className="size-3" />
      </span>
    )
  }
  return (
    <span
      aria-hidden="true"
      className={cn(
        "mt-0.5 flex size-5 flex-none items-center justify-center rounded-full border-2",
        state === "active" ? "border-primary" : "border-input",
      )}
    >
      {state === "active" && <span className="size-2 rounded-full bg-primary" />}
    </span>
  )
}
