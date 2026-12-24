'use client'
import React, { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { CaretLeft, CaretRight } from '@phosphor-icons/react'
import { Button, Panel } from '@/design'
import { addDays, addMonths, dayMarks, formatDay, monthOf, monthWeeks, weekBands, weekdayOf } from '@/lib/imagepitStudy'
import type { StudyLog, StudyPlan } from '@services/imagepitStudy'

// Weekends without lessons leave their room to the working days.
const EVEN = 'repeat(7, minmax(0, 1fr))'
const NARROW_WEEKEND = 'repeat(5, minmax(0, 8fr)) repeat(2, minmax(0, 5fr))'
const weekendColor = (day: string) => [undefined, 'text-sky-700', 'text-rose-700'][Math.max(0, weekdayOf(day) - 4)]
const BAND_COLORS = ['bg-teal-700', 'bg-sky-700', 'bg-amber-700', 'bg-rose-700', 'bg-emerald-700', 'bg-neutral-600']

// Round and square, so that the marks differ without their color.
const MARKS = { studied: 'rounded-full bg-emerald-600', reflected: 'bg-amber-600' }
const MARK = 'block h-1.5 w-1.5'

/** A month of the plan. Courses are bars; each day shows its own theme below. */
export default function StudyCalendar({
  plan,
  log,
  month,
  selected,
  onSelect,
  onMonth,
}: {
  plan: StudyPlan
  log?: StudyLog
  month: string
  selected: string
  onSelect: (_day: string) => void
  onMonth: (_month: string) => void
}) {
  const { t, i18n } = useTranslation()
  const grid = useRef<HTMLDivElement>(null)
  const keyed = useRef(false)
  const weeks = monthWeeks(month)
  const days = new Map(plan.days.map((day) => [day.date, day]))
  const marks = new Map(log?.days.map((day) => [day.date, dayMarks(day)]))
  const holidays = new Map(plan.holidays.map((holiday) => [holiday.date, holiday.name || t('imagepit.study.dayOff')]))
  // One day of the grid is a tab stop; the arrow keys move from there.
  const shown = weeks.flat()
  const tabStop = shown.includes(selected) ? selected : `${month}-01`
  const gridTemplateColumns = plan.days.some((day) => weekdayOf(day.date) > 4) ? EVEN : NARROW_WEEKEND

  const label = (day: string) =>
    [
      formatDay(day, i18n.language, { dateStyle: 'full' }),
      day === plan.today && t('imagepit.study.today'),
      holidays.get(day),
      ...(days.get(day)?.entries.map((entry) => `${entry.course_name} ${entry.theme || entry.chapter_name}`) ?? []),
      marks.get(day)?.studied && t('imagepit.study.marks.studied'),
      marks.get(day)?.reflected && t('imagepit.study.marks.reflected'),
    ]
      .filter(Boolean)
      .join(', ')

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const rtl = getComputedStyle(event.currentTarget).direction === 'rtl'
    const step = { ArrowLeft: rtl ? 1 : -1, ArrowRight: rtl ? -1 : 1, ArrowUp: -7, ArrowDown: 7 }[event.key]
    const from = (event.target as HTMLElement).dataset.day
    if (!step || !from) return
    event.preventDefault()
    keyed.current = true
    onSelect(addDays(from, step))
  }
  // The day follows once it is chosen: notes may be saved first, or its month has yet to render.
  useEffect(() => {
    if (keyed.current) grid.current?.querySelector<HTMLElement>(`[data-day="${selected}"]`)?.focus()
    keyed.current = false
  }, [selected])

  return (
    <Panel as="section" className="min-w-0 p-3 sm:p-5 lg:order-last">
      <div className="mb-3 flex items-center justify-between gap-2 sm:mb-4">
        <h2 id="study-month" aria-live="polite" className="text-lg font-bold text-neutral-900 sm:text-xl">
          {formatDay(`${month}-01`, i18n.language, { year: 'numeric', month: 'long' })}
        </h2>
        <div className="flex items-center gap-1">
          <Button onClick={() => onSelect(plan.today)}>{t('imagepit.study.today')}</Button>
          <Button variant="ghost" size="icon" aria-label={t('imagepit.study.previousMonth')} onClick={() => onMonth(addMonths(month, -1))}>
            <CaretLeft size={16} className="rtl:rotate-180" />
          </Button>
          <Button variant="ghost" size="icon" aria-label={t('imagepit.study.nextMonth')} onClick={() => onMonth(addMonths(month, 1))}>
            <CaretRight size={16} className="rtl:rotate-180" />
          </Button>
        </div>
      </div>

      <div ref={grid} role="grid" aria-labelledby="study-month" onKeyDown={onKeyDown} className="overflow-hidden rounded-xl border border-neutral-200">
        <div role="row" style={{ gridTemplateColumns }} className="grid bg-neutral-50 text-center text-xs font-semibold">
          {weeks[0].map((day) => (
            <span key={day} role="columnheader" className={`py-2 ${weekendColor(day) ?? 'text-neutral-500'}`}>
              {formatDay(day, i18n.language, { weekday: 'short' })}
            </span>
          ))}
        </div>
        {weeks.map((week) => {
          const bands = weekBands(week, days)
          const lanes = Math.max(1, ...bands.map((band) => band.lane + 1))
          return (
            <div
              key={week[0]}
              role="row"
              className="grid min-h-20 border-t border-neutral-200 sm:min-h-28"
              style={{ gridTemplateColumns, gridTemplateRows: `2.25rem repeat(${lanes}, auto) 1fr` }}
            >
              {week.map((day, column) => {
                const today = day === plan.today
                const chosen = day === selected
                const quiet = monthOf(day) !== month
                const place = { gridColumn: column + 1 }
                return (
                  <React.Fragment key={day}>
                    <button
                      type="button"
                      role="gridcell"
                      data-day={day}
                      aria-label={label(day)}
                      aria-selected={chosen}
                      aria-current={today ? 'date' : undefined}
                      tabIndex={day === tabStop ? 0 : -1}
                      onClick={() => onSelect(day)}
                      style={{ ...place, gridRow: '1 / -1' }}
                      className={`relative flex items-start p-1.5 text-start text-xs font-semibold tabular-nums focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-neutral-900 sm:text-sm ${
                        column ? 'border-s border-neutral-200' : ''
                      } ${chosen ? 'bg-emerald-50' : quiet || weekdayOf(day) > 4 ? 'bg-neutral-50' : 'bg-white hover:bg-neutral-50'} ${
                        today ? 'ring-2 ring-inset ring-emerald-600' : ''
                      } ${holidays.has(day) ? 'text-rose-700' : weekendColor(day) ?? (quiet ? 'text-neutral-400' : 'text-neutral-800')}`}
                    >
                      <span
                        className={`flex h-6 min-w-6 items-center justify-center rounded-full px-1 ${
                          today ? 'bg-emerald-700 text-white' : ''
                        }`}
                      >
                        {Number(day.slice(8))}
                      </span>
                      {today && <span className="ms-1 hidden pt-1 text-xs text-emerald-800 sm:inline">{t('imagepit.study.today')}</span>}
                      <span className="absolute end-1 top-2 space-y-1 sm:end-2 sm:flex sm:gap-1 sm:space-y-0 sm:pt-1.5">
                        {(['studied', 'reflected'] as const).map((mark) => marks.get(day)?.[mark] && (
                          <span key={mark} data-mark={mark} className={`${MARK} ${MARKS[mark]}`} />
                        ))}
                      </span>
                    </button>
                    <span
                      aria-hidden
                      style={{ ...place, gridRow: -2 }}
                      className={`pointer-events-none z-[1] min-w-0 space-y-0.5 px-1 pb-1 text-[11px] leading-snug sm:px-2 sm:text-xs ${
                        quiet || days.get(day)?.state === 'done' ? 'text-neutral-500' : 'font-medium text-neutral-800'
                      }`}
                    >
                      {holidays.has(day) && <span className="line-clamp-2 break-words text-rose-700">{holidays.get(day)}</span>}
                      {days.get(day)?.entries.map((entry, index) => (
                        <span key={index} className="line-clamp-2 break-words" dir="auto">{entry.theme || entry.chapter_name}</span>
                      ))}
                    </span>
                  </React.Fragment>
                )
              })}
              {bands.map((band) => (
                <span
                  key={`${band.key}-${band.column}`}
                  aria-hidden
                  data-testid="study-band"
                  style={{ gridColumn: `${band.column + 1} / span ${band.days}`, gridRow: band.lane + 2 }}
                  className={`pointer-events-none z-[1] mx-0.5 mb-1 flex min-w-0 items-center justify-between gap-2 rounded-md px-1 py-1 text-[11px] font-semibold text-white sm:mx-1 sm:px-2 sm:text-xs ${
                    band.courseUuid ? BAND_COLORS[plan.course_uuids.indexOf(band.courseUuid) % BAND_COLORS.length] : 'bg-neutral-500'
                  }`}
                >
                  <span className="truncate" dir="auto">{band.name}</span>
                  {band.days > 2 && (
                    <span className="hidden shrink-0 tabular-nums sm:inline">
                      {[week[band.column], week[band.column + band.days - 1]]
                        .map((day) => formatDay(day, i18n.language, { month: 'numeric', day: 'numeric' }))
                        .join(' – ')}
                    </span>
                  )}
                </span>
              ))}
            </div>
          )
        })}
      </div>
      <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-neutral-500">
        {(['studied', 'reflected'] as const).map((mark) => (
          <li key={mark} className="flex items-center gap-1.5">
            <span className={`${MARK} ${MARKS[mark]}`} />
            {t(`imagepit.study.marks.${mark}`)}
          </li>
        ))}
      </ul>
    </Panel>
  )
}
