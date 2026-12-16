import React from 'react';
import { ListChecks, ChartBar, UserCircle } from '@phosphor-icons/react';
import Surface, { PanelHeading } from '../primitives/Surface';

// Shadow ledger, use of proceeds and promoter structure for the selected filing.
// Each block renders only when that analysis exists for the company: the shadow ledger
// is hand-researched, so uploaded filings never have one.
export default function DisclosureChecks({ disclosures }) {
  if (!disclosures) return null;
  const { shadow_ledger: ledger = [], proceeds = [], promoter } = disclosures;
  if (ledger.length === 0 && proceeds.length === 0 && !promoter) return null;

  return (
    <>
      {ledger.length > 0 && (
        <Surface>
          <PanelHeading
            title="Shadow ledger"
            subtitle="Figures quoted in the risk factors, checked against the filing's own financial statements"
            action={<ListChecks size={18} color="var(--text-muted)" />}
          />
          <table className="methodology-table">
            <thead>
              <tr>
                <th>Figure</th>
                <th>Period / scope</th>
                <th>Risk factors say</th>
                <th>Financial statements say</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {ledger.map((row, i) => (
                <tr key={i} title={row.audit_explanation || undefined}>
                  <td style={{ color: 'var(--text-primary)', fontWeight: 500 }}>{row.figure_type}</td>
                  <td>
                    {row.fiscal_year}
                    <div className="disclosure-meta">{row.accounting_scope}</div>
                  </td>
                  <td>
                    {row.risk_factors_claim}
                    {row.risk_factors_location && <div className="disclosure-meta">{row.risk_factors_location}</div>}
                  </td>
                  <td>
                    {row.financial_statements_value}
                    {row.financial_statements_location && (
                      <div className="disclosure-meta">{row.financial_statements_location}</div>
                    )}
                  </td>
                  <td>
                    <span className={`badge ${resultBadge(row.comparison_result)}`}>
                      {splitResult(row.comparison_result).verdict}
                    </span>
                    {splitResult(row.comparison_result).detail && (
                      <div className="disclosure-meta">{splitResult(row.comparison_result).detail}</div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Surface>
      )}

      {(proceeds.length > 0 || promoter) && (
        <div className="overview-split">
          {proceeds.length > 0 && (
            <Surface>
              <PanelHeading
                title="Use of proceeds"
                subtitle="Fund allocation from the Objects of the Offer"
                action={<ChartBar size={18} color="var(--text-muted)" />}
              />
              <table className="methodology-table">
                <thead>
                  <tr>
                    <th>Purpose</th>
                    <th>₹ million</th>
                    <th>Share</th>
                  </tr>
                </thead>
                <tbody>
                  {proceeds.map((p, i) => (
                    <tr key={i} title={p.details_note || undefined}>
                      <td style={{ color: 'var(--text-primary)' }}>{p.category}</td>
                      <td className="tabular">{formatAmount(p.amount_in_millions)}</td>
                      <td className="tabular">{p.pct_of_total == null ? '—' : `${Number(p.pct_of_total).toFixed(1)}%`}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Surface>
          )}

          {promoter && (
            <Surface>
              <PanelHeading
                title="Promoter structure"
                subtitle={promoter.source_page || undefined}
                action={<UserCircle size={18} color="var(--text-muted)" />}
              />
              <div className="promoter-row">
                <span className={`badge ${promoter.has_identifiable_promoter === 'Yes' ? 'badge-accent' : 'badge-warning'}`}>
                  {promoter.has_identifiable_promoter === 'Yes' ? 'Identifiable promoter' : 'No identifiable promoter'}
                </span>
              </div>
              <p className="industry-body">{promoter.promoter_names}</p>
              {promoter.verbatim_disclosure && <blockquote className="promoter-quote">{promoter.verbatim_disclosure}</blockquote>}
            </Surface>
          )}
        </div>
      )}
    </>
  );
}

function resultBadge(result = '') {
  const r = String(result).toUpperCase();
  if (r.startsWith('MATCH')) return 'badge-positive';
  if (r.startsWith('MISMATCH')) return 'badge-risk';
  return 'badge-warning';
}

// "EXCLUDED FROM MISMATCH (DIFFERENT PERIOD & SCOPE)" -> verdict "Excluded from mismatch",
// detail "Different period & scope". Keeps the badge short enough to fit the column.
function splitResult(result = '') {
  const m = String(result).match(/^([^(]+?)\s*(?:\((.*)\))?$/);
  const sentence = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1).toLowerCase() : '');
  return { verdict: sentence(m ? m[1].trim() : result), detail: sentence(m && m[2] ? m[2].trim() : '') };
}

function formatAmount(value) {
  if (value == null) return '—';
  return Number(value).toLocaleString('en-IN', { maximumFractionDigits: 2 });
}
