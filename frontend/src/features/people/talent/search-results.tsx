"use client"

import { SearchXIcon } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import * as React from "react"

import { EmptyState, ErrorState } from "@/components/data-states"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { displayName, formatYears } from "@/lib/applications"
import { personHref } from "@/lib/routes"
import { cn } from "@/lib/utils"

import type { SnippetPart, TalentSearchHit, useTalentSearch } from "./queries"
import { TALENT_SEARCH_LIMIT } from "./use-talent-params"

/** Matched sections shown per person (the API sends up to three; spec §4.1 shows "one or two"). */
const MATCHES_SHOWN = 2

type SearchQuery = ReturnType<typeof useTalentSearch>

/**
 * The search by meaning's results (E6-06, spec EPIC-06-08 §4.1): people best
 * first, each with the profile sections that matched and the words of the query
 * highlighted. One page: the API answers with the best matches only.
 */
export function SearchResults({
  query,
  onClearSearch,
  onSearchNames,
}: {
  query: SearchQuery
  onClearSearch: () => void
  onSearchNames: () => void
}) {
  if (query.isPending) return <SearchResultsSkeleton />

  if (query.isError) {
    return <ErrorState error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} />
  }

  const { items } = query.data
  if (items.length === 0) {
    return (
      <EmptyState
        icon={SearchXIcon}
        title="No one matches"
        description="Try fewer words: a skill, a role or a domain on its own. Looking for someone by name? Search names and emails instead."
        action={
          <div className="flex flex-wrap justify-center gap-2">
            <Button variant="outline" onClick={onClearSearch}>
              Clear search
            </Button>
            <Button variant="outline" onClick={onSearchNames}>
              Search names and emails
            </Button>
          </div>
        }
      />
    )
  }

  const updating = query.isPlaceholderData
  return (
    <div className="flex flex-col gap-3">
      <div aria-busy={updating} className={cn("border-t transition-opacity motion-reduce:transition-none", updating && "opacity-60")}>
        <ol aria-label="Best matches, best first" className="divide-y">
          {items.map((hit) => (
            <SearchHitRow key={hit.person.id} hit={hit} />
          ))}
        </ol>
      </div>
      <p aria-live="polite" className="text-dense text-muted-foreground">
        {resultCount(items.length)}
      </p>
    </div>
  )
}

function resultCount(count: number): string {
  if (count === 1) return "1 person matches"
  if (count >= TALENT_SEARCH_LIMIT) return `The ${count} best matches. Add words to narrow the search.`
  return `${count} people, best match first`
}

function SearchHitRow({ hit }: { hit: TalentSearchHit }) {
  const router = useRouter()
  const { person, matches } = hit
  const href = personHref(person.id)
  const facts = [person.latest_role, person.years_of_experience === null ? null : formatYears(person.years_of_experience)]
    .filter(Boolean)
    .join(" · ")

  return (
    <li
      // The name link is the keyboard and screen-reader target; the whole row is
      // a larger click target for the mouse (as the people table's rows).
      onClick={(event) => {
        if ((event.target as HTMLElement).closest("a, button")) return
        router.push(href)
      }}
      className="flex cursor-pointer flex-col gap-2 px-1 py-3 hover:bg-muted/50"
    >
      <div className="flex min-w-0 flex-col gap-0.5 sm:flex-row sm:items-baseline sm:gap-3">
        <Link
          href={href}
          className="truncate rounded-sm text-sm font-semibold outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          {displayName(person.name)}
        </Link>
        {facts && <span className="truncate text-dense text-ink-2">{facts}</span>}
        {person.email && <span className="truncate text-xs text-muted-foreground sm:ml-auto">{person.email}</span>}
      </div>
      {matches.length > 0 && (
        <ul aria-label="Why they match" className="flex flex-col gap-2">
          {matches.slice(0, MATCHES_SHOWN).map((match, index) => (
            <li key={index} className="flex flex-col gap-0.5 text-dense">
              <span className="text-xs text-muted-foreground">{match.label}</span>
              <Snippet parts={match.snippet} />
            </li>
          ))}
        </ul>
      )}
    </li>
  )
}

/**
 * A matched section's text with the query's words in `<mark>`. The API sends
 * the snippet as parts (`ts_headline`'s markers already split out, never HTML),
 * and each part is rendered as text, so nothing in a resume can become markup.
 */
export function Snippet({ parts }: { parts: SnippetPart[] }) {
  return (
    <p className="line-clamp-2 text-ink-2 [overflow-wrap:anywhere]">
      {parts.map((part, index) =>
        part.matched ? (
          <mark key={index} className="rounded-sm bg-primary-soft px-0.5 font-medium text-foreground">
            {part.text}
          </mark>
        ) : (
          <React.Fragment key={index}>{part.text}</React.Fragment>
        ),
      )}
    </p>
  )
}

function SearchResultsSkeleton() {
  return (
    <div className="divide-y border-t" aria-busy="true" aria-label="Searching people">
      {Array.from({ length: 6 }, (_, index) => (
        <div key={index} className="flex flex-col gap-2 px-1 py-3">
          <div className="flex items-center gap-3">
            <Skeleton className="h-3.5 w-40" />
            <Skeleton className="h-3.5 w-32" />
          </div>
          <Skeleton className="h-3 w-48" />
          <Skeleton className="h-3.5 w-full max-w-2xl" />
        </div>
      ))}
    </div>
  )
}
