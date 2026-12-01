# Protocole d'échanges entre le client et le serveur

**Version du protocole :** 2 — **Révision :** 2.1 (voir le paragraphe "Historique des révisions")

Dans cette section sont décrits les messages échangés entre les clients et le serveur.

## Préambule au protocole d’échanges

Cette section décrit le protocole utilisé pour les échanges de messages entre les clients et le serveur multijoueur. Elle précise les rôles des différents acteurs, les transports réseau utilisés, la structure générale des messages, les principes de validation, ainsi que les niveaux d’accès appliqués aux clients par le serveur.

L’objectif de ce protocole est de fournir un cadre d’échange clair, extensible et prévisible pour les opérations suivantes :

- découverte automatique des serveurs disponibles sur le réseau local ;
- établissement d’une communication entre un client et un serveur ;
- authentification et élévation progressive des droits d’accès ;
- gestion des utilisateurs, des groupes et des parties ;
- transmission des événements de jeu ;
- notification des changements d’état aux clients concernés ;
- administration du serveur.

### Définitions

Les termes suivants sont utilisés dans la suite de cette section.

#### Utilisateur

Un **utilisateur** (ou compte utilisateur) est une entité persistante sur le serveur, définie par un identifiant unique, un nom d'utilisateur et un mot de passe. L'utilisateur permet, après authentification, d'accéder au serveur avec un certain niveau de droits (PLAYER, GROUP_ADMIN, ADMIN).

Un utilisateur ne possède pas d'objet **Joueur** qui lui serait propre. Le serveur conserve en revanche, pour chaque utilisateur, la liste des identifiants de ses joueurs actifs (`players_id`), c'est-à-dire des objets **Joueur** créés lors d'une session où il était authentifié et associés à une partie non terminée (ou à aucune partie, s'ils sont en attente d'affectation). Ces joueurs sont automatiquement rattachés à la session lors de l'authentification.

#### Joueur

Un **joueur** est l'entité qui participe effectivement à une partie de jeu ou qui l'observe. Alors que l'utilisateur gère l'accès et les permissions, le joueur porte les attributs liés au jeu (nom, score, état dans la partie, etc.). 

Un client peut posséder plusieurs objets **Joueur** au cours d'une même session (par exemple pour permettre à plusieurs participants de jouer sur le même ordinateur). Cependant, un seul joueur est considéré à un instant donné comme le **joueur par défaut actif** de la session.

Un objet **Joueur** ne peut participer qu'à une seule partie, en tant que joueur ou en tant qu'observateur. Un utilisateur peut néanmoins participer à plusieurs parties simultanément, en tant que joueur comme en tant qu'observateur : chaque participation nécessite la création d'un objet **Joueur** distinct, chacun rattaché au compte utilisateur au travers de la liste `players_id`.

Dans cette version du protocole, un client doit obligatoirement disposer d'un objet **Joueur** dans sa session pour rejoindre une partie :
- Un joueur est créé explicitement via une requête dédiée (`PLAYER_CREATE`), que le client soit authentifié ou non. Le dernier joueur créé avec l'option "par défaut" devient le joueur de référence pour les actions suivantes.
- Si le client est authentifié, l'identifiant du joueur créé est automatiquement ajouté à la liste `players_id` de l'utilisateur.
- Lors de l'authentification, les joueurs actifs de l'utilisateur (liste `players_id`) sont rattachés à la session.

Règle de résolution du joueur de référence :
- si une requête accepte un `player_id` mais qu'aucun identifiant n'est fourni, le serveur utilise le joueur par défaut actif de la session ;
- si aucun joueur par défaut actif n'est disponible, la requête échoue avec `PLAYER_NOT_FOUND` ;
- l'authentification utilisateur rattache les joueurs actifs de l'utilisateur sans supprimer les autres joueurs de la session et sans modifier le joueur par défaut actif ; si la session n'a pas encore de joueur par défaut actif, le premier joueur rattaché le devient ;
- la déconnexion utilisateur détache de la session les joueurs figurant dans la liste `players_id` de l'utilisateur (ils restent dans cette liste et seront de nouveau rattachés lors d'une prochaine authentification) ; si le joueur par défaut actif en faisait partie, la session reste sans joueur par défaut actif jusqu'à la création ou la désignation explicite d'un nouveau joueur.

#### Client

Un **client** est une application qui se connecte à un serveur multijoueur afin de consulter les informations disponibles, rejoindre ou observer une partie, jouer, administrer un groupe de parties ou administrer le serveur.

Un client peut représenter différents types d’utilisateurs selon son niveau d’accès courant : visiteur non authentifié, utilisateur connecté, joueur, administrateur de groupe ou administrateur serveur.

Du point de vue du protocole, un client est identifié par sa connexion réseau active et par le niveau d’accès que le serveur lui a attribué. Ce niveau d’accès peut évoluer au cours de la session.

#### Serveur

Le **serveur** est l’application qui reçoit les messages des clients, valide leur contenu, contrôle les droits d’accès, exécute les actions demandées et retourne les réponses appropriées.

Il est responsable notamment de :

- l’écoute des connexions entrantes ;
- la réponse aux requêtes de découverte réseau ;
- la validation syntaxique et sémantique des messages reçus ;
- l’authentification des clients ;
- l’attribution et la conservation temporaire des niveaux d’accès ;
- la gestion des objets multijoueur : utilisateurs, groupes et parties ;
- l’envoi de réponses aux requêtes ;
- l’envoi éventuel de notifications spontanées aux clients connectés.

#### Protocole

Le **protocole** désigne l’ensemble des règles qui définissent la manière dont les clients et le serveur échangent des messages.

Il précise notamment :

- les transports réseau utilisés ;
- les formats de sérialisation acceptés ;
- la structure commune des messages ;
- les types de messages disponibles ;
- les champs obligatoires et optionnels ;
- les règles de validation ;
- les niveaux d’accès nécessaires pour utiliser chaque requête ;
- le comportement attendu du serveur en cas de succès ou d’erreur.

#### Transport

Le **transport** désigne le mécanisme réseau utilisé pour transmettre un message entre un client et le serveur.

Deux transports sont utilisés :

- **UDP**, uniquement pour les échanges de découverte réseau ;
- **TCP**, pour les communications principales entre les clients et le serveur.

UDP est utilisé pour les messages courts de découverte, car il permet l’envoi multicast sur le réseau local. Les messages UDP sont autonomes : chaque datagramme correspond à un message complet.

TCP est utilisé pour les échanges de jeu et de contrôle, car il fournit une connexion fiable, ordonnée et adaptée à des échanges suivis entre un client et le serveur. Comme TCP transporte un flux d’octets et non des messages distincts, chaque message TCP est précédé d’un en-tête indiquant la longueur du contenu transmis.

#### Message

Un **message** est une unité logique d’information échangée entre un client et le serveur.

Chaque message possède un type qui indique sa nature ou l’action demandée. Selon le transport et le type d’échange, un message peut être :

- une requête envoyée par un client ;
- une réponse envoyée par le serveur à la suite d’une requête ;
- une notification envoyée spontanément par le serveur ;
- un message de découverte envoyé en UDP ;
- une réponse de découverte envoyée en UDP.

Les messages sont sérialisés soit en JSON encodé en UTF-8, soit en [MessagePack](https://msgpack.org/index.html). Le format MessagePack est privilégié pour les messages de jeu et obligatoire pour les notifications de jeu pour des raisons de performance.

Quand un message est sérialisé en MessagePack, il conserve exactement le même schéma logique que sa version JSON : mêmes noms de champs, mêmes niveaux d'imbrication et mêmes contraintes sémantiques. La différence porte uniquement sur l'encodage binaire des données à la transmission.

#### Requête

Une **requête** est un message envoyé par un client au serveur pour demander une action ou une information.

Exemples de requêtes :

- rechercher les serveurs disponibles ;
- s’authentifier auprès du serveur ;
- créer ou lister les joueurs de la session ;
- créer une partie ;
- rejoindre ou observer une partie ;
- transmettre une action de jeu ;
- demander la liste des parties disponibles ;
- modifier une configuration ;
- administrer un utilisateur, un groupe ou le serveur.

Chaque requête est associée à un niveau d’accès minimal. Le serveur doit vérifier que le client dispose du niveau requis avant d’exécuter l’action demandée.

#### Réponse

Une **réponse** est un message envoyé par le serveur à un client en réaction à une requête.

Une réponse indique si la requête a réussi ou échoué. Elle peut contenir :

- des données demandées par le client ;
- une confirmation d’exécution ;
- un message d’erreur ;
- un code d’erreur ;
- des informations complémentaires permettant au client de comprendre ou corriger la requête.

Sauf indication contraire, toute requête TCP valide doit produire une réponse explicite du serveur.

#### Notification

Une **notification** est un message envoyé par le serveur à un ou plusieurs clients sans requête immédiate de leur part.

Elle sert à informer les clients d’un événement ou d’un changement d’état pertinent, par exemple :

- un joueur a rejoint ou quitté une partie ;
- une partie a démarré, été mise en pause, reprise ou terminée ;
- l’état d’une partie a changé ;
- un administrateur a modifié une configuration ;
- le serveur va s’arrêter ;
- un événement de jeu doit être diffusé aux participants.

Une notification ne nécessite pas nécessairement de réponse de la part du client, sauf si le type de notification le précise explicitement.

#### Session client

Une **session client** correspond à la période pendant laquelle un client est connecté au serveur.

Pendant cette session, le serveur conserve les informations nécessaires au suivi du client, notamment :

- son niveau d’accès courant ;
- son éventuel utilisateur authentifié ;
- la liste des objets **Joueur** créés ou récupérés durant la session ;
- l'objet **Joueur par défaut** (utilisé automatiquement si aucun identifiant n'est précisé) ;
- les parties qu’il a rejointes ;
- les groupes auxquels il est abonné ;
- les groupes ou ressources auxquels il a accès ;
- les droits particuliers liés à son rôle.

Ces informations sont temporaires et sont réinitialisées lors de la déconnexion du client.

### Principes généraux des échanges

Les échanges suivent les principes suivants.

#### Séparation entre découverte et communication principale

La découverte réseau utilise UDP afin de permettre à un client de rechercher automatiquement les serveurs disponibles sur le réseau local.

Une fois un serveur découvert, les échanges principaux se font en TCP. Le client utilise alors les informations fournies dans la réponse de découverte pour établir une connexion avec le serveur.

#### Communication principalement initiée par le client

La plupart des échanges sont initiés par le client sous forme de requêtes. Le serveur valide la requête, vérifie les droits du client, exécute l’action si elle est autorisée, puis retourne une réponse.

Le schéma général est donc :
```plain text
Client → Serveur : requête
Serveur → Client : réponse
```
#### Notifications initiées par le serveur

Le serveur peut également envoyer des messages sans requête immédiate du client lorsqu’un événement doit être porté à sa connaissance.

Le schéma est alors :
```plain text
Serveur → Client : notification
```
Ces notifications permettent de maintenir les clients synchronisés avec l’état du serveur et des parties auxquelles ils participent ou qu’ils observent.

#### Validation systématique des messages

Tout message reçu doit être validé avant traitement.

La validation porte notamment sur :

- le format du message ;
- la présence des champs obligatoires ;
- le type des valeurs reçues ;
- les valeurs autorisées ;
- la version du protocole ;
- la cohérence du contenu ;
- le niveau d’accès du client ;
- l’existence des ressources référencées ;
- l’état courant des objets concernés.

Un message invalide ne doit pas provoquer l’arrêt du serveur. Il doit donner lieu à une réponse d’erreur lorsque le transport et le contexte le permettent.

#### Robustesse et compatibilité

Les champs inconnus peuvent être ignorés lorsque cela ne compromet pas la sécurité ni la cohérence du traitement. Cette règle permet de faciliter l’évolution du protocole.

En revanche, l’absence d’un champ obligatoire, une valeur de type incorrect ou une valeur explicitement interdite rendent le message invalide.

Chaque message contient une information de version permettant de distinguer les évolutions futures du protocole.

### Transports et formats de sérialisation

Le protocole utilise deux transports réseau et deux formats principaux de sérialisation.

#### Messages UDP

Les messages UDP sont utilisés uniquement pour la découverte réseau.

Ils sont sérialisés en JSON encodé en UTF-8. Chaque datagramme UDP contient exactement un message logique complet.

Les messages UDP ne sont pas précédés d’un en-tête de longueur, car UDP conserve naturellement les frontières des datagrammes.

Familles de messages UDP :

- requête de découverte ;
- réponse de découverte.

#### Messages TCP

Les messages TCP sont utilisés pour toutes les communications principales entre les clients et le serveur.

Ils peuvent être sérialisés selon deux formats :

- JSON encodé en UTF-8, pour les messages de contrôle, de configuration, d’administration et de gestion ;
- MessagePack, pour les données de jeu ou les états de jeu lorsque le format binaire est préférable.

Chaque message TCP est précédé d’un en-tête de 4 octets indiquant la taille du contenu en octets, encodée en **big-endian**.
```plain text
[longueur sur 4 octets][contenu JSON ou MessagePack]
```
Cet en-tête est nécessaire car TCP transporte un flux continu d’octets et ne conserve pas les frontières entre les messages applicatifs.

La longueur indiquée correspond à la taille en octets du contenu après sérialisation, qu'il s'agisse de JSON ou de MessagePack.

### Structure générale des messages

Sauf indication contraire, les messages applicatifs utilisent une structure commune.

Pour les messages JSON :
```json
{
  "type": "EVENT_TYPE",
  "version": 2,
  "request_id": "req_12345",
  "payload": {}
}
```
#### Champ `type`

Le champ `type` identifie la nature du message.

Il permet au destinataire de déterminer le traitement à appliquer. Sa valeur doit appartenir à la liste des types reconnus par le protocole.

#### Champ `version`

Le champ `version` indique la version majeure du protocole utilisée pour le message.

Dans cette version du protocole, la valeur attendue est `2`, quelle que soit la révision du protocole (voir le paragraphe "Versionnement et extensibilité"). Un message dont le champ `version` ne vaut pas `2` est refusé (code d'erreur `UNSUPPORTED_VERSION` pour une requête TCP, message ignoré pour une requête de découverte).

#### Champ `payload`

Le champ `payload` contient les données spécifiques au message.

Sa structure dépend du type de message. Il peut être vide lorsque le type de message ne nécessite aucune donnée complémentaire.

#### Champ `request_id`

Le champ `request_id` est un identifiant de corrélation optionnel utilisé pour les requêtes TCP et les réponses associées.

Lorsqu'un client l'envoie dans une requête TCP, le serveur doit le recopier à l'identique dans la réponse correspondante. Ce champ permet de faire correspondre une réponse à sa requête d'origine lorsque plusieurs requêtes peuvent être en cours de traitement ou lorsque des notifications peuvent s'intercaler dans le flux.

Si une connexion n'exécute qu'une seule requête à la fois, `request_id` peut être omis. Il est recommandé dès que le client peut envoyer plusieurs requêtes sans attendre la réponse précédente.

### Niveaux d’accès des clients

Le serveur associe à chaque client connecté un niveau d’accès courant. Ce niveau détermine les requêtes que le client est autorisé à utiliser.

Chaque client commence avec le niveau d’accès le plus faible. Il peut ensuite obtenir un niveau supérieur en réussissant les opérations d’authentification ou d’autorisation prévues par le protocole.

Les niveaux d’accès sont hiérarchiques : un client disposant d’un niveau donné peut utiliser les requêtes de ce niveau ainsi que celles des niveaux inférieurs.

Les niveaux d’accès sont les suivants.

#### `OPEN`

Accès ouvert, sans authentification.

Ce niveau permet uniquement les opérations publiques, par exemple :

- découvrir un serveur ;
- consulter certaines informations publiques ;
- commencer une procédure d’authentification ;
- accéder aux informations explicitement exposées sans restriction.

Tout client dispose de ce niveau par défaut.

#### `BASE`

Accès de base au serveur.

Ce niveau est accordé lorsqu’un client a satisfait aux conditions générales d’accès au serveur, par exemple la présentation du mot de passe du serveur si celui-ci est requis.

Si aucun mot de passe serveur n’est configuré, ce niveau peut être considéré comme équivalent au niveau `OPEN`.

#### `PLAYER`

Accès réservé aux joueurs authentifiés.

Ce niveau permet au client d’agir en tant que joueur identifié. Il peut notamment permettre de :

- rejoindre une partie en tant que joueur ;
- quitter une partie ;
- effectuer des actions de jeu ;
- accéder aux informations liées à ses propres parties ;
- recevoir les notifications associées à ses parties.

#### `GROUP_ADMIN`

Accès réservé aux administrateurs de groupes.

Ce niveau permet d’effectuer des opérations d’administration limitées aux groupes pour lesquels le client dispose des droits nécessaires.

Il peut notamment permettre de :

- créer, modifier ou supprimer des parties dans un groupe administré ;
- gérer certains paramètres de groupe ;
- consulter des informations d’administration limitées au périmètre autorisé.

Ce niveau n’implique pas un accès complet à l’administration du serveur.

#### `ADMIN`

Accès administrateur serveur.

Ce niveau donne accès aux opérations d’administration globale du serveur.

Il peut notamment permettre de :

- gérer les utilisateurs ;
- gérer tous les groupes et toutes les parties ;
- modifier la configuration serveur ;
- déclencher une sauvegarde ou un rechargement persistant ;
- consulter des informations globales d’état ;
- arrêter proprement le serveur.

### Attribution et conservation des niveaux d’accès

Le niveau d’accès est attribué par le serveur à chaque client connecté.

Au début d’une session, le client est au niveau `OPEN`. Son niveau peut ensuite évoluer à la suite de requêtes réussies, par exemple :

- validation du mot de passe serveur ;
- authentification d’un utilisateur ;
- vérification du rôle d’un utilisateur ;
- validation de droits d’administration sur un groupe ;
- authentification comme administrateur serveur.

Le niveau d’accès courant est conservé jusqu’à l’un des événements suivants :

- déconnexion du client ;
- expiration ou invalidation de la session ;
- requête explicite de déconnexion ou de changement d’identité ;
- révocation des droits ;
- arrêt du serveur.

La persistance du serveur ne mémorise pas le niveau d’accès courant des clients. Lorsqu’un client se reconnecte, il commence une nouvelle session au niveau `OPEN`. Lorsque la persistance est activée, les changements de configuration effectués via `SERVER_CONFIG_SET` sont également sauvegardés et restaurés, notamment le nom du serveur, les règles d’accès, la visibilité et le hash du mot de passe serveur.

La participation d’un joueur à une partie dépend de sa nature. Un joueur invité, créé par `PLAYER_CREATE`, n’existe que pour sa session : il quitte ses parties à la fermeture de la connexion. Le joueur d’un compte utilisateur reste dans ses parties à la fermeture de la connexion, même après un `USER_LOGOUT` : l’utilisateur les retrouve en s’authentifiant depuis n’importe quelle session ultérieure, qui reçoit alors les notifications de ces parties. Il quitte une partie par `GAME_LEAVE`, lorsqu’il en est exclu, ou lorsque son compte est supprimé. Lorsque la persistance est activée, les joueurs et les observateurs des parties sont sauvegardés avec leur rôle et restaurés au démarrage, de même que le compte utilisateur ayant créé chaque partie, qui conserve donc le droit de la contrôler. Seuls les joueurs des comptes utilisateurs sont restaurés, les joueurs invités étant liés à des sessions qui n’existent plus.

### Contrôle d’accès aux requêtes

Chaque requête définit un niveau d’accès minimal.

Avant d’exécuter une requête, le serveur doit vérifier :

1. que le message est syntaxiquement valide ;
2. que le type de requête est reconnu ;
3. que le niveau d’accès du client est suffisant ;
4. que les ressources demandées existent ;
5. que l’état courant du serveur ou de la partie permet l’action demandée ;
6. que les droits spécifiques au périmètre concerné sont respectés.

Si le niveau d’accès est insuffisant, le serveur doit refuser la requête et retourner une erreur adaptée.

Un niveau d’accès élevé ne dispense pas nécessairement des vérifications de périmètre. Par exemple, un administrateur de groupe peut disposer du niveau `GROUP_ADMIN` sans être autorisé à administrer tous les groupes.

### Familles de messages

Les messages du protocole sont regroupés en familles fonctionnelles.

Cette classification facilite la lecture de la spécification et l’évolution future du protocole.

#### Messages de découverte

Ces messages permettent à un client de rechercher les serveurs disponibles sur le réseau local.

Transport utilisé : UDP.

Format possible : JSON

Exemples :

- requête de découverte ;
- réponse de découverte.

#### Messages de connexion et d’accès

Ces messages permettent d’établir l’accès au serveur et de faire évoluer le niveau d’accès du client.

Transport utilisé : TCP.

Format possible : JSON

Exemples :

- informations sur la version, la révision et les fonctionnalités du protocole prises en charge par le serveur ;
- présentation du mot de passe serveur ;
- authentification utilisateur ;
- déconnexion ;
- changement ou réinitialisation de session.

#### Messages de gestion des utilisateurs

Ces messages concernent les comptes utilisateurs.

Transport utilisé : TCP.

Format possible : JSON

Exemples :

- création d’un utilisateur ;
- authentification d’un utilisateur ;
- modification d’un mot de passe ;
- consultation ou modification d’un profil utilisateur ;
- suppression ou désactivation d’un utilisateur.

#### Messages de gestion des parties

Ces messages concernent la création, la consultation et la modification des parties.

Transport utilisé : TCP.

Format possible : JSON

Exemples :

- créer une partie ;
- lister les parties disponibles ;
- lister les joueurs et les observateurs d'une partie ;
- rejoindre une partie comme joueur ;
- rejoindre une partie comme observateur ;
- quitter une partie ;
- démarrer, mettre en pause, reprendre ou terminer une partie ;
- modifier l’ordre des joueurs dans une partie au tour par tour ;
- consulter la factory de joueurs d'une partie, pour construire le formulaire de création d'un joueur ;
- créer un joueur à partir de la factory d'une partie et le faire rejoindre la partie ;
- créer une partie à partir de la factory de parties d'un groupe, et l'ajouter au groupe.

#### Messages de gestion des modèles de factory

Ces messages concernent les modèles de factory détenus par le serveur : les modèles de factory de joueurs (`PlayerFactoryTemplate`), qui définissent les options de personnalisation des joueurs d'une partie, et les modèles de factory de parties (`GameFactoryTemplate`), qui définissent les options de création des parties d'un groupe. Le champ `factory_type` présent dans ces messages distingue les deux types (`player_factory` ou `game_factory`) ; il est optionnel et vaut `player_factory` par défaut.

Transport utilisé : TCP.

Format possible : JSON

Exemples :

- lister les modèles disponibles ;
- consulter un modèle ;
- créer, modifier ou supprimer un modèle (administrateur serveur) ;
- lister, consulter, créer, modifier ou supprimer un modèle de factory de parties (administrateur serveur).

#### Messages de gestion des groupes

Ces messages concernent les groupes de parties.

Transport utilisé : TCP.

Format possible : JSON

Exemples :

- créer un groupe ;
- s'abonner ou se désabonner à un groupe ;
- ajouter une partie à un groupe ;
- retirer une partie d'un groupe ;
- consulter les parties d'un groupe ;
- consulter la factory de parties d'un groupe, pour construire le formulaire de création d'une partie ;
- définir, remplacer ou retirer la factory de parties d'un groupe (administrateur du groupe) ;
- modifier les paramètres d'un groupe.

#### Messages de jeu

Ces messages transportent les actions de jeu, les événements de jeu et les états de jeu.

Transport utilisé : TCP.

Format possible : JSON

Exemples :

- action effectuée par un joueur ;
- validation ou refus d’une action ;
- changement de tour ;
- mise à jour d’un état de jeu ;
- synchronisation d’un état complet ou partiel.

#### Messages de notification

Ces messages sont envoyés par le serveur pour informer les clients d’un événement.

Transport utilisé : TCP.

Format utilisé : JSON ou MessagePack (obligatoire pour les notifications de jeu).

Exemples :

- joueur rejoint ou quitte une partie ;
- changement d’état d’une partie ;
- ajout, retrait ou mise à jour d’une partie dans un groupe ;
- événement de jeu diffusé aux participants ;
- avertissement avant arrêt du serveur.

#### Messages d’administration

Ces messages sont réservés aux clients disposant de droits élevés.

Transport utilisé : TCP.

Format possible : JSON

Exemples :

- consulter l’état global du serveur ;
- consulter la configuration courante du serveur ;
- sauvegarder ou rechargement les données persistantes ;
- modifier la configuration ;
- consulter les journaux d'audit ;
- gérer les utilisateurs ;
- arrêter le serveur.

#### Messages d’erreur

Ces messages indiquent qu’une requête n’a pas pu être traitée.

Transport utilisé : principalement TCP.

Format possible : JSON

Une erreur peut notamment résulter de :

- message invalide ;
- type de message inconnu ;
- version de protocole incompatible ;
- niveau d’accès insuffisant ;
- ressource inexistante ;
- mot de passe incorrect ;
- action interdite dans l’état courant ;
- erreur interne du serveur.

### Règles générales de réponse

Sauf indication contraire, toute requête TCP doit produire une réponse.

Une réponse doit permettre au client de déterminer clairement :

- si la requête a réussi ;
- quelles données sont retournées ;
- quelle erreur s'est produite le cas échéant ;
- si le client peut corriger la requête et la renvoyer ;
- si son niveau d'accès a été modifié.

Si la requête TCP contient un `request_id`, la réponse associée doit reprendre exactement cette valeur afin de permettre la corrélation entre requête, réponse et notifications intercalées.

Les notifications envoyées spontanément par le serveur ne nécessitent pas de réponse, sauf mention explicite dans la description du message concerné.

Les messages UDP de découverte suivent une logique spécifique : une requête de découverte invalide peut simplement être ignorée par le serveur, afin d’éviter de répondre à des messages non conformes ou non sollicités.

### Principes de gestion des erreurs

Lorsqu’une requête ne peut pas être traitée, le serveur doit retourner une erreur structurée lorsque le transport le permet.

Une erreur devrait contenir au minimum :

- un type ou code d’erreur ;
- un message explicatif ;
- éventuellement des détails utiles au diagnostic ;
- éventuellement l’identifiant de la requête concernée si le protocole prévoit une corrélation.

Le serveur ne doit pas exposer d’informations sensibles dans les messages d’erreur. Par exemple, une erreur d’authentification ne doit pas permettre de distinguer inutilement un utilisateur inexistant d’un mot de passe incorrect si cela affaiblit la sécurité.

### Versionnement et extensibilité

La version du protocole est indiquée dans les messages afin de faciliter les évolutions futures.

Les principes suivants s’appliquent :

- les champs inconnus peuvent être ignorés lorsqu’ils ne compromettent pas le traitement ;
- les champs obligatoires doivent toujours être présents ;
- les valeurs inconnues pour le type de message rendent le message invalide ;
- une version incompatible peut entraîner le refus du message ;
- de nouveaux types de messages peuvent être ajoutés dans les versions futures ;
- de nouveaux champs optionnels peuvent être ajoutés sans casser la compatibilité.

Le protocole distingue deux notions:

- **La version majeure**, transmise dans le champ `version` de chaque message (actuellement `2`). Elle exprime la capacité de deux programmes à communiquer, et ne change qu'en cas de rupture de compatibilité.
- **La révision**, de la forme `majeure.mineure` (actuellement `2.1`). Elle exprime les fonctionnalités disponibles. Elle n'est pas transmise dans chaque message, mais annoncée par le serveur, dans la réponse de découverte (champ `revision` de `DISCOVERY_RESPONSE`) et dans la réponse à la requête `PROTOCOL_INFO`.

Une révision mineure ne peut qu'ajouter de nouveaux types de messages, de nouveaux champs optionnels ou de nouveaux codes d'erreur. Elle ne modifie jamais le comportement des messages existants pour un client qui n'utilise pas ces ajouts. Un client peut ainsi communiquer avec un serveur de révision inférieure ou supérieure à la sienne, pour toutes les fonctionnalités qu'ils ont en commun. Avant d'utiliser une fonctionnalité introduite par une révision donnée, un client doit vérifier que le serveur annonce une révision suffisante. Un serveur qui ne reconnaît pas un type de message répond par le code d'erreur `UNKNOWN_TYPE`.

Chaque message introduit par une révision mineure est signalé dans sa description par la mention **Révision minimale**.

#### Historique des révisions

| Révision | Contenu |
|---|---|
| 2.0 | Révision initiale de la version 2 du protocole. |
| 2.1 | Factories de joueurs : messages de gestion des modèles de factory (`FACTORY_TEMPLATE_LIST`, `FACTORY_TEMPLATE_GET`, `FACTORY_TEMPLATE_CREATE`, `FACTORY_TEMPLATE_UPDATE`, `FACTORY_TEMPLATE_DELETE`), consultation de la factory d'une partie et création d'un joueur à partir de celle-ci (`GAME_FACTORY_GET`, `GAME_FACTORY_JOIN`), notification `GAME_FACTORY_UPDATED`, champ `factory_template_id` de `GAME_CREATE`, champ `has_player_factory` de `GAME_LIST_RESPONSE`, contrôles des options de la factory et champ `details` de `GAME_JOIN_RESPONSE`, champs `static_attributes` et `dynamic_attributes` de `PLAYER_CREATE`, et codes d'erreur associés (`FACTORY_TEMPLATE_NOT_FOUND`, `INVALID_OPTION`, `INVALID_OPTION_VALUE`, `LACKING_OPTION`, `NO_PLAYER_FACTORY`, `OPTION_ALREADY_EXISTS`, `OPTION_VALUE_ALREADY_GIVEN`). Factories de parties : champ `factory_type` des messages `FACTORY_TEMPLATE_*`, champ `game_factory_template_id` de `GROUP_CREATE`, requêtes `GROUP_FACTORY_SET` et `GROUP_FACTORY_GET`, champ `game_factory_values` de `GAME_CREATE`, notification `GAME_CREATION_FACTORY_UPDATED`, champ `has_game_factory` de `GROUP_LIST_RESPONSE` et de `GROUP_FACTORY_SET_RESPONSE`, champ `game_factory_template_id` de `GROUP_LIST_RESPONSE`, champ `template_id` de `GROUP_FACTORY_GET_RESPONSE`, et codes d'erreur associés (`GROUP_HAS_GAMES`, `NO_GAME_FACTORY`). Annonce de la révision : requête `PROTOCOL_INFO` et champ `revision` de `DISCOVERY_RESPONSE`. |

Compatibilité entre les révisions 2.0 et 2.1 : un client de révision 2.0 continue de fonctionner avec un serveur de révision 2.1. Il ne peut toutefois rejoindre en tant que joueur une partie dotée d'une factory de joueurs (`GAME_JOIN`) que si son joueur porte les valeurs attendues par la factory ; à défaut, il reçoit l'un des codes d'erreur `LACKING_OPTION`, `INVALID_OPTION_VALUE` ou `OPTION_VALUE_ALREADY_GIVEN`, qu'il traite comme toute autre erreur. Un client de révision 2.1 connecté à un serveur de révision 2.0 ne doit pas utiliser les messages introduits par la révision 2.1 : le serveur répondrait `UNKNOWN_TYPE`, et ignorerait les nouveaux champs optionnels. Un client de révision 2.1 ne doit utiliser les messages et champs des factories de parties que si le serveur annonce la fonctionnalité `game_factory` dans sa liste `features`.

### Sécurité générale

Le protocole doit être interprété selon un principe de méfiance vis-à-vis des données reçues.

Le serveur doit considérer tout message client comme potentiellement invalide, incomplet, malveillant ou non autorisé.

En particulier, le serveur doit :

- valider tous les champs reçus ;
- contrôler systématiquement les niveaux d’accès ;
- ne jamais faire confiance à un identifiant fourni sans vérification ;
- éviter de divulguer des informations sensibles ;
- limiter les effets des messages invalides ;
- refuser les actions incohérentes avec l’état courant ;
- appliquer les mécanismes de chiffrement configurés lorsque TLS est activé.


## Messages de découverte

### Requête de découverte

**Direction :** Client → Serveur  
**Transport :** Multicast UDP  
**Encodage :** JSON UTF-8

**Niveau d'accès :** OPEN

Message envoyé par un client pour découvrir les serveurs disponibles sur le réseau local.

#### Exemple

```json
{
  "type": "DISCOVERY",
  "service_name": "multiplayer_server",
  "version": 2
}
```


#### Champs

| Champ | Type JSON | Obligatoire | Valeurs autorisées | Description |
|---|---|---:|---|---|
| `type` | `string` | Oui | `"DISCOVERY"` | Identifie le message comme une requête de découverte. |
| `service_name` | `string` | Oui | `"multiplayer_server"` | Identifie le service recherché. |
| `version` | `number` | Oui | `2` | Version du protocole. |

#### Règles de validation

- Les champs inconnus doivent être ignorés.
- L’absence d’un champ obligatoire rend le message invalide.
- Une valeur invalide pour `type`, `service_name` ou `version` rend le message invalide.

---

### Réponse de découverte

**Direction :** Serveur → Client  
**Transport :** Unicast UDP  
**Encodage :** JSON UTF-8

Message envoyé par un serveur en réponse à une requête de découverte valide.

#### Exemple

```json
{
  "type": "DISCOVERY_RESPONSE",
  "service_name": "multiplayer_server",
  "version": 2,
  "revision": "2.1",
  "service_host": "192.168.1.20",
  "service_port": 65432,
  "unencrypted_port": null,
  "name": "Local game server",
  "use_tls": true,
  "password_required": false
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Contraintes / valeurs autorisées | Description |
|---|---|---:|---|---|
| `type` | `string` | Oui | `"DISCOVERY_RESPONSE"` | Identifie le message comme une réponse de découverte. |
| `service_name` | `string` | Oui | `"multiplayer_server"` | Identifie le service. |
| `version` | `number` | Oui | `2` | Version majeure du protocole. |
| `revision` | `string` | Non | Chaîne de la forme `majeure.mineure` (ex : `"2.1"`) | Révision du protocole prise en charge par le serveur (révision minimale : 2.1). Un serveur de révision 2.0 n'envoie pas ce champ : son absence signifie la révision `"2.0"`. |
| `service_host` | `string` | Oui | Adresse IPv4 ou nom DNS | Adresse que les clients doivent utiliser pour se connecter au serveur. |
| `service_port` | `number` | Oui | Entier de `1` à `65535` | Port TCP utilisé par le point d’accès principal ou sécurisé du service. |
| `unencrypted_port` | `number \| null` | Oui | Entier de `1` à `65535`, ou `null` | Port TCP pour les connexions non chiffrées. `null` signifie qu’il n’est pas disponible. |
| `name` | `string` | Oui | Toute chaîne de caractères | Nom lisible du serveur. |
| `use_tls` | `boolean` | Oui | `true` ou `false` | Indique si TLS est activé sur le port principal du service. |
| `password_required` | `boolean` | Oui | `true` ou `false` | Indique si un mot de passe est nécessaire pour se connecter. |

#### Règles de validation

- `service_port` ne doit pas être `0`.
- `unencrypted_port` doit être soit `null`, soit un entier compris entre `1` et `65535`.
- `service_host` doit être joignable par le client.
- Si `use_tls` vaut `true`, `service_port` est le point d'accès TLS principal du serveur. Si `unencrypted_port` n'est pas `null`, il désigne un point d'accès TCP non chiffré optionnel.
- Si `use_tls` vaut `false`, `service_port` est le point d'accès TCP non chiffré principal du serveur et `unencrypted_port` doit être `null`.
- Quand `unencrypted_port` n'est pas `null`, les clients qui ne souhaitent pas ou ne peuvent pas utiliser TLS doivent utiliser `unencrypted_port` plutôt que `service_port`.
- Si `password_required` vaut `true`, le client doit s’authentifier selon le protocole de connexion prévu.
- Si `revision` est absent, le client doit considérer que le serveur est de révision `"2.0"`.

---

## Messages de connexion et d’accès

Ces messages permettent au client d'établir une session avec le serveur et de faire évoluer son niveau d'accès.

### Informations sur le protocole

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `OPEN`  
**Révision minimale :** 2.1

Permet à un client de connaître la version et la révision du protocole prises en charge par le serveur, ainsi que les fonctionnalités disponibles, afin de n'utiliser que les messages que le serveur sait traiter. Il est recommandé de l'envoyer immédiatement après l'établissement de la connexion TCP. Cette requête est utilisable avant toute authentification, y compris lorsque le serveur exige un mot de passe (`password_required` à `true`).

Un serveur de révision 2.0 ne connaît pas cette requête et répond par le code d'erreur `UNKNOWN_TYPE` : le client doit alors considérer que le serveur est de révision `"2.0"`, sans fonctionnalité optionnelle.

#### Exemple

```json
{
  "type": "PROTOCOL_INFO",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`PROTOCOL_INFO_RESPONSE`)

```json
{
  "type": "PROTOCOL_INFO_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "version": 2,
    "revision": "2.1",
    "features": ["player_factory", "game_factory"],
    "message": "Protocol information retrieved successfully"
  }
}
```

#### Champs (`PROTOCOL_INFO`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"PROTOCOL_INFO"` |
| `version` | `number` | Oui | `2` |
| `payload` | `object` | Oui | Objet vide. |

#### Champs (`PROTOCOL_INFO_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.version` | `number` | Oui | Version majeure du protocole (`2`). |
| `payload.revision` | `string` | Oui | Révision du protocole prise en charge par le serveur, de la forme `majeure.mineure` (ex : `"2.1"`). |
| `payload.features` | `array` | Oui | Liste des fonctionnalités optionnelles disponibles sur le serveur (voir ci-dessous). Peut être vide. |
| `payload.message` | `string` | Oui | Message d'information. |

#### Fonctionnalités

Une fonctionnalité regroupe un ensemble de messages et de champs. Sa présence dans la liste `features` indique que le serveur sait les traiter. Une fonctionnalité est introduite par une révision donnée, mais un serveur de révision suffisante peut ne pas la proposer (par exemple si elle est désactivée par sa configuration) : le client doit donc se fier à la liste `features` plutôt qu'au seul numéro de révision.

| Fonctionnalité | Révision minimale | Messages et champs concernés |
|---|---|---|
| `player_factory` | 2.1 | Messages de gestion des modèles de factory (`FACTORY_TEMPLATE_*`), requêtes `GAME_FACTORY_GET` et `GAME_FACTORY_JOIN`, notification `GAME_FACTORY_UPDATED`, champ `factory_template_id` de `GAME_CREATE`, champ `has_player_factory` de `GAME_LIST_RESPONSE`. |
| `game_factory` | 2.1 | Champ `factory_type` des messages `FACTORY_TEMPLATE_*`, champ `game_factory_template_id` de `GROUP_CREATE`, requêtes `GROUP_FACTORY_SET` et `GROUP_FACTORY_GET`, champ `game_factory_values` de `GAME_CREATE`, notification `GAME_CREATION_FACTORY_UPDATED`, champ `has_game_factory` de `GROUP_LIST_RESPONSE` et de `GROUP_FACTORY_SET_RESPONSE`, champ `game_factory_template_id` de `GROUP_LIST_RESPONSE`, champ `template_id` de `GROUP_FACTORY_GET_RESPONSE`, codes d'erreur `GROUP_HAS_GAMES` et `NO_GAME_FACTORY`. |

---

### Présentation du mot de passe serveur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `OPEN`

Cette requête est utilisée lorsqu'un serveur nécessite un mot de passe pour autoriser l'accès de base (passage au niveau `BASE`). Elle doit être envoyée immédiatement après l'établissement de la connexion TCP si `password_required` était à `true` dans la réponse de découverte.

Lorsque `password_required` vaut `true`, aucune autre requête applicative ne doit être envoyée avant la réussite de `SERVER_AUTH`, à l'exception de la requête `PROTOCOL_INFO`, qui reste utilisable au niveau `OPEN`. Après une authentification serveur réussie, le client passe au niveau `BASE` et peut ensuite envoyer les requêtes autorisées par ce niveau.

Si `password_required` vaut `false`, le client peut directement envoyer des requêtes autorisées au niveau `OPEN` ou `BASE` selon le contexte du serveur et du mot de passe configuré.

#### Exemple

```json
{
  "type": "SERVER_AUTH",
  "version": 2,
  "payload": {
    "password": "server_password_123"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_AUTH"` |
| `version` | `number` | Oui | `2` |
| `payload.password` | `string` | Oui | Le mot de passe du serveur en clair. |

---

### Création d'un joueur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Cette requête permet à un client connecté (niveau `BASE` ou supérieur) de se créer un objet **Joueur**. Cela est indispensable pour pouvoir rejoindre ou observer une partie. Un client non authentifié peut ainsi participer en tant que simple visiteur, le joueur étant alors créé pour la durée de sa session. Si le client est authentifié, l'identifiant du joueur créé est automatiquement ajouté à la liste `players_id` de l'utilisateur, ce qui permet de le retrouver lors d'une prochaine authentification tant qu'il reste actif.

Un client peut créer plusieurs joueurs au cours de la session (par exemple pour gérer plusieurs participants sur la même machine). L'un d'entre eux peut être désigné comme joueur "par défaut" de la session. Si un joueur par défaut existe déjà, le nouveau joueur créé avec l'option `is_default` à `true` prend ce rôle, mais le joueur précédent continue d'exister.

Les attributs personnalisés du joueur sont fournis par le client, qui choisit dans quel dictionnaire de l'objet **Joueur** chacun d'eux est rangé : `static_attributes` pour les attributs qui ne changent pas ou peu pendant la partie (dictionnaire `static_state`), `dynamic_attributes` pour ceux qui peuvent changer souvent (dictionnaire `dynamic_state`). Ce choix est important lorsque le joueur est destiné à rejoindre une partie dotée d'une factory de joueurs : les contrôles effectués à l'arrivée du joueur recherchent la valeur de chaque option dans le dictionnaire associé à l'option (voir `GAME_FACTORY_GET`, champ `target`). Pour créer un joueur conforme à la factory d'une partie, il est plus simple d'utiliser la requête `GAME_FACTORY_JOIN`.

Le champ `attributes` est conservé pour compatibilité : il est équivalent à `dynamic_attributes`.

#### Exemple

```json
{
  "type": "PLAYER_CREATE",
  "version": 2,
  "payload": {
    "name": "GuestPlayer",
    "is_default": true,
    "static_attributes": {
      "color": "blue"
    },
    "dynamic_attributes": {
      "score": 0
    }
  }
}
```

#### Réponse (`PLAYER_CREATE_RESPONSE`)

```json
{
  "type": "PLAYER_CREATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "player_id": "uuid_du_joueur_cree",
    "message": "Player created successfully"
  }
}
```

#### Champs (`PLAYER_CREATE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"PLAYER_CREATE"` |
| `version` | `number` | Oui | `2` |
| `payload.name` | `string` | Oui | Nom souhaité pour le joueur. |
| `payload.is_default` | `boolean` | Non | Si `true`, ce joueur devient le joueur par défaut de la session (`true` par défaut s'il s'agit du premier joueur). |
| `payload.static_attributes` | `object` | Non | Attributs personnalisés rangés dans le dictionnaire `static_state` du joueur. Révision minimale : 2.1. |
| `payload.dynamic_attributes` | `object` | Non | Attributs personnalisés rangés dans le dictionnaire `dynamic_state` du joueur. Révision minimale : 2.1. |
| `payload.attributes` | `object` | Non | Conservé pour compatibilité, équivalent à `dynamic_attributes`. Une même clé ne peut pas figurer à la fois dans `attributes` et dans `dynamic_attributes` (erreur `INVALID_DATA`). |

#### Champs (`PLAYER_CREATE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la création a réussi. |
| `payload.player_id` | `string` | Non | UUID du joueur créé (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`PLAYER_CREATE_RESPONSE`)

| Code | Description |
|---|---|
| `INVALID_NAME` | Le nom fourni est invalide ou déjà utilisé. |
| `INVALID_DATA` | Les attributs fournis sont mal formés (ce ne sont pas des objets JSON), ou une même clé figure à la fois dans `attributes` et dans `dynamic_attributes`. |

---

### Liste des joueurs de la session

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Cette requête permet au client de récupérer la liste de tous les objets **Joueur** associés à sa session actuelle. Cela inclut les joueurs créés via la requête `PLAYER_CREATE` ainsi que, si le client est authentifié, les joueurs actifs de l'utilisateur rattachés à la session lors de l'authentification.

La réponse précise pour chaque joueur son identifiant unique, son nom et s'il s'agit du joueur par défaut de la session.

#### Exemple

```json
{
  "type": "PLAYER_LIST",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`PLAYER_LIST_RESPONSE`)

```json
{
  "type": "PLAYER_LIST_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "players": [
      {
        "player_id": "uuid_joueur_1",
        "name": "GuestPlayer",
        "is_default": false
      },
      {
        "player_id": "uuid_joueur_2",
        "name": "AuthenticatedUser",
        "is_default": true
      }
    ]
  }
}
```

#### Champs (`PLAYER_LIST`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"PLAYER_LIST"` |
| `version` | `number` | Oui | `2` |

#### Champs (`PLAYER_LIST_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.players` | `array` | Non | Liste des objets joueurs associés à la session (en cas de succès). |
| `payload.players[].player_id` | `string` | - | UUID du joueur. |
| `payload.players[].name` | `string` | - | Nom du joueur. |
| `payload.players[].is_default` | `boolean` | - | `true` s'il s'agit du joueur par défaut de la session. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Non | Message d'information ou d'erreur. |

---

### Modification d'un joueur de la session

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Cette requête permet au client de modifier le nom d'un objet **Joueur** associé à sa session (joueur créé via `PLAYER_CREATE` ou joueur actif de l'utilisateur rattaché lors de l'authentification), et/ou de vider ses attributs personnalisés (`static_state` et `dynamic_state`).

Un objet **Joueur** ne pouvant participer qu'à une seule partie, un client peut réutiliser un joueur ayant quitté sa partie pour en rejoindre une autre. La remise à zéro préalable de ses attributs (`reset_state`) évite que les attributs de l'ancienne partie ne perturbent la nouvelle. La remise à zéro est refusée tant que le joueur participe à une partie (y compris une partie terminée).

#### Exemple

```json
{
  "type": "PLAYER_UPDATE",
  "version": 2,
  "payload": {
    "player_id": "uuid_du_joueur",
    "name": "NouveauNom",
    "reset_state": true
  }
}
```

#### Réponse (`PLAYER_UPDATE_RESPONSE`)

```json
{
  "type": "PLAYER_UPDATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "player_id": "uuid_du_joueur",
    "message": "Player updated successfully"
  }
}
```

#### Champs (`PLAYER_UPDATE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"PLAYER_UPDATE"` |
| `version` | `number` | Oui | `2` |
| `payload.player_id` | `string` | Oui | UUID du joueur à modifier. |
| `payload.name` | `string` | Non | Nouveau nom pour le joueur. Obligatoire sauf si `reset_state` vaut `true`. |
| `payload.reset_state` | `boolean` | Non | `true` pour vider les attributs personnalisés (`static_state` et `dynamic_state`) du joueur. Vaut `false` par défaut. |

#### Champs (`PLAYER_UPDATE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la modification a réussi. |
| `payload.player_id` | `string` | Non | UUID du joueur modifié. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`PLAYER_UPDATE_RESPONSE`)

| Code | Description |
|---|---|
| `PLAYER_NOT_FOUND` | Le joueur spécifié n'existe pas dans cette session. |
| `INVALID_NAME` | Le nouveau nom est invalide ou déjà utilisé, ou aucun nom n'est fourni sans `reset_state`. |
| `ALREADY_IN_GAME` | `reset_state` est demandé alors que le joueur participe à une partie. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour modifier ce joueur. |

---

### Authentification utilisateur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Cette requête permet à un client de s'authentifier avec un compte utilisateur pour obtenir le niveau d'accès `PLAYER`, `GROUP_ADMIN` ou `ADMIN` selon le rôle associé au compte. 

En cas de succès, les objets **Joueur** actifs de l'utilisateur (liste `players_id`) sont rattachés à la session. Les éventuels joueurs créés précédemment au cours de la session ne sont pas supprimés, et le joueur par défaut actif de la session est conservé ; si la session n'en a pas encore, le premier joueur rattaché le devient.

#### Exemple

```json
{
  "type": "USER_LOGIN",
  "version": 2,
  "payload": {
    "username": "player_one",
    "password": "user_password_456"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_LOGIN"` |
| `version` | `number` | Oui | `2` |
| `payload.username` | `string` | Oui | Nom d'utilisateur. |
| `payload.password` | `string` | Oui | Mot de passe de l'utilisateur. |

---

### Réponse d'authentification

**Direction :** Serveur → Client  
**Transport :** TCP  
**Encodage :** JSON UTF-8

Message envoyé par le serveur en réponse à une requête `SERVER_AUTH` ou `USER_LOGIN`.

#### Exemple (Succès)

```json
{
  "type": "AUTH_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "access_level": "PLAYER",
    "username": "player_one",
    "role": "PLAYER",
    "players": [
      {
        "player_id": "uuid_joueur_actif_1",
        "name": "player_one"
      }
    ],
    "message": "Authentication successful"
  }
}
```

#### Exemple (Échec)

```json
{
  "type": "AUTH_RESPONSE",
  "version": 2,
  "payload": {
    "success": false,
    "access_level": "OPEN",
    "error_code": "INVALID_CREDENTIALS",
    "message": "Invalid username or password"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"AUTH_RESPONSE"` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si l'authentification a réussi. |
| `payload.access_level` | `string` | Oui | Nouveau niveau d'accès accordé au client. |
| `payload.username` | `string` | Non | Nom de l'utilisateur authentifié (en cas de succès `USER_LOGIN`). |
| `payload.role` | `string` | Non | Rôle de l'utilisateur (en cas de succès `USER_LOGIN`). |
| `payload.players` | `array` | Non | Liste des joueurs actifs de l'utilisateur rattachés à la session (en cas de succès `USER_LOGIN` ; liste vide si l'utilisateur n'a aucun joueur actif). |
| `payload.players[].player_id` | `string` | - | UUID du joueur. |
| `payload.players[].name` | `string` | - | Nom du joueur. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`AUTH_RESPONSE`)

| Code | Description |
|---|---|
| `INVALID_PASSWORD` | Le mot de passe du serveur est incorrect (`SERVER_AUTH`). |
| `INVALID_CREDENTIALS` | Le nom d'utilisateur ou le mot de passe est incorrect (`USER_LOGIN`). |
| `USER_NOT_FOUND` | L'utilisateur spécifié n'existe pas. |
| `ACCOUNT_DISABLED` | Le compte utilisateur a été désactivé par un administrateur. |
| `ALREADY_AUTHENTICATED` | Le client est déjà authentifié avec un compte utilisateur. |

---

### Déconnexion

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Cette requête permet au client de clore proprement sa session authentifiée et de revenir au niveau d'accès `BASE` (ou `OPEN` si aucun mot de passe serveur n'est requis), sans nécessairement fermer la connexion TCP.

La déconnexion ne supprime aucun joueur. Les joueurs figurant dans la liste `players_id` de l'utilisateur (y compris ceux créés pendant la session authentifiée) sont détachés de la session ; ils restent dans cette liste et seront de nouveau rattachés lors d'une prochaine authentification tant qu'ils restent actifs. Les autres joueurs de la session restent rattachés. Si le joueur par défaut actif faisait partie des joueurs détachés, la session reste sans joueur par défaut actif jusqu'à la création ou la désignation explicite d'un nouveau joueur.

#### Exemple

```json
{
  "type": "USER_LOGOUT",
  "version": 2,
  "payload": {}
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_LOGOUT"` |
| `version` | `number` | Oui | `2` |
| `payload` | `object` | Oui | Objet vide. |

---

## Messages de gestion des utilisateurs

Ces messages concernent les comptes utilisateurs.

### Création d'un compte utilisateur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE` ou `ADMIN`

Cette requête permet de créer un nouveau compte utilisateur sur le serveur.

La création d'un compte utilisateur ne génère aucun objet **Joueur** : les joueurs sont créés séparément via la requête `PLAYER_CREATE`, qui accepte également les attributs personnalisés liés au jeu (champs `static_attributes` et `dynamic_attributes`), ou via la requête `GAME_FACTORY_JOIN` pour les parties dotées d'une factory de joueurs. Les joueurs créés alors que l'utilisateur est authentifié sont ajoutés à la liste `players_id` de son compte.

#### Règles de création

L'autorisation de création dépend du niveau d'accès du client :
- **Niveau `BASE`** : Peut uniquement créer un compte avec le rôle `PLAYER`, et seulement si la création de compte est explicitement autorisée dans la configuration du serveur.
- **Niveau `ADMIN`** : Peut créer des comptes avec n'importe quel rôle (`PLAYER`, `GROUP_ADMIN` ou `ADMIN`).

#### Exemple

```json
{
  "type": "USER_CREATE",
  "version": 2,
  "payload": {
    "username": "new_player",
    "password": "secret_password",
    "email": "player@example.com",
    "role": "PLAYER"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_CREATE"` |
| `version` | `number` | Oui | `2` |
| `payload.username` | `string` | Oui | Nom du nouvel utilisateur (doit être unique). |
| `payload.password` | `string` | Oui | Mot de passe du compte. |
| `payload.email` | `string` | Non | Adresse email de l'utilisateur. |
| `payload.role` | `string` | Non | Rôle souhaité (`PLAYER`, `GROUP_ADMIN`, `ADMIN`). Par défaut `"PLAYER"`. Soumis aux règles de création ci-dessus. |

---

### Réponse de création d'utilisateur

**Direction :** Serveur → Client  
**Transport :** TCP  
**Encodage :** JSON UTF-8

Message envoyé par le serveur en réponse à une requête `USER_CREATE`.

#### Exemple (Succès)

```json
{
  "type": "USER_CREATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "username": "new_player",
    "message": "User account created successfully"
  }
}
```

#### Exemple (Échec)

```json
{
  "type": "USER_CREATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": false,
    "error_code": "USER_ALREADY_EXISTS",
    "message": "Username already taken"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_CREATE_RESPONSE"` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si la création a réussi. |
| `payload.username` | `string` | Non | Nom de l'utilisateur créé (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`USER_CREATE_RESPONSE`)

| Code | Description |
|---|---|
| `USER_ALREADY_EXISTS` | Un utilisateur avec ce nom existe déjà. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour créer un utilisateur avec ce rôle. |
| `REGISTRATION_DISABLED` | La création de compte pour les utilisateurs de niveau `BASE` est désactivée. |
| `INVALID_DATA` | Les données fournies (username, password, rôle) sont invalides ou mal formées. |

---

### Modification d'un compte utilisateur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `PLAYER` (pour son propre compte) ou `ADMIN`

Cette requête permet de modifier les informations d'un compte utilisateur existant. Les attributs liés au jeu ne font pas partie du compte : ils sont portés par les joueurs (voir `PLAYER_CREATE`).

#### Exemple

```json
{
  "type": "USER_UPDATE",
  "version": 2,
  "payload": {
    "username": "new_player",
    "password": "new_secret_password",
    "email": "new_email@example.com",
    "managed_groups": ["group_uuid_1"]
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_UPDATE"` |
| `version` | `number` | Oui | `2` |
| `payload.username` | `string` | Oui | Nom de l'utilisateur à modifier. |
| `payload.password` | `string` | Non | Nouveau mot de passe. |
| `payload.email` | `string` | Non | Nouvelle adresse email. |
| `payload.role` | `string` | Non | Nouveau rôle (requiert `ADMIN`). |
| `payload.managed_groups` | `array` | Non | Liste des UUIDs de groupes gérés (requiert `ADMIN`). |

---

### Réponse de modification d'utilisateur

**Direction :** Serveur → Client  
**Transport :** TCP  
**Encodage :** JSON UTF-8

Message envoyé par le serveur en réponse à une requête `USER_UPDATE`.

#### Exemple (Succès)

```json
{
  "type": "USER_UPDATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "username": "new_player",
    "message": "User account updated successfully"
  }
}
```

#### Exemple (Échec)

```json
{
  "type": "USER_UPDATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": false,
    "error_code": "USER_NOT_FOUND",
    "message": "User not found"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_UPDATE_RESPONSE"` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si la modification a réussi. |
| `payload.username` | `string` | Non | Nom de l'utilisateur modifié (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`USER_UPDATE_RESPONSE`)

| Code | Description |
|---|---|
| `USER_NOT_FOUND` | L'utilisateur à modifier n'a pas été trouvé. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour modifier cet utilisateur ou certains de ses champs (ex: rôle). |
| `INVALID_DATA` | Les nouvelles données sont invalides. |

---

### Suppression d'un compte utilisateur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Cette requête permet de supprimer (ou désactiver) un compte utilisateur.

#### Exemple

```json
{
  "type": "USER_DELETE",
  "version": 2,
  "payload": {
    "username": "old_player"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_DELETE"` |
| `version` | `number` | Oui | `2` |
| `payload.username` | `string` | Oui | Nom de l'utilisateur à supprimer. |

---

### Réponse de suppression d'utilisateur

**Direction :** Serveur → Client  
**Transport :** TCP  
**Encodage :** JSON UTF-8

Message envoyé par le serveur en réponse à une requête `USER_DELETE`.

#### Exemple (Succès)

```json
{
  "type": "USER_DELETE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "username": "old_player",
    "message": "User account deleted successfully"
  }
}
```

#### Exemple (Échec)

```json
{
  "type": "USER_DELETE_RESPONSE",
  "version": 2,
  "payload": {
    "success": false,
    "error_code": "USER_NOT_FOUND",
    "message": "User not found"
  }
}
```

#### Champs

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"USER_DELETE_RESPONSE"` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si la suppression a réussi. |
| `payload.username` | `string` | Non | Nom de l'utilisateur supprimé (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`USER_DELETE_RESPONSE`)

| Code | Description |
|---|---|
| `USER_NOT_FOUND` | L'utilisateur à supprimer n'existe pas. |
| `INSUFFICIENT_PERMISSIONS` | Seul un administrateur peut supprimer un compte. |
| `CANNOT_DELETE_SELF` | Un administrateur ne peut pas supprimer son propre compte via cette requête. |

---

### Liste des utilisateurs connectés

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `PLAYER` (si autorisé par la configuration) ou `ADMIN`

Cette requête permet d'obtenir la liste des utilisateurs actuellement connectés au serveur.

#### Exemple

```json
{
  "type": "USER_LIST",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`USER_LIST_RESPONSE`)

```json
{
  "type": "USER_LIST_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "users": [
      { "username": "player_one", "role": "PLAYER" },
      { "username": "admin_user", "role": "ADMIN" }
    ]
  }
}
```

#### Champs (`USER_LIST`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `USER_LIST` |
| `version` | `number` | Oui | `2` |
| `payload` | `object` | Oui | Objet vide. |

#### Champs (`USER_LIST_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `USER_LIST_RESPONSE` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.users` | `array` | Non | Liste des objets utilisateurs connectés (en cas de succès). |
| `payload.users[].username` | `string` | - | Nom de l'utilisateur. |
| `payload.users[].role` | `string` | - | Rôle de l'utilisateur. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`USER_LIST_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le niveau d'accès du client ne permet pas de lister les utilisateurs (requête désactivée pour le niveau `PLAYER`). |

---

## Messages de gestion des parties

Cette section décrit les messages permettant de créer, lister et rejoindre des parties de jeu.

### Création d'une partie

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Permet de créer une nouvelle instance de jeu sur le serveur.

La partie peut être dotée, dès sa création, d'une factory de joueurs construite à partir d'un modèle détenu par le serveur (champ `factory_template_id`, voir `FACTORY_TEMPLATE_LIST`). Le modèle ne peut être choisi qu'à la création de la partie : le protocole ne prévoit aucune requête pour ajouter, remplacer ou retirer la factory d'une partie existante. Les options de la factory sont des copies de celles du modèle : une modification ou une suppression ultérieure du modèle est sans effet sur la partie.

Lorsque la partie est créée dans un groupe doté d'une factory de parties (voir `GROUP_CREATE`, `GROUP_FACTORY_SET` et `GROUP_FACTORY_GET`), les valeurs choisies pour les options de cette factory sont transmises dans le champ `game_factory_values`. La création de la partie et son ajout au groupe sont alors réalisés en une seule opération : si l'ajout échoue, la partie n'est pas créée. Une option absente de `game_factory_values` prend sa valeur proposée, recalculée au moment de la requête. Si le groupe n'est pas doté d'une factory de parties, la création s'effectue normalement mais le champ `game_factory_values` est refusé avec le code `NO_GAME_FACTORY` lorsqu'il est fourni. Si la partie est créée sans `group_id`, le champ `game_factory_values` n'a pas d'effet.

#### Exemple

```json
{
  "type": "GAME_CREATE",
  "version": 2,
  "payload": {
    "name": "Ma Super Partie",
    "group_id": "uuid_du_groupe",
    "group_password": "secret_groupe",
    "min_players": 2,
    "max_players": 4,
    "max_observers": 10,
    "turn_based": true,
    "password": "partie_privee",
    "factory_template_id": "uuid_du_modele",
    "game_factory_values": {
      "uuid_option_nom_partie": "Tournoi_2026",
      "uuid_option_max_players": 4
    },
    "attributes": {
      "map": "island_01",
      "difficulty": "medium"
    }
  }
}
```

#### Réponse (`GAME_CREATE_RESPONSE`)

```json
{
  "type": "GAME_CREATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "game_id": "uuid_de_la_partie",
    "message": "Game created successfully"
  }
}
```

#### Champs (`GAME_CREATE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.name` | `string` | Oui | Nom de la partie. |
| `payload.min_players` | `number` | Non | Nombre minimum de joueurs pour démarrer la partie (entier). Par défaut `0` (la partie peut démarrer sans aucun joueur). S'il est supérieur à `max_players`, c'est `max_players` qui est utilisé (il faut alors exactement `max_players` joueurs pour démarrer). |
| `payload.max_players` | `number` | Non | Nombre maximum de joueurs. Peut être `null` (illimité). |
| `payload.max_observers` | `number` | Non | Nombre maximum d'observateurs. Peut être `null` (illimité). |
| `payload.turn_based` | `boolean` | Non | `true` si la partie est au tour par tour. |
| `payload.password` | `string` | Non | Mot de passe pour rejoindre la partie. |
| `payload.group_id` | `string` | Non | UUID du groupe dans lequel créer la partie. |
| `payload.group_password` | `string` | Non | Mot de passe du groupe, requis si la session n'est pas déjà autorisée. |
| `payload.factory_template_id` | `string` | Non | UUID du modèle de factory de joueurs à appliquer à la partie. Si absent ou `null`, la partie n'a pas de factory de joueurs. Révision minimale : 2.1 (fonctionnalité `player_factory`). |
| `payload.game_factory_values` | `object` | Non | Valeurs choisies pour les options de la factory de parties du groupe, indexées par l'UUID des options de cette factory (champ `option_id` fourni par `GROUP_FACTORY_GET`). Par défaut : objet vide (toutes les options prennent leur valeur proposée). Sans effet si `group_id` est absent. Révision minimale : 2.1 (fonctionnalité `game_factory`). |
| `payload.attributes` | `object` | Non | Attributs personnalisés de la partie. |

#### Champs (`GAME_CREATE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la création a réussi. |
| `payload.game_id` | `string` | Non | UUID de la partie créée (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.details` | `object` | Non | Précisions sur l'erreur, pour les erreurs liées aux valeurs d'options (`option_id`, et selon le cas `value` et `reason`). Voir le paragraphe "Détails des erreurs liées aux valeurs d'options". Révision minimale : 2.1 (fonctionnalité `game_factory`). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_CREATE_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le rôle de l'utilisateur ne permet pas de créer de partie. |
| `INVALID_DATA` | Paramètres de création invalides. |
| `LIMIT_REACHED` | Le nombre maximum de parties sur le serveur est atteint. |
| `FACTORY_TEMPLATE_NOT_FOUND` | Le modèle de factory indiqué par `factory_template_id` n'existe pas. La partie n'est pas créée. |
| `GROUP_NOT_FOUND` | Le groupe indiqué par `group_id` n'existe pas. |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. |
| `NO_GAME_FACTORY` | Le champ `game_factory_values` a été fourni alors que le groupe n'est pas doté d'une factory de parties. |
| `INVALID_OPTION_VALUE` | Une clé de `game_factory_values` ne correspond à aucune option de la factory (`details.reason` à `UNKNOWN_OPTION`), ou une valeur est de type incompatible (`INCOMPATIBLE_TYPE`) ou non valide (`INVALID_VALUE`) pour son option. |
| `OPTION_VALUE_ALREADY_GIVEN` | Une valeur choisie pour une option unique est déjà portée par une autre partie du groupe. Le champ `details` indique l'option (`option_id`) et la valeur concernées (`value`). |
| `LACKING_OPTION` | Une option absente de `game_factory_values` n'a plus de valeur possible, valeur proposée à `null` (`details.reason` à `NO_AVAILABLE_VALUE`). |

Pour `GAME_CREATE`, les valeurs possibles de `details.reason` sont `UNKNOWN_OPTION`, `INCOMPATIBLE_TYPE`, `INVALID_VALUE` et `NO_AVAILABLE_VALUE` (la raison `ABSENT_FROM_GAME` ne concerne que l'ajout d'une partie existante à un groupe, opération qui ne fait pas l'objet d'une requête du protocole).

---

### Liste des parties

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Récupère la liste des parties disponibles sur le serveur.

Un client de niveau `BASE` peut récupérer les parties d'un groupe protégé en
fournissant `group_password`. L'administrateur du groupe et l'administrateur
du serveur n'ont pas besoin de le fournir.

#### Exemple

```json
{
  "type": "GAME_LIST",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe_optionnel",
    "group_password": "secret_groupe"
  }
}
```

#### Réponse (`GAME_LIST_RESPONSE`)

```json
{
  "type": "GAME_LIST_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "games": [
      {
        "game_id": "uuid_1",
        "name": "Partie A",
        "state": "PENDING",
        "players_count": 2,
        "min_players": 2,
        "max_players": 4,
        "observers_count": 3,
        "max_observers": 10,
        "requires_password": true,
        "has_player_factory": true
      }
    ]
  }
}
```

#### Champs (`GAME_LIST`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `GAME_LIST` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Non | UUID du groupe pour restreindre la liste aux parties de ce groupe uniquement. |
| `payload.group_password` | `string` | Non | Mot de passe du groupe, requis pour lister un groupe protégé avant autorisation. |

#### Champs (`GAME_LIST_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `GAME_LIST_RESPONSE` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.games` | `array` | Non | Liste des objets parties disponibles (en cas de succès). |
| `payload.games[].game_id` | `string` | - | UUID de la partie. |
| `payload.games[].name` | `string` | - | Nom de la partie. |
| `payload.games[].state` | `string` | - | État actuel de la partie (`PENDING`, `PAUSING`, `IN_PROGRESS`, `FINISHED`). |
| `payload.games[].players_count` | `number` | - | Nombre actuel de joueurs. |
| `payload.games[].min_players` | `number` | - | Nombre minimum de joueurs requis pour démarrer la partie (`0` si aucun minimum). Plafonné à `max_players` s'il est supérieur. |
| `payload.games[].max_players` | `number` | - | Nombre maximum de joueurs (ou `null` pour illimité). |
| `payload.games[].observers_count` | `number` | - | Nombre actuel d'observateurs. |
| `payload.games[].max_observers` | `number` | - | Nombre maximum d'observateurs (ou `null` pour illimité). |
| `payload.games[].requires_password` | `boolean` | - | `true` si un mot de passe est requis pour rejoindre. |
| `payload.games[].has_player_factory` | `boolean` | - | `true` si la partie est dotée d'une factory de joueurs. Le client peut alors proposer un formulaire de création de joueur (voir `GAME_FACTORY_GET` et `GAME_FACTORY_JOIN`). Révision minimale : 2.1 (fonctionnalité `player_factory`). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_LIST_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | L'identifiant de groupe spécifié n'existe pas. |
| `INSUFFICIENT_PERMISSIONS` | Le niveau d'accès du client ne permet pas de lister les parties. |

---

### Liste des participants d'une partie

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Récupère les joueurs et les observateurs d'une partie. Lorsque le réglage
serveur `participants_visible_to_all` est activé (voir `SERVER_CONFIG_SET`),
tout client peut utiliser cette requête. Dans le cas contraire, elle est
réservée à un administrateur du serveur (niveau `ADMIN`), à un administrateur
d'un groupe contenant la partie (niveau `GROUP_ADMIN`) et au créateur de la
partie, c'est-à-dire la session qui l'a créée ou, si cette session était
authentifiée, le même utilisateur depuis n'importe quelle session.

Lorsque la partie possède un formulaire de création de joueur, chaque
participant ayant le rôle `PLAYER` porte également les valeurs choisies pour
les options du formulaire, dans leur ordre de définition.

#### Exemple
```json
{
  "type": "GAME_PARTICIPANTS_LIST",
  "version": 2,
  "payload": {
    "game_id": "game_uuid"
  }
}
```
#### Réponse (`GAME_PARTICIPANTS_LIST_RESPONSE`)
```json
{
  "type": "GAME_PARTICIPANTS_LIST_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "game_id": "game_uuid",
    "participants": [
      {
        "player_id": "player_uuid",
        "name": "Alice",
        "role": "PLAYER",
        "options": [
          {
            "option_id": "option_uuid",
            "name": "Colour",
            "value": "white",
            "target": "STATIC",
            "attribute": null,
            "hide": false
          }
        ]
      }
    ]
  }
}
```
#### Champs (`GAME_PARTICIPANTS_LIST`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_PARTICIPANTS_LIST"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie dont les participants sont demandés. |

#### Champs (`GAME_PARTICIPANTS_LIST_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_PARTICIPANTS_LIST_RESPONSE"` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.game_id` | `string` | Non | UUID de la partie (en cas de succès). |
| `payload.participants` | `array` | Non | Joueurs et observateurs de la partie (en cas de succès). |
| `payload.participants[].player_id` | `string` | - | UUID du joueur. |
| `payload.participants[].name` | `string` | - | Nom du joueur. |
| `payload.participants[].role` | `string` | - | Rôle du joueur dans la partie (`PLAYER` ou `OBSERVER`). |
| `payload.participants[].options` | `array` | Non | Valeurs choisies dans le formulaire de création de joueur, pour un joueur d'une partie qui en possède un. |
| `payload.participants[].options[].option_id` | `string` | - | Identifiant de l'option. |
| `payload.participants[].options[].name` | `string` | - | Nom de l'option. |
| `payload.participants[].options[].value` | `any` | - | Valeur choisie par le joueur pour l'option. |
| `payload.participants[].options[].target` | `string` | - | Emplacement de la valeur dans le joueur (`ATTRIBUTE`, `STATIC` ou `DYNAMIC`). |
| `payload.participants[].options[].attribute` | `string` | Non | Attribut du joueur recevant la valeur, ou `null` lorsque la cible n'est pas `ATTRIBUTE`. |
| `payload.participants[].options[].hide` | `boolean` | Non | `true` si l'option est masquée du formulaire de création du joueur. Par défaut : `false`. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Non | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_PARTICIPANTS_LIST_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `INSUFFICIENT_PERMISSIONS` | Les participants ne sont pas visibles par tous, et le client n'est ni administrateur du serveur, ni administrateur d'un groupe contenant la partie, ni créateur de la partie. |

---

### Rejoindre ou observer une partie

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Permet à l'utilisateur de rejoindre une partie, soit pour y jouer, soit pour l'observer.

Si l'identifiant du joueur (`player_id`) n'est pas précisé dans la requête, le serveur utilise automatiquement le **joueur par défaut** associé à la session. Si aucun joueur par défaut n'est défini, une erreur `PLAYER_NOT_FOUND` est retournée.

Un joueur ne peut participer qu'à une seule partie : si le joueur désigné participe déjà à une partie (y compris une partie terminée), la requête échoue avec `ALREADY_IN_GAME`. Pour participer à une autre partie, le client doit créer un nouvel objet **Joueur** (`PLAYER_CREATE`).

Si la partie est dotée d'une factory de joueurs et que le rôle demandé est `PLAYER`, le serveur vérifie que le joueur respecte les contraintes de la factory : présence d'une valeur pour chaque option, compatibilité de son type, validité, et unicité parmi les joueurs de la partie pour les options uniques. Ces contrôles ne s'appliquent pas aux observateurs. Pour créer un joueur conforme à la factory et le faire rejoindre la partie en une seule opération, il est recommandé d'utiliser la requête `GAME_FACTORY_JOIN`.

#### Exemple

```json
{
  "type": "GAME_JOIN",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "player_id": "uuid_du_joueur",
    "role": "PLAYER",
    "password": "partie_privee"
  }
}
```

#### Réponse (`GAME_JOIN_RESPONSE`)

```json
{
  "type": "GAME_JOIN_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Joined game successfully"
  }
}
```

#### Champs (`GAME_JOIN`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.game_id` | `string` | Oui | UUID de la partie à rejoindre. |
| `payload.player_id` | `string` | Non | UUID du joueur (`Player`) qui rejoint la partie (par défaut : le joueur par défaut de la session). |
| `payload.role` | `string` | Oui | Rôle souhaité : `PLAYER` (Joueur) ou `OBSERVER` (Observateur). |
| `payload.password` | `string` | Non | Mot de passe pour rejoindre la partie (si requis). |
| `payload.group_password` | `string` | Non | Mot de passe d'un groupe protégé contenant la partie (si requis). |

#### Champs (`GAME_JOIN_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'opération a réussi. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.details` | `object` | Non | Précisions sur l'erreur, pour les erreurs liées aux valeurs d'options de la factory de la partie. Voir le paragraphe "Détails des erreurs liées aux valeurs d'options". Révision minimale : 2.1. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_JOIN_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `INVALID_PASSWORD` | Le mot de passe de la partie est incorrect. |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. |
| `AUTHENTICATION_REQUIRED` | Un utilisateur authentifié est requis pour rejoindre une partie comme joueur. |
| `GAME_FULL` | Le nombre maximum de joueurs (pour `PLAYER`) ou d'observateurs (pour `OBSERVER`) est atteint. |
| `ALREADY_IN_GAME` | Le joueur participe déjà à cette partie ou à une autre partie (un objet **Joueur** ne peut participer qu'à une seule partie). |
| `GAME_ALREADY_STARTED` | La partie a déjà commencé et n'accepte plus de nouveaux joueurs (n'affecte pas les observateurs). |
| `INSUFFICIENT_PERMISSIONS` | Le niveau d'accès de l'utilisateur est insuffisant pour le rôle demandé (ex: `BASE` demandant `PLAYER`). |
| `PLAYER_NOT_FOUND` | L'identifiant du joueur est manquant et aucun joueur par défaut n'est défini pour la session, ou l'identifiant spécifié n'a pas été trouvé sur le serveur. |
| `LACKING_OPTION` | La partie est dotée d'une factory de joueurs, et le joueur ne porte pas de valeur pour l'une de ses options (`details.reason` à `ABSENT_FROM_PLAYER`). Voir le paragraphe "Détails des erreurs liées aux valeurs d'options". |
| `INVALID_OPTION_VALUE` | La partie est dotée d'une factory de joueurs, et le joueur porte, pour l'une de ses options, une valeur de type incompatible (`details.reason` à `INCOMPATIBLE_TYPE`) ou non valide (`details.reason` à `INVALID_VALUE`). Voir le paragraphe "Détails des erreurs liées aux valeurs d'options". |
| `OPTION_VALUE_ALREADY_GIVEN` | La partie est dotée d'une factory de joueurs, et le joueur porte, pour une option unique, une valeur déjà portée par un autre joueur de la partie. Le champ `details` indique l'option (`option_id`) et la valeur concernées (`value`). |

---

### Création d'un joueur à partir de la factory d'une partie

Les deux requêtes suivantes permettent à un client de proposer à l'utilisateur un formulaire de création de joueur construit à partir de la factory de joueurs d'une partie, puis de transmettre ses choix au serveur.

#### Représentation d'une option

Les options d'une factory de joueurs, comme celles d'un modèle (voir les messages de gestion des modèles de factory), sont représentées par l'objet JSON suivant:

```json
{
  "option_id": "uuid_option",
  "type": "LIST",
  "name": "Couleur",
  "description": "Couleur des pièces",
  "default": "%%RANDOM_CHOICE%%",
  "min": null,
  "max": null,
  "step": 1,
  "choices": ["blanc", "noir"],
  "unicity": true,
  "hide": false,
  "target": "STATIC",
  "attribute": null,
  "key": "Couleur"
}
```

| Champ | Type JSON | Description |
|---|---|---|
| `option_id` | `string` | UUID de l'option. Les options d'une factory ont des UUID distincts de ceux des options du modèle dont elles sont issues. |
| `type` | `string` | Type de l'option : `CHECK`, `RANGE`, `LIST` ou `TEXT`. |
| `name` | `string` | Nom de l'option, destiné à être affiché à l'utilisateur. |
| `description` | `string` | Description de l'option. |
| `default` | `boolean`\|`number`\|`string`\|`null` | Valeur par défaut brute de l'option. Elle peut contenir des constantes d'exécution non évaluées (ex : `"%%USERNAME%%"`). La valeur `null` signifie "première valeur disponible" : `false` pour une option `CHECK`, `min` (ou à défaut la valeur possible la plus proche de `0`) pour une option `RANGE`, le premier élément de `choices` pour une option `LIST`, et `""` (chaîne vide) pour une option `TEXT`. Pour pré-remplir un formulaire, utiliser plutôt le champ `proposed_value` fourni par `GAME_FACTORY_GET`. |
| `min` | `number`\|`null` | Valeur minimale (options `RANGE`). `null` si pas de minimum. |
| `max` | `number`\|`null` | Valeur maximale (options `RANGE`). `null` si pas de maximum. |
| `step` | `number` | Incrément entre deux valeurs possibles (options `RANGE`). |
| `choices` | `array` | Liste des choix possibles (options `LIST`). |
| `unicity` | `boolean` | `true` si une valeur ne peut être portée que par un seul joueur de la partie. |
| `hide` | `boolean` | `true` si l'option doit être masquée dans le formulaire de création du joueur. Elle est alors utilisée par la partie logique du jeu, mais n'a pas à être initialisée par l'utilisateur. N'est significatif que pour les options dont `target` vaut `STATIC` ou `DYNAMIC` : pour les options `ATTRIBUTE`, le champ est ignoré. |
| `target` | `string` | Emplacement de la valeur dans l'objet **Joueur** : `ATTRIBUTE` (attribut du joueur désigné par le champ `attribute`), `STATIC` (dictionnaire `static_state`) ou `DYNAMIC` (dictionnaire `dynamic_state`). |
| `attribute` | `string`\|`null` | Nom de l'attribut du joueur lorsque `target` vaut `ATTRIBUTE` (seule valeur possible pour l'instant : `"name"`). `null` sinon. |
| `key` | `string` | Clé figée de l'option : clé sous laquelle la valeur est rangée dans `static_state` ou `dynamic_state`. Lecture seule. |

#### Détails des erreurs liées aux valeurs d'options

Lorsqu'une requête échoue en raison de la valeur d'une option (codes `INVALID_OPTION_VALUE`, `OPTION_VALUE_ALREADY_GIVEN` et `LACKING_OPTION`), la réponse comporte un champ `payload.details` précisant l'erreur:

| Champ | Type JSON | Codes concernés | Description |
|---|---|---|---|
| `details.option_id` | `string` | Tous | UUID de l'option concernée. Pour `INVALID_OPTION_VALUE` avec la raison `UNKNOWN_OPTION`, il s'agit de la clé transmise par le client, qui ne correspond à aucune option. |
| `details.value` | `boolean`\|`number`\|`string`\|`null` | `INVALID_OPTION_VALUE`, `OPTION_VALUE_ALREADY_GIVEN` | Valeur en cause. |
| `details.reason` | `string` | `INVALID_OPTION_VALUE`, `LACKING_OPTION` | Raison de l'erreur (voir ci-dessous). |

Valeurs possibles de `details.reason`:

| Code | Raison | Description |
|---|---|---|
| `INVALID_OPTION_VALUE` | `UNKNOWN_OPTION` | La clé transmise dans `values` ne correspond à aucune option de la factory. |
| `INVALID_OPTION_VALUE` | `INCOMPATIBLE_TYPE` | Le type de la valeur n'est compatible avec celui de l'option, ni directement ni par conversion. |
| `INVALID_OPTION_VALUE` | `INVALID_VALUE` | La valeur est en dehors des bornes `min` / `max`, ne correspond pas à un incrément `step`, ou est absente de `choices`. |
| `LACKING_OPTION` | `ABSENT_FROM_PLAYER` | Le joueur qui rejoint la partie ne porte pas de valeur pour cette option. |
| `LACKING_OPTION` | `NO_AVAILABLE_VALUE` | Aucune valeur n'a été fournie pour cette option et il n'existe plus de valeur possible (par exemple, toutes les couleurs sont déjà prises). |

---

#### Consultation de la factory d'une partie

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`  
**Révision minimale :** 2.1 (fonctionnalité `player_factory`)

Fournit la description complète de la factory de joueurs d'une partie, afin que le client puisse construire le formulaire de création d'un joueur. Pour chaque option, le serveur fournit en plus les valeurs déjà prises par les joueurs de la partie (`exclusions`) et la valeur proposée (`proposed_value`), calculée pour la session du client : les constantes d'exécution de source "Contexte" (`%%USERNAME%%`, `%%CLIENTADDRESS%%`, `%%SERVERNAME%%`, `%%SERVERADDRESS%%`) sont évaluées à partir de la session et de la connexion du client. Le contexte n'est jamais fourni par le client.

Le formulaire servant à rejoindre la partie, la requête est soumise aux mêmes mots de passe que `GAME_JOIN` : mot de passe de la partie si elle est privée, et mot de passe du groupe si la partie appartient à un groupe protégé et que la session n'est pas déjà autorisée.

Une consultation réussie abonne la session aux notifications `GAME_FACTORY_UPDATED` de cette partie (voir la notification correspondante).

Les options dont le champ `hide` vaut `true` ne doivent pas être affichées dans le formulaire de création du joueur : leur valeur proposée est utilisée telle quelle, ce qui permet à la partie logique du jeu de s'appuyer sur des attributs que l'utilisateur n'a pas à initialiser.

##### Exemple

```json
{
  "type": "GAME_FACTORY_GET",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "password": "partie_privee"
  }
}
```

##### Réponse (`GAME_FACTORY_GET_RESPONSE`)

```json
{
  "type": "GAME_FACTORY_GET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "game_id": "uuid_de_la_partie",
    "factory_id": "uuid_de_la_factory",
    "options": [
      {
        "option_id": "uuid_option",
        "type": "LIST",
        "name": "Couleur",
        "description": "Couleur des pièces",
        "default": "%%RANDOM_CHOICE%%",
        "min": null,
        "max": null,
        "step": 1,
        "choices": ["blanc", "noir"],
        "unicity": true,
        "hide": false,
        "target": "STATIC",
        "attribute": null,
        "key": "Couleur",
        "exclusions": ["blanc"],
        "proposed_value": "noir"
      }
    ],
    "message": "Player factory retrieved successfully"
  }
}
```

##### Champs (`GAME_FACTORY_GET`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_FACTORY_GET"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie. |
| `payload.password` | `string` | Non | Mot de passe de la partie (si requis). |
| `payload.group_password` | `string` | Non | Mot de passe d'un groupe protégé contenant la partie (si requis). |

##### Champs (`GAME_FACTORY_GET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.game_id` | `string` | Non | UUID de la partie (en cas de succès). |
| `payload.factory_id` | `string` | Non | UUID de la factory de joueurs de la partie (en cas de succès). |
| `payload.options` | `array` | Non | Options de la factory, dans leur ordre de définition (en cas de succès). Chaque option suit la représentation décrite ci-dessus, complétée des champs `exclusions` et `proposed_value`. |
| `payload.options[].exclusions` | `array` | - | Valeurs déjà portées par les joueurs de la partie pour cette option, calculées au moment de la requête. Liste vide pour une option non unique. |
| `payload.options[].proposed_value` | `boolean`\|`number`\|`string`\|`null` | - | Valeur proposée pour cette option, après évaluation des constantes d'exécution et prise en compte des exclusions. `null` s'il n'existe plus de valeur possible. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

##### Codes d'erreur (`GAME_FACTORY_GET_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `NO_PLAYER_FACTORY` | La partie n'est pas dotée d'une factory de joueurs. |
| `INVALID_PASSWORD` | Le mot de passe de la partie est absent ou incorrect. |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. |

---

#### Création d'un joueur et arrivée dans la partie

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `PLAYER`  
**Révision minimale :** 2.1 (fonctionnalité `player_factory`)

Crée un objet **Joueur** à partir de la factory de joueurs d'une partie et des valeurs choisies par l'utilisateur, et le fait rejoindre la partie en tant que joueur, en une seule opération. Si l'arrivée dans la partie échoue, aucun joueur n'est créé. Comme pour `GAME_JOIN` avec le rôle `PLAYER`, un utilisateur authentifié est requis.

Les valeurs choisies sont indexées par l'UUID des options de la factory (champ `option_id` fourni par `GAME_FACTORY_GET`). Une option absente prend sa valeur proposée, recalculée au moment de la requête : les tirages aléatoires et la date courante peuvent alors différer de ceux présentés à l'utilisateur. Il est donc recommandé au client de transmettre explicitement les valeurs qu'il a affichées. Les valeurs transmises ne sont jamais évaluées comme des constantes d'exécution.

En cas de succès, le joueur créé est rattaché à la session comme avec `PLAYER_CREATE` : son identifiant est ajouté à la liste `players_id` de l'utilisateur authentifié, et il peut être désigné comme joueur par défaut de la session (`is_default`). La session est désabonnée des notifications `GAME_FACTORY_UPDATED` de la partie.

##### Exemple

```json
{
  "type": "GAME_FACTORY_JOIN",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "values": {
      "uuid_option": "noir"
    },
    "password": "partie_privee",
    "is_default": false
  }
}
```

##### Réponse (`GAME_FACTORY_JOIN_RESPONSE`)

```json
{
  "type": "GAME_FACTORY_JOIN_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "player_id": "uuid_du_joueur_cree",
    "name": "alice",
    "static_attributes": {
      "Couleur": "noir"
    },
    "dynamic_attributes": {},
    "message": "Player created and joined game successfully"
  }
}
```

##### Champs (`GAME_FACTORY_JOIN`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_FACTORY_JOIN"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie à rejoindre. |
| `payload.values` | `object` | Non | Valeurs choisies, indexées par l'UUID des options de la factory. Par défaut : objet vide (toutes les options prennent leur valeur proposée). |
| `payload.password` | `string` | Non | Mot de passe pour rejoindre la partie (si requis). |
| `payload.group_password` | `string` | Non | Mot de passe d'un groupe protégé contenant la partie (si requis). |
| `payload.is_default` | `boolean` | Non | Si `true`, le joueur créé devient le joueur par défaut de la session (`true` par défaut s'il s'agit du premier joueur de la session). |

##### Champs (`GAME_FACTORY_JOIN_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le joueur a été créé et a rejoint la partie. |
| `payload.player_id` | `string` | Non | UUID du joueur créé (en cas de succès). |
| `payload.name` | `string` | Non | Nom attribué au joueur (en cas de succès). |
| `payload.static_attributes` | `object` | Non | Contenu du dictionnaire `static_state` du joueur créé (en cas de succès). |
| `payload.dynamic_attributes` | `object` | Non | Contenu du dictionnaire `dynamic_state` du joueur créé (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.details` | `object` | Non | Précisions sur l'erreur, pour les erreurs liées aux valeurs d'options (`option_id`, et selon le cas `value` et `reason`). Voir le paragraphe "Détails des erreurs liées aux valeurs d'options". |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

##### Codes d'erreur (`GAME_FACTORY_JOIN_RESPONSE`)

Les codes d'erreur de `GAME_JOIN_RESPONSE` s'appliquent (à l'exception de `PLAYER_NOT_FOUND` et `ALREADY_IN_GAME`, sans objet puisque le joueur est créé par la requête), ainsi que les suivants:

| Code | Description |
|---|---|
| `NO_PLAYER_FACTORY` | La partie n'est pas dotée d'une factory de joueurs. |
| `INVALID_OPTION_VALUE` | Une clé de `values` ne correspond à aucune option de la factory (`details.reason` à `UNKNOWN_OPTION`), ou une valeur est de type incompatible (`INCOMPATIBLE_TYPE`) ou non valide (`INVALID_VALUE`) pour son option. |
| `OPTION_VALUE_ALREADY_GIVEN` | Une valeur choisie pour une option unique est déjà portée par un autre joueur de la partie. Le champ `details` indique l'option (`option_id`) et la valeur concernées (`value`). |
| `LACKING_OPTION` | Une option absente de `values` n'a plus de valeur possible, valeur proposée à `null` (`details.reason` à `NO_AVAILABLE_VALUE`). |

Le détail des champs de `payload.details` est décrit au paragraphe "Détails des erreurs liées aux valeurs d'options".

---

#### Notification de mise à jour de la factory d'une partie

**Direction :** Serveur → Client  
**Diffusion :** Sessions abonnées à la factory de la partie  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Révision minimale :** 2.1 (fonctionnalité `player_factory`)

Informe les clients qui préparent un formulaire de création de joueur que les valeurs déjà prises dans la partie ont changé, afin qu'ils puissent mettre à jour les choix présentés à l'utilisateur. Ainsi, lorsqu'un premier joueur choisit "blanc" dans une partie d'échecs, les autres utilisateurs en train de remplir le formulaire voient immédiatement que seul "noir" reste disponible.

La notification est envoyée chaque fois qu'un joueur rejoint la partie (`GAME_JOIN` avec le rôle `PLAYER`, ou `GAME_FACTORY_JOIN`) ou la quitte (`GAME_LEAVE`, exclusion, suppression du compte utilisateur), lorsque la partie est dotée d'une factory de joueurs. L'arrivée ou le départ d'un observateur ne déclenche pas de notification.

Une session est abonnée à la factory d'une partie dès qu'elle a consulté cette factory avec succès (`GAME_FACTORY_GET`). L'abonnement prend fin :
- après une requête `GAME_FACTORY_JOIN` réussie sur cette partie ;
- après une consultation réussie de la factory d'une autre partie (une session n'est abonnée qu'à une seule factory à la fois) ;
- lorsque la partie quitte l'état `PENDING` (aucun nouveau joueur ne pouvant plus la rejoindre), ou est supprimée ;
- à la fermeture de la session.

Seules les exclusions sont transmises : les valeurs proposées dépendent du contexte de chaque session (constantes d'exécution) et ne sont pas recalculées par la notification. Si le client souhaite une nouvelle valeur proposée, il peut consulter à nouveau la factory avec `GAME_FACTORY_GET`.

##### Exemple

```json
{
  "type": "GAME_FACTORY_UPDATED",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "options": [
      {
        "option_id": "uuid_option",
        "exclusions": ["blanc"]
      }
    ]
  }
}
```

##### Champs (`GAME_FACTORY_UPDATED`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_FACTORY_UPDATED"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |
| `payload.options` | `array` | Oui | Nouvelles exclusions des options uniques de la factory. Les options non uniques n'y figurent pas. |
| `payload.options[].option_id` | `string` | Oui | UUID de l'option. |
| `payload.options[].exclusions` | `array` | Oui | Valeurs désormais portées par les joueurs de la partie pour cette option. |

---

### Quitter une partie

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Permet à un joueur ou un observateur de quitter une partie en cours. Cette requête n'est autorisée que si le `player_id` spécifié correspond à un joueur associé à la session du client.

#### Exemple

```json
{
  "type": "GAME_LEAVE",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "player_id": "uuid_du_joueur"
  }
}
```

#### Réponse (`GAME_LEAVE_RESPONSE`)

```json
{
  "type": "GAME_LEAVE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Left game successfully"
  }
}
```

#### Champs (`GAME_LEAVE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_LEAVE"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie à quitter. |
| `payload.player_id` | `string` | Oui | UUID du joueur (`Player`) qui quitte la partie. |

#### Champs (`GAME_LEAVE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'opération a réussi. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_LEAVE_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `PLAYER_NOT_FOUND` | Le joueur spécifié n'existe pas ou n'appartient pas à la session du client. |
| `NOT_IN_GAME` | Le joueur n'est pas présent dans cette partie. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour faire quitter ce joueur (s'il n'est pas associé à la session). |

---

### Contrôle de la partie

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE` (session client créatrice de la partie) ou `GROUP_ADMIN`

Permet de modifier l'état d'avancement de la partie (démarrage, pause, etc.).

#### Exemple

```json
{
  "type": "GAME_CONTROL",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "player_id": "uuid_du_joueur",
    "action": "START"
  }
}
```

#### Actions possibles

- `START` : Démarre la partie.
- `PAUSE` : Met la partie en pause.
- `RESUME` : Reprend une partie en pause.
- `STOP` : Arrête définitivement la partie.

#### Réponse (`GAME_CONTROL_RESPONSE`)

```json
{
  "type": "GAME_CONTROL_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Action START executed successfully"
  }
}
```

#### Champs (`GAME_CONTROL`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_CONTROL"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie à contrôler. |
| `payload.player_id` | `string` | Oui | UUID du joueur effectuant l'action (doit avoir les permissions). |
| `payload.action` | `string` | Oui | Action à effectuer (`START`, `PAUSE`, `RESUME`, `STOP`). |

#### Champs (`GAME_CONTROL_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'action a été exécutée avec succès. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_CONTROL_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `PLAYER_NOT_FOUND` | Le joueur spécifié n'existe pas. |
| `INVALID_ACTION` | L'action demandée n'est pas reconnue. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour contrôler cette partie. |
| `GAME_ALREADY_STARTED` | Échec de `START` car la partie est déjà en cours ou en pause. |
| `NOT_ENOUGH_PLAYERS` | Échec de `START` car le nombre de joueurs est inférieur au minimum requis (`min_players`). Le message indique le nombre de joueurs requis et le nombre actuel. |
| `GAME_NOT_STARTED` | Échec de `PAUSE`, `RESUME` ou `STOP` car la partie n'est pas dans l'état requis. |

---

### Ordre des joueurs (Partie au tour par tour)

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE` (session client créatrice de la partie) ou `GROUP_ADMIN`

Permet de modifier l'ordre de passage des joueurs dans une partie configurée comme étant au tour par tour.

#### Exemple (Inversion de l'ordre)

```json
{
  "type": "GAME_PLAYER_ORDER",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "action": "REVERSE"
  }
}
```

#### Exemple (Définition du rang d'un joueur)

```json
{
  "type": "GAME_PLAYER_ORDER",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "action": "SET_RANK",
    "target_player_id": "uuid_du_joueur_a_deplacer",
    "rank": 0
  }
}
```

#### Réponse (`GAME_PLAYER_ORDER_RESPONSE`)

```json
{
  "type": "GAME_PLAYER_ORDER_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Player order updated successfully"
  }
}
```

#### Champs (`GAME_PLAYER_ORDER`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_PLAYER_ORDER"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |
| `payload.action` | `string` | Oui | Action : `REVERSE` (inverse l'ordre actuel) ou `SET_RANK` (déplace un joueur). |
| `payload.target_player_id` | `string` | Non | UUID du joueur à déplacer (requis pour `SET_RANK`). |
| `payload.rank` | `number` | Non | Nouvel index (0-based) du joueur (requis pour `SET_RANK`). |

#### Champs (`GAME_PLAYER_ORDER_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'ordre a été modifié avec succès. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_PLAYER_ORDER_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `GAME_NOT_TURN_BASED` | La partie n'est pas configurée pour le tour par tour. |
| `GAME_FINISHED` | La partie est déjà terminée. |
| `PLAYER_NOT_FOUND` | Le joueur cible spécifié n'existe pas dans cette partie. |
| `INVALID_RANK` | Le rang spécifié est en dehors des limites (ex: négatif ou supérieur au nombre de joueurs). |
| `INVALID_ACTION` | L'action spécifiée n'est pas reconnue. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour modifier l'ordre. |

---

## Messages de gestion des modèles de factory

Cette section décrit les messages permettant de consulter et de gérer les modèles de factory détenus par le serveur. Deux types de modèles sont pris en charge, distingués par le champ `factory_type` :

- `player_factory` : modèles de factory de joueurs (`PlayerFactoryTemplate`), qui définissent un ensemble d'options de personnalisation des joueurs. Un modèle est choisi à la création d'une partie (champ `factory_template_id` de `GAME_CREATE`), qui reçoit alors une factory de joueurs construite à partir d'une copie de ses options.
- `game_factory` : modèles de factory de parties (`GameFactoryTemplate`), qui définissent un ensemble d'options de création des parties d'un groupe. Un modèle est choisi à la création d'un groupe (champ `game_factory_template_id` de `GROUP_CREATE`) ou appliqué à un groupe existant (`GROUP_FACTORY_SET`), qui reçoit alors une factory de parties construite à partir d'une copie de ses options.

Le champ `factory_type` est optionnel et vaut `player_factory` par défaut, ce qui préserve la compatibilité des clients de révision 2.1 qui ne connaissent que les factories de joueurs. Un client qui souhaite accéder aux modèles de factory de parties doit fournir la valeur `game_factory` ; dans le cas contraire, le modèle recherché est considéré comme inexistant (`FACTORY_TEMPLATE_NOT_FOUND`).

Les modèles sont communs à l'ensemble du serveur. Tout client de niveau `BASE` peut les consulter, mais seul un administrateur du serveur (niveau `ADMIN`) peut les créer, les modifier ou les supprimer. Lorsque la persistance est activée, les modèles sont sauvegardés et restaurés avec les autres données du serveur. Leur création, leur modification et leur suppression sont enregistrées dans le journal d'audit du serveur (actions `FACTORY_TEMPLATE_CREATE`, `FACTORY_TEMPLATE_UPDATE` et `FACTORY_TEMPLATE_DELETE`).

Les options d'un modèle suivent la représentation décrite au paragraphe "Représentation d'une option" (voir les messages de création d'un joueur à partir de la factory d'une partie). Pour un modèle de factory de parties, les champs `target` et `attribute` désignent un attribut de l'objet **Partie** : voir le paragraphe "Représentation d'une option de factory de parties" des messages de gestion des groupes.

### Liste des modèles de factory

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`  
**Révision minimale :** 2.1 (fonctionnalités `player_factory` et `game_factory`)

Récupère la liste des modèles de factory disponibles sur le serveur, par exemple pour proposer à l'utilisateur le choix du modèle lors de la création d'une partie (modèles `player_factory`) ou lors de la configuration d'un groupe (modèles `game_factory`). Le champ optionnel `factory_type` restreint la liste à un type de modèle ; il vaut `player_factory` par défaut.

#### Exemple

```json
{
  "type": "FACTORY_TEMPLATE_LIST",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`FACTORY_TEMPLATE_LIST_RESPONSE`)

```json
{
  "type": "FACTORY_TEMPLATE_LIST_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "templates": [
      {
        "template_id": "uuid_du_modele",
        "factory_type": "player_factory",
        "name": "Échecs",
        "options_count": 2
      }
    ],
    "message": "Factory templates retrieved successfully"
  }
}
```

#### Champs (`FACTORY_TEMPLATE_LIST`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"FACTORY_TEMPLATE_LIST"` |
| `version` | `number` | Oui | `2` |
| `payload.factory_type` | `string` | Non | Type de modèle à lister : `player_factory` ou `game_factory`. Par défaut : `player_factory`. Révision minimale : 2.1 (fonctionnalité `game_factory` pour la valeur `game_factory`). |

#### Champs (`FACTORY_TEMPLATE_LIST_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.templates` | `array` | Non | Liste des modèles disponibles (en cas de succès). |
| `payload.templates[].template_id` | `string` | - | UUID du modèle. |
| `payload.templates[].factory_type` | `string` | - | Type du modèle : `player_factory` ou `game_factory`. |
| `payload.templates[].name` | `string` | - | Nom du modèle. |
| `payload.templates[].options_count` | `number` | - | Nombre d'options du modèle. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`FACTORY_TEMPLATE_LIST_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le niveau d'accès du client ne permet pas de lister les modèles. |

---

### Consultation d'un modèle de factory

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`  
**Révision minimale :** 2.1 (fonctionnalités `player_factory` et `game_factory`)

Récupère la définition complète d'un modèle de factory, par exemple pour présenter à l'utilisateur un aperçu des options du modèle avant de l'appliquer à une nouvelle partie ou à un groupe. Le type de modèle est indiqué par le champ `factory_type`, qui vaut `player_factory` par défaut. Les valeurs par défaut sont fournies brutes : les constantes d'exécution ne sont évaluées qu'au niveau de la factory d'une partie (voir `GAME_FACTORY_GET`) ou d'un groupe (voir `GROUP_FACTORY_GET`).

#### Exemple

```json
{
  "type": "FACTORY_TEMPLATE_GET",
  "version": 2,
  "payload": {
    "template_id": "uuid_du_modele",
    "factory_type": "player_factory"
  }
}
```

#### Réponse (`FACTORY_TEMPLATE_GET_RESPONSE`)

```json
{
  "type": "FACTORY_TEMPLATE_GET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "template_id": "uuid_du_modele",
    "factory_type": "player_factory",
    "name": "Échecs",
    "options": [
      {
        "option_id": "uuid_option",
        "type": "LIST",
        "name": "Couleur",
        "description": "Couleur des pièces",
        "default": "%%RANDOM_CHOICE%%",
        "min": null,
        "max": null,
        "step": 1,
        "choices": ["blanc", "noir"],
        "unicity": true,
        "hide": false,
        "target": "STATIC",
        "attribute": null,
        "key": "Couleur"
      }
    ],
    "message": "Factory template retrieved successfully"
  }
}
```

#### Champs (`FACTORY_TEMPLATE_GET`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"FACTORY_TEMPLATE_GET"` |
| `version` | `number` | Oui | `2` |
| `payload.template_id` | `string` | Oui | UUID du modèle. |
| `payload.factory_type` | `string` | Non | Type du modèle : `player_factory` ou `game_factory`. Par défaut : `player_factory`. Révision minimale : 2.1 (fonctionnalité `game_factory` pour la valeur `game_factory`). |

#### Champs (`FACTORY_TEMPLATE_GET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.template_id` | `string` | Non | UUID du modèle (en cas de succès). |
| `payload.factory_type` | `string` | Non | Type du modèle : `player_factory` ou `game_factory` (en cas de succès). |
| `payload.name` | `string` | Non | Nom du modèle (en cas de succès). |
| `payload.options` | `array` | Non | Options du modèle, dans leur ordre de définition (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`FACTORY_TEMPLATE_GET_RESPONSE`)

| Code | Description |
|---|---|
| `FACTORY_TEMPLATE_NOT_FOUND` | Le modèle spécifié n'existe pas. |

---

### Création d'un modèle de factory

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`  
**Révision minimale :** 2.1 (fonctionnalités `player_factory` et `game_factory`)

Crée un nouveau modèle de factory à partir d'une définition complète, du type indiqué par le champ `factory_type` (`PlayerFactoryTemplate` ou `GameFactoryTemplate` ; `player_factory` par défaut). Les options sont transmises sans `option_id` ni `key` : le serveur génère l'UUID de chaque option, et sa clé figée correspond au nom de l'option. Les options sont ajoutées au modèle dans l'ordre de la liste, selon les règles de la méthode `add_option` de la classe correspondante (contrôle de similitude, remplacement d'une option associée à un même attribut direct de l'objet concerné par une option ultérieure de la liste). Pour un modèle de factory de parties, les champs `target` et `attribute` désignent un attribut de l'objet **Partie** : voir le paragraphe "Représentation d'une option de factory de parties" des messages de gestion des groupes.

La création est atomique : si l'une des options est rejetée, aucun modèle n'est créé.

#### Exemple

```json
{
  "type": "FACTORY_TEMPLATE_CREATE",
  "version": 2,
  "payload": {
    "factory_type": "player_factory",
    "name": "Échecs",
    "options": [
      {
        "type": "LIST",
        "name": "Couleur",
        "description": "Couleur des pièces",
        "choices": ["blanc", "noir"],
        "default": "%%RANDOM_CHOICE%%",
        "unicity": true,
        "hide": false,
        "target": "STATIC"
      },
      {
        "type": "TEXT",
        "name": "Pseudo",
        "default": "%%USERNAME%%",
        "unicity": true,
        "hide": false,
        "target": "ATTRIBUTE",
        "attribute": "name"
      }
    ]
  }
}
```

#### Réponse (`FACTORY_TEMPLATE_CREATE_RESPONSE`)

```json
{
  "type": "FACTORY_TEMPLATE_CREATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "template_id": "uuid_du_modele",
    "option_ids": ["uuid_option_couleur", "uuid_option_pseudo"],
    "message": "Factory template created successfully"
  }
}
```

#### Champs (`FACTORY_TEMPLATE_CREATE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"FACTORY_TEMPLATE_CREATE"` |
| `version` | `number` | Oui | `2` |
| `payload.factory_type` | `string` | Non | Type du modèle : `player_factory` ou `game_factory`. Par défaut : `player_factory`. Révision minimale : 2.1 (fonctionnalité `game_factory` pour la valeur `game_factory`). |
| `payload.name` | `string` | Oui | Nom du modèle. Il est fortement recommandé qu'il soit unique sur le serveur. |
| `payload.options` | `array` | Oui | Options du modèle, dans l'ordre souhaité. Peut être vide. |
| `payload.options[].type` | `string` | Oui | Type de l'option : `CHECK`, `RANGE`, `LIST` ou `TEXT`. |
| `payload.options[].name` | `string` | Oui | Nom de l'option. Il devient sa clé figée. |
| `payload.options[].description` | `string` | Non | Description de l'option. Par défaut : chaîne vide. |
| `payload.options[].default` | `boolean`\|`number`\|`string`\|`null` | Non | Valeur par défaut, pouvant contenir des constantes d'exécution. Par défaut : `null`, qui signifie "première valeur disponible" (voir le paragraphe "Représentation d'une option"). |
| `payload.options[].min` | `number`\|`null` | Non | Valeur minimale (options `RANGE`). Par défaut : `null`. |
| `payload.options[].max` | `number`\|`null` | Non | Valeur maximale (options `RANGE`). Par défaut : `null`. |
| `payload.options[].step` | `number` | Non | Incrément (options `RANGE`). Par défaut : `1`. |
| `payload.options[].choices` | `array` | Non | Choix possibles (options `LIST`). Par défaut : liste vide. |
| `payload.options[].unicity` | `boolean` | Non | `true` si une valeur ne peut être portée que par un seul objet concerné : un seul joueur de la partie pour un modèle de factory de joueurs, une seule partie du groupe pour un modèle de factory de parties. Par défaut : `false`. |
| `payload.options[].hide` | `boolean` | Non | `true` si l'option doit être masquée dans le formulaire de création du joueur (factory de joueurs) ou de la partie (factory de parties). Elle est alors utilisée par la logique du jeu, mais n'a pas à être initialisée par l'utilisateur. Pour une factory de joueurs, n'est significatif que pour les cibles `STATIC` et `DYNAMIC`, ignoré sinon ; pour une factory de parties, significatif pour toutes les cibles (voir le paragraphe "Représentation d'une option de factory de parties"). Par défaut : `false`. |
| `payload.options[].target` | `string` | Oui | `ATTRIBUTE`, `STATIC` ou `DYNAMIC`. Pour un modèle de factory de joueurs, la valeur `ATTRIBUTE` n'est acceptée que pour les options de type `TEXT` ou `LIST`, l'attribut `name` du joueur étant une chaîne de caractères : pour une option `CHECK` ou `RANGE`, la requête échoue avec le code `INVALID_OPTION`. Pour un modèle de factory de parties, `ATTRIBUTE` désigne un attribut direct de la partie (`name`, `max_players`, `max_observers`, `min_players`, `turn_based`, `password`, `observer_password`) ou la référence `player_factory_template` ; les types d'option acceptés dépendent de l'attribut (voir le paragraphe "Représentation d'une option de factory de parties"). |
| `payload.options[].attribute` | `string` | Non | Obligatoire si `target` vaut `ATTRIBUTE`. Pour un modèle de factory de joueurs, seule valeur possible pour l'instant : `"name"`. Pour un modèle de factory de parties : `"name"`, `"max_players"`, `"max_observers"`, `"min_players"`, `"turn_based"`, `"password"`, `"observer_password"` ou `"player_factory_template"`. Ignoré sinon. |

#### Champs (`FACTORY_TEMPLATE_CREATE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le modèle a été créé. |
| `payload.template_id` | `string` | Non | UUID du modèle créé (en cas de succès). |
| `payload.option_ids` | `array` | Non | UUID des options du modèle, dans l'ordre de la liste transmise (en cas de succès). Une option remplacée par une option ultérieure associée à l'attribut `name` n'y figure pas. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.details` | `object` | Non | Précisions sur l'erreur, pour les erreurs liées aux options : index de l'option dans la liste transmise (`option_index`) et raison (`reason`). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`FACTORY_TEMPLATE_CREATE_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Seul un administrateur du serveur peut créer un modèle. |
| `INVALID_DATA` | La requête est mal formée (nom absent, `options` n'est pas une liste, `factory_type` inconnu, etc.), ou le type de modèle demandé n'est pas pris en charge par le serveur. |
| `INVALID_OPTION` | Une option est invalide : type inconnu, paramètres incohérents, constante d'exécution inconnue ou mal utilisée, valeur de `target` ou `attribute` non reconnue, ou type d'option incompatible avec l'attribut concerné, etc. Le champ `details` indique l'option concernée. |
| `OPTION_ALREADY_EXISTS` | Le nom d'une option est identique à la clé figée d'une option précédente de la liste. Le champ `details` indique l'option concernée. |

---

### Modification d'un modèle de factory

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`  
**Révision minimale :** 2.1 (fonctionnalités `player_factory` et `game_factory`)

Modifie le nom d'un modèle existant et/ou remplace l'intégralité de ses options. Le type du modèle est indiqué par le champ `factory_type`, qui vaut `player_factory` par défaut ; il ne peut pas être changé. Le modèle conserve son UUID. Lorsque le champ `options` est fourni, toutes les options existantes du modèle sont retirées, puis les options transmises sont ajoutées selon les mêmes règles que pour `FACTORY_TEMPLATE_CREATE` : elles reçoivent de nouveaux UUID et de nouvelles clés figées.

La modification est atomique : si l'une des options est rejetée, le modèle reste inchangé. Elle est sans effet sur les parties ou les groupes déjà dotés d'une factory construite à partir de ce modèle, dont les options sont des copies indépendantes.

#### Exemple

```json
{
  "type": "FACTORY_TEMPLATE_UPDATE",
  "version": 2,
  "payload": {
    "template_id": "uuid_du_modele",
    "factory_type": "player_factory",
    "name": "Échecs (variante)",
    "options": [
      {
        "type": "LIST",
        "name": "Couleur",
        "choices": ["blanc", "noir"],
        "default": "blanc",
        "unicity": true,
        "hide": false,
        "target": "STATIC"
      }
    ]
  }
}
```

#### Réponse (`FACTORY_TEMPLATE_UPDATE_RESPONSE`)

```json
{
  "type": "FACTORY_TEMPLATE_UPDATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "template_id": "uuid_du_modele",
    "option_ids": ["uuid_nouvelle_option_couleur"],
    "message": "Factory template updated successfully"
  }
}
```

#### Champs (`FACTORY_TEMPLATE_UPDATE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"FACTORY_TEMPLATE_UPDATE"` |
| `version` | `number` | Oui | `2` |
| `payload.template_id` | `string` | Oui | UUID du modèle à modifier. |
| `payload.factory_type` | `string` | Non | Type du modèle : `player_factory` ou `game_factory`. Par défaut : `player_factory`. Ne peut pas être changé. Révision minimale : 2.1 (fonctionnalité `game_factory` pour la valeur `game_factory`). |
| `payload.name` | `string` | Non | Nouveau nom du modèle. S'il est absent, le nom est inchangé. |
| `payload.options` | `array` | Non | Nouvelle liste complète des options, au même format que pour `FACTORY_TEMPLATE_CREATE`. Si elle est absente, les options sont inchangées. |

Au moins l'un des champs `name` ou `options` doit être fourni.

#### Champs (`FACTORY_TEMPLATE_UPDATE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le modèle a été modifié. |
| `payload.template_id` | `string` | Non | UUID du modèle (en cas de succès). |
| `payload.factory_type` | `string` | Non | Type du modèle : `player_factory` ou `game_factory` (en cas de succès). |
| `payload.option_ids` | `array` | Non | UUID des options du modèle après modification, dans leur ordre de définition (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.details` | `object` | Non | Précisions sur l'erreur, pour les erreurs liées aux options (`option_index`, `reason`). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`FACTORY_TEMPLATE_UPDATE_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Seul un administrateur du serveur peut modifier un modèle. |
| `FACTORY_TEMPLATE_NOT_FOUND` | Le modèle spécifié n'existe pas. |
| `INVALID_DATA` | La requête est mal formée, ou aucun des champs `name` et `options` n'est fourni. |
| `INVALID_OPTION` | Une option est invalide. Le champ `details` indique l'option concernée. |
| `OPTION_ALREADY_EXISTS` | Le nom d'une option est identique à la clé figée d'une option précédente de la liste. Le champ `details` indique l'option concernée. |

---

### Suppression d'un modèle de factory

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`  
**Révision minimale :** 2.1 (fonctionnalités `player_factory` et `game_factory`)

Supprime un modèle de factory du serveur, du type indiqué par le champ `factory_type` (`player_factory` par défaut). La suppression est sans effet sur les parties ou les groupes déjà dotés d'une factory construite à partir de ce modèle. Le modèle ne peut plus être choisi lors de la création d'une partie ou d'un groupe.

#### Exemple

```json
{
  "type": "FACTORY_TEMPLATE_DELETE",
  "version": 2,
  "payload": {
    "template_id": "uuid_du_modele",
    "factory_type": "player_factory"
  }
}
```

#### Réponse (`FACTORY_TEMPLATE_DELETE_RESPONSE`)

```json
{
  "type": "FACTORY_TEMPLATE_DELETE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Factory template deleted successfully"
  }
}
```

#### Champs (`FACTORY_TEMPLATE_DELETE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"FACTORY_TEMPLATE_DELETE"` |
| `version` | `number` | Oui | `2` |
| `payload.template_id` | `string` | Oui | UUID du modèle à supprimer. |
| `payload.factory_type` | `string` | Non | Type du modèle : `player_factory` ou `game_factory`. Par défaut : `player_factory`. Révision minimale : 2.1 (fonctionnalité `game_factory` pour la valeur `game_factory`). |

#### Champs (`FACTORY_TEMPLATE_DELETE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le modèle a été supprimé. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`FACTORY_TEMPLATE_DELETE_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Seul un administrateur du serveur peut supprimer un modèle. |
| `FACTORY_TEMPLATE_NOT_FOUND` | Le modèle spécifié n'existe pas. |

---

## Messages de jeu

Cette section décrit les messages transportant les actions de jeu, les événements et la synchronisation des états de jeu.

### Action de jeu

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8 ou MessagePack  
**Niveau d'accès minimal :** `BASE` (doit être participant ou observateur autorisé)

Quand un message de jeu est transporté en MessagePack, sa structure logique reste celle des exemples JSON de la même section. Les tableaux marqués `Type MessagePack` décrivent les types logiques des champs, pas un schéma distinct.

Envoie une action de jeu au serveur pour qu'elle soit validée et éventuellement diffusée aux autres participants. Le contenu de l'action est libre et dépend de la logique propre à chaque jeu.

#### Exemple

```json
{
  "type": "GAME_ACTION",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "player_id": "uuid_du_joueur",
    "action_type": "MOVE",
    "data": {
      "from": "e2",
      "to": "e4"
    }
  }
}
```

#### Réponse (`GAME_ACTION_RESPONSE`)

```json
{
  "type": "GAME_ACTION_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Action accepted"
  }
}
```

#### Champs (`GAME_ACTION`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_ACTION"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |
| `payload.player_id` | `string` | Oui | UUID du joueur ou de l'observateur émetteur. |
| `payload.action_type` | `string` | Oui | Type d'action spécifique au jeu. |
| `payload.data` | `any` | Non | Données complémentaires associées à l'action. |

#### Champs (`GAME_ACTION_RESPONSE`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'action a été acceptée par le serveur. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas de refus de l'action. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_ACTION_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `PLAYER_NOT_FOUND` | Le joueur n'est pas reconnu ou n'est pas dans cette partie. |
| `NOT_YOUR_TURN` | L'action est refusée car ce n'est pas le tour de ce joueur. |
| `GAME_PAUSED` | L'action est refusée car la partie est en pause. |
| `INVALID_ACTION` | L'action est syntaxiquement correcte mais refusée par la logique du jeu. |

---

### Mise à jour de l'état de jeu

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8 ou MessagePack  
**Niveau d'accès minimal :** `BASE` (doit être participant ou observateur autorisé)

Permet de mettre à jour tout ou partie de l'état personnalisé (`custom_state`) de la partie sur le serveur.

#### Exemple

```json
{
  "type": "GAME_STATE_SET",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "state": {
      "board": "...",
      "scores": {"player1": 10, "player2": 15}
    }
  }
}
```

#### Réponse (`GAME_STATE_SET_RESPONSE`)

```json
{
  "type": "GAME_STATE_SET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "State updated"
  }
}
```

#### Champs (`GAME_STATE_SET`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_STATE_SET"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie. |
| `payload.state` | `object` | Oui | Nouvel état personnalisé de la partie. |

---

### Récupération de l'état de jeu

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8 ou MessagePack  
**Niveau d'accès minimal :** `BASE`

Demande l'état actuel complet d'une partie.

#### Exemple

```json
{
  "type": "GAME_STATE_GET",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie"
  }
}
```

#### Réponse (`GAME_STATE_GET_RESPONSE`)

```json
{
  "type": "GAME_STATE_GET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "state": {
      "status": "IN_PROGRESS",
      "custom": { "board": "...", "scores": { "player1": 10, "player2": 15 } },
      "current_player_id": "uuid_du_joueur_actif"
    }
  }
}
```

#### Champs (`GAME_STATE_GET`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_STATE_GET"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |

#### Champs (`GAME_STATE_GET_RESPONSE`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la récupération a réussi. |
| `payload.state` | `object` | Non | Objet contenant l'état de la partie (en cas de succès). |
| `payload.state.status` | `string` | - | État global (`PENDING`, `IN_PROGRESS`, etc.). |
| `payload.state.custom` | `object` | - | État personnalisé de la partie. |
| `payload.state.current_player_id` | `string` | - | UUID du joueur dont c'est le tour (si applicable). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

---

### Changement de tour

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Indique au serveur que le joueur actuel a terminé son tour et que l'on doit passer au joueur suivant dans l'ordre défini.

#### Exemple

```json
{
  "type": "GAME_NEXT_TURN",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "player_id": "uuid_du_joueur"
  }
}
```

#### Réponse (`GAME_NEXT_TURN_RESPONSE`)

```json
{
  "type": "GAME_NEXT_TURN_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "current_player_id": "uuid_du_nouveau_joueur",
    "message": "Turn advanced to next player"
  }
}
```

#### Champs (`GAME_NEXT_TURN`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_NEXT_TURN"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie. |
| `payload.player_id` | `string` | Oui | UUID du joueur qui termine son tour. |

#### Champs (`GAME_NEXT_TURN_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le tour a pu être passé. |
| `payload.current_player_id` | `string` | Non | UUID du nouveau joueur actif (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_NEXT_TURN_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `GAME_NOT_TURN_BASED` | La partie n'est pas au tour par tour. |
| `NOT_YOUR_TURN` | Le joueur spécifié n'est pas le joueur actif. |

---

## Messages de notification système

Ces messages sont envoyés spontanément par le serveur à l'ensemble des clients connectés pour les informer d'événements liés à la vie du serveur.

### Notification d'arrêt du serveur

**Direction :** Serveur → Client  
**Diffusion :** Tous les clients connectés  
**Transport :** TCP  
**Encodage :** MessagePack  

Prévient les clients que le serveur va s'arrêter prochainement. Cette notification permet aux clients de sauvegarder leur état local ou d'informer les utilisateurs de la déconnexion imminente.

#### Exemple

```json
{
  "type": "SERVER_SHUTDOWN",
  "version": 2,
  "payload": {
    "delay": 60,
    "message": "Le serveur va s'arrêter pour maintenance dans 60 secondes."
  }
}
```

#### Champs (`SERVER_SHUTDOWN`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_SHUTDOWN"` |
| `version` | `number` | Oui | `2` |
| `payload.delay` | `number` | Non | Délai avant l'arrêt effectif (en secondes). |
| `payload.message` | `string` | Non | Message explicatif à destination des utilisateurs. |

---

## Messages de notification de groupe

Ces messages sont envoyés spontanément par le serveur aux clients abonnés à un groupe donné. Ils utilisent le format MessagePack.

### Partie ajoutée à un groupe

**Direction :** Serveur → Client  
**Diffusion :** Clients abonnés au groupe concerné  
**Transport :** TCP  
**Encodage :** MessagePack  

Informe les clients qu'une partie vient d'être ajoutée à un groupe.

#### Exemple

```json
{
  "type": "GROUP_GAME_ADDED",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "game": {
      "game_id": "uuid_partie_1",
      "name": "Partie d'Alice",
      "state": "PENDING",
      "players_count": 2,
      "min_players": 2,
      "max_players": 4,
      "observers_count": 0,
      "max_observers": 10,
      "requires_password": false
    }
  }
}
```

#### Champs (`GROUP_GAME_ADDED`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_GAME_ADDED"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe concerné. |
| `payload.game` | `object` | Oui | Résumé de la partie ajoutée. |
| `payload.game.game_id` | `string` | Oui | UUID de la partie. |
| `payload.game.name` | `string` | Oui | Nom de la partie. |
| `payload.game.state` | `string` | Oui | État actuel de la partie (`PENDING`, `PAUSING`, `IN_PROGRESS`, `FINISHED`). |
| `payload.game.players_count` | `number` | Oui | Nombre actuel de joueurs. |
| `payload.game.min_players` | `number` | Oui | Nombre minimum de joueurs requis pour démarrer la partie (`0` si aucun minimum). Plafonné à `max_players` s'il est supérieur. |
| `payload.game.max_players` | `number` | Oui | Nombre maximum de joueurs (ou `null` pour illimité). |
| `payload.game.observers_count` | `number` | Oui | Nombre actuel d'observateurs. |
| `payload.game.max_observers` | `number` | Oui | Nombre maximum d'observateurs (ou `null` pour illimité). |
| `payload.game.requires_password` | `boolean` | Oui | `true` si un mot de passe est requis pour rejoindre. |

---

### Partie retirée d'un groupe

**Direction :** Serveur → Client  
**Diffusion :** Clients abonnés au groupe concerné  
**Transport :** TCP  
**Encodage :** MessagePack  

Informe les clients qu'une partie vient d'être retirée d'un groupe.

#### Exemple

```json
{
  "type": "GROUP_GAME_REMOVED",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "game_id": "uuid_partie_1",
    "game_name": "Partie d'Alice"
  }
}
```

#### Champs (`GROUP_GAME_REMOVED`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_GAME_REMOVED"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe concerné. |
| `payload.game_id` | `string` | Oui | UUID de la partie retirée. |
| `payload.game_name` | `string` | Non | Nom de la partie retirée. |

---

### Partie d'un groupe modifiée

**Direction :** Serveur → Client  
**Diffusion :** Clients abonnés au groupe concerné  
**Transport :** TCP  
**Encodage :** MessagePack  

Informe les clients qu'une partie d'un groupe a changé d'état ou de propriétés visibles.

#### Exemple

```json
{
  "type": "GROUP_GAME_UPDATED",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "game_id": "uuid_partie_1",
    "changed_fields": ["state", "players_count", "name"],
    "game": {
      "game_id": "uuid_partie_1",
      "name": "Partie de Bob",
      "state": "IN_PROGRESS",
      "players_count": 3,
      "min_players": 2,
      "max_players": 4,
      "observers_count": 1,
      "max_observers": 10,
      "requires_password": false
    }
  }
}
```

#### Champs (`GROUP_GAME_UPDATED`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_GAME_UPDATED"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe concerné. |
| `payload.game_id` | `string` | Oui | UUID de la partie modifiée. |
| `payload.changed_fields` | `array` | Oui | Liste des champs qui ont changé. |
| `payload.changed_fields[]` | `string` | Oui | Valeur parmi `state`, `name`, `players_count`, `max_players`, `observers_count`, `max_observers`. |
| `payload.game` | `object` | Oui | Résumé courant de la partie après modification. |
| `payload.game.game_id` | `string` | Oui | UUID de la partie. |
| `payload.game.name` | `string` | Oui | Nom courant de la partie. |
| `payload.game.state` | `string` | Oui | État courant de la partie (`PENDING`, `PAUSING`, `IN_PROGRESS`, `FINISHED`). |
| `payload.game.players_count` | `number` | Oui | Nombre courant de joueurs. |
| `payload.game.min_players` | `number` | Oui | Nombre minimum de joueurs requis pour démarrer la partie (`0` si aucun minimum). Plafonné à `max_players` s'il est supérieur. |
| `payload.game.max_players` | `number` | Oui | Nombre maximum de joueurs (ou `null` pour illimité). |
| `payload.game.observers_count` | `number` | Oui | Nombre courant d'observateurs. |
| `payload.game.max_observers` | `number` | Oui | Nombre maximum d'observateurs (ou `null` pour illimité). |
| `payload.game.requires_password` | `boolean` | Oui | `true` si un mot de passe est requis pour rejoindre. |

---

### Mise à jour de la factory de parties d'un groupe

**Direction :** Serveur → Client  
**Diffusion :** Sessions abonnées à la factory du groupe  
**Transport :** TCP  
**Encodage :** MessagePack  
**Révision minimale :** 2.1 (fonctionnalité `game_factory`)

Informe les clients qui préparent un formulaire de création de partie que les valeurs déjà prises dans le groupe ont changé, afin qu'ils puissent mettre à jour les choix présentés à l'utilisateur. Ainsi, lorsqu'une première partie du groupe utilise le nom "Tournoi_2026", les autres utilisateurs en train de remplir le formulaire voient immédiatement que ce nom n'est plus disponible.

La notification est envoyée chaque fois qu'une partie est ajoutée au groupe ou en est retirée, lorsque le groupe est doté d'une factory de parties, ainsi que lorsque cette factory est définie, remplacée ou retirée (`GROUP_FACTORY_SET`).

Une session est abonnée à la factory d'un groupe dès qu'elle a consulté cette factory avec succès (`GROUP_FACTORY_GET`). L'abonnement prend fin :
- lorsque la factory du groupe est retirée (`GROUP_FACTORY_SET` avec `template_id` à `null`) ;
- après une consultation réussie de la factory d'un autre groupe (une session n'est abonnée qu'à une seule factory de groupe à la fois) ;
- à la fermeture de la session.

Seules les exclusions sont transmises : les valeurs proposées dépendent du contexte de chaque session (constantes d'exécution) et ne sont pas recalculées par la notification. Si le client souhaite une nouvelle valeur proposée, il peut consulter à nouveau la factory avec `GROUP_FACTORY_GET`.

#### Exemple

```json
{
  "type": "GAME_CREATION_FACTORY_UPDATED",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "options": [
      {
        "option_id": "uuid_option",
        "exclusions": ["Tournoi_2026"]
      }
    ]
  }
}
```

#### Champs (`GAME_CREATION_FACTORY_UPDATED`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_CREATION_FACTORY_UPDATED"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe concerné. |
| `payload.options` | `array` | Oui | Nouvelles exclusions des options uniques de la factory. Les options non uniques n'y figurent pas. |
| `payload.options[].option_id` | `string` | Oui | UUID de l'option. |
| `payload.options[].exclusions` | `array` | Oui | Valeurs désormais portées par les parties du groupe pour cette option. |

---

## Messages de notification de jeu

Ces messages sont envoyés spontanément par le serveur aux clients connectés à une partie. Pour des raisons de performance, ils utilisent le format MessagePack.

### Événement de jeu (Diffusion)

**Direction :** Serveur → Client  
**Diffusion :** Clients connectés à la partie  
**Transport :** TCP  
**Encodage :** MessagePack  

Notifie les participants d'une action effectuée par l'un d'entre eux ou par le serveur.

#### Exemple

```json
{
  "type": "GAME_EVENT",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "player_id": "uuid_de_l_emetteur",
    "action_type": "MOVE",
    "data": { "from": "e2", "to": "e4" }
  }
}
```

#### Champs (`GAME_EVENT`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_EVENT"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |
| `payload.player_id` | `string` | Oui | UUID de l'émetteur de l'action originelle. |
| `payload.action_type` | `string` | Oui | Type d'action diffusée. |
| `payload.data` | `any` | Non | Données associées à l'action. |

---

### Notification de changement d'état

**Direction :** Serveur → Client  
**Diffusion :** Clients connectés à la partie  
**Transport :** TCP  
**Encodage :** MessagePack  

Informe les clients que l'état global ou personnalisé de la partie a été modifié.

#### Exemple

```json
{
  "type": "GAME_STATE_CHANGED",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "new_status": "IN_PROGRESS",
    "custom_state": { "board": "...", "scores": { "player1": 12, "player2": 15 } }
  }
}
```

#### Champs (`GAME_STATE_CHANGED`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_STATE_CHANGED"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |
| `payload.new_status` | `string` | Non | Nouvel état global de la partie (si modifié). |
| `payload.custom_state` | `object` | Non | Nouvel état personnalisé de la partie (si modifié). |

---

### Notification de changement de tour

**Direction :** Serveur → Client  
**Diffusion :** Clients connectés à la partie  
**Transport :** TCP  
**Encodage :** MessagePack  

Prévient tous les clients connectés qu'un nouveau tour commence et identifie le joueur dont c'est le tour.

#### Exemple

```json
{
  "type": "GAME_TURN_CHANGED",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "current_player_id": "uuid_du_nouveau_joueur"
  }
}
```

#### Champs (`GAME_TURN_CHANGED`)

| Champ | Type MessagePack | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_TURN_CHANGED"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |
| `payload.current_player_id` | `string` | Oui | UUID du joueur qui doit maintenant jouer. |

---

## Messages de gestion des groupes

Cette section décrit les messages permettant de créer, lister et gérer des groupes de parties.

### Création d'un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Permet de créer un nouveau groupe de parties sur le serveur.

Le groupe peut être doté, dès sa création, d'une factory de parties construite à partir d'un modèle détenu par le serveur (champ `game_factory_template_id`, voir `FACTORY_TEMPLATE_LIST`). Les options de la factory sont des copies de celles du modèle : une modification ou une suppression ultérieure du modèle est sans effet sur le groupe. La factory peut ensuite être remplacée ou retirée avec `GROUP_FACTORY_SET`, tant que le groupe ne compte aucune partie.

#### Exemple

```json
{
  "type": "GROUP_CREATE",
  "version": 2,
  "payload": {
    "name": "Tournoi d'été",
    "password": "secret_groupe",
    "game_factory_template_id": "uuid_du_modele_parties",
    "attributes": {
      "type": "ranked",
      "season": "2026"
    }
  }
}
```

#### Réponse (`GROUP_CREATE_RESPONSE`)

```json
{
  "type": "GROUP_CREATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "group_id": "uuid_du_groupe",
    "message": "Group created successfully"
  }
}
```

#### Champs (`GROUP_CREATE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_CREATE"` |
| `version` | `number` | Oui | `2` |
| `payload.name` | `string` | Oui | Nom du groupe. |
| `payload.password` | `string` | Non | Mot de passe protégeant l'accès au groupe. |
| `payload.game_factory_template_id` | `string` | Non | UUID du modèle de factory de parties à appliquer au groupe. Si absent ou `null`, le groupe n'a pas de factory de parties. Révision minimale : 2.1 (fonctionnalité `game_factory`). |
| `payload.attributes` | `object` | Non | Attributs personnalisés du groupe. |

#### Champs (`GROUP_CREATE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la création a réussi. |
| `payload.group_id` | `string` | Non | UUID du groupe créé (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_CREATE_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le niveau d'accès du client ne permet pas de créer de groupe. |
| `INVALID_DATA` | Les données fournies pour la création du groupe sont invalides. |
| `FACTORY_TEMPLATE_NOT_FOUND` | Le modèle de factory de parties indiqué par `game_factory_template_id` n'existe pas. Le groupe n'est pas créé. |

---

### Liste des groupes

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Récupère la liste des groupes disponibles sur le serveur.

#### Exemple

```json
{
  "type": "GROUP_LIST",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`GROUP_LIST_RESPONSE`)

```json
{
  "type": "GROUP_LIST_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "groups": [
      {
        "group_id": "uuid_1",
        "name": "Tournoi d'été",
        "games_count": 5,
        "requires_password": true,
        "has_game_factory": true,
        "game_factory_template_id": "uuid_du_modele_parties"
      }
    ]
  }
}
```

#### Champs (`GROUP_LIST`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_LIST"` |
| `version` | `number` | Oui | `2` |
| `payload` | `object` | Oui | Objet vide. |

#### Champs (`GROUP_LIST_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.groups` | `array` | Non | Liste des objets groupes (en cas de succès). |
| `payload.groups[].group_id` | `string` | - | UUID du groupe. |
| `payload.groups[].name` | `string` | - | Nom du groupe. |
| `payload.groups[].games_count` | `number` | - | Nombre de parties dans ce groupe. |
| `payload.groups[].requires_password` | `boolean` | - | `true` si un mot de passe est requis pour accéder au groupe. |
| `payload.groups[].has_game_factory` | `boolean` | - | `true` si le groupe est doté d'une factory de parties. Le client peut alors proposer un formulaire de création de partie (voir `GROUP_FACTORY_GET`). Révision minimale : 2.1 (fonctionnalité `game_factory`). |
| `payload.groups[].game_factory_template_id` | `string`\|`null` | - | UUID du modèle de factory de parties à partir duquel la factory du groupe a été construite. `null` si le groupe n'a pas de factory de parties, ou si ce modèle n'est pas connu (factory restaurée depuis une sauvegarde antérieure). Le modèle a pu être modifié ou supprimé depuis : la factory du groupe, qui en est une copie, n'en est pas affectée. Révision minimale : 2.1 (fonctionnalité `game_factory`). |

---

### Abonnement à un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Permet à un client de s'abonner aux notifications d'un groupe de parties.

Lorsqu'un client est abonné à un groupe, il reçoit les notifications concernant :
- l'ajout d'une partie dans ce groupe ;
- le retrait d'une partie de ce groupe ;
- pour chaque partie du groupe, les changements de statut, de nom, de nombre de joueurs, de nombre d'observateurs, de maximum de joueurs et de maximum d'observateurs.

L'abonnement est attaché à la session courante et est supprimé automatiquement lors de la déconnexion.

#### Exemple

```json
{
  "type": "GROUP_SUBSCRIBE",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "password": "secret_groupe"
  }
}
```

#### Réponse (`GROUP_SUBSCRIBE_RESPONSE`)

```json
{
  "type": "GROUP_SUBSCRIBE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "group_id": "uuid_du_groupe",
    "message": "Subscribed to group successfully"
  }
}
```

#### Champs (`GROUP_SUBSCRIBE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_SUBSCRIBE"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe à suivre. |
| `payload.password` | `string` | Non | Mot de passe du groupe, requis pour un groupe protégé. |

#### Champs (`GROUP_SUBSCRIBE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'abonnement a réussi. |
| `payload.group_id` | `string` | Non | UUID du groupe suivi (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_SUBSCRIBE_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. |
| `ALREADY_SUBSCRIBED` | Le client est déjà abonné à ce groupe. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour suivre ce groupe. |

---

### Désabonnement d'un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Permet à un client de se désabonner des notifications d'un groupe de parties.

#### Exemple

```json
{
  "type": "GROUP_UNSUBSCRIBE",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe"
  }
}
```

#### Réponse (`GROUP_UNSUBSCRIBE_RESPONSE`)

```json
{
  "type": "GROUP_UNSUBSCRIBE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "group_id": "uuid_du_groupe",
    "message": "Unsubscribed from group successfully"
  }
}
```

#### Champs (`GROUP_UNSUBSCRIBE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_UNSUBSCRIBE"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe à ne plus suivre. |

#### Champs (`GROUP_UNSUBSCRIBE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le désabonnement a réussi. |
| `payload.group_id` | `string` | Non | UUID du groupe concerné (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_UNSUBSCRIBE_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `NOT_SUBSCRIBED` | Le client n'est pas abonné à ce groupe. |

---

### Modification de la protection par mot de passe d'un groupe

**Direction :** Client → Serveur
**Niveau d'accès minimal :** `GROUP_ADMIN` du groupe concerné

Le message `GROUP_PASSWORD_SET` permet de définir ou modifier le mot de passe
du groupe. La valeur `null` dans `payload.password` supprime la protection.
Le serveur ne renvoie jamais le mot de passe ; seul `requires_password` est
exposé.

```json
{
  "type": "GROUP_PASSWORD_SET",
  "version": 2,
  "payload": { "group_id": "uuid_du_groupe", "password": null }
}
```

La réponse est `GROUP_PASSWORD_SET_RESPONSE` et contient `success`,
`group_id` et `requires_password`. Les erreurs possibles sont
`GROUP_NOT_FOUND`, `INVALID_DATA` et `INSUFFICIENT_PERMISSIONS`.

---

### Consultation de la factory de parties d'un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`  
**Révision minimale :** 2.1 (fonctionnalité `game_factory`)

Fournit la description complète de la factory de parties d'un groupe, afin que le client puisse construire le formulaire de création d'une partie. Pour chaque option, le serveur fournit en plus les valeurs déjà prises par les parties du groupe (`exclusions`) et la valeur proposée (`proposed_value`), calculée pour la session du client : les constantes d'exécution de source "Contexte" (`%%USERNAME%%`, `%%CLIENTADDRESS%%`, `%%SERVERNAME%%`, `%%SERVERADDRESS%%`) sont évaluées à partir de la session et de la connexion du client, `%%GROUPNAME%%` à partir du nom du groupe, et `%%GAMENAME%%` est remplacée par une chaîne vide. Le contexte n'est jamais fourni par le client.

Si le groupe est protégé, le mot de passe du groupe est requis (`group_password`), sauf si la session est déjà autorisée sur ce groupe.

Une consultation réussie abonne la session aux notifications `GAME_CREATION_FACTORY_UPDATED` de ce groupe (voir la notification correspondante).

Les options dont le champ `hide` vaut `true` ne doivent pas être affichées dans le formulaire de création de la partie : leur valeur proposée est utilisée telle quelle, ce qui permet à la logique du jeu de s'appuyer sur des attributs que l'utilisateur n'a pas à initialiser, ou au modèle d'imposer la valeur d'un attribut de la partie (par exemple son caractère tour par tour). Une valeur fournie pour une option cachée dans `game_factory_values` est ignorée.

#### Représentation d'une option de factory de parties

Les options d'une factory de parties, comme celles d'un modèle de factory de parties, sont représentées par le même objet JSON que les options d'une factory de joueurs (voir le paragraphe "Représentation d'une option" des messages de création d'un joueur à partir de la factory d'une partie), à la différence près des champs `target`, `attribute`, `unicity` et `hide` :

| Champ | Type JSON | Description |
|---|---|---|
| `target` | `string` | Emplacement de la valeur dans l'objet **Partie** : `ATTRIBUTE` (attribut direct de la partie désigné par le champ `attribute`), `STATIC` (dictionnaire `static_state`) ou `DYNAMIC` (dictionnaire `dynamic_state`). |
| `attribute` | `string`\|`null` | Lorsque `target` vaut `ATTRIBUTE`, nom de l'attribut direct de la partie, ou la référence `"player_factory_template"` (voir le tableau ci-dessous). `null` sinon. |
| `unicity` | `boolean` | `true` si une valeur ne peut être portée que par une seule partie du groupe. La valeur redevient disponible dès que la partie qui la porte est retirée du groupe. |
| `hide` | `boolean` | `true` si l'option doit être masquée dans le formulaire de création de la partie. Elle prend alors toujours sa valeur proposée (sa valeur par défaut, ou la première valeur disponible) : une valeur fournie pour elle dans `game_factory_values` est ignorée, de sorte que le créateur de la partie ne peut pas la modifier. Significatif pour toutes les cibles, y compris `ATTRIBUTE` : une option cachée associée à l'attribut `turn_based` impose par exemple le caractère tour par tour de toutes les parties du groupe. |

Les attributs directs de la partie et les types d'option acceptés sont les suivants :

| `attribute` | Types d'option acceptés | Effet |
|---|---|---|
| `"name"` | `TEXT`, `LIST` | La valeur choisie est affectée à l'attribut `name` de la partie. |
| `"max_players"` | `RANGE` entière | La valeur choisie est affectée à l'attribut `max_players` de la partie. |
| `"max_observers"` | `RANGE` entière | La valeur choisie est affectée à l'attribut `max_observers` de la partie. |
| `"min_players"` | `RANGE` entière | La valeur choisie est affectée à l'attribut `min_players` de la partie. |
| `"turn_based"` | `CHECK` | La valeur choisie est affectée à l'attribut `turn_based` de la partie. |
| `"player_factory_template"` | `TEXT`, `LIST` | La valeur choisie est interprétée comme l'UUID d'un modèle de factory de joueurs : une factory de joueurs construite à partir de ce modèle est associée à la partie créée. Une option `LIST` permet de laisser le créateur de la partie choisir parmi plusieurs modèles. |
| `"password"` | `TEXT` | La valeur choisie est affectée au paramètre `password` de la partie, qui est haché par le serveur. |
| `"observer_password"` | `TEXT` | La valeur choisie est affectée au paramètre `observer_password` de la partie, qui est haché par le serveur. |

Une option `RANGE` est dite **entière** lorsque toutes ses valeurs sont de type `number` entier. Une option `RANGE` décimale ne peut pas être associée aux attributs `max_players`, `max_observers` et `min_players`.

#### Exemple

```json
{
  "type": "GROUP_FACTORY_GET",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "group_password": "secret_groupe"
  }
}
```

#### Réponse (`GROUP_FACTORY_GET_RESPONSE`)

```json
{
  "type": "GROUP_FACTORY_GET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "group_id": "uuid_du_groupe",
    "factory_id": "uuid_de_la_factory",
    "template_id": "uuid_du_modele_parties",
    "options": [
      {
        "option_id": "uuid_option",
        "type": "TEXT",
        "name": "Nom de la partie",
        "description": "Nom unique de la partie",
        "default": "Partie_%%RANDOM_NUMBER%%",
        "min": null,
        "max": null,
        "step": 1,
        "choices": [],
        "unicity": true,
        "hide": false,
        "target": "ATTRIBUTE",
        "attribute": "name",
        "key": "Nom de la partie",
        "exclusions": ["Tournoi_2026"],
        "proposed_value": "Partie_42"
      }
    ],
    "message": "Game factory retrieved successfully"
  }
}
```

#### Champs (`GROUP_FACTORY_GET`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_FACTORY_GET"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe. |
| `payload.group_password` | `string` | Non | Mot de passe du groupe (si requis). |

#### Champs (`GROUP_FACTORY_GET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.group_id` | `string` | Non | UUID du groupe (en cas de succès). |
| `payload.factory_id` | `string` | Non | UUID de la factory de parties du groupe (en cas de succès). |
| `payload.template_id` | `string`\|`null` | Non | UUID du modèle de factory de parties à partir duquel la factory du groupe a été construite (en cas de succès). `null` si ce modèle n'est pas connu (factory restaurée depuis une sauvegarde antérieure). Le modèle a pu être modifié ou supprimé depuis. |
| `payload.options` | `array` | Non | Options de la factory, dans leur ordre de définition (en cas de succès). Chaque option suit la représentation décrite ci-dessus, complétée des champs `exclusions` et `proposed_value`. |
| `payload.options[].exclusions` | `array` | - | Valeurs déjà portées par les parties du groupe pour cette option, calculées au moment de la requête. Liste vide pour une option non unique. |
| `payload.options[].proposed_value` | `boolean`\|`number`\|`string`\|`null` | - | Valeur proposée pour cette option, après évaluation des constantes d'exécution et prise en compte des exclusions. `null` s'il n'existe plus de valeur possible. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_FACTORY_GET_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `NO_GAME_FACTORY` | Le groupe n'est pas doté d'une factory de parties. |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. |

---

### Définition de la factory de parties d'un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `GROUP_ADMIN` du groupe concerné  
**Révision minimale :** 2.1 (fonctionnalité `game_factory`)

Définit, remplace ou retire la factory de parties d'un groupe à partir d'un modèle de factory de parties détenu par le serveur. Le champ `template_id` désigne le modèle à appliquer ; la valeur `null` retire la factory du groupe.

La création ou le remplacement de la factory n'est autorisé que si le groupe ne compte encore aucune partie : dans le cas contraire, le serveur renvoie le code `GROUP_HAS_GAMES` et la factory du groupe reste inchangée. Le retrait de la factory (`template_id` à `null`) reste possible lorsque le groupe compte déjà des parties. En cas d'échec, aucune modification n'est appliquée.

La factory est construite à partir d'une copie des options du modèle : une modification ou une suppression ultérieure du modèle est sans effet sur la factory du groupe.

#### Exemple

```json
{
  "type": "GROUP_FACTORY_SET",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "template_id": "uuid_du_modele_parties",
    "group_password": "secret_groupe"
  }
}
```

#### Réponse (`GROUP_FACTORY_SET_RESPONSE`)

```json
{
  "type": "GROUP_FACTORY_SET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "group_id": "uuid_du_groupe",
    "has_game_factory": true,
    "message": "Game factory set successfully"
  }
}
```

#### Champs (`GROUP_FACTORY_SET`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_FACTORY_SET"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe. |
| `payload.template_id` | `string`\|`null` | Oui | UUID du modèle de factory de parties à appliquer, ou `null` pour retirer la factory du groupe. |
| `payload.group_password` | `string` | Non | Mot de passe du groupe (si requis). |

#### Champs (`GROUP_FACTORY_SET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'opération a réussi. |
| `payload.group_id` | `string` | Non | UUID du groupe (en cas de succès). |
| `payload.has_game_factory` | `boolean` | Non | `true` si le groupe est doté d'une factory de parties après l'opération (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_FACTORY_SET_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `FACTORY_TEMPLATE_NOT_FOUND` | Le modèle de factory de parties indiqué par `template_id` n'existe pas. |
| `GROUP_HAS_GAMES` | Le groupe compte déjà des parties ; sa factory ne peut donc pas être créée ou remplacée. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits d'administration sur ce groupe. |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. |
| `INVALID_DATA` | La requête est mal formée (par exemple `template_id` absent). |

---

### Ajout d'une partie à un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `BASE`

Permet d'ajouter une partie existante à un groupe. La session ayant créé la
partie peut effectuer cette opération au niveau `BASE` ; un administrateur du
groupe peut également l'effectuer. Un groupe protégé exige son mot de passe.

#### Exemple

```json
{
  "type": "GROUP_ADD_GAME",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "game_id": "uuid_de_la_partie",
    "group_password": "secret_groupe"
  }
}
```

#### Réponse (`GROUP_ADD_GAME_RESPONSE`)

```json
{
  "type": "GROUP_ADD_GAME_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Game added to group successfully"
  }
}
```

#### Champs (`GROUP_ADD_GAME`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_ADD_GAME"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe cible. |
| `payload.game_id` | `string` | Oui | UUID de la partie à ajouter. |
| `payload.group_password` | `string` | Non | Mot de passe du groupe, requis pour un groupe protégé si la session n'est pas déjà autorisée. |

#### Codes d'erreur (`GROUP_ADD_GAME_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour modifier ce groupe. |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. |

---

### Retrait d'une partie d'un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `GROUP_ADMIN` du groupe concerné

Retire une partie d'un groupe. La partie elle-même n'est pas supprimée.

#### Exemple

```json
{
  "type": "GROUP_REMOVE_GAME",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe",
    "game_id": "uuid_de_la_partie"
  }
}
```

#### Réponse (`GROUP_REMOVE_GAME_RESPONSE`)

```json
{
  "type": "GROUP_REMOVE_GAME_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Game removed from group successfully"
  }
}
```

#### Champs (`GROUP_REMOVE_GAME`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_REMOVE_GAME"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe cible. |
| `payload.game_id` | `string` | Oui | UUID de la partie à retirer. |

#### Champs (`GROUP_REMOVE_GAME_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le retrait a réussi. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_REMOVE_GAME_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `GAME_NOT_FOUND_IN_GROUP` | La partie spécifiée n'est pas présente dans ce groupe. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour modifier ce groupe. |

---

### Suppression d'un groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Supprime définitivement un groupe. Les parties contenues dans le groupe ne sont pas supprimées du serveur.

#### Exemple

```json
{
  "type": "GROUP_DELETE",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe"
  }
}
```

#### Réponse (`GROUP_DELETE_RESPONSE`)

```json
{
  "type": "GROUP_DELETE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Group deleted successfully"
  }
}
```

#### Champs (`GROUP_DELETE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GROUP_DELETE"` |
| `version` | `number` | Oui | `2` |
| `payload.group_id` | `string` | Oui | UUID du groupe à supprimer. |

#### Champs (`GROUP_DELETE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la suppression a réussi. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec (voir tableau ci-dessous). |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_DELETE_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits pour supprimer ce groupe. |

---

## Messages d'administration des groupes

Ces messages permettent aux administrateurs de groupes (ou administrateurs serveurs) de gérer les parties au sein d'un périmètre restreint.

### Liste de toutes les parties du groupe

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `GROUP_ADMIN` du groupe concerné

Récupère la liste exhaustive des parties (actives et terminées) appartenant à un groupe donné.

#### Exemple

```json
{
  "type": "GROUP_GAME_LIST_ALL",
  "version": 2,
  "payload": {
    "group_id": "uuid_du_groupe"
  }
}
```

#### Réponse (`GROUP_GAME_LIST_ALL_RESPONSE`)

```json
{
  "type": "GROUP_GAME_LIST_ALL_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "games": [
      {
        "game_id": "uuid_partie_1",
        "name": "Partie d'Alice",
        "state": "FINISHED",
        "players_count": 2,
        "min_players": 2,
        "max_players": 4,
        "observers_count": 0,
        "max_observers": 10,
        "requires_password": false
      }
    ]
  }
}
```

#### Champs (`GROUP_GAME_LIST_ALL_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.games` | `array` | Non | Liste des objets parties (en cas de succès). |
| `payload.games[].game_id` | `string` | - | UUID de la partie. |
| `payload.games[].name` | `string` | - | Nom de la partie. |
| `payload.games[].state` | `string` | - | État actuel de la partie (`PENDING`, `PAUSING`, `IN_PROGRESS`, `FINISHED`). |
| `payload.games[].players_count` | `number` | - | Nombre actuel de joueurs. |
| `payload.games[].min_players` | `number` | - | Nombre minimum de joueurs requis pour démarrer la partie (`0` si aucun minimum). Plafonné à `max_players` s'il est supérieur. |
| `payload.games[].max_players` | `number` | - | Nombre maximum de joueurs (ou `null` pour illimité). |
| `payload.games[].observers_count` | `number` | - | Nombre actuel d'observateurs. |
| `payload.games[].max_observers` | `number` | - | Nombre maximum d'observateurs (ou `null` pour illimité). |
| `payload.games[].requires_password` | `boolean` | - | `true` si un mot de passe est requis pour rejoindre. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GROUP_GAME_LIST_ALL_RESPONSE`)

| Code | Description |
|---|---|
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour consulter ce groupe. |

---

## Messages d'administration du serveur

Cette section décrit les messages réservés aux administrateurs pour la gestion globale du serveur, des utilisateurs et des ressources.

#### Tableau récapitulatif

| Domaine | Action | Message | Niveau requis | Portée |
|---|---|---|---|---|
| Serveur | Consulter l'état du serveur | `SERVER_INFO_GET` | `ADMIN` | Globale |
| Serveur | Consulter la configuration courante | `SERVER_CONFIG_GET` | `ADMIN` | Globale |
| Serveur | Modifier la configuration | `SERVER_CONFIG_SET` | `ADMIN` | Globale |
| Serveur | Consulter le journal d'audit | `SERVER_AUDIT_LOG_GET` | `ADMIN` | Globale |
| Serveur | Sauvegarder les données persistantes | `SERVER_PERSISTENCE_SAVE` | `ADMIN` | Globale |
| Serveur | Recharger les données persistantes | `SERVER_PERSISTENCE_RELOAD` | `ADMIN` | Globale |
| Serveur | Arrêter ou redémarrer le serveur | `SERVER_CONTROL` | `ADMIN` | Globale |
| Comptes utilisateur | Créer un compte | `USER_CREATE` | `ADMIN` ou `BASE` selon le rôle cible | Globale |
| Comptes utilisateur | Modifier un compte | `USER_UPDATE` | `ADMIN` | Globale |
| Comptes utilisateur | Supprimer un compte | `USER_DELETE` | `ADMIN` | Globale |
| Comptes utilisateur | Lister tous les comptes | `USER_LIST_ALL` | `ADMIN` | Globale |
| Joueurs | Lister tous les joueurs | `PLAYER_LIST_ALL` | `ADMIN` | Globale |
| Parties | Lister les participants d'une partie | `GAME_PARTICIPANTS_LIST` | `ADMIN`, `GROUP_ADMIN` du groupe, `BASE` (créateur), ou `BASE` si `participants_visible_to_all` est activé | Par partie ou par groupe |
| Parties | Exclure un joueur ou un observateur | `GAME_KICK` | `ADMIN` | Globale ou par groupe |
| Groupes | Créer un groupe | `GROUP_CREATE` | `ADMIN` | Globale |
| Groupes | Lister les groupes | `GROUP_LIST` | `BASE` ou supérieur | Globale |
| Groupes | S'abonner à un groupe | `GROUP_SUBSCRIBE` | `BASE` | Par session |
| Groupes | Se désabonner d'un groupe | `GROUP_UNSUBSCRIBE` | `BASE` | Par session |
| Groupes | Ajouter une partie à un groupe | `GROUP_ADD_GAME` | `BASE` (créateur) ou `GROUP_ADMIN` | Par groupe |
| Groupes | Retirer une partie d'un groupe | `GROUP_REMOVE_GAME` | `ADMIN` ou `GROUP_ADMIN` du groupe | Par groupe |
| Groupes | Supprimer un groupe | `GROUP_DELETE` | `ADMIN` | Globale |
| Groupes | Lister toutes les parties d'un groupe | `GROUP_GAME_LIST_ALL` | `ADMIN` ou `GROUP_ADMIN` du groupe | Par groupe |

Les actions de portée groupe restent soumises au périmètre de groupe quand elles sont exercées par un `GROUP_ADMIN`. Un `ADMIN` peut les exercer à l'échelle globale selon les règles de ce protocole.

### Informations serveur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Demande les informations détaillées sur l'état et la configuration du serveur.

#### Exemple

```json
{
  "type": "SERVER_INFO_GET",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`SERVER_INFO_GET_RESPONSE`)

```json
{
  "type": "SERVER_INFO_GET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "info": {
      "name": "Serveur Principal",
      "uptime": 3600.5,
      "connected_clients": 12,
      "use_tls": true,
      "user_registration_enabled": true
    }
  }
}
```

#### Champs (`SERVER_INFO_GET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.info` | `object` | Non | Objet contenant les informations du serveur. |
| `payload.info.name` | `string` | - | Nom du serveur. |
| `payload.info.uptime` | `number` | - | Temps écoulé depuis le démarrage (secondes). |
| `payload.info.connected_clients` | `number` | - | Nombre de clients connectés. |
| `payload.info.use_tls` | `boolean` | - | Indique si TLS est activé. |
| `payload.info.user_registration_enabled` | `boolean` | - | Indique si la création de nouveaux comptes utilisateur par un client non administrateur est autorisée (`USER_CREATE` au niveau `BASE`). |

---

### Journal d'audit du serveur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Récupère les derniers événements d'audit du serveur. Cette requête permet de vérifier les actions d'administration sensibles, les changements de configuration et les opérations ayant un impact sur les comptes, les groupes ou les parties.

#### Exemple

```json
{
  "type": "SERVER_AUDIT_LOG_GET",
  "version": 2,
  "payload": {
    "limit": 100
  }
}
```

#### Réponse (`SERVER_AUDIT_LOG_GET_RESPONSE`)

```json
{
  "type": "SERVER_AUDIT_LOG_GET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "entries": [
      {
        "timestamp": 1760000000,
        "actor": "admin",
        "action": "SERVER_CONFIG_SET",
        "target": "server",
        "severity": "INFO",
        "summary": "Updated server registration policy"
      }
    ]
  }
}
```

#### Champs (`SERVER_AUDIT_LOG_GET`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_AUDIT_LOG_GET"` |
| `version` | `number` | Oui | `2` |
| `payload.limit` | `number` | Non | Nombre maximal d'entrées à renvoyer. |

#### Champs (`SERVER_AUDIT_LOG_GET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la récupération a réussi. |
| `payload.entries` | `array` | Non | Liste des entrées d'audit (en cas de succès). |
| `payload.entries[].timestamp` | `number` | - | Horodatage UNIX de l'événement. |
| `payload.entries[].actor` | `string` | - | Identifiant de l'auteur de l'action. |
| `payload.entries[].action` | `string` | - | Nom de l'action auditée. |
| `payload.entries[].target` | `string` | - | Cible principale de l'action. |
| `payload.entries[].severity` | `string` | - | Niveau de gravité (`INFO`, `WARN`, `ERROR`). |
| `payload.entries[].summary` | `string` | - | Résumé lisible de l'événement. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`SERVER_AUDIT_LOG_GET_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour consulter le journal d'audit. |
| `INVALID_DATA` | Le paramètre `limit` est invalide. |

---

### Sauvegarde des données persistantes

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Déclenche une sauvegarde explicite des données persistantes du serveur.

Cette requête ne modifie pas l'état courant des sessions connectées. Elle demande uniquement au serveur d'écrire l'état persistant courant sur le support de stockage configuré.

#### Exemple

```json
{
  "type": "SERVER_PERSISTENCE_SAVE",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`SERVER_PERSISTENCE_SAVE_RESPONSE`)

```json
{
  "type": "SERVER_PERSISTENCE_SAVE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "saved_at": 1760000000,
    "message": "Persistent data saved successfully"
  }
}
```

#### Champs (`SERVER_PERSISTENCE_SAVE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_PERSISTENCE_SAVE"` |
| `version` | `number` | Oui | `2` |
| `payload` | `object` | Oui | Objet vide. |

#### Champs (`SERVER_PERSISTENCE_SAVE_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la sauvegarde a réussi. |
| `payload.saved_at` | `number` | Non | Horodatage UNIX de la fin de sauvegarde (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`SERVER_PERSISTENCE_SAVE_RESPONSE`)

| Code | Description |
|---|---|
| `PERSISTENCE_ERROR` | La sauvegarde n'a pas pu être effectuée. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour déclencher une sauvegarde. |

---

### Rechargement des données persistantes

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Déclenche un rechargement explicite des données persistantes du serveur depuis le support de stockage configuré.

Cette requête remplace l'état persistant actuellement chargé par le contenu le plus récent disponible sur le support de stockage. Le protocole ne force pas le serveur à déconnecter les clients, mais le serveur doit assurer la cohérence de l'état rechargé.

#### Exemple

```json
{
  "type": "SERVER_PERSISTENCE_RELOAD",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`SERVER_PERSISTENCE_RELOAD_RESPONSE`)

```json
{
  "type": "SERVER_PERSISTENCE_RELOAD_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "reloaded_at": 1760000100,
    "message": "Persistent data reloaded successfully"
  }
}
```

#### Champs (`SERVER_PERSISTENCE_RELOAD`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_PERSISTENCE_RELOAD"` |
| `version` | `number` | Oui | `2` |
| `payload` | `object` | Oui | Objet vide. |

#### Champs (`SERVER_PERSISTENCE_RELOAD_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si le rechargement a réussi. |
| `payload.reloaded_at` | `number` | Non | Horodatage UNIX de la fin de rechargement (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`SERVER_PERSISTENCE_RELOAD_RESPONSE`)

| Code | Description |
|---|---|
| `PERSISTENCE_ERROR` | Le rechargement n'a pas pu être effectué. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour déclencher un rechargement. |

---

### Arrêt ou Redémarrage du serveur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Demande l'arrêt immédiat ou le redémarrage du serveur.

#### Exemple

```json
{
  "type": "SERVER_CONTROL",
  "version": 2,
  "payload": {
    "action": "STOP",
    "delay": 0
  }
}
```

#### Réponse (`SERVER_CONTROL_RESPONSE`)

```json
{
  "type": "SERVER_CONTROL_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "Server is shutting down"
  }
}
```

#### Champs (`SERVER_CONTROL`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_CONTROL"` |
| `version` | `number` | Oui | `2` |
| `payload.action` | `string` | Oui | Action : `STOP` ou `RESTART`. |
| `payload.delay` | `number` | Non | Délai avant exécution (secondes). |

---

### Configuration du serveur

> **Avertissement :** La définition ou la modification de `payload.server_password`
> déconnecte immédiatement tous les clients actuellement connectés au serveur,
> y compris l'administrateur à l'origine de la requête. Tous les clients doivent
> se reconnecter en fournissant le nouveau mot de passe serveur.

> **Avertissement :** La définition ou la modification de `payload.name`
> déconnecte immédiatement tous les clients actuellement connectés au serveur,
> y compris l'administrateur à l'origine de la requête. Tous les clients doivent
> se reconnecter au serveur renommé.

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Récupère la configuration courante du serveur. Les valeurs sensibles ne sont jamais renvoyées en clair ; la réponse indique uniquement si elles sont définies.

#### Exemple

```json
{
  "type": "SERVER_CONFIG_GET",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`SERVER_CONFIG_GET_RESPONSE`)

```json
{
  "type": "SERVER_CONFIG_GET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "config": {
      "user_registration_enabled": true,
      "orphan_games_allowed": true,
      "unauthenticated_game_creation_allowed": true,
      "unauthenticated_player_join_allowed": true,
      "unauthenticated_observer_join_allowed": true,
      "participants_visible_to_all": false,
      "hidden": false,
      "persistence_periodicity": 0,
      "server_password_set": true
    }
  }
}
```

#### Champs (`SERVER_CONFIG_GET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la récupération a réussi. |
| `payload.config` | `object` | Non | Objet contenant la configuration courante. |
| `payload.config.user_registration_enabled` | `boolean` | - | Indique si la création de nouveaux comptes utilisateur par un client non administrateur est autorisée (`USER_CREATE` au niveau `BASE`). |
| `payload.config.orphan_games_allowed` | `boolean` | - | Indique si les clients peuvent créer des parties sans les affecter à un groupe. |
| `payload.config.unauthenticated_game_creation_allowed` | `boolean` | - | Indique si les clients de niveau `BASE` sans utilisateur authentifié peuvent créer des parties. |
| `payload.config.unauthenticated_player_join_allowed` | `boolean` | - | Indique si les clients de niveau `BASE` sans utilisateur authentifié peuvent rejoindre des parties comme joueurs. |
| `payload.config.unauthenticated_observer_join_allowed` | `boolean` | - | Indique si les clients de niveau `BASE` sans utilisateur authentifié peuvent rejoindre des parties comme observateurs. |
| `payload.config.participants_visible_to_all` | `boolean` | - | Indique si tout client peut lister les participants d'une partie (`GAME_PARTICIPANTS_LIST`). À `false` (par défaut), seuls un administrateur du serveur, un administrateur d'un groupe contenant la partie et le créateur de la partie le peuvent. |
| `payload.config.hidden` | `boolean` | - | Indique si le serveur est masqué sur le réseau. |
| `payload.config.persistence_periodicity` | `number` | - | Période de sauvegarde de la persistance en secondes (`0` si la sauvegarde périodique est désactivée). |
| `payload.config.server_password_set` | `boolean` | - | Indique si un mot de passe serveur est défini. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`SERVER_CONFIG_GET_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour consulter la configuration du serveur. |

---

### Liste de tous les joueurs

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Récupère la liste de tous les joueurs (objets `Player`) présents sur le serveur, qu'ils soient persistants ou non, connectés ou non.

#### Exemple

```json
{
  "type": "PLAYER_LIST_ALL",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`PLAYER_LIST_ALL_RESPONSE`)

```json
{
  "type": "PLAYER_LIST_ALL_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "players": [
      {
        "player_id": "uuid_1",
        "name": "Alice",
        "connected": true,
        "is_persistent": true,
        "games": [
          {
            "game_id": "uuid_partie_1",
            "name": "Partie d'échecs",
            "state": "IN_PROGRESS",
            "role": "PLAYER"
          }
        ]
      }
    ]
  }
}
```

#### Champs (`PLAYER_LIST_ALL_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.players` | `array` | Non | Liste des objets joueurs détaillés (en cas de succès). |
| `payload.players[].player_id` | `string` | - | UUID du joueur. |
| `payload.players[].name` | `string` | - | Nom du joueur. |
| `payload.players[].connected` | `boolean` | - | `true` si le joueur est actuellement rattaché à une session active. |
| `payload.players[].is_persistent` | `boolean` | - | `true` si l'identifiant du joueur figure dans la liste `players_id` d'un compte utilisateur persistant. |
| `payload.players[].games` | `array` | - | Liste des parties auxquelles ce joueur est associé, sous forme de résumé. |
| `payload.players[].games[].game_id` | `string` | - | UUID de la partie. |
| `payload.players[].games[].name` | `string` | - | Nom de la partie. |
| `payload.players[].games[].state` | `string` | - | État actuel de la partie (`PENDING`, `PAUSING`, `IN_PROGRESS`, `FINISHED`). |
| `payload.players[].games[].players_count` | `number` | - | Nombre actuel de joueurs. |
| `payload.players[].games[].min_players` | `number` | - | Nombre minimum de joueurs requis pour démarrer la partie (`0` si aucun minimum). Plafonné à `max_players` s'il est supérieur. |
| `payload.players[].games[].max_players` | `number` | - | Nombre maximum de joueurs (ou `null` pour illimité). |
| `payload.players[].games[].observers_count` | `number` | - | Nombre actuel d'observateurs. |
| `payload.players[].games[].max_observers` | `number` | - | Nombre maximum d'observateurs (ou `null` pour illimité). |
| `payload.players[].games[].requires_password` | `boolean` | - | `true` si un mot de passe est requis pour rejoindre. |
| `payload.players[].games[].role` | `string` | - | Rôle du joueur dans la partie (`PLAYER` ou `OBSERVER`). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`PLAYER_LIST_ALL_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour consulter la liste complète des joueurs. |

---

### Exclusion d'un joueur ou d'un observateur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `GROUP_ADMIN` (pour ses groupes) ou `ADMIN`

Force le retrait d'un joueur ou d'un observateur d'une partie.

#### Exemple

```json
{
  "type": "GAME_KICK",
  "version": 2,
  "payload": {
    "game_id": "uuid_de_la_partie",
    "target_id": "uuid_du_joueur_ou_observateur",
    "reason": "Comportement inapproprié"
  }
}
```

#### Champs (`GAME_KICK`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_KICK"` |
| `version` | `number` | Oui | `2` |
| `payload.game_id` | `string` | Oui | UUID de la partie concernée. |
| `payload.target_id` | `string` | Oui | UUID de la personne à exclure. |
| `payload.reason` | `string` | Non | Raison de l'exclusion. |

#### Réponse (`GAME_KICK_RESPONSE`)

```json
{
  "type": "GAME_KICK_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "game_id": "uuid_de_la_partie",
    "target_id": "uuid_du_joueur_ou_observateur",
    "message": "Player kicked successfully"
  }
}
```

#### Champs (`GAME_KICK_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"GAME_KICK_RESPONSE"` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si l'exclusion a réussi. |
| `payload.game_id` | `string` | Non | UUID de la partie concernée (en cas de succès). |
| `payload.target_id` | `string` | Non | UUID du joueur ou observateur exclu (en cas de succès). |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`GAME_KICK_RESPONSE`)

| Code | Description |
|---|---|
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. |
| `PLAYER_NOT_FOUND` | La personne spécifiée n'existe pas ou n'est pas trouvée. |
| `NOT_IN_GAME` | La personne spécifiée n'est pas présente dans cette partie. |
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour exclure cette personne. |

---

### Gestion des comptes utilisateurs

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Permet de modifier des comptes utilisateurs.

#### Mise à jour d'un compte (`USER_UPDATE`)

```json
{
  "type": "USER_UPDATE",
  "version": 2,
  "payload": {
    "username": "nom_utilisateur",
    "role": "GROUP_ADMIN",
    "managed_groups": ["group_id_1", "group_id_2"]
  }
}
```

#### Réponse (`USER_UPDATE_RESPONSE`)

```json
{
  "type": "USER_UPDATE_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "message": "User updated successfully"
  }
}
```

#### Champs des réponses utilisateur

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si l'opération a réussi. |
| `payload.error_code` | `string` | Non | Code d'erreur (`USER_NOT_FOUND`, `INSUFFICIENT_PERMISSIONS`, etc.). |
| `payload.message` | `string` | Oui | Message de confirmation ou d'erreur. |

---

### Liste de tous les comptes utilisateurs

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Récupère la liste de tous les comptes utilisateurs enregistrés sur le serveur.

#### Exemple

```json
{
  "type": "USER_LIST_ALL",
  "version": 2,
  "payload": {}
}
```

#### Réponse (`USER_LIST_ALL_RESPONSE`)

```json
{
  "type": "USER_LIST_ALL_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "users": [
      {
        "username": "alice",
        "role": "PLAYER",
        "managed_groups": []
      },
      {
        "username": "bob",
        "role": "GROUP_ADMIN",
        "managed_groups": ["uuid_groupe_1"]
      }
    ]
  }
}
```

#### Champs (`USER_LIST_ALL_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `payload.success` | `boolean` | Oui | `true` si la requête a réussi. |
| `payload.users` | `array` | Non | Liste des objets utilisateurs. |
| `payload.users[].username` | `string` | - | Nom d'utilisateur. |
| `payload.users[].role` | `string` | - | Rôle de l'utilisateur. |
| `payload.users[].managed_groups` | `array` | - | Liste des UUIDs des groupes administrés. |

---

### Configuration du serveur

**Direction :** Client → Serveur  
**Transport :** TCP  
**Encodage :** JSON UTF-8  
**Niveau d'accès minimal :** `ADMIN`

Permet de modifier les paramètres de configuration du serveur en temps réel.

#### Exemple (Désactivation des comptes persistants)

```json
{
  "type": "SERVER_CONFIG_SET",
  "version": 2,
  "payload": {
    "user_registration_enabled": false,
    "orphan_games_allowed": false,
    "unauthenticated_game_creation_allowed": false,
    "unauthenticated_player_join_allowed": false,
    "unauthenticated_observer_join_allowed": false
  }
}
```

#### Champs (`SERVER_CONFIG_SET`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_CONFIG_SET"` |
| `version` | `number` | Oui | `2` |
| `payload.user_registration_enabled` | `boolean` | Non | Active/Désactive l'inscription de nouveaux comptes utilisateur via `USER_CREATE` au niveau `BASE`. |
| `payload.name` | `string` | Non | Définit le nom du serveur. Sa modification déconnecte tous les clients connectés. |
| `payload.orphan_games_allowed` | `boolean` | Non | Autorise ou interdit la création de parties orphelines, sans `group_id`. |
| `payload.unauthenticated_game_creation_allowed` | `boolean` | Non | Autorise ou interdit la création de parties par une session `BASE` sans utilisateur authentifié. |
| `payload.unauthenticated_player_join_allowed` | `boolean` | Non | Autorise ou interdit à une session `BASE` sans utilisateur authentifié de rejoindre une partie comme joueur. |
| `payload.unauthenticated_observer_join_allowed` | `boolean` | Non | Autorise ou interdit à une session `BASE` sans utilisateur authentifié de rejoindre une partie comme observateur. |
| `payload.participants_visible_to_all` | `boolean` | Non | Rend les participants des parties visibles par tous les clients (`true`), ou uniquement par les administrateurs du serveur, les administrateurs du groupe de chaque partie et le créateur de chaque partie (`false`). |
| `payload.server_password` | `string` | Non | Définit le nouveau mot de passe général du serveur. |
| `payload.hidden` | `boolean` | Non | Définit si le serveur est masqué sur le réseau. |
| `payload.persistence_periodicity` | `number` | Non | Définit la période de sauvegarde de la persistance en secondes (`0` pour désactiver la sauvegarde périodique). |

#### Réponse (`SERVER_CONFIG_SET_RESPONSE`)

```json
{
  "type": "SERVER_CONFIG_SET_RESPONSE",
  "version": 2,
  "payload": {
    "success": true,
    "updated_fields": ["user_registration_enabled"],
    "message": "Configuration updated successfully"
  }
}
```

#### Champs (`SERVER_CONFIG_SET_RESPONSE`)

| Champ | Type JSON | Obligatoire | Description |
|---|---|---:|---|
| `type` | `string` | Oui | `"SERVER_CONFIG_SET_RESPONSE"` |
| `version` | `number` | Oui | `2` |
| `payload.success` | `boolean` | Oui | `true` si la configuration a été mise à jour. |
| `payload.updated_fields` | `array` | Non | Liste des champs effectivement appliqués en cas de succès. |
| `payload.updated_fields[]` | `string` | - | Nom d'un champ modifié. |
| `payload.error_code` | `string` | Non | Code d'erreur en cas d'échec. |
| `payload.message` | `string` | Oui | Message d'information ou d'erreur. |

#### Codes d'erreur (`SERVER_CONFIG_SET_RESPONSE`)

| Code | Description |
|---|---|
| `INSUFFICIENT_PERMISSIONS` | Le client n'a pas les droits nécessaires pour modifier la configuration du serveur. |
| `INVALID_DATA` | Au moins un paramètre de configuration est invalide ou incohérent. |
| `ORPHAN_GAMES_DISABLED` | La création de parties sans groupe est interdite par la configuration du serveur. |
| `AUTHENTICATION_REQUIRED` | Un utilisateur authentifié est requis pour créer une partie. |
---

## Schémas de séquence

Les schémas suivants illustrent la succession des messages pour les activités représentatives du serveur. Ils sont indicatifs et ne remplacent pas les règles détaillées dans les sections précédentes.

### Connexion

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Serveur

    C->>S: DISCOVERY (UDP)
    S-->>C: DISCOVERY_RESPONSE (UDP)
    C->>S: TCP connect
    C->>S: PROTOCOL_INFO
    alt serveur de révision 2.1 ou supérieure
        S-->>C: PROTOCOL_INFO_RESPONSE (revision, features)
    else serveur de révision 2.0
        S-->>C: ERROR (UNKNOWN_TYPE)
    end
    opt password_required = true
        C->>S: SERVER_AUTH
        S-->>C: AUTH_RESPONSE
    end
    opt compte utilisateur
        C->>S: USER_LOGIN
        S-->>C: AUTH_RESPONSE
    end
```

### Création d'un compte

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Serveur

    C->>S: TCP connect
    opt password_required = true
        C->>S: SERVER_AUTH
        S-->>C: AUTH_RESPONSE
    end
    C->>S: USER_CREATE
    S-->>C: USER_CREATE_RESPONSE
```

### Création d'un joueur

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Serveur

    C->>S: TCP connect
    opt password_required = true
        C->>S: SERVER_AUTH
        S-->>C: AUTH_RESPONSE
    end
    C->>S: PLAYER_CREATE
    S-->>C: PLAYER_CREATE_RESPONSE
    C->>S: PLAYER_LIST
    S-->>C: PLAYER_LIST_RESPONSE
```

### Création et lancement d'une partie

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Serveur
    participant P as Participants

    C->>S: GAME_CREATE
    S-->>C: GAME_CREATE_RESPONSE
    C->>S: GAME_JOIN (PLAYER ou OBSERVER)
    S-->>C: GAME_JOIN_RESPONSE
    opt notification d'état initial
        S-->>P: GAME_STATE_CHANGED (PENDING)
    end
    C->>S: GAME_CONTROL (START)
    S-->>C: GAME_CONTROL_RESPONSE
    opt démarrage diffusé
        S-->>P: GAME_STATE_CHANGED (IN_PROGRESS)
    end
```

### Création d'une partie avec un modèle de factory

```mermaid
sequenceDiagram
    participant A as Administrateur
    participant C as Créateur
    participant U1 as Utilisateur 1
    participant U2 as Utilisateur 2
    participant S as Serveur

    A->>S: FACTORY_TEMPLATE_CREATE
    S-->>A: FACTORY_TEMPLATE_CREATE_RESPONSE
    C->>S: FACTORY_TEMPLATE_LIST
    S-->>C: FACTORY_TEMPLATE_LIST_RESPONSE
    opt aperçu du modèle
        C->>S: FACTORY_TEMPLATE_GET
        S-->>C: FACTORY_TEMPLATE_GET_RESPONSE
    end
    C->>S: GAME_CREATE (factory_template_id)
    S-->>C: GAME_CREATE_RESPONSE
    U1->>S: GAME_FACTORY_GET
    S-->>U1: GAME_FACTORY_GET_RESPONSE
    U2->>S: GAME_FACTORY_GET
    S-->>U2: GAME_FACTORY_GET_RESPONSE
    U1->>S: GAME_FACTORY_JOIN (values)
    S-->>U1: GAME_FACTORY_JOIN_RESPONSE
    S-->>U2: GAME_FACTORY_UPDATED (exclusions)
    U2->>S: GAME_FACTORY_JOIN (values)
    S-->>U2: GAME_FACTORY_JOIN_RESPONSE
```

### Création d'une partie avec la factory d'un groupe

```mermaid
sequenceDiagram
    participant A as Administrateur
    participant C as Créateur
    participant S as Serveur

    A->>S: FACTORY_TEMPLATE_CREATE (factory_type=game_factory)
    S-->>A: FACTORY_TEMPLATE_CREATE_RESPONSE
    A->>S: GROUP_CREATE (game_factory_template_id)
    S-->>A: GROUP_CREATE_RESPONSE
    C->>S: GROUP_FACTORY_GET
    S-->>C: GROUP_FACTORY_GET_RESPONSE
    C->>S: GAME_CREATE (game_factory_values)
    S-->>C: GAME_CREATE_RESPONSE
    S-->>C: GAME_CREATION_FACTORY_UPDATED (exclusions)
```

### Évolution de la partie

```mermaid
sequenceDiagram
    participant P as Participants
    participant S as Serveur

    S-->>P: GAME_EVENT
    S-->>P: GAME_STATE_CHANGED
    S-->>P: GAME_TURN_CHANGED
    P->>S: GAME_ACTION
    S-->>P: GAME_ACTION_RESPONSE
```

### Quitter la partie

```mermaid
sequenceDiagram
    participant P as Participants
    participant S as Serveur

    P->>S: GAME_LEAVE
    S-->>P: GAME_LEAVE_RESPONSE
    alt partie encore en cours
        S-->>P: GAME_STATE_CHANGED ou GAME_EVENT
    else partie terminée
        S-->>P: GAME_STATE_CHANGED (FINISHED)
    end
```

### Intégration dans un groupe

```mermaid
sequenceDiagram
    participant A as Admin de groupe
    participant S as Serveur
    participant B as Clients abonnés

    A->>S: GROUP_ADD_GAME
    S-->>A: GROUP_ADD_GAME_RESPONSE
    S-->>B: GROUP_GAME_ADDED
    A->>S: GROUP_REMOVE_GAME
    S-->>A: GROUP_REMOVE_GAME_RESPONSE
    S-->>B: GROUP_GAME_REMOVED
```

### Abonnement à un groupe

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Serveur

    C->>S: GROUP_SUBSCRIBE
    S-->>C: GROUP_SUBSCRIBE_RESPONSE
    S-->>C: GROUP_GAME_ADDED
    S-->>C: GROUP_GAME_UPDATED
    S-->>C: GROUP_GAME_REMOVED
    C->>S: GROUP_UNSUBSCRIBE
    S-->>C: GROUP_UNSUBSCRIBE_RESPONSE
```

---

## Annexe : Récapitulatif des notifications

Ce tableau regroupe l'ensemble des notifications envoyées par le serveur, classées par domaine.

| Type de notification | Description | Diffusion |
|---|---|---|
| `SERVER_SHUTDOWN` | Prévient les clients que le serveur va s'arrêter prochainement. | Tous les clients connectés |
| `GROUP_GAME_ADDED` | Informe les clients qu'une partie vient d'être ajoutée à un groupe. | Clients abonnés au groupe |
| `GROUP_GAME_REMOVED` | Informe les clients qu'une partie vient d'être retirée d'un groupe. | Clients abonnés au groupe |
| `GROUP_GAME_UPDATED` | Informe les clients qu'une partie d'un groupe a changé d'état ou de propriétés visibles. | Clients abonnés au groupe |
| `GAME_EVENT` | Notifie les participants d'une action effectuée par l'un d'entre eux ou par le serveur. | Clients connectés à la partie |
| `GAME_STATE_CHANGED` | Informe les clients que l'état global ou personnalisé de la partie a été modifié. | Clients connectés à la partie |
| `GAME_TURN_CHANGED` | Prévient les clients connectés qu'un nouveau tour commence et identifie le joueur actif. | Clients connectés à la partie |
| `GAME_FACTORY_UPDATED` | Informe les clients préparant un formulaire de création de joueur que les valeurs déjà prises dans la partie ont changé. | Sessions abonnées à la factory de la partie (voir `GAME_FACTORY_GET`) |
| `GAME_CREATION_FACTORY_UPDATED` | Informe les clients préparant un formulaire de création de partie que les valeurs déjà prises dans la factory de parties d'un groupe ont changé. | Sessions abonnées à la factory du groupe (voir `GROUP_FACTORY_GET`) |

---

## Annexe : Récapitulatif des codes d'erreur

Ce tableau regroupe l'ensemble des codes d'erreur définis dans le protocole, classés par ordre alphabétique.

| Code | Description | Utilisé dans |
|---|---|---|
| `ACCOUNT_DISABLED` | Le compte utilisateur a été désactivé par un administrateur. | `AUTH_RESPONSE` |
| `ALREADY_AUTHENTICATED` | Le client est déjà authentifié avec un compte utilisateur. | `AUTH_RESPONSE` |
| `ALREADY_IN_GAME` | Le joueur participe déjà à cette partie ou à une autre partie (un objet **Joueur** ne peut participer qu'à une seule partie), ou son état ne peut être remis à zéro tant qu'il participe à une partie. | `GAME_JOIN_RESPONSE`, `PLAYER_UPDATE_RESPONSE` |
| `ALREADY_SUBSCRIBED` | Le client est déjà abonné à ce groupe. | `GROUP_SUBSCRIBE_RESPONSE` |
| `CANNOT_DELETE_SELF` | Un administrateur ne peut pas supprimer son propre compte via cette requête. | `USER_DELETE_RESPONSE` |
| `FACTORY_TEMPLATE_NOT_FOUND` | Le modèle de factory spécifié n'existe pas. | `GAME_CREATE_RESPONSE`, `GROUP_CREATE_RESPONSE`, `GROUP_FACTORY_SET_RESPONSE`, `FACTORY_TEMPLATE_GET_RESPONSE`, `FACTORY_TEMPLATE_UPDATE_RESPONSE`, `FACTORY_TEMPLATE_DELETE_RESPONSE` |
| `GAME_ALREADY_STARTED` | La partie a déjà commencé (ou n'accepte plus de joueurs). | `GAME_JOIN_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE`, `GAME_CONTROL_RESPONSE` |
| `GAME_FINISHED` | La partie est déjà terminée. | `GAME_PLAYER_ORDER_RESPONSE` |
| `GAME_FULL` | Le nombre maximum de joueurs ou d'observateurs est atteint. | `GAME_JOIN_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE` |
| `GAME_NOT_FOUND` | La partie spécifiée n'existe pas. | `GAME_JOIN_RESPONSE`, `GAME_FACTORY_GET_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE`, `GAME_LEAVE_RESPONSE`, `GAME_CONTROL_RESPONSE`, `GAME_PLAYER_ORDER_RESPONSE`, `GAME_ACTION_RESPONSE`, `GAME_NEXT_TURN_RESPONSE`, `GROUP_ADD_GAME_RESPONSE`, `GAME_KICK_RESPONSE`, `GAME_PARTICIPANTS_LIST_RESPONSE` |
| `GAME_NOT_STARTED` | La partie n'est pas dans l'état requis pour l'action. | `GAME_CONTROL_RESPONSE` |
| `GAME_NOT_TURN_BASED` | La partie n'est pas configurée pour le tour par tour. | `GAME_PLAYER_ORDER_RESPONSE`, `GAME_NEXT_TURN_RESPONSE` |
| `GAME_PAUSED` | L'action est refusée car la partie est en pause. | `GAME_ACTION_RESPONSE` |
| `GROUP_NOT_FOUND` | Le groupe spécifié n'existe pas. | `GAME_LIST_RESPONSE`, `GAME_CREATE_RESPONSE`, `GROUP_ADD_GAME_RESPONSE`, `GROUP_REMOVE_GAME_RESPONSE`, `GROUP_DELETE_RESPONSE`, `GROUP_GAME_LIST_ALL_RESPONSE`, `GROUP_FACTORY_GET_RESPONSE`, `GROUP_FACTORY_SET_RESPONSE` |
| `GROUP_HAS_GAMES` | Le groupe compte déjà des parties ; sa factory de parties ne peut donc pas être créée ou remplacée. | `GROUP_FACTORY_SET_RESPONSE` |
| `GAME_NOT_FOUND_IN_GROUP` | La partie spécifiée n'est pas présente dans ce groupe. | `GROUP_REMOVE_GAME_RESPONSE` |
| `INSUFFICIENT_PERMISSIONS` | Droits insuffisants pour effectuer l'action. | `GROUP_GAME_LIST_ALL_RESPONSE`, `PLAYER_LIST_ALL_RESPONSE`, `SERVER_CONFIG_GET_RESPONSE`, `SERVER_CONFIG_SET_RESPONSE`, `SERVER_AUDIT_LOG_GET_RESPONSE`, `GAME_KICK_RESPONSE`, `GAME_PARTICIPANTS_LIST_RESPONSE`, *plusieurs autres réponses* |
| `PERSISTENCE_ERROR` | Une erreur est survenue lors d'une opération de persistance. | `SERVER_PERSISTENCE_SAVE_RESPONSE`, `SERVER_PERSISTENCE_RELOAD_RESPONSE` |
| `INVALID_ACTION` | L'action demandée n'est pas reconnue ou refusée par la logique. | `GAME_CONTROL_RESPONSE`, `GAME_PLAYER_ORDER_RESPONSE`, `GAME_ACTION_RESPONSE` |
| `INVALID_CREDENTIALS` | Nom d'utilisateur ou mot de passe incorrect. | `AUTH_RESPONSE` |
| `INVALID_DATA` | Données fournies invalides ou mal formées. | `USER_CREATE_RESPONSE`, `USER_UPDATE_RESPONSE`, `GAME_CREATE_RESPONSE`, `GROUP_CREATE_RESPONSE`, `GROUP_FACTORY_SET_RESPONSE`, `SERVER_CONFIG_SET_RESPONSE`, `SERVER_AUDIT_LOG_GET_RESPONSE`, `PLAYER_CREATE_RESPONSE`, `FACTORY_TEMPLATE_CREATE_RESPONSE`, `FACTORY_TEMPLATE_UPDATE_RESPONSE` |
| `INVALID_GROUP_PASSWORD` | Le mot de passe du groupe est absent ou incorrect. | `GAME_CREATE_RESPONSE`, `GAME_FACTORY_GET_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE`, `GROUP_ADD_GAME_RESPONSE`, `GROUP_FACTORY_GET_RESPONSE`, `GROUP_FACTORY_SET_RESPONSE`, `GROUP_SUBSCRIBE_RESPONSE` |
| `INVALID_NAME` | Le nom fourni est invalide ou déjà utilisé. | `PLAYER_CREATE_RESPONSE`, `PLAYER_UPDATE_RESPONSE` |
| `INVALID_OPTION` | Une option de la définition d'un modèle de factory (joueurs ou parties) est invalide. | `FACTORY_TEMPLATE_CREATE_RESPONSE`, `FACTORY_TEMPLATE_UPDATE_RESPONSE` |
| `INVALID_OPTION_VALUE` | Une valeur d'option est inconnue, de type incompatible ou non valide pour la factory de la partie ou du groupe. | `GAME_JOIN_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE`, `GAME_CREATE_RESPONSE` |
| `INVALID_PASSWORD` | Le mot de passe (serveur ou partie) est incorrect. | `AUTH_RESPONSE`, `GAME_JOIN_RESPONSE`, `GAME_FACTORY_GET_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE` |
| `INVALID_RANK` | Le rang spécifié est en dehors des limites. | `GAME_PLAYER_ORDER_RESPONSE` |
| `LACKING_OPTION` | Le joueur ou la partie ne porte pas de valeur pour une option de la factory, ou une option n'a plus de valeur possible. | `GAME_JOIN_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE`, `GAME_CREATE_RESPONSE` |
| `LIMIT_REACHED` | Le nombre maximum de parties sur le serveur est atteint. | `GAME_CREATE_RESPONSE` |
| `NO_GAME_FACTORY` | Le groupe n'est pas doté d'une factory de parties. | `GAME_CREATE_RESPONSE`, `GROUP_FACTORY_GET_RESPONSE` |
| `NO_PLAYER_FACTORY` | La partie n'est pas dotée d'une factory de joueurs. | `GAME_FACTORY_GET_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE` |
| `NOT_ENOUGH_PLAYERS` | La partie ne compte pas le nombre minimum de joueurs requis pour démarrer. | `GAME_CONTROL_RESPONSE` |
| `NOT_IN_GAME` | Le joueur n'est pas présent dans cette partie. | `GAME_LEAVE_RESPONSE`, `GAME_KICK_RESPONSE` |
| `NOT_SUBSCRIBED` | Le client n'est pas abonné à ce groupe. | `GROUP_UNSUBSCRIBE_RESPONSE` |
| `NOT_YOUR_TURN` | Ce n'est pas le tour de ce joueur. | `GAME_ACTION_RESPONSE`, `GAME_NEXT_TURN_RESPONSE` |
| `OPTION_ALREADY_EXISTS` | Le nom d'une option est identique à la clé figée d'une option précédente du modèle. | `FACTORY_TEMPLATE_CREATE_RESPONSE`, `FACTORY_TEMPLATE_UPDATE_RESPONSE` |
| `OPTION_VALUE_ALREADY_GIVEN` | Une valeur choisie pour une option unique est déjà portée par un autre joueur de la partie ou une autre partie du groupe. | `GAME_JOIN_RESPONSE`, `GAME_FACTORY_JOIN_RESPONSE`, `GAME_CREATE_RESPONSE` |
| `PLAYER_NOT_FOUND` | Le joueur spécifié n'existe pas ou n'est pas trouvé. | `PLAYER_UPDATE_RESPONSE`, `GAME_JOIN_RESPONSE`, `GAME_LEAVE_RESPONSE`, `GAME_CONTROL_RESPONSE`, `GAME_PLAYER_ORDER_RESPONSE`, `GAME_ACTION_RESPONSE`, `GAME_KICK_RESPONSE` |
| `REGISTRATION_DISABLED` | La création de compte est désactivée pour ce niveau d'accès. | `USER_CREATE_RESPONSE` |
| `UNKNOWN_TYPE` | Le type de message n'est pas reconnu par le serveur, par exemple un message introduit par une révision du protocole que le serveur ne prend pas en charge. | `ERROR` |
| `UNSUPPORTED_VERSION` | La version majeure du protocole indiquée dans le champ `version` n'est pas prise en charge. | `ERROR` |
| `USER_ALREADY_EXISTS` | Un utilisateur avec ce nom existe déjà. | `USER_CREATE_RESPONSE` |
| `USER_NOT_FOUND` | L'utilisateur spécifié n'existe pas. | `AUTH_RESPONSE`, `USER_UPDATE_RESPONSE`