import type { Metadata } from "next"

import { DecisionLogSettings } from "@/features/settings"

export const metadata: Metadata = { title: "Decision log" }

export default function DecisionLogPage() {
  return <DecisionLogSettings />
}
