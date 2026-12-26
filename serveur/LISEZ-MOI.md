# Braquet sur le Dell, en conteneurs

Trois conteneurs : `tailscale` (adresse HTTPS privée), `braquet` (l'app), `synchro` (banques à 7 h 30 et 19 h 30).
Aucun port n'est publié : seuls les appareils de ton réseau Tailscale ouvrent l'app.

## 1. Le Dell
1. Sauvegarde ce qu'il contient : l'installation efface le disque.
2. Télécharge l'image « netinst » 64 bits (amd64) de Debian 13 sur https://www.debian.org/download et écris-la sur une clé USB (balenaEtcher ou Rufus). La clé est effacée aussi.
3. Allume le Dell en tapotant F2. Dans le BIOS : démarrage en UEFI, SATA Operation sur AHCI, Secure Boot désactivé (réglages conseillés par Dell pour Linux). Si l'option existe, règle « AC Recovery » sur « Power On » pour qu'il redémarre après une coupure.
4. Redémarre en tapotant F12 et choisis la clé USB. Branche le câble Ethernet.
5. Dans l'installateur : nom de machine `dell`, mot de passe root laissé vide (ton utilisateur aura alors `sudo`), « Assisté - utiliser un disque entier », sans LVM chiffré (voir « Sécurité »). Aux logiciels, décoche les bureaux, coche « serveur SSH » et « utilitaires usuels du système ».
6. Au redémarrage, retire la clé, connecte-toi et note l'adresse donnée par `hostname -I`. Depuis ton PC : `ssh <utilisateur>@<adresse>`.
7. Installe Docker Engine et Compose : https://docs.docker.com/engine/install/debian/

## 2. Sécurité, avant de copier tes données
1. **SSH par clé :** depuis ton PC, `ssh-keygen -t ed25519`, puis ajoute la clé publique à `~/.ssh/authorized_keys` sur le Dell. Teste une nouvelle connexion, puis seulement après mets `PasswordAuthentication no` et `PermitRootLogin no` dans `/etc/ssh/sshd_config.d/braquet.conf` et recharge SSH.
2. **Mises à jour de sécurité :** `sudo apt install unattended-upgrades`, puis `sudo dpkg-reconfigure unattended-upgrades`. Docker et les images se mettent à jour à part.
3. **Données chiffrées :** un volume LUKS monté sur `/srv/braquet`, déverrouillé au démarrage par la puce TPM (`systemd-cryptenroll`), avec une phrase de secours gardée hors du Dell. À faire ensemble, après avoir vérifié la puce avec `systemd-cryptenroll --tpm2-device=list`. Ne mets aucune donnée avant.
   Ce que ça protège : un disque retiré, revendu ou volé seul. Pas le vol du Dell entier, qui sait se déverrouiller lui-même.
   Pour couvrir ce cas, il faut une phrase à saisir à chaque démarrage, donc pas de reprise automatique après une coupure.
4. **Tailscale :** double authentification sur le compte qui sert à t'y connecter, validation des nouveaux appareils activée, Funnel désactivé.
5. **Docker :** ne jamais ajouter de `ports:` au fichier Compose.

## 3. Le code
Clone le dépôt dans `/srv/braquet/app`, sur la même version que ton PC (une base récente ne doit pas être ouverte par un code plus ancien). Puis, dans `serveur/` :
`cp env.exemple .env && chmod 600 .env`. Mets dans `UID_GID` le résultat de `id -u` et `id -g`.

## 4. Tes données
1. Sur le PC actuel, ferme Braquet et lance `demarrage-auto.bat retirer` : une seule instance doit synchroniser.
2. Prépare une copie : `python serveur\preparer_data.py data C:\braquet-data-serveur`.
   Elle contient la base, les réglages, la clé Enable Banking (`.pem`), le classeur et les relevés.
3. Copie-la en SSH (`scp -r`) vers `/srv/braquet/data`, puis `chmod -R go= /srv/braquet/data`.
4. Garde l'original sur le PC jusqu'à ce que tout soit vérifié. Efface ensuite la copie intermédiaire.

## 5. Démarrage
1. Dans la console Tailscale, crée une clé d'authentification à usage unique et mets-la dans `.env`.
2. `docker compose up -d --build`, puis `docker compose ps` : `braquet` doit être « healthy ».
3. Dans la console Tailscale, désactive l'expiration de clé pour cette machine, sinon elle finira par se déconnecter.
4. Vide `TS_AUTHKEY` dans `.env`.
5. Sur l'iPhone, ouvre `https://braquet-serveur.<ton-réseau>.ts.net` et ajoute-la à l'écran d'accueil.
6. Lance une synchro depuis l'app et compare les totaux avec l'ancien PC.

## 6. Sauvegardes chiffrées
1. Sur ton PC, installe `age` et lance `age-keygen -o braquet-cle.txt`. Garde ce fichier hors du Dell, en deux endroits : sans lui, aucune restauration.
2. Sur le Dell, `sudo apt install age`, puis avec `crontab -e` (utilisateur membre du groupe docker) :
   `0 3 * * * /srv/braquet/app/serveur/sauvegarde.sh /srv/braquet/data /srv/braquet/sauvegardes age1...` (ta clé publique).
3. L'app s'arrête quelques secondes et 14 archives sont gardées. Copie-les régulièrement sur un autre appareil.
4. Teste une restauration dès le début, sur ton PC : `age -d -i braquet-cle.txt archive.tar.gz.age > archive.tar.gz`, puis décompresse et vérifie que `patrimoine.duckdb` est là.

## À savoir
- La banque redemande ton accord périodiquement (180 jours au plus). Ça se fait depuis l'iPhone.
- Deux synchros par jour : les accès sans ta présence sont limités par la réglementation à quatre par jour.
- Un classeur Excel modifié se redépose depuis l'écran Import ; le chemin Windows ne sert plus.
- L'écran « Sur ton téléphone » dira que Tailscale n'est pas installé : il tourne dans un autre conteneur, c'est sans effet.
- Suivi : `docker compose logs synchro`. Mise à jour : `git pull && docker compose up -d --build`.
