# Braquet — consignes pour Claude Code

App locale perso de suivi de patrimoine, inspirée de Finary, alimentée par les banques, des relevés CSV ou un classeur Excel facultatif. Spec complète : https://claude.ai/artifact/TeT5agWDi91qSgkHhULz5R

## Stack
- Backend : Python 3.11+, FastAPI, DuckDB (fichier `data/patrimoine.duckdb`), pandas, yfinance. Port 8765, écoute sur 127.0.0.1 uniquement.
- Accès téléphone : Tailscale Serve (`telephone.bat`) publie 127.0.0.1:8765 en HTTPS pour les seuls appareils du tailnet ; état dans `app/acces.py` et `/api/acces`. Ne jamais ouvrir l'app sur 0.0.0.0 ni sur internet.
- Frontend : React 18 + Vite + Recharts, JS (pas de TypeScript), CSS dans `frontend/src/styles.css`. Router en hash.
- L'API sert `frontend/dist` : penser à `npm run build` après toute modif de l'interface.

## Commandes
- Tests : `cd backend && python -m pytest -q`
- API : `cd backend && python -m uvicorn app.main:app --reload --port 8765`
- Interface : `cd frontend && npm run dev` (proxy /api vers 8765)
- Démo fictive : `python tools/make_demo.py data/demo.xlsx`

## Conventions
- Toute l'interface et tous les messages sont en français ; formats fr-FR (euros, virgule décimale, JJ/MM/AAAA).
- Les calculs vivent dans `engine.py`, jamais dans le front. Chaque nouveau calcul a un test dans `backend/tests`.
- L'Excel est la source de vérité : un import remplace tout, et rien n'est écrit tant qu'il reste une erreur.
- Montants des Opérations toujours positifs, le type donne le sens. PRU au coût moyen pondéré.
- Charte proche de Finary, à la demande de l'utilisateur : fond noir, halo violet en haut, cartes #0f1012, accent pêche (#f1c086), barres en traits fins. Le nom et le logo restent ceux de Braquet ; aucun fichier de Finary. Polices auto-hébergées : Inter pour le texte, Archivo large et léger (`--chiffre`) pour les grands montants.
- Mouvement : `Montant` (chiffre qui défile), `Choix` (pastille qui glisse), `Menu`, `anim()` dans `charts.jsx`, fin de `styles.css`. Pas de rebond ni de boucle ; tout s'arrête avec `prefers-reduced-motion` (`calme()`).
- Une couleur par entité (classe, poche, catégorie) via `colorOf` dans `lib.js`, jamais selon le rang.
- Ne jamais versionner `data/` (données personnelles).

## Règles d'affichage
- Navigation : Synthèse, Patrimoine, Budget (avec Mouvements, Abonnements et Économies), Placements (/analyse), Projets (/objectifs), Banques et réglages. Style commun à la fin de styles.css.
- Patrimoine passé : soldes recalculés à partir des mouvements (`_balance_history`) ; le solde du jour reste celui de la banque. La courbe remonte au plus ancien mouvement connu ; un compte repris en route garde sa valeur de `reprise_au` avant cette date (signalé à l'écran), et aucune performance n'est calculée avant `inv_start`.
- Virements entre ses propres comptes : `recurrents.own_transfer`, jamais des dépenses. Abonnements, calendrier et prévision : `recurrents.py`.
- Français simple, période toujours précisée, zones tactiles de 44 px, API en `no-store`.
- Noms affichés des opérations : `engine.label_name` (nom choisi dans `settings.json`, sinon `recurrents.nice`). Règles évidentes de classement : `budget_prevu.EVIDENTS`, jamais prioritaires sur celles de l'utilisateur.
- Classement : `budget_prevu.classer` (un paiement seul = `exceptions`, un mot-clé = `regles`, qui doit commencer un mot du libellé). Le dernier choix de l'utilisateur gagne toujours sur le paiement touché. Un poste avec `suivi` est un projet payé petit à petit : total depuis le début dans Budget (`engine._suivis`).
- Mouvements (`/mouvements`, `engine.movements`, `/api/mouvements`) : recherche dans tous les comptes et tous les mois (mots sans accents, ou montant). « Classer plusieurs » passe par `/api/budget/lot` (`budget_prevu.classer_lot`) : une exception par paiement, jamais de règle ; la réponse contient `avant`, qui annule. Absent de la démo (pas de serveur).
- « Il reste » = reçu − dépensé − mis de côté, partout.
- Gain hors versements : une seule définition, `engine.period_gain`, pour tous les écrans (testée).
- Abonnements : tous les comptes qui ont des mouvements sont lus, compte par compte (`recurrents.detect`). Un virement vu des deux côtés est interne (`pair_transfers`).
- Page d'accueil : le gain en Bourse mis en avant est le total depuis l'ouverture (`engine.total_gain`, le même que Placements) ; celui de la période est écrit dessous.
- Contenu des ETF (pays, secteurs, entreprises) : `compositions.py`, chiffres datés et sourcés, à rafraîchir de temps en temps ; jamais inventés. Fonds inconnu : non compté et signalé. Note de diversification : `engine._look_through`, seuils affichés à l'écran.
- Répartition visée : `settings.json` (`cible`), prioritaire sur le classeur.
- Projection (`engine.projection`) : seul l'argent placé suit la Bourse ; valeurs par défaut = moyennes des 12 derniers mois complets (`saving_habits`). Projets créés dans l'app : `settings.json` (`projets`). Bilan du mois : `engine.monthly_report`.
- Projets : trois onglets. Mes projets (`/objectifs`) réunit poches, versements et part en Bourse ; chaque poche n'apparaît que là. Scénarios (`/propositions`). Avenir (`/avenir`) : projection du patrimoine. `/jauges` s'ouvre depuis Mes projets, `/strategie` y renvoie.
- Stratégie (`engine.strategy`) : une poche est un projet avec une part en Bourse voulue (`bourse`, `securiser`, `placements`). L'utilisateur choisit ses règles (`settings.json`, `strategie`), l'app les applique et montre leurs conséquences (`pocket_odds`) ; jamais de conseil de placement ni de part suggérée.
- Jauges (`/jauges`, `app/poches.py`, `/api/poches`) : montant, date et versement liés, recalcul en direct par `/api/poches/calcul`, qui n'écrit rien ; seul « Enregistrer » modifie `projets` et `plan` dans `settings.json`. `ailleurs` = argent d'une poche hors de Braquet : compte pour le montant visé, jamais pour la part en Bourse ni les soldes. `tous_les` = mois entre deux achats d'une dépense qui revient (vélo) : la poche se vide à sa date et repart de zéro ; une date passée avance d'elle-même.
- Soldes saisis à la main (`app/soldes.py`, `/api/soldes`, Patrimoine > Soldes saisis) : `saisie-soldes.csv` par compte ; copie dans `data/corbeille` avant chaque correction ou suppression.
- Catégorie « Investissement » (`budget_prevu.INVEST`, sens `invest`) : achat-revente ; ni dépense ni revenu, hors économies et abonnements, résultat = ventes moins achats (`engine._investi`).
- Économies (`/economies`, `app/economies.py`, `/api/economies`) : 12 derniers mois complets ; chaque dépense compte dans une seule piste, sans vacances, projets suivis ni achats exceptionnels. Le serveur calcule le gain de chaque choix, l'écran les additionne ; l'argent qui dort reste hors du total. `LIVRET_A` : taux daté et sourcé, à revoir le 1er février et le 1er août.
- Scénarios (`/propositions`, `app/propositions.py`, `/api/propositions`) : trois profils appliquent les mêmes règles affichées (réserve, projets en cours, objectifs du plus proche au plus lointain, part en Bourse selon les années). Jamais de profil recommandé ni de produit nommé ; le catalogue dit pour chaque placement s'il sert et pourquoi. Taux et plafonds datés (`A_JOUR`) et sourcés, à revoir le 1er janvier, le 1er février et le 1er août. Le formulaire n'écrit que `situation` dans `settings.json`. « Reprendre » recopie un scénario choisi par l'utilisateur dans `projets` (`reserve`, `versement`, `bourse`, `securiser`), jamais de lui-même ; `avant_scenario` permet d'annuler tant que les poches n'ont pas été modifiées.
- L'Excel est facultatif.

## Prochaines étapes (V2)
Serveur MCP local. Déjà faits : connecteur Enable Banking en lecture seule (`app/banque.py`, écran Ma banque ; la clé .pem reste dans data/, aucun appel de paiement), historique des cours par titre, relevés CSV (dossier Relevés/<id_compte>), scanner de frais, diversification, budget, simulateur Monte-Carlo, dividendes, rééquilibrage, fiscalité latente, bilan PDF, mode discret.
