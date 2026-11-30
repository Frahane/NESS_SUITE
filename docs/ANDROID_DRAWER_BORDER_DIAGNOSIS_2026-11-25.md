# NESS Suite — diagnostic des artefacts graphiques du drawer Android

Date : 2026-11-25  
Base : `NESS_SUITE_Menu_Paint_Hardening_2026-11-25`  
Patch reçu : `NESS_SUITE_drawer_border_fix.zip`

## 1. Ce que les essais établissent

Le script de diagnostic fourni propose des facteurs indépendants. L'utilisateur a confirmé avoir retiré le facteur précédent avant d'activer le suivant et a rapporté que les facteurs suivants font disparaître l'artefact :

- **B** : suppression de la largeur de toutes les bordures du drawer ;
- **K** : suppression de la largeur des bordures des liens, boutons et badges du drawer ;
- **R** : suppression de tous les rayons de bordure du drawer.

Ces observations localisent le déclencheur dans le traitement visuel des contrôles décorés du drawer. Elles ne démontrent pas à elles seules un défaut précis de Chromium, du pilote GPU ou du matériel. Le diagnostic ne doit pas attribuer le défaut à Mali/Chrome sans un rapport appareil complet et une reproduction contrôlée.

Le facteur **K** est l'intervention la plus ciblée parmi celles confirmées. Il laisse en place les tuiles d'icônes et le cadre extérieur du drawer. La correction de production retire donc les bordures des liens, du bouton de thème, des boutons d'outils et des badges uniquement. Les coins arrondis sont conservés. La séparation visuelle repose sur des teintes de fond plutôt que sur des hairlines.

## 2. Correction intégrée

- `html .suite-drawer .suite-link`
- `html .suite-drawer .suite-drawer-theme`
- `html .suite-drawer .ness-suite-tools button`
- `html .suite-drawer .suite-badge`

Ces contrôles reçoivent `border: 0` avec une spécificité suffisante pour survivre aux règles partagées chargées ensuite dans le document.

Les `outline` de `:focus-visible` restent présents : la suppression des bordures décoratives ne supprime pas l'indicateur de focus clavier/accessibilité.

Les tuiles `.suite-icon-tile`, la bordure extérieure du drawer et les rayons des contrôles sont conservés.

Les backgrounds `--suite-control-bg` et `--plan-bg-hover` préservent la hiérarchie visuelle dans les thèmes sombre et clair.

Les paddings sont compensés pour conserver les dimensions des contrôles. Une règle mobile dédiée maintient notamment l'ancienne géométrie compacte des liens sous 520 px : l'ancien padding mobile était inférieur de 1 px à la règle desktop.

Tous les templates chargent `suite-nav.css?v=8` afin de ne pas réutiliser l'ancien CSS en cache.

## 3. Défaut relevé dans le script de diagnostic reçu

Le facteur **I** est étiqueté « bordures des tuiles d'icônes », mais son sélecteur initial cible `.suite-nav-icon` (le SVG), alors que la bordure est portée par son parent `.suite-icon-tile`.

Le script original ne permet donc pas de tirer de conclusion valide à partir du facteur I. Une copie corrigée est conservée dans `docs/diagnostics/ness-diag.js`, avec `.suite-icon-tile` comme cible. La version reçue est conservée à côté sous `ness-diag-original.js` pour traçabilité.

Le script de diagnostic est documentaire et temporaire : il n'est chargé par aucun template, n'est pas placé sous `static/` et ne fait pas partie du runtime de production.

## 4. Portée et limites

Les observations B/K/R sont des résultats d'essais manuels sur le téléphone de l'utilisateur. Les tests automatisés vérifient le contrat CSS, le versionnement des ressources et la présence des correctifs ; ils ne reproduisent pas le pilote graphique du téléphone.

Le mécanisme interne du défaut (moteur de composition, pilote, rasterisation ou interaction CSS plus spécifique) demeure non identifié. La correction réduit le déclencheur observé sans affirmer une cause interne non prouvée.

## 5. Vérification du ZIP reçu

Le ZIP reçu contient un delta de correction, pas un monolithe complet. Son intégrité ZIP a été vérifiée localement (`unzip -t`) : tous les membres passent, EOCD présent, aucun membre corrompu.

La fusion a été faite sur la base Home/Console/Menu Paint la plus récente, sans remplacer les fichiers non fournis dans le delta.
