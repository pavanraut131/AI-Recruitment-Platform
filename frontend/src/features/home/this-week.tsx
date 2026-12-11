import type { Schema } from "@/lib/api/client"
import { cn } from "@/lib/utils"

import { SectionHeading } from "./parts"
import { sparkPoints, weekDelta, weekRange, weekdayShort } from "./summary"

type Week = Schema<"Week">

const WIDTH = 92
const HEIGHT = 28
const PAD = 3

/**
 * A 7-day sparkline (inline SVG): the days left to right, today last, a dot on
 * today. Its text alternative lists the days; the number beside it carries
 * the total.
 */
function Sparkline({ values, days, label, strong }: { values: number[]; days: string[]; label: string; strong: boolean }) {
  const points = sparkPoints(values, WIDTH, HEIGHT, PAD)
  const [lastX, lastY] = points[points.length - 1] ?? [PAD, HEIGHT - PAD]
  const described = `${label} per day: ${values.map((value, index) => `${days[index]} ${value}`).join(", ")}`
  return (
    <svg
      width={WIDTH}
      height={HEIGHT}
      viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
      role="img"
      aria-label={described}
      className={cn("shrink-0", strong ? "text-category-strong" : "text-chart-4")}
    >
      <line x1={PAD} x2={WIDTH - PAD} y1={HEIGHT - PAD} y2={HEIGHT - PAD} className="stroke-border" strokeWidth={1} />
      <polyline
        points={points.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ")}
        fill="none"
        stroke="currentColor"
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      <circle cx={lastX.toFixed(1)} cy={lastY.toFixed(1)} r={2.5} fill="currentColor" />
    </svg>
  )
}

/**
 * This week (side): resumes received and strong matches over the last 7 days
 * (UTC days, today last), each a number, a sparkline and the change on the
 * week before. Two numbers, not a KPI grid.
 */
export function ThisWeek({ week }: { week: Week }) {
  const days = week.days.map((day) => weekdayShort(day.date))
  const rows = [
    {
      key: "resumes",
      label: "Resumes received",
      values: week.days.map((day) => day.resumes),
      previous: week.previous.resumes,
      strong: false,
    },
    {
      key: "strong",
      label: "Strong matches",
      values: week.days.map((day) => day.strong_matches),
      previous: week.previous.strong_matches,
      strong: true,
    },
  ]
  return (
    <section aria-labelledby="home-week" className="flex min-w-0 flex-col">
      <SectionHeading id="home-week" title="This week" hint={weekRange(week.days)} />
      <dl className="border-t">
        {rows.map(({ key, label, values, previous, strong }) => {
          const total = values.reduce((sum, value) => sum + value, 0)
          return (
            <div
              key={key}
              className="grid grid-cols-[minmax(0,1fr)_auto_92px] items-center gap-x-3.5 border-b py-2.5 [grid-template-areas:'label_number_spark''delta_delta_spark']"
            >
              <dt className="text-ink-2 [grid-area:label]">{label}</dt>
              <dd className="text-right text-[17px] font-semibold [grid-area:number]">{total.toLocaleString("en-GB")}</dd>
              <dd className="[grid-area:spark]">
                <Sparkline values={values} days={days} label={label} strong={strong} />
              </dd>
              <dd className="text-xs text-muted-foreground [grid-area:delta]">{weekDelta(total, previous)}</dd>
            </div>
          )
        })}
      </dl>
    </section>
  )
}
