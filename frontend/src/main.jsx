import { StrictMode, Suspense, lazy, useState, useEffect, useCallback, useRef } from 'react'
import { createRoot } from 'react-dom/client'
import { HashRouter, Link, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom'
import '@fontsource-variable/archivo/standard.css'
import '@fontsource-variable/inter/wght.css'
import './styles.css'
import { AppCtx, api, fmtDate, DEMO, setDiscret } from './lib.js'
import { Skeleton } from './components/ui.jsx'
import Synthese from './pages/Synthese.jsx'

// une page = un fichier, chargé à la première visite
const Patrimoine = lazy(() => import('./pages/Patrimoine.jsx'))
const Compte = lazy(() => import('./pages/Compte.jsx'))
const Objectifs = lazy(() => import('./pages/Objectifs.jsx'))
const Avenir = lazy(() => import('./pages/Avenir.jsx'))
const Propositions = lazy(() => import('./pages/Propositions.jsx'))
const Jauges = lazy(() => import('./pages/Jauges.jsx'))
const Analyse = lazy(() => import('./pages/Analyse.jsx'))
const Import = lazy(() => import('./pages/Import.jsx'))
const Budget = lazy(() => import('./pages/Budget.jsx'))
const Bilan = lazy(() => import('./pages/Bilan.jsx'))
const Titre = lazy(() => import('./pages/Titre.jsx'))
const Abonnements = lazy(() => import('./pages/Abonnements.jsx'))
const Mouvements = lazy(() => import('./pages/Mouvements.jsx'))
const Economies = lazy(() => import('./pages/Economies.jsx'))
const Banque = lazy(() => import('./pages/Banque.jsx'))
const Reglages = lazy(() => import('./pages/Reglages.jsx'))

const I = {
  synth: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><rect x="3" y="3" width="7" height="9" rx="2"/><rect x="14" y="3" width="7" height="5" rx="2"/><rect x="14" y="12" width="7" height="9" rx="2"/><rect x="3" y="16" width="7" height="5" rx="2"/></svg>,
  patri: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><path d="M3 10l9-6 9 6"/><path d="M5 10v9h14v-9"/><path d="M9 19v-5h6v5"/></svg>,
  budget: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10h18M16 14.5h2"/><path d="M6 6l9-3 1.5 3"/></svg>,
  goal: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/></svg>,
  analyse: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg>,
  eye: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>,
  eyeOff: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M10.6 5.1A10.8 10.8 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-2.6 3.4M6.6 6.6C3.8 8.4 2 12 2 12s3.6 7 10 7c1.8 0 3.4-.5 4.8-1.3"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/><path d="M3 3l18 18"/></svg>,
  gear: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.6"/><circle cx="8" cy="17" r="2.6"/></svg>,
  place: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M4 4v16h16"/><path d="M8 15l4-5 3 3 5-7"/></svg>,
  import: <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><path d="M12 3v12M7 10l5 5 5-5"/><path d="M4 17v3h16v-3"/></svg>,
}

function App() {
  const [period, setPeriod] = useState(() => localStorage.getItem('periode') || '1A')
  const [view, setView] = useState(() => localStorage.getItem('vue') || 'net')
  const [status, setStatus] = useState(null)
  const [version, setVersion] = useState(0)
  const [discret, setDiscretState] = useState(() => { try { return localStorage.getItem('discret') === '1' } catch { return false } })
  setDiscret(discret) // lu par fmtEur pendant ce rendu
  const toggleDiscret = () => setDiscretState((d) => { try { localStorage.setItem('discret', d ? '0' : '1') } catch { /* stockage indisponible */ } return !d })
  const eyeBtn = (
    <button type="button" className="icon-btn" aria-pressed={discret} onClick={toggleDiscret}
      aria-label={discret ? 'Afficher les montants' : 'Masquer les montants'} title={discret ? 'Afficher les montants' : 'Masquer les montants'}>
      {discret ? I.eyeOff : I.eye}
    </button>
  )
  const refreshStatus = useCallback(() => api('/api/status').then(setStatus).catch(() => setStatus(null)), [])
  useEffect(() => { refreshStatus() }, [refreshStatus, version])
  useEffect(() => { try { localStorage.setItem('periode', period); localStorage.setItem('vue', view) } catch { /* stockage indisponible */ } }, [period, view])
  const { pathname } = useLocation()
  const act = (re) => () => (re.test(pathname) ? 'active' : '')
  const first = useRef(true)
  const main = useRef(null)
  useEffect(() => { // nouvelle page : on repart du haut, et le lecteur d'écran suit
    if (first.current) { first.current = false; return }
    window.scrollTo(0, 0); main.current?.focus({ preventScroll: true })
  }, [pathname])
  const ctx = { period, setPeriod, view, setView, status, version, bump: () => setVersion((v) => v + 1) }
  return (
    <AppCtx.Provider value={ctx}>
      <a href="#contenu" className="skip" onClick={(e) => { e.preventDefault(); main.current?.focus() }}>Aller au contenu</a>
      <div className="app">
        <aside className="sidebar">
          <div className="brand">
            <span className="brand-mark"><svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true"><path fillRule="evenodd" d="M11.34 2.12L11.72 1.00L12.28 1.00L12.66 2.12L13.41 2.20L14.02 1.19L14.56 1.30L14.70 2.48L15.41 2.71L16.22 1.84L16.73 2.07L16.62 3.25L17.27 3.62L18.24 2.94L18.69 3.27L18.34 4.40L18.90 4.90L19.99 4.44L20.36 4.85L19.78 5.88L20.22 6.49L21.39 6.26L21.66 6.74L20.89 7.64L21.19 8.32L22.37 8.34L22.54 8.86L21.60 9.58L21.75 10.31L22.91 10.58L22.97 11.13L21.89 11.63L21.89 12.37L22.97 12.87L22.91 13.42L21.75 13.69L21.60 14.42L22.54 15.14L22.37 15.66L21.19 15.68L20.89 16.36L21.66 17.26L21.39 17.74L20.22 17.51L19.78 18.12L20.36 19.15L19.99 19.56L18.90 19.10L18.34 19.60L18.69 20.73L18.24 21.06L17.27 20.38L16.62 20.75L16.73 21.93L16.22 22.16L15.41 21.29L14.70 21.52L14.56 22.70L14.02 22.81L13.41 21.80L12.66 21.88L12.28 23.00L11.72 23.00L11.34 21.88L10.59 21.80L9.98 22.81L9.44 22.70L9.30 21.52L8.59 21.29L7.78 22.16L7.27 21.93L7.38 20.75L6.73 20.38L5.76 21.06L5.31 20.73L5.66 19.60L5.10 19.10L4.01 19.56L3.64 19.15L4.22 18.12L3.78 17.51L2.61 17.74L2.34 17.26L3.11 16.36L2.81 15.68L1.63 15.66L1.46 15.14L2.40 14.42L2.25 13.69L1.09 13.42L1.03 12.87L2.11 12.37L2.11 11.63L1.03 11.13L1.09 10.58L2.25 10.31L2.40 9.58L1.46 8.86L1.63 8.34L2.81 8.32L3.11 7.64L2.34 6.74L2.61 6.26L3.78 6.49L4.22 5.88L3.64 4.85L4.01 4.44L5.10 4.90L5.66 4.40L5.31 3.27L5.76 2.94L6.73 3.62L7.38 3.25L7.27 2.07L7.78 1.84L8.59 2.71L9.30 2.48L9.44 1.30L9.98 1.19L10.59 2.20ZM19.92 12a7.92 7.92 0 1 0 -15.84 0a7.92 7.92 0 1 0 15.84 0Z" fill="currentColor" /><path d="M12 12L12.00 3.42M12 12L20.16 9.35M12 12L17.04 18.94M12 12L6.96 18.94M12 12L3.84 9.35" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" /><circle cx="12" cy="12" r="2.97" fill="currentColor" /><circle cx="12" cy="12" r="1.21" fill="var(--accent)" /></svg></span>
            <span>Braquet</span>
            <span style={{ marginLeft: 'auto' }}>{eyeBtn}</span>
          </div>
          <nav className="nav" aria-label="Menu principal">
            <NavLink to="/" end>{I.synth}<span>Synthèse</span></NavLink>
            <NavLink to="/patrimoine" className={act(/^\/(patrimoine|compte)/)}>{I.patri}<span>Patrimoine</span></NavLink>
            <NavLink to="/budget" className={act(/^\/(budget|mouvements|abonnements|economies)/)}>{I.budget}<span>Budget</span></NavLink>
            <NavLink to="/analyse" className={act(/^\/(analyse|titre)/)}>{I.place}<span>Placements</span></NavLink>
            <NavLink to="/objectifs" className={act(/^\/(objectifs|propositions|avenir|jauges|bilan)/)}>{I.goal}<span>Projets</span></NavLink>
          </nav>
          <NavLink to="/reglages" className={(x) => 'side-link' + (act(/^\/(reglages|banque|import)/)(x) ? ' active' : '')}>{I.gear}<span>Banques et réglages</span></NavLink>
          {DEMO && <div className="alert" style={{ margin: '12px 4px 0', fontSize: 12 }}>Démo en ligne : toutes les données sont fictives.</div>}
          <div className="sidebar-foot">
            {status?.dernier_import
              ? <>Données du {fmtDate(status.dernier_import.date.slice(0, 10))}<br />Cours : {status.cours_mis_a_jour ? fmtDate(status.cours_mis_a_jour.slice(0, 10)) : 'jamais mis à jour'}</>
              : 'Aucune donnée pour le moment'}
          </div>
        </aside>
        <main className="main" key={version} ref={main} tabIndex={-1} id="contenu">
          <div className="mobile-head">
            <span className="brand-mark"><svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true"><path fillRule="evenodd" d="M11.34 2.12L11.72 1.00L12.28 1.00L12.66 2.12L13.41 2.20L14.02 1.19L14.56 1.30L14.70 2.48L15.41 2.71L16.22 1.84L16.73 2.07L16.62 3.25L17.27 3.62L18.24 2.94L18.69 3.27L18.34 4.40L18.90 4.90L19.99 4.44L20.36 4.85L19.78 5.88L20.22 6.49L21.39 6.26L21.66 6.74L20.89 7.64L21.19 8.32L22.37 8.34L22.54 8.86L21.60 9.58L21.75 10.31L22.91 10.58L22.97 11.13L21.89 11.63L21.89 12.37L22.97 12.87L22.91 13.42L21.75 13.69L21.60 14.42L22.54 15.14L22.37 15.66L21.19 15.68L20.89 16.36L21.66 17.26L21.39 17.74L20.22 17.51L19.78 18.12L20.36 19.15L19.99 19.56L18.90 19.10L18.34 19.60L18.69 20.73L18.24 21.06L17.27 20.38L16.62 20.75L16.73 21.93L16.22 22.16L15.41 21.29L14.70 21.52L14.56 22.70L14.02 22.81L13.41 21.80L12.66 21.88L12.28 23.00L11.72 23.00L11.34 21.88L10.59 21.80L9.98 22.81L9.44 22.70L9.30 21.52L8.59 21.29L7.78 22.16L7.27 21.93L7.38 20.75L6.73 20.38L5.76 21.06L5.31 20.73L5.66 19.60L5.10 19.10L4.01 19.56L3.64 19.15L4.22 18.12L3.78 17.51L2.61 17.74L2.34 17.26L3.11 16.36L2.81 15.68L1.63 15.66L1.46 15.14L2.40 14.42L2.25 13.69L1.09 13.42L1.03 12.87L2.11 12.37L2.11 11.63L1.03 11.13L1.09 10.58L2.25 10.31L2.40 9.58L1.46 8.86L1.63 8.34L2.81 8.32L3.11 7.64L2.34 6.74L2.61 6.26L3.78 6.49L4.22 5.88L3.64 4.85L4.01 4.44L5.10 4.90L5.66 4.40L5.31 3.27L5.76 2.94L6.73 3.62L7.38 3.25L7.27 2.07L7.78 1.84L8.59 2.71L9.30 2.48L9.44 1.30L9.98 1.19L10.59 2.20ZM19.92 12a7.92 7.92 0 1 0 -15.84 0a7.92 7.92 0 1 0 15.84 0Z" fill="currentColor" /><path d="M12 12L12.00 3.42M12 12L20.16 9.35M12 12L17.04 18.94M12 12L6.96 18.94M12 12L3.84 9.35" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" /><circle cx="12" cy="12" r="2.97" fill="currentColor" /><circle cx="12" cy="12" r="1.21" fill="var(--accent)" /></svg></span>
            Braquet
            {DEMO && <span className="pill flat" style={{ marginLeft: 'auto' }}>Démo fictive</span>}
            <span className="row" style={{ marginLeft: DEMO ? 0 : 'auto', gap: 4, flexWrap: 'nowrap' }}>{eyeBtn}<Link to="/reglages" className="icon-btn" aria-label="Banques et réglages">{I.gear}</Link></span>
          </div>
          <div className="page" key={pathname}>
          <Suspense fallback={<Skeleton />}>
          <Routes>
            <Route path="/" element={<Synthese />} />
            <Route path="/patrimoine" element={<Patrimoine />} />
            <Route path="/compte/:id" element={<Compte />} />
            <Route path="/budget" element={<Budget />} />
            <Route path="/objectifs" element={<Objectifs />} />
            <Route path="/avenir" element={<Avenir />} />
            <Route path="/strategie" element={<Navigate to="/objectifs" replace />} />
            <Route path="/propositions" element={<Propositions />} />
            <Route path="/jauges" element={<Jauges />} />
            <Route path="/analyse" element={<Analyse />} />
            <Route path="/import" element={<Import />} />
            <Route path="/bilan" element={<Bilan />} />
            <Route path="/titre/:isin" element={<Titre />} />
            <Route path="/abonnements" element={<Abonnements />} />
            <Route path="/mouvements" element={<Mouvements />} />
            <Route path="/economies" element={<Economies />} />
            <Route path="/reglages" element={<Reglages />} />
            <Route path="/banque" element={<Banque />} />
          </Routes>
          </Suspense>
          </div>
        </main>
      </div>
    </AppCtx.Provider>
  )
}

createRoot(document.getElementById('root')).render(<StrictMode><HashRouter><App /></HashRouter></StrictMode>)
