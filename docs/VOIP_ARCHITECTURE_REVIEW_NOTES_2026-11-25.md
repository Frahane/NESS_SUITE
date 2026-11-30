# NESS Voice — revue et résolution des critiques indépendantes

Date : 2026-11-25  
Base : `NESS_SUITE_Drawer_Border_Refinement_2026-11-25.zip` avec le correctif du drawer confirmé sur Android par le propriétaire.  
Référence : analyse Grok xAI communiquée par le propriétaire.

Ce document distingue les éléments corrigés, les caractéristiques déjà présentes, les limites assumées et les travaux non certifiés. Il ne constitue pas une certification de sécurité ni un GO production.

## 1. Surface cryptographique locale — corrigée pour les nouvelles écritures

Avant cette passe, `voip.js` possédait un mécanisme Voice dédié qui persistait un `CryptoKey` AES-GCM, `vaultKey` et `privateBlob` dans IndexedDB, en parallèle de l'API `NessVault` de `static/js/ness-crypto.js`.

Les nouvelles identités Voice et les restaurations écrivent maintenant uniquement un `privateKeyEnvelope` chiffré via `NessVault.encryptJson`. Le JWK privé est déchiffré en mémoire pour valider l'identité, signer un challenge local et importer la clé opérationnelle P-256 comme `CryptoKey` non extractible pour la durée de la session. Cette clé opérationnelle n'est pas persistée comme champ IndexedDB.

Un lecteur AES-GCM historique demeure uniquement pour migrer les profils déjà créés avec l'ancien format. Il ne produit jamais de nouvelles écritures dans cet ancien format. La migration valide que la clé privée correspond à la clé publique, chiffre le JWK avec le NESS Vault puis remplace l'enregistrement IndexedDB par une écriture atomique. En cas d'échec avant le commit, l'ancien enregistrement reste la source de récupération. Les chemins de création et de restauration n'écrivent plus `vaultKey` ou `privateBlob`.

**Limite de sécurité à ne pas masquer :** le mode `device` par défaut du NESS Vault conserve le secret d'enveloppement dans le même profil de navigateur. Cela réduit l'exposition lors d'une inspection partielle, mais ne protège ni d'un XSS de même origine, ni d'un JavaScript malveillant exécuté dans l'origine, ni du vol complet du profil. Ce n'est pas du stockage matériel. L'UI de coffre avec phrase secrète n'est pas activée dans cette version; Voice échoue en mode fermé si le coffre existant est verrouillé par phrase secrète et ne doit pas créer un coffre de remplacement.

## 2. DOM/XSS dans `voip.js` — point ciblé corrigé

La revue source trouve zéro occurrence de `innerHTML`, `insertAdjacentHTML`, `outerHTML`, `document.write` ou `eval` dans `static/js/voip.js`. L'ancien affichage du montant de paiement qui utilisait `innerHTML` a été remplacé par `replaceChildren`, un nœud texte et `textContent` pour l'unité NCH. Le fallback de copie utilise une classe CSS, pas une injection de style inline.

C'est une propriété vérifiée du fichier `voip.js`; cela ne signifie pas que chaque fichier JavaScript ou chaque page de l'ensemble NESS SUITE a été certifié sans XSS. Le runtime partagé et toutes les dépendances de la page doivent rester dans le périmètre des audits suivants.

## 3. CSP et dépendances externes — resserrées pour `/voip`

La page Voice ne charge plus Google Fonts. Les piles typographiques sont locales/système. Les scripts, CSS et polices de `/voip` sont limités à `'self'`; le document Voice ne contient pas d'attribut `style` inline et ne charge pas de script tiers. Le CSP strict est appliqué par la route `/voip`.

**Périmètre :** les autres pages héritent encore de leur propre politique CSP historique. Cette correction n'affirme pas que la CSP de toute la Suite a été uniformisée ou auditée.

## 4. Codec et profil audio — critique de Grok partiellement déjà résolue

La version auditée possédait déjà un sélecteur à trois profils, pas un curseur continu :

- Economy : plafond demandé `maxBitrate` de 16 kbit/s.
- Balanced : plafond demandé de 32 kbit/s.
- Quality : plafond demandé de 64 kbit/s.

Opus est préféré lorsque le navigateur expose `setCodecPreferences`. Les plafonds sont demandés avec `RTCRtpSender.setParameters`; ils ne constituent pas une garantie du débit réellement négocié. La télémétrie de pertes peut demander une réduction à 24 ou 16 kbit/s. Un statut accessible annonce si le navigateur a accepté le plafond ou s'il utilise son contrôle natif. La prise en charge effective doit encore être vérifiée sur les navigateurs Android ciblés et des réseaux contraints réels. Aucun faux curseur n'a été ajouté.

## 5. Limitation de débit pré-authentification — ajoutée

Toutes les requêtes POST `/api/voip/*` passent maintenant par un garde avant l'authentification/signature et le traitement métier : 600 requêtes/minute par IP client de confiance et 12 000/minute par processus. Les limites plus strictes par route restent actives. La clé de rate limit utilise l'IP du pair; l'en-tête `X-Device-Id` contrôlé par le client n'est jamais utilisé pour ce plafond.

Le helper actuel est un compteur à fenêtre fixe en mémoire, pas un token bucket et pas une limite distribuée. Cette protection est adaptée à l'architecture mono-processus actuelle. Avant le multi-worker ou le multi-hôte, les buckets doivent être partagés (Redis ou équivalent) et la stratégie de confiance des proxys doit être réexaminée.

## 6. Architecture média et signalisation — pas de changement maximaliste

- Identité/signature : ECDSA P-256 classique.
- Média : WebRTC standard avec DTLS-SRTP entre endpoints; TURN peut relayer les paquets chiffrés sans terminer DTLS-SRTP.
- Signalisation : requêtes HTTP authentifiées et polling; pas de Flask-SocketIO/WebSocket dans cette version.
- Pas de transform média custom basé sur Insertable Streams.
- Pas de ML-KEM, ML-DSA ou autre PQC. Ne jamais commercialiser ce build comme quantum-resistant.
- Web Push est opt-in et best-effort. La notification ne transporte qu'une référence d'événement opaque; l'authentification et l'acceptation explicite restent dans l'application.

Ces choix sont explicitement documentés plutôt que remplacés par des composants plus complexes sans plan d'interopérabilité, analyse de sécurité et validation multi-navigateurs.

## 7. Gate commercial — conservé fermé

`_voip_purchase_binding_ready()` retourne littéralement `False`. Les variables d'environnement `NESS_VOIP_ENABLE_SALES` et `NESS_VOIP_PREPAID_REQUIRED` ne peuvent pas contourner ce verrou. La vente de minutes NCH reste interdite jusqu'à l'exécution des vecteurs xPub, la compatibilité réelle des endpoints PrivateNess, la réconciliation durable des paiements tardifs/reorgs, le modèle de sweep et les tests adversariaux Voice.

## 8. Éléments restant à certifier

- Migration d'une vraie identité legacy existante sur Android/Chrome, puis restauration de sa sauvegarde sur un second profil. Les tests actuels vérifient les contrats de code et le chiffrement partagé, mais ne constituent pas encore un test complet IndexedDB de migration sur appareil.
- Exécution BIP32 réelle des trois adresses de référence avec `bip_utils==2.9.3`.
- Tests HTTP en serveur Flask/Werkzeug et tests d'intégration signés.
- Négociation d'appel entre deux appareils Android sur réseaux distincts, y compris ICE/TURN, pertes, coupures et reprise.
- Vérification multi-worker des limites distribuées avant toute évolution d'architecture.
- Audit complet DOM-XSS et CSP de l'ensemble des pages, distinct de l'audit ciblé Voice.

## 9. Résultats de validation de cette passe

- Suite Python exécutée : 219 tests réussis, 64 sous-tests réussis, avec `tests/test_burn_download_quota.py` explicitement exclu car Werkzeug n'est pas installé dans cet environnement.
- Tests Node : chiffrement/déchiffrement du NESS Vault en mode device, rejet de métadonnées corrompues et refus de recréer un secret d'enveloppement manquant.
- Compilation Python et syntaxe JavaScript vérifiées.
- Le test AST confirme que le verrou d'achat Voice retourne littéralement `False`.
- Le test de rate-limit vérifie l'ordre pré-auth, la clé IP et l'absence d'utilisation de `X-Device-Id`.
- Aucun appel HTTP réel, aucun appel WebRTC Android-à-Android, aucune transaction PrivateNess réelle ni migration IndexedDB réelle sur l'appareil du propriétaire n'ont été exécutés dans cet environnement.

## 10. Follow-up phase — recovery transactions and browser transport smoke

A second remediation phase has now superseded the two relevant validation gaps above at the **browser-primitives** level, but not at the physical-device or full-server level. See `NESS_VOICE_IDENTITY_RECOVERY_HARDENING_2026-11-25.md` for implementation and precise limits.

- Legacy identity migration now uses an IndexedDB compare-and-swap transaction after decrypting and validating the legacy key pair; no last-write-wins overwrite is permitted.
- Restore now snapshots the prior primary identity and the target identity's contact set in an IndexedDB write transaction, uses a unique pending operation marker, rolls back only the exact operation when registration fails, and finalizes only after successful idempotent server registration.
- Actual Chromium/IndexedDB browser integration tests passed for migration races, shared-vault encryption round-trip, stale identity conflict, restore rollback, contact preservation and interrupted-restore marker finalization.
- A separate native Chromium peer-to-peer WebRTC smoke passed for Opus availability, a 16 kbit/s sender ceiling, DTLS connection, DataChannel delivery and inbound synthetic audio RTP.

The tests do **not** validate the full NESS signed-signaling flow, deployed STUN/TURN, Android hardware, Android-to-Android calls, or impaired networks. Those remain release acceptance gates. The commercial Voice purchase gate remains hard-locked.
