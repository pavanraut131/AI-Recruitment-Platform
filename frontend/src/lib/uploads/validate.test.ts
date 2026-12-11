import { describe, expect, it } from "vitest"

import { MAX_FILE_SIZE_BYTES, MAX_FILES_PER_BATCH, MAX_UPLOAD_REQUEST_BYTES, MAX_UPLOAD_REQUEST_MB } from "./limits"
import { checkFile, formatBytes, perFileProgress, requestBytes, toBatches } from "./validate"

describe("checkFile (the server's checks before it reads a file)", () => {
  it("accepts a PDF name in any case, up to the size limit inclusive", () => {
    expect(checkFile({ name: "ada.pdf", size: 1 })).toBeNull()
    expect(checkFile({ name: "ADA.PDF", size: MAX_FILE_SIZE_BYTES })).toBeNull()
  })

  it("rejects other extensions with the server's wording, before the size", () => {
    expect(checkFile({ name: "notes.docx", size: 1 })).toBe("Only PDF files are accepted")
    expect(checkFile({ name: "resume.pdf.exe", size: MAX_FILE_SIZE_BYTES + 1 })).toBe("Only PDF files are accepted")
    expect(checkFile({ name: "resume", size: 1 })).toBe("Only PDF files are accepted")
  })

  it("rejects a file over MAX_FILE_SIZE_MB with the server's wording", () => {
    expect(MAX_FILE_SIZE_BYTES).toBe(10 * 1024 * 1024)
    expect(checkFile({ name: "big.pdf", size: MAX_FILE_SIZE_BYTES + 1 })).toBe("File exceeds 10MB limit")
  })
})

describe("toBatches", () => {
  const file = (name: string, size = 1_000) => ({ name, size })
  const MB = 1000 * 1000

  it("splits into requests of at most MAX_FILES_PER_BATCH (50) files, in order", () => {
    const files = Array.from({ length: 120 }, (_, index) => file(`cv-${index}.pdf`))
    const batches = toBatches(files)
    expect(MAX_FILES_PER_BATCH).toBe(50)
    expect(batches.map((batch) => batch.length)).toEqual([50, 50, 20])
    expect(batches.flat()).toEqual(files)
  })

  it("gives no batch for no files and one for a small drop", () => {
    expect(toBatches([])).toEqual([])
    const small = [file("a.pdf"), file("b.pdf")]
    expect(toBatches(small)).toEqual([small])
  })

  it("keeps each request under MAX_UPLOAD_REQUEST_MB (25 MB), multipart overhead included", () => {
    expect(MAX_UPLOAD_REQUEST_MB).toBe(25)
    expect(MAX_UPLOAD_REQUEST_BYTES).toBe(25 * MB)
    // Five 10 MiB files (the largest accepted): two fit in 25 MB, a third would not.
    const files = Array.from({ length: 5 }, (_, index) => file(`cv-${index}.pdf`, MAX_FILE_SIZE_BYTES))
    const batches = toBatches(files)
    expect(batches.map((batch) => batch.length)).toEqual([2, 2, 1])
    expect(batches.flat()).toEqual(files)
    for (const batch of batches) {
      expect(batch.reduce((sum, entry) => sum + requestBytes(entry), 0)).toBeLessThanOrEqual(MAX_UPLOAD_REQUEST_BYTES)
    }
  })

  it("splits by whichever limit comes first, keeping the order", () => {
    // 40 files of 1 MB: the size closes the first batch at 24 files, before the count.
    const files = Array.from({ length: 40 }, (_, index) => file(`cv-${index}.pdf`, MB))
    expect(toBatches(files).map((batch) => batch.length)).toEqual([24, 16])
    expect(toBatches(files, { maxFiles: 10, maxBytes: 100 * MB }).map((batch) => batch.length)).toEqual([10, 10, 10, 10])
  })

  it("counts the file name in the overhead, so a batch exactly at the limit is not exceeded", () => {
    const name = "é".repeat(200) + ".pdf"
    expect(requestBytes(file(name, 100))).toBeGreaterThanOrEqual(100 + new TextEncoder().encode(name).length)
  })

  it("sends a file larger than a request on its own (the server answers for it)", () => {
    const files = [file("a.pdf"), file("huge.pdf", 30 * MB), file("b.pdf")]
    expect(toBatches(files).map((batch) => batch.map((entry) => entry.name))).toEqual([["a.pdf"], ["huge.pdf"], ["b.pdf"]])
  })
})

describe("perFileProgress", () => {
  it("fills the files in the order they are sent", () => {
    expect(perFileProgress([100, 300], 0)).toEqual([0, 0])
    expect(perFileProgress([100, 300], 0.125)).toEqual([0.5, 0])
    expect(perFileProgress([100, 300], 0.5)).toEqual([1, 1 / 3])
    expect(perFileProgress([100, 300], 1)).toEqual([1, 1])
  })

  it("clamps the fraction and copes with empty files", () => {
    expect(perFileProgress([100], 1.2)).toEqual([1])
    expect(perFileProgress([0, 0], 0.5)).toEqual([0.5, 0.5])
  })
})

describe("formatBytes", () => {
  it("uses B, KB and MB", () => {
    expect(formatBytes(840)).toBe("840 B")
    expect(formatBytes(312 * 1024)).toBe("312 KB")
    expect(formatBytes(2.4 * 1024 * 1024)).toBe("2.4 MB")
  })
})
