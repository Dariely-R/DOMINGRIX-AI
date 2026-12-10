# DOMINGRIX AI

**Revisión trazable de artículos científicos.** DOMINGRIX AI lee cada artículo de una colección junto con sus suplementos, datos y código. Extrae sus afirmaciones, las contrasta con la evidencia disponible y, cuando los datos lo permiten, vuelve a calcular los valores publicados. Por cada artículo escribe un **dossier de revisión** en el que cada hallazgo apunta a su fuente exacta (archivo, página, sección, tabla, figura o fila), y al final un **resumen de la colección**.

- **Un solo comando** para revisar cualquier carpeta de artículos.
- **Local y sin costes de servicios externos:** unos 6 segundos por artículo en un portátil.
- **Determinista:** las mismas entradas producen los mismos resultados.
- **Prudente:** si la evidencia no basta, lo dice (`Cannot be assessed`) en lugar de suponer.
- **Seguro:** nunca modifica los archivos de entrada y nunca ejecuta el código que acompaña a los artículos.

---

## Contenido

1. [El problema](#1-el-problema)
2. [Qué produce](#2-qué-produce)
3. [Cómo funciona](#3-cómo-funciona)
4. [Requisitos](#4-requisitos)
5. [Instalación](#5-instalación)
6. [Ejecución con un solo comando](#6-ejecución-con-un-solo-comando)
7. [Ver los resultados en la aplicación web](#7-ver-los-resultados-en-la-aplicación-web)
8. [Cómo interpretar los resultados](#8-cómo-interpretar-los-resultados)
9. [Resultados en la colección inicial](#9-resultados-en-la-colección-inicial)
10. [Pruebas](#10-pruebas)
11. [API](#11-api)
12. [Estructura del repositorio](#12-estructura-del-repositorio)
13. [Documentación](#13-documentación)
14. [Limitaciones conocidas](#14-limitaciones-conocidas)

---

## 1. El problema

Antes de publicarse, un artículo lo revisan pocos expertos, que rara vez tienen tiempo de rehacer los cálculos o comprobar cada cifra. Los errores se cuelan, y las revisiones casi nunca indican dónde está la evidencia, así que nadie puede comprobarlas.

DOMINGRIX AI comprueba cada afirmación frente al material del propio artículo y deja constancia de todo:

- **qué** afirma el artículo, citado literalmente;
- **con qué** se comprobó y **hasta dónde** llega esa comprobación;
- **dónde** está cada evidencia;
- **qué no** se pudo comprobar y por qué.

## 2. Qué produce

### Un dossier por artículo (JSON y Markdown)

| Sección del dossier | Contenido |
|---|---|
| 1. Summary | Resumen de la revisión en ≤ 150 palabras, con el recuento de palabras |
| 2. Principal claims | Afirmaciones principales numeradas (C1, C2…), con texto literal y cita |
| 3. Evidence and verdict per principal claim | Veredicto (`Verified` / `Contradicted` / `Cannot be assessed`), alcance de la comprobación, razonamiento, evidencia citada y estado de reproducibilidad |
| 4. Data check | Datos aportados, comprobaciones ejecutadas sobre ellos y procedencia de los archivos |
| 5. Code check | Código aportado («disponible, no ejecutado») o ausente, y menciones a su disponibilidad en el texto |
| 6. Information gaps | Información que falta para poder comprobar (separada de los problemas) |
| 7. Reporting problems | Discrepancias documentadas |
| 9. Questions to the authors | Preguntas ligadas a cada laguna o discrepancia |
| 10. Technical recommendation | Recomendación con su justificación y la confianza de los veredictos en que se apoya |
| 11. All claims | Todas las afirmaciones extraídas con su veredicto |
| 12. Citations | Cada cita con archivo, página, posiciones de carácter o fila, y huella SHA-256 |
| 13. Limitations | Lo que la revisión no cubre |

### Un resumen de la colección (JSON y Markdown)

- Artículos revisados y sus recuentos.
- Hallazgos concordantes y contradicciones entre artículos.
- Datos compartidos: archivos idénticos usados en varios artículos.
- Evidencia adicional necesaria.
- Límites generales.

## 3. Cómo funciona

```
carpeta de artículos ──► python -m src.run_review <carpeta>
                              │  copia aislada en workspace/runs/<id>/ (la carpeta original no se toca)
                              ▼
  1. Inventario ──────────► qué archivos hay y qué papel tiene cada uno
  2. Lectura ─────────────► texto por página (PDF), filas (CSV / XLSX / XLS / RDA), documentación
  3. Extracción ──────────► afirmaciones literales con ubicación exacta
  4. Verificación ────────► veredicto por afirmación, con evidencia y alcance
  5. Persistencia ────────► resultados JSON con huella y control de obsolescencia
  6. Reproducibilidad ────► recálculo independiente cuando hay datos y receta
  7. Dossiers ────────────► un dossier por artículo + resumen de la colección
```

- **Lectura.** Cada PDF se lee página a página con `pypdf`, conservando el número de página. Las tablas se leen fila a fila y cada fila conserva su número, para poder citarla.
- **Extracción.** Las reglas del extractor `heuristic_v1` localizan las afirmaciones del texto: hallazgos, métodos, limitaciones, hipótesis e interpretaciones. Cada una se guarda **literalmente**, con su archivo, página, sección y posiciones de carácter.
- **Verificación.** Cada afirmación se divide en unidades con sus cifras. Esas cifras se contrastan con las tablas y datos del artículo mediante comprobaciones explícitas: coincidencia de valores, sumas, porcentajes, valores P, correcciones por comparaciones múltiples… Cada veredicto registra su evidencia, su razonamiento y su **alcance**.
- **Reproducibilidad.** Cuando hay datos y una receta para ellos, el sistema recalcula los valores publicados de forma independiente, con tolerancias explícitas.
- **Dossiers.** Se escriben con plantillas fijas y textos literales de los resultados, sin redacción libre. Antes de escribirlo, cada cita se valida contra el archivo original.

La explicación completa está en el [documento del proyecto](docs/PROJECT.md).

## 4. Requisitos

- **Python 3.15** (probado con 3.15.2 en Windows 11; no se ha comprobado con otras versiones ni sistemas).
- Las dependencias de [`requirements.txt`](requirements.txt):

| Paquete | Versión | Uso |
|---|---|---|
| `pypdf` | 7.3.1 | Lectura de PDF |
| `openpyxl` | 3.1.5 | Lectura de `.xlsx` |
| `xlrd` | 2.0.2 | Lectura de `.xls` |
| `rdata` | 1.1.0 | Lectura de `.rda` / `.rdata` |
| `python-docx` | 1.2.0 | Lectura de `.docx` (también la usan las pruebas) |
| `pytest` | 9.2.0 | Pruebas |

No hace falta ninguna clave, cuenta ni conexión a internet después de instalar las dependencias.

## 5. Instalación

Windows (PowerShell):

```powershell
git clone https://github.com/Dariely-R/DOMINGRIX-AI.git
cd DOMINGRIX-AI
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Linux o macOS (no probado): igual, pero usando `.venv/bin/python` en lugar de `.\.venv\Scripts\python.exe`.

Todos los comandos siguientes se ejecutan desde la carpeta del repositorio con el intérprete del entorno virtual.

## 6. Ejecución con un solo comando

```powershell
.\.venv\Scripts\python.exe -m src.run_review <carpeta o PDF>
```

### Qué acepta

| Entrada | Ejemplo |
|---|---|
| Una **colección**: cada subcarpeta es un artículo | `AI_Robotix_Hackathon_Papers\` con `01_Meigs…\`, `02_Cohen…\`… |
| Un **artículo suelto**: una carpeta que contiene directamente su PDF | `mi_articulo\paper.pdf` (con `data\`, `supplements\`… si los hay) |
| Una carpeta que **contiene** una colección | La carpeta donde se descomprimió el ZIP de la colección |
| Un **PDF suelto** | `C:\articulos\smith2020.pdf` |
| Una carpeta de **PDF sueltos, uno por artículo** | `C:\articulos\` con `smith.pdf`, `lee.pdf`… → añade `--split-pdfs` |

Si una carpeta de artículo tiene varios PDF principales en su raíz, se revisan como **un solo** artículo y se muestra un aviso (`WARNING`) que lo indica. Si cada PDF es un artículo distinto, vuelve a ejecutar con `--split-pdfs`. Los PDF cuyo nombre indica suplemento o corrección (`supplement`, `appendix`, `correction`…) no cuentan como principales.

Dentro de cada artículo, el sistema reconoce:
- el PDF principal (cualquier nombre);
- `supplements/`;
- `data/` (CSV, XLSX, XLS, RDA);
- la documentación (Markdown, `.Rd`);
- el código (`.py`, `.R`, `.ipynb`…). El código se inventaría, pero **nunca se ejecuta**.

Si el nombre de una carpeta tiene espacios, acentos o símbolos, se convierte en un identificador seguro y el cambio se indica en pantalla.

### Ejemplo con la colección inicial del hackathon

Descomprime el ZIP oficial (por ejemplo, en `C:\datos\coleccion`) y ejecuta:

```powershell
.\.venv\Scripts\python.exe -m src.run_review C:\datos\coleccion --output C:\datos\dossiers
```

Salida real (resumida):

```
DOMINGRIX AI run 20261210T…: 5 paper(s) from C:\datos\coleccion
  - 01_Meigs_2008_Type_2_Diabetes: 5 file(s)
  - 02_Cohen_2018_CancerSEEK: 3 file(s)
  - 03_Strittmatter_1993_APOE_Alzheimers: 4 file(s)
  - 04_Parsons_2008_Glioblastoma: 11 file(s)
  - 05_Mathys_2019_Alzheimers_Single_Cell: 13 file(s)
Code files are copied but never executed.
  [   1.4s] inventory
  [   1.9s] phase4
  [   9.0s] phase5
  [  12.6s] persist
  [  13.0s] phase6
  [  14.4s] dossiers

Done in 31.1 s (6.2 s per paper). Local processing only: no API calls, no API cost.
  01_Meigs_2008_Type_2_Diabetes: 42 claims · Verified 2 · Contradicted 0 · Cannot be assessed 40
  02_Cohen_2018_CancerSEEK: 43 claims · Verified 1 · Contradicted 0 · Cannot be assessed 42
  03_Strittmatter_1993_APOE_Alzheimers: 18 claims · Verified 0 · Contradicted 0 · Cannot be assessed 18
  04_Parsons_2008_Glioblastoma: 58 claims · Verified 1 · Contradicted 0 · Cannot be assessed 57
  05_Mathys_2019_Alzheimers_Single_Cell: 142 claims · Verified 0 · Contradicted 0 · Cannot be assessed 142

Dossiers and collection summary: …\workspace\runs\20261210T…\deliverables\<hash>\en
Copied to: C:\datos\dossiers
Open them in the web app: python -m src.app_server --project-root "…\workspace\runs\20261210T…"
```

### Dónde quedan los resultados

```
workspace/runs/<id_de_ejecución>/
├── run_input.json                  qué carpeta se revisó y cómo se nombró cada artículo
├── Data/…                          copia de trabajo de los artículos
├── outputs/                        resultados intermedios con huella (extracción, verificación, reproducibilidad)
└── deliverables/<hash>/en/
    ├── dossiers/<artículo>.dossier.md     ← dossier legible
    ├── dossiers/<artículo>.dossier.json   ← dossier estructurado (validado con su esquema)
    ├── collection_summary.md              ← resumen de la colección
    └── collection_summary.json
```

### Opciones

| Opción | Efecto |
|---|---|
| `--output <carpeta>` | Copia además los dossiers y el resumen a esa carpeta, que debe no existir o estar vacía. Nunca se sobrescribe nada |
| `--runs-root <carpeta>` | Dónde se crean las ejecuciones (por defecto, `workspace/runs`) |
| `--split-pdfs` | Revisa cada PDF de la raíz de la carpeta como un artículo distinto |

Cada ejecución crea una carpeta nueva, así que repetir la revisión nunca choca con una anterior.

### Códigos de salida

| Código | Significado |
|---|---|
| 0 | Todos los dossiers y el resumen se generaron |
| 1 | La revisión terminó, pero algún dossier no se pudo generar; se indica cuál y por qué |
| 2 | Carpeta no válida, `--output` no vacío o error en la ejecución |

## 7. Ver los resultados en la aplicación web

```powershell
.\.venv\Scripts\python.exe -m src.app_server --project-root workspace\runs\<id_de_ejecución>
```

Abre http://127.0.0.1:8000/.

| Vista | Qué muestra |
|---|---|
| **Panel** | Veredictos, estados de reproducibilidad, alcance máximo alcanzado y motivos por los que no se pudo evaluar |
| **Artículos** | Documentos, conjuntos de datos, recetas de recálculo y huellas de cada artículo |
| **Afirmaciones** | Tabla filtrable por veredicto, categoría, estado y alcance, con búsqueda. La ficha de cada afirmación muestra su texto literal, su ubicación, la evidencia y todas las comprobaciones |
| **Revisión** (botón en cada artículo) | Visor del **PDF original**: al seleccionar una afirmación, salta a su página. Al lado, el **diagnóstico de extracción** por documento y el **panel de veredictos**, separado en Verified / Contradicted / Cannot be assessed y siempre con su alcance |
| **Dossiers** | Lectura de los dossiers y del resumen de la colección |
| **Nuevo análisis** | Subida de 1 a 5 artículos (PDF obligatorio; suplementos, datos y código opcionales; máximo 40 archivos y 100 MB). Cada análisis se procesa en una carpeta aislada, con el mismo flujo, y el PDF se puede leer mientras tanto |
| **Preferencias** | Interfaz en español o inglés y tema claro u oscuro. Los textos de los artículos y los dossiers se muestran siempre en su idioma original |

| Opción de `app_server` | Efecto |
|---|---|
| `--project-root <carpeta>` | Carpeta cuyos resultados se muestran. Por defecto, la del repositorio |
| `--host`, `--port` | Dirección (por defecto `127.0.0.1:8000`) |
| `--workspace <carpeta>` | Dónde se guardan los análisis subidos (por defecto `workspace/analyses`) |
| `--no-uploads` | Desactiva «Nuevo análisis» |

Comportamiento sin resultados:
- **En un clon recién descargado,** la aplicación arranca vacía y explica cómo obtener resultados. «Nuevo análisis» funciona desde el primer momento.
- **Si la carpeta tiene resultados ambiguos u obsoletos,** la aplicación no arranca y explica la causa, en lugar de mostrar datos dudosos.

El servidor escucha solo en `127.0.0.1` y no tiene autenticación: está pensado para uso local.

## 8. Cómo interpretar los resultados

### Veredictos

| Veredicto | Significado |
|---|---|
| `Verified` | La afirmación coincide con la evidencia disponible **dentro del alcance indicado** |
| `Contradicted` | La evidencia disponible contradice la afirmación |
| `Cannot be assessed` | No hay evidencia suficiente para juzgar. **No significa «falso»**; el motivo siempre se indica |

### Alcance de una comprobación

Un `Verified` siempre lleva su alcance:

| Alcance | Significado |
|---|---|
| `published_report_consistency_verification` | Coherencia con valores publicados por los autores. No se reanalizan datos |
| `author_processed_data_verification` | Comparación con datos ya procesados por los autores |
| `independent_raw_data_verification` | Comparación con datos brutos |
| `internal_arithmetic_consistency` | Solo coherencia aritmética interna |
| `unverified` | No se pudo ejecutar ninguna comprobación |

### Reproducibilidad

| Estado | Significado |
|---|---|
| `REPRODUCED` | Las cuatro dimensiones (computacional, estadística, datos y metodológica) se reprodujeron |
| `PARTIALLY_REPRODUCED` | Pasaron comprobaciones de alcance limitado. **No** es una reproducción completa |
| `NOT_REPRODUCED` | El recálculo no coincide con lo publicado |
| `NOT_ASSESSABLE` | No había datos o receta para recalcular. No es evidencia en contra |

## 9. Resultados en la colección inicial

| | Valor |
|---|---|
| Artículos / documentos / referencias a conjuntos de datos | 5 / 36 / 53 |
| Afirmaciones extraídas | 303 |
| `Verified` / `Contradicted` / `Cannot be assessed` | 4 / 0 / 299 |
| `PARTIALLY_REPRODUCED` / `NOT_ASSESSABLE` / `REPRODUCED` | 15 / 288 / 0 |
| Tiempo total con un solo comando | 31–32 s (≈ 6,3 s por artículo) |
| Coste en servicios externos | 0 |

`Cannot be assessed` es el estado mayoritario porque los artículos casi nunca aportan los datos subyacentes. El sistema lo declara en lugar de suponer.

Detalles de versiones, tiempos y costes: [docs/RUN_DETAILS.md](docs/RUN_DETAILS.md).

## 10. Pruebas

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

| Escenario | Resultado comprobado |
|---|---|
| Clon limpio, sin la colección ni resultados | **295 superadas, 44 omitidas, 0 fallidas** (≈ 35 s) |
| Proyecto completo, con la colección y los resultados oficiales | **396 superadas, 0 omitidas, 0 fallidas** (≈ 2,5 min) |

Las pruebas que necesitan la colección inicial o resultados ya generados **se omiten de forma explícita** cuando faltan, y el motivo aparece con `-rs`. Por ejemplo: «CORPUS: requires the hackathon starter papers in Data/AI_Robotix_Hackathon_Papers». Si la colección está presente pero incompleta, esas pruebas fallan en lugar de omitirse.

Para ejecutar también esas pruebas, copia la colección en `Data/AI_Robotix_Hackathon_Papers/` y genera los resultados en la raíz del repositorio **una sola vez**:

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from src.analysis_jobs import run_existing_pipeline; run_existing_pipeline(Path('.').resolve(), print)"
```

(Para revisar artículos usa siempre `src.run_review`, que crea una carpeta nueva en cada ejecución. El comando anterior escribe en la raíz del repositorio y no debe repetirse sobre resultados ya existentes: ver [KF-2](docs/FAILURE_CASE.md#2-kf-2-hash-no-reproducible-entre-procesos).)

## 11. API

Todas las rutas son `GET`, salvo la subida de análisis. Cualquier otro método devuelve `405`.

| Ruta | Contenido |
|---|---|
| `/api/health`, `/api/meta` | Estado, ejecución vigente y vocabulario de estados |
| `/api/papers` | Lista de artículos |
| `/api/papers/{id}` | Detalle de un artículo |
| `/api/papers/{id}/claims` | Afirmaciones; filtros `status`, `scope`, `verdict`, `category` |
| `/api/papers/{id}/claims/{ref}` | Detalle de una afirmación |
| `/api/papers/{id}/datasets` | Conjuntos de datos indexados |
| `/api/review/{id}` | Afirmaciones agrupadas por veredicto, con alcance, evidencia y enlace a su página |
| `/api/diagnostics/{id}` | Diagnóstico de extracción por documento |
| `/api/pdf/{id}/{archivo}` | PDF original. Solo se sirven los PDF inventariados del artículo; cualquier otra ruta se rechaza |
| `/api/dossiers[/{ruta}]` | Dossiers y resumen de la colección (`.md`, `.json`) |
| `POST /api/analyses` | Subida *multipart* desde la propia aplicación |
| `/api/analyses[/{id}]` | Lista y estado de los análisis subidos |
| `/api/analyses/{id}/…` | Las mismas rutas sobre un análisis subido |

Ejemplo: `curl http://127.0.0.1:8000/api/review/01_Meigs_2008_Type_2_Diabetes`.

## 12. Estructura del repositorio

```
src/                código del sistema (lectura, extracción, verificación, reproducibilidad, dossiers, API y servidor)
  run_review.py     revisión de cualquier carpeta con un solo comando
  app_server.py     aplicación web
frontend/           interfaz web (HTML, CSS y JavaScript sin dependencias externas)
config/             perfiles de los conjuntos de datos conocidos
docs/               documento del proyecto, caso de fallo, detalles de ejecución y especificación de dossiers
tests/              pruebas (pytest)
requirements.txt    dependencias
```

No se incluyen en el repositorio, porque se aportan o se generan localmente:
- los artículos (`Data/`);
- los resultados (`outputs/`, `deliverables/`);
- las ejecuciones (`workspace/`).

## 13. Documentación

| Documento | Contenido |
|---|---|
| [docs/PROJECT.md](docs/PROJECT.md) | **Documento del proyecto:** cómo lee cada artículo, cómo contrasta las afirmaciones con datos, tablas, figuras y código, cómo escribe cada dossier, decisiones de diseño y límites |
| [docs/FAILURE_CASE.md](docs/FAILURE_CASE.md) | **Caso de fallo documentado:** una afirmación cuantitativa que el sistema omite, por qué ocurre y cómo reproducirlo |
| [docs/RUN_DETAILS.md](docs/RUN_DETAILS.md) | **Detalles de ejecución:** versiones, modelos, proveedores, tiempos y costes |
| [docs/dossier/DOSSIER_SPEC.md](docs/dossier/DOSSIER_SPEC.md) | Especificación completa del dossier y del resumen de la colección |

## 14. Limitaciones conocidas

- **Extracción.** Las reglas son léxicas y en inglés. Algunas frases cuantitativas se omiten sin dejar rastro ([caso de fallo](docs/FAILURE_CASE.md)), y en documentos en otros idiomas la extracción puede ser nula. La aplicación lo advierte en esos casos.
- **Sin OCR.** Un PDF escaneado sin capa de texto no aporta afirmaciones.
- **El código no se ejecuta.** Por seguridad, se informa de su presencia, pero no se comprueba que reproduzca los resultados.
- **Reproducibilidad.** El recálculo independiente depende de recetas para conjuntos de datos concretos (hoy, Meigs 2008 y Strittmatter 1993). Un artículo nuevo recibe extracción, verificación y dossier, pero su reproducibilidad queda `NOT_ASSESSABLE`.
- **Recomendación.** Es una categoría técnica (`CLARIFICATION_REQUESTED`, `ADDITIONAL_MATERIALS_REQUESTED` o `NOT_DETERMINABLE`) y no se traduce automáticamente a una decisión editorial. La razón se explica en el [documento del proyecto](docs/PROJECT.md#82-recomendación).
- **Entre artículos.** No se evalúan concordancias ni contradicciones científicas entre estudios distintos; sí se detectan los datos compartidos.
- **Plataforma.** Solo se ha probado con Python 3.15.2 en Windows 11.

## Licencia

El repositorio no incluye un archivo de licencia. Los artículos y datos de la colección pertenecen a sus autores y editoriales y no se distribuyen aquí.
