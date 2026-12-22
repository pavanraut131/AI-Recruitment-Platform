"use client"

import { useMemo } from "react"

import type { Schema } from "@/lib/api/client"

import { useSignedInUser, type Me } from "./session"

/*
 * The active agency's feature flags (EPIC-06-08 §13, E6-07): `Me.features`,
 * the flags an operator has turned on for the agency (talent search, the
 * rediscovery agent). The UI hides what is off; the API checks the flag on
 * every request that needs one, so nothing here is a security boundary.
 * The sibling of `usePermissions()`: a flag says whether the agency has a
 * feature, a permission whether the user's role may use it.
 */

export type Feature = Schema<"Feature">

const NONE: readonly Feature[] = []

/** Whether `feature` is on in the active agency of `me` (off before `/me` has loaded). */
export function hasFeature(me: Me | undefined, feature: Feature): boolean {
  return (me?.features ?? NONE).includes(feature)
}

/** Whether `feature` is on in the signed-in user's active agency, from the `Me` the auth gate loaded. */
export function useFeature(feature: Feature): boolean {
  const me = useSignedInUser()
  return useMemo(() => hasFeature(me, feature), [me, feature])
}
