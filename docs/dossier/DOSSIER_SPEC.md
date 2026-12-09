# Especificación de dossiers y resumen de colección (G3)

**Versión de la especificación:** 1.0.0, revisión 3 (precisiones de P3/P4; ver §14) · **Estado:** P3 y P4 **implementados**, pendientes de auditoría. Decisiones de implementación en §16.
**Para:** el equipo que implementará P3 y P4, y como documentación de método.
**Esquemas:** [dossier.schema.json](dossier.schema.json) · [collection_summary.schema.json](collection_summary.schema.json).

---

## 1. Principios

1. **Solo lo que existe en los artefactos.** Cada frase de un dossier es una de dos cosas:
   - un **texto de plantilla** con identificador fijo (§9), rellenado con valores de los artefactos;
   - un **texto literal** de un artefacto, con la ruta de su campo de origen o con una cita verificada.

   No hay texto libre generado ni modelos de lenguaje.
2. **Fuente única.** Se genera primero el **JSON**; el **Markdown** se obtiene solo a partir del JSON e incluye su `content_hash`.
3. **Entradas de solo lectura:**
   - artefactos vigentes de las Fases 4–6 (vía `ResultsRepository`);
   - `outputs/document_inventory.json`;
   - `sources.csv`;
   - los documentos originales, para validar las citas.

   No se regenera nada.
4. **Determinismo.** Con las mismas entradas, los bytes son idénticos:
   - listas ordenadas por clave estable;
   - sin marcas de tiempo dentro del contenido con hash;
   - `generated_at` solo aparece fuera del hash.
5. **Conservadurismo.** Si no hay información suficiente, se dice explícitamente. Nunca se rellena.
6. **Idioma.** **Inglés por defecto**; español opcional (`language: "es"`). Las reglas están en la decisión D1 (§11).
7. **Clasificación solo por códigos.** Los vacíos y problemas se clasifican **exclusivamente** por códigos estructurados de los artefactos. Los textos libres se adjuntan literalmente y **nunca se analizan** para decidir su grupo.

## 2. Artefactos y versiones

| Artefacto | `artifact_type` | `schema_version` | Archivo |
|---|---|---|---|
| Dossier por artículo | `domingrix_paper_dossier` | `1.0.0` | `<salida>/dossiers/<paper_id>.dossier.json` y `.md` |
| Resumen de colección | `domingrix_collection_summary` | `1.0.0` | `<salida>/collection_summary.json` y `.md` |

**Versionado semántico:**
- **MAJOR:** se elimina o renombra un campo, o cambia su significado.
- **MINOR:** se añade un campo opcional o un valor nuevo a un enumerado.
- **PATCH:** cambios de redacción de plantillas que no alteran su significado.

El campo `rules_version` registra la versión de esta especificación con la que se generó cada artefacto.

**Sobre común** (igual en ambos artefactos):

| Campo | Contenido |
|---|---|
| `artifact_type`, `schema_version`, `rules_version`, `language` | Identificación del artefacto e idioma de las plantillas (`en` o `es`) |
| `generator` | Motor y sha256 de los módulos que generan el dossier |
| `inputs` | Ruta y hash del run_index; `content_hash` de los artefactos de las Fases 4, 5 y 6 por artículo; sha256 del inventario y de `sources.csv` |
| `content_hash` | SHA-256 del JSON canónico (mismo serializador que `artifact_store`), sin el propio `content_hash` |
| `payload` | Contenido (§3 o §6) |

## 3. Estructura del dossier por artículo

| # | Sección (`payload.*`) | Contenido | Origen |
|---|---|---|---|
| 0 | `paper` | `paper_id`, título (derivado del nombre de la carpeta, **sin** metadatos bibliográficos), documentos y conjuntos de datos | Fase 7 e inventario |
| 1 | `summary` | Resumen de **≤ 150 palabras** (§3.1) | Plantillas `SUM-*` |
| 2 | `principal_claims` | Afirmaciones principales **numeradas** C1…Cn (§3.2) | Fase 4 |
| 3 | `claim_assessments` | Evidencia y veredicto de cada afirmación principal (§3.3) | Fases 5 y 6 |
| 4 | `data_check` | Verificación de datos (§3.4) | Inventario, `sources.csv`, Fases 5 y 6 |
| 5 | `code_check` | Estado del código (§3.5) | Inventario y documentos |
| 6 | `information_gaps` | Vacíos de información (§4) | Fases 5 y 6 |
| 7 | `reporting_problems` | Problemas de reporte (§4) | Fases 5 y 6 |
| 8 | `scope_and_pipeline_notes` | Claims fuera de alcance y limitaciones del pipeline (§4) | Fases 4 y 5 |
| 8b | `unclassified_phase6_notes` | Checks `NOT_ASSESSABLE` de la Fase 6 con su explicación literal, **sin clasificar** (§4) | Fase 6 |
| 9 | `author_questions` | Preguntas neutrales, como máximo 10 (§5.1) | Derivadas de los bloques 6 y 7 |
| 9b | `author_questions_overflow` | Elementos que tendrían pregunta pero superan el máximo; no se omiten en silencio (§5.1) | Derivado |
| 10 | `editorial_recommendation` | Recomendación conservadora y justificada (§5.2) | Reglas `REC-*` |
| 11 | `all_claims` | Anexo con **todos** los claims del artículo, para que nada quede oculto | Fases 4–6 |
| 12 | `citations` | Tabla de citas verificadas (§7), referenciadas como `[Q-0001]` | Documentos originales |
| 13 | `limitations` | Limitaciones fijas del método | Plantillas `LIM-*` |

### 3.1 Resumen (≤ 150 palabras)

- Se compone solo con plantillas `SUM-*` y valores numéricos o enumerados. **No** resume el contenido científico del artículo; resume **la evaluación**.
- El recuento de palabras se hace separando por espacios sobre el texto final. Si pasa de 150, la generación **falla**: no se trunca en silencio.
- Contenido, en este orden:
  1. el identificador del artículo y el número de documentos y conjuntos de datos;
  2. el número de claims y cuántos son principales;
  3. los veredictos de la Fase 5 con su ámbito;
  4. los estados de la Fase 6, con la frase fija «ninguna reproducción completa del análisis original» cuando `original_analysis_reproduced` sea falso en todos;
  5. el tipo de vacío de información más frecuente;
  6. la categoría de recomendación.

Ejemplo de plantilla, en inglés (el idioma de salida es una decisión pendiente, §11):
> `SUM-01` "This dossier assesses {paper_label} ({n_documents} documents, {n_datasets} datasets). {n_claims} claims were extracted; {n_principal} are listed as principal claims."

### 3.2 Afirmaciones principales (numeradas)

La selección es determinista y no usa umbrales de puntuación:
1. Todos los claims `primary_finding`, en orden de documento: documento principal primero, luego página y `char_start`.
2. Si hay menos de 10, se completan con `secondary_finding` en **prosa** del documento principal (secciones `abstract`, `results`, `unsectioned_body`, `discussion` y `conclusions`), en orden de documento.
3. Las filas tabulares y los pies de figura **no** son principales, pero aparecen en `all_claims`.
4. El máximo es 10. Cada principal recibe un número `C1…Cn` y conserva `claim_ref` y `claim_uid`.
5. Si no hay ninguna, la sección dice «No se identificaron afirmaciones principales» (`EMPTY-01`).

Cada afirmación incluye:
- la cita textual exacta, con su `[Q-…]`;
- la categoría de la Fase 4;
- `is_ambiguous` y `uncertainty_reasons` si existen.

### 3.3 Evidencia y veredicto por afirmación

| Bloque | Contenido y reglas |
|---|---|
| **Verificación (Fase 5)** | Siempre se muestran juntos `verdict` y `verification_scope`. «Verified» se redacta como «verificada frente a {ámbito}», nunca como «verdadera» ni «correcta». Se incluyen `evidence_strength`, `independence`, `reasoning_summary` (literal) y la evidencia con sus citas `[Q-…]`. La confianza se etiqueta como **«confianza del veredicto de la Fase 5»**, porque se refiere al veredicto y no a la veracidad del claim. |
| **Reproducibilidad (Fase 6)** | `status` con su etiqueta fija (§8), el bloque completo `assessment_scope` (`executed_scopes`, `highest_executed_scope`, `not_assessable_scopes`, `original_analysis_reproduced` y `notice` literal) y las dimensiones. Los checks científicos y los de procedencia van en listas **separadas**. |
| **Limitaciones** | `limitations_and_assumptions` y `unavailable_data` de la Fase 5, y las `limitations` de los checks de la Fase 6, todas literales. |

### 3.4 Verificación de datos (`data_check`)

1. **Materiales de datos aportados:** cada archivo de datos del inventario con formato, tamaño, `material_type` de `sources.csv` y si fue usado como evidencia en la Fase 5, junto con los claims que lo usan.
2. **Comprobaciones científicas sobre los datos (Fase 6):** recuento por categoría (transcripción, consistencia interna, recálculo desde recuentos y análisis original) y por estado.
   - Una dimensión `REPRODUCED` dentro de un claim `NOT_ASSESSABLE` que solo tiene checks de transcripción se presenta como **«Transcription verified»**, igual que en la corrección R1 de la UI.
3. **Procedencia de archivos:** una subsección **propia**, con el texto fijo `PROV-01`: *«Las comprobaciones de procedencia verifican que los archivos coinciden con sus hashes publicados. Verifican el origen de los datos, no la reproducibilidad científica.»* No cuenta para ninguna conclusión.

### 3.5 Estado del código (`code_check`)

| Estado | Condición | Texto |
|---|---|---|
| `CODE_ABSENT` | No hay ningún archivo con extensión de código (`.R`, `.r`, `.Rmd`, `.py`, `.ipynb`, `.m`, `.do`, `.sas`, `.jl`, `.sh`) en la carpeta del artículo | `CODE-01`: «No se aportó código de análisis en los materiales del artículo.» |
| `CODE_AVAILABLE_NOT_EXECUTED` | Hay al menos un archivo de código | `CODE-02`: «Se aportó código ({lista}); **no fue ejecutado** por este sistema.» |
| `CODE_EXECUTED_WITH_RESULTS` | **Reservado.** Este sistema no ejecuta código, así que **nunca se emite** en la versión 1.0.0 | — |

Notas fijas que siempre acompañan al estado:
- **`.rda`/`.RData` son datos** y **`.Rd`/`DESCRIPTION`** son documentación o metadatos de paquete; **no** cuentan como código de análisis. Se listan aparte como «materiales de paquete».
- **Menciones de disponibilidad de código:** las coincidencias de un patrón fijo (`github.com`, `gitlab.com`, `bitbucket.org`, `zenodo.org`, `figshare.com`, `bioconductor.org`, «code is available», «source code») en el texto de los documentos se listan **con su cita verificada** y la nota `CODE-03`: «mencionado; no recuperado ni verificado».

## 4. Clasificación de vacíos y problemas

Cada elemento se asigna a **un único grupo** según su código de origen.

| Grupo (`payload.*`) | Qué es | Códigos de origen |
|---|---|---|
| `information_gaps` | **Información no disponible en los materiales aportados.** No implica error de los autores. | **Solo** los códigos de la Fase 5 en `assessment_gap_reason`: `missing_underlying_data`, `related_table_lacks_required_variables`, `analysis_not_reproducible_from_summary_data`, `compound_claim_partially_unverifiable`. Se adjunta literalmente `unavailable_data` del mismo claim. |
| `reporting_problems` | **Problemas documentados en lo que el artículo reporta.** | Fase 5 `verdict = Contradicted`; cualquier `discrepancy_categories`; Fase 6 `status = NOT_REPRODUCED`. **Nada más.** |
| `scope_and_pipeline_notes` | **Fuera de alcance o limitaciones de este sistema.** No se atribuyen al artículo. | `non_empirical_interpretation_or_hypothesis` (no verificable por naturaleza); `external_literature_reference` (se basa en otra literatura); `prose_repetition_only`; `ambiguous_or_ocr_corrupted_claim`; todos los `uncertainty_reasons` y `uncertainty_flags` (`pdf_token_concatenation_artifact`, `missing_explicit_section_heading`, `competing_category_signals:*`, `tabular_row_without_prose_context`, `mixed_empirical_and_interpretive_clause`). |

**Checks `NOT_ASSESSABLE` de la Fase 6 (decisión D4):** la Fase 6 explica en **texto libre** por qué no se pudo ejecutar un check (por ejemplo, «The test that produced Z = 2.44 is not described…»). Esos textos:
- van a `unclassified_phase6_notes`, **literales** y con `classification: "unclassified"`;
- **no** se clasifican automáticamente como vacíos de información, problemas de reporte ni vacíos científicos;
- **no** generan preguntas a autores **ni** activan ninguna recomendación;
- se muestran con la plantilla `P6N-01`: «Explicación registrada por la evaluación de reproducibilidad (sin clasificar)».

**Reglas:**
- **La ausencia nunca es contradicción.** Un vacío de información **jamás** aparece en `reporting_problems`.
- Con los artefactos actuales, `reporting_problems` estará **vacío** en los 5 artículos (0 `Contradicted`, 0 `NOT_REPRODUCED` y 0 `discrepancy_categories`). Se mostrará `EMPTY-02`: «No se documentaron problemas de reporte en las comprobaciones realizadas.» Esto **no** equivale a afirmar que no los haya.
- **Código no reconocido:** si aparece uno que no está en la tabla, la generación **falla**; nunca se clasifica por defecto.
- **Agregación:** cada elemento se agrupa por `(código, conjunto de datos o check)`, con la lista de claims afectados y el texto literal de su origen.

## 5. Preguntas a autores y recomendación editorial

### 5.1 Preguntas neutrales (`author_questions`)

- Solo se generan desde `information_gaps` y `reporting_problems`, **nunca** desde `scope_and_pipeline_notes`.
- Cada pregunta lleva su plantilla, los claims afectados (C-n o `claim_ref`), el campo de origen y el texto literal que la motiva.
- **Una pregunta por grupo agregado**, con un **máximo de 10 por artículo**. Se ordenan dando prioridad a `reporting_problems`, luego a vacíos que afectan a afirmaciones principales, luego al resto; dentro de cada grupo, por número de claims afectados y `claim_ref`.
- **Nada se omite en silencio (decisión D6):** los elementos que tendrían pregunta pero superan el máximo se registran en `author_questions_overflow` (recuento e identificadores). El dossier lo indica con la plantilla `AQ-OVERFLOW-01`: «{n} vacíos adicionales no tienen pregunta propia por el límite de 10; constan en la sección de vacíos de información». Todos los vacíos siguen listados en sus secciones.
- Tono neutral: «¿Podrían…?», «¿Están disponibles…?». Nunca «faltan», «error» ni «incorrecto».

| Plantilla | Se activa con | Texto (propuesta, en inglés) |
|---|---|---|
| `Q-DATA-01` | `missing_underlying_data` | "Could the authors make available the underlying data supporting {claims} (e.g., {unavailable_data})?" |
| `Q-VARS-01` | `related_table_lacks_required_variables` | "The provided table {dataset} does not include the variables needed to check {claims}. Could the authors provide them?" |
| `Q-ANALYSIS-01` | `analysis_not_reproducible_from_summary_data` | "Could the authors provide the analysis specification or code needed to reproduce {claims} from the reported data?" |
| `Q-COMPOUND-01` | `compound_claim_partially_unverifiable` | "Part of {claim} ({unverified_values}) could not be traced to the provided materials. Could the authors indicate its source?" |
| `Q-DISC-01` | `Contradicted` o `NOT_REPRODUCED` | "The value reported in {claim_citation} differs from {evidence_citation} ({reported} vs {observed}). Could the authors clarify this difference?" |

### 5.2 Recomendación editorial (`editorial_recommendation`)

Las reglas se aplican en orden. **No usan porcentajes ni umbrales**; dependen solo de que existan elementos documentados.

| Orden | Categoría | Condición | Texto base |
|---|---|---|---|
| 1 | `CLARIFICATION_REQUESTED` | Al menos 1 elemento en `reporting_problems` | `REC-01`: «Solicitar a los autores aclaración sobre las discrepancias documentadas antes de cualquier decisión editorial.» |
| 2 | `ADDITIONAL_MATERIALS_REQUESTED` | Ningún problema de reporte, y al menos **una afirmación principal** con un vacío de información | `REC-02`: «Solicitar los materiales indicados (datos, variables o especificación del análisis) para poder verificar las afirmaciones principales {Cn}.» |
| 3 | `NOT_DETERMINABLE` | Ninguna de las anteriores | `REC-03`: «No se puede determinar una recomendación fiable con la evidencia disponible.» |

- **Prohibido:** no existe ninguna categoría positiva («aceptar», «sólido», «fiable», «correcto»). Nunca se deduce una recomendación de proporciones de claims verificados.
- **Justificación obligatoria:** la lista de elementos que activaron la regla, con sus citas `[Q-…]`.
- **`support_basis`, en lugar de una confianza inventada.** Resume en qué tipo de comprobación se apoyan los claims afectados por la justificación. La regla exacta está en §5.2.1.

  Valores permitidos por categoría, iguales en el esquema:

  | Categoría | `support_basis` permitido |
  |---|---|
  | `CLARIFICATION_REQUESTED` | `independent_evidence`, `internal_evidence_only` (una discrepancia siempre se apoya en alguna comprobación) |
  | `ADDITIONAL_MATERIALS_REQUESTED` | `documented_absence`, `internal_evidence_only`, `independent_evidence` |
  | `NOT_DETERMINABLE` | `none`, sin elementos de justificación |

  Junto a él se muestra, sin agregarla, la confianza de veredicto que ya calcularon las Fases 5 y 6 para cada elemento (una entrada por elemento y nivel distinto; nunca una media).
- **Sin equivalencia editorial (decisión D2):** las tres categorías son **resultados técnicos propios** de este sistema. **No** equivalen a «Accept», «Minor revision», «Major revision» ni «Reject», y nunca se convierten automáticamente en ellas. Ningún texto del dossier usa esos términos (regla R-16). El dossier añade la nota fija `REC-NOTE-2`: «Categoría técnica de DOMINGRIX AI; no corresponde a una decisión editorial de revista». Ver §5.2.2.

#### 5.2.1 Cómo se selecciona `support_basis`

Se aplica, en este orden, a los claims afectados por los elementos de `justification_issue_ids` (la unión de sus `claim_uids`):

1. **Nivel de cada claim:**
   - `independent_evidence`: en la Fase 5, `independence = independent_source` o `independently_verified_subclaim_ids` no vacío;
   - `internal_evidence_only`: no cumple lo anterior, pero tiene `internal_consistency_subclaim_ids` no vacío en la Fase 5 **o** algún check **científico** de la Fase 6 con estado `REPRODUCED`, `NOT_REPRODUCED` o `PARTIALLY_REPRODUCED`. Los checks de **procedencia** no cuentan nunca (R-05), y un check `NOT_ASSESSABLE` no es una comprobación ejecutada;
   - `documented_absence`: ninguna de las anteriores.
2. **Nivel de la recomendación:** el **más fuerte** presente entre esos claims, en el orden `independent_evidence` > `internal_evidence_only` > `documented_absence`. Es un descriptor de la base disponible, no una puntuación: no se usan proporciones ni umbrales.
3. **`NOT_DETERMINABLE`:** siempre `none`, sin elementos de justificación.
4. **Comprobación de coherencia:** si el valor calculado no está permitido para la categoría (por ejemplo, `documented_absence` con `CLARIFICATION_REQUESTED`), la generación **falla**. Nunca se corrige el valor para que encaje.

Ejemplo con los artefactos actuales: en Meigs, la justificación incluye un vacío que afecta a CLM-0022, que tiene una subafirmación verificada con fuente independiente en la Fase 5; por eso su `support_basis` es `independent_evidence`, aunque la categoría siga siendo `ADDITIONAL_MATERIALS_REQUESTED`.

#### 5.2.2 Categorías técnicas frente a decisiones editoriales humanas

Las categorías de §5.2 describen **qué comprobaciones automáticas se pudieron hacer y qué falta para completarlas**. No juzgan la calidad, la novedad ni la validez del artículo, ni sustituyen a la revisión por pares:

| Categoría técnica | Qué significa | Qué **no** significa |
|---|---|---|
| `CLARIFICATION_REQUESTED` | Hay al menos una discrepancia documentada por las comprobaciones | No significa «Reject» ni «Major revision»; una discrepancia puede tener una explicación sencilla |
| `ADDITIONAL_MATERIALS_REQUESTED` | Alguna afirmación principal no se pudo verificar porque faltan materiales | No significa «Minor/Major revision»; no indica que las afirmaciones sean incorrectas |
| `NOT_DETERMINABLE` | Las comprobaciones no permiten orientar una petición concreta | No significa «Accept» ni que el artículo esté libre de problemas |

La decisión editorial corresponde **siempre** a personas (editores y revisores), que pueden usar el dossier como uno de sus insumos. El sistema no emite, sugiere ni traduce sus categorías a decisiones de revista; la nota `REC-NOTE-2` aparece en cada dossier y en el resumen de colección.
- **Aviso fijo `REC-NOTE`:** «Recomendación derivada solo de comprobaciones automáticas documentadas; no sustituye a la revisión por pares.»
- **Resultado con los artefactos actuales (confirmado en P3):** los 5 artículos quedan en `ADDITIONAL_MATERIALS_REQUESTED`, porque en todos al menos una afirmación principal tiene un vacío de información. `support_basis`: `independent_evidence` en Meigs y Strittmatter; `documented_absence` en Cohen, Parsons y Mathys.

## 6. Resumen de colección

| Sección (`payload.*`) | Contenido | Regla de honestidad |
|---|---|---|
| `papers` | Una fila por artículo: claims, principales, veredictos, estados, categoría de recomendación y `support_basis`, con enlace a su dossier | Las cifras salen de los dossiers; si no coinciden con la API, la generación falla |
| `concordant_findings` | **Estado siempre `NOT_ASSESSED`**: este sistema no compara semánticamente claims entre artículos (decisión D3). `shared_terms` recoge **solo coincidencias verificables**: un término con aspecto de gen o acrónimo (`[A-Z][A-Z0-9-]{2,}`, sin las abreviaturas estadísticas de una lista fija) que aparece **literalmente** en la cita **verificada** de afirmaciones principales de ≥ 2 artículos (`match_type: exact_token_in_verified_quote`). Cada aparición enlaza a su cita, y se valida que el término esté en el texto de esa cita. Puede quedar vacío | Plantilla `COLL-01`: «Coincidencias literales de términos; **no implican acuerdo** y su concordancia no se ha evaluado (`NOT_ASSESSED`).» |
| `cross_paper_contradictions` | **Estado `NOT_ASSESSED`** entre artículos. Dentro de cada artículo, recuento de `reporting_problems` (hoy 0). No se generan candidatos a contradicción | `COLL-02`: «No se evaluaron contradicciones entre artículos; dentro de los artículos se documentaron {n}.» |
| `shared_data` | (a) **Archivos idénticos** entre artículos por sha256 de `sources.csv` o del inventario, una coincidencia exacta; (b) por artículo, los materiales de datos aportados por tipo (`material_type`, `evidence_origin`) | Solo coincidencias exactas por hash; nunca por nombre parecido |
| `additional_evidence_needed` | Agregado de `information_gaps` y de `author_questions` por artículo y tipo, con enlaces a los dossiers | Solo lo que ya está en los dossiers |
| `general_limitations` | Limitaciones fijas `LIM-*` (§10) y la cobertura expresada en recuentos (claims con algún check científico ejecutado, por artículo) | Recuentos, sin juicio |

## 7. Citas y su validación contra los documentos originales

### 7.1 Objeto `citation`

| Campo | Contenido |
|---|---|
| `citation_id` | `Q-0001`… en orden de aparición |
| `kind` | `pdf_text`, `tabular_row` o `file` |
| `source_file`, `source_sha256` | Ruta relativa y hash del archivo **original** |
| `page` | Página, en PDF |
| `char_start`, `char_end` | Desplazamientos en el texto extraído de la página, en PDF |
| `line_start`, `line_end` | En PDF: líneas del **texto extraído** de la página, base 1, calculadas contando saltos de línea antes de `char_start` y `char_end`. En CSV: **línea del archivo**; `row_number` de la Fase 4 es la línea del archivo, y la 1 es la cabecera |
| `worksheet` | Hoja, en XLSX |
| `rows` | Filas, en tablas |
| `section` | Solo si viene en la procedencia de la Fase 4; si no, `null`, que se muestra como «sección no determinada» |
| `table_or_figure_id` | Solo si viene en la Fase 4 o la Fase 5; **nunca se infiere** |
| `quote` | Texto exacto (PDF) o instantánea de la fila (tabla) |
| `verification` | `{status, method}` (§7.2) |

Las citas `file` solo se permiten para evidencia de la Fase 5 que **no** tiene ubicación más fina. En la Fase 5 hay 18 entradas de evidencia así, en 9 combinaciones distintas de archivo y hoja; en los dossiers generados aparecen 3 citas `file`, porque solo se citan las evidencias de las afirmaciones principales. Se muestran como «ubicación a nivel de archivo», con `quote` vacío y verificación `verified_file_level`: sha256 del archivo y, si se indica, existencia de la hoja.

### 7.2 Validaciones obligatorias (se ejecutan siempre al generar)

| Id | Validación | Si falla |
|---|---|---|
| `VAL-01` | El archivo existe y su sha256 coincide con `source_sha256` | Falla la generación del dossier |
| `VAL-02` | **PDF:** se **relee el PDF original** con `document_reader` y `texto_página[char_start:char_end] == quote`, **exacto** | Falla |
| `VAL-03` | **PDF:** `line_start` y `line_end` recalculados desde el texto releído coinciden | Falla |
| `VAL-04` | **Tabla:** se **relee el CSV o XLSX original**; la fila existe y cada par `columna=valor` de la instantánea coincide con la celda | Falla |
| `VAL-05` | **Evidencia en página (Fase 5):** el fragmento aparece en la página releída. Se acepta normalización de espacios, y queda registrada como `verified_normalized` frente a `verified_exact` | Falla si no aparece |
| `VAL-06` | `section` y `table_or_figure_id` se copian de los artefactos y nunca se infieren | Falla si no hay campo de origen |
| `VAL-07` | Toda referencia `[Q-…]` del Markdown existe en `citations`, y toda cita se usa | Falla |
| `VAL-08` | Toda pregunta, vacío o recomendación enlaza a un `claim_uid` existente y a un campo de origen real | Falla |

**No hay dossiers parciales:** si falla una validación, ese dossier no se escribe y se informa del error. Los demás artículos siguen.

**Comprobación previa a la implementación:** en la auditoría de la Fase 9, las 258 citas de PDF coincidieron exactamente en sus offsets y las 45 filas existían; las 46 evidencias en página aparecieron tras normalizar espacios. Las validaciones son, por tanto, viables con los datos actuales.

## 8. Reglas de contenido científico

| Id | Regla | Cómo se prueba (P3) |
|---|---|---|
| `R-01` | Ninguna frase fuera de plantillas o texto literal con origen | Cada bloque de texto del JSON lleva `template_id` o `source_field`/`citation_id` |
| `R-02` | Veredicto siempre junto a su ámbito | Prueba sobre todos los claims |
| `R-03` | **`PARTIALLY_REPRODUCED`:** etiqueta fija «Partially reproduced (scope-limited)», el bloque `assessment_scope` completo, el `notice` literal y las limitaciones | Prueba de presencia. Prohibido «reproduced» sin calificativo, «replicated», «confirmed» o «validated» en el entorno de esos claims |
| `R-04` | **`NOT_ASSESSABLE`:** etiqueta «Not assessable (no executable scientific check)», con su motivo y la frase fija `NA-01` «Esto no es evidencia en contra del claim». **Nunca** cuenta como resultado negativo ni se agrupa con `NOT_REPRODUCED` | Prueba de recuentos y textos prohibidos («failed», «not reproduced», «refuted») |
| `R-05` | **Procedencia** solo en sus subsecciones, con `PROV-01`; nunca cuenta para dimensiones, recomendación ni resumen | Prueba de que ningún check `provenance` aparece fuera de ellas |
| `R-06` | Transcripción sola: «Transcription verified» | Prueba con Meigs CLM-0022 |
| `R-07` | La confianza de la Fase 5 se etiqueta como confianza del veredicto | Prueba de etiqueta |
| `R-08` | La ausencia de información nunca se presenta como contradicción (§4) | Prueba de clasificación |
| `R-09` | Preguntas solo desde los grupos permitidos (§5.1) | Prueba de exclusión |
| `R-10` | Recomendación solo con `REC-01/02/03`, sin categorías positivas, siempre con justificación y `REC-NOTE` | Tabla de verdad |
| `R-11` | El código nunca figura como ejecutado | Prueba de los 3 estados |
| `R-12` | Resumen ≤ 150 palabras, solo con plantillas | Prueba de recuento |
| `R-13` | Determinismo: dos ejecuciones dan bytes idénticos | Prueba |
| `R-14` | Información insuficiente se dice explícitamente (`EMPTY-*`, `REC-03`) | Prueba con colección sintética vacía de evidencia |
| `R-15` | Claims de interpretación o hipótesis: se listan con la nota «no verificable empíricamente por su naturaleza» | Prueba |
| `R-16` | Ningún texto usa «accept», «minor revision», «major revision» ni «reject», ni presenta una categoría técnica como decisión editorial | Prueba de términos prohibidos en EN y ES |
| `R-17` | Las citas, los textos literales de artefactos y los valores **no se traducen** en ningún idioma | Prueba: los textos con `source_field` o `citation_id` son idénticos byte a byte entre `en` y `es` |
| `R-18` | Ningún vacío se omite en silencio: todo elemento elegible para pregunta está en `author_questions` o en `author_questions_overflow` | Prueba de recuento |
| `R-19` | Los textos libres de la Fase 6 nunca se clasifican ni generan preguntas o recomendaciones | Prueba: los checks `NOT_ASSESSABLE` de la Fase 6 solo aparecen en `unclassified_phase6_notes` y en los bloques de reproducibilidad |

## 9. Catálogo de plantillas

- Las plantillas (`SUM-*`, `EMPTY-*`, `PROV-01`, `NA-01`, `CODE-*`, `Q-*`, `REC-*`, `REC-NOTE-2`, `AQ-OVERFLOW-01`, `P6N-01`, `COLL-*`, `LIM-*`) se guardarán como **datos** en el módulo de reglas de P3, con su versión. Cada texto del JSON referencia su `template_id`.
- **Un catálogo por idioma:** `en` (por defecto) y `es`, con **los mismos `template_id`**. El catálogo español lo escribe y revisa una persona; no se traduce automáticamente. Una plantilla sin versión en español hace **fallar** la generación en `es`: no se mezclan idiomas.
- Cambiar el significado de una plantilla exige subir la versión MAJOR o MINOR de `rules_version`.

## 10. Limitaciones fijas (`LIM-*`, en todos los dossiers y en el resumen)

- `LIM-01`: Extracción heurística determinista (`heuristic_v1`); puede omitir claims.
- `LIM-02`: Sin modelos de lenguaje; el resumen describe la evaluación, no el contenido científico.
- `LIM-03`: El código no se ejecuta.
- `LIM-04`: Las recetas de reproducción existen solo para algunos artículos; los demás claims son `NOT_ASSESSABLE` en reproducibilidad.
- `LIM-05`: La procedencia verifica archivos, no ciencia.
- `LIM-06`: Las secciones las asigna un segmentador heurístico.
- `LIM-07`: No se comparan semánticamente artículos entre sí.
- `LIM-08`: Las explicaciones en texto libre de la Fase 6 se muestran sin clasificar.

## 11. Decisiones resueltas (auditoría de G3)

| Id | Decisión | Dónde se aplica |
|---|---|---|
| **D1** | **Idioma:** inglés por defecto (`language: "en"`) y español opcional (`"es"`). El español usa un catálogo de plantillas **escrito y revisado por una persona**, con los mismos `template_id`; no hay traducción automática. Las citas, los textos literales de artefactos, los códigos y los valores **nunca se traducen** y se muestran en su idioma original. Cada idioma es un artefacto distinto, con su propio `content_hash`. | §1.6, §9, R-17, esquemas (`language`) |
| **D2** | **`ADDITIONAL_MATERIALS_REQUESTED`** se mantiene como **resultado técnico propio**. No equivale a ninguna decisión editorial (Accept / Minor / Major / Reject) ni se convierte automáticamente en ella. | §5.2, R-16, esquema (`description`) |
| **D3** | **`shared_terms`:** solo coincidencias **verificables**, es decir, un término literal en citas verificadas de ≥ 2 artículos. La concordancia de hallazgos queda **`NOT_ASSESSED`**, porque no se evalúa semánticamente. | §6, esquema de colección (`match_type`) |
| **D4** | **Textos libres de la Fase 6:** no se clasifican automáticamente ni como vacíos científicos ni como problemas de reporte. Van literales a `unclassified_phase6_notes`, y **no** generan preguntas ni recomendaciones. Se retira la plantilla `Q-P6-01`. | §4, §5.1, R-19, esquema |
| **D5** | **Máximo de 10 afirmaciones principales** destacadas; el conjunto completo siempre está en `all_claims`. | §3.2, esquema (`maxItems: 10`) |
| **D6** | **Máximo de 10 preguntas justificadas** por artículo; lo que excede se registra en `author_questions_overflow` y se indica en el dossier. Ningún vacío se omite en silencio. | §5.1, R-18, esquema |
| **D7** | **Salida en `deliverables/`, con protección contra sobrescritura** (§12). | §12 |

## 12. Ruta de salida y protección de escritura

1. **Raíz de salida:** `deliverables/` en la raíz del proyecto, o el directorio que indique el comando único de P5 en ejecuciones aisladas.
2. **Subcarpeta por entrada:** `deliverables/<run_index_hash_corto>/<language>/`, con `dossiers/<paper_id>.dossier.{json,md}` y `collection_summary.{json,md}`. Una entrada nueva (otro run_index) crea otra subcarpeta y nunca toca las anteriores.
3. **Sin sobrescritura:**
   - cada archivo se escribe en un temporal del mismo directorio y se publica con un **enlace exclusivo** (`os.link`, que falla si el destino existe), igual que los artefactos de la Fase 6;
   - si el destino ya existe y su contenido es **idéntico** byte a byte, se informa «ya presente» y no se escribe;
   - si existe y es **distinto**, la generación **falla** sin tocarlo.
4. **Rutas prohibidas:** se resuelve la ruta real (sin enlaces simbólicos ni `..`) y se **rechaza** cualquier destino:
   - fuera de la raíz de salida;
   - dentro de `Data/`, `outputs/`, `config/`, `src/`, `tests/`, `frontend/`, `eval/` o `.git/`;
   - igual a la raíz del proyecto.
5. **Escritura atómica por artículo:** primero se validan JSON, esquema, citas y Markdown; solo después se publica. Si algo falla, no queda ningún archivo parcial de ese artículo.

## 13. Plan de pruebas de la implementación (P3 y P4)

Se ejecutarán como pruebas automáticas al implementar. **Ninguna escribe en `Data/` ni en `outputs/` oficiales**: todas usan directorios temporales y comprueban al final que los hashes de esas carpetas no han cambiado.

### 13.1 Esquemas JSON

| Id | Prueba |
|---|---|
| `T-SCH-01` | Un dossier **mínimo válido** y otro **completo válido** (fixtures sintéticas) pasan el esquema. |
| `T-SCH-02` | **Instancias inválidas** que el esquema debe rechazar, una por caso: `ADDITIONAL_MATERIALS_REQUESTED` con `support_basis: none`; `CLARIFICATION_REQUESTED` con `documented_absence` o sin justificación; `NOT_DETERMINABLE` con justificación o con `support_basis` distinto de `none`; `PARTIALLY_REPRODUCED` con `original_analysis_reproduced: true` o con otra etiqueta; un check `provenance` dentro de `scientific_checks`; un `phase6_note` con estado distinto de `NOT_ASSESSABLE`; `word_count` de 151; 11 afirmaciones principales o 11 preguntas; plantilla `Q-P6-01`; cita `pdf_text` sin página o sin offsets; `text_block` sin origen o con dos orígenes; `language` fuera de `en`/`es`; `artifact_type` o `schema_version` incorrectos. |
| `T-SCH-03` | El resumen de colección válido pasa; son inválidos un `shared_terms` con una sola aparición o sin `match_type`, y `concordant_findings.status` distinto de `NOT_ASSESSED`. |
| `T-SCH-04` | Todos los dossiers y resúmenes generados en las demás pruebas se validan contra su esquema. |

**Validador:** el entorno no tiene `jsonschema` y su instalación no se aprobó. P3 usa `src/json_schema_subset.py`: implementa exactamente las palabras clave que usan los dos esquemas y **falla** si un esquema usa cualquier otra, de modo que nunca da por válida una regla que no comprueba. Si se aprueba `jsonschema`, se puede contrastar con él (§15).

### 13.2 Resumen de 150 palabras

| Id | Prueba |
|---|---|
| `T-SUM-01` | Datos que producen **exactamente 150 palabras**: se acepta. |
| `T-SUM-02` | Datos que producen **151 palabras**: la generación **falla** con error explícito, sin truncar ni escribir nada. |
| `T-SUM-03` | La palabra se define como un token separado por espacios del texto final (números y signos incluidos), y `word_count` coincide con el recuento real. |

### 13.3 Coherencia JSON ↔ Markdown

| Id | Prueba |
|---|---|
| `T-MD-01` | Regenerar el Markdown desde el JSON produce **bytes idénticos**. |
| `T-MD-02` | El Markdown incluye el `content_hash` del JSON y coincide. |
| `T-MD-03` | Todas las referencias `[Q-…]` del Markdown existen en `citations`, y todas las citas aparecen en el Markdown (VAL-07). |
| `T-MD-04` | Los recuentos, la categoría de recomendación, las etiquetas de estado y los números C1…Cn del Markdown coinciden con el JSON. |
| `T-MD-05` | Ninguna frase del Markdown carece de `template_id` o `source_field` en el JSON (R-01). |

### 13.4 Integridad de `content_hash`

| Id | Prueba |
|---|---|
| `T-HASH-01` | Recalcular el hash canónico (sin `content_hash` ni `generated_at`) da el valor almacenado. |
| `T-HASH-02` | **Manipulación:** cambiar cualquier campo del payload hace que el cargador lo detecte y lo rechace. |
| `T-HASH-03` | Cambiar solo `generated_at` no altera el hash. |
| `T-HASH-04` | Dos ejecuciones independientes producen el mismo hash y los mismos bytes (R-13). |
| `T-HASH-05` | El resumen de colección referencia el `content_hash` correcto de cada dossier. |

### 13.5 Citas contra documentos originales y fallo seguro

| Id | Prueba |
|---|---|
| `T-CIT-01` | Colección real, en una copia aislada: todas las citas pasan VAL-01 a VAL-06 releyendo PDF y CSV/XLSX originales. |
| `T-CIT-02` | **Offset desplazado** en una cita PDF: falla VAL-02 y no se escribe el dossier de ese artículo. |
| `T-CIT-03` | **Archivo alterado** (sha256 distinto): falla VAL-01. |
| `T-CIT-04` | **Celda CSV modificada** respecto a la instantánea: falla VAL-04. |
| `T-CIT-05` | **Página inexistente** o fila fuera de rango: falla. |
| `T-CIT-06` | Línea calculada distinta de la registrada: falla VAL-03. |
| `T-CIT-07` | Evidencia con espacios normalizados: se acepta como `verified_normalized`, nunca como `verified_exact`. |
| `T-CIT-08` | `section` o `table_or_figure_id` sin campo de origen: falla VAL-06. |
| `T-CIT-09` | **Fallo seguro:** con un artículo que falla y otros correctos, solo se escriben los correctos; el que falla no deja archivos parciales y aparece en el informe de errores; el código de salida no es cero. |
| `T-CIT-10` | `shared_terms`: cada término aparece literalmente en la cita referenciada. |

### 13.6 Protección de rutas y sobrescritura

| Id | Prueba |
|---|---|
| `T-PATH-01` | Se rechaza escribir en `Data/`, `outputs/`, `config/`, `src/`, `tests/`, `frontend/`, `eval/`, `.git/` y en la raíz del proyecto. |
| `T-PATH-02` | Se rechazan rutas con `..` o enlaces simbólicos que apunten a esas carpetas. |
| `T-PATH-03` | Si el archivo ya existe con contenido distinto, falla sin modificarlo. Si existe con contenido idéntico, se informa «ya presente». |
| `T-PATH-04` | Tras toda la suite, los hashes de `Data/`, `outputs/` y `config/` oficiales son idénticos a los de antes. |

### 13.7 Reglas científicas

R-01 a R-19 (§8), cada una con su prueba. Incluye:
- la tabla de verdad de §5.2 con los valores de `support_basis` permitidos;
- la prueba de términos editoriales prohibidos (R-16);
- la prueba de que nada se omite en silencio (R-18);
- la prueba de que los textos libres de la Fase 6 no se clasifican (R-19).

## 14. Registro de cambios

| Revisión | Cambio |
|---|---|
| 1 | Diseño inicial de G3. |
| 2 | Auditoría de G3: corregida la contradicción de `support_basis` en `ADDITIONAL_MATERIALS_REQUESTED`, que ahora admite tres valores; decisiones D1–D7; los textos libres de la Fase 6 pasan a `unclassified_phase6_notes` y se retira `Q-P6-01`; se añaden `language` y `author_questions_overflow`; `shared_terms` solo con coincidencias literales verificadas; reglas R-16 a R-19; protección de rutas (§12) y plan de pruebas (§13). |
| 3 | Implementación de P3/P4 (condiciones de aprobación de G3): regla exacta de `support_basis` (§5.2.1); explicación de categorías técnicas frente a decisiones editoriales humanas (§5.2.2); resultado real de las recomendaciones (§5.2); recuento real de citas `file` (§7.1); validador de esquemas sin dependencias (§13.1); decisiones de implementación (§16). **Los esquemas JSON no cambian.** |

## 15. Riesgos pendientes

1. **Validador de esquemas:** se usa un validador propio de un subconjunto (§13.1), cerrado ante palabras clave desconocidas y con pruebas propias. Riesgo residual: una diferencia de semántica con el estándar en alguna palabra clave implementada. Mitigación posible: contrastarlo con `jsonschema` como dependencia solo de pruebas, si se aprueba.
2. **Catálogo en español:** requiere que una persona lo escriba y revise; sin él, la salida `es` se rechaza (`CatalogueUnavailableError`).
3. **Resultados poco informativos:** con los datos actuales, `reporting_problems` está vacío y los 5 artículos quedan en `ADDITIONAL_MATERIALS_REQUESTED`.
4. **Información de la Fase 6 sin clasificar:** al no clasificar sus textos libres, explicaciones útiles (como un test no descrito) no generan preguntas a los autores. Es una pérdida aceptada a cambio de no clasificar a mano.
5. **Dependencia de la versión de `pypdf`** en la relectura: un cambio de versión podría hacer fallar VAL-02. Es un fallo seguro, no un error silencioso.

## 16. Decisiones de implementación (P3/P4)

Precisiones tomadas al implementar, dentro de lo que ya fija esta especificación. Ninguna cambia los esquemas.

| Tema | Decisión |
|---|---|
| Módulos | `src/dossier_rules.py` (plantillas y reglas), `src/dossier_citations.py` (citas y VAL-01..06), `src/dossier_builder.py` (P3), `src/dossier_render.py` (Markdown), `src/collection_summary.py` (P4 y CLI), `src/deliverables_io.py` (§12), `src/json_schema_subset.py` (validador). |
| Comando | `python -m src.collection_summary --output-root <carpeta> [--language en]`. Código de salida 0 si todo se genera, 1 si falla algún artículo y 2 si falla antes de empezar. |
| `generated_at` | **No se escribe** en los archivos, para que dos ejecuciones den bytes idénticos (R-13, T-HASH-04) y la protección contra sobrescritura reconozca un archivo idéntico como «ya presente». El hash lo excluye si apareciera. |
| Entradas | Se cargan con `ResultsRepository.load(verify_freshness=True)`, que exige un run_index vigente y único, y se releen los artefactos con los cargadores con verificación de integridad de las Fases 4–6. |
| Evidencia de filas descrita | En toda la Fase 5 hay 22 evidencias de filas que guardan una **descripción** («Matched N row(s) in …») en lugar de una instantánea. Para ellas, la cita muestra las filas indicadas **releídas del archivo original**, con el mismo formato `col=val; …` (varias filas separadas por ` \| `), y VAL-04 comprueba que existen. Las 70 instantáneas reales se comparan celda a celda. |
| Evidencia de página | Se localiza el fragmento en la página releída. Si solo aparece tras normalizar espacios, `quote` es el **texto original exacto** de la página en esa posición, con verificación `verified_normalized` (VAL-05). En toda la Fase 5: 3 exactas y 43 normalizadas, ninguna sin localizar. |
| Líneas en CSV | `line_start = row_number` solo si el archivo no tiene registros que ocupen varias líneas físicas; si los tiene, VAL-03 falla. |
| Afirmaciones principales | Las secciones `tabular_data`, `figure_caption` y `table_caption` quedan excluidas también para `primary_finding` (§3.2.3). |
| Agrupación de vacíos | La clave es (código, conjunto de datos). El conjunto de datos es el archivo del claim si es tabular o, si no, el primer archivo de evidencia estructurada en orden alfabético. Las marcas de incertidumbre de las Fases 4 y 5 con el mismo código se agrupan en un solo elemento. |
| Preguntas | Una por grupo. Si afectan a más de 6 claims, se nombran los 6 primeros (los principales primero) y «and N other claims (see GAP-…)»; la lista completa está en el grupo. `Q-COMPOUND-01` indica el número de subafirmaciones no evaluadas en lugar de repetirlas. |
| `REC-NOTE-2` | El esquema solo tiene un campo `note` (ocupado por `REC-NOTE`), así que `REC-NOTE-2` se guarda como bloque en `limitations` y el Markdown la muestra en la sección de recomendación y en el resumen de colección. |
| Menciones de código | Se buscan en el texto de los PDF del artículo. La cita es la línea extraída que contiene la coincidencia. No se buscan en README ni en otros textos, porque el esquema solo admite citas `pdf_text`, `tabular_row` y `file`. |
| Materiales de paquete | `.rda`, `.RData`, `.Rd` y `DESCRIPTION` se listan en `package_materials` y nunca cuentan como código. |
| Rutas protegidas | Además de las de §12, también se protegen `docs/` y `.venv/`. |
| Resumen de colección | Solo se escribe si **todos** los dossiers se generaron, para no publicar un resumen incompleto. Las cifras de cada artículo se contrastan con la API de la Fase 7 y cualquier diferencia hace fallar la generación. `data_materials_by_paper` usa `material_type` de `sources.csv` y `evidence_origin` de `dataset_origins` de la Fase 5. |
| Etiquetas de dimensión | Una dimensión `REPRODUCED` nunca se muestra como «Reproduced» a secas dentro de un claim parcial o no evaluable: «Executed checks within tolerance (scope-limited)», «Transcription verified» o «Limited-scope checks passed» (R-03, R-06). |
| Markdown | Los textos literales y las citas van en bloques de código, sin alterar. En las tablas se escapan `\|` y los saltos de línea. |
