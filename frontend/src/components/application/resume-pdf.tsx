"use client"

import { DownloadIcon, ExternalLinkIcon } from "lucide-react"
import { useSyncExternalStore } from "react"

import { Button } from "@/components/ui/button"
import { API_V2_BASE_URL } from "@/lib/api/base-url"

/**
 * A resume's original PDF, as uploaded (`GET /resumes/{id}/pdf`): the API
 * checks the session, the permission and the campaign's client on every fetch,
 * so the URL is used as it is (embedded, opened in a tab, downloaded), never
 * fetched into a blob. `download` asks for `Content-Disposition: attachment`,
 * which saves the file even where the `download` attribute is ignored (a
 * cross-origin API in development).
 */
export function resumePdfUrl(resumeId: string, { download = false }: { download?: boolean } = {}): string {
  const url = `${API_V2_BASE_URL}/resumes/${encodeURIComponent(resumeId)}/pdf`
  return download ? `${url}?download=true` : url
}

// Below Tailwind's `sm` the panel is the whole screen, and phone browsers show
// an embedded PDF badly or not at all (Android has no in-page viewer): a link
// that opens the browser's own viewer works better there.
const WIDE_ENOUGH = "(min-width: 640px)"

function subscribe(onChange: () => void) {
  const mql = window.matchMedia(WIDE_ENOUGH)
  mql.addEventListener("change", onChange)
  return () => mql.removeEventListener("change", onChange)
}

/** Whether to embed the PDF: wide enough, and a browser that shows PDFs in the page (`pdfViewerEnabled`; unknown counts as yes). */
function canEmbed(): boolean {
  return navigator.pdfViewerEnabled !== false && window.matchMedia(WIDE_ENOUGH).matches
}

export function useCanEmbedPdf(): boolean {
  return useSyncExternalStore(subscribe, canEmbed, () => false)
}

/**
 * The PDF with "Open in new tab" and "Download PDF", for the review panel's Resume
 * tab. Embedded in an `<object>` where the browser can show it, whose fallback
 * (no PDF viewer, or the file could not be loaded) points at the two links;
 * on a phone, the links only.
 */
export function ResumePdf({ resumeId, candidateName }: { resumeId: string; candidateName: string }) {
  const embed = useCanEmbedPdf()
  const url = resumePdfUrl(resumeId)
  const label = `Resume of ${candidateName} (PDF)`

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3" data-slot="resume-pdf">
      <div className="flex flex-wrap items-center gap-2">
        <Button asChild variant="outline" size="sm">
          <a href={url} target="_blank" rel="noopener">
            <ExternalLinkIcon aria-hidden="true" />
            Open in new tab
          </a>
        </Button>
        <Button asChild variant="ghost" size="sm">
          <a href={resumePdfUrl(resumeId, { download: true })} download>
            <DownloadIcon aria-hidden="true" />
            Download PDF
          </a>
        </Button>
      </div>
      {embed ? (
        // Keyed: a new resume (J/K) loads a new document rather than relying on a changed `data`.
        <object
          key={resumeId}
          data={`${url}#view=FitH`}
          type="application/pdf"
          aria-label={label}
          title={label}
          className="min-h-96 w-full flex-1 rounded-lg border bg-canvas"
        >
          <p className="p-4 text-dense text-ink-2">
            This browser can&apos;t show the PDF here. Open it in a new tab or download it.
          </p>
        </object>
      ) : (
        <p className="text-dense text-ink-2">Open the resume in a new tab to read it, or download it.</p>
      )}
    </div>
  )
}
