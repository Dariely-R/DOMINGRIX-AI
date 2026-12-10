# Documento del proyecto: cómo funciona DOMINGRIX AI

Este documento explica qué hace el sistema, cómo lo hace y qué pueden y no pueden afirmar sus resultados. Describe el sistema tal como está implementado en `src/`. Las cifras proceden de la ejecución oficial de la colección inicial (índice `run_index.0eea8c2502bf9424.json`, esquema 1.1.0), salvo que se indique otra cosa.

## Índice

1. [Objetivo](#1-objetivo)
2. [Principios de diseño](#2-principios-de-diseño)
3. [Visión general del flujo](#3-visión-general-del-flujo)
4. [Cómo lee cada artículo](#4-cómo-lee-cada-artículo)
5. [Cómo extrae las afirmaciones](#5-cómo-extrae-las-afirmaciones)
6. [Cómo contrasta las afirmaciones con datos, tablas, figuras y código](#6-cómo-contrasta-las-afirmaciones-con-datos-tablas-figuras-y-código)
7. [Cómo recalcula los resultados (reproducibilidad)](#7-cómo-recalcula-los-resultados-reproducibilidad)
8. [Cómo escribe cada dossier y el resumen de la colección](#8-cómo-escribe-cada-dossier-y-el-resumen-de-la-colección)
9. [Trazabilidad e integridad](#9-trazabilidad-e-integridad)
10. [Aplicación web](#10-aplicación-web)
11. [Resultados en la colección inicial](#11-resultados-en-la-colección-inicial)
12. [Garantías comprobadas por pruebas](#12-garantías-comprobadas-por-pruebas)
13. [Límites científicos](#13-límites-científicos)

---

## 1. Objetivo

Antes de publicarse, un artículo científico lo revisan pocas personas, que rara vez tienen tiempo de rehacer los cálculos o comprobar cada cifra. DOMINGRIX AI revisa cada afirmación del artículo frente al material disponible (texto, tablas, suplementos, datos y código) y documenta su trabajo:

- **qué** afirma el artículo, citado literalmente;
- **con qué** se comprobó y **hasta dónde** llega esa comprobación;
- **dónde** está cada evidencia: archivo, página, sección, tabla, figura o fila;
- **qué no** se pudo comprobar y por qué.

## 2. Principios de diseño

1. **Determinista y local.** Con las mismas entradas, el resultado es el mismo. Todo se ejecuta en la máquina del usuario: no hay conexión a servicios externos ni costes por uso.
2. **Nada sin fuente.** Cada afirmación es un fragmento literal del documento, con su ubicación exacta y la huella SHA-256 del archivo de origen. El sistema no redacta afirmaciones propias.
3. **Conservador ante la duda.** Si la evidencia no basta, el veredicto es `Cannot be assessed`, con el motivo. Nunca se elige un veredicto favorable por defecto.
4. **Responsabilidades separadas.**
   - La extracción no juzga.
   - La verificación no recalcula análisis.
   - La reproducibilidad usa los veredictos solo como contexto, nunca como evidencia.
   - La procedencia (las huellas de los archivos) se informa aparte, porque prueba el origen de los datos, no la ciencia.
5. **Seguro.** El código que acompaña a un artículo se inventaría, pero **nunca se ejecuta**. Los archivos de entrada nunca se modifican.
6. **Auditable.** Cada resultado intermedio se guarda como JSON canónico con su propia huella. Si cambia el código o una entrada, el resultado se detecta como obsoleto y se rechaza.

## 3. Visión general del flujo

```
carpeta de artículos ──► python -m src.run_review <carpeta>
                              │  (copia aislada en workspace/runs/<id>/; la carpeta original no se toca)
                              ▼
  1. Inventario ──────────► qué archivos hay y qué papel tiene cada uno
  2. Lectura ─────────────► texto por página (PDF), filas (CSV/XLSX/XLS/RDA), documentación
  3. Extracción ──────────► afirmaciones literales con ubicación exacta (heuristic_v1)
  4. Verificación ────────► veredicto por afirmación: Verified / Contradicted / Cannot be assessed
  5. Persistencia ────────► resultados JSON con huella y control de obsolescencia
  6. Reproducibilidad ────► recálculo independiente cuando hay datos y receta
  7. Dossiers ────────────► un dossier por artículo (JSON + Markdown) + resumen de la colección
                              ▼
                     aplicación web local (visor de PDF, diagnóstico, veredictos, dossiers)
```

| Paso | Módulo |
|---|---|
| Orquestación de una revisión completa | `src/run_review.py` y `src/analysis_jobs.py` |
| Inventario | `src/document_inventory.py` |
| Lectura | `src/document_reader.py` |
| Extracción | `src/claim_extractor.py` |
| Verificación | `src/evidence_verifier.py` |
| Persistencia | `src/artifact_store.py` |
| Reproducibilidad | `src/reproducibility_engine.py`, `src/reproduction_recipes.py`, `src/reproduction_kernels.py`, `src/tolerance_policy.py` |
| Resultados y API | `src/results_repository.py`, `src/api_server.py` |
| Aplicación web | `src/app_server.py`, `src/review_service.py`, `frontend/` |
| Dossiers | `src/dossier_builder.py`, `src/dossier_rules.py`, `src/dossier_citations.py`, `src/dossier_render.py`, `src/collection_summary.py` |

Cada revisión se ejecuta en su propia carpeta, así que dos revisiones nunca se mezclan. La capa de persistencia rechaza cualquier escritura fuera de esa carpeta, y los dossiers nunca sobrescriben un archivo existente con contenido distinto.

## 4. Cómo lee cada artículo

### 4.1 Inventario

Cada subcarpeta es un artículo. El inventario asigna a cada archivo un formato y un papel:

| Papel | Cuándo se asigna |
|---|---|
| `main_document` | PDF en la raíz de la carpeta del artículo (por ejemplo `paper.pdf` o `article.pdf`) |
| `supplement` | Archivo dentro de `supplements/` o con «supplement» en el nombre |
| `correction` | Nombre con «correction», «erratum», «corrigendum» o «retraction» |
| `data` | CSV, XLSX, XLS, RDA |
| `documentation` | Markdown, `.Rd`, `DESCRIPTION` |
| `unknown` | Cualquier otro formato. El código (`.py`, `.R`, `.ipynb`…) entra aquí: se inventaría, pero no se ejecuta |

El inventario también registra los archivos vacíos, ilegibles o con extensión no reconocida, y los archivos generales de la colección (por ejemplo, `sources.csv`).

### 4.2 Lectura

`document_reader` abre cada archivo en modo de solo lectura:

- **PDF:** texto por página con `pypdf`, conservando el número de página. **No hace OCR**: un PDF escaneado sin capa de texto no aporta afirmaciones, y el diagnóstico lo muestra.
- **Tablas** (CSV, XLSX, XLS, RDA): se leen fila a fila y con límites de memoria. Cada fila conserva su número, para poder citarla.
- **Documentación** (Markdown, Rd): se lee como texto.
- **Archivos dañados:** se registran con un estado de lectura (`corrupted_file`, `unsupported_format`…) en lugar de detener la revisión.

## 5. Cómo extrae las afirmaciones

El extractor predeterminado es `heuristic_v1`, basado en reglas:

1. Divide el texto en frases y descarta lo que no es contenido científico:
   - frases demasiado cortas o largas;
   - texto editorial;
   - cabeceras de afiliación;
   - ruido de OCR;
   - tablas aplanadas.
2. Detecta la sección de cada frase: resumen, métodos, resultados, discusión, pies de figura o de tabla, etc.
3. Busca señales de seis categorías: `primary_finding`, `secondary_finding`, `methodological_claim`, `limitation`, `hypothesis` e `interpretation`.
4. Reconoce métricas: porcentajes, valores P, intervalos de confianza, OR/HR, tamaños muestrales y estadísticos z.
5. Puntúa cada categoría. Emite la afirmación solo si supera el umbral de 0,45.
6. Aplica una regla de precedencia: una interpretación o hipótesis nunca se convierte en un hallazgo empírico.
7. Las filas de tablas resumen pequeñas también pueden generar afirmaciones; los conjuntos de datos grandes se indexan como referencias.

Cada afirmación guarda:
- el **texto literal**;
- el archivo, la página, la sección y las posiciones de carácter (inicio y fin);
- la tabla o figura citada, si la hay;
- la huella SHA-256 del archivo de origen.

La afirmación tiene un identificador estable: dos ejecuciones sobre el mismo archivo producen el mismo identificador.

**Límite conocido:** una frase cuantitativa redactada sin los verbos o formatos de métrica que el extractor reconoce se omite sin dejar rastro. Está documentado con detalle en [FAILURE_CASE.md](FAILURE_CASE.md).

## 6. Cómo contrasta las afirmaciones con datos, tablas, figuras y código

La verificación (`deterministic_v1`) asigna a cada afirmación uno de tres veredictos:

| Veredicto | Significado |
|---|---|
| `Verified` | La afirmación coincide con la evidencia disponible **dentro del alcance indicado** |
| `Contradicted` | La evidencia disponible contradice la afirmación |
| `Cannot be assessed` | No hay evidencia suficiente. Se registra siempre el motivo (`assessment_gap_reason`) |

### 6.1 Qué se comprueba

- **Descomposición.** Una afirmación compuesta se divide en unidades atómicas, cada una con sus valores. Una cifra sin comprobar no puede quedar oculta dentro de una afirmación marcada como `Verified`.
- **Comprobaciones explícitas,** cada una con su fórmula o regla, el valor observado y si superó la prueba:
  - coincidencia exacta de valores con una tabla de datos;
  - sumas de estratos;
  - consistencia de un efecto nulo con su valor P;
  - corrección por comparaciones múltiples (Bonferroni);
  - suma de probabilidades;
  - recuentos y porcentajes;
  - frecuencias por grupo y tamaños muestrales.
- **Tablas y figuras.** Cuando el artículo aporta los datos de una tabla o figura (por ejemplo, `table_3_model_discrimination.csv`), los valores citados en el texto se comparan con esas filas, que quedan citadas con su número.
- **Suplementos y correcciones.** Se leen con el mismo proceso que el texto principal. Una fe de erratas se identifica como tal.
- **Código.** Se inventaría y se informa en el dossier («código disponible, no ejecutado»), con las menciones a su disponibilidad localizadas en el texto. **No se ejecuta**, por seguridad, así que nunca se presenta como verificado.

### 6.2 Alcance de cada verificación

Un `Verified` lleva siempre su **alcance**, porque no todas las comprobaciones valen lo mismo:

| Alcance | Qué significa |
|---|---|
| `published_report_consistency_verification` | Coherencia con valores publicados por los autores (tablas o figuras transcritas). No se reanalizan datos |
| `author_processed_data_verification` | Comparación con datos ya procesados por los autores. No se reanalizan datos brutos |
| `independent_raw_data_verification` | Comparación con datos brutos a nivel de observación |
| `internal_arithmetic_consistency` | Solo coherencia aritmética interna de las cifras del artículo |
| `unverified` | No se pudo ejecutar ninguna comprobación |

### 6.3 Reglas de prudencia

- La repetición de una cifra en otra parte del propio texto **nunca** verifica una afirmación empírica.
- Un cálculo que discrepa sin demostrar que la afirmación sea falsa se resuelve como `Cannot be assessed` (`inconsistent_unexplained`), no como `Contradicted`.
- Los perfiles de datos de `config/starter_dataset_profiles.json` solo se aplican si coinciden el identificador del artículo **y** la huella del archivo. Un archivo modificado deja de recibir perfil.

## 7. Cómo recalcula los resultados (reproducibilidad)

Cuando hay datos suficientes, el motor de reproducibilidad recalcula de forma independiente los valores publicados:

- **Recetas declarativas.** Una receta indica qué valores se recalculan, de qué archivo y con qué cálculo. Los valores «publicados» se leen del texto literal de la afirmación, nunca se teclean a mano. Hay 5 recetas para la colección inicial: 2 para Meigs 2008 y 3 para Strittmatter 1993.
- **Tolerancias explícitas:** exacta, absoluta o relativa (`src/tolerance_policy.py`).
- **Escala de alcance:** transcripción → consistencia interna → recálculo desde recuentos → reproducción del análisis original.
- **Cuatro dimensiones por afirmación:** computacional, estadística, datos y metodológica.
- **Reglas conservadoras:**
  - una afirmación solo es `REPRODUCED` si lo son sus cuatro dimensiones;
  - `PARTIALLY_REPRODUCED` significa que pasaron comprobaciones de alcance limitado, **no** que se haya reproducido la ciencia;
  - sin receta ni datos, el estado es `NOT_ASSESSABLE`, que no es evidencia en contra.
- **Control de determinismo:** cada informe se construye dos veces y solo se guarda si ambas versiones son idénticas.

## 8. Cómo escribe cada dossier y el resumen de la colección

Cada frase del dossier es una de dos cosas:
- una **plantilla** con identificador fijo, rellenada con valores de los resultados;
- un **texto literal** de los resultados, con su campo de origen.

No hay redacción libre. Así, todo lo que dice el dossier se puede rastrear hasta un dato.

### 8.1 Correspondencia con el dossier pedido

| Sección pedida | Sección del dossier | Contenido |
|---|---|---|
| Resumen (≤ 150 palabras) | **1. Summary** | Resumen de la revisión: documentos, afirmaciones, veredictos, reproducibilidad y recomendación, con el recuento de palabras. Describe la evaluación, no el contenido científico |
| Afirmaciones principales, numeradas | **2. Principal claims** | C1, C2…, cada una con su texto literal y su cita |
| Comprobación de la evidencia | **3. Evidence and verdict per principal claim** y **11. All claims** | Veredicto, alcance, razonamiento literal, evidencia citada y estado de reproducibilidad |
| Comprobación de datos y código | **4. Data check** y **5. Code check** | Datos aportados, comprobaciones ejecutadas, procedencia de los archivos; código disponible y no ejecutado |
| Problemas de reporte, separados de la información ausente | **7. Reporting problems** y **6. Information gaps** | Discrepancias documentadas, separadas de lo que falta para poder comprobar |
| Preguntas a los autores | **9. Questions to the authors** | Preguntas ligadas a cada laguna o discrepancia |
| Recomendación con nivel de confianza | **10. Technical recommendation** | Categoría técnica y su justificación, con la confianza de los veredictos en que se apoya (§8.2) |
| (trazabilidad) | **12. Citations** | Cada cita: archivo, página, posiciones de carácter o fila, y huella SHA-256 |
| (límites) | **13. Limitations** | Qué no cubre la revisión |

### 8.2 Recomendación

La recomendación es una **categoría técnica** derivada solo de las comprobaciones documentadas:

| Categoría | Cuándo |
|---|---|
| `CLARIFICATION_REQUESTED` | Hay al menos una discrepancia documentada |
| `ADDITIONAL_MATERIALS_REQUESTED` | Alguna afirmación principal no se pudo verificar porque faltan datos o materiales |
| `NOT_DETERMINABLE` | Las comprobaciones no permiten orientar una petición concreta |

Va acompañada de su justificación y de la confianza de los veredictos en que se apoya.

**Decisión de diseño:** las categorías no se traducen automáticamente a «Accept / Minor revision / Major revision / Reject». Una decisión editorial depende de criterios que el sistema no evalúa (relevancia, novedad, calidad del diseño), y presentar una regla automática como decisión editorial transmitiría más certeza de la que la evidencia permite. La especificación completa está en [dossier/DOSSIER_SPEC.md](dossier/DOSSIER_SPEC.md).

### 8.3 Resumen de la colección

Tras los dossiers, `collection_summary` resume la colección:
- **artículos**, con sus recuentos;
- **hallazgos concordantes y contradicciones entre artículos:** se marcan `NOT_ASSESSED`, porque el sistema no compara el contenido científico de estudios distintos;
- **datos compartidos:** archivos idénticos usados en varios artículos, detectados por su huella;
- **evidencia adicional necesaria:** agregada a partir de las lagunas de cada dossier;
- **límites generales.**

Cada dossier se guarda en JSON (validado contra su esquema) y en Markdown, renderizado a partir del JSON.

## 9. Trazabilidad e integridad

- **Citas comprobadas contra el original.** Antes de escribir un dossier, cada cita se valida frente al archivo original: el archivo existe, su huella coincide, la página existe y el fragmento aparece en esas posiciones (o la fila existe en la tabla). Si una cita no se puede validar, ese dossier no se escribe y se informa del error.
- **Huellas en cadena.** Cada resultado registra las huellas de sus entradas y del código que lo produjo. La aplicación verifica esa cadena al cargar.
- **Sin sobrescritura.** Los dossiers se escriben en una carpeta propia de la ejecución y nunca reemplazan un archivo con contenido distinto.
- **Aislamiento.** Cada revisión, de la línea de comandos o de la aplicación, se ejecuta en una carpeta nueva.

## 10. Aplicación web

`python -m src.app_server` sirve una aplicación local, en `127.0.0.1` y sin autenticación:

- **Panel:** veredictos, estados de reproducibilidad, alcance máximo y motivos de `Cannot be assessed`.
- **Artículos:** documentos, conjuntos de datos, recetas y huellas.
- **Afirmaciones:** tabla filtrable por veredicto, categoría, estado y alcance, con búsqueda. La ficha de cada afirmación muestra el texto literal, su ubicación, la evidencia y todas las comprobaciones.
- **Revisión científica:**
  - visor del **PDF original** en solo lectura;
  - al seleccionar una afirmación, el visor salta a su página;
  - **diagnóstico de extracción** por documento: estado de lectura, páginas, caracteres, secciones, afirmaciones, candidatos rechazados y advertencias;
  - **panel de veredictos** separado en Verified / Contradicted / Cannot be assessed, siempre con el alcance de la comprobación.

  Solo se sirven PDF inventariados del artículo; cualquier otra ruta se rechaza.
- **Dossiers:** lectura de los dossiers generados.
- **Nuevo análisis:** subida de 1 a 5 artículos (PDF obligatorio; suplementos, datos y código opcionales). Cada análisis se procesa en una carpeta aislada con el mismo flujo, y el PDF se puede leer mientras tanto.
- **Preferencias:** interfaz en español o inglés y tema claro u oscuro. Los textos de los artículos y los dossiers se muestran siempre en su idioma original.

## 11. Resultados en la colección inicial

| | Valor |
|---|---|
| Artículos / documentos / referencias a conjuntos de datos | 5 / 36 / 53 |
| Afirmaciones extraídas | 303 |
| `Verified` / `Contradicted` / `Cannot be assessed` | 4 / 0 / 299 |
| `PARTIALLY_REPRODUCED` / `NOT_ASSESSABLE` / `REPRODUCED` | 15 / 288 / 0 |

- **Los 4 `Verified`:**
  - tienen evidencia directa de una fuente independiente;
  - su alcance es la coherencia con lo publicado en 3 casos y los datos procesados por los autores en 1;
  - ninguno se apoya en datos brutos.
- **Motivos más frecuentes de `Cannot be assessed`:**
  - faltan los datos subyacentes: 172;
  - afirmación compuesta parcialmente inverificable: 30;
  - solo se repite en el propio texto: 30.
- **Máximo alcance de reproducibilidad alcanzado:**
  - recálculo desde recuentos: 9 afirmaciones;
  - consistencia interna: 6;
  - transcripción: 1;
  - ninguno: 287.
- **Coincidencia con la ejecución oficial:** ejecutar `python -m src.run_review` sobre el ZIP oficial de la colección produce las mismas 303 afirmaciones y los mismos veredictos que la ejecución oficial.

## 12. Garantías comprobadas por pruebas

La suite de pruebas (`pytest`) cubre, entre otras cosas:
- la fundamentación literal y la procedencia de cada afirmación;
- las reglas de los veredictos y la separación entre consistencia interna y evidencia independiente;
- las huellas, la obsolescencia y la contención de rutas de los resultados;
- el determinismo y las reglas de clasificación de la reproducibilidad;
- la validez de los dossiers frente a sus esquemas y la validación de cada cita contra el original;
- la API de solo lectura (cualquier escritura devuelve `405`, salvo la subida de análisis);
- el aislamiento de los análisis subidos y de las revisiones por línea de comandos;
- el visor de PDF (solo archivos autorizados, rechazo de rutas manipuladas), la navegación a páginas, el diagnóstico con y sin afirmaciones y la agrupación de veredictos con su alcance;
- la revisión con un solo comando sobre carpetas con nombres con espacios, PDF dañados, código y estructuras distintas de la colección inicial.

## 13. Límites científicos

1. **Exhaustividad de la extracción no medida.** Los patrones son léxicos y en inglés. Algunas frases cuantitativas se omiten en silencio ([FAILURE_CASE.md](FAILURE_CASE.md)). No se ha evaluado con PDF escaneados ni con textos en otros idiomas, donde la extracción puede ser nula.
2. **`Cannot be assessed` no significa «falso».** Significa que el material disponible no basta para juzgar. Es el estado mayoritario porque casi nunca se aportan los datos subyacentes.
3. **`Verified` tiene un alcance concreto.** Hasta ahora significa coherencia con lo publicado o con datos procesados por los autores, nunca reanálisis de datos brutos.
4. **`PARTIALLY_REPRODUCED` no es una reproducción.** Ninguna afirmación alcanzó `REPRODUCED` y ningún análisis original se volvió a ejecutar.
5. **La reproducibilidad depende de recetas** para conjuntos de datos concretos. Un artículo nuevo sin receta queda `NOT_ASSESSABLE` en reproducibilidad, aunque sí recibe extracción, verificación y dossier.
6. **El código no se ejecuta.** Se informa de su presencia, pero no se comprueba que reproduzca los resultados.
7. **La procedencia prueba el origen, no la ciencia.** Que la huella de un archivo coincida dice de dónde vienen los datos, no que la afirmación sea correcta.
8. **Sin análisis semántico entre artículos.** No se evalúan concordancias ni contradicciones entre estudios.
