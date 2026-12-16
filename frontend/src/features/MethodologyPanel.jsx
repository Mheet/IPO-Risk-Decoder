import React from 'react';
import { CheckCircle, Clock, Info, ShieldWarning, Scales, ListChecks, ChartBar } from '@phosphor-icons/react';
import Surface, { PanelHeading } from '../primitives/Surface';
import { STATIC_METHODOLOGY_DATA } from '../api';
import { SEVERITY_COLOR_HEX } from '../constants';

export default function MethodologyPanel({ data }) {
  const m = data || STATIC_METHODOLOGY_DATA;
  const provenance = m.scoring_provenance;
  const obfuscationRows = m.obfuscation_methodology?.per_company_results ?? [];

  return (
    <div className="methodology-stack">
      <Surface>
        <PanelHeading
          title="Severity scoring rubric"
          subtitle="The 1-5 scale every risk factor is scored against, whichever engine scores it"
        />
        <table className="methodology-table">
          <thead>
            <tr>
              <th>Score</th>
              <th>Label</th>
              <th>Operational definition</th>
            </tr>
          </thead>
          <tbody>
            {m.rubric?.scale?.map((item) => (
              <tr key={item.score}>
                <td>
                  <span className="severity-chip" style={{ color: SEVERITY_COLOR_HEX[item.score] }}>
                    <span className="severity-dot" style={{ background: SEVERITY_COLOR_HEX[item.score] }} />
                    {item.score}
                  </span>
                </td>
                <td style={{ color: 'var(--text-primary)', fontWeight: 500 }}>{item.label}</td>
                <td>{item.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Surface>

      <Surface>
        <PanelHeading
          title="How the scores were produced"
          subtitle={`Validation target: ${provenance?.threshold_required ?? '—'}`}
        />
        <table className="methodology-table">
          <thead>
            <tr>
              <th>Data</th>
              <th>Scoring engine</th>
              <th>How it works</th>
              <th>Validation</th>
            </tr>
          </thead>
          <tbody>
            {provenance?.sources?.map((src) => (
              <tr key={src.scope}>
                <td style={{ color: 'var(--text-primary)', fontWeight: 500 }}>{src.scope}</td>
                <td>{src.engine}</td>
                <td>{src.detail}</td>
                <td>
                  {src.validation === 'PASSED' ? (
                    <span className="badge badge-positive">
                      <CheckCircle size={12} /> Passed
                    </span>
                  ) : (
                    <span className="badge badge-warning">
                      <Clock size={12} /> Pending
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {provenance?.note && <p className="methodology-footnote">{provenance.note}</p>}
      </Surface>

      <Surface>
        <PanelHeading title="Algorithmic scoring formulas" subtitle="Deterministic checks layered on top of the scores (no LLM calls)" />
        <div className="methodology-grid">
          <div className="methodology-card">
            <div className="methodology-card-title">
              <ShieldWarning size={16} color="var(--accent)" /> Disclosure Distortion Index (DDI)
            </div>
            <div className="formula-block">DDI = Materiality Score − Emphasis Score</div>
            <ul>
              <li>Materiality (0–100): quantifies stated figures — percentages, ₹ amounts, ratios — plus magnitude bonuses.</li>
              <li>Emphasis (0–100): weighted sum of position (50%), header prominence (30%), and length (20%).</li>
              <li>Buried risk threshold: DDI &gt; +30.0 flags a risk as materially important but under-emphasized.</li>
            </ul>
          </div>
          <div className="methodology-card">
            <div className="methodology-card-title">
              <Scales size={16} color="var(--accent)" /> Obfuscation hypothesis test
            </div>
            <div className="formula-block">Spearman ρ — Flesch readability vs. severity (1–5)</div>
            <ul>
              {obfuscationRows.map((r) => (
                <li key={r.company}>
                  {r.company}: ρ = {r.spearman_rho >= 0 ? '+' : ''}
                  {r.spearman_rho.toFixed(4)}, p = {r.p_value.toFixed(4)} — {r.finding}.
                </li>
              ))}
              {obfuscationRows.length === 0 && <li>Per-company results load from the backend.</li>}
            </ul>
          </div>
          <div className="methodology-card">
            <div className="methodology-card-title">
              <ListChecks size={16} color="var(--accent)" /> Shadow ledger
            </div>
            <p style={{ fontSize: 12.5, color: 'var(--text-secondary)', lineHeight: 1.6, marginBottom: 8 }}>
              Cross-checks revenue, PAT/loss and debt quoted in the risk factors against the filing's own financial
              statement tables. Results are on each filing's Overview.
            </p>
            <ul>
              <li>Only compares figures matching in fiscal year, accounting scope, and defined metric.</li>
              <li>Non-equivalent metrics are labeled "not directly comparable," not forced into a match.</li>
              <li>Hand-researched with page citations, so it isn't generated for uploaded filings.</li>
            </ul>
          </div>
          <div className="methodology-card">
            <div className="methodology-card-title">
              <ChartBar size={16} color="var(--accent)" /> Use of proceeds &amp; promoter structure
            </div>
            <ul>
              <li>{m.proceeds_promoter_methodology?.proceeds_extraction ?? 'Fund allocation from the Objects of the Offer.'}</li>
              <li>{m.proceeds_promoter_methodology?.promoter_extraction ?? 'Promoter structure from the Our Promoters disclosures.'}</li>
              <li>{m.proceeds_promoter_methodology?.execution ?? ''}</li>
            </ul>
          </div>
        </div>
      </Surface>

      <div className="methodology-notice">
        <Info size={20} className="methodology-notice-icon" />
        <div>
          <div className="methodology-notice-title">{m.limitations_notice?.title}</div>
          <div className="methodology-notice-desc">{m.limitations_notice?.description}</div>
        </div>
      </div>
    </div>
  );
}
