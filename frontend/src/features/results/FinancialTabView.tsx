/**
 * 结果页「财务与现金流」Tab（一级可视化：核心口径 + 现金流/运营/付款/比较图表 + 二级钻取入口）。
 */

import { BarChart, CategoryLineChart, ComboChart } from '../../components/charts'
import { Button, Card } from '../../components/ui'
import { useI18n } from '../../i18n'
import type {
  Currency,
  FinancialAbsence,
  FinancialEvaluationBlock,
  MetricValue,
  TaskOutcome,
} from '../../types'
import {
  buildAnnualOperationChartData,
  buildCashflowChartData,
  buildComparisonChartData,
} from './chartMappers'
import type { ResultDetail } from './chartMappers'
import {
  FinancialAbsenceAlert,
  financialIrrLabel,
  formatSealedDecimal,
  irrStatusToKey,
  MetricGroup,
  MetricTable,
  pickMetrics,
  SealedFinancialCore,
} from './resultHelpers'

export interface FinancialTabViewProps {
  fin: FinancialEvaluationBlock | null
  finAbsence: FinancialAbsence
  outcome: TaskOutcome | null
  metrics: Record<string, MetricValue> | null
  currency: Currency
  onOpenDetail: (detail: ResultDetail) => void
}

export function FinancialTabView({
  fin,
  finAbsence,
  outcome,
  metrics,
  currency,
  onOpenDetail,
}: FinancialTabViewProps) {
  const { t } = useI18n()

  const finMetrics = pickMetrics(metrics, [
    /^fin\./,
    /irr/i,
    /cashflow/i,
    /investment/i,
    /revenue/i,
    /opex|o&m|running.?cost/i,
  ])
  const cashflowMetrics = pickMetrics(metrics, [/cashflow|cf_/i])
  const irrKey = fin?.evaluation?.irr_status ? irrStatusToKey(fin.evaluation.irr_status) : null

  const cfChart = fin ? buildCashflowChartData(fin) : null
  const cfLabelMap: Record<string, string> = {
    net: t('ies.result.cf_net'),
    discounted: t('ies.result.cf_discounted'),
    cumulative: t('ies.result.cf_cumulative'),
    cumulative_discounted: t('ies.result.cf_cumulative_discounted'),
  }

  const opChart = fin ? buildAnnualOperationChartData(fin) : null
  const opLabelMap: Record<string, string> = {
    energy_net: t('ies.result.op_energy_net'),
    variable_om: t('ies.result.op_variable_om'),
    fixed_om: t('ies.result.op_fixed_om'),
    maintenance: t('ies.result.op_maintenance'),
    demand_charge: t('ies.result.op_demand_charge'),
    net: t('ies.result.op_net'),
  }

  const cmpChart = fin ? buildComparisonChartData(fin) : null
  const cmpLabelMap: Record<string, string> = {
    candidate: t('ies.result.comparison_candidate'),
    baseline: t('ies.result.comparison_baseline'),
    difference: t('ies.result.comparison_diff'),
  }

  const paymentsApplied = fin?.payments_applied ?? []
  const salvageRecoveries = fin?.salvage_recoveries ?? []
  const netCashflows = fin?.net_cashflows ?? []
  const annualOperation = fin?.annual_operation ?? []
  const evalRows = fin?.evaluation?.rows ?? []

  const cfRowCount = fin
    ? Math.max(evalRows.length, Array.isArray(fin.annual_net_flows) ? fin.annual_net_flows.length : 0)
    : 0

  return (
    <>
      {fin ? (
        <>
          <Card title={t('ies.result.fin_sealed_title')} className="ies-section">
            <SealedFinancialCore fin={fin} />
          </Card>

          {cfChart && cfChart.categories.length > 0 ? (
            <Card
              title={
                evalRows.length > 0
                  ? t('ies.result.fin_cf_table')
                  : t('ies.result.fin_tax_flows')
              }
              actions={
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => onOpenDetail('cashflows')}
                >
                  {t('ies.result.view_detail_data', { count: cfRowCount })}
                </Button>
              }
              className="ies-section"
            >
              <ComboChart
                categories={cfChart.categories}
                bars={cfChart.bars.map((b) => ({ ...b, label: cfLabelMap[b.key] ?? b.label }))}
                lines={cfChart.lines.map((l) => ({ ...l, label: cfLabelMap[l.key] ?? l.label }))}
                ariaLabel={t('ies.result.fin_cf_table')}
                yLabel={fin.currency ?? ''}
                unit={fin.currency ?? ''}
                height={240}
                hoverHint={t('ies.result.chart_hover_hint')}
              />
              {evalRows.length > 0 && evalRows.length <= 12 ? (
                <div className="ies-table-wrap ies-subblock">
                  <table className="ies-metric-table ies-metric-table--numeric">
                    <thead>
                      <tr>
                        <th>{t('ies.result.cf_year_col')}</th>
                        <th>{t('ies.result.cf_net')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.cf_discounted')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.cf_cumulative')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.cf_cumulative_discounted')} ({fin.currency ?? ''})</th>
                      </tr>
                    </thead>
                    <tbody>
                      {evalRows.map((r, idx) => (
                        <tr key={`${r.year ?? idx}-${idx}`}>
                          <td className="ies-mono">CF[t={r.year}]</td>
                          <td title={String(r.net ?? '')}>{formatSealedDecimal(r.net, 2)}</td>
                          <td title={String(r.discounted ?? '')}>{formatSealedDecimal(r.discounted, 2)}</td>
                          <td title={String(r.cumulative ?? '')}>{formatSealedDecimal(r.cumulative, 2)}</td>
                          <td title={String(r.cumulative_discounted ?? '')}>{formatSealedDecimal(r.cumulative_discounted, 2)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </Card>
          ) : null}

          {opChart && opChart.categories.length > 0 ? (
            <Card
              title={t('ies.result.fin_yearly')}
              actions={
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => onOpenDetail('operation')}
                >
                  {t('ies.result.view_detail_data', { count: annualOperation.length })}
                </Button>
              }
              className="ies-section"
            >
              <BarChart
                categories={opChart.categories}
                series={opChart.series.map((s) => ({ ...s, label: opLabelMap[s.key] ?? s.label }))}
                ariaLabel={t('ies.result.fin_yearly')}
                yLabel={fin.currency ?? ''}
                unit={fin.currency ?? ''}
                height={230}
                hoverHint={t('ies.result.chart_hover_hint')}
              />
              {annualOperation.length > 0 && annualOperation.length <= 12 ? (
                <div className="ies-table-wrap ies-subblock">
                  <table className="ies-metric-table ies-metric-table--numeric">
                    <thead>
                      <tr>
                        <th>{t('ies.result.op_year_col')}</th>
                        <th>{t('ies.result.op_energy_net')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.op_variable_om')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.op_fixed_om')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.op_maintenance')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.op_demand_charge')} ({fin.currency ?? ''})</th>
                        <th>{t('ies.result.op_net')} ({fin.currency ?? ''})</th>
                      </tr>
                    </thead>
                    <tbody>
                      {annualOperation.map((a, idx) => (
                        <tr key={`${a.financial_year ?? idx}-${idx}`}>
                          <td>{t('ies.result.fin_year_row', { j: idx + 1, year: a.financial_year })}</td>
                          <td title={String(a.energy_net ?? '')}>{formatSealedDecimal(a.energy_net, 2)}</td>
                          <td title={String(a.variable_om ?? '')}>{formatSealedDecimal(a.variable_om, 2)}</td>
                          <td title={String(a.fixed_om ?? '')}>{formatSealedDecimal(a.fixed_om, 2)}</td>
                          <td title={String(a.maintenance ?? '')}>{formatSealedDecimal(a.maintenance, 2)}</td>
                          <td title={String(a.demand_charge ?? '')}>{formatSealedDecimal(a.demand_charge, 2)}</td>
                          <td title={String(a.net ?? '')}>{formatSealedDecimal(a.net, 2)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </Card>
          ) : null}

          <Card title={t('ies.result.fin_payments_and_net')} className="ies-section">
            <div className="ies-grid ies-grid--cols-2">
              <div>
                <h3 className="ies-section-subtitle">
                  {t('ies.result.fin_payments')}
                </h3>
                {paymentsApplied.length > 0 ? (
                  <table className="ies-metric-table ies-metric-table--flush">
                    <tbody>
                      {paymentsApplied.map((p, index) => (
                        <tr key={`${p.t ?? index}-${index}`}>
                          <td>{t('ies.result.fin_t_payment', { year: p.t ?? '—' })}</td>
                          <td title={p.amount === null || p.amount === undefined ? undefined : String(p.amount)}>
                            {p.ratio ?? '—'} × C = {formatSealedDecimal(p.amount, 2)} {fin.currency ?? ''}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <p className="ies-text-secondary">
                    {t('ies.result.fin_tax_none')}
                  </p>
                )}
              </div>
              <div>
                <h3 className="ies-section-subtitle">
                  {t('ies.result.fin_net_cashflows')}
                </h3>
                {netCashflows.length > 0 ? (
                  <table className="ies-metric-table">
                    <tbody>
                      {netCashflows.map((item, index) => (
                        <tr key={`${item.t ?? index}-${item.id ?? index}`}>
                          <td>
                            {item.id ?? '—'} / CF[t={item.t ?? '—'}] /{' '}
                            {item.direction === 'inflow' || item.direction === 'outflow'
                              ? t(`ies.result.fin_net_${item.direction}`)
                              : (item.direction ?? '—')}
                          </td>
                          <td title={item.amount === null || item.amount === undefined ? undefined : String(item.amount)}>
                            {formatSealedDecimal(item.amount, 2)} {fin.currency ?? ''}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <p className="ies-text-secondary">
                    {t('ies.result.fin_net_none')}
                  </p>
                )}
              </div>
            </div>
            {salvageRecoveries.length > 0 ? (
              <div className="ies-subblock">
                <h3 className="ies-section-subtitle">
                  {t('ies.result.fin_salvage_recoveries')}
                </h3>
                <div className="ies-table-wrap">
                  <table className="ies-metric-table" aria-label={t('ies.result.fin_salvage_recoveries')}>
                    <thead>
                      <tr>
                        <th>{t('ies.result.fin_asset_id')}</th>
                        <th>{t('ies.result.fin_construction_instance')}</th>
                        <th>{t('ies.result.fin_relation_period')}</th>
                        <th>{t('ies.result.fin_relation_value')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {salvageRecoveries.map((row) => (
                        <tr key={`${row.t}-${row.asset_id}`}>
                          <td className="ies-mono">{row.asset_id}</td>
                          <td>{row.instance_id ?? row.component}</td>
                          <td className="ies-mono">CF[t={row.t}]</td>
                          <td title={String(row.amount ?? '')}>
                            {formatSealedDecimal(row.amount, 2)} {fin.currency ?? ''}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            ) : null}
          </Card>

          {(() => {
            const cmp = fin.comparison
            if (cmp && cmp.mode && cmp.mode !== 'absolute') {
              const modeStr: string = cmp.mode
              return (
                <Card
                  title={t('ies.result.comparison')}
                  actions={
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => onOpenDetail('comparison')}
                    >
                      {t('ies.result.view_detail_generic')}
                    </Button>
                  }
                  className="ies-section"
                >
                  <p className="ies-text-secondary" style={{ marginBottom: 'var(--ies-space-2)' }}>
                    {modeStr === 'reference'
                      ? t('ies.result.comparison_mode_reference')
                      : modeStr === 'difference'
                        ? t('ies.result.comparison_mode_difference')
                        : modeStr}
                  </p>
                  <p className="ies-text-note">
                    {cmp.comparability?.service_basis}
                  </p>
                  <p className="ies-text-note" style={{ marginBottom: 'var(--ies-space-3)' }}>
                    {cmp.comparability?.differences}
                  </p>
                  {cmpChart && cmpChart.categories.length > 0 ? (
                    <CategoryLineChart
                      categories={cmpChart.categories}
                      series={cmpChart.series.map((s) => ({ ...s, label: cmpLabelMap[s.key] ?? s.label }))}
                      ariaLabel={t('ies.result.comparison')}
                      yLabel={fin.currency ?? ''}
                      unit={fin.currency ?? ''}
                      showAllLabel={t('ies.result.show_all_series')}
                      hoverHint={t('ies.result.chart_hover_hint')}
                    />
                  ) : null}
                </Card>
              )
            }
            const fallbackMode: string | undefined = cmp?.mode
            return (
              <section className="ies-inline-card-bar ies-section">
                <h2 className="ies-card__title">{t('ies.result.comparison')}</h2>
                <span className="ies-text-secondary">
                  {fallbackMode === 'absolute'
                    ? t('ies.result.comparison_mode_absolute')
                    : (fallbackMode ?? '—')}
                </span>
              </section>
            )
          })()}
        </>
      ) : finAbsence ? (
        <FinancialAbsenceAlert finAbsence={finAbsence} outcome={outcome} />
      ) : null}

      {metrics && (finMetrics.length > 0 || cashflowMetrics.length > 0) ? (
        <Card title={t('ies.result.financial_card')} className="ies-section">
          <MetricGroup
            metrics={finMetrics}
            currency={currency}
            labels={{
              irr: financialIrrLabel(fin?.perspective, t),
              irrStatus: t('ies.result.irr_status'),
            }}
            irrKey={irrKey}
          />
          {cashflowMetrics.length > 0 ? (
            <div style={{ marginTop: 'var(--ies-space-3)' }}>
              <h3 className="ies-section-subtitle">
                {t('ies.result.cashflow')}
              </h3>
              <MetricTable metrics={cashflowMetrics} currency={currency} />
            </div>
          ) : null}
        </Card>
      ) : null}
    </>
  )
}
