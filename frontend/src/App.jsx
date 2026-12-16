import React, { useEffect, useState } from 'react';
import { SquaresFour, ClipboardText, Scales, ChartBar, BookOpen, PlusCircle, WarningCircle } from '@phosphor-icons/react';
import AppShell from './shell/AppShell';
import CommandPalette from './composed/CommandPalette';
import OverviewPanel from './features/OverviewPanel';
import RiskRegister from './features/RiskRegister';
import LitigationDocket from './features/LitigationDocket';
import BenchmarksPanel from './features/BenchmarksPanel';
import MethodologyPanel from './features/MethodologyPanel';
import AddCompanyPanel from './features/AddCompanyPanel';
import {
  fetchCompanies,
  fetchCompanySummary,
  fetchCompanyOutliers,
  fetchCompanyRisks,
  fetchCompanyLitigation,
  fetchCompanyDisclosures,
  fetchMethodology,
} from './api';

const VIEWS = [
  { id: 'overview', path: '/', label: 'Overview', short: 'Home', icon: <SquaresFour size={19} /> },
  { id: 'risks', path: '/risks', label: 'Risk register', short: 'Risks', icon: <ClipboardText size={19} /> },
  { id: 'litigation', path: '/litigation', label: 'Litigation docket', short: 'Legal', icon: <Scales size={19} /> },
  { id: 'benchmarks', path: '/benchmarks', label: 'Benchmarks', short: 'Bench', icon: <ChartBar size={19} /> },
  { id: 'methodology', path: '/methodology', label: 'Methodology', short: 'Method', icon: <BookOpen size={19} /> },
  { id: 'add-company', path: '/add-company', label: 'Add company', short: 'Add', icon: <PlusCircle size={19} /> },
];

function viewForPath(pathname) {
  const match = VIEWS.find((v) => v.path !== '/' && pathname.startsWith(v.path));
  return match ? match.id : 'overview';
}

export default function App() {
  const [activeView, setActiveView] = useState(() =>
    typeof window !== 'undefined' ? viewForPath(window.location.pathname) : 'overview'
  );
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [focusRiskNumber, setFocusRiskNumber] = useState(null);

  const [companies, setCompanies] = useState([]);
  const [selectedCompanyId, setSelectedCompanyId] = useState(null);
  const [summaryData, setSummaryData] = useState(null);
  const [outliersData, setOutliersData] = useState(null);
  const [risks, setRisks] = useState([]);
  const [litigationCases, setLitigationCases] = useState([]);
  const [methodologyData, setMethodologyData] = useState(null);
  const [disclosures, setDisclosures] = useState(null);
  const [loadError, setLoadError] = useState(null);

  const [loadingSummary, setLoadingSummary] = useState(false);
  const [loadingRisks, setLoadingRisks] = useState(false);
  const [loadingLitigation, setLoadingLitigation] = useState(false);

  const navigateTo = (viewId) => {
    setActiveView(viewId);
    const target = VIEWS.find((v) => v.id === viewId);
    if (target && typeof window !== 'undefined' && window.location.pathname !== target.path) {
      window.history.pushState({ view: viewId }, '', target.path);
    }
  };

  const jumpToRisk = (riskNumber) => {
    setFocusRiskNumber(riskNumber);
    navigateTo('risks');
  };

  const handleCompanyAdded = (newCompanyId) => {
    fetchCompanies()
      .then((data) => {
        setCompanies(data);
        setSelectedCompanyId(newCompanyId);
        navigateTo('overview');
      })
      .catch((err) => console.error('Error refreshing companies after upload:', err));
  };

  useEffect(() => {
    const handlePopState = () => {
      if (typeof window !== 'undefined') {
        setActiveView(viewForPath(window.location.pathname));
      }
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  useEffect(() => {
    function handleKeydown(e) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setPaletteOpen(true);
      }
    }
    window.addEventListener('keydown', handleKeydown);
    return () => window.removeEventListener('keydown', handleKeydown);
  }, []);

  // 1. Fetch companies & methodology on load
  const loadCompanies = () => {
    setLoadError(null);
    fetchCompanies()
      .then((data) => {
        setCompanies(data);
        if (data && data.length > 0) {
          setSelectedCompanyId((current) => current ?? data[0].company_id);
        }
      })
      .catch((err) => setLoadError(err.message));

    fetchMethodology().then((data) => setMethodologyData(data));
  };

  useEffect(loadCompanies, []);

  // 2. Fetch summary, outliers, risks, litigation & disclosures when the selected company changes.
  // `stale` stops a slow response for a previously selected company from overwriting the
  // data of the company now on screen when the user switches quickly.
  useEffect(() => {
    if (!selectedCompanyId) return undefined;
    let stale = false;
    const guard = (fn) => (value) => {
      if (!stale) fn(value);
    };
    const onError = guard((err) => setLoadError(err.message));

    setLoadError(null);
    setLoadingSummary(true);
    setLoadingRisks(true);
    setLoadingLitigation(true);
    setFocusRiskNumber(null);
    setSummaryData(null);
    setOutliersData(null);
    setRisks([]);
    setLitigationCases([]);
    setDisclosures(null);

    fetchCompanySummary(selectedCompanyId)
      .then(guard(setSummaryData))
      .catch(onError)
      .finally(guard(() => setLoadingSummary(false)));

    fetchCompanyOutliers(selectedCompanyId).then(guard(setOutliersData)).catch(onError);

    fetchCompanyRisks(selectedCompanyId)
      .then(guard(setRisks))
      .catch(onError)
      .finally(guard(() => setLoadingRisks(false)));

    fetchCompanyLitigation(selectedCompanyId)
      .then(guard(setLitigationCases))
      .catch(onError)
      .finally(guard(() => setLoadingLitigation(false)));

    fetchCompanyDisclosures(selectedCompanyId).then(guard(setDisclosures)).catch(onError);

    return () => {
      stale = true;
    };
  }, [selectedCompanyId]);

  const selectedCompany = companies.find((c) => c.company_id === selectedCompanyId);

  return (
    <AppShell
      companies={companies}
      selectedCompanyId={selectedCompanyId}
      onSelectCompany={setSelectedCompanyId}
      selectedCompany={selectedCompany}
      views={VIEWS}
      activeView={activeView}
      onNavigate={navigateTo}
      onOpenPalette={() => setPaletteOpen(true)}
    >
      <ViewHeader activeView={activeView} selectedCompany={selectedCompany} />

      {loadError && activeView !== 'methodology' && activeView !== 'add-company' && (
        <div className="load-error" role="alert">
          <WarningCircle size={18} />
          <span>{loadError}</span>
          <button type="button" className="load-error-retry" onClick={() => window.location.reload()}>
            Retry
          </button>
        </div>
      )}

      {activeView === 'overview' && (
        <OverviewPanel
          selectedCompany={selectedCompany}
          summaryData={summaryData}
          outliersData={outliersData}
          risks={risks}
          disclosures={disclosures}
          loading={loadingSummary}
          error={loadError}
          onJumpToRisk={jumpToRisk}
        />
      )}

      {activeView === 'risks' && (
        <RiskRegister risks={risks} loading={loadingRisks} focusRiskNumber={focusRiskNumber} />
      )}

      {activeView === 'litigation' && (
        <LitigationDocket
          cases={litigationCases}
          summary={summaryData?.litigation_summary}
          loading={loadingLitigation}
        />
      )}

      {activeView === 'benchmarks' && <BenchmarksPanel summaryData={summaryData} loading={loadingSummary} />}

      {activeView === 'methodology' && <MethodologyPanel data={methodologyData} />}

      {activeView === 'add-company' && <AddCompanyPanel onCompanyAdded={handleCompanyAdded} />}

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        companies={companies}
        views={VIEWS}
        onSelectCompany={setSelectedCompanyId}
        onSelectView={navigateTo}
      />
    </AppShell>
  );
}

const VIEW_COPY = {
  overview: {
    title: 'Overview',
    description: 'Filing-level summary of disclosure quality, severity distribution, and litigation exposure.',
  },
  risks: {
    title: 'Risk register',
    description: 'Every disclosed risk factor, scored and cross-checked for materiality and disclosure placement.',
  },
  litigation: {
    title: 'Litigation docket',
    description: 'Legal proceedings disclosed in the filing, categorized by matter type and named party.',
  },
  benchmarks: {
    title: 'Benchmarks',
    description: 'Category risk profile compared against a cross-company average.',
  },
  methodology: {
    title: 'Methodology',
    description: 'Scoring rubric, how each score was produced, and the deterministic audit formulas behind the analysis.',
  },
  'add-company': {
    title: 'Add company',
    description: 'Browse the latest DRHPs filed with SEBI, or upload a DRHP PDF to run the full analysis pipeline on demand.',
  },
};

function ViewHeader({ activeView }) {
  const copy = VIEW_COPY[activeView];
  return (
    <div className="view-header">
      <div>
        <div className="view-title">{copy.title}</div>
        <div className="view-description">{copy.description}</div>
      </div>
    </div>
  );
}
