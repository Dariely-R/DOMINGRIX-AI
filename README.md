# DOMINGRIX AI

**Integridad de afirmaciones científicas.** DOMINGRIX AI lee artículos científicos (PDF) junto con sus suplementos y datos, extrae las afirmaciones explícitas, las contrasta con la evidencia disponible y vuelve a calcular, cuando los datos lo permiten, los valores publicados. El resultado se puede consultar en una aplicación web local y en dossiers por artículo.

El pipeline es **determinista y funciona sin conexión**: no llama a modelos de lenguaje ni a servicios externos, y no ejecuta código incluido en los artículos ([docs/RUN_DETAILS.md](docs/RUN_DETAILS.md)).

## Problema que resuelve

Comprobar a mano si lo que afirma un artículo coincide con sus propias tablas, figuras y datos es lento y propenso a errores. DOMINGRIX AI automatiza la parte comprobable de ese trabajo y deja trazabilidad completa:

- cada afirmación se cita **literalmente** y con su ubicación exacta (archivo, página, sección, caracteres);
- cada veredicto indica **qué evidencia se usó y con qué alcance** (coherencia con lo publicado, datos procesados por los autores, etc.);
- cuando no hay material suficiente, el sistema lo dice (`Cannot be assessed`, con el motivo) en lugar de dar por buena la afirmación.

El sistema no sustituye la revisión experta: ayuda a localizar qué está respaldado por el material disponible y qué no se puede comprobar.

## Funcionamiento general

1. **Inventario** de los archivos de cada artículo (PDF, suplementos, datos, documentación).
2. **Extracción** de afirmaciones explícitas del texto con `heuristic_v1` (Fase 4).
3. **Verificación** de cada afirmación frente a la evidencia disponible (Fase 5).
4. **Persistencia** en artefactos JSON con hash de contenido.
5. **Reproducibilidad**: recálculo independiente cuando existe una receta para esos datos (Fase 6).
6. **Consulta** en la aplicación web local y en dossiers por artículo.

| Fase | Módulo | Qué hace |
|---|---|---|
| Inventario | `src/document_inventory.py` | Cataloga artículos, suplementos, datos y documentación, y clasifica el rol de cada archivo |
| Fase 4 | `src/claim_extractor.py` | Extrae afirmaciones textuales con el extractor `heuristic_v1` y conserva su posición exacta en el documento |
| Fase 5 | `src/evidence_verifier.py` | Veredicto por afirmación: `Verified`, `Contradicted` o `Cannot be assessed` |
| Persistencia | `src/artifact_store.py` | Artefactos JSON canónicos con hash de contenido y detección de obsolescencia |
| Fase 6 | `src/reproducibility_engine.py` | Recálculo independiente mediante recetas declarativas; estados por dimensión y alcance científico |
| Fase 7 | `src/results_repository.py`, `src/api_server.py` | Instantánea de solo lectura y API JSON |
| Fase 8 | `src/app_server.py`, `frontend/` | Aplicación web: panel, artículos, afirmaciones, dossiers y «Nuevo análisis» |
| Dossiers | `src/collection_summary.py` | Dossier por artículo y resumen de la colección, generados con plantillas (sin texto libre) |

La metodología y sus límites están en [docs/METHODOLOGY.md](docs/METHODOLOGY.md). Los fallos conocidos y comprobados están en [docs/KNOWN_FAILURES.md](docs/KNOWN_FAILURES.md); conviene leerlos antes de interpretar resultados.

### Arquitectura y tecnologías

- **Backend:** Python 3 con la biblioteca estándar (`http.server`, `json`, `hashlib`…); servidor HTTP local sin frameworks.
- **Lectura de documentos:** `pypdf` (PDF), `openpyxl` (`.xlsx`), `xlrd` (`.xls`), `rdata` (`.rda`), `python-docx` (`.docx`).
- **Frontend:** HTML, CSS y JavaScript sin dependencias externas ni CDN, servido por la propia aplicación con una política CSP restrictiva.
- **Artefactos:** JSON canónico con SHA-256 por artefacto y por archivo de origen; la aplicación los verifica al cargar.
- **Pruebas:** `pytest`.
- **Sin modelos de lenguaje ni servicios externos** en el pipeline actual.

## Resultados actuales (ejecución `0eea8c2502bf9424`)

Corpus de 5 artículos, 36 documentos y 53 referencias a conjuntos de datos.

| | Recuento |
|---|---|
| Afirmaciones extraídas (Fase 4) | 303 |
| `Verified` / `Contradicted` / `Cannot be assessed` (Fase 5) | 4 / 0 / 299 |
| `PARTIALLY_REPRODUCED` / `NOT_ASSESSABLE` / `REPRODUCED` (Fase 6) | 15 / 288 / 0 |
| Recetas de reproducción | 5 (2 de Meigs 2008, 3 de Strittmatter 1993) |

`PARTIALLY_REPRODUCED` indica comprobaciones de alcance limitado. **Nunca** significa que la afirmación científica se haya reproducido ([docs/METHODOLOGY.md](docs/METHODOLOGY.md#6-límites-científicos)).

## Requisitos

- Probado con **Python 3.15.2** en Windows 11. No se ha comprobado con otras versiones de Python.
- Las dependencias están en `requirements.txt`, con las versiones con las que se generó y probó la ejecución actual:

| Paquete | Versión | Uso |
|---|---|---|
| `pypdf` | 7.3.1 | Lectura de PDF (obligatorio) |
| `openpyxl` | 3.1.5 | Lectura de `.xlsx` (obligatorio: se importa al cargar el lector) |
| `xlrd` | 2.0.2 | Lectura de `.xls` (el corpus actual contiene uno) |
| `rdata` | 1.1.0 | Lectura de `.rda` / `.rdata` |
| `python-docx` | 1.2.0 | Lectura de `.docx`; también la usan las pruebas |
| `pytest` | 9.2.0 | Pruebas |

## Instalación

```powershell
git clone https://github.com/Dariely-R/DOMINGRIX-AI.git
cd DOMINGRIX-AI
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

En Linux o macOS, el intérprete del entorno es `.venv/bin/python` (no se ha probado en esos sistemas).

Todos los comandos de este README se ejecutan desde la raíz del repositorio con el intérprete del entorno virtual (`.\.venv\Scripts\python.exe`).

## Configuración

- **No hace falta ninguna clave de API.** `.env.example` declara `GEMINI_API_KEY`, pero ningún módulo lee variables de entorno ni archivos `.env`. Está reservada para una integración futura que no existe.
- **Corpus.** Los artículos se colocan en `Data/AI_Robotix_Hackathon_Papers/<id_artículo>/`:
  - `paper.pdf` (documento principal);
  - `supplements/` (material suplementario);
  - `data/` (datos);
  - un `README.md` opcional.

  El identificador debe cumplir `^[A-Za-z0-9][A-Za-z0-9._\-]*$`, por ejemplo `03_Strittmatter_1993_APOE_Alzheimers`.
- **Perfiles de datos.** `config/starter_dataset_profiles.json` describe los conjuntos de datos conocidos. Un perfil solo se aplica si coinciden **a la vez** el `paper_id` y el SHA-256 del archivo; un archivo modificado deja de recibir perfil.
- **Qué no se publica en el repositorio** (ver `.gitignore`):
  - `Data/` (artículos y datos originales del hackathon; pertenecen a sus autores y editoriales);
  - `outputs/` (artefactos de las Fases 4–6);
  - `deliverables/` (dossiers de la ejecución oficial);
  - `eval/` (conjuntos de frases y herramientas de evaluación del extractor);
  - `workspace/` (análisis subidos desde la aplicación);
  - `.env` y el entorno virtual.

  Para usar la aplicación hay que aportar `Data/` con el corpus y generar `outputs/` con el paso 1 de «Ejecución».

## Ejecución

### 1. Generar los artefactos

Las Fases 4 y 5 no tienen línea de comandos propia. El pipeline completo se ejecuta con la misma función que usa la aplicación para los análisis subidos:

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from src.analysis_jobs import run_existing_pipeline; run_existing_pipeline(Path('.').resolve(), print)"
```

Encadena inventario, Fase 4, Fase 5, persistencia, Fase 6 y dossiers (`deliverables/<hash>/en/`). Con los 5 artículos tardó unos 35 s en la máquina de referencia ([docs/RUN_DETAILS.md](docs/RUN_DETAILS.md#3-tiempos-medidos)).

> **Ejecútalo una sola vez por raíz de proyecto.** Si se repite sobre un `outputs/` existente, la Fase 4 sobrescribe sus artefactos. Además, el artefacto de Mathys 2019 no es idéntico entre procesos y aparece un segundo índice de la Fase 6; desde ese momento la aplicación y los dossiers se niegan a cargar (`AmbiguousRunError`). Para regenerar, usa una copia limpia del repositorio. Detalles en [KF-2](docs/KNOWN_FAILURES.md#kf-2-hash-de-la-fase-4-no-reproducible-entre-procesos-y-ambiguousrunerror-al-repetir-el-pipeline).

Comandos por etapa disponibles:

```powershell
# Inventario (escribe outputs/document_inventory.json; --output permite otro destino)
.\.venv\Scripts\python.exe -m src.document_inventory

# Fase 6 sin escribir nada (requiere los artefactos de las Fases 4 y 5)
.\.venv\Scripts\python.exe -m src.reproducibility_engine --dry-run

# Fase 6 con escritura (--paper <id> limita a un artículo; es repetible)
.\.venv\Scripts\python.exe -m src.reproducibility_engine

# Dossiers y resumen de colección en la carpeta indicada
.\.venv\Scripts\python.exe -m src.collection_summary --output-root deliverables
```

`collection_summary` **nunca sobrescribe**: si un archivo de destino existe con otro contenido, se detiene con `DeliverableConflictError`. Solo existe el catálogo de plantillas en inglés; `--language es` se rechaza con `CatalogueUnavailableError`, porque las plantillas no se traducen automáticamente.

### 2. Aplicación web

```powershell
.\.venv\Scripts\python.exe -m src.app_server
```

Abre http://127.0.0.1:8000/. Al arrancar, el servidor carga y verifica los artefactos de `outputs/`; si falta la ejecución de la Fase 6 o hay más de una vigente, no arranca. En un clon recién descargado, sin `outputs/`, se detiene con `NoCurrentRunError`: primero hay que ejecutar el paso 1.

| Opción | Efecto |
|---|---|
| `--host`, `--port` | Dirección (por defecto `127.0.0.1:8000`) |
| `--workspace <carpeta>` | Dónde se guardan los análisis subidos (por defecto `workspace/analyses`) |
| `--no-uploads` | Desactiva «Nuevo análisis»; el resto queda en solo lectura |

Solo la API, sin interfaz:

```powershell
.\.venv\Scripts\python.exe -m src.api_server --port 8000
```

### 3. Pruebas

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

Resultados comprobados el 2026-12-09 sobre una copia limpia con exactamente los archivos de este repositorio ([docs/RUN_DETAILS.md](docs/RUN_DETAILS.md#3-tiempos-medidos)):

| Escenario | Resultado |
|---|---|
| Clon sin `Data/` ni `outputs/` | 265 superadas, 31 omitidas, **13 fallidas** |
| Clon con `Data/` (corpus del hackathon) y `outputs/` generados con el paso 1 | 308 superadas, 1 omitida |

Las 13 fallidas sin corpus son pruebas de integración de las Fases 1–5 (`test_artifact_store`, `test_claim_extractor`, `test_document_inventory`, `test_document_reader`, `test_evidence_verifier`) que leen los artículos reales de `Data/` y no se omiten cuando faltan. No indican un fallo del código: necesitan el corpus. Las pruebas de las herramientas de evaluación (`eval/`) no se publican junto con esa carpeta.

## Uso de la aplicación

- **Panel.** Recuentos de la colección: veredictos de la Fase 5, estados de la Fase 6, alcance científico máximo y motivos por los que no se pudo evaluar.
- **Artículos.** Documentos fuente, conjuntos de datos indexados, recetas y hashes de procedencia de cada artículo.
- **Afirmaciones.** Tabla filtrable por veredicto, categoría, estado y alcance, con búsqueda libre. El detalle muestra:
  - el texto literal y su ubicación (página, sección, caracteres, SHA-256 del origen);
  - la evidencia y las comprobaciones de la Fase 5;
  - las dimensiones y comprobaciones de la Fase 6.
- **Revisión científica** (botón «Revisión» de cada artículo):
  - visor del **PDF original** dentro de la aplicación, en solo lectura; también disponible mientras un análisis subido se procesa;
  - al seleccionar una afirmación, el visor salta a la página registrada en su procedencia;
  - **diagnóstico de extracción** por documento: estado de lectura, páginas, caracteres, secciones detectadas, afirmaciones, candidatos rechazados, fragmentos poco fiables y advertencias; con cero afirmaciones se muestra un aviso explícito de que eso no implica ausencia de contenido científico;
  - **panel de veredictos** agrupado en `Verified`, `Contradicted` y `Cannot be assessed`, con texto literal, razonamiento, referencia exacta, evidencia, comprobaciones y **alcance de la comprobación**. Cada `Verified` aclara que no es una reproducción científica completa.
- **Dossiers.** Lectura de los entregables oficiales, en solo lectura.
- **Nuevo análisis.** Permite subir de 1 a 5 artículos (PDF principal obligatorio) con:
  - suplementos (`.pdf`, `.md`);
  - datos (`.csv`, `.xlsx`, `.xls`, `.rda`, `.rd`);
  - código.

  Límites: 40 archivos y 100 MB por envío. Cada análisis se procesa en una carpeta aislada (`workspace/analyses/<id>/`) con el mismo pipeline, sin tocar el corpus ni los resultados oficiales. El código se guarda pero **no se ejecuta ni se analiza**. Los datos se inventarían, pero solo alimentan la Fase 6 si coinciden con un perfil existente.
- **Preferencias.** Idioma de la interfaz (inglés/español) y tema (oscuro/claro), guardados en el navegador. El texto de los artículos, la evidencia, las notas de los artefactos y los dossiers se muestran siempre en su idioma original.

### API

Todas las rutas son `GET`, salvo la carga de análisis. Cualquier otro método devuelve `405`.

| Ruta | Contenido |
|---|---|
| `/api/health`, `/api/meta` | Estado, ejecución vigente y vocabulario de estados |
| `/api/papers` | Lista de artículos |
| `/api/papers/{id}` | Detalle del artículo |
| `/api/papers/{id}/claims` | Afirmaciones; filtros `status`, `scope`, `verdict`, `category` |
| `/api/papers/{id}/claims/{ref o uid}` | Detalle de una afirmación |
| `/api/papers/{id}/datasets` | Conjuntos de datos indexados |
| `/api/dossiers[/{ruta}]` | Entregables oficiales (`.md`, `.json`) |
| `/api/pdf/{id}/{archivo}` | PDF original autorizado (solo los PDF inventariados de ese artículo; se rechaza cualquier otra ruta) |
| `/api/diagnostics/{id}` | Diagnóstico de extracción por documento |
| `/api/review/{id}` | Afirmaciones agrupadas por veredicto, con alcance, evidencia y enlace a página |
| `POST /api/analyses` | Subida *multipart*. Exige la cabecera `X-Domingrix-Upload: 1` y que el origen sea la propia aplicación |
| `/api/analyses[/{id}]` | Lista y estado de los análisis |
| `/api/analyses/{id}/papers/...` | Las rutas de artículos sobre los resultados de un análisis |
| `/api/analyses/{id}/dossiers[/{ruta}]` | Dossiers de un análisis |
| `/api/analyses/{id}/pdf\|diagnostics\|review/...` | Lo mismo sobre un análisis (el PDF, también durante el procesamiento) |

El servidor escucha en `127.0.0.1` y **no tiene autenticación**: está pensado para uso local.

## Ejemplo de uso

1. Instala las dependencias (ver «Instalación») y copia el corpus en `Data/AI_Robotix_Hackathon_Papers/`.
2. Genera los artefactos (paso 1 de «Ejecución»; unos 30 s con los 5 artículos).
3. Arranca la aplicación con `.\.venv\Scripts\python.exe -m src.app_server` y abre http://127.0.0.1:8000/.
4. En **Artículos**, elige por ejemplo *Meigs 2008* y pulsa **Revisión**:
   - a la izquierda, el PDF original;
   - a la derecha, el diagnóstico de extracción (en la ejecución vigente: 12 páginas y 33 afirmaciones del PDF principal);
   - debajo, los veredictos: 2 `Verified` con alcance «coherencia con lo publicado», 0 `Contradicted` y 40 `Cannot be assessed`, cada uno con su motivo.
5. Pulsa **Ir a la página N** en una afirmación para ver el pasaje en el PDF, o **Ficha completa** para la evidencia y las comprobaciones de las Fases 5 y 6.
6. Para analizar un artículo propio, usa **Nuevo análisis**: sube el PDF (y, si los hay, suplementos y datos), sigue el progreso mientras lees el PDF y abre la revisión al terminar.

Consulta por API: `curl http://127.0.0.1:8000/api/review/01_Meigs_2008_Type_2_Diabetes`.

## Limitaciones conocidas

Resumen; el detalle está en [docs/KNOWN_FAILURES.md](docs/KNOWN_FAILURES.md) y [docs/METHODOLOGY.md](docs/METHODOLOGY.md#6-límites-científicos).

- **Exhaustividad de la extracción no medida.** `heuristic_v1` usa patrones léxicos en inglés, omite en silencio algunas frases cuantitativas (KF-1) y puede no extraer nada de documentos en otros idiomas.
- **`Cannot be assessed` es el estado mayoritario** (299 de 303) porque faltan datos subyacentes; no significa «falso».
- **`Verified` tiene alcance limitado**: coherencia con valores publicados o con datos procesados por los autores, nunca reproducción completa.
- **La Fase 6 solo cubre los artículos con recetas** (Meigs 2008 y Strittmatter 1993); el resto queda `NOT_ASSESSABLE`.
- **Regenerar el pipeline sobre la misma raíz** produce un segundo índice y la aplicación deja de cargar (KF-2); regenera en una copia limpia.
- **Uso local**: servidor sin autenticación; el visor depende del lector de PDF del navegador (`#page=N`) y no resalta el pasaje exacto.
- **Solo probado en Windows 11 con Python 3.15.2.**

## Estructura del repositorio

```
src/              pipeline (Fases 4–6), repositorio de resultados, API, servidor, revisión y dossiers
frontend/         aplicación web estática (sin dependencias externas)
config/           perfiles de conjuntos de datos (starter_dataset_profiles.json)
docs/             metodología, fallos conocidos, detalles de ejecución y especificación de dossiers
tests/            pruebas (pytest)
requirements.txt  dependencias
```

No incluidos (se generan o se aportan localmente): `Data/`, `outputs/`, `deliverables/`, `eval/`, `workspace/`.

## Documentación

- [docs/METHODOLOGY.md](docs/METHODOLOGY.md): metodología, arquitectura y límites científicos.
- [docs/KNOWN_FAILURES.md](docs/KNOWN_FAILURES.md): fallos comprobados.
- [docs/RUN_DETAILS.md](docs/RUN_DETAILS.md): versiones, modelos, proveedores, tiempos y costos.
- [docs/dossier/DOSSIER_SPEC.md](docs/dossier/DOSSIER_SPEC.md): especificación de los dossiers.

## Licencia

El repositorio no incluye ningún archivo de licencia. Los artículos y datos del corpus pertenecen a sus autores y editoriales y no se distribuyen aquí.
