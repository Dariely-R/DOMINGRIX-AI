# Metodología, arquitectura y límites científicos

Este documento describe cómo funciona DOMINGRIX AI tal como está implementado en `src/` y qué pueden y no pueden afirmar sus resultados. Las cifras proceden de la ejecución vigente: índice `outputs/phase6_reproducibility/run_index.0eea8c2502bf9424.json`, esquema 1.1.0.

## 1. Principios de diseño

1. **Determinista y sin conexión.** Ninguna fase llama a modelos de lenguaje ni a servicios externos. No se ejecuta código aportado por los artículos ni se lanzan subprocesos. Las Fases 4 y 5 incluyen esquemas JSON preparados para un futuro adaptador de Gemini (`GEMINI_CLAIM_RESPONSE_SCHEMA`, `GEMINI_VERIFICATION_RESPONSE_SCHEMA`), pero no hay ningún adaptador implementado.
2. **Fundamentación literal.** Cada afirmación es un fragmento exacto del documento fuente, con archivo, página, sección, posición en caracteres y SHA-256 del origen.
3. **Separación de responsabilidades.**
   - La Fase 4 extrae y nunca emite veredictos.
   - La Fase 5 juzga frente a la evidencia.
   - La Fase 6 recalcula de forma independiente y usa los veredictos de la Fase 5 solo como contexto, nunca como evidencia.
   - La procedencia (hashes de archivo) se informa aparte y no eleva ningún estado científico.
4. **Conservadurismo.** Ante la duda, el resultado es `Cannot be assessed` o `NOT_ASSESSABLE`, nunca un veredicto favorable.
5. **Trazabilidad.** Todos los artefactos son JSON canónicos con `content_hash` y registran qué código y qué entradas los generaron. Los artefactos obsoletos se detectan y se rechazan.

## 2. Arquitectura

```
Data/AI_Robotix_Hackathon_Papers/<artículo>/   (PDF, suplementos, datos)
        │
        ├─ document_inventory ──► outputs/document_inventory.json
        ├─ document_reader      (PDF, CSV/TSV, XLSX/XLS, Markdown, Rd, DOCX, RDA; solo lectura)
        ├─ Fase 4 claim_extractor (heuristic_v1)
        ├─ Fase 5 evidence_verifier (deterministic_v1, + config/starter_dataset_profiles.json)
        ├─ artifact_store ──► outputs/phase4_claims/, outputs/phase5_verification/, outputs/run_manifest.json
        ├─ Fase 6 reproducibility_engine (recetas + kernels) ──► outputs/phase6_reproducibility/
        ├─ results_repository (instantánea inmutable, solo lectura)
        │       ├─ api_server / app_server ──► API JSON + frontend/
        │       └─ collection_summary ──► deliverables/<hash>/en/ (dossiers)
        └─ analysis_jobs: el mismo pipeline sobre workspace/analyses/<id>/ (análisis subidos)
```

Todas las fases aceptan un `project_root`. La capa de persistencia rechaza cualquier escritura fuera de `<project_root>/outputs/`, y los dossiers nunca sobrescriben un archivo existente con contenido distinto. Por eso un análisis subido se ejecuta como un proyecto independiente, sin tocar el corpus ni los resultados oficiales.

## 3. Fases

### 3.1 Inventario y lectura

`document_inventory` recorre cada carpeta de artículo y asigna a cada archivo un formato y un rol:

| Rol | Cuándo se asigna |
|---|---|
| `main_document` | PDF en la raíz de la carpeta |
| `supplement` | Archivo dentro de `supplements/` |
| `correction` | Nombre con palabras clave de corrección |
| `data` | Formatos de datos |
| `documentation` | Documentación |
| `unknown` | Formatos no reconocidos (por ejemplo, código) |

`document_reader` extrae el texto de los PDF con `pypdf` y conserva los números de página. **No hace OCR**: un PDF escaneado sin capa de texto no aporta afirmaciones. Las tablas se leen en *streaming*, con límites de memoria.

### 3.2 Fase 4: extracción de afirmaciones (`heuristic_v1`)

Es el extractor predeterminado y el único implementado. Funciona así:

- Divide el texto en frases y descarta:
  - frases de menos de 35 o más de 1.200 caracteres;
  - texto de plantilla editorial y cabeceras de afiliación;
  - ruido de OCR y tablas aplanadas.
- Busca señales léxicas de seis categorías: `primary_finding`, `secondary_finding`, `methodological_claim`, `limitation`, `hypothesis` e `interpretation`.
- Reconoce métricas expresadas con una expresión regular (`_METRIC_EXPRESSION_RE`). Esta exige, entre otras formas, el símbolo `%`, valores P, intervalos de confianza, OR/HR, `n =` o `z =`.
- Puntúa cada categoría y emite la de mayor puntuación si alcanza 0,45, con una confianza mínima de 0,40.
- En una sección de resultados, una frase solo puntúa como hallazgo si contiene un verbo de hallazgo empírico de una lista cerrada (`_EMPIRICAL_FINDING_PATTERNS`): «observed», «was associated with», «incidence … was», etc.
- Aplica una regla de precedencia: una interpretación o hipótesis nunca se convierte en hallazgo empírico.
- Las filas de tablas resumen pequeñas pueden generar afirmaciones; los conjuntos de datos grandes se indexan como referencias.

Consecuencia importante: una frase cuantitativa redactada sin esos verbos o sin esos formatos de métrica **se omite sin dejar rastro**. Este fallo está comprobado en [KNOWN_FAILURES.md](KNOWN_FAILURES.md#kf-1-heuristic_v1-omite-una-afirmación-cuantitativa-en-un-artículo-sintético).

### 3.3 Fase 5: verificación frente a la evidencia (`deterministic_v1`)

- **Veredictos posibles:** `Verified`, `Contradicted` o `Cannot be assessed`. Si no se puede asignar veredicto, se registra el motivo (`assessment_gap_reason`).
- **Descomposición en unidades atómicas.** Una aserción cuantitativa sin comprobar no puede quedar oculta dentro de una afirmación `Verified`: la afirmación compuesta se resuelve de forma conservadora.
- **Consistencia interna frente a evidencia independiente.** La comprobación aritmética interna (`internal_consistency`) se separa de la verificación con una fuente independiente (`independent_source`).
- **Origen de la evidencia, por niveles:**
  - `original_underlying_data`: nunca se infiere automáticamente;
  - `author_processed_data`;
  - `published_table_or_figure_extract`.

  La narrativa del manuscrito se registra aparte y nunca verifica una afirmación empírica.
- **Discrepancias sin prueba de falsedad.** Un cálculo que discrepa sin probar que la afirmación sea falsa se clasifica como `inconsistent_unexplained` y se resuelve como `Cannot be assessed`.
- **Perfiles de datos.** Los perfiles de `config/starter_dataset_profiles.json` solo se aplican si coinciden `paper_id` y SHA-256 del archivo.

**Resultado vigente:** 4 `Verified`, 0 `Contradicted` y 299 `Cannot be assessed`, sobre 303 afirmaciones.
- Los 4 veredictos `Verified` tienen evidencia directa de fuente independiente.
- Su alcance es `published_report_consistency_verification` en 3 casos y `author_processed_data_verification` en 1.
- Ninguno se apoya en datos originales sin procesar.

Motivos de `Cannot be assessed` más frecuentes: faltan los datos subyacentes (172), afirmación compuesta parcialmente inverificable (30) y repetición en prosa (30).

### 3.4 Persistencia (`artifact_store`)

- JSON canónico: claves ordenadas, UTF-8, sin `NaN`.
- Escritura atómica.
- `content_hash` recalculado al cargar.
- `claim_uid` determinista.

Se detectan como obsoletos los artefactos cuyas fuentes, código generador, perfiles o artefacto de la Fase 4 hayan cambiado. Las marcas de tiempo y las versiones del entorno van solo en `outputs/run_manifest.json`, fuera de los artefactos con hash.

### 3.5 Fase 6: reproducibilidad (`deterministic_phase6_v1`)

- **Recetas declarativas.** Una receta indica qué valores publicados se recalculan, de qué archivo y con qué *kernel*. Solo se aplica si coinciden `paper_id` y SHA-256 del archivo. Los valores «publicados» se leen del texto literal de la afirmación en la Fase 4, nunca se teclean a mano.

  Hay 5 recetas:
  - Meigs 2008: `meigs2008_fig1b_stratum_counts` y `meigs2008_table3_discrimination`;
  - Strittmatter 1993: `strittmatter1993_e4_one_patient_per_family`, `strittmatter1993_e4_z_to_p` y `strittmatter1993_table1_allele_frequencies`.

  Cohen 2018, Parsons 2008 y Mathys 2019 no tienen ninguna.
- **Tolerancias.** Política explícita: exacta, o absoluta/relativa (`src/tolerance_policy.py`).
- **Escala de alcance científico:** 1 transcripción → 2 consistencia interna → 3 recálculo desde recuentos → 4 reproducción del análisis original.
- **Dimensiones.** Cada afirmación se clasifica en cuatro: computacional, estadística, datos y metodológica.
- **Estados por dimensión:** `REPRODUCED`, `PARTIALLY_REPRODUCED`, `NOT_REPRODUCED`, `NOT_ASSESSABLE`, `INVALID_INPUT` o `STALE_INPUT`.
- **Reglas conservadoras:**
  - una afirmación solo es `REPRODUCED` si las cuatro dimensiones lo son;
  - si solo se ejecutaron comprobaciones de transcripción, es `NOT_ASSESSABLE`;
  - las comprobaciones de procedencia que pasan no elevan ningún estado.
- **Determinismo.** `run_collection` construye cada informe dos veces y no persiste si los hashes difieren. La ejecución vigente registra 2 ejecuciones idénticas. Las Fases 4 y 5 no se vuelven a ejecutar en este paso.

**Resultado vigente:**
- Estados: 15 `PARTIALLY_REPRODUCED`, 288 `NOT_ASSESSABLE` y 0 `REPRODUCED`.
- Alcance máximo alcanzado:

| Alcance máximo | Afirmaciones |
|---|---|
| Ninguno | 287 |
| Transcripción | 1 |
| Consistencia interna | 6 |
| Recálculo desde recuentos | 9 |
| Análisis original | 0 |

### 3.6 Resultados, API y aplicación (Fases 7–8)

`results_repository` monta una instantánea inmutable y elige la ejecución vigente de la Fase 6 sin adivinar:
- solo cuentan índices con el esquema actual (1.1.0) que no estén obsoletos respecto del código;
- debe quedar **exactamente uno**; si no, falla con `NoCurrentRunError` o `AmbiguousRunError`.

La API y la interfaz mantienen separadas verificación, reproducibilidad y procedencia, para que no se confundan.

### 3.7 Dossiers

Cada frase de un dossier es una de dos cosas:
- una plantilla con identificador fijo, rellenada con valores de los artefactos;
- texto literal de un artefacto, con su campo de origen.

No hay generación libre ni modelo de lenguaje. La concordancia y las contradicciones entre artículos se marcan siempre `NOT_ASSESSED`. Solo existe un catálogo aprobado de plantillas, en inglés, y otros idiomas se rechazan en lugar de traducirse. Especificación completa: [dossier/DOSSIER_SPEC.md](dossier/DOSSIER_SPEC.md).

### 3.8 Análisis subidos

`src/analysis_jobs.py` crea `workspace/analyses/<id>/` con la estructura de `Data/` y ejecuta allí las mismas funciones, una tras otra. Lo que se hace con cada tipo de archivo:

| Tipo | Tratamiento |
|---|---|
| PDF principal | Se analiza |
| PDF y Markdown suplementarios | Se analizan |
| Datos | Se inventarían; alimentan la Fase 6 solo si coinciden con un perfil |
| Código | Se guarda, pero no se ejecuta ni se analiza |

## 4. Evaluación del extractor

Existe un protocolo y herramientas para medir precisión, exhaustividad y F1 de `heuristic_v1` frente a etiquetas humanas (`eval/claim_gold/EVALUATION_PROTOCOL.md`). La carpeta `eval/` no se incluye en el repositorio público porque contiene frases muestreadas de los artículos del corpus. Se han construido dos conjuntos de frases muestreadas:

| Conjunto | Frases | Artículos |
|---|---|---|
| `dev_real` | 100 | Meigs, Strittmatter, Parsons |
| `test_real` | 130 | Cohen, Mathys |

**Todavía no tienen etiquetas ni hay ninguna métrica calculada.** El registro de revisión declara además que `test` no es ciego respecto de sus artículos (entrada E1 de `eval/claim_gold/REVIEW_LOG.md`). Por tanto, **no existe ninguna medida de la precisión ni de la exhaustividad de la extracción**.

## 5. Garantías comprobadas por pruebas

La suite (366 pruebas en el proyecto completo; 309 en el repositorio público, que no incluye las de `eval/`) cubre, entre otras cosas:
- la fundamentación literal y la procedencia de las afirmaciones;
- las reglas de los veredictos y la separación entre consistencia interna y evidencia independiente;
- los hashes, la obsolescencia y la contención de rutas de los artefactos;
- el determinismo y las reglas de clasificación de la Fase 6;
- la API de solo lectura (cualquier escritura devuelve `405`, salvo la carga de análisis);
- la validación de cargas y el aislamiento de los análisis subidos, que no modifican `outputs/`, `deliverables/` ni `config/`;
- el visor de PDF (solo archivos autorizados, rechazo de *path traversal*), la navegación a páginas, el diagnóstico de extracción con y sin afirmaciones y la agrupación de los tres veredictos con su alcance.

## 6. Límites científicos

1. **Exhaustividad de la extracción desconocida.** No hay métricas (§4). `heuristic_v1` depende de patrones léxicos en inglés y omite en silencio frases cuantitativas que no encajan en ellos ([KF-1](KNOWN_FAILURES.md#kf-1-heuristic_v1-omite-una-afirmación-cuantitativa-en-un-artículo-sintético)). No se ha evaluado con artículos en otros idiomas ni con PDF escaneados.
2. **`Cannot be assessed` no significa «falso».** Indica que no hubo evidencia suficiente para un veredicto. 299 de 303 afirmaciones están en ese estado, sobre todo porque faltan los datos subyacentes.
3. **`Verified` tiene un alcance concreto.** En la ejecución vigente significa concordancia con tablas o figuras publicadas o con datos procesados por los autores; nunca con datos originales sin procesar.
4. **`PARTIALLY_REPRODUCED` no es una reproducción.** Significa que pasaron comprobaciones de alcance limitado (consistencia interna o recálculo desde recuentos). Ninguna afirmación alcanzó `REPRODUCED`, y ningún análisis original se volvió a ejecutar.
5. **La cobertura de la Fase 6 depende de recetas escritas a mano** para dos de los cinco artículos. Los artículos sin receta, y todos los análisis subidos sin un perfil y una receta coincidentes, quedan `NOT_ASSESSABLE` en reproducibilidad.
6. **La procedencia prueba el origen, no la ciencia.** Que el hash de un archivo coincida dice de dónde vienen los datos, no que la afirmación sea correcta.
7. **Sin análisis semántico entre artículos.** No se evalúa la concordancia ni las contradicciones entre estudios.
8. **Reproducibilidad de la ejecución con límites.** El hash de la Fase 4 de un PDF puede variar entre procesos ([KF-2](KNOWN_FAILURES.md#kf-2-hash-de-la-fase-4-no-reproducible-entre-procesos-y-ambiguousrunerror-al-repetir-el-pipeline)).
