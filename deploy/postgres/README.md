# Dagu con PostgreSQL

Este despliegue ejecuta una instancia de Dagu y PostgreSQL 17 con Docker Compose en Linux. El único volumen persistente es el de PostgreSQL. El servicio web escucha en la dirección de loopback. Docker necesita acceso a `/dev/fuse`. El proceso que monta el directorio requiere `SYS_ADMIN`. El proceso de Dagu se inicia con esa capacidad retirada.

## Arranque

Desde la raíz del fork, define `DAGU_POSTGRES_PASSWORD` en el entorno de Compose con una contraseña propia. Compose la entrega en un archivo de secreto. Puedes definir `DAGU_HTTP_PORT` si el puerto 8080 está ocupado.

```sh
docker build -t dagu-fork:local .
docker compose -f deploy/postgres/compose.yaml up -d --build
docker compose -f deploy/postgres/compose.yaml logs dagu
```

Abre la URL local en el puerto elegido y completa la configuración inicial de Dagu. El mismo volumen de PostgreSQL debe acompañar a la instancia cuando recrees los contenedores. Para detener el despliegue y conservar los datos, usa `docker compose -f deploy/postgres/compose.yaml down`.

## Datos y consultas

Dagu sigue usando sus formatos y sus rutas bajo `DAGU_HOME=/var/lib/dagu`. El directorio personal del usuario del contenedor también vive dentro de ese montaje. Un adaptador FUSE traduce las operaciones a transacciones SQL. Así también se conservan las escrituras que el fork hace directamente por ruta, como las salidas de pasos, los índices y los artefactos. Las futuras versiones que añadan archivos en ese directorio pasan por el mismo adaptador. Configura cualquier directorio de datos personalizado dentro de `DAGU_HOME`. Las rutas externas explícitas de un workflow y los temporales de sus procesos tienen el ciclo de vida de su propio almacenamiento.

| Relación en `dagu_storage` | Contenido |
| --- | --- |
| `inode`, `entry` | Identidad de cada objeto, permisos, propietario, marcas de tiempo, jerarquía y enlaces |
| `file_chunk` | Contenido original en bloques de hasta 64 KiB, incluidos YAML, JSON, logs y binarios |
| `sample_record` | Una fila JSONB por línea completa de los diarios de muestras, agregados y eventos. Las vistas `step_samples` y `sample_rollups` exponen duraciones, códigos de salida, fallos e histogramas. |
| `resource_sample` | Una fila por muestra del monitor con CPU, memoria, disco, carga, totales y hora de captura |
| `files`, `dag_definitions`, `run_logs` | Vistas para buscar objetos por ruta y leer rangos mediante `file_bytes` |
| `completed_attempts` | Vista de intentos cuyo diario Dagu ya compactó a un registro con hora de finalización |

Los estados en curso conservan el formato de diario del fork. La CLI y la interfaz de Dagu usan su decodificador habitual. El monitor de recursos consulta `resource_sample` directamente y aplica la retención configurada en Dagu al guardar cada muestra.

```sh
docker compose -f deploy/postgres/compose.yaml exec postgres psql -U postgres -d dagu
```

```sql
SELECT sampled_at, cpu, memory, disk, load
FROM dagu_storage.resource_sample ORDER BY sampled_at DESC LIMIT 20;

SELECT path, samples, failures, min_us, max_us FROM dagu_storage.sample_rollups LIMIT 20;

SELECT dag_name, status, count(*) FROM dagu_storage.completed_attempts
GROUP BY dag_name, status;

SELECT path, convert_from(dagu_storage.file_bytes(id, 0, 4096), 'UTF8')
FROM dagu_storage.dag_definitions;
```

## Importar un directorio existente

Detén el Dagu de origen para obtener una copia coherente de su directorio completo. Construye la imagen del fork con el comando de arranque y sustituye `/ruta/al/dagu-home` por el directorio que vas a importar. Usa una base de destino vacía.

```sh
docker compose -f deploy/postgres/compose.yaml build dagu
docker compose -f deploy/postgres/compose.yaml up -d --wait postgres
docker compose -f deploy/postgres/compose.yaml run --rm --no-deps \
  --entrypoint /usr/bin/python3 -v /ruta/al/dagu-home:/legacy:ro \
  dagu /opt/dagu-postgres/import_home.py
docker compose -f deploy/postgres/compose.yaml up -d dagu
```

El importador obtiene el bloqueo exclusivo de la instancia y escribe el árbol en una transacción. Preserva contenido, permisos, propietarios y enlaces. Omite sockets de procesos detenidos. Un error revierte la importación. Comprueba el historial y las definiciones antes de retirar la instalación anterior. Las muestras de recursos que el Dagu original mantenía en memoria empiezan a acumularse al iniciar el fork.

## Verificación y mantenimiento

Desde la raíz, `sh deploy/postgres/test-compose.sh` levanta un proyecto Compose temporal con su propia base, ejecuta un DAG, recrea ambos contenedores y verifica el historial, la salida del paso y una muestra de recursos anterior al reinicio. Al finalizar elimina el volumen de prueba.

La siguiente prueba crea datos temporales, usa concurrencia, bloqueos, enlaces, un socket y SQLite, y coteja el contenido del montaje con SQL.

```sh
docker compose -f deploy/postgres/compose.yaml exec -u dagu dagu /usr/bin/python3 /opt/dagu-postgres/check_storage.py
```

Un bloqueo asesor de PostgreSQL permite un montaje activo por base de datos. Los procesos del servidor, scheduler y worker local comparten ese montaje. Este despliegue está diseñado para una instancia. Los pasos de workflow se ejecutan en un entorno de confianza, igual que en la imagen base del fork. La escritura síncrona y una transacción por operación aumentan la latencia frente a un disco local.

Incluye todo el esquema `dagu_storage` en los respaldos con `pg_dump`. Contiene tanto los datos como las claves de cifrado que Dagu guarda en su directorio. Para incorporar cambios de upstream, integra su rama en el fork, reconstruye la imagen base y repite las pruebas de ejecución y persistencia. La integración con Go está localizada en el servicio de métricas de recursos.
