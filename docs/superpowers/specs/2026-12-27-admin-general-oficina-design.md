# Administración general de la Oficina · diseño · 2026-12-27

**Autora:** Ada (GLM) · **Estado:** APROBADO por Fernando el 28-dic-2026 («sí a las 3»: las tres decisiones de §12, afirmativas) · **Nada de esto está construido todavía.**
**Encargo:** Fernando, 27-dic-2026: «crear una plataforma de administración completa de las cosas comunes de la oficina, un sistema de permisos para varios administradores».
**Dónde se registra:** OpenProject OP 531 (administración de la Oficina) e OP 358 (retomo de la Oficina).
**Revisión:** pasó una revisión de constructor el 27-dic; sus cinco correcciones están incorporadas. El 28-dic se corrigió §9.3 (qué se puede revertir sin restaurar) y el tamaño de la fase 0 tras el reconocimiento del instalador y la migración.

---

## 1. Intención y por qué

La Oficina Virtual (`https://virtualoffice.axioma-ia.io`) está publicada y sana, pero su administración es una sola pantalla («Usuarios», `frontend/src/pages/OfficeUsers.jsx`) que solo muestra personas, invitaciones y proyectos. Todo lo común de la oficina —motores de IA, correo saliente, nombre e idioma del sistema, quién es administrador y de qué— no se administra desde la web, y varias de esas cosas **no se pueden hacer de ninguna forma** (§4.3).

Queremos una zona propia de administración, con un menú, donde **varios administradores** trabajen a la vez y cada uno vea y haga solo lo que se le concedió.

## 2. Objetivos

1. Una zona de administración con menú, dueña de todo lo común de la oficina: personas, proyectos, motores, correo, apariencia y registro de actividad.
2. Permisos **por área** para varios administradores: el superadministrador marca qué áreas tiene cada uno.
3. Cada acción administrativa deja recibo y se puede leer y filtrar desde la web.
4. Que se pueda **actualizar** la Oficina a una versión nueva (hoy no existe ese procedimiento).
5. Nadie pierde el acceso que hoy tiene; ningún administrador recibe más permisos que los que se le marquen.

## 3. No-objetivos

- Salas 3D configurables, Junta Directiva, publicación de entregables, grabación de sesiones: trabajo de Codex ya anotado (OP 343, OP 345); se coordina, no se pisa.
- Conectar la pantalla ni el correo de Axioma: Fernando decidió el 27-oct que son dos productos separados.
- Facturación, hojas de horas, plantillas de proyecto.
- Subida de logotipo o imágenes (si no existe ya un campo de marca, queda fuera de esta versión).
- Sincronizar el catálogo de modelos dentro de la oficina: hoy los modelos entran a su base por importación. La pantalla de motores elige entre los que ya estén.

## 4. Lo que hay hoy (verificado en el código el 27-dic)

### 4.1 Autoridad

- El que decide es el servidor, en cada petición: `backend/virtual_office/authority.py:183-274` (`_authorize`). Falla cerrado.
- Nueve operaciones en `backend/virtual_office/capabilities.py`. Las de administración son `ADMINISTER_OFFICE`, `ADMINISTER_OFFICE_IDENTITY_SECURITY`, `VIEW_OFFICE_DIRECTORY`, `INVITE_OFFICE_PERSON`.
- Tres roles globales en `office_account_profile.global_role`: `COLLABORATOR`, `GENERAL_ADMIN`, `OFFICE_SUPERUSER`.
- La delegación es **binaria**: tabla `office_admin_delegation` (`backend/virtual_office/migrations.py:9`), una fila por (tenant, usuario, `capability`), pero la restricción `chk_office_admin_delegation_capability` **solo admite `ADMINISTER_OFFICE`**. Un `GENERAL_ADMIN` con esa delegación activa puede: ver el directorio, invitar cuentas y gestionar miembros de los proyectos activos. Sin ella, no puede nada de oficina (`office_delegation_missing`).
- El estado de una persona es `ACTIVE` o `REVOKED` (`chk_office_account_profile_status`). No existe «suspendida». La revocación es definitiva y solo la hace el superusuario sobre otra persona (`people.py:201`). Un superusuario no puede degradarse a sí mismo (`people.py:391-393`).
- Crear proyectos es hoy **solo del superusuario** (`projects.py:94-96`, `namespace_adapter.py:38-39`). Ver los agentes de un proyecto exige poder ver ese proyecto (`agents.py:129`, `VIEW_PROJECT`).
- Los cambios de rol y delegación se hacen bajo candado y dejan recibo tipado en la misma transacción (`office_people_authority_event`). Esa tabla tiene tres candados: un juego cerrado de acciones, un trigger que exige el evento de autorización enlazado y permitido, y una atestación de forma al arrancar (`backend/db/runtime_contract.py:108-112`). Una acción nueva no puede dejar recibo ahí sin ampliar los tres.

### 4.2 Motores: lo que el código protege

- Un motor es una **unión de un modelo del catálogo y una credencial activa**, sellada con una huella (`migrations.py:29-32`, `engine_resolver.py:98-110`). Si la credencial deja de estar activa, el motor queda inutilizable hasta re-atestarse.
- Solo se escribe por CLI (`engine_activation_cli.py`): proveedor cerrado a `zhipu`; lee proveedor, modelo y la credencial activa más reciente; **nunca recibe una URL ni una llave**. Comentario literal de la migración: *«A browser never supplies a URL, credential or model id»*.
- El proceso web tiene **prohibido** escribir `office_engine` y `office_agent_runtime_config` (`backend/db/runtime_privileges.py:19-32`, `_FORBIDDEN_TABLES`; commit `5c340e00`, 20-oct, a nombre de Fernando: *protected DB runtime*). Los privilegios del proceso web son un manifiesto cerrado (`ops/migration/runtime-table-privileges-v2.txt`): hoy `credential INSERT,UPDATE`, `jax_project_scope INSERT`, `office_project_vertical INSERT`. La revisión del esquema incluye el resumen de ese manifiesto, y el arranque exige coincidencia exacta.
- Los límites de agentes (`office_agent_runtime_config`) son **un único renglón global** con topes fijos y disparador de versión, no por motor.

### 4.3 Pantallas y rutas

- `frontend/src/App.jsx:138-161`: `/virtual-office`, `/virtual-office/admin/usuarios`, `/virtual-office/admin/correo`, `/account/security`, `/office/invitation`. Rutas hermanas; no hay ruta padre de administración.
- El proceso de la oficina solo monta autenticación, 4 rutas de correo, `GET /api/apariencia` y el prefijo `/api/virtual-office/` (`backend/office_main.py:63-91`). nginx (`^~ /api/virtual-office/`) y `test_office_dedicated_app.py` ya cubren ese prefijo: **ruta nueva bajo `/api/virtual-office/admin/…` no exige tocar nginx**.
- Las 4 rutas de correo exigen hoy `OFFICE_SUPERUSER`, dos veces (`backend/api/admin/smtp.py:76-88` y `backend/office_main.py:114-118`), con la autoridad bloqueada bajo cursor hasta terminar el efecto.
- La oficina no actualiza proyectos directamente: usa el gancho canónico del par JAX (`projects.py:467`). No existe en la oficina ninguna operación de archivar; el estado archivado ya existe en el esquema y el resolvedor solo permite limpiar miembros de un alcance archivado (`authority.py:208-213`).
- Patrón copiable de Axioma: `frontend/src/pages/Admin.jsx` + `components/admin/AdminSidebar.jsx` (menú lateral `w-52`, `<main data-foco-inicial tabIndex={-1} overflow-y-auto>`, `Toast`). No se reutiliza tal cual: tiene `/admin/` fijo y pruebas que fijan el número de enlaces.
- Reutilizables tal cual: `OfficeProjectCreator`, `OfficeInvitationManager`, `OfficeProjectMembershipManager`, `Dialogo`, `ConfirmacionSuma`, `ConfirmarAccion`, `AlertaError`, `PasswordInput`, `MarcaOficina`, `TAMANO_BOTON_ACCION`/`TAMANO_MINIMO_TOQUE`.
- No existen componentes de buscador, tabla ni paginación (hoy: botón «Cargar más» con cursor).

### 4.4 Brechas: lo que hoy no se puede hacer

| Falta | Evidencia |
|---|---|
| Crear agentes o cambiar de motor desde la web | `projects.py:443` nunca envía `manage_agents`; `VirtualOffice.jsx:216` lo exige |
| Suspender o reactivar una persona | el estado solo admite `ACTIVE`/`REVOKED` |
| Archivar un proyecto, cambiarlo de vertical | no hay operación; la vertical solo admite INSERT |
| Ver todos los proyectos e invitaciones, buscar | el listado devuelve solo lo visible para cada persona |
| Administrar motores y llaves desde la web | solo por CLI; tablas prohibidas al proceso web |
| Leer el registro de actividad | las tablas existen; no hay endpoint |
| Cambiar nombre, idioma o tema | `PUT /api/admin/config` queda en 404 en la oficina (el boundary lo exige) |
| Reiniciar el segundo factor de otra persona | `POST /api/auth/mfa/root-reset` existe; el boundary lo devuelve 404 y una prueba lo exige |
| **Actualizar el servidor de la oficina** | `install-office-pair-release.py:112-117` lanza `Office pair upgrade requires its own migration procedure`; el runbook `docs/runbooks/office-dedicated-stack.md` solo cubre la instalación inicial |
| Respaldo automático de la base de la oficina | `bin/backup-hall9000.sh` (repo `claude-skills`) no vuelca `axioma_office` |

### 4.5 Restricciones que obligan

- El mismo repositorio sirve a Axioma y a la Oficina. Todo lo nuevo vive bajo el proceso de la oficina y es inerte en Axioma.
- La migración de esquema es solo hacia adelante y aditiva; no corre al arrancar el backend; `office_schema_revision` debe coincidir exactamente. El principal web sin permiso de DDL; sus privilegios se provisionan solo por la vía de root.
- Contraseñas y llaves nunca se muestran ni se guardan en claro; la oficina tiene su propia `FERNET_KEY` (`office-pair-exec.py:7`), con `crypto_secrets.encrypt_secret`/`decrypt_db_secret`.
- CI con piso exacto (`.github/workflows/policy.yml`): Vitest 1581, backend con base 3987, sin base 2446. Archivo reservado: lo integra Fernando o una sesión con su ventana.
- Sin `confirm`/`alert`/`prompt`; solo `Dialogo.jsx` dibuja `fixed inset-0`; solo tokens de color (4 bloques × 51 tokens); contraste 4.5:1 y 3:1 en los 4 temas; objetivos de toque ≥ 24×24 px; i18n `es.js`/`en.js` con paridad.
- Un respaldo sin restauración probada no es respaldo. Un freno sin prueba no es freno. `EXPLAIN` sobre la consulta real antes de dar un índice por bueno.

## 5. Enfoques

**A · Permisos por área sobre lo que ya existe (elegido).** Cada área de administración es una capacidad más en `office_admin_delegation`: una fila por área. El superadministrador marca casillas. La tabla ya tiene una fila por (tenant, usuario, capacidad): solo hay que ampliar su restricción.

**B · Roles de administrador predefinidos** («de personal», «técnico», «de correo»), cada uno un paquete fijo de áreas. Más simple de pintar, pero cada combinación nueva es código nuevo y no encaja en la tabla actual sin añadir otra.

**C · Dejar la delegación de todo-o-nada y solo reordenar la pantalla.** No resuelve «varios administradores» con alcances distintos.

Por qué A: es el mínimo cambio de datos, da el alcance fino que pide Fernando, y la pantalla es la misma (casillas por área).

## 6. Decisiones

**Ya decididas por Fernando (vigentes):** administración propia y completa, sin conectar Axioma (27-oct); «usuarios» son las personas, no los agentes (27-oct); el alta de cuenta no es lo mismo que la membresía en un proyecto (27-oct); los administradores de proyecto conservan la gestión de colaboradores de sus proyectos (27-oct); el segundo factor es opcional (27-oct); plataforma de administración de lo común + permisos para varios administradores (27-dic).

**Llamadas mías (técnicas, reversibles):** el enfoque A; la lista y el nombre de las áreas; el menú y las pantallas; la regla de compatibilidad de la delegación antigua; solo el superadministrador nombra administradores (esta versión); el segundo factor sigue opcional y lo sensible exige reconfirmar; la fase 0 como prerrequisito.

**Decididas por Fernando (28-dic-2026, «sí a las 3»):** las tres preguntas de §12, todas afirmativas; y las dos que yo daba por decididas quedan confirmadas.

## 7. Sistema de permisos

### 7.1 Quién es quién

| Nombre en pantalla | Rol en el sistema | Qué significa |
|---|---|---|
| Superadministrador | `OFFICE_SUPERUSER` | Dueño de la oficina: entra a todo y nombra administradores. Puede haber varios; **nunca cero**. |
| Administrador | `GENERAL_ADMIN` con una o más áreas | Ve y hace solo lo de sus áreas. |
| Colaborador | `COLLABORATOR` | Trabaja en sus proyectos; no entra a la administración. |

Los roles por proyecto (administrador de proyecto, colaborador, cliente) no cambian.

### 7.2 Áreas de administración

Cada área es un valor de `office_admin_delegation.capability`. Las filas se conceden y se revocan; no se borran.

| Área | Capacidad | Quien la tenga, puede |
|---|---|---|
| Personas | `ADMINISTER_PEOPLE` | Ver el directorio completo, invitar cuentas, reenviar una invitación, suspender y reactivar **colaboradores**, dar y quitar acceso a proyectos con los mismos límites de rol que hoy exige el servidor. |
| Proyectos | `ADMINISTER_PROJECTS` | Ver todos los proyectos (nombre, estado, vertical, miembros), editar sus datos, archivar y reabrir, cambiar de vertical, administrar miembros e invitaciones de cualquiera. **No lee el contenido** de un proyecto ni toca sus agentes. **Crea proyectos** en su oficina (decidido, §12.3). |
| Motores y llaves | `ADMINISTER_ENGINES` | Dar de alta, activar y desactivar motores, rotar su llave, probarlos y fijar los límites globales de ejecución de agentes (decidido, §12.1). |
| Correo | `ADMINISTER_MAIL` | Configurar y probar el correo saliente; ver la bandeja de salidas. |
| Apariencia | `ADMINISTER_APPEARANCE` | Cambiar el nombre del sistema, el idioma y el tema por defecto. |
| Registro | `VIEW_ACTIVITY_LOG` | Leer el registro de actividad. |

**Solo el superadministrador** (no delegable en esta versión): la pantalla **Permisos** (marcar áreas, cambiar el rol global, nombrar o quitar superadministradores); suspender, reactivar o revocar a otro administrador o superadministrador; revocar definitivamente una cuenta; reiniciar el segundo factor de otra persona (decidido, §12.2).

### 7.3 Reglas del servidor

1. Se comprueba en **cada petición**, bajo candado, con el resolvedor actual. El navegador solo usa la lista de áreas para pintar el menú; nunca decide.
2. Un `GENERAL_ADMIN` pasa un área solo si tiene su fila `ACTIVE` (de lo contrario, `office_delegation_missing`). El superusuario pasa siempre.
3. Para tener áreas hay que ser `GENERAL_ADMIN`. Marcar la primera área a un colaborador lo nombra administrador en el mismo gesto; quitarle el rol revoca sus delegaciones activas (ya es así hoy).
4. Solo una persona interna puede ser administradora. Nunca un cliente externo.
5. **Nadie administra a un igual ni a un superior.** Un administrador del área Personas solo actúa sobre colaboradores. Sobre administradores y superadministradores, solo el superadministrador.
6. Invariantes, probadas con su peor caso: **siempre queda al menos un superadministrador activo**; nadie se suspende ni se revoca a sí mismo; un superadministrador no se degrada a sí mismo (ya es así hoy).
7. **Compatibilidad, sin ampliar privilegios:** la delegación antigua `ADMINISTER_OFFICE` conserva exactamente el alcance que tiene hoy y no equivale a ninguna área nueva. En «Permisos» se muestra como «Personas (versión anterior)». Las áreas nuevas solo se conceden marcándolas.
8. Una persona suspendida queda denegada en todas partes y pierde sus sesiones abiertas (misma mecánica que al cambiar la contraseña: sube la versión del token). Reactivar la deja como estaba. Sus accesos y delegaciones no se tocan.
9. **Recibos.** Cada acción nueva —suspender, reactivar, marcar o quitar un área— deja su recibo tipado en `office_people_authority_event`, en la misma transacción. Para eso se amplían sus tres candados (§4.1): el juego de acciones, el trigger (cada acción ligada a su capacidad) y la atestación de arranque.
10. Ninguna acción de este diseño lee ni devuelve una contraseña o llave.

### 7.4 Acciones sensibles: reconfirmar identidad

Exigen que el actor vuelva a probar quién es antes de ejecutarse: rotar una llave; cambiar permisos, rol o superadministradores; suspender, reactivar o revocar una persona; reiniciar un segundo factor ajeno; guardar la contraseña del correo saliente; fijar los límites de agentes.

La prueba es la contraseña actual del actor, y el código del segundo factor si lo tiene activado. Es el mismo patrón que ya usa «desactivar mi segundo factor». El constructor elige entre pedir la contraseña en el diálogo de cada acción o emitir una prueba de corta duración; si opta por la segunda, declara su vigencia y su invalidación en el mismo cambio.

## 8. La zona de administración

### 8.1 Mapa

Ruta padre `/virtual-office/admin` con layout propio (una ventana de alto, menú lateral, área con desplazamiento):

```
/virtual-office/admin            → Resumen (portada)
/virtual-office/admin/personas   → Personas
/virtual-office/admin/proyectos  → Proyectos
/virtual-office/admin/motores    → Motores y llaves
/virtual-office/admin/correo     → Correo (la ruta ya existe)
/virtual-office/admin/apariencia → Apariencia
/virtual-office/admin/registro   → Registro de actividad
/virtual-office/admin/permisos   → Permisos (solo superadministrador)
```

- `/virtual-office/admin/usuarios` redirige a `/personas` (hoy la fija `VirtualOffice.route.test.jsx:51`).
- El menú solo muestra las secciones del actor. Una sección sin permiso devuelve a Resumen.
- El enlace «Administración» va en la cabecera de la Oficina y solo aparece si se entra a alguna sección.
- `GET /virtual-office/session` añade `admin_areas` (lista de capacidades vigentes; todas, si es superadministrador) y `is_superuser`. Los campos actuales no cambian.

### 8.2 Layout

```
┌──────────────┬──────────────────────────────────────────────┐
│ Administración│  Personas                    [Invitar persona]│
│              │  [Buscar nombre o correo__________]  Estado ▾ │
│ ▸ Resumen    │  ─────────────────────────────────────────────│
│   Personas   │  Nombre            Rol        Estado   Acciones│
│   Proyectos  │  Ana Ruiz      Administrador  Activa   Abrir ▸│
│   Motores    │  Luis Paz      Colaborador    Activa   Abrir ▸│
│   Correo     │  …                                [Cargar más]│
│   Apariencia │                                              │
│   Registro   │                                              │
│   Permisos   │                                              │
│              │                                              │
│ ‹ Volver     │                                              │
└──────────────┴──────────────────────────────────────────────┘
```

### 8.3 Secciones

**Resumen.** Tarjetas con lo que hoy necesita atención, cada una con su número y un enlace a su sección. Solo las del área del actor: personas activas, suspendidas y con invitación pendiente; proyectos activos y archivados; invitaciones a punto de vencer; motores activos y el último resultado de su prueba; últimos envíos de correo fallidos; administradores nombrados. Si solo hay un superadministrador, un aviso: «Nombra otro superadministrador».

**Personas.** Lista con buscador y filtro por estado (activa, suspendida, revocada, pendiente de invitación). Ficha: datos, estado, rol global, proyectos con su acceso, segundo factor (sí/no) y las acciones de su área. Invitar y reenviar invitación reutilizan los componentes actuales. Suspender y reactivar usan `ConfirmacionSuma`; sobre administradores solo el superadministrador; revocar sigue donde está.

**Permisos.** Una matriz: una fila por administrador, una columna por área, casillas para marcar. La misma edición está en la ficha de cada persona (un solo componente). Es el corazón de «varios administradores»: de un vistazo se ve quién puede qué.

```
┌────────────────────────────────────────────────────────────────┐
│ Permisos de administración                                      │
│ Marca lo que cada administrador puede hacer.                   │
├──────────────┬──────────┬───────────┬────────┬───────┬─────────┤
│ Persona      │ Personas │ Proyectos │ Motores│ Correo│ Registro│
├──────────────┼──────────┼───────────┼────────┼───────┼─────────┤
│ Ana Ruiz     │   [x]    │    [x]    │   [ ]  │  [ ]  │   [x]   │
│ Luis Paz     │   [x]    │    [ ]    │   [ ]  │  [ ]  │   [ ]   │
│ (versión     │          │           │        │       │         │
│  anterior)   │          │           │        │       │         │
└──────────────┴──────────┴───────────┴────────┴───────┴─────────┘
```

**Proyectos.** Todos los proyectos, con buscador y filtros (estado, vertical). Acciones: editar datos, archivar y reabrir, cambiar de vertical, abrir miembros e invitaciones. Arregla el defecto de §4.4: el servidor calcula `manage_agents` en el detalle del proyecto para quien ya puede ver sus agentes.

**Motores y llaves** (decidido, §12.1). Lista de motores: nombre, modelo, estado, antigüedad de su llave y último resultado de prueba. Alta: se elige un modelo **del catálogo de la oficina** y el proveedor ya registrado; nunca se teclea una URL ni un identificador de modelo. Activar y desactivar: no se desactiva el único motor con agentes vinculados. **Rotar la llave** es una sola acción: se escribe la credencial nueva cifrada, se vuelve a sellar el motor con ella en la misma transacción y la anterior queda en el solapamiento breve que ya usa la rotación del catálogo; la llave se teclea una vez y **no vuelve a mostrarse**. No se ofrece «quitar la llave» de un motor activo: se rota, o se desactiva el motor primero. **Límites de agentes**: un solo formulario global (tokens, tamaño, carreras por ventana, concurrencia, tiempos), con topes fijos.

**Correo.** La pantalla actual (`AdminSmtp` dentro del proceso de la oficina) más una bandeja de salidas: destinatario, tipo de correo, estado, fecha y código de error. Las contraseñas nunca se leen.

**Apariencia.** Nombre del sistema, idioma por defecto y tema por defecto, con una lista cerrada de claves. El efecto es inmediato en la siguiente carga de cualquier usuario (`GET /api/apariencia` ya se sirve).

**Registro de actividad.** Un renglón por hecho: quién, qué hizo, sobre quién o qué, resultado (hecho o denegado), cuándo. Filtros: persona, tipo de acción, resultado y fecha. Por defecto muestra cambios y denegaciones; las lecturas permitidas se incluyen a petición. Une cuatro fuentes que hoy no se leen: `office_authorization_event`, `office_people_authority_event`, `office_profile_revocation_event`, `user_admin_audit` (y `axioma_config_audit` para apariencia y correo).

## 9. Servidor

### 9.1 Rutas nuevas o cambiadas (todas bajo `/api/virtual-office/`)

| Ruta | Área | Para |
|---|---|---|
| `GET /admin/summary` | cualquiera | tarjetas de Resumen |
| `GET /admin/permissions` · `PUT /admin/permissions/{user_id}` | solo superadm. | leer la matriz · fijar el conjunto exacto de áreas |
| `GET /admin/activity` | Registro | registro con filtros y cursor |
| `GET /admin/people` | Personas | listado completo con búsqueda y estado |
| `PUT /people/{user_id}/status` | Personas | suspender (`SUSPENDED`) o reactivar (`ACTIVE`) |
| `GET /admin/projects` | Proyectos | todos los proyectos, con búsqueda y filtros |
| `POST /projects/{id}/archive` · `POST /projects/{id}/unarchive` | Proyectos | archivar y reabrir |
| `PATCH /projects/{id}/vertical` | Proyectos | cambiar de vertical |
| `GET /admin/invitations` | Proyectos | invitaciones de todos los proyectos |
| `GET /admin/engines` · `POST /admin/engines` | Motores | listar · dar de alta (modelo del catálogo) |
| `PUT /admin/engines/{key}` | Motores | activar o desactivar |
| `POST /admin/engines/{key}/rotate` · `POST /admin/engines/{key}/test` | Motores | rotar la llave y re-sellar · prueba real |
| `GET /admin/agent-limits` · `PUT /admin/agent-limits` | Motores | leer · fijar los límites globales |
| `GET /admin/mail/outbox` | Correo | bandeja de salidas |
| `GET /admin/appearance` · `PUT /admin/appearance` | Apariencia | leer · guardar |
| `POST /people/{user_id}/mfa-reset` | solo superadm. | reiniciar el segundo factor de otra persona (§12.2) |

Crear proyectos (`POST /projects`) pasa de «solo superadministrador» a «superadministrador, o administrador con el área Proyectos»; cambian las dos comprobaciones (`projects.py:94-96`, `namespace_adapter.py:38-39`), conservando la regla de que cada quien crea solo en su propia oficina. El reinicio del segundo factor ajeno es una ruta nueva bajo `/api/virtual-office/`; la clásica `/api/auth/mfa/root-reset` sigue oculta en el proceso de la oficina, como hoy.

Las 4 rutas de correo cambian **solo su puerta**: pasan de «solo superadministrador» a «superadministrador, o administrador con el área Correo». El bloqueo de la autoridad bajo cursor hasta terminar el efecto se conserva intacto.

Cada ruta nueva resuelve la autoridad **bajo el mismo cursor de la transacción** en que escribe (patrón ya exigido al correo, `smtp.py:76-88`).

### 9.2 Qué se copia de Axioma y qué no

- `backend/api/admin/credentials.py`: rotación, revocación y prueba de credenciales del catálogo, sin referencias a motores. Se copia su lógica para la rotación. Lo de `jax_engine` vive en `backend/api/admin/models.py`, que **no** se copia.
- `backend/api/admin/config_admin.py`: leer y guardar configuración con auditoría; se copia con lista cerrada de claves (`system_name`, `lang_default`, `theme_default`).
- `backend/models.py` **no** se copia: arrastra el resolvedor de facetas, la sincronización del catálogo y el sello en disco.
- El alta, la rotación y la activación reproducen en la web lo que hoy hace el CLI `activate-office-engine` (jerarquía de candados proveedor → credencial → motor), con el cambio de contrato que apruebe Fernando en §12.1.

### 9.3 Base de datos y privilegios (aditivo, hacia adelante)

1. Ampliar `chk_office_admin_delegation_capability` a las seis capacidades nuevas (la forma de la tabla no cambia). Revisar si el arranque atesta esta tabla y, en tal caso, actualizar la atestación.
2. Ampliar `chk_office_account_profile_status` con `SUSPENDED`.
3. Ampliar los tres candados de `office_people_authority_event` (§7.3.9). Ojo con el bloque `migrations.py:2833-2838`: hoy, si la cláusula almacenada contiene `CREATE_OFFICE_PROJECT`, el migrador la reemplaza por la lista de un solo valor; hay que reescribirlo para que no estreche la lista nueva en la corrida siguiente.
4. **Manifiesto de privilegios del proceso web, versión 3** (aprobado, §12.1): `office_engine INSERT,UPDATE` y `office_agent_runtime_config UPDATE` salen de la lista de prohibidas y entran al manifiesto; `office_project_vertical` gana `UPDATE`. Se provisionan por la vía de root dentro del procedimiento de actualización (fase 0), porque el arranque exige la coincidencia exacta de privilegios y revisión.
5. Índices para el registro por fecha: `(tenant_id, occurred_at)` en `office_authorization_event` y sus equivalentes en las otras fuentes. Hoy existen `(project_id, tenant_id, occurred_at)` y `(actor_user_id, occurred_at)`; ninguno sirve un filtro por oficina y fecha. `EXPLAIN` real antes de darlos por buenos.
6. El estado archivado ya existe en el esquema: no hay cambio de datos, solo la operación (§9.4).
7. Cada cambio sube `office_schema_revision`.

Reversión de código tras migrar, medida en el código el 28-dic: **segura solo para los puntos 1 y 2**, porque la versión anterior no atestigua esas dos restricciones. **No lo es para el punto 3**: el código anterior compara el resumen exacto de la restricción de la tabla de recibos y el cuerpo de su disparador, así que se niega a arrancar; revertir ese cambio exige restaurar la base. **Tampoco para el punto 4**: el manifiesto cambia la revisión y no existe hoy una vía para quitar privilegios concedidos. Por eso cada actualización se ensaya antes en un clon (ida y vuelta), y el procedimiento de la fase 0 dice en cada caso si volver atrás es directo o exige restaurar.

### 9.4 Archivar y mover de vertical

La oficina no actualiza proyectos directamente. Archivar y reabrir van por la operación canónica del par JAX; si el par no la expone, se añade en el repositorio JAX y se vuelve a sellar el par, y se cuenta en la fase 2. La vertical es tabla propia de la oficina y se actualiza allí (con el permiso del punto 9.3.4).

## 10. Accesibilidad, i18n y temas

Mismas reglas que el resto de la Oficina: solo tokens; contraste medido en los 4 temas; objetivos ≥ 24×24 px; foco visible y `data-foco-inicial` al entrar; diálogos solo con `Dialogo`; textos en `es.js` y `en.js` con paridad; el menú lateral es una lista de enlaces navegable con teclado.

## 11. Pruebas y medición

- **Autoridad:** una prueba por cada celda de área × operación × rol, más la delegación antigua sin cambios, más los peores casos de los invariantes (último superadministrador; auto-suspensión; administrador sobre administrador; cliente externo). Esta tabla es el freno del sistema de permisos.
- **Rutas nuevas:** cada una responde 403 con la puerta cerrada y 200 con la abierta; ninguna se monta en el proceso de Axioma; las 4 de correo siguen bloqueando la autoridad hasta terminar el efecto.
- **Acciones sensibles:** sin reconfirmación no se ejecutan; con ella sí.
- **Recibos:** cada acción nueva escribe su renglón en la misma transacción; un renglón sin evento de autorización enlazado lo rechaza el trigger.
- **Motores:** rotar deja el motor utilizable con la credencial nueva; desactivar el único motor con agentes vinculados se rechaza.
- **Crear proyectos:** lo crea el superadministrador y el administrador con el área Proyectos, cada uno solo en su oficina; no lo crea otro administrador ni un colaborador.
- **Segundo factor ajeno:** solo el superadministrador lo reinicia, con reconfirmación y recibo; la persona puede volver a activarlo después.
- **Esquema y privilegios:** instalar desde cero y migrar desde la revisión anterior dan el mismo resultado; el arranque rechaza privilegios que no coincidan con el manifiesto.
- **Carga (antes de publicar, con usuario autenticado):** listar personas y proyectos, y el registro con 100 000 eventos. Se registra p95, peticiones por segundo y punto de degradación en la Biblioteca, con fecha.
- Pisos exactos de CI: se re-miden sobre `main` al integrar.

## 12. Decisiones de Fernando (28-dic-2026, «sí a las 3»)

1. **Motores y llaves se administran desde la web: SÍ.** El código lo impedía a propósito (tablas prohibidas al proceso web, commit del 20-oct; «A browser never supplies a URL, credential or model id»). El contrato cambia solo en esto: el navegador puede entregar **una llave para el proveedor ya registrado**, cifrada y sin volverse a mostrar; nunca una URL ni un modelo. Implica el manifiesto de privilegios versión 3 (§9.3.4).
2. **El superadministrador reinicia el segundo factor de otra persona: SÍ**, con reconfirmación y constancia en el registro.
3. **Un administrador con el área Proyectos crea proyectos: SÍ.** En todo caso no lee el contenido de los proyectos; eso queda con quien participa en cada uno.

Quedan confirmadas las dos que yo daba por decididas: solo el superadministrador nombra administradores, y el segundo factor sigue opcional para todos, con reconfirmación de identidad en las acciones sensibles.

## 13. Fases

Cada fase termina con su PR, su auditoría de escalón 3 sobre el SHA exacto y su despliegue con la ventana de Fernando abierta. Son estimaciones mías, no medidas.

| Fase | Qué entrega | Tamaño |
|---|---|---|
| 0 | **Poder actualizar y respaldar.** Procedimiento de actualización del par de la oficina, con una sección nueva en el runbook: construir el par desde un SHA auditado, instalarlo como release inmutable, respaldo de la base con restauración probada, parar la web, migrar, re-provisionar privilegios, sellar, arrancar y comprobar; y su reversión, incluida la de privilegios. Ensayado en un clon desechable en hall9000 (contenedores y raíz efímeros, como ya hacen las pruebas de instalación), primero con datos sintéticos. En paralelo, en otro repo (`claude-skills`), el paso propio de respaldo de `axioma_office` con restauración probada. | 4–6 días |
| 1 | Centro de administración: layout, menú, Resumen, permisos por área, Registro, arreglo de `manage_agents`. | 3 días |
| 2 | Personas y proyectos completos: suspender, reenviar, archivar, vertical, listados con búsqueda. | 3 días |
| 3 | Motores, llaves, límites de agentes y correo. | 3 días |
| 4 | Apariencia. | 1 día |

Total: 14–16 días de trabajo (la fase 0 pasó de 2–3 a 4–6 días tras medir el instalador, la migración y el respaldo el 28-dic). El orden de la 2 a la 4 se puede cambiar. La ejecución en producción la hace una sesión con la ventana de Fernando abierta, siguiendo el runbook; el volcado de producción no sale de hall9000.

## 14. Riesgos

1. **Conceder de más.** Un error en el resolvedor da acceso que nadie marcó. Frenos: la tabla de pruebas de §11 y auditoría adversarial obligatoria del resolvedor.
2. **Ampliar privilegios del proceso web** (§9.3.4). Revierte una protección deliberada; se limita a tres tablas nombradas y pasa por la misma auditoría.
3. **Dos productos, un código.** Rutas o componentes montados por accidente en Axioma. Freno: pruebas de que el proceso clásico no las expone.
4. **Pisar a Codex.** Tiene trabajo congelado en `backend/virtual_office/*` (OP 343, OP 345). Coordinación por `PENDIENTES.md` y el buzón; mis líneas llevan `[EN CURSO: hall9000.zcode]`.
5. **Archivo reservado.** `policy.yml` fija los pisos exactos: cada fase lo toca y lo integra solo con ventana.

## 15. Lo que queda a decisión del constructor

- Cómo organizar el resolvedor para las capacidades nuevas sin tocar la rama de la delegación antigua.
- Pedir la contraseña en cada acción o usar una prueba de corta duración (§7.4).
- Si el registro se lee como una vista o consulta por fuente.
- Cómo descomponer `OfficeUsers.jsx` y qué partes se convierten en componentes compartidos.
- Los nombres de archivo, la forma del cursor y el interior de los diálogos.
- Si reenviar una invitación necesita ruta propia o basta con revocar y emitir con las que hay.
- El cuerpo exacto del trigger de recibos ampliado.
- (Fase 0, anotado el 29-dic) El activador de la Oficina, `ops/virtualoffice/activate-office-pair-release.sh`, duplica a propósito el bloque `transaction()` de `ops/migration/activate-platform-pair-release.sh`: el clásico es la ruta de activación de producción de JAX y esta fase no lo toca (lo fijan pruebas de contrato). Coste asumido: dos diarios que mantener en sincronía, acotado porque el lanzador valida el esquema y las dos partes tienen pruebas. Unificarlos es una decisión de diseño posterior, no un parche de esta fase.
- (Fase 0, anotado el 29-dic) La actualización del par reemplaza los archivos que no son de la base. Si un release destino cambia `mariadb/docker-compose.yml` o la unidad de la base, el instalador se niega antes de tocar nada: ese cambio va por la fase `database`, con el contenedor parado, y exige el GO de Fernando en ese momento.
