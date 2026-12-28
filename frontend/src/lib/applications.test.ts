import { describe, expect, it } from "vitest"

import { nextStep, STAGE_LABELS, STAGES, stageLabel } from "./applications"

describe("pipeline stages", () => {
  it("starts with Sourced, for people added from the talent pool", () => {
    expect(STAGES).toEqual(["sourced", "screened", "phone_call", "technical", "offer", "hired", "rejected_manual"])
    expect(STAGE_LABELS.sourced).toBe("Sourced")
    expect(stageLabel("sourced")).toBe("Sourced")
    expect(stageLabel(null)).toBe("New")
  })

  it("moves a sourced person on to screened, like a new application", () => {
    expect(nextStep("sourced")).toEqual({ stage: "screened", label: "Mark as screened" })
    expect(nextStep(null)).toEqual(nextStep("sourced"))
    expect(nextStep("hired")).toBeNull()
  })
})
