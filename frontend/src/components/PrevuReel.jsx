import { Fragment, useEffect, useId, useState } from 'react'
import { api, useApi, useApp, fmtEur, fmtMonth } from '../lib.js'
import { ErrorBox } from './ui.jsx'

const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
const eur = (v) => (v == null ? '—' : fmtEur(v))

// Prévu, mois affiché et moyenne réelle de chaque lieu de vie
export default function PrevuReel({ mois, nu = false }) {
  const Boite = nu ? 'div' : 'section', classe = nu ? undefined : 'card'
  const { bump } = useApp()
  const { data: d, error, reload } = useApi(`/api/budget/prevu${mois ? `?mois=${mois}` : ''}`)
  const [err, setErr] = useState(null)
  const [edit, setEdit] = useState(false)
  const run = async (fn) => { setErr(null); try { await fn(); reload(); bump() } catch (e) { setErr(e) } }
  const load = (e) => {
    const f = e.target.files?.[0]
    if (f) run(() => { const fd = new FormData(); fd.append('file', f); return api('/api/budget/prevu', { method: 'POST', body: fd }) })
  }
  if (!d) return <ErrorBox error={error} />
  if (!d.existe) return (
    <Boite className={classe}>
      {!nu && <h2>Prévu et réel</h2>}
      <p className="small muted" style={{ marginTop: 0 }}>Charge ton fichier budget.json pour comparer ce que tu as prévu à ce que tu dépenses vraiment.</p>
      <input type="file" accept=".json" className="input" aria-label="Fichier budget.json" onChange={load} />
      <ErrorBox error={err} />
    </Boite>)
  const lieux = d.lieux
  const last = lieux[lieux.length - 1].nom
  const cells = (r, bold) => (
    <>
      <td className="r">{eur(r.prevu)}</td>
      <td className="r hide-sm">{eur(r.mois)}</td>
      {lieux.map((l) => <td key={l.nom} className="r" style={{ color: r.sens === 'depense' && r.prevu != null && !bold && l.nom === last && r.reel[l.nom] > r.prevu ? 'var(--down)' : undefined }}>{eur(r.reel[l.nom])}</td>)}
    </>)
  return (
    <Boite className={classe}>
      <div className="card-title">{nu ? <span /> : <h2>Prévu et réel</h2>}
        <button className="btn" aria-pressed={edit} onClick={() => setEdit(!edit)}>{edit ? 'Terminer' : 'Régler le budget'}</button></div>
      <p className="small muted" style={{ marginTop: 0 }}>Prévu pour {last}. Les colonnes {lieux.map((l) => l.nom).join(' et ')} sont des moyennes par mois.
        {lieux.map((l) => ` ${l.nom} : ${l.source === 'relevés' ? (l.mois < 1 ? 'total depuis moins d\'un mois' : `${l.mois.toLocaleString('fr-FR')} mois de relevés`) : l.source === 'tableau' ? 'chiffres de ton ancien tableau' : 'pas encore commencé'}.`)}</p>
      <ErrorBox error={err} />
      {edit && lieux.slice(1).map((l) => (
        <div key={l.nom} className="row path-row" style={{ marginBottom: 12 }}>
          <label className="small" htmlFor={`lieu-${l.nom}`}>J'habite à {l.nom} depuis le</label>
          <input id={`lieu-${l.nom}`} type="date" className="input" style={{ width: 'auto' }} defaultValue={l.debut || ''} onBlur={(e) => { if (e.target.value !== (l.debut || '')) run(() => post('/api/budget/lieu', { nom: l.nom, debut: e.target.value || null })) }} />
        </div>))}
      <div className="table-wrap">
        <table className="data serre">
          <thead><tr><th>Poste</th><th className="r">Prévu</th><th className="r hide-sm">{fmtMonth(d.mois_affiche + '-01')}</th>{lieux.map((l) => <th key={l.nom} className="r">{l.nom}</th>)}</tr></thead>
          <tbody>
            {d.groupes.map((g) => (
              <Fragment key={g.sens + g.categorie}>
                <tr style={{ fontWeight: 700 }}><td>{g.categorie === 'À classer' ? (g.sens === 'revenu' ? 'Revenus à classer' : 'Dépenses à classer') : g.categorie}</td>{cells({ ...g, prevu: g.categorie === 'À classer' ? null : g.prevu }, true)}</tr>
                {g.categorie !== 'À classer' && g.postes.map((p) => (
                  <tr key={p.poste}><td className="muted" style={{ paddingLeft: 18 }}>{p.poste}</td>
                    {edit ? <><td className="r"><input className="input num" inputMode="decimal" aria-label={`Prévu pour ${p.poste}`} style={{ width: 90, textAlign: 'right' }} defaultValue={String(p.prevu).replace('.', ',')}
                      onBlur={(e) => { const v = Number(e.target.value.replace(/\s/g, '').replace(',', '.')); if (!Number.isNaN(v) && v !== p.prevu) run(() => post('/api/budget/poste', { categorie: p.categorie, poste: p.poste, prevu: v })) }} /></td>
                      <td className="r hide-sm">{eur(p.mois)}</td>{lieux.map((l) => <td key={l.nom} className="r">{eur(p.reel[l.nom])}</td>)}</> : cells(p)}
                  </tr>))}
              </Fragment>))}
            <tr style={{ fontWeight: 700 }}><td>Total dépensé et mis de côté</td>{cells(d.depenses, true)}</tr>
            <tr style={{ fontWeight: 700 }}><td>Total revenus</td>{cells(d.revenus, true)}</tr>
            <tr style={{ fontWeight: 700 }}><td>Reste chaque mois</td>{cells(d.solde, true)}</tr>
          </tbody>
        </table>
      </div>
      {edit && <NouveauPoste run={run} />}
      {edit && <p className="small muted" style={{ marginBottom: 0 }}>Remplacer par un autre fichier : <input type="file" accept=".json" aria-label="Autre fichier budget.json" onChange={load} /></p>}
    </Boite>
  )
}

function NouveauPoste({ run }) {
  const [f, setF] = useState({ categorie: '', poste: '' })
  const champ = (k, l) => <label>{l}<input className="input" value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></label>
  return (
    <form style={{ margin: '14px 0' }} onSubmit={(e) => { e.preventDefault(); run(() => post('/api/budget/poste/nouveau', f)) }}>
      <b>Ajouter un poste</b>
      <div className="champs" style={{ margin: '8px 0' }}>{champ('categorie', 'Catégorie, ancienne ou nouvelle')}{champ('poste', 'Nom du poste')}</div>
      <button className="btn" disabled={!f.categorie.trim() || !f.poste.trim()}>Ajouter le poste</button>
    </form>
  )
}

// Morceau de libellé réutilisable : la plus longue suite de mots sans chiffre ni préfixe bancaire
export function motCle(lib) {
  const low = lib.toLowerCase().trim()
  if (low.startsWith('ret dab')) return 'ret dab' // sinon le mot-clé serait la ville du distributeur
  const segs = low.split(/[0-9/.:*#-]+/).map((s) => s.trim().replace(/^((prlv|prelevement|sepa|cb|carte|vir|virement|paiement|inst|du|le|de)\s+)+/, '').trim())
  const m = segs.sort((a, b) => b.length - a.length)[0] || ''
  return m.length < 3 ? low : m
}
// une personne ou un retrait : chaque paiement a sa raison, on ne classe pas les autres d'office
const unique = (t) => t.montant < 0 && /^(vir|vers |to |wero|ret dab|leboncoin|carte \S+ leboncoin)/i.test(t.libelle)

let postesCache = null
async function chargerPostes() {
  const d = await api('/api/budget/prevu')
  if (!d.existe) throw new Error('Charge d\'abord ton fichier budget.json, dans « Prévu et réel » en bas de la page Budget.')
  postesCache = d.groupes.filter((g) => g.categorie !== 'À classer').flatMap((g) => g.postes)
  return postesCache
}
export function usePostes() {
  const [postes, setPostes] = useState(postesCache || [])
  const [err, setErr] = useState(null)
  useEffect(() => { let la = true; chargerPostes().then((p) => la && setPostes(p), (e) => la && setErr(e)); return () => { la = false } }, [])
  return { postes, err }
}

export function ChoixPoste({ postes, value, onChange, label }) {
  const groupes = [...new Set(postes.map((p) => p.categorie))]
  return (
    <select className="select" aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">Choisir le poste…</option>
      {groupes.map((g) => <optgroup key={g} label={g}>{postes.filter((p) => p.categorie === g).map((p) => <option key={p.poste} value={JSON.stringify([g, p.poste])}>{p.poste}</option>)}</optgroup>)}
      <optgroup label="Ni dépense ni revenu"><option value={JSON.stringify(['Virement interne', 'Virement interne'])}>Virement entre mes comptes</option></optgroup>
    </select>
  )
}

// `t` : un paiement, ou un groupe du même marchand (`nb` fois). `fait` est appelé une fois le classement enregistré.
export function Classer({ t, fait }) {
  const { bump } = useApp()
  const id = useId()
  const [open, setOpen] = useState(false)
  const [mot, setMot] = useState('')
  const [seul, setSeul] = useState(false)
  const [cible, setCible] = useState('')
  const [postes, setPostes] = useState(postesCache || [])
  const [err, setErr] = useState(null)
  const [envoi, setEnvoi] = useState(false)
  const date = t.date || (t.nb === 1 ? t.dernier : null)
  const start = async () => {
    setOpen(true); setErr(null); setCible(''); setMot(motCle(t.libelle)); setSeul(!!date && unique(t))
    try { setPostes(await chargerPostes()) } catch (e) { setErr(e) }
  }
  const save = async () => {
    setErr(null); setEnvoi(true)
    const [categorie, poste] = JSON.parse(cible)
    try {
      await post('/api/budget/regle', { mot, categorie, poste, seul, mouvement: date ? { date, libelle: t.libelle, montant: t.montant } : null })
      setOpen(false)
      if (fait) fait(`${t.nom} : classé dans ${poste}`)
      else bump()
    } catch (e) { setErr(e) } finally { setEnvoi(false) }
  }
  if (!open) return <button className="class-btn" onClick={start}>{t.categorie === 'À catégoriser' ? 'Classer' : 'Changer'}</button>
  return (
    <div className="classer">
      <label>Poste
        <ChoixPoste postes={postes} value={cible} onChange={setCible} /></label>
      {date && <label className="radio"><input type="radio" name={id} checked={seul} onChange={() => setSeul(true)} />Seulement ce paiement</label>}
      {date && <label className="radio"><input type="radio" name={id} checked={!seul} onChange={() => setSeul(false)} />Tous ceux qui contiennent un mot-clé</label>}
      {!seul && <label>Mot-clé du libellé<input className="input" value={mot} onChange={(e) => setMot(e.target.value)} /></label>}
      <div className="row"><button className="btn primary" disabled={!cible || envoi} onClick={save}>Classer</button><button className="btn" onClick={() => setOpen(false)}>Annuler</button></div>
      <ErrorBox error={err} />
    </div>
  )
}
