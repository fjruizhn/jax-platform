# Oficina virtual: MariaDB y API propios

El despliegue de `virtualoffice.axioma-ia.io` usa la MariaDB `axioma-office-mariadb`
en `127.0.0.1:3310`, los usuarios OS `officeweb`, `officemigrate` y
`officeinvite`, y los archivos root-owned bajo `/etc/axioma-office`. No se
aplican las migraciones ni los imports a `jax_memory`. El primer propietario
conserva su hash de contraseña; el cambio posterior se hace en «Seguridad de
la cuenta» dentro de Oficina.

## 1. Fijar el release

`SHA` es el commit con CI verde y veredicto Sol sobre ese mismo SHA. Descargarlo
de `origin` a un repositorio efímero root-owned, exigir `fsck` y coincidencia
exacta de `FETCH_HEAD`. Instalar desde ese objeto, nunca desde el worktree
modificable:

```bash
set -euo pipefail
SHA='SHA_COMPLETO_AUDITADO'
SOURCE=$(sudo mktemp -d /var/tmp/office-reviewed.XXXXXXXX)
sudo git -C "$SOURCE" init -q
sudo git -C "$SOURCE" remote add origin https://github.com/fjruizhn/jax-platform.git
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" fetch --no-tags origin "$SHA"
test "$(sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" rev-parse FETCH_HEAD^{commit})" = "$SHA"
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" fsck --strict --no-dangling
STAGE=$(sudo mktemp /var/tmp/office-base-install.XXXXXXXX)
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" show "$SHA:ops/virtualoffice/install-office-base-runtime.sh" | sudo tee "$STAGE" >/dev/null
sudo install -o root -g root -m 0750 "$STAGE" /usr/local/libexec/axioma-office-base-install
sudo unlink "$STAGE"
```

## 2. Crear la base independiente

Medir los `server_id` de las MariaDB existentes y elegir uno diferente. El
instalador crea un secreto raíz propio, copia Compose, transporte y unidad
desde `SHA`, y atesta los bytes instalados. No inicia ni altera JAX.
`/etc/axioma-office` debe ser `root:root 0711` para que `officeweb` y
`officemigrate` atraviesen hasta el selector `0644` sin poder listar el directorio; `deployment.env`,
`runtime.env` y `migrate.env` siguen `0600`, y `mariadb/` sigue `0700`.

```bash
sudo /usr/local/libexec/axioma-office-base-install \
  --source "$SOURCE" --revision "$SHA" --phase database --server-id ID_UNICO
sudo systemctl enable --now axioma-office-database.service
sudo /usr/local/libexec/axioma-office-base-artifact-readiness "$SOURCE" "$SHA" --phase database
sudo /usr/local/libexec/axioma-office-mariadb-admin <<<'SELECT @@server_id,@@hostname;'
```

El resultado debe ser `ID_UNICO` y `axioma-office-db`; Compose crea el esquema
`axioma_office` separado. Conservar `/var/lib/axioma-office-mariadb` en el respaldo; probar
restauración en otra instancia antes de cambiar el ingreso público.

## 3. Principales, migración y propietario

Preparar `/etc/axioma-office/deployment.env` como `root:root 0600` con el
esquema `axioma_office` y los valores verificados para esta instalación:

```dotenv
JAX_DB_HOST=127.0.0.1
JAX_DB_PORT=3310
JAX_DB_NAME=axioma_office
JAX_DB_GRANTEE_HOST=HOST_MEDIDO_DEL_PUENTE_DOCKER
JAX_RUNTIME_DB_USER=officewebdb
JAX_MIGRATE_DB_USER=officemigratedb
OFFICE_DEDICATED_DB=1
OFFICE_DB_SERVER_ID=ID_UNICO
OFFICE_DB_HOSTNAME=axioma-office-db
OFFICE_MFA_POLICY=optional
OFFICE_MFA_CHALLENGE_LIFETIME_SECONDS=120
OFFICE_MFA_CHALLENGE_MAX_ATTEMPTS=3
OFFICE_MFA_ENROLLMENT_LIFETIME_SECONDS=300
OFFICE_MFA_RECENCY_SECONDS=300
OFFICE_MFA_RECOVERY_CODE_COUNT=10
OFFICE_BACKEND_BIND=172.16.20.5
OFFICE_BACKEND_PORT=8081
OFFICE_BROKER_ALLOWED_BASE_URLS=https://api.z.ai/api/paas/v4
JAX_ENVIRONMENT=production
JAX_PUBLIC_HOST_ORIGIN_BINDINGS=virtualoffice.axioma-ia.io=https://virtualoffice.axioma-ia.io
JAX_OPERATIONAL_TRUSTED_HOSTS=127.0.0.1,localhost,172.16.20.5
JAX_TRUSTED_PROXIES=172.16.20.11
JAX_REFRESH_COOKIE_SECURE=true
FRONTEND_ORIGIN=https://virtualoffice.axioma-ia.io
JAX_JWT_SECRET=SECRETO_NUEVO_EXCLUSIVO_DE_OFICINA
FERNET_KEY=CLAVE_FERNET_NUEVA_EXCLUSIVA_DE_OFICINA
```

Sustituir los marcadores por el host grantee medido, el `server_id` único y
secretos aleatorios nuevos. Generar `FERNET_KEY` con
`python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`
y `JAX_JWT_SECRET` con `openssl rand -hex 48`; no registrar sus valores en
el repositorio ni imprimir el archivo final. `FRONTEND_ORIGIN` apunta a la
Oficina porque la cuenta inicial conserva `account_class=INTERNAL` y sus
enlaces de restablecimiento usan ese origen. La configuración de navegador
solo declara el host público de Oficina; confirmar las IP privadas contra la
topología vigente antes de escribir el archivo.

El provisionador existente
`ops/migration/provision-db-runtime.sh`, instalado desde el release aprobado,
recibe `--env /etc/axioma-office/deployment.env`,
`--state-root /etc/axioma-office`, `--admin-transport
/usr/local/libexec/axioma-office-mariadb-admin` y el grantee host **medido**
desde la conexión al contenedor. Pasar `--skip-os-identities`: los usuarios OS
los instala el helper de Oficina, y este provisionador compartido no debe
crear ni modificar `jaxweb`/`jaxmigrate`.
En la **primera instalación**, incluir también las siete claves siguientes en ese
`deployment.env`; `runtime.env` todavía no existe y no puede ser su fuente.
Los límites son configuración operativa y pueden cambiarse juntos en una
reprovisión posterior, sin tocar código:

```dotenv
OFFICE_INVITATION_LIFETIME_SECONDS=86400
OFFICE_INVITATION_CLAIM_TIMEOUT_SECONDS=120
OFFICE_INVITATION_STALE_CLAIM_BATCH_LIMIT=50
OFFICE_INVITATION_EXPIRY_SWEEP_BATCH_LIMIT=25
OFFICE_INVITATION_DELIVERY_BATCH_LIMIT=10
OFFICE_INVITATION_PUBLIC_BASE_URL=https://virtualoffice.axioma-ia.io
OFFICE_PUBLIC_ORIGIN=https://virtualoffice.axioma-ia.io
```

El provisionador deriva las claves permitidas de
`/usr/local/libexec/axioma-office-pair-exec.py` cuando
`OFFICE_DEDICATED_DB=1`; no consulta el launcher de JAX para emitir
`runtime.env` de Oficina. Primero ejecutarlo con `--migrator-only`,
instalar el par de release del mismo `SHA` y la unidad migradora, y ejecutar
la migración. Después provisionar el principal web con el manifest de ese
`SHA`. Ambos environments resultantes son `root:root 0600` y contienen
únicamente los secretos de Oficina. Construir/atestiguar el par fuente
JAX/JXP del mismo SHA mediante el [procedimiento del par](despliegue.md),
pero adoptar el artefacto con el adoptador directamente. No ejecutar
`bootstrap-pair-predecessor.py` ni `activate-platform-pair-release.sh`:
ambos cambian el selector global de JAX. La Oficina copia el release verificado
a `/opt/axioma-office-pair` y publica una selección propia que el activador
de JAX no puede modificar. Es una instalación inicial idempotente; una versión
distinta exige una migración controlada de Oficina. Medir el host grantee del
puente Docker y ejecutar ambos pasos del provisionador instalado desde `SHA`:

```bash
# Después de crear request.json y recibir receipt.json con el supervisor
# según despliegue.md, adoptar solo los bytes sellados. Este comando no
# publica /etc/jax/platform-pair-selection.json ni cambia JAX/current.
JAX_SHA='SHA_JAX_EMPAREJADO'
PAIR_MANIFEST_SHA256='SHA256_DEL_MANIFIESTO_VERIFICADO'
JAX_SELECTION_BEFORE=$(sudo sha256sum /etc/jax/platform-pair-selection.json)
JAX_CURRENT_BEFORE=$(sudo readlink /opt/jax-platform-pair/current)
sudo /usr/local/libexec/adopt-pair-root.py \
  --source /ruta-de-jaxbuild/par \
  --destination "/opt/jax-platform-pair/releases/$SHA-$JAX_SHA" \
  --expected-manifest-sha256 "$PAIR_MANIFEST_SHA256" \
  --request /ruta-root/request.json --receipt /ruta-root/receipt.json
test "$(sudo sha256sum /etc/jax/platform-pair-selection.json)" = "$JAX_SELECTION_BEFORE"
test "$(sudo readlink /opt/jax-platform-pair/current)" = "$JAX_CURRENT_BEFORE"
```

Si la adopción o cualquiera de las dos comparaciones falla, detener la
instalación de Oficina.

```bash
MEASURED_HOST=$(sudo docker inspect --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}' axioma-office-mariadb)
test -n "$MEASURED_HOST"
test "$(sudo awk -F= '$1=="JAX_DB_GRANTEE_HOST" {print $2}' /etc/axioma-office/deployment.env)" = "$MEASURED_HOST"
PROVISION=/usr/local/libexec/axioma-office-db-runtime/provision-db-runtime.sh
sudo "$PROVISION" --plan --migrator-only --skip-os-identities \
  --env /etc/axioma-office/deployment.env --state-root /etc/axioma-office \
  --admin-transport /usr/local/libexec/axioma-office-mariadb-admin \
  --measured-grantee-host "$MEASURED_HOST"
sudo "$PROVISION" --migrator-only --skip-os-identities \
  --env /etc/axioma-office/deployment.env --state-root /etc/axioma-office \
  --admin-transport /usr/local/libexec/axioma-office-mariadb-admin \
  --measured-grantee-host "$MEASURED_HOST"
sudo /usr/local/libexec/axioma-office-pair-install \
  --source-release "/opt/jax-platform-pair/releases/$SHA-$JAX_SHA" \
  --expected-platform-sha "$SHA" --expected-jax-sha "$JAX_SHA" \
  --expected-manifest-sha256 "$PAIR_MANIFEST_SHA256"
sudo /usr/local/libexec/axioma-office-base-install \
  --source "$SOURCE" --revision "$SHA" --phase migration
sudo systemctl start axioma-office-migrate.service
sudo "$PROVISION" --plan --skip-os-identities \
  --env /etc/axioma-office/deployment.env --state-root /etc/axioma-office \
  --admin-transport /usr/local/libexec/axioma-office-mariadb-admin \
  --measured-grantee-host "$MEASURED_HOST"
sudo "$PROVISION" --skip-os-identities \
  --env /etc/axioma-office/deployment.env --state-root /etc/axioma-office \
  --admin-transport /usr/local/libexec/axioma-office-mariadb-admin \
  --measured-grantee-host "$MEASURED_HOST"
sudo /usr/local/libexec/axioma-office-base-install \
  --source "$SOURCE" --revision "$SHA" --phase services
sudo /usr/local/libexec/axioma-office-base-artifact-readiness "$SOURCE" "$SHA" --phase services
```

**Antes de arrancar el backend por primera vez**, importar la cuenta raíz.
El contrato de arranque exige al menos una cuenta en `jax_users`; invertir
este orden impide iniciar la API. Ejecutar los importadores con el Python del
par Office ya atestiguado, usando `/etc/jax/runtime.env` solo como fuente de
lectura y las credenciales Office propias como destino:

```bash
PAIR=/opt/axioma-office-pair/current/jax-platform
PYTHON="$PAIR/backend/.venv/bin/python"
OWNER_EMAIL='correo-exacto-del-superadministrador'
sudo "$PYTHON" -I -B "$PAIR/ops/virtualoffice/import-owner.py" \
  --source-env /etc/jax/runtime.env \
  --office-env /etc/axioma-office/migrate.env \
  --email "$OWNER_EMAIL"
sudo "$PYTHON" -I -B "$PAIR/ops/virtualoffice/import-smtp.py" \
  --source-env /etc/jax/runtime.env \
  --office-env /etc/axioma-office/runtime.env \
  --owner-email "$OWNER_EMAIL"
sudo systemctl enable --now axioma-office-backend.service
sudo systemctl is-enabled --quiet axioma-office-backend.service
sudo systemctl is-active --quiet axioma-office-backend.service
sudo systemctl status axioma-office-database.service axioma-office-migrate.service axioma-office-backend.service
```

`import-owner.py` verifica `@@server_id` y `@@hostname` de ambos extremos y
copia una sola vez el hash actual de la cuenta superadministradora activa;
no copia sesiones, MFA ni proyectos. `import-smtp.py` recifra el secreto SMTP
con la clave Fernet nueva de Oficina. No imprimir secretos en logs ni scripts.
Comprobar login con la contraseña existente y luego el cambio de contraseña
dentro de Oficina; verificar que la cuenta de Axioma sigue validando su
contraseña anterior.

## 4. Correo y publicación

Instalar rutinas, cuenta `officeinvite`, release binario y timer **dedicados**
siguiendo [invitation-delivery-worker.md](invitation-delivery-worker.md). El
timer propio usa `/opt/axioma-office-dedicated-delivery` y su helper propio.
Probar conexión SMTP, emitir una invitación de prueba y confirmar recepción.
Luego construir/atestiguar el frontend del SHA y activar nginx según
[virtualoffice-public-ingress.md](virtualoffice-public-ingress.md), con upstream
al listener `axioma-office-backend` y rutas SMTP enumeradas. Medir carga de
login, directorio y proyectos con concurrencia real; registrar RPS y p95 en
la Biblioteca antes de publicar.

## 5. Actualizar a otro release

Mueve la Oficina entera a otro par JAX/JXP sobre la misma base de datos. La
activación detiene la API desde que empieza hasta que el release nuevo
responde: va en una ventana de mantenimiento, con el respaldo vigente de
`/var/lib/axioma-office-mariadb`. Cada valor se mide donde esta sección dice;
nada se escribe de memoria.

**Una sola terminal para toda la sección.** Cada bloque se pega entero y en
orden, y los siguientes usan variables que fijan los anteriores: `SHA`,
`SOURCE` y `MEASURED_HOST` (punto 1), `JAX_SHA`, `PAIR_MANIFEST_SHA256` y
`PREVIOUS_MANIFEST_SHA256` (punto 2) y `WHEELHOUSE` (punto 5). En una terminal
nueva, antes de seguir: repetir el punto 1 desde `SHA=` (crea otro `SOURCE`
con el mismo árbol; hace `git fetch`, así que necesita red), volver a pegar
el bloque que mide los digests del punto 2 y el primero del punto 5, y
después el bloque que toque. Ese bloque de los digests ya sabe elegir:
mientras exista
`/opt/axioma-office-pair/activation-journal.json`, el digest anterior
(`PREVIOUS_MANIFEST_SHA256`) sale del diario de esa activación, porque la
selección viva ya nombra el destino; sin diario, de la selección viva. Los
bloques de la restauración re-miden solos lo que necesitan; el callejón sin
diario dice qué fijar. Cada bloque empieza por `set -euo pipefail`: el primer
paso que falla imprime su causa y corta el bloque (en una terminal interactiva
la cierra), así que cada bloque se puede volver a pegar solo; Restaurar,
pegado solo sin hashes guardados, se niega antes de tocar nada.

Sin red, el punto 1 no se puede repetir: sirve el directorio
`/var/tmp/office-reviewed.*` de la primera vez. Fijar `SOURCE` con su ruta
—si hay más de uno, el que pase la comprobación siguiente— y comprobar que
sigue en `SHA`: `sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" rev-parse HEAD`
tiene que imprimir exactamente `SHA`. `MEASURED_HOST` se mide como en el punto 1.
Sin red, la activación se niega antes de detener nada: en el paso 1 el activador
comprueba al instalador del release de los trabajadores
(`install-invitation-worker-release.sh --check`), y esa comprobación descarga la
revisión del origen. Antes esa descarga ocurría con la Oficina ya detenida, en
el paso 12.

**1 · Requisitos.** `SHA` es el commit nuevo con CI verde y veredicto Sol sobre
ese mismo SHA. `SOURCE` se prepara como en la §1 y además se extrae su árbol:
el activador ejecuta desde ahí los instaladores de los trabajadores y el guion
del temporizador de correo, que tienen que ser archivos reales. `$SOURCE` puede
quedarse sólo para root (el `mktemp -d` de abajo lo crea `0700`): el instalador
del release de los trabajadores construye desde la revisión que descarga del
origen y lee su propio lock archivado, así que pip, que corre como el usuario
de construcción, no depende de los permisos del directorio del operador. Antes
de detener nada, el activador verifica a ese instalador con su modo `--check`,
con el wheelhouse del punto 5 y el lock de `$SOURCE`: si se niega, imprime la
causa y no se detiene nada. `MEASURED_HOST` se mide como en la §3.

```bash
set -euo pipefail
SHA='SHA_COMPLETO_AUDITADO'
SOURCE=$(sudo mktemp -d /var/tmp/office-reviewed.XXXXXXXX)
sudo git -C "$SOURCE" init -q
sudo git -C "$SOURCE" remote add origin https://github.com/fjruizhn/jax-platform.git
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" fetch --no-tags origin "$SHA"
test "$(sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" rev-parse FETCH_HEAD^{commit})" = "$SHA" || { echo "origin did not serve $SHA: FETCH_HEAD names another commit" >&2; exit 1; }
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" fsck --strict --no-dangling
sudo sh -c 'umask 022; GIT_NO_REPLACE_OBJECTS=1 git -C "$1" checkout --detach --force "$2"' sh "$SOURCE" "$SHA"
test "$(sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" rev-parse HEAD)" = "$SHA" || { echo "the checked-out tree is not $SHA" >&2; exit 1; }
MEASURED_HOST=$(sudo docker inspect --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{end}}' axioma-office-mariadb)
test -n "$MEASURED_HOST" || { echo 'the gateway of the Office database container could not be measured' >&2; exit 1; }
test "$(sudo awk -F= '$1=="JAX_DB_GRANTEE_HOST" {print $2}' /etc/axioma-office/deployment.env)" = "$MEASURED_HOST" || { echo "JAX_DB_GRANTEE_HOST of deployment.env is not the measured gateway $MEASURED_HOST" >&2; exit 1; }
```

**2 · El par nuevo desciende del instalado.** Medir el par instalado; esos dos
valores van en `request.json` como `platform_predecessor` y `jax_predecessor`
al construir el par de `SHA` según [despliegue.md](despliegue.md) §1. El
activador rechaza un release cuyo linaje no desciende del par instalado.

```bash
set -euo pipefail
sudo python3 -I -c 'import json,sys; x=json.load(open(sys.argv[1])); print("platform_predecessor", x["jax_platform_revision"]); print("jax_predecessor", x["jax_revision"]); print("previous_manifest_sha256", x["manifest_sha256"])' /etc/axioma-office/platform-pair-selection.json
sudo readlink /opt/axioma-office-pair/current
```

Adoptarlo como en la §3, con sus dos comprobaciones de que JAX no cambió. Los
dos digests que la activación exige se miden en disco sobre el par adoptado,
no se escriben de memoria: su directorio nombra las dos revisiones y el
resumen de su manifiesto es el digest:

```bash
set -euo pipefail
ADOPTED=$(sudo find /opt/jax-platform-pair/releases -mindepth 1 -maxdepth 1 -type d -name "$SHA-*" -printf '%f\n')
[[ $ADOPTED =~ ^$SHA-([0-9a-f]{40})$ ]] || { echo "expected exactly one adopted pair of $SHA under /opt/jax-platform-pair/releases; found: ${ADOPTED//$'\n'/ }" >&2; exit 1; }
JAX_SHA=${BASH_REMATCH[1]}
PAIR_MANIFEST_SHA256=$(sudo sha256sum "/opt/jax-platform-pair/releases/$ADOPTED/pair-manifest.json" | cut -d' ' -f1)
test "$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["jax_revision"])' "/opt/jax-platform-pair/releases/$ADOPTED/pair-manifest.json")" = "$JAX_SHA" || { echo "the manifest of the adopted pair names another JAX revision than its directory: $ADOPTED" >&2; exit 1; }
if sudo test -e /opt/axioma-office-pair/activation-journal.json; then
  # While the journal of an activation remains, the live selection names its destination: step 8
  # published it and only the rollback sets it back.  The digest of the pair that was active
  # before is the one that journal kept.
  PREVIOUS_MANIFEST_SHA256=$(sudo python3 -I -c 'import base64,json,sys; print(json.loads(base64.b64decode(json.load(open(sys.argv[1]))["previous_selection_b64"], validate=True))["manifest_sha256"])' /opt/axioma-office-pair/activation-journal.json) || { echo 'the activation journal cannot be read: /opt/axioma-office-pair/activation-journal.json' >&2; exit 1; }
  [[ $PREVIOUS_MANIFEST_SHA256 =~ ^[0-9a-f]{64}$ ]] || { echo 'the activation journal does not keep the digest of the pair that was active before' >&2; exit 1; }
  echo 'PREVIOUS_MANIFEST_SHA256 measured from the activation journal'
else
  PREVIOUS_MANIFEST_SHA256=$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["manifest_sha256"])' /etc/axioma-office/platform-pair-selection.json)
  test "$(sudo sha256sum /opt/axioma-office-pair/current/pair-manifest.json | cut -d' ' -f1)" = "$PREVIOUS_MANIFEST_SHA256" || { echo 'the manifest of the current Office pair does not match its selection' >&2; exit 1; }
  echo 'PREVIOUS_MANIFEST_SHA256 measured from the live selection'
fi
```

**3 · Las herramientas del release nuevo.** Instalar desde el objeto `SHA`,
con el dueño, grupo y modo de la §1, los cuatro guiones que usa esta
actualización: el instalador base, el instalador del par (el activador lo llama
con `--stage-only`, que solo trae este release), el activador y el respaldo de
la base. Ninguno lo usa la API en marcha.

```bash
set -euo pipefail
STAGE=$(sudo mktemp /var/tmp/office-upgrade-tools.XXXXXXXX)
for tool in install-office-base-runtime.sh:axioma-office-base-install install-office-pair-release.py:axioma-office-pair-install office-db-backup.py:axioma-office-db-backup; do
  sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" show "$SHA:ops/virtualoffice/${tool%%:*}" | sudo tee "$STAGE" >/dev/null
  sudo install -o root -g root -m 0750 "$STAGE" "/usr/local/libexec/${tool##*:}"
done
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" show "$SHA:ops/virtualoffice/activate-office-pair-release.sh" | sudo tee "$STAGE" >/dev/null
sudo install -o root -g root -m 0750 "$STAGE" /usr/local/libexec/axioma-office-pair-activate
sudo unlink "$STAGE"
```

Con el instalador del par ya nuevo, dejar el release destino copiado bajo
`/opt/axioma-office-pair/releases`: el ensayo corre su migrador desde ahí. No
lee ni mueve selección ni selector; repetido, responde `already staged`.

```bash
set -euo pipefail
sudo /usr/local/libexec/axioma-office-pair-install --stage-only \
  --source-release "/opt/jax-platform-pair/releases/$SHA-$JAX_SHA" \
  --expected-platform-sha "$SHA" --expected-jax-sha "$JAX_SHA" \
  --expected-manifest-sha256 "$PAIR_MANIFEST_SHA256"
```

**4 · Respaldo, ensayo en clon y la decisión.** Antes de nada, dos archivos
tienen que ser ya los del release nuevo: si alguno difiere, ir al punto 10.

```bash
set -euo pipefail
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" show "$SHA:ops/virtualoffice/mariadb/docker-compose.yml" | sudo cmp -s - /etc/axioma-office/mariadb/compose.yml \
  || { echo 'installed compose.yml differs from the target release or cannot be read: go to point 10 before going on' >&2; exit 1; }
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" show "$SHA:ops/virtualoffice/systemd/axioma-office-database.service" | sudo cmp -s - /etc/systemd/system/axioma-office-database.service \
  || { echo 'installed axioma-office-database.service differs from the target release or cannot be read: go to point 10 before going on' >&2; exit 1; }
```

El respaldo lo toma `axioma-office-db-backup --output-dir DIR`: exige el
directorio ya creado, `root:root 0700` y vacío, prueba la restauración en un
contenedor desechable y devuelve el recibo en su última línea de stdout.

```bash
set -euo pipefail
MANUAL=/srv/jax-data/respaldo-oficina/manual-$(date -u +%Y%m%dT%H%M%SZ)
sudo install -d -o root -g root -m 0700 "$MANUAL"
RECEIPT=$(sudo /usr/local/libexec/axioma-office-db-backup --output-dir "$MANUAL")
DUMP=$(printf '%s\n' "$RECEIPT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["dump"])')
printf '%s\n' "$RECEIPT"
```

El ensayo (`office-upgrade-drill.sh --previous-release DIR --target-release DIR
--dump FILE`) restaura ese volcado en una MariaDB desechable publicada solo en
`127.0.0.1` y corre contra la copia, en este orden, el migrador del release
anterior, el del nuevo y otra vez el del anterior, cada uno como lo lanza su
unidad. No toca la base de la Oficina. Su stdout es una línea JSON con
`forward`, `rollback` y `steps`; la salida de cada migrador va a stderr con su
paso. Sale 0 con `forward` en `ok`, 3 con `forward` en `failed` y 1, sin JSON,
con una sola línea `drill refused: …`. `DUMP` es la ruta del volcado que fijó
el bloque anterior (la de su recibo). En otra terminal no se lee a mano: el
directorio del respaldo es `root:root 0700`. Se vuelve a pegar ese bloque del
respaldo, que es autónomo y la fija de nuevo (toma otro respaldo, y el ensayo
corre con ese).

```bash
set -euo pipefail
sudo "$SOURCE/ops/virtualoffice/tests/office-upgrade-drill.sh" --previous-release /opt/axioma-office-pair/current \
  --target-release "/opt/axioma-office-pair/releases/$SHA-$JAX_SHA" --dump "$DUMP"
```

Anotar en OP 531 y en `TRASPASO.md` el volcado, su `sha256` y el veredicto.

**Regla de decisión.** Con `"forward":"ok"` y `"rollback":"ok"` se sigue. Si
`forward` no sale `ok`, el volcado o el release no sirven de punto de partida:
no se activa. Si sale `ok` con `rollback` en `restore_required`, la vuelta atrás
exigiría restaurar el volcado (parada y pérdida de lo escrito desde el
respaldo): no se activa y se decide con Fernando en ese momento, con su GO.

**5 · Activar.** Todas las banderas obligatorias y el wheelhouse, con los
valores medidos arriba. El instalador de los trabajadores no lee ningún lock
dentro del wheelhouse: instala con `--no-index --require-hashes` desde ese
directorio contra el lock de `SHA` (`install-invitation-worker-release.sh`).
Lo que hace falta es que cada pin del lock tenga en `$WHEELHOUSE` un archivo
con uno de sus hashes; las ruedas sobrantes no estorban, porque con
`--require-hashes` no se instala nada que el lock no pida. Si el lock de `SHA`
cambió, hace falta otro wheelhouse antes de activar, y el repositorio no trae
receta para construir el wheelhouse dedicado:
[invitation-delivery-worker.md](invitation-delivery-worker.md) solo pide un
lock y un wheelhouse propios de ese mismo SHA, y su única receta es la
instalación histórica de JAX, que apunta a otro directorio y a otro
temporizador. En ese caso, parar y decidir con Fernando cómo se construye.

```bash
set -euo pipefail
WHEELHOUSE=/opt/axioma-office-dedicated-wheelhouse
sudo test -d "$WHEELHOUSE" || { echo "the wheelhouse is absent: $WHEELHOUSE" >&2; exit 1; }
sudo test ! -L "$WHEELHOUSE" || { echo "the wheelhouse is a symlink: $WHEELHOUSE" >&2; exit 1; }
sudo python3 -I - "$SOURCE/ops/virtualoffice/worker-requirements.lock" "$WHEELHOUSE" <<'PY'
import hashlib, re, sys
from pathlib import Path

lock, wheelhouse = Path(sys.argv[1]), Path(sys.argv[2])
pins, name, hashes = [], None, set()


def keep():
    if name is not None:
        pins.append((name, hashes))


for line in lock.read_text(encoding='utf-8').splitlines():
    line = line.rstrip('\\').strip()
    if not line or line.startswith('#'):
        continue
    hashed = re.fullmatch(r'--hash=sha256:([0-9a-f]{64})', line)
    if hashed:
        hashes.add(hashed[1])
    elif line.startswith('-'):
        continue
    else:
        keep()
        name, hashes = line.split()[0], set()
keep()
if not pins:
    raise SystemExit('the lock pins no package')
available = set()
for path in sorted(wheelhouse.rglob('*')):
    if path.is_file() and not path.is_symlink():
        available.add(hashlib.sha256(path.read_bytes()).hexdigest())
missing = [name for name, hashes in pins if not hashes & available]
for name in missing:
    print(f'missing: {name}')
print(f'{len(pins) - len(missing)} of {len(pins)} pins have a wheel in {wheelhouse}')
raise SystemExit(1 if missing else 0)
PY
```

En stdout, dos líneas: `Office pair activated /opt/axioma-office-pair/releases/$SHA-$JAX_SHA`
y `Office pre-upgrade backup receipt: /srv/jax-data/respaldo-oficina/pre-upgrade/<UTC>-<primeros 8 de SHA>/receipt.json`.
Todo lo demás va a stderr. Antes de detener nada, la activación toma su propio
respaldo bajo `pre-upgrade/`: es el que usa la restauración del punto 7.

```bash
set -euo pipefail
sudo /usr/local/libexec/axioma-office-pair-activate --release "/opt/jax-platform-pair/releases/$SHA-$JAX_SHA" \
  --source "$SOURCE" --revision "$SHA" --expected-jax-sha "$JAX_SHA" \
  --expected-manifest-sha256 "$PAIR_MANIFEST_SHA256" --previous-manifest-sha256 "$PREVIOUS_MANIFEST_SHA256" \
  --measured-grantee-host "$MEASURED_HOST" --worker-wheelhouse "$WHEELHOUSE"
```

**6 · Verificar por conducta.** La API se sondea donde dice `runtime.env`, con
las dos rutas que el activador exige.

```bash
set -euo pipefail
BIND=$(sudo awk -F= '$1=="OFFICE_BACKEND_BIND" {print $2}' /etc/axioma-office/runtime.env)
PORT=$(sudo awk -F= '$1=="OFFICE_BACKEND_PORT" {print $2}' /etc/axioma-office/runtime.env)
test "$(curl --silent --output /dev/null --write-out '%{http_code}' --max-time 5 "http://$BIND:$PORT/api/apariencia")" = 200 || { echo "GET /api/apariencia on $BIND:$PORT did not answer 200" >&2; exit 1; }
test "$(curl --silent --output /dev/null --write-out '%{http_code}' --max-time 5 "http://$BIND:$PORT/api/virtual-office/session")" = 401 || { echo "GET /api/virtual-office/session on $BIND:$PORT did not answer 401" >&2; exit 1; }
sudo systemctl is-active axioma-office-database.service axioma-office-migrate.service axioma-office-backend.service
sudo systemctl is-active axioma-office-delivery.timer
test "$(sudo readlink /opt/axioma-office-pair/current)" = "releases/$SHA-$JAX_SHA" || { echo 'current does not point at the new pair' >&2; exit 1; }
test "$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["jax_platform_revision"])' /etc/axioma-office/platform-pair-selection.json)" = "$SHA" || { echo 'the selection does not name the new revision' >&2; exit 1; }
sudo /usr/local/libexec/axioma-office-base-artifact-readiness "$SOURCE" "$SHA" --phase upgrade
```

Registrar el resultado en OP 531 y en `TRASPASO.md`: `SHA`, `JAX_SHA`, los dos
digests, la hora y las lecturas de arriba.

**7 · Volver atrás.** La vuelta atrás es el mismo comando con `--rollback`,
mientras exista el diario de esa activación. La vuelta atrás no usa el
wheelhouse: el activador la acepta con o sin `--worker-wheelhouse` y con
`--skip-workers`. Detiene temporizador, servicio de
correo, API y migrador; repone la selección y `current` del release anterior;
corre el migrador anterior dentro de una ventana; repone auxiliares y unidades
desde la instantánea tomada antes del cambio; corre el provisionador anterior;
repone el release anterior de los trabajadores; arranca su API y la comprueba;
repone el temporizador; y aparta el diario como
`activation-journal.rolled-back-<UTC>.json`. Imprime
`Office pair rolled back to /opt/axioma-office-pair/releases/<anterior>`. Si la
activación ya terminó, no hay diario y responde `nothing to roll back`.

```bash
set -euo pipefail
sudo /usr/local/libexec/axioma-office-pair-activate --release "/opt/jax-platform-pair/releases/$SHA-$JAX_SHA" \
  --source "$SOURCE" --revision "$SHA" --expected-jax-sha "$JAX_SHA" \
  --expected-manifest-sha256 "$PAIR_MANIFEST_SHA256" --previous-manifest-sha256 "$PREVIOUS_MANIFEST_SHA256" \
  --measured-grantee-host "$MEASURED_HOST" --worker-wheelhouse "$WHEELHOUSE" --rollback
```

Después, comprobar como en el punto 6 con el `current` anotado en el punto 2.
La atestación `--phase` del release anterior no aplica: los cuatro guiones del
punto 3 (`axioma-office-base-install`, `axioma-office-pair-install`,
`axioma-office-pair-activate` y `axioma-office-db-backup`) quedan nuevos, porque
la instantánea se toma después de instalarlos. Ninguno lo usa el release en
marcha (sus unidades solo llaman al lanzador), la siguiente activación los
instala otra vez en su punto 3, y la atestación nunca mira
`axioma-office-base-install`. Si se llegó aquí por el punto 10, el lanzador y el
provisionador también quedan nuevos: esa fase los instaló antes de la
activación y la instantánea los contiene.

Una vuelta atrás interrumpida dentro de una de sus ventanas deja el diario con
el nombre `activation-journal.rollbacking.json`; una nueva corrida hacia
adelante responde `a rollback was interrupted; rerun with --rollback`. Se repite
el mismo comando con `--rollback`: toma su diario de vuelta y sigue.

`RECOVERY_REQUIRED` (la migración nueva pudo confirmarse) sale cuando el diario
está en `DDL_STARTED`: la causa, la línea
`RECOVERY_REQUIRED: Office migration may have modified the database; rerun the same command to resume or pass --rollback`
y, con los servicios ya detenidos,
`the Office services are stopped; rerun this command or pass --rollback`.
Con el diario en `PRE_DDL` nada arranca; en `DDL_STARTED` solo arranca el
release que el diario nombra como destino, y ese es el nuevo: un reinicio o un
arranque a mano correría su migrador y su API, que es la reanudación.
Se reanuda con el mismo comando, que sigue desde los auxiliares sin publicar
otra vez, o se rueda atrás con `--rollback`. En ninguno de los dos casos se
toca el diario a mano. Mientras quede un diario de este release, toda
negativa de la orden desde que el guion lee el diario, y antes de detener
nada, imprime su causa y, en vez de la línea `RECOVERY_REQUIRED`, esta otra:
`the Office services were stopped by the activation that was interrupted and its journal remains; this command refuses again the same way, so the way back is the same command with --rollback`.
El diario solo existe desde el paso 8 de la activación, con la Oficina ya
detenida por la activación interrumpida, y la misma orden se niega otra vez
igual: la línea acompaña a la causa con el diario en `PRE_DDL` o en
`DDL_STARTED`. La causa es una de tres: la selección no nombra el release del
diario (una vuelta atrás la repuso al release anterior y falló después; solo
ocurre con el diario en `DDL_STARTED`), la verificación o la atestación del
release revisado lo rechaza (ya no tiene el resumen de la orden, o el
atestador se niega), o el `--previous-manifest-sha256` de la orden no es el
del release que estaba activo antes. La vuelta atrás, que ya es ese camino,
imprime solo la causa. Las negativas de antes de esa lectura no llevan esa
línea, porque el guion todavía no sabe de qué release es el diario: son las
de los pasos 1 y 2 (una herramienta ausente o insegura, un `runtime.env` que
no pasa, la comprobación del instalador del release de los trabajadores, que
imprime la causa del instalador y después
`invitation worker check refused; nothing was stopped by this run`, el cerrojo
de activación, que sale con `nothing was stopped by this run`)
y las primeras del paso 3 (`a rollback was interrupted; rerun with --rollback`,
que ya nombra su propia vuelta, y `the activation journal cannot be read`).
Un cerrojo que no se toma después de la parada (el de runtime, cuando un
proceso que el lanzador arrancó sigue vivo y lo sujeta) o que no admite abrirse
sale con la causa y la de los servicios detenidos, como toda falla desde la
parada; la línea `RECOVERY_REQUIRED` solo la imprime con el diario en
`DDL_STARTED`. Antes de la parada sale con `nothing was stopped by this run`.

**Detenida sin diario.** En una activación fresca hay un trecho sin diario
entre la primera parada y el paso 8: las paradas de las unidades y el cerrojo
de runtime. Allí un fallo deja la Oficina detenida sin diario e imprime la
causa y `the Office services are stopped; rerun this command`, sin
`--rollback`, porque todavía no hay diario. Repetir la misma orden es lo
correcto: es otra activación desde el principio, que toma otro respaldo. Si
siguiera negándose, nada de la migración corrió y la selección sigue
nombrando el release que estaba activo: la receta manual de «El callejón sin
diario» aplica igual, porque exige que no exista diario.

**El callejón sin diario** (`after_recover_fail`). Solo llega en una vuelta
atrás de una activación interrumpida antes de que arrancara la migración nueva
(diario en `PRE_DDL`). El script repone la selección y `current` del release
anterior, borra el diario y, si esa API no arranca o no contesta, deja las
cuatro unidades detenidas y ningún diario; si el temporizador de correo estaba
activo, su marca `activation-timer.was-active` sigue en su sitio. Imprime la
causa y
`the Office services are stopped, the previous release is selected again and no journal remains: finish by hand from the runbook`.
Repetir el comando ya no sirve (`nothing to roll back`). Salir a mano:

```bash
set -euo pipefail
sudo python3 -I -c 'import json,sys; x=json.load(open(sys.argv[1])); print(x["release"], x["jax_platform_revision"])' /etc/axioma-office/platform-pair-selection.json
sudo readlink /opt/axioma-office-pair/current
test ! -e /opt/axioma-office-pair/activation-journal.json || { echo 'an activation journal exists: this is not the dead end without a journal, and the API must not be started by hand' >&2; exit 1; }
sudo systemctl start axioma-office-backend.service
```

La lectura y el enlace deben nombrar el release anterior, y arrancar la API
corre antes su migrador. Después, como en el punto 6, las dos rutas y el
`is-active` de las tres unidades (`axioma-office-database`, `axioma-office-migrate`
y `axioma-office-backend`); el temporizador va al final, porque ahora mismo está
detenido: si `activation-timer.was-active` existe, se repone con el guion y la
revisión que usa el activador para eso, y esa marca se deja como está (punto
13). Ese guion sale de `SOURCE`, que aquí no se puede medir (ya no hay
diario): en otra terminal, antes repetir el punto 1 desde `SHA=`, que lo fija.

```bash
set -euo pipefail
# En otra terminal: antes, el punto 1 desde SHA=, que fija SOURCE.
PREVIOUS_REVISION=$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["jax_platform_revision"])' /etc/axioma-office/platform-pair-selection.json)
sudo "$SOURCE/ops/virtualoffice/enable-office-delivery-timer.sh" --source "$SOURCE" --revision "$PREVIOUS_REVISION"
sudo systemctl is-active axioma-office-delivery.timer
```

**`RESTORE_REQUIRED`: restaurar el volcado** — solo con el GO de Fernando en
ese momento. Significa que el release anterior no corre sobre el esquema o los
privilegios migrados: el migrador anterior no terminó limpio
(`migration service did not complete cleanly`) o el provisionador anterior los
rechazó (`the previous provisioner refused the migrated privileges`). El script
imprime `RESTORE_REQUIRED: the previous release cannot run on the migrated schema or privileges; restore the pre-upgrade dump (runbook section 5)`
y hasta tres líneas `pre-upgrade backup receipt: <ruta>`. Deja las unidades
detenidas, la selección y `current` ya en el release anterior y el diario en su
sitio: nada arranca hasta que el diario se aparte, y eso solo lo hace el
comando con `--rollback`. Hay una tercera causa que no imprime esa línea: que
en la vuelta atrás la API del release anterior no arranque o no conteste
(`the previous release could not be started`). Deja el mismo estado de fallo
cerrado (la selección y `current` ya en el release anterior, el diario en su
sitio, la API anterior sin responder), y la salida es la misma: la
restauración de abajo, con el GO de Fernando en ese momento. Repetir la orden
sin `--rollback` se niega, porque la selección ya nombra el release anterior;
con `--rollback` vuelve a intentar arrancar esa API sobre la base migrada. Si la causa fue `the helper snapshot of the previous release fails its digest`
o `the helper snapshot could not be restored`, restaurar el volcado no lo
repara: parar y escalar a la sesión con la ventana de Fernando.

Se importa el recibo **más reciente** de esa revisión —el volcado que tomó esa
activación justo antes de tocar la base— con el transporte admin, que no
recibe contraseña en la línea de comandos. Cada activación fresca toma el suyo
y la reanudación no lo repite, así que ese es siempre el de la activación que
se deshace. Si la revisión tuvo más de un intento (una vuelta atrás y un
intento nuevo), los recibos más viejos son volcados anteriores a lo escrito
mientras tanto: volver a ellos lo perdería, y no se hace.

El volcado guarda los hashes de
contraseña sustituidos por `<HASH-REDACTADO-EN-EL-BACKUP>` y el `DROP` se
llevaría los únicos hashes vivos: por eso, antes, se guardan dentro del
servidor, en una base temporal, y después de la importación se devuelven a las
cuentas. Nunca salen al terminal: solo dos conteos. La base se recrea con el
juego de caracteres y el cotejamiento medidos en ese momento; Compose declara
`utf8mb4` y `utf8mb4_uca1400_ai_ci`. El volcado de una sola base no trae
`CREATE DATABASE` ni `USE`: por eso van delante. Son cuatro bloques y van en
este orden: medir, guardar los hashes, contarlos, restaurar. **Medir** y
**Restaurar** re-miden `SHA` desde el diario de la activación que se deshace:
la restauración puede llegar horas después y en otra terminal. Todo lo que
precede a sus escrituras son lecturas.

**Medir.**

```bash
set -euo pipefail
SHA=$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["target_release"].rsplit("/", 1)[-1][:40])' /opt/axioma-office-pair/activation-journal.json) || { echo 'there is no activation journal to read the revision from: /opt/axioma-office-pair/activation-journal.json' >&2; exit 1; }
[[ $SHA =~ ^[0-9a-f]{40}$ ]] || { echo 'the activation journal does not name an installed release under releases/' >&2; exit 1; }
test "$(sudo systemctl show axioma-office-backend.service -p ActiveState --value)" = inactive || { echo 'the Office API is not stopped: the restoration runs only with the units stopped' >&2; exit 1; }
PRE_RECEIPT=$(sudo python3 -I - "${SHA:0:8}" <<'PY'
import glob, sys
found = sorted(glob.glob(f'/srv/jax-data/respaldo-oficina/pre-upgrade/*-{sys.argv[1]}/receipt.json'))
if not found:
    raise SystemExit('no pre-upgrade receipt of this revision')
# Los directorios empiezan por su hora UTC: el último es el volcado que tomó la activación que se deshace.
print(found[-1])
PY
)
PRE_DUMP=$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["dump"])' "$PRE_RECEIPT")
test "$(sudo sha256sum "$PRE_DUMP" | cut -d' ' -f1)" = "$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$PRE_RECEIPT")" || { echo 'the pre-upgrade dump does not match the digest of its receipt: do not go on' >&2; exit 1; }
SCHEMA=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<<"SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'axioma_office';")
CHARSET=${SCHEMA%%$'\t'*}
COLLATION=${SCHEMA##*$'\t'}
```

**Guardar los hashes vivos.** Una sola vez por restauración: con la base
temporal ya creada, su `CREATE DATABASE` falla con `ERROR 1007`.

```bash
set -euo pipefail
sudo /usr/local/libexec/axioma-office-mariadb-admin <<'SQL'
CREATE DATABASE axioma_restore_hashes;
CREATE TABLE axioma_restore_hashes.jax_users_password_hash AS SELECT user_id, password_hash FROM axioma_office.jax_users;
SQL
```

**Contar los hashes guardados.**

```bash
set -euo pipefail
HASH_COUNTS=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<'SQL'
SELECT COUNT(*), COALESCE(SUM(password_hash NOT REGEXP '^\\$2[aby]\\$[0-9]{2}\\$[./A-Za-z0-9]{53}$'), 0) FROM axioma_restore_hashes.jax_users_password_hash;
SQL
) || { echo 'the kept hashes could not be counted: with ERROR 1146 or 1049 the scratch database or its table does not exist; go to "Repetir una restauración cortada"' >&2; exit 1; }
printf 'cuentas, hashes sin forma bcrypt: %s\n' "$(printf '%s' "$HASH_COUNTS" | tr '\t' ' ')"
read -r HASH_ROWS HASH_ODD <<<"$HASH_COUNTS"
test "$HASH_ROWS" -gt 0 || { echo "no live password hash was kept ($HASH_ROWS rows): do not go on" >&2; exit 1; }
test "$HASH_ODD" = 0 || { echo "$HASH_ODD kept hashes are not of the bcrypt shape: do not go on" >&2; exit 1; }
```

El primer número tiene que ser mayor que 0 y el segundo 0; si no, parar: sin
hashes vivos en buen estado no hay nada que devolver. Si la consulta falla con
`ERROR 1146` o `1049` (la tabla o la base temporal no existen), el bloque
anterior no llegó a terminar: seguir por «Repetir una restauración cortada».

**Restaurar el volcado y devolver los hashes.** Vuelve a medir lo del primer
bloque (solo lecturas), para que se pueda pegar solo en otra terminal, y
antes de su primera escritura cuenta los hashes guardados igual que **Contar**:
pegado solo sin ellos —antes de Guardar y Contar, o repetido tras una
restauración completa, que ya borró la base temporal—, se niega mandando a
«Repetir una restauración cortada» y no toca `axioma_office`.

```bash
set -euo pipefail
SHA=$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["target_release"].rsplit("/", 1)[-1][:40])' /opt/axioma-office-pair/activation-journal.json) || { echo 'there is no activation journal to read the revision from: /opt/axioma-office-pair/activation-journal.json' >&2; exit 1; }
[[ $SHA =~ ^[0-9a-f]{40}$ ]] || { echo 'the activation journal does not name an installed release under releases/' >&2; exit 1; }
test "$(sudo systemctl show axioma-office-backend.service -p ActiveState --value)" = inactive || { echo 'the Office API is not stopped: the restoration runs only with the units stopped' >&2; exit 1; }
PRE_RECEIPT=$(sudo python3 -I - "${SHA:0:8}" <<'PY'
import glob, sys
found = sorted(glob.glob(f'/srv/jax-data/respaldo-oficina/pre-upgrade/*-{sys.argv[1]}/receipt.json'))
if not found:
    raise SystemExit('no pre-upgrade receipt of this revision')
# Los directorios empiezan por su hora UTC: el último es el volcado que tomó la activación que se deshace.
print(found[-1])
PY
)
PRE_DUMP=$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["dump"])' "$PRE_RECEIPT")
test "$(sudo sha256sum "$PRE_DUMP" | cut -d' ' -f1)" = "$(sudo python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$PRE_RECEIPT")" || { echo 'the pre-upgrade dump does not match the digest of its receipt: do not go on' >&2; exit 1; }
SCHEMA=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<<"SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = 'axioma_office';")
CHARSET=${SCHEMA%%$'\t'*}
COLLATION=${SCHEMA##*$'\t'}
SAVED_COUNTS=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<'SQL'
SELECT COUNT(*), COALESCE(SUM(password_hash NOT REGEXP '^\\$2[aby]\\$[0-9]{2}\\$[./A-Za-z0-9]{53}$'), 0) FROM axioma_restore_hashes.jax_users_password_hash;
SQL
) || { echo 'the kept hashes could not be counted: with ERROR 1146 or 1049 the scratch database or its table does not exist; go to "Repetir una restauración cortada"' >&2; exit 1; }
printf 'hashes guardados, sin forma bcrypt: %s\n' "$(printf '%s' "$SAVED_COUNTS" | tr '\t' ' ')"
read -r SAVED_ROWS SAVED_ODD <<<"$SAVED_COUNTS"
test "$SAVED_ROWS" -gt 0 || { echo "no live password hash was kept ($SAVED_ROWS rows): go to \"Repetir una restauración cortada\"" >&2; exit 1; }
test "$SAVED_ODD" = 0 || { echo "$SAVED_ODD kept hashes are not of the bcrypt shape: go to \"Repetir una restauración cortada\"" >&2; exit 1; }
sudo /usr/local/libexec/axioma-office-mariadb-admin <<SQL
DROP DATABASE axioma_office;
CREATE DATABASE axioma_office CHARACTER SET $CHARSET COLLATE $COLLATION;
SQL
{ printf 'USE axioma_office;\n'; sudo cat "$PRE_DUMP"; } | sudo /usr/local/libexec/axioma-office-mariadb-admin
OBJECT_COUNTS=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<<'SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = "axioma_office" AND table_type = "BASE TABLE"; SELECT COUNT(*) FROM information_schema.routines WHERE routine_schema = "axioma_office"; SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema = "axioma_office";'
)
printf 'tablas, rutinas, disparadores: %s\n' "$(printf '%s\n' "$OBJECT_COUNTS" | paste -sd' ')"
test "$(printf '%s\n' "$OBJECT_COUNTS" | paste -sd' ')" = "$(sudo python3 -I -c 'import json,sys; x=json.load(open(sys.argv[1])); print(x["tables"], x["routines"], x["triggers"])' "$PRE_RECEIPT")" || { echo 'the imported base does not have the tables, routines and triggers of the receipt: do not go on' >&2; exit 1; }
sudo /usr/local/libexec/axioma-office-mariadb-admin <<'SQL'
UPDATE axioma_office.jax_users u JOIN axioma_restore_hashes.jax_users_password_hash h ON h.user_id=u.user_id SET u.password_hash=h.password_hash WHERE u.password_hash='<HASH-REDACTADO-EN-EL-BACKUP>';
SQL
ODD=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<'SQL'
SELECT COUNT(*) FROM axioma_office.jax_users WHERE password_hash NOT REGEXP '^\\$2[aby]\\$[0-9]{2}\\$[./A-Za-z0-9]{53}$';
SQL
)
printf 'cuentas sin hash bcrypt: %s\n' "$ODD"
test "$ODD" = 0 || { echo "$ODD accounts have no bcrypt hash after giving the kept ones back: stop and decide with Fernando; the scratch database stays" >&2; exit 1; }
sudo /usr/local/libexec/axioma-office-mariadb-admin <<<'DROP DATABASE axioma_restore_hashes;'
```

Los conteos tienen que ser los del recibo. Si después de devolver los hashes
queda alguna cuenta sin hash bcrypt (estaba en el volcado y en vivo ya no
existía), parar y decidirlo con Fernando. La base temporal la borra este
bloque, en su última línea y solo después de la cuenta de 0; nunca se borra a
mano para «limpiar y repetir» (abajo, «Repetir una restauración cortada»).
Nada de lo que corre dentro de `--rollback` ni ninguna compuerta enumera
esquemas. Repetir el mismo comando con `--rollback`, que reseala con el
migrador anterior, repone privilegios, auxiliares y trabajadores y arranca el
release anterior. Por último, entrar con la contraseña existente de la cuenta
propietaria, la superadministradora, como ordena la §3: es la prueba de que los
hashes volvieron.

**Repetir una restauración cortada.** Un intento que se cortó después del
`DROP` deja en la base temporal la **única** copia de los hashes vivos:
borrarla los pierde. Lo que decide cómo repetir es la tabla de la base
temporal, nunca el aspecto de `axioma_office` (más de cero tablas hay tanto
antes del `DROP` como después de una importación cortada o completa). Repetir
el bloque **Contar los hashes guardados**:

- Si imprime los dos conteos, el intento anterior llegó a guardar los hashes;
  no se sabe si el `DROP` corrió y da igual: la base temporal **no se borra** y
  el bloque **Guardar los hashes vivos** no se repite. Seguir con **Restaurar
  el volcado y devolver los hashes**, que re-mide todo lo suyo y vuelve a
  contar antes de escribir.
- Si imprime los conteos y no pasan, hay dos casos. Con 0 cuentas (el corte
  cayó dentro de la creación de la tabla) la base temporal no guardó nada y
  el `DROP` tampoco corrió: usar el bloque de abajo, que en ese caso sí la
  borra, y repetir desde **Guardar los hashes vivos**. Con cuentas y algún
  hash sin forma bcrypt (el segundo número mayor que 0) la base temporal sí
  guardó filas y el bloque de abajo se niega a borrarla: parar, como manda
  **Contar los hashes guardados**, y no borrarla a mano.
- Si falla con `ERROR 1146` o `1049`, el intento se cortó antes de que los
  hashes se guardaran, y por tanto antes del `DROP`: la base de la Oficina
  está intacta. Quitar la base temporal con este bloque, que se niega si la
  tabla guardó alguna fila, y repetir desde **Guardar los hashes vivos**.

```bash
set -euo pipefail
KEPT=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<<'SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = "axioma_restore_hashes" AND table_name = "jax_users_password_hash";')
if [[ $KEPT == 1 ]]; then
  KEPT=$(sudo /usr/local/libexec/axioma-office-mariadb-admin <<<'SELECT COUNT(*) FROM axioma_restore_hashes.jax_users_password_hash;')
fi
[[ $KEPT == 0 ]] || { echo 'the scratch database holds kept password hashes: it is not dropped; repeat only from the count block' >&2; exit 1; }
sudo /usr/local/libexec/axioma-office-mariadb-admin <<<'DROP DATABASE IF EXISTS axioma_restore_hashes;'
```

**8 · El frontend, después.** Con la API del release nuevo respondiendo, publicar
el frontend del mismo `SHA` con `activate-public-release.sh` (instalado como
`/usr/local/libexec/jax-office-activate-public-release.sh`) según
[virtualoffice-public-ingress.md](virtualoffice-public-ingress.md). Su cerrojo
es el del sitio, no el del par. Si esa publicación falla, la API queda en el
release nuevo: no repetir la activación del par; se sigue el procedimiento
público o se vuelve atrás con `--rollback`, y eso se decide con Fernando.

**9 · El temporizador de JAX.** `axioma-office-invitation-worker.timer` apunta a
`jax_memory`: no forma parte de este procedimiento, no se detiene ni se
reinstala aquí, y su retiro es una decisión pendiente.

**10 · Un release que cambia los archivos de la base** (`mariadb/docker-compose.yml`
o la unidad `axioma-office-database.service`) — solo con el GO de Fernando en
ese momento. La activación no lo admite: su paso 9 corre la fase `upgrade` del
instalador base, que se niega con `installed Office database files differ from the target release; the database phase is required first`.
Eso ocurre tarde, con los servicios ya detenidos y el diario ya en
`DDL_STARTED`: la activación imprime `base runtime upgrade failed: phase=upgrade revision=<SHA> exit=1`,
la línea `RECOVERY_REQUIRED` y `the Office services are stopped; rerun this command or pass --rollback`.
Ninguna migración nueva corrió: salir con `--rollback` y venir aquí. Por eso
los dos `cmp` del punto 4 se pasan antes de seguir.

El camino es repetir primero la fase `database` del instalador base con el
mismo `--server-id`. Leída esa rama: exige la unidad y el contenedor detenidos;
rehace el modo de los cuatro directorios; conserva `root_password.txt` si
existe y `compose.env` si declara ese mismo `server_id` (con otro se niega);
reinstala Compose, transporte, lanzador, instaladores, provisionador,
privilegios y la unidad de la base; y corre la atestación `--phase database`.
No lee ni escribe `/var/lib/axioma-office-mariadb/data`. Los datos solo pueden
cambiar al arrancar el contenedor si el nuevo Compose trae otra imagen:
`MARIADB_AUTO_UPGRADE` actualiza entonces el directorio de datos, y MariaDB no
baja de versión. Por eso, con el contenedor ya detenido, se copia primero el
directorio de datos. La copia se toma siempre, también si la imagen no cambia:
no cuesta parada y es lo único que devuelve el directorio tal como estaba. Va
sin comprimir, así que primero se mira el espacio libre frente al tamaño del
directorio; y guarda el directorio tal cual, hashes de contraseña incluidos,
bajo `root:root 0700`.

```bash
set -euo pipefail
SERVER_ID=$(sudo awk -F= '$1=="OFFICE_DB_SERVER_ID" {print $2}' /etc/axioma-office/mariadb/compose.env)
test -n "$SERVER_ID" || { echo 'OFFICE_DB_SERVER_ID is not declared in /etc/axioma-office/mariadb/compose.env' >&2; exit 1; }
sudo env GIT_NO_REPLACE_OBJECTS=1 git -C "$SOURCE" show "$SHA:ops/virtualoffice/mariadb/docker-compose.yml" | grep -F 'image:'
sudo grep -F 'image:' /etc/axioma-office/mariadb/compose.yml
sudo systemctl stop axioma-office-delivery.timer axioma-office-delivery.service axioma-office-backend.service axioma-office-migrate.service
sudo systemctl stop axioma-office-database.service
sudo install -d -o root -g root -m 0700 /srv/jax-data/respaldo-oficina
df -h /srv/jax-data /var/lib/axioma-office-mariadb
sudo du -sh /var/lib/axioma-office-mariadb/data
sudo tar --acls --xattrs -C / -cpf "/srv/jax-data/respaldo-oficina/datadir-$(date -u +%Y%m%dT%H%M%SZ).tar" var/lib/axioma-office-mariadb/data
sudo /usr/local/libexec/axioma-office-base-install \
  --source "$SOURCE" --revision "$SHA" --phase database --server-id "$SERVER_ID"
sudo systemctl start axioma-office-database.service
sudo /usr/local/libexec/axioma-office-mariadb-admin <<<'SELECT @@server_id,@@hostname;'
```

El resultado debe ser `SERVER_ID` y `axioma-office-db`. Seguir desde el punto 4
con la API todavía detenida: la Oficina no responde hasta que termine la
activación. La copia `datadir-<UTC>.tar` se borra cuando la activación termine
y el punto 6 pase —o más tarde, si Fernando prefiere guardarla hasta el
siguiente respaldo verificado—, con `sudo rm` de ese archivo y solo de ese.
Por este camino, una vuelta atrás posterior también repone el lanzador y el
provisionador nuevos: la fase `database` los instaló antes de la activación y
la instantánea los contiene.

**11 · Un respaldo interrumpido con `kill -9`** puede dejar un contenedor
`axioma-office-restore-test-*` con hasta 1 GiB de `tmpfs`. El siguiente
respaldo se niega y lo nombra (`restore test container of an earlier run is
still present`). Se quita con `sudo docker rm -f <nombre>`; nunca uno que no
empiece por ese prefijo.

**12 · `--skip-workers` es solo para ensayar.** No instala el release de los
trabajadores ni el runtime de entrega: entre dos revisiones que los cambien, el
paso del temporizador deja el correo apagado con `WARNING: delivery timer left disabled; rerun enable-office-delivery-timer.sh after fixing its preflight`.
En producción siempre con `--worker-wheelhouse`. Repetir la activación no
repone el temporizador: con el release ya activo responde
`this release is already active: nothing to do` antes de llegar a ese paso.
Si quedó apagado, se repone en el orden del paso 12 del activador: primero el
release de los trabajadores (con `--skip-workers` nunca se instaló, y las dos
compuertas siguientes se niegan mientras su manifest nombre otra revisión),
después el runtime de entrega y al final el temporizador. `WHEELHOUSE` es el del
punto 5. La primera línea es el `--check` que el activador corre en su paso 1:
pregunta al usuario de construcción lo que la instalación le pedirá y no toca
nada; si se niega, su causa sale antes de que nada cambie.

```bash
set -euo pipefail
sudo "$SOURCE/ops/virtualoffice/install-invitation-worker-release.sh" --check --release /opt/axioma-office-dedicated-delivery --revision "$SHA" --wheelhouse "$WHEELHOUSE" --lock "$SOURCE/ops/virtualoffice/worker-requirements.lock"
sudo "$SOURCE/ops/virtualoffice/install-invitation-worker-release.sh" --release /opt/axioma-office-dedicated-delivery --revision "$SHA" --wheelhouse "$WHEELHOUSE" --lock "$SOURCE/ops/virtualoffice/worker-requirements.lock"
sudo "$SOURCE/ops/virtualoffice/install-office-delivery-runtime.sh" --source "$SOURCE" --revision "$SHA"
sudo "$SOURCE/ops/virtualoffice/enable-office-delivery-timer.sh" --source "$SOURCE" --revision "$SHA"
sudo systemctl is-active axioma-office-delivery.timer
```

**13 · Archivos que el activador deja en la raíz del par y no se borran a
mano.** `.activation.lock` y `.runtime.lock` son los cerrojos;
`activation-timer.was-active` recuerda que una corrida interrumpida dejó el
temporizador de correo apagado, y la siguiente lo repone a partir de él;
`helper-snapshots/` guarda las instantáneas de auxiliares de cada activación;
`activation-journal.rolled-back-<UTC>.json` son los diarios de las vueltas atrás
terminadas. `activation-journal.json` y `activation-journal.rollbacking.json`
solo existen mientras hay una activación en curso: los mueve el activador, nadie
más.

**14 · El ensayo también puede dejar un contenedor** `axioma-office-drill-test-*`
si lo matan a mitad. Se quita igual que en el punto 11, y el siguiente ensayo se
niega mientras exista (`drill container of an earlier run is still present`).
