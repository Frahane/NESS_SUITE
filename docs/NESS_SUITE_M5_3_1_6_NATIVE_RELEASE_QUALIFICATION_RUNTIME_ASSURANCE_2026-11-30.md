# NESS SUITE — M5.3.1.6
## Native Release Qualification & Runtime Assurance

**Date : 30 novembre 2026**  
**Base : M5.3.1.5 — 302 fichiers**  
**Résultat de qualification dans l'environnement disponible : BLOCKED**

## 1. Objectif et décision de conception

M5.3.1.6 n'active aucun nouveau transport et ne déclare pas les notifications natives qualifiées. Il ajoute une porte de sortie de version fail-closed destinée à empêcher la signature ou la publication d'artefacts qui ne satisfont pas les prérequis explicites de compilation, de configuration, d'identité, de signature et de sécurité du dépôt.

Le processus est séparé en trois couches :

- **Source** : contrats statiques, séparation PushKit/notifications ordinaires, verrouillage Native WebRTC et intégrité du vérificateur de preuves.
- **Build** : origine HTTPS approuvée, dépôt Git propre et audité, toolchain, configuration Firebase, identifiants de signature et profil Apple.
- **Runtime** : appareils physiques et 39 scénarios de qualification documentés par des preuves locales, bornées et hachées.

La commande d'inspection ne compile ni ne signe. Une génération réelle exige l'option explicite `--build`; la commande reste bloquée dès qu'un prérequis de build manque.

## 2. Qualification Android

La porte Android vérifie :

- JDK 17 ou supérieur ;
- Gradle 8.13 ou supérieur ;
- Android SDK `android-36` et Build Tools 35.0.0 ou supérieurs, avec `aapt`, `apksigner` et `zipalign` ;
- un appareil physique Android 10 / API 29 connecté, non un émulateur ;
- une configuration `google-services.json` non ambiguë correspondant exactement au package de production ;
- un keystore présent par chemin absolu et des variables de signature disponibles ;
- une empreinte SHA-256 de certificat approuvée, fournie par `NESS_ANDROID_SIGNING_CERT_SHA256`.

Après build explicite, le vérificateur exige les deux artefacts attendus (APK et AAB), vérifie la signature APK, l'alignement, le package déclaré, les métadonnées Gradle de sortie, la signature AAB et la correspondance du certificat des deux artefacts avec l'empreinte approuvée. Un artefact simplement généré n'est pas réputé qualifié.

## 3. Qualification iOS

La porte iOS exige un hôte macOS avec Xcode et SDK `iphoneos`, une identité Apple Distribution vérifiable, un profil de distribution installé qui corresponde exactement au nom/UUID configuré, au Bundle ID et au Team ID, qui contienne `aps-environment=production`, `get-task-allow=false` et qui ne soit pas expiré.

La recherche de profil prend en charge le chemin Xcode 16 :

`~/Library/Developer/Xcode/UserData/Provisioning Profiles`

puis le chemin historique :

`~/Library/MobileDevice/Provisioning Profiles`

Un appareil iOS physique disponible sous iOS 15 ou supérieur est requis. Après build explicite, le contrôle IPA vérifie le Bundle ID, la signature stricte, l'autorité Apple Distribution, le Team ID, les entitlements de production APNs, `application-identifier`, `get-task-allow=false` et le profil embarqué.

## 4. Origine de production et secrets

Le build exige une origine serveur canonique HTTPS sans chemin, identifiants, query ni fragment, un identifiant applicatif de production explicite et un indicateur d'approbation opérateur. Les secrets ne sont jamais reproduits dans les rapports. Les rapports ne contiennent que des booléens, des versions d'outils, des empreintes d'artefacts et des codes de contrôle.

Les fichiers générés par `render-config.mjs` sont écrits avec des permissions restrictives. Les fichiers secrets/configurations natives générées restent exclus par `.gitignore`. Le digest de certificat Android est une empreinte publique de certificat, pas un mot de passe.

## 5. Matrice d'essais physiques — 39 scénarios obligatoires

Le modèle se trouve dans :

`native/docs/qualification/M5_3_1_6_DEVICE_RUNTIME_MATRIX_TEMPLATE.json`

Il exige 39 scénarios :

- 17 scénarios Android 10 / API 29 couvrant les six consentements, l'installation et l'association, les permissions, réception premier plan/arrière-plan, reprise, renouvellement token, réseau interrompu, retrait de consentement concurrent, dissociation, sémantique des accusés, anti-rejeu et expiration ;
- 2 scénarios Android 13+ pour l'autorisation de notification accordée et refusée ;
- 16 scénarios iOS 15+ couvrant les six consentements, association, enregistrement APNs, alertes premier plan/arrière-plan, renouvellement, réseau, retrait de consentement, dissociation, accusés et isolement PushKit/Voice ;
- 4 scénarios transversaux d'isolation des services, régression financière, verrouillage Native WebRTC et hygiène Git.

Chaque scénario obligatoire au statut PASS référence un fichier unique `evidence/*.md` ou `evidence/*.json` dans le dossier de la matrice et un SHA-256. Le validateur exige que le fichier soit présent, régulier, non symbolique, compris entre 1 octet et 2 Mio, confiné au dossier de matrice après résolution réelle du chemin et exempt des champs d'identité/token interdits et de marqueurs de clés privées ou d'Authorization Bearer.

Le hash garantit l'intégrité du fichier depuis son établissement, pas la véracité du fait observé ni l'identité de l'opérateur. Une revue humaine indépendante demeure obligatoire. Aucune donnée sensible (UDID, numéro de série, portefeuille, token push ou payload privé brut) ne doit être copiée dans le dossier de preuve.

## 6. Audit Git et limites de `.gitignore`

L'outil `scripts/native_suite_repo_audit.py` a été renforcé pour examiner les chemins et contenus actuellement suivis par l'index Git, les règles `git check-ignore`, ainsi que la propreté du worktree avec les fichiers non suivis. Un build de release est bloqué si l'audit est indisponible, si des secrets ou artefacts sensibles sont suivis, ou si le worktree n'est pas propre.

Cet audit ne scanne pas l'historique Git (`history_scanned=false`). Une clé publiée antérieurement doit être révoquée/rotée ; la retirer du dernier commit ou l'ignorer par `.gitignore` ne neutralise pas son exposition passée. L'archive de source ne contient pas le répertoire `.git` du dépôt de l'utilisateur : un contrôle exécuté sur une extraction d'archive est donc bloqué, à juste titre.

## 7. Commandes d'exploitation

Depuis `native/` :

```bash
npm test
npm run qualify:release
npm run qualify:release:android
npm run qualify:release:ios
npm run qualify:device-matrix -- /path/to/completed-device-matrix.json
```

Quand — et seulement quand — le poste de build est correctement préparé, les commandes de production passent par le qualificateur :

```bash
npm run build:android:release
npm run build:ios:release
```

Le rapport d'inspection est écrit dans :

`native/docs/qualification/NESS_SUITE_M5_3_1_6_RUNTIME_QUALIFICATION_2026-11-30.json`

Le vérificateur d'appareils est disponible séparément :

```bash
node ./scripts/validate-device-qualification.mjs /path/to/completed-device-matrix.json
```

## 8. Résultats exécutés dans cet environnement

| Contrôle | Résultat |
|---|---:|
| Tests Node.js natifs et transversaux | **98 réussis, 0 échec** |
| Tests Python exécutables | **340 réussis, 2 ignorés** |
| Sous-tests Python | **79 réussis** |
| Syntaxe des trois scripts JavaScript de qualification | Réussie |
| Compilation syntaxique Python de l'auditeur Git | Réussie |
| Contrats source Android/iOS, séparation PushKit, verrou Native WebRTC | PASS |
| Contrat d'épinglage certificat Android APK/AAB | PASS |
| Vérification source du chemin provisioning Xcode 16 et du device iOS | PASS |
| Vérification source intégrité des preuves | PASS |
| Préflight de matrice | BLOCKED, 0/39 scénarios exécutés |
| Qualification de build et runtime | BLOCKED |

Le module `tests/test_burn_download_quota.py` reste non collectable dans cet environnement à cause de l'absence de `werkzeug.test`. Les 340 tests représentent la suite effectivement exécutée en excluant ce module, et ne doivent pas être décrits comme l'exécution complète de tous les tests du dépôt.

## 9. Blocages réels constatés

- Origine HTTPS de production et approbation opérateur absentes.
- Métadonnées `.git` non incluses dans l'archive de travail ; l'audit Git release ne peut donc pas établir un index propre.
- Gradle absent.
- Android SDK API 36 et Build Tools requis absents.
- Appareil physique Android 10 non connecté.
- `google-services.json` de production absent.
- Keystore et paramètres de signature absents.
- Hôte Linux : Xcode, SDK iOS, identité Apple Distribution et profil de provisioning non vérifiables.
- Aucun iPhone physique disponible.
- 39 scénarios matériels encore NOT_RUN ; aucune preuve physique recevable n'a été fournie.

En conséquence, aucun APK, AAB ou IPA de production n'a été généré, signé ou qualifié dans cette livraison. Aucune communication FCM/APNs réelle ni aucun affichage sur appareil n'a été prétendu.

## 10. Préservation et portée

Comparaison avec M5.3.1.5 : aucun fichier initial supprimé. Les modifications sont limitées aux scripts de qualification, au préflight de signature Android, à la génération de configuration avec permissions restrictives, aux tests, à l'auditeur Git, au README et aux rapports/documentations de qualification.

Les fichiers financiers `nch_xpub.py`, `payment_intents.py`, `payment_security.py` sont inchangés. Le verrou `nativeWebRTCMedia=false` et le refus serveur `engine=native → HTTP 403` restent obligatoires. PushKit reste réservé à NESS Voice.

**Décision : M5.3.1.6 est livré comme outillage de qualification et portes de sécurité source. La qualification de release reste BLOCKED jusqu'à exécution des contrôles de build et des 39 scénarios sur les équipements et environnements réels requis.**
