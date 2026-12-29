import { protectedLabel, seniorityLabel, type Brief, type Requirement } from "./model"

/**
 * The brief as the agent understood it (EPIC-06-08 §4.2 step 2): the role,
 * seniority, must-haves and nice-to-haves, what it can't check from a resume
 * (work authorisation: ask the person), and what it ignored because it is
 * about a protected attribute. A recruiter can see at once whether the search
 * looks for the right things.
 */
export function BriefSummary({ brief }: { brief: Brief }) {
  const checked = (requirements: Requirement[]) => requirements.filter((requirement) => requirement.searchable)
  const notChecked = [...brief.mustHaves, ...brief.niceToHaves].filter((requirement) => !requirement.searchable)
  const level = [
    brief.seniority ? seniorityLabel(brief.seniority) : null,
    brief.minYears ? `${brief.minYears}+ years` : null,
  ].filter(Boolean)

  return (
    <section aria-labelledby="talent-brief" className="flex flex-col gap-3 border-t pt-4">
      <h3 id="talent-brief" className="text-section font-semibold">
        What it looks for
      </h3>
      <p className="text-ink-2">
        <span className="font-medium text-foreground">{brief.role}</span>
        {level.length > 0 && <span> · {level.join(", ")}</span>}
      </p>
      <dl className="grid gap-x-6 gap-y-3 text-dense sm:grid-cols-[10rem_1fr]">
        <RequirementRow term="Must-haves" requirements={checked(brief.mustHaves)} empty="None in the brief" />
        <RequirementRow term="Nice to have" requirements={checked(brief.niceToHaves)} empty="None" />
        {notChecked.length > 0 && (
          <RequirementRow
            term="Not checked"
            requirements={notChecked}
            note="Resumes rarely say this: ask the people you contact."
          />
        )}
        {brief.ignored.length > 0 && (
          <>
            <dt className="font-medium text-foreground">Ignored</dt>
            <dd className="flex flex-col gap-1 text-ink-2">
              <ul className="flex flex-col gap-0.5">
                {brief.ignored.map((item, index) => (
                  <li key={`${index}-${item.text}`}>
                    <q>{item.text}</q> <span className="text-muted-foreground">({protectedLabel(item.attribute)})</span>
                  </li>
                ))}
              </ul>
              <span className="text-muted-foreground">
                The search never selects on age, sex, ethnicity, religion, disability, family, marital status, sexual
                orientation or nationality.
              </span>
            </dd>
          </>
        )}
      </dl>
    </section>
  )
}

function RequirementRow({
  term,
  requirements,
  empty,
  note,
}: {
  term: string
  requirements: Requirement[]
  empty?: string
  note?: string
}) {
  return (
    <>
      <dt className="font-medium text-foreground">{term}</dt>
      <dd className="flex flex-col gap-1">
        {requirements.length === 0 ? (
          <span className="text-muted-foreground">{empty}</span>
        ) : (
          <ul className="flex flex-wrap gap-1.5">
            {requirements.map((requirement) => (
              <li key={requirement.id} className="rounded-full bg-secondary px-2.5 py-0.5 text-foreground">
                {requirement.text}
              </li>
            ))}
          </ul>
        )}
        {note && <span className="text-muted-foreground">{note}</span>}
      </dd>
    </>
  )
}
