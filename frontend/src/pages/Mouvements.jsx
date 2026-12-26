import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ChoixPoste, Classer, usePostes } from '../components/PrevuReel.jsx'
import { DEMO, api, useApi, useApp, fmtEur, fmtDate, colorOf } from '../lib.js'
import { Empty, ErrorBox, Skeleton } from '../components/ui.jsx'
import { BudgetTabs } from './Budget.jsx'

const PAS = 60
const NOM = (c) => (c === 'À catégoriser' ? 'À classer' : c)
const s = (n) => (n > 1 ? 's' : '')
const lot = (choix) => api('/api/budget/lot', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ choix }) })

export default function Mouvements() {
  const { status } = useApp()
  // les filtres sont dans l'adresse : ils restent en place quand on revient sur la page
  const [params, setParams] = useSearchParams()
  const f = Object.fromEntries(['q', 'compte', 'categorie', 'periode'].map((k) => [k, params.get(k) || '']))
  const [texte, setTexte] = useState(f.q)
  const [limite, setLimite] = useState(PAS)
  const [choisir, setChoisir] = useState(false)
  const [coches, setCoches] = useState(() => new Set())
  const [info, setInfo] = useState(null)      // { texte, avant } : `avant` permet d'annuler
  const [err, setErr] = useState(null)
  const regler = (k, v) => {
    setParams((p) => { const n = new URLSearchParams(p); if (v) n.set(k, v); else n.delete(k); return n }, { replace: true })
    setLimite(PAS); setCoches(new Set())
  }
  useEffect(() => { // on attend la fin de la frappe avant de chercher
    if (texte.trim() === f.q) return
    const t = setTimeout(() => regler('q', texte.trim()), 250)
    return () => clearTimeout(t)
  }, [texte]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!info) return; const t = setTimeout(() => setInfo(null), info.avant ? 10000 : 4000); return () => clearTimeout(t) }, [info])
  const requete = new URLSearchParams(Object.entries({ ...f, limite }).filter(([, v]) => v))
  const { data: d, error, loading, reload } = useApi(`/api/mouvements?${requete}`)
  const top = <div className="topbar"><h1>Budget</h1><BudgetTabs /></div>
  if (status && !status.donnees) return <>{top}<Empty /></>
  if (!d) return <>{top}{error ? <ErrorBox error={error} /> : <Skeleton />}</>
  if (d.vide) return <>{top}<div className="card empty"><h2>Aucun mouvement pour le moment</h2><p className="muted">Relie ton compte courant : tes paiements arrivent ici tout seuls.</p></div></>

  const ops = d.operations
  const actif = f.q || f.compte || f.categorie || f.periode
  const fini = (texteInfo, avant) => { setCoches(new Set()); setInfo({ texte: texteInfo, avant }); reload() }
  const basculer = (i) => setCoches((c) => { const n = new Set(c); if (!n.delete(i)) n.add(i); return n })
  const annuler = async () => {
    setErr(null)
    try { await lot(info.avant); fini('Classement annulé') } catch (e) { setErr(e) }
  }
  const filtre = (k, label, tous, options) => (
    <select className="select" aria-label={label} value={f[k]} onChange={(e) => regler(k, e.target.value)}>
      <option value="">{tous}</option>{options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select>)
  return (
    <>
      {top}
      <div className="cherche">
        <label className="grow">Chercher un paiement
          <input className="input" type="search" value={texte} onChange={(e) => setTexte(e.target.value)} placeholder="leboncoin, essence, 45,90" autoComplete="off" enterKeyHint="search" /></label>
        <div className="filtres">
          {filtre('periode', 'Période', 'Depuis le début', [['12m', '12 derniers mois'], ...d.annees.map((a) => [a, a])])}
          {filtre('compte', 'Compte', 'Tous les comptes', d.comptes.map((c) => [c.id, c.nom]))}
          {filtre('categorie', 'Catégorie', 'Toutes les catégories', d.categories.map((c) => [c, NOM(c)]))}
        </div>
      </div>
      <ErrorBox error={error || err} />
      <section className={'mouvements' + (loading ? ' loading' : '')} aria-label="Mouvements trouvés">
        {d.nombre === 0 ? (
          <div className="card empty"><h2>Aucun mouvement trouvé</h2>
            <p className="muted">Essaie un mot plus court, ou un montant seul.</p>
            <button className="btn" onClick={() => { setTexte(''); setParams({}, { replace: true }); setLimite(PAS) }}>Effacer les filtres</button></div>
        ) : <>
          <div className="spread bilan">
            <div><h2 aria-live="polite">{d.nombre.toLocaleString('fr-FR')} mouvement{s(d.nombre)}</h2>
              <p className="muted small">{d.du === d.au ? `Le ${fmtDate(d.du)}` : `Du ${fmtDate(d.du)} au ${fmtDate(d.au)}`} : {fmtEur(d.sorti, 2)} sortis, {fmtEur(d.entre, 2)} entrés{d.internes > 0 ? `, sans ${d.internes > 1 ? `les ${d.internes} virements` : 'le virement'} entre tes comptes` : ''}.</p></div>
            {!DEMO && <button className="btn" aria-pressed={choisir} onClick={() => { setChoisir(!choisir); setCoches(new Set()) }}>{choisir ? 'Terminer' : 'Classer plusieurs'}</button>}
          </div>
          {choisir && <button className="class-btn" onClick={() => setCoches(coches.size === ops.length ? new Set() : new Set(ops.keys()))}>
            {coches.size === ops.length ? 'Tout décocher' : ops.length < d.nombre ? `Cocher les ${ops.length} affichés` : 'Tout cocher'}</button>}
          {ops.map((t, i) => {
            const detail = <><b title={t.libelle}>{t.nom}</b></>
            const sous = `${fmtDate(t.date, { day: 'numeric', month: 'short', year: 'numeric' })}, ${NOM(t.sous_categorie || t.categorie)}${d.comptes.length > 1 && !f.compte ? `, ${t.compte}` : ''}`
            const montant = <b className={'num ' + (t.montant > 0 ? 'up' : '')}>{t.montant > 0 ? '+' : ''}{fmtEur(t.montant, 2)}</b>
            const point = <i style={{ background: colorOf('budget', t.categorie) }} />
            return choisir ? (
              <label key={i} className={'money-row coche' + (coches.has(i) ? ' on' : '')}>
                <input type="checkbox" checked={coches.has(i)} onChange={() => basculer(i)} />
                <span className="grow">{detail}<small>{sous}</small></span>{montant}</label>
            ) : (
              <div key={`${t.date}${t.libelle}${t.montant}-${i}`} className="money-row tx">{point}
                <span className="grow">{detail}<span className="tx-sub"><small>{sous}</small>{!DEMO && <Classer t={t} fait={(m) => fini(m)} />}</span></span>{montant}</div>)
          })}
          {ops.length < d.nombre && <button className="btn" style={{ width: '100%', marginTop: 12 }} onClick={() => setLimite(limite + 200)}>En afficher plus</button>}
        </>}
        {!actif && d.nombre > 0 && <p className="muted small">La recherche regarde le libellé de la banque, le nom, la catégorie et le montant.</p>}
      </section>
      {choisir && coches.size > 0 && <Barre choix={[...coches].map((i) => ops[i])} fini={fini} />}
      <div className="toast" role="status">{info && <span>✓ {info.texte}{info.avant && <button className="link plain" onClick={annuler}>Annuler</button>}</span>}</div>
    </>
  )
}

// Barre du bas : le total coché, le poste et le bouton
function Barre({ choix, fini }) {
  const { postes, err: errPostes } = usePostes()
  const [cible, setCible] = useState('')
  const [envoi, setEnvoi] = useState(false)
  const [err, setErr] = useState(null)
  const n = choix.length
  const classer = async () => {
    setErr(null); setEnvoi(true)
    const [categorie, poste] = JSON.parse(cible)
    try {
      const r = await lot(choix.map(({ date, libelle, montant }) => ({ date, libelle, montant, categorie, poste })))
      fini(`${n} paiement${s(n)} classé${s(n)} dans ${poste}`, r.avant)
    } catch (e) { setErr(e); setEnvoi(false) }
  }
  return (
    <div className="barre" role="region" aria-label="Paiements cochés">
      <div className="small"><b>{n} coché{s(n)}</b> <span className="muted num">total {fmtEur(choix.reduce((t, x) => t + x.montant, 0), 2)}</span></div>
      <div className="barre-choix">
        <ChoixPoste postes={postes} value={cible} onChange={setCible} label="Poste" />
        <button className="btn primary" disabled={!cible || envoi} onClick={classer}>Classer</button>
      </div>
      <ErrorBox error={err || errPostes} />
    </div>
  )
}
