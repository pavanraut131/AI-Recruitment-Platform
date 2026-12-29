import { ChevronDownIcon } from "lucide-react"

import { cn } from "@/lib/utils"

/*
 * What the talent pool search is, what it sends to the AI provider, and that
 * a person decides (EPIC-06-08 §4.2 step 1, §10.3: the UI states what the
 * system is and its limits, EU AI Act Art. 14(4)(a)–(b)). The owner reviews
 * this text (E8-06).
 */

/** The three facts, as a list: what it does, what leaves the agency, who decides. */
function Facts() {
  return (
    <ul className="flex flex-col gap-3 text-ink-2">
      <li>
        <strong className="font-semibold text-foreground">What it does.</strong> It reads this campaign&apos;s brief,
        searches everyone in your agency&apos;s talent pool, and checks the most likely people against each must-have.
        It suggests up to 10, best first, with the lines from their profile behind every verdict, and drafts a first
        message.
      </li>
      <li>
        <strong className="font-semibold text-foreground">What is sent to the AI provider.</strong> The brief, and the
        profile sections of the people it checks: their experience, projects, education and skills. Never their name,
        email address, phone number or links.
      </li>
      <li>
        <strong className="font-semibold text-foreground">You decide.</strong> Nothing happens until you approve or skip
        each person. Approving adds them to this campaign&apos;s Sourced stage, scored like an upload. No one is
        contacted or turned down for you. A suggestion can be wrong: check the evidence before you approve.
      </li>
    </ul>
  )
}

/** The never-run state's explanation, in full. */
export function Explainer({ className }: { className?: string }) {
  return (
    <div className={cn("rounded-xl bg-canvas p-5 sm:p-6", className)}>
      <Facts />
    </div>
  )
}

/** The same explanation, folded away, for the states after the first search. */
export function ExplainerDisclosure() {
  return (
    <details className="group text-dense">
      <summary className="inline-flex cursor-pointer list-none items-center gap-1 rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
        How the talent pool search works
        <ChevronDownIcon aria-hidden="true" className="size-3.5 group-open:rotate-180" />
      </summary>
      <div className="mt-3 max-w-2xl text-sm">
        <Facts />
      </div>
    </details>
  )
}
