'use client'
import React, { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Panel, SegmentedControl } from '@/design'
import { formatDay, reportTrend, trendTicks, type ReportKind } from '@/lib/imagepitStudy'
import type { StudyTrendDay } from '@services/imagepitStudy'

const PERIODS = ['7', '28'] as const
type Period = (typeof PERIODS)[number]
type Point = ReturnType<typeof reportTrend>['points'][number]

/** How one of the counts grew over the last one or four weeks, as a line and as a table. */
export default function StudyTrend({ days, kind, color }: { days: StudyTrendDay[]; kind: ReportKind; color: string }) {
  const { t, i18n } = useTranslation()
  const [period, setPeriod] = useState<Period>('7')
  const { points, added } = reportTrend(days, kind, Number(period))
  const ticks = trendTicks(points.map((point) => point.total))
  const shortDay = (day: string) => formatDay(day, i18n.language, { month: 'numeric', day: 'numeric' })
  const total = (count: number) => t('imagepit.study.report.total', { count })
  const last = points.length - 1

  return (
    <Panel as="section" padded aria-labelledby="study-trend" className="flex min-w-0 flex-col">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 id="study-trend" className="text-sm font-semibold text-neutral-900">{t(`imagepit.study.report.kinds.${kind}`)}</h3>
          <p className="mt-0.5 text-sm text-neutral-500" aria-live="polite" data-testid="study-growth">
            {t(added ? 'imagepit.study.report.growth' : 'imagepit.study.report.noGrowth', { days: Number(period), count: added })}
          </p>
        </div>
        <SegmentedControl<Period>
          value={period}
          onChange={setPeriod}
          ariaLabel={t('imagepit.study.report.period')}
          options={PERIODS.map((key) => ({ key, label: t('imagepit.study.report.days', { count: Number(key) }) }))}
        />
      </div>

      {/* As tall as the panel beside it. Grid and axis colors come from the classes, so they follow the dark theme. */}
      <div className="relative mt-4 min-h-56 grow text-neutral-200 sm:min-h-64" dir="ltr">
        <ResponsiveContainer width="100%" height="100%" className="absolute inset-0">
          <LineChart data={points} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
            <CartesianGrid stroke="currentColor" vertical={false} />
            <XAxis
              dataKey="date" tickFormatter={shortDay} tick={{ fontSize: 11, fill: undefined, className: 'fill-neutral-500' }}
              axisLine={false} tickLine={false} interval="preserveStartEnd" minTickGap={24} padding={{ left: 12 }}
            />
            <YAxis
              domain={[ticks[0], ticks[ticks.length - 1]]} ticks={ticks} width={40}
              tick={{ fontSize: 11, fill: undefined, className: 'fill-neutral-500' }} axisLine={false} tickLine={false}
            />
            <Tooltip
              cursor={{ stroke: 'currentColor' }}
              content={({ active, payload }) => {
                const point = active && (payload?.[0]?.payload as Point | undefined)
                if (!point) return null
                return (
                  <div className="rounded-xl bg-white px-3 py-2 text-xs text-neutral-500 nice-shadow">
                    <p>{formatDay(point.date, i18n.language, { month: 'long', day: 'numeric', weekday: 'short' })}</p>
                    <p className="mt-0.5 text-sm font-semibold text-neutral-900">{total(point.total)}</p>
                    {point.added > 0 && <p>+{total(point.added)}</p>}
                  </div>
                )
              }}
            />
            <Line
              dataKey="total" stroke={color} strokeWidth={2} strokeLinecap="round" strokeLinejoin="round"
              isAnimationActive={false} activeDot={{ r: 5, strokeWidth: 2 }}
              // Only the last day is marked: it is the number shown next to the chart.
              dot={({ key, cx, cy, index }) =>
                index === last ? <circle key={key} cx={cx} cy={cy} r={4} fill={color} /> : <g key={key} />
              }
            />
          </LineChart>
        </ResponsiveContainer>
      </div>

      <details className="mt-3 text-sm">
        <summary className="w-fit cursor-pointer rounded text-xs font-semibold text-neutral-500 hover:text-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-neutral-900/30">
          {t('imagepit.study.report.table')}
        </summary>
        <div className="mt-2 max-h-72 overflow-y-auto">
          <table className="w-full text-xs tabular-nums text-neutral-700">
            <thead className="sticky top-0 bg-white text-neutral-500">
              <tr>
                <th scope="col" className="py-1.5 text-start font-semibold">{t('imagepit.study.report.date')}</th>
                <th scope="col" className="py-1.5 text-end font-semibold">{t('imagepit.study.report.added')}</th>
                <th scope="col" className="py-1.5 pe-1 text-end font-semibold">{t('imagepit.study.report.cumulative')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100">
              {points.map((point) => (
                <tr key={point.date}>
                  <th scope="row" className="py-1.5 text-start font-normal">
                    {formatDay(point.date, i18n.language, { month: 'long', day: 'numeric', weekday: 'short' })}
                  </th>
                  <td className="py-1.5 text-end">{point.added}</td>
                  <td className="py-1.5 pe-1 text-end font-semibold">{point.total}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </Panel>
  )
}
