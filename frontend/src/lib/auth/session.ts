"use client"

import { queryOptions, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query"
import { toast } from "sonner"

import { api, isApiProblem, unwrap, type Schema } from "@/lib/api/client"
import { forgetCsrfToken, rememberCsrfToken } from "@/lib/api/csrf"
import { queryKeys } from "@/lib/api/query-keys"

import { navigateTo } from "./navigate"
import { LOGIN_PATH } from "./paths"

/*
 * The signed-in user on the client (EPIC-02 §9.4). `GET /me` is the only
 * source of truth: a session cookie is HttpOnly and proves nothing to the
 * page. The auth gate loads it before the app shell renders; screens inside
 * the shell read it with `useSignedInUser`.
 */

export type Me = Schema<"Me">

/** Whether an error is the API saying there is no valid session. */
export function isUnauthorized(error: unknown): boolean {
  return isApiProblem(error) && error.status === 401
}

export function meQueryOptions() {
  return queryOptions({
    queryKey: queryKeys.me.all,
    queryFn: async ({ signal }) => {
      const me = await api.GET("/me", { signal }).then(unwrap)
      rememberCsrfToken(me.csrf_token)
      return me
    },
    // A 401 is an answer (signed out), never retried (`shouldRetry`) or toasted.
    meta: { errorToast: false },
  })
}

/** `GET /me`: loads (and refreshes) the signed-in user. The auth gate and the sign-in pages use it. */
export function useMe() {
  return useQuery(meQueryOptions())
}

/**
 * The signed-in user the auth gate loaded, for screens inside the app shell
 * (the user menu, Home's greeting). It never requests `/me` itself.
 */
export function useSignedInUser(): Me | undefined {
  return useQuery({ ...meQueryOptions(), enabled: false }).data
}

/**
 * A new session started (sign-in, an accepted invitation, another agency):
 * nothing cached for the previous one survives (spec §9.4, cache hygiene),
 * and the new user is cached for the gate.
 */
export function startSession(queryClient: QueryClient, me: Me): void {
  queryClient.clear()
  rememberCsrfToken(me.csrf_token)
  queryClient.setQueryData(queryKeys.me.all, me)
}

/**
 * Work in another of the user's agencies (the shell's agency switcher,
 * EPIC-02 §9.2): `PUT /me/active-agency`, then the Query cache is cleared and
 * Home loads as a new page, so nothing of the previous agency (cached data,
 * the open page's state, its event stream) is left on screen. Failures toast
 * the API's message (a 404: no longer a member there).
 */
export function useSwitchAgency() {
  const queryClient = useQueryClient()
  return useMutation<Me, Error, string>({
    mutationFn: (agencyId) => api.PUT("/me/active-agency", { body: { agency_id: agencyId } }).then(unwrap),
    onSuccess: (me) => {
      startSession(queryClient, me)
      navigateTo("/")
    },
  })
}

const ending = new WeakSet<QueryClient>()

/**
 * The session is over (sign-out, a 401): forget everything cached and load
 * `href` as a new page. Once per page: later calls (other requests failing
 * meanwhile) are ignored, so the first destination wins.
 */
export function endSession(queryClient: QueryClient, href: string): void {
  if (ending.has(queryClient)) return
  ending.add(queryClient)
  queryClient.clear()
  forgetCsrfToken()
  navigateTo(href)
}

/**
 * Sign out: `POST /auth/logout`, then {@link endSession} to the login page. A
 * 401 means the session had already ended, which is just as good. Any other
 * failure (the request timed out, the server failed) says so in a toast: the
 * menu has closed, and the person must know they are still signed in.
 */
export function useSignOut() {
  const queryClient = useQueryClient()
  return useMutation<void, Error, void>({
    mutationFn: async () => {
      try {
        await api.POST("/auth/logout")
      } catch (error) {
        if (!isUnauthorized(error)) throw error
      }
    },
    onSuccess: () => endSession(queryClient, LOGIN_PATH),
    onError: () => {
      toast.error("Could not sign out", {
        description: "You are still signed in. Check your connection and try again.",
        id: "sign-out-failed",
      })
    },
    meta: { errorToast: false },
  })
}
